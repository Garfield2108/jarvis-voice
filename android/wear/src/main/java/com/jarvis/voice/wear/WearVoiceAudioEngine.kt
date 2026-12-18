package com.jarvis.voice.wear

import android.annotation.SuppressLint
import android.content.Context
import android.media.AudioAttributes
import android.media.AudioDeviceInfo
import android.media.AudioFocusRequest
import android.media.AudioFormat
import android.media.AudioManager
import android.media.AudioRecord
import android.media.AudioTrack
import android.media.MediaRecorder
import android.media.audiofx.AcousticEchoCanceler
import android.media.audiofx.NoiseSuppressor
import android.os.Build
import android.util.Log
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger
import kotlin.math.min
import kotlin.math.sqrt

/**
 * Full-duplex audio engine for Pixel Watch (Wear OS):
 * - 16 kHz mono mic capture with hardware AEC & NoiseSuppressor
 * - Non-blocking 24 kHz playback queue with <15 ms barge-in interrupt
 * - Automatically routes to connected Bluetooth earbuds or loud Pixel Watch built-in speaker
 */
class WearVoiceAudioEngine(
    private val context: Context,
    private val scope: CoroutineScope,
    private val onMicPcmChunk: (ByteArray) -> Unit,
    private val onAmplitude: (Float) -> Unit
) {
    private val audioManager = context.getSystemService(Context.AUDIO_SERVICE) as AudioManager

    private var audioRecord: AudioRecord? = null
    private var aec: AcousticEchoCanceler? = null
    private var ns: NoiseSuppressor? = null
    private var captureJob: Job? = null
    @Volatile
    private var recordSessionId: Int = AudioManager.AUDIO_SESSION_ID_GENERATE

    private var audioTrack: AudioTrack? = null
    private var audioTrackUsage: Int = AudioAttributes.USAGE_ASSISTANT
    private val playLock = Any()

    private data class QueuedAudio(val generation: Int, val pcm: ByteArray)
    private val playbackQueue = LinkedBlockingQueue<QueuedAudio>(200)
    private val playbackGen = AtomicInteger(0)
    private var playbackJob: Job? = null

    private var focusRequest: AudioFocusRequest? = null
    private var usingCommRoute: Boolean = false

    @Volatile
    var isCapturing: Boolean = false
        private set

    private fun activateAudioRoute() {
        var targetUsage = AudioAttributes.USAGE_ASSISTANT
        usingCommRoute = false

        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
            val commDevices = runCatching { audioManager.availableCommunicationDevices }
                .getOrDefault(emptyList())
            val btHeadset = commDevices.firstOrNull { it.type == AudioDeviceInfo.TYPE_BLE_HEADSET }
                ?: commDevices.firstOrNull { it.type == AudioDeviceInfo.TYPE_BLUETOOTH_SCO }
            val builtInSpeaker = commDevices.firstOrNull { it.type == AudioDeviceInfo.TYPE_BUILTIN_SPEAKER }

            val chosen = btHeadset ?: builtInSpeaker
            if (chosen != null) {
                audioManager.mode = AudioManager.MODE_IN_COMMUNICATION
                val ok = runCatching { audioManager.setCommunicationDevice(chosen) }.getOrDefault(false)
                usingCommRoute = ok
                if (ok) {
                    targetUsage = AudioAttributes.USAGE_VOICE_COMMUNICATION
                }
            }
        }

        val attrs = AudioAttributes.Builder()
            .setUsage(targetUsage)
            .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH)
            .build()
        val req = AudioFocusRequest.Builder(AudioManager.AUDIOFOCUS_GAIN_TRANSIENT_MAY_DUCK)
            .setAudioAttributes(attrs)
            .setOnAudioFocusChangeListener { }
            .build()
        focusRequest = req
        runCatching { audioManager.requestAudioFocus(req) }

        synchronized(playLock) {
            if (audioTrack != null && audioTrackUsage != targetUsage) {
                runCatching {
                    audioTrack?.stop()
                    audioTrack?.release()
                }
                audioTrack = null
            }
            audioTrackUsage = targetUsage
        }
    }

    private fun releaseAudioRoute() {
        usingCommRoute = false
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
            runCatching { audioManager.clearCommunicationDevice() }
        }
        runCatching { audioManager.mode = AudioManager.MODE_NORMAL }
        focusRequest?.let { runCatching { audioManager.abandonAudioFocusRequest(it) } }
        focusRequest = null
    }

    private fun ensurePlaybackLoop() {
        if (playbackJob?.isActive == true) return
        playbackJob = scope.launch(Dispatchers.IO) {
            while (isActive) {
                val item = try {
                    playbackQueue.poll(150, TimeUnit.MILLISECONDS)
                } catch (_: InterruptedException) {
                    break
                } ?: continue

                if (item.generation != playbackGen.get()) continue
                onAmplitude(computeRmsNormalized(item.pcm))
                writeSliceBySlice(item.generation, item.pcm)
            }
        }
    }

    private fun writeSliceBySlice(gen: Int, pcm: ByteArray) {
        var offset = 0
        while (offset < pcm.size && gen == playbackGen.get()) {
            val len = min(PLAY_SLICE_BYTES, pcm.size - offset)
            synchronized(playLock) {
                if (gen != playbackGen.get()) return
                val track = ensureAudioTrack() ?: return
                if (track.playState != AudioTrack.PLAYSTATE_PLAYING) {
                    track.play()
                }
                val written = track.write(pcm, offset, len, AudioTrack.WRITE_BLOCKING)
                if (written <= 0) return
                offset += written
            }
        }
    }

    @SuppressLint("MissingPermission")
    fun startCapture() {
        if (isCapturing) return
        activateAudioRoute()
        ensurePlaybackLoop()

        val minBuf = AudioRecord.getMinBufferSize(
            INPUT_SAMPLE_RATE,
            AudioFormat.CHANNEL_IN_MONO,
            AudioFormat.ENCODING_PCM_16BIT
        )
        val bufSize = maxOf(minBuf * 2, CHUNK_BYTES * 4)
        val source = if (usingCommRoute) {
            MediaRecorder.AudioSource.VOICE_COMMUNICATION
        } else {
            MediaRecorder.AudioSource.VOICE_RECOGNITION
        }

        val recorder = AudioRecord(
            source,
            INPUT_SAMPLE_RATE,
            AudioFormat.CHANNEL_IN_MONO,
            AudioFormat.ENCODING_PCM_16BIT,
            bufSize
        )
        if (recorder.state != AudioRecord.STATE_INITIALIZED) {
            Log.e(TAG, "Watch AudioRecord init failed")
            recorder.release()
            releaseAudioRoute()
            return
        }

        val sessionId = recorder.audioSessionId
        recordSessionId = sessionId

        synchronized(playLock) {
            audioTrack?.let {
                runCatching {
                    it.stop()
                    it.release()
                }
                audioTrack = null
            }
        }

        if (AcousticEchoCanceler.isAvailable()) {
            aec = runCatching {
                AcousticEchoCanceler.create(sessionId)?.apply { enabled = true }
            }.getOrNull()
        }
        if (NoiseSuppressor.isAvailable()) {
            ns = runCatching {
                NoiseSuppressor.create(sessionId)?.apply { enabled = true }
            }.getOrNull()
        }

        audioRecord = recorder
        isCapturing = true
        recorder.startRecording()

        captureJob = scope.launch(Dispatchers.IO) {
            val buf = ByteArray(CHUNK_BYTES)
            while (isActive && isCapturing) {
                val read = recorder.read(buf, 0, buf.size)
                if (read > 0) {
                    val chunk = if (read == buf.size) buf.copyOf() else buf.copyOf(read)
                    onAmplitude(computeRmsNormalized(chunk))
                    onMicPcmChunk(chunk)
                }
            }
        }
    }

    fun stopCapture() {
        isCapturing = false
        captureJob?.cancel()
        captureJob = null
        interruptPlayback()
        runCatching { aec?.release() }
        aec = null
        runCatching { ns?.release() }
        ns = null
        runCatching {
            audioRecord?.stop()
            audioRecord?.release()
        }
        audioRecord = null
        recordSessionId = AudioManager.AUDIO_SESSION_ID_GENERATE
        releaseAudioRoute()
        onAmplitude(0f)
    }

    fun playPcm24k(pcmBytes: ByteArray) {
        if (pcmBytes.isEmpty()) return
        ensurePlaybackLoop()
        val gen = playbackGen.get()
        if (!playbackQueue.offer(QueuedAudio(gen, pcmBytes))) {
            playbackQueue.poll()
            playbackQueue.offer(QueuedAudio(gen, pcmBytes))
        }
    }

    fun interruptPlayback() {
        playbackGen.incrementAndGet()
        playbackQueue.clear()
        synchronized(playLock) {
            val track = audioTrack ?: return
            runCatching {
                track.pause()
                track.flush()
            }
        }
        onAmplitude(0f)
    }

    private fun ensureAudioTrack(): AudioTrack? {
        audioTrack?.let { if (it.state == AudioTrack.STATE_INITIALIZED) return it }
        val minBuf = AudioTrack.getMinBufferSize(
            OUTPUT_SAMPLE_RATE,
            AudioFormat.CHANNEL_OUT_MONO,
            AudioFormat.ENCODING_PCM_16BIT
        )
        val builder = AudioTrack.Builder()
            .setAudioAttributes(
                AudioAttributes.Builder()
                    .setUsage(audioTrackUsage)
                    .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH)
                    .build()
            )
            .setAudioFormat(
                AudioFormat.Builder()
                    .setEncoding(AudioFormat.ENCODING_PCM_16BIT)
                    .setSampleRate(OUTPUT_SAMPLE_RATE)
                    .setChannelMask(AudioFormat.CHANNEL_OUT_MONO)
                    .build()
            )
            .setBufferSizeInBytes(maxOf(minBuf * 2, 12_288))
            .setTransferMode(AudioTrack.MODE_STREAM)

        if (usingCommRoute && recordSessionId != AudioManager.AUDIO_SESSION_ID_GENERATE) {
            builder.setSessionId(recordSessionId)
        }

        val track = builder.build()
        if (track.state != AudioTrack.STATE_INITIALIZED) {
            track.release()
            return null
        }
        audioTrack = track
        return track
    }

    private fun computeRmsNormalized(pcm16Le: ByteArray): Float {
        if (pcm16Le.size < 2) return 0f
        val bb = ByteBuffer.wrap(pcm16Le).order(ByteOrder.LITTLE_ENDIAN)
        val samples = pcm16Le.size / 2
        var sumSq = 0.0
        for (i in 0 until samples) {
            val s = bb.short.toDouble() / 32768.0
            sumSq += s * s
        }
        val rms = sqrt(sumSq / samples).toFloat()
        return min(1f, rms * 4.5f)
    }

    companion object {
        private const val TAG = "JarvisWearAudio"
        private const val INPUT_SAMPLE_RATE = 16_000
        private const val OUTPUT_SAMPLE_RATE = 24_000
        private const val CHUNK_BYTES = 2_560
        private const val PLAY_SLICE_BYTES = 1_920
    }
}
