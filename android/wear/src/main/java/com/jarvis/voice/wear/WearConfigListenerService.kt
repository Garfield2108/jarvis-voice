package com.jarvis.voice.wear

import android.content.Context
import android.net.Uri
import android.util.Log
import com.google.android.gms.wearable.DataEvent
import com.google.android.gms.wearable.DataEventBuffer
import com.google.android.gms.wearable.DataMap
import com.google.android.gms.wearable.DataMapItem
import com.google.android.gms.wearable.Wearable
import com.google.android.gms.wearable.WearableListenerService

/**
 * Receives J.A.R.V.I.S. server URLs and Bridge Token pushed by the Pixel Fold app
 * over Google Play Services Wearable Data Layer — zero typing on the watch!
 */
class WearConfigListenerService : WearableListenerService() {

    override fun onDataChanged(dataEvents: DataEventBuffer) {
        for (event in dataEvents) {
            if (event.type == DataEvent.TYPE_CHANGED && event.dataItem.uri.path == PATH_CONFIG) {
                val map = DataMapItem.fromDataItem(event.dataItem).dataMap
                WearConfigHelper.applyDataMap(applicationContext, map)
            }
        }
    }

    companion object {
        const val PATH_CONFIG = "/jarvis/config"
        const val PATH_REQUEST_CONFIG = "/jarvis/request_config"
    }
}

object WearConfigHelper {
    private const val TAG = "JarvisWearSync"

    fun applyDataMap(context: Context, map: DataMap): Boolean {
        val token = map.getString("bridge_token")?.trim().orEmpty()
        val serverUrl = map.getString("server_url")?.trim().orEmpty()
        val externalUrl = map.getString("external_url")?.trim().orEmpty()
        if (token.isBlank()) return false

        val prefs = WearPrefs(context.applicationContext)
        if (serverUrl.isNotBlank()) prefs.serverUrl = serverUrl
        if (externalUrl.isNotBlank()) prefs.externalUrl = externalUrl
        prefs.bridgeToken = token
        Log.i(TAG, "Applied synced J.A.R.V.I.S. config on Pixel Watch")
        WearSessionManager.getInstance(context.applicationContext).onConfigUpdated()
        return true
    }

    /**
     * Pulls any already-synced DataItem from the Wearable Data Layer AND sends a request
     * message to connected phone nodes so the phone immediately pushes fresh credentials.
     */
    fun syncFromPhone(context: Context) {
        val appCtx = context.applicationContext
        runCatching {
            val uri = Uri.Builder()
                .scheme("wear")
                .authority("*")
                .path(WearConfigListenerService.PATH_CONFIG)
                .build()

            Wearable.getDataClient(appCtx)
                .getDataItems(uri)
                .addOnSuccessListener { buffer ->
                    try {
                        for (item in buffer) {
                            if (item.uri.path == WearConfigListenerService.PATH_CONFIG) {
                                val map = DataMapItem.fromDataItem(item).dataMap
                                applyDataMap(appCtx, map)
                            }
                        }
                    } finally {
                        buffer.release()
                    }
                }
        }

        // Also actively nudge the paired phone to push fresh credentials right now
        runCatching {
            Wearable.getNodeClient(appCtx).connectedNodes
                .addOnSuccessListener { nodes ->
                    val msgClient = Wearable.getMessageClient(appCtx)
                    for (node in nodes) {
                        msgClient.sendMessage(
                            node.id,
                            WearConfigListenerService.PATH_REQUEST_CONFIG,
                            ByteArray(0)
                        )
                    }
                }
        }
    }
}
