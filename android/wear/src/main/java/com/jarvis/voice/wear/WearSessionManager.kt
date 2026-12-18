package com.jarvis.voice.wear

import android.content.Context
import android.os.Build
import android.os.PowerManager
import android.os.VibrationEffect
import android.os.Vibrator
import android.os.VibratorManager
import android.util.Log
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import org.json.JSONObject

data class WearUiState(
    val hasToken: Boolean = false,
    val connected: Boolean = false,
    val liveActive: Boolean = false,
    val voiceState: String = "idle", // idle, connecting, listening, speaking, building, thinking, error
    val routeLabel: String = "",
    val detail: String = "Tippe auf den Arc-Reactor",
    val amplitude: Float = 0f,
    val lastSpeaker: String = "",
    val lastTranscript: String = ""
)

class WearSessionManager private constructor(private val appContext: Context) : WearSocketListener {

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
    private val prefs = WearPrefs(appContext)

    private val _ui = MutableStateFlow(
        WearUiState(
            hasToken = prefs.bridgeToken.isNotBlank(),
            detail = if (prefs.bridgeToken.isNotBlank()) "Tippe zum Sprechen" else "Synchronisiere mit Pixel…"
        )
    )
    val ui: StateFlow<WearUiState> = _ui.asStateFlow()

    private val wsClient = WearWebSocketClient(this)
    private val audioEngine = WearVoiceAudioEngine(
        context = appContext,
        scope = scope,
        onMicPcmChunk = { chunk -> wsClient.sendAudioChunk(chunk) },
        onAmplitude = { amp -> _ui.update { it.copy(amplitude = amp) } }
    )

    @Volatile
    private var pendingAutoStart = false
    private var liveWakeLock: PowerManager.WakeLock? = null
    private var lastTranscriptRole: String? = null

