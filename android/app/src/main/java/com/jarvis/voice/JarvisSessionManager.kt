package com.jarvis.voice

import android.content.Context
import android.media.AudioManager
import android.media.ToneGenerator
import android.net.ConnectivityManager
import android.net.Network
import android.os.PowerManager
import android.util.Log
import com.jarvis.voice.audio.FallbackVoiceEngine
import com.jarvis.voice.audio.OpenWakeWordEngine
import com.jarvis.voice.audio.VoiceAudioEngine
import com.jarvis.voice.data.JarvisPrefs
import com.jarvis.voice.net.JarvisSocketListener
import com.jarvis.voice.net.JarvisWebSocketClient
import com.jarvis.voice.service.WakeWordService
import com.jarvis.voice.wear.WearConfigSync
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import org.json.JSONObject

data class BudgetUi(
    val month: String = "",
    val spentUsd: Double = 0.0,
    val limitUsd: Double = 8.50,
    val pct: Double = 0.0,
    val warn: Boolean = false,
    val capped: Boolean = false,
    val freeTierMode: Boolean = true,
    val totalTokens: Long = 0L
)

data class FeedItem(
    val id: Long = System.nanoTime(),
    val kind: String, // user, assistant, tool, output, error, system, file
    val title: String,
    val body: String,
    val downloadUrl: String? = null
)

data class PendingApproval(
    val approvalId: String,
    val action: String,
    val reason: String
)

data class JarvisUiState(
    val connected: Boolean = false,
    val voiceState: String = "idle", // idle, connecting, listening, thinking, speaking, building, fallback, error
    val mode: String = "live",       // live or fallback
    val model: String = "",
    val detail: String = "Tippe auf den Arc-Reactor oder sage „Hey Jarvis“",
    val amplitude: Float = 0f,
    val liveSessionActive: Boolean = false,
    val wakeWordEnabled: Boolean = false,
    val wakeModelsPresent: Boolean = false,
    val wakeThreshold: Float = JarvisPrefs.DEFAULT_WAKE_THRESHOLD,
    val wakeLastScore: Float = 0f,
    val wakePeakScore: Float = 0f,
    val wakeRms: Int = 0,
    val batteryOptimizationIgnored: Boolean = true,
    val preferFallback: Boolean = false,
    val serverUrl: String = JarvisPrefs.DEFAULT_SERVER_URL,
    val externalUrl: String = JarvisPrefs.DEFAULT_EXTERNAL_URL,
    val routeLabel: String = "",
    val bridgeToken: String = "",
    val budget: BudgetUi = BudgetUi(),
    val feed: List<FeedItem> = emptyList(),
    val pendingApproval: PendingApproval? = null
)

/**
 * Application-scoped singleton managing the WebSocket, full-duplex audio, and state.
 * Shared between WakeWordService (background hands-free operation) and MainActivity (HUD UI),
 * so "Hey Jarvis" works completely hands-free even when the app is in the background or screen is locked!
 */
class JarvisSessionManager private constructor(private val appContext: Context) : JarvisSocketListener {

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
    private val prefs = JarvisPrefs(appContext)

    private val _ui = MutableStateFlow(
        JarvisUiState(
            serverUrl = prefs.serverUrl,
            externalUrl = prefs.externalUrl,
            bridgeToken = prefs.bridgeToken,
            wakeWordEnabled = prefs.wakeWordEnabled && WakeWordService.isRunning,
            wakeModelsPresent = OpenWakeWordEngine.modelsPresent(appContext),
            wakeThreshold = prefs.wakeWordThreshold,
            batteryOptimizationIgnored = checkBatteryOptimizationIgnored(appContext),
            preferFallback = prefs.preferFallbackMode
        )
    )
    val ui: StateFlow<JarvisUiState> = _ui.asStateFlow()

    private val wsClient = JarvisWebSocketClient(this)

    private val audioEngine = VoiceAudioEngine(
        context = appContext,
        scope = scope,
        onMicPcmChunk = { chunk -> wsClient.sendAudioChunk(chunk) },
        onAmplitude = { amp -> _ui.update { it.copy(amplitude = amp) } }
    )

