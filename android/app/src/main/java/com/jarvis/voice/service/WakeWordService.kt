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
import androidx.core.app.NotificationCompat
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
 * Pauses its own microphone capture automatically while a Live voice session is active.
 */
class WakeWordService : Service() {

    private val serviceScope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private var listenJob: Job? = null
    private var engine: OpenWakeWordEngine? = null
    private lateinit var prefs: JarvisPrefs

    override fun onCreate() {
        super.onCreate()
        prefs = JarvisPrefs(this)
        createNotificationChannel()
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        when (intent?.action) {
            ACTION_STOP -> {
                stopSelf()
                return START_NOT_STICKY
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

        val notification = buildNotification("Hört auf „Hey Jarvis“ (Werkstatt-Modus)")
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
        startWakeWordLoop()
        return START_STICKY
    }

    @SuppressLint("MissingPermission")
    private fun startWakeWordLoop() {
        if (listenJob?.isActive == true) return

        listenJob = serviceScope.launch {
            if (!OpenWakeWordEngine.modelsPresent(applicationContext)) {
                Log.w(TAG, "openWakeWord ONNX assets not bundled yet; service idling")
                updateNotification("Wake-Word-Modelle fehlen in assets/")
                return@launch
            }

            try {
                engine = OpenWakeWordEngine(applicationContext)
            } catch (e: Exception) {
                Log.e(TAG, "Failed to initialize OpenWakeWordEngine", e)
                updateNotification("Wake-Word-Initialisierung fehlgeschlagen")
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

            while (isActive) {
                if (isMicPaused) {
                    delay(150)
                    continue
                }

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

                engine?.reset()
                recorder.startRecording()
                Log.i(TAG, "WakeWord microphone active")

                try {
                    while (isActive && !isMicPaused) {
                        val read = recorder.read(chunk, 0, chunk.size)
                        if (read == chunk.size) {
                            val score = engine?.processChunk(chunk) ?: 0f
                            val now = System.currentTimeMillis()
                            if (score >= prefs.wakeWordThreshold && (now - lastTriggerMs) > COOLDOWN_MS) {
                                lastTriggerMs = now
                                Log.i(TAG, "HEY JARVIS detected! score=$score")
                                isMicPaused = true
                                onWakeWordDetected()
                                break
                            }
                        }
                    }
                } catch (e: Exception) {
                    Log.w(TAG, "WakeWord loop error", e)
                } finally {
                    runCatching {
                        recorder.stop()
                        recorder.release()
                    }
                }
            }
        }
    }

    private fun onWakeWordDetected() {
        // Brief Stark-style confirmation chime
        runCatching {
            val tone = ToneGenerator(AudioManager.STREAM_NOTIFICATION, 85)
            tone.startTone(ToneGenerator.TONE_PROP_ACK, 160)
            serviceScope.launch {
                delay(250)
                tone.release()
            }
        }

        // Briefly wake screen if locked
        runCatching {
            val pm = getSystemService(Context.POWER_SERVICE) as PowerManager
            @Suppress("DEPRECATION")
            val wl = pm.newWakeLock(
                PowerManager.SCREEN_BRIGHT_WAKE_LOCK or PowerManager.ACQUIRE_CAUSES_WAKEUP,
                "jarvis:wakeword"
            )
            wl.acquire(4_000L)
        }

        val launch = Intent(this, MainActivity::class.java).apply {
            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP)
            putExtra(MainActivity.EXTRA_AUTO_START_LIVE, true)
        }
        startActivity(launch)
    }

    private fun createNotificationChannel() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            val ch = NotificationChannel(
                CHANNEL_ID,
                "J.A.R.V.I.S. Wake Word",
                NotificationManager.IMPORTANCE_LOW
            ).apply {
                description = "Hält die lokale „Hey Jarvis“-Sprachaktivierung im Hintergrund aktiv."
            }
            val nm = getSystemService(NotificationManager::class.java)
            nm.createNotificationChannel(ch)
        }
    }

    private fun buildNotification(text: String): Notification {
        val openIntent = PendingIntent.getActivity(
            this,
            0,
            Intent(this, MainActivity::class.java),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT
        )
        val stopIntent = PendingIntent.getService(
            this,
            1,
            Intent(this, WakeWordService::class.java).setAction(ACTION_STOP),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT
        )
        return NotificationCompat.Builder(this, CHANNEL_ID)
            .setSmallIcon(R.drawable.ic_jarvis_launcher)
            .setContentTitle("J.A.R.V.I.S. aktiv")
            .setContentText(text)
            .setOngoing(true)
            .setContentIntent(openIntent)
            .addAction(0, "Beenden", stopIntent)
            .build()
    }

    private fun updateNotification(text: String) {
        val nm = getSystemService(NotificationManager::class.java)
        nm.notify(NOTIFICATION_ID, buildNotification(text))
    }

    override fun onDestroy() {
        isRunning = false
        isMicPaused = false
        listenJob?.cancel()
        engine?.close()
        engine = null
        serviceScope.cancel()
        super.onDestroy()
    }

    override fun onBind(intent: Intent?): IBinder? = null

    companion object {
        private const val TAG = "WakeWordService"
        private const val CHANNEL_ID = "jarvis_wake_word_channel"
        private const val NOTIFICATION_ID = 4201
        private const val COOLDOWN_MS = 2_800L

        const val ACTION_START = "com.jarvis.voice.WAKE_START"
        const val ACTION_STOP = "com.jarvis.voice.WAKE_STOP"
        const val ACTION_PAUSE_MIC = "com.jarvis.voice.WAKE_PAUSE"
        const val ACTION_RESUME_MIC = "com.jarvis.voice.WAKE_RESUME"

        @Volatile
        var isRunning: Boolean = false
            private set

        @Volatile
        var isMicPaused: Boolean = false
            private set

        fun start(context: Context) {
            val intent = Intent(context, WakeWordService::class.java).setAction(ACTION_START)
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                context.startForegroundService(intent)
            } else {
                context.startService(intent)
            }
        }

        fun stop(context: Context) {
            context.startService(Intent(context, WakeWordService::class.java).setAction(ACTION_STOP))
        }

        fun pauseMic(context: Context) {
            if (isRunning) {
                context.startService(Intent(context, WakeWordService::class.java).setAction(ACTION_PAUSE_MIC))
            }
        }

        fun resumeMic(context: Context) {
            if (isRunning) {
                context.startService(Intent(context, WakeWordService::class.java).setAction(ACTION_RESUME_MIC))
            }
        }
    }
}
