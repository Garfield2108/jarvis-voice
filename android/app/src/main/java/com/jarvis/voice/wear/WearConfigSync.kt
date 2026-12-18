package com.jarvis.voice.wear

import android.content.Context
import android.util.Log
import com.google.android.gms.wearable.PutDataMapRequest
import com.google.android.gms.wearable.Wearable
import com.jarvis.voice.data.JarvisPrefs

/**
 * Synchronizes J.A.R.V.I.S. server URLs and Bridge Token seamlessly from the Pixel Fold
 * to the paired Pixel Watch via Google Play Services Wearable Data Layer.
 */
object WearConfigSync {
    private const val TAG = "JarvisWearSync"
    const val PATH_CONFIG = "/jarvis/config"
    const val PATH_REQUEST_CONFIG = "/jarvis/request_config"

    const val KEY_SERVER_URL = "server_url"
    const val KEY_EXTERNAL_URL = "external_url"
    const val KEY_BRIDGE_TOKEN = "bridge_token"
    const val KEY_UPDATED_AT = "updated_at"

    fun pushCurrentPrefs(context: Context, onResult: ((Boolean) -> Unit)? = null) {
        val prefs = JarvisPrefs(context.applicationContext)
        pushConfig(
            context = context.applicationContext,
            serverUrl = prefs.serverUrl,
            externalUrl = prefs.externalUrl,
            bridgeToken = prefs.bridgeToken,
            onResult = onResult
        )
    }

    fun pushConfig(
        context: Context,
        serverUrl: String,
        externalUrl: String,
        bridgeToken: String,
        onResult: ((Boolean) -> Unit)? = null
    ) {
        if (bridgeToken.isBlank()) {
            onResult?.invoke(false)
            return
        }
        runCatching {
            val req = PutDataMapRequest.create(PATH_CONFIG).apply {
                dataMap.putString(KEY_SERVER_URL, serverUrl.trim())
                dataMap.putString(KEY_EXTERNAL_URL, externalUrl.trim())
                dataMap.putString(KEY_BRIDGE_TOKEN, bridgeToken.trim())
                dataMap.putLong(KEY_UPDATED_AT, System.currentTimeMillis())
            }.asPutDataRequest().setUrgent()

            Wearable.getDataClient(context.applicationContext)
                .putDataItem(req)
                .addOnSuccessListener {
                    Log.i(TAG, "Pushed J.A.R.V.I.S. config to Pixel Watch Data Layer")
                    onResult?.invoke(true)
                }
                .addOnFailureListener { err ->
                    Log.w(TAG, "Failed to push config to Wear Data Layer", err)
                    onResult?.invoke(false)
                }
        }.onFailure { err ->
            Log.w(TAG, "Wearable DataClient unavailable", err)
            onResult?.invoke(false)
        }
    }
}
