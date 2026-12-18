package com.jarvis.voice.wear

import android.util.Log
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okio.ByteString
import okio.ByteString.Companion.toByteString
import org.json.JSONObject
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger

interface WearSocketListener {
    fun onConnected(routeLabel: String)
    fun onDisconnected(reason: String)
    fun onJsonMessage(json: JSONObject)
    fun onAudioBytes(pcm24k: ByteArray)
}

/**
 * Dual-URL OkHttp WebSocket client tailored for Wear OS:
 * Tries the encrypted external WSS route first (works reliably over BT-bridge, LTE & Wi-Fi),
 * with automatic failover to the local LAN URL and route caching.
 */
class WearWebSocketClient(
    private val listener: WearSocketListener
) {
    private val localClient = OkHttpClient.Builder()
        .pingInterval(15, TimeUnit.SECONDS)
        .connectTimeout(1500, TimeUnit.MILLISECONDS)
        .readTimeout(0, TimeUnit.MILLISECONDS)
        .build()

    private val externalClient = OkHttpClient.Builder()
        .pingInterval(15, TimeUnit.SECONDS)
        .connectTimeout(8, TimeUnit.SECONDS)
        .readTimeout(0, TimeUnit.MILLISECONDS)
        .build()

    @Volatile
    private var webSocket: WebSocket? = null

    @Volatile
    var isConnected: Boolean = false
        private set

    @Volatile
    private var preferLocalFirst: Boolean = false

    private val generation = AtomicInteger(0)

    fun connectWithFailover(localUrl: String, externalUrl: String, bearerToken: String) {
        disconnect()
        val gen = generation.incrementAndGet()
        val cleanLocal = normalizeWsUrl(localUrl)
        val cleanExternal = normalizeWsUrl(externalUrl)

        when {
            preferLocalFirst && cleanLocal.isNotEmpty() -> {
                openSocket(
                    client = localClient,
                    url = cleanLocal,
                    routeLabel = "LOKAL",
                    bearerToken = bearerToken,
                    gen = gen,
                    fallbackClient = externalClient,
                    fallbackUrl = cleanExternal.takeIf { it.isNotEmpty() && it != cleanLocal },
                    fallbackLabel = "EXTERN"
                )
            }
            cleanExternal.isNotEmpty() -> {
                openSocket(
                    client = externalClient,
                    url = cleanExternal,
                    routeLabel = "EXTERN",
                    bearerToken = bearerToken,
                    gen = gen,
                    fallbackClient = localClient,
                    fallbackUrl = cleanLocal.takeIf { it.isNotEmpty() && it != cleanExternal },
                    fallbackLabel = "LOKAL"
                )
            }
            cleanLocal.isNotEmpty() -> {
                openSocket(
                    client = localClient,
                    url = cleanLocal,
                    routeLabel = "LOKAL",
                    bearerToken = bearerToken,
                    gen = gen,
                    fallbackClient = null,
                    fallbackUrl = null,
                    fallbackLabel = null
                )
            }
            else -> listener.onDisconnected("Keine Server-URL")
        }
    }

    private fun openSocket(
        client: OkHttpClient,
        url: String,
        routeLabel: String,
        bearerToken: String,
        gen: Int,
        fallbackClient: OkHttpClient?,
        fallbackUrl: String?,
        fallbackLabel: String?
    ) {
        val reqBuilder = Request.Builder().url(url)
        if (bearerToken.isNotBlank()) {
            reqBuilder.addHeader("Authorization", "Bearer ${bearerToken.trim()}")
        }

        val ws = client.newWebSocket(reqBuilder.build(), object : WebSocketListener() {
            override fun onOpen(webSocket: WebSocket, response: Response) {
                if (generation.get() != gen) {
                    webSocket.close(1000, "Stale connection")
                    return
                }
                isConnected = true
                preferLocalFirst = (routeLabel == "LOKAL")
                listener.onConnected(routeLabel)
            }

            override fun onMessage(webSocket: WebSocket, text: String) {
                if (generation.get() != gen) return
                try {
                    listener.onJsonMessage(JSONObject(text))
                } catch (e: Exception) {
                    Log.w(TAG, "Failed to parse JSON", e)
                }
            }

            override fun onMessage(webSocket: WebSocket, bytes: ByteString) {
                if (generation.get() != gen) return
                listener.onAudioBytes(bytes.toByteArray())
            }

            override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
                if (generation.get() != gen) return
                isConnected = false
                webSocket.close(1000, null)
                listener.onDisconnected(reason.ifBlank { "Getrennt ($code)" })
            }

            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                if (generation.get() != gen) return
                isConnected = false
                if (!fallbackUrl.isNullOrBlank() && fallbackClient != null && fallbackLabel != null) {
                    openSocket(
                        client = fallbackClient,
                        url = fallbackUrl,
                        routeLabel = fallbackLabel,
                        bearerToken = bearerToken,
                        gen = gen,
                        fallbackClient = null,
                        fallbackUrl = null,
                        fallbackLabel = null
                    )
                    return
                }
                val codeInfo = response?.code?.let { "HTTP $it · " } ?: ""
                listener.onDisconnected("$codeInfo${t.message ?: "Verbindungsfehler"}")
            }
        })
        webSocket = ws
    }

    fun disconnect() {
        generation.incrementAndGet()
        isConnected = false
        webSocket?.close(1000, "Watch disconnect")
        webSocket = null
    }

    fun sendAudioChunk(pcm16k: ByteArray): Boolean {
        val ws = webSocket ?: return false
        if (!isConnected) return false
        return ws.send(pcm16k.toByteString())
    }

    fun sendStartLive() {
        val ws = webSocket ?: return
        if (!isConnected) return
        ws.send(JSONObject().put("type", "start_live").put("mode", "live").toString())
    }

    fun sendStopLive() {
        val ws = webSocket ?: return
        if (!isConnected) return
        ws.send(JSONObject().put("type", "stop_live").toString())
    }

    private fun normalizeWsUrl(raw: String): String {
        val trimmed = raw.trim().removeSuffix("/")
        if (trimmed.isEmpty()) return ""
        val withScheme = when {
            trimmed.startsWith("https://", ignoreCase = true) -> "wss://" + trimmed.substring(8)
            trimmed.startsWith("http://", ignoreCase = true) -> "ws://" + trimmed.substring(7)
            trimmed.startsWith("wss://", ignoreCase = true) || trimmed.startsWith("ws://", ignoreCase = true) -> trimmed
            else -> "wss://$trimmed"
        }
        return if (withScheme.endsWith("/ws")) withScheme else "$withScheme/ws"
    }

    companion object {
        private const val TAG = "JarvisWearWS"
    }
}