    private val fallbackEngine = FallbackVoiceEngine(
        context = appContext,
        onRecognizedText = { text -> sendTextPrompt(text) },
        onListeningChanged = { listening ->
            _ui.update {
                it.copy(
                    voiceState = if (listening) "listening" else "idle",
                    detail = if (listening) "Höre zu (0-€-Modus)…" else "Bereit"
                )
            }
            if (!listening && _ui.value.wakeWordEnabled) {
                WakeWordService.resumeMic(appContext)
            }
        },
        onError = { err -> appendFeed("error", "SPRACHERKENNUNG", err) }
    )

    @Volatile
    private var pendingAutoStartLive = false
    @Volatile
    private var liveStartRequestedAtMs = 0L
    @Volatile
    private var wakeTriggeredAtMs = 0L
    private var reconnectAttempt = 0
    private var reconnectJob: Job? = null
    private var liveWakeLock: PowerManager.WakeLock? = null

    private val networkCallback = object : ConnectivityManager.NetworkCallback() {
        override fun onAvailable(network: Network) {
            scope.launch {
                if (!_ui.value.connected && prefs.bridgeToken.isNotBlank()) {
                    Log.i(TAG, "Network available -> fast reconnect")
                    reconnectAttempt = 0
                    connect()
                }
            }
        }
    }

    init {
        runCatching {
            val cm = appContext.getSystemService(Context.CONNECTIVITY_SERVICE) as ConnectivityManager
            cm.registerDefaultNetworkCallback(networkCallback)
        }
        if (prefs.bridgeToken.isNotBlank()) {
            WearConfigSync.pushCurrentPrefs(appContext)
            connect()
        }
    }

    fun refreshBatteryOptimizationState() {
        val ignored = checkBatteryOptimizationIgnored(appContext)
        _ui.update { it.copy(batteryOptimizationIgnored = ignored) }
    }

