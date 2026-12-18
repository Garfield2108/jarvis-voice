package com.jarvis.voice.service

import android.annotation.SuppressLint
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.media.AudioFormat
import android.media.AudioManager
import android.media.AudioRecord
import android.media.MediaRecorder
import android.media.ToneGenerator
import android.os.Build
import android.os.IBinder
import android.os.PowerManager
import android.util.Log
import kotlin.math.sqrt
import androidx.core.app.NotificationCompat
import com.jarvis.voice.JarvisSessionManager
import com.jarvis.voice.MainActivity
import com.jarvis.voice.R
import com.jarvis.voice.audio.OpenWakeWordEngine
import com.jarvis.voice.data.JarvisPrefs
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch

/**
 * Foreground Service keeping local "Hey Jarvis" wake word detection active even with screen off.
 * When triggered, it cleanly releases the wake-word AudioRecord and starts the live Gemini Voice
 * session directly via JarvisSessionManager — works 100% hands-free in background on Android 15/16
 * without relying on blocked background Activity launches!
 */
class WakeWordService : Service() {

    private val serviceScope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private var listenJob: Job? = null
    private var engine: OpenWakeWordEngine? = null
    private var listenWakeLock: PowerManager.WakeLock? = null
    private lateinit var prefs: JarvisPrefs