    private fun vibrateClick(strong: Boolean = false) {
        runCatching {
            val vib = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
                (appContext.getSystemService(Context.VIBRATOR_MANAGER_SERVICE) as VibratorManager).defaultVibrator
            } else {
                @Suppress("DEPRECATION")
                appContext.getSystemService(Context.VIBRATOR_SERVICE) as Vibrator
            }
            val effect = if (strong) {
                VibrationEffect.createOneShot(45, VibrationEffect.DEFAULT_AMPLITUDE)
            } else {
                VibrationEffect.createPredefined(VibrationEffect.EFFECT_CLICK)
            }
            vib.vibrate(effect)
        }
    }

    private fun acquireWakeLock() {
        if (liveWakeLock?.isHeld == true) return
        runCatching {
            val pm = appContext.getSystemService(Context.POWER_SERVICE) as PowerManager
            liveWakeLock = pm.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "jarvis:wear_live").apply {
                setReferenceCounted(false)
                acquire(15 * 60 * 1000L)
            }
        }
    }

    private fun releaseWakeLock() {
        runCatching {
            if (liveWakeLock?.isHeld == true) liveWakeLock?.release()
        }
        liveWakeLock = null
    }

    fun onConfigUpdated() {
        val hasTok = prefs.bridgeToken.isNotBlank()
        _ui.update {
            it.copy(
                hasToken = hasTok,
                detail = if (hasTok) "Synchronisiert – verbinde…" else "Kein Token vom Handy"
            )
        }
        if (hasTok) {
            connect()
        }
    }

    fun requestSyncFromPhone() {
        _ui.update { it.copy(detail = "Synchronisiere vom Handy…") }
        WearConfigHelper.syncFromPhone(appContext)
    }

    fun connect() {
        val token = prefs.bridgeToken
        if (token.isBlank()) {
            _ui.update {
                it.copy(
                    hasToken = false,
                    connected = false,
                    voiceState = "idle",
                    detail = "Öffne J.A.R.V.I.S. am Handy"
                )
            }
            WearConfigHelper.syncFromPhone(appContext)
            return
        }
        _ui.update {
            it.copy(
                hasToken = true,
                voiceState = "connecting",
                detail = "Verbinde…"
            )
        }
        wsClient.connectWithFailover(prefs.serverUrl, prefs.externalUrl, token)
    }

    fun onOrbTapped() {
        vibrateClick()
        if (!prefs.bridgeToken.isNotBlank()) {
            requestSyncFromPhone()
            return
        }
        if (_ui.value.liveActive) {
            stopVoiceSession()
        } else {
            startOrConnectAndStart()
        }
    }

    fun startOrConnectAndStart() {
        if (prefs.bridgeToken.isBlank()) {
            pendingAutoStart = true
            requestSyncFromPhone()
            return
        }
        if (_ui.value.liveActive) return
        if (_ui.value.connected) {
            startVoiceSession()
        } else {
            pendingAutoStart = true
            connect()
        }
    }

    private fun startVoiceSession() {
        acquireWakeLock()
        WearVoiceService.start(appContext)
        _ui.update {
            it.copy(
                liveActive = true,
                voiceState = "connecting",
                detail = "Starte J.A.R.V.I.S.…"
            )
        }
        wsClient.sendStartLive()
        audioEngine.startCapture()
    }

    fun stopVoiceSession() {
        pendingAutoStart = false
        releaseWakeLock()
        audioEngine.stopCapture()
        if (_ui.value.liveActive) {
            wsClient.sendStopLive()
        }
        WearVoiceService.stop(appContext)
        _ui.update {
            it.copy(
                liveActive = false,
                voiceState = "idle",
                amplitude = 0f,
                detail = "Standby – tippe zum Sprechen"
            )
        }
    }

    fun disconnectIfIdle() {
        if (!_ui.value.liveActive) {
            wsClient.disconnect()
            _ui.update {
                it.copy(
                    connected = false,
                    voiceState = "idle",
                    detail = if (prefs.bridgeToken.isNotBlank()) "Tippe zum Sprechen" else "Sync vom Handy nötig"
                )
            }
        }
    }

    // --- WearSocketListener ---

    override fun onConnected(routeLabel: String) {
        _ui.update {
            it.copy(
                connected = true,
                routeLabel = routeLabel,
                voiceState = "idle",
                detail = "Bereit ($routeLabel)"
            )
        }
        if (pendingAutoStart) {
            pendingAutoStart = false
            startVoiceSession()
        }
    }

    override fun onDisconnected(reason: String) {
        Log.w(TAG, "Watch disconnected: $reason")
        releaseWakeLock()
        audioEngine.stopCapture()
        WearVoiceService.stop(appContext)
        _ui.update {
            it.copy(
                connected = false,
                liveActive = false,
                voiceState = "error",
                amplitude = 0f,
                detail = reason.take(40)
            )
        }
    }

    override fun onAudioBytes(pcm24k: ByteArray) {
        audioEngine.playPcm24k(pcm24k)
    }

    override fun onJsonMessage(json: JSONObject) {
        when (json.optString("type")) {
            "status" -> {
                val state = json.optString("state", "idle")
                val detail = json.optString("detail", "")
                val stillLive = _ui.value.liveActive && state !in setOf("idle", "fallback", "error")
                if (stillLive && state == "listening" && _ui.value.voiceState == "connecting") {
                    vibrateClick(strong = true)
                }
                if (!stillLive && audioEngine.isCapturing) {
                    releaseWakeLock()
                    audioEngine.stopCapture()
                    WearVoiceService.stop(appContext)
                }
                _ui.update {
                    it.copy(
                        voiceState = state,
                        liveActive = stillLive,
                        detail = when (state) {
                            "listening" -> "Hört zu…"
                            "speaking" -> "J.A.R.V.I.S. spricht"
                            "building" -> "Werkbank arbeitet…"
                            "thinking" -> "Denkt nach…"
                            "idle" -> "Tippe zum Sprechen"
                            else -> detail.ifBlank { it.detail }
                        }
                    )
                }
            }

            "transcript" -> {
                val role = json.optString("role", "assistant")
                val text = json.optString("text", "")
                val isFinal = json.optBoolean("final", false)
                if (text.isNotEmpty()) {
                    _ui.update { st ->
                        val speaker = if (role == "user") "DU" else "J.A.R.V.I.S."
                        val merged = if (lastTranscriptRole == role) {
                            (st.lastTranscript + text).takeLast(140)
                        } else {
                            text.trimStart().takeLast(140)
                        }
                        lastTranscriptRole = if (isFinal) null else role
                        st.copy(lastSpeaker = speaker, lastTranscript = merged)
                    }
                }
            }

            "audio_interrupt" -> {
                audioEngine.interruptPlayback()
            }
        }
    }

    companion object {
        private const val TAG = "JarvisWearSession"

        @Volatile
        private var instance: WearSessionManager? = null

        fun getInstance(context: Context): WearSessionManager {
            return instance ?: synchronized(this) {
                instance ?: WearSessionManager(context.applicationContext).also { instance = it }
            }
        }
    }
}