    private fun acquireLiveWakeLock() {
        if (liveWakeLock?.isHeld == true) return
        val pm = appContext.getSystemService(Context.POWER_SERVICE) as PowerManager
        liveWakeLock = pm.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "jarvis:live_voice").apply {
            setReferenceCounted(false)
            acquire(30 * 60 * 1000L)
        }
    }

    private fun releaseLiveWakeLock() {
        runCatching {
            if (liveWakeLock?.isHeld == true) liveWakeLock?.release()
        }
        liveWakeLock = null
    }

    fun syncWakeWordState() {
        _ui.update { it.copy(wakeWordEnabled = prefs.wakeWordEnabled && WakeWordService.isRunning) }
    }

    fun ensureWakeWordServiceIfEnabled() {
        if (prefs.wakeWordEnabled && !WakeWordService.isRunning) {
            WakeWordService.start(appContext)
        }
        syncWakeWordState()
    }

    fun reportWakeMetrics(score: Float, rms: Float) {
        _ui.update { st ->
            val newPeak = if (score > st.wakePeakScore) score else (st.wakePeakScore * 0.992f)
            st.copy(
                wakeLastScore = score,
                wakePeakScore = newPeak,
                wakeRms = rms.toInt()
            )
        }
    }

    fun connect() {
        val localUrl = prefs.serverUrl
        val extUrl = prefs.externalUrl
        val token = prefs.bridgeToken
        if (token.isBlank()) {
            _ui.update {
                it.copy(
                    connected = false,
                    detail = "Bitte zuerst Bridge-Token in den Einstellungen eintragen."
                )
            }
            return
        }
        _ui.update { it.copy(voiceState = "connecting", detail = "Verbinde mit J.A.R.V.I.S.…") }
        wsClient.connectWithFailover(localUrl, extUrl, token)
    }

    fun saveSettings(
        serverUrl: String,
        externalUrl: String,
        bridgeToken: String,
        wakeThreshold: Float,
        preferFallback: Boolean
    ) {
        prefs.serverUrl = serverUrl
        prefs.externalUrl = externalUrl
        prefs.bridgeToken = bridgeToken
        prefs.wakeWordThreshold = wakeThreshold
        prefs.preferFallbackMode = preferFallback
        _ui.update {
            it.copy(
                serverUrl = prefs.serverUrl,
                externalUrl = prefs.externalUrl,
                bridgeToken = prefs.bridgeToken,
                wakeThreshold = prefs.wakeWordThreshold,
                preferFallback = prefs.preferFallbackMode
            )
        }
        WearConfigSync.pushConfig(
            context = appContext,
            serverUrl = prefs.serverUrl,
            externalUrl = prefs.externalUrl,
            bridgeToken = prefs.bridgeToken
        )
        connect()
    }

    fun setWakeWordEnabled(enabled: Boolean) {
        prefs.wakeWordEnabled = enabled
        if (enabled) {
            WakeWordService.start(appContext)
        } else {
            WakeWordService.stop(appContext)
        }
        _ui.update { it.copy(wakeWordEnabled = enabled) }
    }

    fun onOrbTapped() {
        if (!_ui.value.connected) {
            pendingAutoStartLive = true
            connect()
            return
        }
        if (_ui.value.liveSessionActive) {
            stopVoiceSession()
        } else {
            startVoiceSession()
        }
    }

    /**
     * Called directly by WakeWordService on "Hey Jarvis" detection — works 100% in background
     * without requiring MainActivity to be brought to the foreground!
     */
    fun triggerAutoStartFromWakeWord() {
        Log.i(TAG, "triggerAutoStartFromWakeWord (connected=${_ui.value.connected}, live=${_ui.value.liveSessionActive})")
        if (_ui.value.liveSessionActive) {
            return
        }
        wakeTriggeredAtMs = System.currentTimeMillis()
        if (_ui.value.connected) {
            startVoiceSession()
        } else {
            pendingAutoStartLive = true
            connect()
        }
    }

    fun startVoiceSession() {
        if (!_ui.value.connected) {
            pendingAutoStartLive = true
            connect()
            return
        }

        // Ensure foreground microphone service stays alive & pauses wake-word capture
        WakeWordService.pauseMic(appContext)
        acquireLiveWakeLock()

        val useFallback = _ui.value.preferFallback || (_ui.value.budget.capped && !_ui.value.budget.freeTierMode) || _ui.value.mode == "fallback"
        if (useFallback) {
            _ui.update {
                it.copy(
                    liveSessionActive = false,
                    mode = "fallback",
                    voiceState = "listening",
                    detail = "Sprich jetzt (0-€-Modus)…"
                )
            }
            WakeWordService.updateStatusNotification(appContext, "Hört zu (0-€-Modus)…", liveActive = true)
            fallbackEngine.startListening()
            return
        }

        liveStartRequestedAtMs = System.currentTimeMillis()
        _ui.update {
            it.copy(
                liveSessionActive = true,
                voiceState = "connecting",
                detail = "Starte Gemini Live…"
            )
        }
        WakeWordService.updateStatusNotification(appContext, "J.A.R.V.I.S. hört zu…", liveActive = true)
        wsClient.sendStartLive("live")
        audioEngine.startCapture()
    }

    fun stopVoiceSession() {
        pendingAutoStartLive = false
        releaseLiveWakeLock()
        audioEngine.stopCapture()
        audioEngine.interruptPlayback()
        fallbackEngine.stopListening()
        fallbackEngine.stopSpeaking()
        if (_ui.value.liveSessionActive) {
            wsClient.sendStopLive()
        }
        _ui.update {
            it.copy(
                liveSessionActive = false,
                voiceState = "idle",
                amplitude = 0f,
                detail = "Standby – sag „Hey Jarvis“ oder tippe den Arc-Reactor"
            )
        }
        if (prefs.wakeWordEnabled && WakeWordService.isRunning) {
            WakeWordService.updateStatusNotification(appContext, "Hört auf „Hey Jarvis“ (Werkstatt-Modus)", liveActive = false)
            WakeWordService.resumeMic(appContext)
        }
    }

    fun sendTextPrompt(text: String) {
        val clean = text.trim()
        if (clean.isEmpty()) return
        if (!_ui.value.connected) {
            appendFeed("error", "OFFLINE", "Nicht mit dem Server verbunden.")
            return
        }
        wsClient.sendTextPrompt(clean)
    }

    fun respondApproval(approved: Boolean) {
        val current = _ui.value.pendingApproval ?: return
        wsClient.sendApproval(current.approvalId, approved)
        appendFeed(
            "system",
            if (approved) "FREIGEGEBEN" else "ABGEBROCHEN",
            current.action
        )
        _ui.update { it.copy(pendingApproval = null) }
    }

    fun resetConversation() {
        wsClient.sendNewConversation()
    }

    // --- JarvisSocketListener ---

    override fun onConnected(routeLabel: String) {
        reconnectJob?.cancel()
        reconnectJob = null
        reconnectAttempt = 0
        _ui.update {
            it.copy(
                connected = true,
                routeLabel = routeLabel,
                voiceState = "idle",
                detail = "Mit J.A.R.V.I.S. verbunden ($routeLabel)"
            )
        }
        appendFeed("system", "SYSTEM", "Verbindung zur Voice-Bridge hergestellt ($routeLabel).")
        if (pendingAutoStartLive) {
            pendingAutoStartLive = false
            startVoiceSession()
        }
    }

    override fun onDisconnected(reason: String) {
        val wasConnectingLive = _ui.value.liveSessionActive &&
            _ui.value.voiceState == "connecting" &&
            (System.currentTimeMillis() - liveStartRequestedAtMs) < 8_000L
        if (wasConnectingLive) {
            // Half-open TCP socket died right when wake-word/tap sent start_live -> auto-resume immediately!
            Log.w(TAG, "Socket dropped during start_live -> preserving pendingAutoStartLive for fast recovery")
            pendingAutoStartLive = true
        }
        releaseLiveWakeLock()
        audioEngine.stopCapture()
        _ui.update {
            it.copy(
                connected = false,
                liveSessionActive = false,
                voiceState = "error",
                amplitude = 0f,
                detail = "Offline: $reason (verbinde neu…)"
            )
        }
        if (prefs.wakeWordEnabled && WakeWordService.isRunning && !pendingAutoStartLive) {
            WakeWordService.updateStatusNotification(appContext, "Hört auf „Hey Jarvis“ (verbinde neu…)", liveActive = false)
            WakeWordService.resumeMic(appContext)
        }
        if (prefs.bridgeToken.isNotBlank() && reconnectJob?.isActive != true) {
            val delayMs = if (pendingAutoStartLive) {
                300L
            } else {
                val backoff = when (reconnectAttempt) {
                    0 -> 1_500L
                    1 -> 3_000L
                    2 -> 6_000L
                    3 -> 10_000L
                    else -> 15_000L
                }
                reconnectAttempt = (reconnectAttempt + 1).coerceAtMost(5)
                backoff
            }
            reconnectJob = scope.launch {
                delay(delayMs)
                if (!_ui.value.connected) {
                    connect()
                }
            }
        }
    }

    override fun onAudioBytes(pcm24k: ByteArray) {
        audioEngine.playPcm24k(pcm24k)
    }

    override fun onJsonMessage(json: JSONObject) {
        when (json.optString("type")) {
            "budget_update" -> {
                _ui.update {
                    it.copy(
                        budget = BudgetUi(
                            month = json.optString("month"),
                            spentUsd = json.optDouble("spent_usd", 0.0),
                            limitUsd = json.optDouble("limit_usd", 8.50),
                            pct = json.optDouble("pct", 0.0),
                            warn = json.optBoolean("warn", false),
                            capped = json.optBoolean("capped", false),
                            freeTierMode = json.optBoolean("free_tier_mode", true),
                            totalTokens = json.optLong("total_tokens", 0L)
                        )
                    )
                }
            }

            "status" -> {
                val state = json.optString("state", "idle")
                val mode = json.optString("mode", _ui.value.mode)
                val model = json.optString("model", _ui.value.model)
                val detail = json.optString("detail", "")
                val stillLive = _ui.value.liveSessionActive && state !in setOf("idle", "fallback", "error")
                if (stillLive && state == "listening" && wakeTriggeredAtMs > 0L) {
                    val elapsed = System.currentTimeMillis() - wakeTriggeredAtMs
                    wakeTriggeredAtMs = 0L
                    if (elapsed > 1_200L) {
                        // Wake-word had to wait for reconnect -> give subtle ready pip so Andy knows he can speak now
                        scope.launch(Dispatchers.IO) {
                            runCatching {
                                val tone = ToneGenerator(AudioManager.STREAM_MUSIC, 65)
                                tone.startTone(ToneGenerator.TONE_PROP_BEEP, 95)
                                delay(120)
                                tone.release()
                            }
                        }
                    }
                }
                if (!stillLive && audioEngine.isCapturing) {
                    releaseLiveWakeLock()
                    audioEngine.stopCapture()
                    if (prefs.wakeWordEnabled && WakeWordService.isRunning) {
                        WakeWordService.updateStatusNotification(
                            appContext,
                            "Hört auf „Hey Jarvis“ (Werkstatt-Modus)",
                            liveActive = false
                        )
                        WakeWordService.resumeMic(appContext)
                    }
                } else if (stillLive && WakeWordService.isRunning) {
                    val notifText = when (state) {
                        "speaking" -> "J.A.R.V.I.S. spricht…"
                        "building" -> "Werkbank arbeitet…"
                        else -> "J.A.R.V.I.S. hört zu…"
                    }
                    WakeWordService.updateStatusNotification(appContext, notifText, liveActive = true)
                }
                _ui.update {
                    it.copy(
                        voiceState = state,
                        mode = mode,
                        model = model,
                        liveSessionActive = stillLive,
                        detail = detail.ifBlank { it.detail }
                    )
                }
            }

            "transcript" -> {
                val role = json.optString("role", "assistant")
                val text = json.optString("text", "")
                val isFinal = json.optBoolean("final", false)
                if (text.isNotEmpty()) {
                    appendTranscript(
                        kind = if (role == "user") "user" else "assistant",
                        title = if (role == "user") "ANDY" else "J.A.R.V.I.S.",
                        delta = text,
                        isFinal = isFinal
                    )
                }
            }

            "workbench_event" -> {
                val kind = json.optString("kind", "tool")
                val title = json.optString("title", "Werkbank")
                val detail = json.optString("detail", "")
                appendFeed(
                    kind = if (kind == "error") "error" else if (kind == "output") "output" else "tool",
                    title = "WERKBANK · $title",
                    body = detail
                )
            }

            "file_ready" -> {
                val fname = json.optString("filename", "Dokument")
                val url = json.optString("url", "")
                val kb = (json.optLong("size_bytes", 0L) / 1024L).coerceAtLeast(1L)
                if (url.isNotBlank()) {
                    appendFeed(
                        kind = "file",
                        title = "DATEI BEREIT · ${kb} KB",
                        body = fname,
                        downloadUrl = url
                    )
                    WakeWordService.postAlertNotification(
                        appContext,
                        title = "📄 Datei bereit: $fname",
                        body = "Tippe zum Öffnen in J.A.R.V.I.S. (${kb} KB)"
                    )
                }
            }

            "approval_request" -> {
                val reason = json.optString("reason")
                val action = json.optString("action")
                _ui.update {
                    it.copy(
                        pendingApproval = PendingApproval(
                            approvalId = json.optString("approval_id"),
                            action = action,
                            reason = reason
                        )
                    )
                }
                WakeWordService.postAlertNotification(
                    appContext,
                    title = "⚠️ J.A.R.V.I.S. Freigabe nötig",
                    body = "$reason: $action"
                )
            }

            "audio_interrupt" -> {
                audioEngine.interruptPlayback()
            }

            "fallback_speech" -> {
                val text = json.optString("text", "")
                if (text.isNotBlank()) {
                    fallbackEngine.speak(text)
                }
            }
        }
    }

    private var lastTranscriptKind: String? = null

    private fun appendTranscript(kind: String, title: String, delta: String, isFinal: Boolean) {
        _ui.update { state ->
            val list = state.feed.toMutableList()
            if (lastTranscriptKind == kind && list.isNotEmpty() && list.last().kind == kind) {
                val prev = list.removeAt(list.lastIndex)
                list.add(prev.copy(body = prev.body + delta))
            } else {
                list.add(FeedItem(kind = kind, title = title, body = delta.trimStart()))
            }
            lastTranscriptKind = if (isFinal) null else kind
            state.copy(feed = list.takeLast(80))
        }
    }

    private fun appendFeed(kind: String, title: String, body: String, downloadUrl: String? = null) {
        lastTranscriptKind = null
        _ui.update { state ->
            val updated = (state.feed + FeedItem(kind = kind, title = title, body = body, downloadUrl = downloadUrl)).takeLast(80)
            state.copy(feed = updated)
        }
    }

    companion object {
        private const val TAG = "JarvisSession"

        @Volatile
        private var instance: JarvisSessionManager? = null

        fun getInstance(context: Context): JarvisSessionManager {
            return instance ?: synchronized(this) {
                instance ?: JarvisSessionManager(context.applicationContext).also { instance = it }
            }
        }

        private fun checkBatteryOptimizationIgnored(context: Context): Boolean {
            return runCatching {
                val pm = context.getSystemService(Context.POWER_SERVICE) as PowerManager
                pm.isIgnoringBatteryOptimizations(context.packageName)
            }.getOrDefault(true)
        }
    }
}
