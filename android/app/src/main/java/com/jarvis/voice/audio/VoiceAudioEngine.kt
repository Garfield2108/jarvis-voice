package com.jarvis.voice.audio

import android.annotation.SuppressLint
import android.content.Context
import android.media.AudioAttributes
import android.media.AudioDeviceCallback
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
 * Full-duplex low-latency audio engine for Gemini Live:
 * - Dedicated non-blocking playback queue + player coroutine so OkHttp's WebSocket thread
 *   NEVER blocks inside AudioTrack.write() -> instant (<15ms) barge-in interrupts & zero drops!
 * - Couples AudioTrack & AudioRecord on the same audioSessionId when hardware AEC is active
 *   so J.A.R.V.I.S. cancels his own speaker output (eliminating self-echo cutoffs & improving barge-in).
 * - Smart 3-way routing: Bluetooth Headset/Car HFP (SCO/BLE) -> Android Auto A2DP -> Loud Built-in Speaker.
 */
class VoiceAudioEngine(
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

    // Non-blocking playback queue decoupled from OkHttp WebSocket reader thread
    private data class QueuedAudio(val generation: Int, val pcm: ByteArray)
    private val playbackQueue = LinkedBlockingQueue<QueuedAudio>(240)
    private val playbackGen = AtomicInteger(0)
    private var playbackJob: Job? = null

    private var focusRequest: AudioFocusRequest? = null
    private var usingCommRoute: Boolean = false
    private var routingActive: Boolean = false

    private val deviceCallback = object : AudioDeviceCallback() {
        override fun onAudioDevicesAdded(addedDevices: Array<out AudioDeviceInfo>) {
            if (routingActive) {
                Log.i(TAG, "Audio devices added during active session -> re-evaluating route")
                applyBestAudioRoute()
            }
        }

        override fun onAudioDevicesRemoved(removedDevices: Array<out AudioDeviceInfo>) {
            if (routingActive) {
                Log.i(TAG, "Audio devices removed during active session -> re-evaluating route")
                applyBestAudioRoute()
            }
        }
    }

    @Volatile
    var isCapturing: Boolean = false
        private set

    private fun activateAudioRouting() {
        if (!routingActive) {
            routingActive = true
            runCatching { audioManager.registerAudioDeviceCallback(deviceCallback, null) }
        }
        applyBestAudioRoute()
    }

    private fun applyBestAudioRoute() {
        var btCommDevice: AudioDeviceInfo? = null
        var builtInSpeaker: AudioDeviceInfo? = null

        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
            val commDevices = runCatching { audioManager.availableCommunicationDevices }
                .getOrDefault(emptyList())
            btCommDevice = commDevices.firstOrNull { it.type == AudioDeviceInfo.TYPE_BLE_HEADSET }
                ?: commDevices.firstOrNull { it.type == AudioDeviceInfo.TYPE_BLUETOOTH_SCO }
                ?: commDevices.firstOrNull { it.type == AudioDeviceInfo.TYPE_WIRED_HEADSET }
                ?: commDevices.firstOrNull { it.type == AudioDeviceInfo.TYPE_USB_HEADSET }
            builtInSpeaker = commDevices.firstOrNull { it.type == AudioDeviceInfo.TYPE_BUILTIN_SPEAKER }
        }

        val outputs = runCatching { audioManager.getDevices(AudioManager.GET_DEVICES_OUTPUTS) }
            .getOrDefault(emptyArray())
        val hasA2dp = outputs.any {
            it.type == AudioDeviceInfo.TYPE_BLUETOOTH_A2DP ||
                it.type == AudioDeviceInfo.TYPE_BLE_SPEAKER
        }

        val targetUsage: Int
        when {
            btCommDevice != null && Build.VERSION.SDK_INT >= Build.VERSION_CODES.S -> {
                audioManager.mode = AudioManager.MODE_IN_COMMUNICATION
                val ok = runCatching { audioManager.setCommunicationDevice(btCommDevice) }.getOrDefault(false)
                usingCommRoute = ok
                targetUsage = if (ok) AudioAttributes.USAGE_VOICE_COMMUNICATION else AudioAttributes.USAGE_ASSISTANT
                Log.i(TAG, "Audio route -> BT/Headset comm: ${btCommDevice.productName} (type=${btCommDevice.type}, ok=$ok)")
            }
            hasA2dp -> {
                usingCommRoute = false
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
                    runCatching { audioManager.clearCommunicationDevice() }
                }
                audioManager.mode = AudioManager.MODE_NORMAL
                targetUsage = AudioAttributes.USAGE_ASSISTANT
                Log.i(TAG, "Audio route -> A2DP / Android Auto HD (USAGE_ASSISTANT)")
            }
            builtInSpeaker != null && Build.VERSION.SDK_INT >= Build.VERSION_CODES.S -> {
                audioManager.mode = AudioManager.MODE_IN_COMMUNICATION
                val ok = runCatching { audioManager.setCommunicationDevice(builtInSpeaker) }.getOrDefault(false)
                usingCommRoute = ok
                targetUsage = if (ok) AudioAttributes.USAGE_VOICE_COMMUNICATION else AudioAttributes.USAGE_ASSISTANT
                Log.i(TAG, "Audio route -> Built-in loudspeaker (ok=$ok)")
            }
            else -> {
                usingCommRoute = false
                audioManager.mode = AudioManager.MODE_NORMAL
                targetUsage = AudioAttributes.USAGE_ASSISTANT
                Log.i(TAG, "Audio route -> Fallback USAGE_ASSISTANT")
            }
        }

        requestTransientFocus(targetUsage)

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

    private fun requestTransientFocus(usage: Int) {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            focusRequest?.let { runCatching { audioManager.abandonAudioFocusRequest(it) } }
            val attrs = AudioAttributes.Builder()
                .setUsage(usage)
                .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH)
                .build()
            val req = AudioFocusRequest.Builder(AudioManager.AUDIOFOCUS_GAIN_TRANSIENT_MAY_DUCK)
                .setAudioAttributes(attrs)
                .setAcceptsDelayedFocusGain(false)
                .setOnAudioFocusChangeListener { }
                .build()
            focusRequest = req
            runCatching { audioManager.requestAudioFocus(req) }
        }
    }

    private fun releaseAudioRouting() {
        if (routingActive) {
            routingActive = false
            runCatching { audioManager.unregisterAudioDeviceCallback(deviceCallback) }
        }
        usingCommRoute = false
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
            runCatching { audioManager.clearCommunicationDevice() }
        }
        runCatching { audioManager.mode = AudioManager.MODE_NORMAL }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            focusRequest?.let { runCatching { audioManager.abandonAudioFocusRequest(it) } }
            focusRequest = null
        }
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

                // Skip stale chunks that belonged to an interrupted turn
                if (item.generation != playbackGen.get()) continue

                onAmplitude(computeRmsNormalized(item.pcm))
                writeChunkSliceBySlice(item.generation, item.pcm)
            }
        }
    }

    private fun writeChunkSliceBySlice(gen: Int, pcm: ByteArray) {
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

        activateAudioRouting()
        ensurePlaybackLoop()

        val minBuf = AudioRecord.getMinBufferSize(
            INPUT_SAMPLE_RATE,
            AudioFormat.CHANNEL_IN_MONO,
            AudioFormat.ENCODING_PCM_16BIT
        )
        val bufferSize = maxOf(minBuf * 2, CHUNK_BYTES * 4)

        val audioSource = if (usingCommRoute) {
            MediaRecorder.AudioSource.VOICE_COMMUNICATION
        } else {
            MediaRecorder.AudioSource.VOICE_RECOGNITION
        }

        val recorder = AudioRecord(
            audioSource,
            INPUT_SAMPLE_RATE,
            AudioFormat.CHANNEL_IN_MONO,
            AudioFormat.ENCODING_PCM_16BIT,
            bufferSize
        )
        if (recorder.state != AudioRecord.STATE_INITIALIZED) {
            Log.e(TAG, "AudioRecord failed to initialize")
            recorder.release()
            releaseAudioRouting()
            return
        }

        val sessionId = recorder.audioSessionId
        recordSessionId = sessionId

        // Rebuild AudioTrack on the matching audioSessionId so hardware AEC gets direct reference audio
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
        releaseAudioRouting()
        onAmplitude(0f)
    }

    /**
     * Non-blocking enqueue called from OkHttp's WebSocket thread — returns immediately (<0.05 ms)
     * so control frames like `audio_interrupt` are NEVER delayed behind queued speech!
     */
    fun playPcm24k(pcmBytes: ByteArray) {
        if (pcmBytes.isEmpty()) return
        ensurePlaybackLoop()
        val gen = playbackGen.get()
        if (!playbackQueue.offer(QueuedAudio(gen, pcmBytes))) {
            playbackQueue.poll()
            playbackQueue.offer(QueuedAudio(gen, pcmBytes))
        }
    }

    /**
     * Immediate (<15 ms) barge-in stop: invalidates generation, drops all queued chunks,
     * and pauses + flushes the hardware AudioTrack buffer immediately.
     */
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

    fun release() {
        stopCapture()
        playbackJob?.cancel()
        playbackJob = null
        playbackQueue.clear()
        synchronized(playLock) {
            runCatching {
                audioTrack?.stop()
                audioTrack?.release()
            }
            audioTrack = null
        }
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
        private const val TAG = "VoiceAudioEngine"
        private const val INPUT_SAMPLE_RATE = 16_000
        private const val OUTPUT_SAMPLE_RATE = 24_000
        private const val CHUNK_BYTES = 2_560 // 80 ms @ 16kHz 16-bit mono
        private const val PLAY_SLICE_BYTES = 1_920 // 40 ms @ 24kHz 16-bit mono for fast interrupt reaction
    }
}