    private fun acquireListenWakeLock() {
        runCatching {
            if (listenWakeLock?.isHeld == true) return
            val pm = getSystemService(Context.POWER_SERVICE) as PowerManager
            listenWakeLock = pm.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "jarvis:wake_listen").apply {
                setReferenceCounted(false)
                acquire()
            }
        }
    }

    private fun releaseListenWakeLock() {
        runCatching {
            if (listenWakeLock?.isHeld == true) listenWakeLock?.release()
        }
        listenWakeLock = null
    }

    override fun onCreate() {
        super.onCreate()
        prefs = JarvisPrefs(this)
        createNotificationChannels(this)
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        when (intent?.action) {
            ACTION_STOP -> {
                JarvisSessionManager.getInstance(applicationContext).stopVoiceSession()
                stopSelf()
                return START_NOT_STICKY
            }
            ACTION_STOP_LIVE -> {
                JarvisSessionManager.getInstance(applicationContext).stopVoiceSession()
                return START_STICKY
            }
            ACTION_PAUSE_MIC -> {
                isMicPaused = true
                return START_STICKY
            }
            ACTION_RESUME_MIC -> {
                isMicPaused = false
                return START_STICKY
            }
        }

        val notification = buildNotification(this, "Hört auf „Hey Jarvis“ (Werkstatt-Modus)", liveActive = false)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            startForeground(
                NOTIFICATION_ID,
                notification,
                ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE
            )
        } else {
            startForeground(NOTIFICATION_ID, notification)
        }

        isRunning = true
        isMicPaused = false
        acquireListenWakeLock()
        JarvisSessionManager.getInstance(applicationContext).syncWakeWordState()
        startWakeWordLoop()
        return START_STICKY
    }

    @SuppressLint("MissingPermission")
    private fun startWakeWordLoop() {
        if (listenJob?.isActive == true) return

        listenJob = serviceScope.launch {
            if (!OpenWakeWordEngine.modelsPresent(applicationContext)) {
                Log.w(TAG, "openWakeWord ONNX assets not bundled yet; service idling")
                updateStatusNotification(applicationContext, "Wake-Word-Modelle fehlen in assets/", liveActive = false)
                return@launch
            }

            try {
                engine = OpenWakeWordEngine(applicationContext)
            } catch (e: Exception) {
                Log.e(TAG, "Failed to initialize OpenWakeWordEngine", e)
                updateStatusNotification(applicationContext, "Wake-Word-Initialisierung fehlgeschlagen", liveActive = false)
                return@launch
            }

            val minBuf = AudioRecord.getMinBufferSize(
                OpenWakeWordEngine.SAMPLE_RATE,
                AudioFormat.CHANNEL_IN_MONO,
                AudioFormat.ENCODING_PCM_16BIT
            )
            val bufSize = maxOf(minBuf * 2, OpenWakeWordEngine.CHUNK_SAMPLES * 4)
            var lastTriggerMs = 0L
            val chunk = ShortArray(OpenWakeWordEngine.CHUNK_SAMPLES)

            var pausedSinceMs = 0L

            while (isActive) {
                if (isMicPaused) {
                    val now = System.currentTimeMillis()
                    if (pausedSinceMs == 0L) pausedSinceMs = now
                    val liveActive = JarvisSessionManager.getInstance(applicationContext).ui.value.liveSessionActive
                    if (!liveActive && (now - pausedSinceMs) > 15_000L) {
                        // Failsafe: never stay stuck paused if live session failed to start
                        Log.w(TAG, "WakeWord mic paused >15s without live session -> auto-resuming")
                        isMicPaused = false
                        pausedSinceMs = 0L
                    } else {
                        delay(150)
                        continue
                    }
                }
                pausedSinceMs = 0L

                val recorder = AudioRecord(
                    MediaRecorder.AudioSource.VOICE_RECOGNITION,
                    OpenWakeWordEngine.SAMPLE_RATE,
                    AudioFormat.CHANNEL_IN_MONO,
                    AudioFormat.ENCODING_PCM_16BIT,
                    bufSize
                )
                if (recorder.state != AudioRecord.STATE_INITIALIZED) {
                    recorder.release()
                    delay(1000)
                    continue
                }

                // Do NOT attach NoiseSuppressor before openWakeWord: VOICE_RECOGNITION already
                // delivers clean speech matching melspectrogram.onnx training distribution.
                engine?.reset()
                recorder.startRecording()
                Log.i(TAG, "WakeWord microphone active (threshold=${prefs.wakeWordThreshold})")
                var detected = false
                var chunksProcessed = 0
                val recentScores = FloatArray(CONFIRM_WINDOW_FRAMES)
                var scoreIdx = 0

                try {
                    var zeroReadStreak = 0
                    var zeroRmsStreak = 0
                    while (isActive && !isMicPaused) {
                        val read = recorder.read(chunk, 0, chunk.size)
                        if (read < 0) {
                            // Dead AudioRecord (e.g. phone call / Android Auto / audio HAL reset) -> recreate cleanly!
                            Log.w(TAG, "AudioRecord.read error ($read) -> recreating AudioRecord")
                            break
                        }
                        if (read == 0) {
                            zeroReadStreak++
                            if (zeroReadStreak >= 15) {
                                Log.w(TAG, "AudioRecord returned 0 bytes 15x in a row -> recreating AudioRecord")
                                break
                            }
                            delay(50)
                            continue
                        }
                        zeroReadStreak = 0

                        if (read == chunk.size) {
                            chunksProcessed++
                            val rms = computeRmsInt16(chunk)

                            // Android 14–16 silently zeros background AudioRecord when another app/call holds mic
                            if (rms == 0f) {
                                zeroRmsStreak++
                                if (zeroRmsStreak == 15) {
                                    JarvisSessionManager.getInstance(applicationContext)
                                        .reportWakeMetrics(0f, 0f)
                                }
                                if (zeroRmsStreak >= 65) {
                                    // ~5.2s pure digital zeros -> AudioRecord likely silenced/stale; re-open cleanly
                                    Log.w(TAG, "AudioRecord silenced (pure zeros for >5s) -> recreating AudioRecord")
                                    break
                                }
                                continue
                            }
                            zeroRmsStreak = 0

                            val score = engine?.processChunk(chunk) ?: 0f

                            if (chunksProcessed <= WARMUP_CHUNKS) {
                                continue
                            }

                            val effectiveScore = if (rms >= MIN_SPEECH_RMS) score else 0f
                            if (chunksProcessed % 3 == 0 || effectiveScore >= 0.20f) {
                                JarvisSessionManager.getInstance(applicationContext)
                                    .reportWakeMetrics(effectiveScore, rms)
                            }

                            recentScores[scoreIdx] = effectiveScore
                            scoreIdx = (scoreIdx + 1) % CONFIRM_WINDOW_FRAMES

                            val threshold = prefs.wakeWordThreshold
                            var hitsAbove = 0
                            for (s in recentScores) {
                                if (s >= threshold) hitsAbove++
                            }

                            val now = System.currentTimeMillis()
                            // Trigger on either 2 of 3 frames >= threshold OR a single crisp strong peak
                            val strongSingle = effectiveScore >= (threshold + 0.22f).coerceAtMost(0.90f)
                            val multiFrame = hitsAbove >= REQUIRED_HITS_IN_WINDOW
                            if ((multiFrame || strongSingle) && (now - lastTriggerMs) > COOLDOWN_MS) {
                                lastTriggerMs = now
                                Log.i(TAG, "HEY JARVIS triggered! score=$effectiveScore hits=$hitsAbove rms=$rms")
                                isMicPaused = true
                                detected = true
                                break
                            }
                        }
                    }
                } catch (e: Exception) {
                    Log.w(TAG, "WakeWord loop error", e)
                } finally {
                    // Release wake-word AudioRecord cleanly BEFORE live session opens mic!
                    runCatching {
                        recorder.stop()
                        recorder.release()
                    }
                }

                if (detected && isActive) {
                    onWakeWordDetected()
                } else if (!isMicPaused && isActive) {
                    // Brief backoff before recreating AudioRecord after an error/silenced state
                    delay(450)
                }
            }
        }
    }

    private suspend fun onWakeWordDetected() {
        // Keep CPU awake during WebSocket reconnect & audio startup when screen is off
        runCatching {
            val pm = getSystemService(Context.POWER_SERVICE) as PowerManager
            val wl = pm.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "jarvis:wake_handoff")
            wl.acquire(10_000L)
        }

        // Brief Stark-style confirmation chime
        runCatching {
            val tone = ToneGenerator(AudioManager.STREAM_MUSIC, 85)
            tone.startTone(ToneGenerator.TONE_PROP_ACK, 160)
            delay(180)
            tone.release()
        }

        // Start live Gemini Voice session DIRECTLY in the background service!
        JarvisSessionManager.getInstance(applicationContext).triggerAutoStartFromWakeWord()
    }

    private fun computeRmsInt16(samples: ShortArray): Float {
        var sumSq = 0.0
        for (s in samples) {
            val d = s.toDouble()
            sumSq += d * d
        }
        return sqrt(sumSq / samples.size).toFloat()
    }

    override fun onDestroy() {
        isRunning = false
        isMicPaused = false
        listenJob?.cancel()
        releaseListenWakeLock()
        engine?.close()
        engine = null
        serviceScope.cancel()
        super.onDestroy()
    }

    override fun onBind(intent: Intent?): IBinder? = null

    companion object {
        private const val TAG = "WakeWordService"
        private const val CHANNEL_ID = "jarvis_wake_word_channel"
        private const val ALERT_CHANNEL_ID = "jarvis_alerts_channel"
        private const val NOTIFICATION_ID = 4201
        private const val ALERT_NOTIFICATION_ID = 4202
        private const val COOLDOWN_MS = 3_000L
        private const val WARMUP_CHUNKS = 8 // ~0.64 s warmup discard on mic open/resume
        private const val CONFIRM_WINDOW_FRAMES = 3 // 240 ms sliding window
        private const val REQUIRED_HITS_IN_WINDOW = 2 // 2 of 3 frames >= threshold (blocks pops, keeps German Hey Jarvis responsive)
        private const val MIN_SPEECH_RMS = 90f // blocks pure zero/dead silence without suppressing distant speech

        const val ACTION_START = "com.jarvis.voice.WAKE_START"
        const val ACTION_STOP = "com.jarvis.voice.WAKE_STOP"
        const val ACTION_STOP_LIVE = "com.jarvis.voice.LIVE_STOP"
        const val ACTION_PAUSE_MIC = "com.jarvis.voice.WAKE_PAUSE"
        const val ACTION_RESUME_MIC = "com.jarvis.voice.WAKE_RESUME"

        @Volatile
        var isRunning: Boolean = false
            private set

        @Volatile
        var isMicPaused: Boolean = false
            private set

        private fun createNotificationChannels(context: Context) {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                val nm = context.getSystemService(NotificationManager::class.java)
                val ch = NotificationChannel(
                    CHANNEL_ID,
                    "J.A.R.V.I.S. Wake Word & Sprache",
                    NotificationManager.IMPORTANCE_LOW
                ).apply {
                    description = "Hält „Hey Jarvis“ und laufende Sprachgespräche im Hintergrund aktiv."
                }
                val alertCh = NotificationChannel(
                    ALERT_CHANNEL_ID,
                    "J.A.R.V.I.S. Hinweise & Dateien",
                    NotificationManager.IMPORTANCE_HIGH
                ).apply {
                    description = "Benachrichtigungen für fertige PDFs und Sicherheits-Freigaben."
                }
                nm.createNotificationChannel(ch)
                nm.createNotificationChannel(alertCh)
            }
        }

        private fun buildNotification(context: Context, text: String, liveActive: Boolean): Notification {
            val openIntent = PendingIntent.getActivity(
                context,
                0,
                Intent(context, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP),
                PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT
            )
            val stopServiceIntent = PendingIntent.getService(
                context,
                1,
                Intent(context, WakeWordService::class.java).setAction(ACTION_STOP),
                PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT
            )
            val builder = NotificationCompat.Builder(context, CHANNEL_ID)
                .setSmallIcon(R.drawable.ic_jarvis_notification)
                .setContentTitle(if (liveActive) "J.A.R.V.I.S. im Gespräch" else "J.A.R.V.I.S. bereit")
                .setContentText(text)
                .setOngoing(true)
                .setContentIntent(openIntent)

            if (liveActive) {
                val standbyIntent = PendingIntent.getService(
                    context,
                    2,
                    Intent(context, WakeWordService::class.java).setAction(ACTION_STOP_LIVE),
                    PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT
                )
                builder.addAction(0, "Standby", standbyIntent)
            }
            builder.addAction(0, "Beenden", stopServiceIntent)
            return builder.build()
        }

        fun updateStatusNotification(context: Context, text: String, liveActive: Boolean) {
            if (!isRunning) return
            runCatching {
                createNotificationChannels(context)
                val nm = context.getSystemService(NotificationManager::class.java)
                nm.notify(NOTIFICATION_ID, buildNotification(context, text, liveActive))
            }
        }

        fun postAlertNotification(context: Context, title: String, body: String) {
            runCatching {
                createNotificationChannels(context)
                val openIntent = PendingIntent.getActivity(
                    context,
                    10,
                    Intent(context, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP),
                    PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT
                )
                val n = NotificationCompat.Builder(context, ALERT_CHANNEL_ID)
                    .setSmallIcon(R.drawable.ic_jarvis_notification)
                    .setContentTitle(title)
                    .setContentText(body)
                    .setAutoCancel(true)
                    .setContentIntent(openIntent)
                    .build()
                val nm = context.getSystemService(NotificationManager::class.java)
                nm.notify(ALERT_NOTIFICATION_ID, n)
            }
        }

        fun start(context: Context) {
            val intent = Intent(context, WakeWordService::class.java).setAction(ACTION_START)
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                context.startForegroundService(intent)
            } else {
                context.startService(intent)
            }
        }

        fun stop(context: Context) {
            runCatching {
                context.startService(Intent(context, WakeWordService::class.java).setAction(ACTION_STOP))
            }
        }

        fun pauseMic(context: Context) {
            // Direct in-process volatile flag: instant and immune to Android 16 background startService restrictions
            if (isRunning) {
                isMicPaused = true
            }
        }

        fun resumeMic(context: Context) {
            if (isRunning) {
                isMicPaused = false
            }
        }
    }
}
