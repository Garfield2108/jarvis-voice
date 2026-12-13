package com.jarvis.voice.audio

import ai.onnxruntime.OnnxTensor
import ai.onnxruntime.OrtEnvironment
import ai.onnxruntime.OrtSession
import ai.onnxruntime.TensorInfo
import android.content.Context
import android.util.Log
import java.nio.FloatBuffer
import kotlin.math.min

/**
 * Pure Kotlin ONNX Runtime implementation of dscripka/openWakeWord for `hey_jarvis_v0.1.onnx`.
 *
 * Pipeline (16 kHz, 16-bit mono PCM, 80 ms / 1280-sample chunks):
 *   1. Raw PCM int16 (as float32, NOT normalized) with 480-sample lookback -> melspectrogram.onnx
 *   2. Mel transform: x / 10f + 2f -> rolling 76 x 32 melspectrogram buffer
 *   3. Last 76 x 32 mel window as [1, 76, 32, 1] -> embedding_model.onnx -> [96] float embedding
 *   4. Rolling [nFrames, 96] embedding buffer (typically 16 x 96) -> hey_jarvis_v0.1.onnx -> score
 */
class OpenWakeWordEngine(context: Context) : AutoCloseable {

    private val env: OrtEnvironment = OrtEnvironment.getEnvironment()
    private val melSession: OrtSession
    private val embSession: OrtSession
    private val wakeSession: OrtSession

    private val melInputName: String
    private val embInputName: String
    private val wakeInputName: String
    private val wakeFramesRequired: Int

    // Rolling raw audio buffer (lookback 480 + chunk 1280 = 1760 samples)
    private val rawLookback = ShortArray(LOOKBACK_SAMPLES)
    private var hasLookback = false

    // Rolling melspectrogram buffer: MEL_WINDOW (76) x MEL_BINS (32)
    private val melBuffer = Array(MEL_WINDOW) { FloatArray(MEL_BINS) { 1.0f } }
    private var melFramesFilled = 0

    // Rolling embedding feature buffer: wakeFramesRequired (16) x EMB_DIM (96)
    private val featureBuffer: Array<FloatArray>
    private var featureFramesFilled = 0

    init {
        val opts = OrtSession.SessionOptions().apply {
            setIntraOpNumThreads(2)
            setInterOpNumThreads(1)
        }
        val melBytes = context.assets.open(MEL_ASSET).use { it.readBytes() }
        val embBytes = context.assets.open(EMB_ASSET).use { it.readBytes() }
        val wakeBytes = context.assets.open(WAKE_ASSET).use { it.readBytes() }

        melSession = env.createSession(melBytes, opts)
        embSession = env.createSession(embBytes, opts)
        wakeSession = env.createSession(wakeBytes, opts)

        melInputName = melSession.inputNames.first()
        embInputName = embSession.inputNames.first()
        wakeInputName = wakeSession.inputNames.first()

        val wakeInfo = wakeSession.inputInfo[wakeInputName]?.info as? TensorInfo
        val shape = wakeInfo?.shape
        wakeFramesRequired = if (shape != null && shape.size >= 2 && shape[1] > 0) {
            shape[1].toInt()
        } else {
            16
        }
        featureBuffer = Array(wakeFramesRequired) { FloatArray(EMB_DIM) }
        Log.i(TAG, "Loaded openWakeWord models (wakeFrames=$wakeFramesRequired)")
    }

    fun reset() {
        rawLookback.fill(0)
        hasLookback = false
        for (row in melBuffer) row.fill(1.0f)
        melFramesFilled = 0
        for (row in featureBuffer) row.fill(0.0f)
        featureFramesFilled = 0
    }

    /**
     * Feeds exactly CHUNK_SAMPLES (1280 = 80ms @ 16kHz) of 16-bit PCM audio.
     * Returns probability in [0f, 1f] that "Hey Jarvis" was spoken.
     */
    fun processChunk(pcm1280: ShortArray): Float {
        require(pcm1280.size == CHUNK_SAMPLES) { "Expected $CHUNK_SAMPLES samples, got ${pcm1280.size}" }

        // 1. Build 1760-sample float32 buffer (int16 values directly as float32, matching openWakeWord)
        val totalLen = LOOKBACK_SAMPLES + CHUNK_SAMPLES
        val audioFloat = FloatArray(totalLen)
        if (hasLookback) {
            for (i in 0 until LOOKBACK_SAMPLES) {
                audioFloat[i] = rawLookback[i].toFloat()
            }
        }
        for (i in 0 until CHUNK_SAMPLES) {
            audioFloat[LOOKBACK_SAMPLES + i] = pcm1280[i].toFloat()
        }
        // Save last 480 samples as next lookback
        System.arraycopy(pcm1280, CHUNK_SAMPLES - LOOKBACK_SAMPLES, rawLookback, 0, LOOKBACK_SAMPLES)
        hasLookback = true

        // 2. Run melspectrogram.onnx -> shape [1, 1, T, 32] or [1, T, 32]
        val newMelFrames = runMelSpectrogram(audioFloat)
        if (newMelFrames.isEmpty()) return 0f

        appendMelFrames(newMelFrames)
        if (melFramesFilled < MEL_WINDOW) return 0f

        // 3. Run embedding_model.onnx on [1, 76, 32, 1] -> [96]
        val embedding = runEmbedding(melBuffer)
        appendFeatureFrame(embedding)
        if (featureFramesFilled < wakeFramesRequired) return 0f

        // 4. Run hey_jarvis_v0.1.onnx on [1, wakeFramesRequired, 96] -> scalar score
        return runWakeClassifier(featureBuffer)
    }

