package com.jarvis.voice.wear

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.IBinder
import androidx.core.app.NotificationCompat

/**
 * Lightweight foreground microphone service active ONLY while a live conversation runs on the
 * Pixel Watch, so lowering the wrist doesn't interrupt J.A.R.V.I.S. — 0 % standby battery drain!
 */
class WearVoiceService : Service() {

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (intent?.action == ACTION_STOP) {
            stopForeground(STOP_FOREGROUND_REMOVE)
            stopSelf()
            return START_NOT_STICKY
        }

        ensureChannel(this)
        val notification = buildNotification(this)
        startForeground(
            NOTIFICATION_ID,
            notification,
            ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE
        )
        return START_NOT_STICKY
    }

    override fun onBind(intent: Intent?): IBinder? = null

    companion object {
        private const val CHANNEL_ID = "jarvis_wear_voice"
        private const val NOTIFICATION_ID = 5201
        private const val ACTION_START = "com.jarvis.voice.wear.START"
        private const val ACTION_STOP = "com.jarvis.voice.wear.STOP"

        private fun ensureChannel(context: Context) {
            val nm = context.getSystemService(NotificationManager::class.java)
            val ch = NotificationChannel(
                CHANNEL_ID,
                "J.A.R.V.I.S. Sprachsitzung",
                NotificationManager.IMPORTANCE_LOW
            )
            nm.createNotificationChannel(ch)
        }

        private fun buildNotification(context: Context): Notification {
            val openIntent = PendingIntent.getActivity(
                context,
                0,
                Intent(context, WearMainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP),
                PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT
            )
            return NotificationCompat.Builder(context, CHANNEL_ID)
                .setSmallIcon(R.drawable.ic_jarvis_notification)
                .setContentTitle("J.A.R.V.I.S. aktiv")
                .setContentText("Sprachsitzung läuft…")
                .setOngoing(true)
                .setContentIntent(openIntent)
                .build()
        }

        fun start(context: Context) {
            runCatching {
                context.startForegroundService(
                    Intent(context, WearVoiceService::class.java).setAction(ACTION_START)
                )
            }
        }

        fun stop(context: Context) {
            runCatching {
                context.startService(
                    Intent(context, WearVoiceService::class.java).setAction(ACTION_STOP)
                )
            }
        }
    }
}
