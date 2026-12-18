package com.jarvis.voice.wear

import android.util.Log
import com.google.android.gms.wearable.MessageEvent
import com.google.android.gms.wearable.WearableListenerService

/**
 * Responds automatically when the Pixel Watch requests J.A.R.V.I.S. server URLs and Bridge Token
 * on first launch — zero typing on the watch required.
 */
class WearRequestListenerService : WearableListenerService() {
    override fun onMessageReceived(messageEvent: MessageEvent) {
        super.onMessageReceived(messageEvent)
        if (messageEvent.path == WearConfigSync.PATH_REQUEST_CONFIG) {
            Log.i("JarvisWearSync", "Received config request from Pixel Watch -> pushing credentials")
            WearConfigSync.pushCurrentPrefs(applicationContext)
        }
    }
}