    private fun runMelSpectrogram(audioFloat: FloatArray): List<FloatArray> {
        val tensor = OnnxTensor.createTensor(
            env,
            FloatBuffer.wrap(audioFloat),
            longArrayOf(1L, audioFloat.size.toLong())
        )
        tensor.use { t ->
            melSession.run(mapOf(melInputName to t)).use { res ->
                val outTensor = res[0] as OnnxTensor
                val buf = outTensor.floatBuffer
                val totalFloats = buf.remaining()
                val frameCount = totalFloats / MEL_BINS
                val frames = ArrayList<FloatArray>(frameCount)
                for (f in 0 until frameCount) {
                    val row = FloatArray(MEL_BINS)
                    for (b in 0 until MEL_BINS) {
                        // openWakeWord calibration transform: spec / 10 + 2
                        row[b] = buf.get() / 10.0f + 2.0f
                    }
                    frames.add(row)
                }
                return frames
            }
        }
    }

    private fun appendMelFrames(newFrames: List<FloatArray>) {
        val n = newFrames.size
        if (n >= MEL_WINDOW) {
            val start = n - MEL_WINDOW
            for (i in 0 until MEL_WINDOW) {
                System.arraycopy(newFrames[start + i], 0, melBuffer[i], 0, MEL_BINS)
            }
            melFramesFilled = MEL_WINDOW
            return
        }
        // Shift left by n
        for (i in 0 until MEL_WINDOW - n) {
            System.arraycopy(melBuffer[i + n], 0, melBuffer[i], 0, MEL_BINS)
        }
        for (i in 0 until n) {
            System.arraycopy(newFrames[i], 0, melBuffer[MEL_WINDOW - n + i], 0, MEL_BINS)
        }
        melFramesFilled = min(MEL_WINDOW, melFramesFilled + n)
    }

    private fun runEmbedding(mel76x32: Array<FloatArray>): FloatArray {
        val flat = FloatArray(MEL_WINDOW * MEL_BINS)
        var idx = 0
        for (r in 0 until MEL_WINDOW) {
            val row = mel76x32[r]
            System.arraycopy(row, 0, flat, idx, MEL_BINS)
            idx += MEL_BINS
        }
        val tensor = OnnxTensor.createTensor(
            env,
            FloatBuffer.wrap(flat),
            longArrayOf(1L, MEL_WINDOW.toLong(), MEL_BINS.toLong(), 1L)
        )
        tensor.use { t ->
            embSession.run(mapOf(embInputName to t)).use { res ->
                val outTensor = res[0] as OnnxTensor
                val buf = outTensor.floatBuffer
                val emb = FloatArray(EMB_DIM)
                val count = min(EMB_DIM, buf.remaining())
                for (i in 0 until count) {
                    emb[i] = buf.get()
                }
                return emb
            }
        }
    }

    private fun appendFeatureFrame(emb: FloatArray) {
        for (i in 0 until wakeFramesRequired - 1) {
            System.arraycopy(featureBuffer[i + 1], 0, featureBuffer[i], 0, EMB_DIM)
        }
        System.arraycopy(emb, 0, featureBuffer[wakeFramesRequired - 1], 0, EMB_DIM)
        featureFramesFilled = min(wakeFramesRequired, featureFramesFilled + 1)
    }

    private fun runWakeClassifier(features: Array<FloatArray>): Float {
        val flat = FloatArray(wakeFramesRequired * EMB_DIM)
        var idx = 0
        for (i in 0 until wakeFramesRequired) {
            System.arraycopy(features[i], 0, flat, idx, EMB_DIM)
            idx += EMB_DIM
        }
        val tensor = OnnxTensor.createTensor(
            env,
            FloatBuffer.wrap(flat),
            longArrayOf(1L, wakeFramesRequired.toLong(), EMB_DIM.toLong())
        )
        tensor.use { t ->
            wakeSession.run(mapOf(wakeInputName to t)).use { res ->
                val outTensor = res[0] as OnnxTensor
                val buf = outTensor.floatBuffer
                return if (buf.hasRemaining()) buf.get() else 0f
            }
        }
    }

    override fun close() {
        runCatching { wakeSession.close() }
        runCatching { embSession.close() }
        runCatching { melSession.close() }
    }

    companion object {
        private const val TAG = "OpenWakeWord"
        const val SAMPLE_RATE = 16_000
        const val CHUNK_SAMPLES = 1_280 // 80 ms @ 16 kHz
        private const val LOOKBACK_SAMPLES = 480 // 30 ms (160 * 3)
        private const val MEL_WINDOW = 76
        private const val MEL_BINS = 32
        private const val EMB_DIM = 96

        const val MEL_ASSET = "melspectrogram.onnx"
        const val EMB_ASSET = "embedding_model.onnx"
        const val WAKE_ASSET = "hey_jarvis_v0.1.onnx"

        fun modelsPresent(context: Context): Boolean {
            return runCatching {
                val files = context.assets.list("")?.toSet() ?: emptySet()
                MEL_ASSET in files && EMB_ASSET in files && WAKE_ASSET in files
            }.getOrDefault(false)
        }
    }
}
