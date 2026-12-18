package com.jarvis.voice.net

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

interface JarvisSocketListener {
    fun onConnected(routeLabel: String)
    fun onDisconnected(reason: String)
    fun onJsonMessage(json: JSONObject)
    fun onAudioBytes(pcm24k: ByteArray)
}

/**
 * Dual-URL OkHttp WebSocket client:
 * Tries the local HomeWlan URL first (fast 2.5s timeout), and automatically fails over
 * to the encrypted external WSS URL (without needing Tailscale!) when away from home.
 */
class JarvisWebSocketClient(
    private val listener: JarvisSocketListener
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
    private var preferExternalFirst: Boolean = false

    private val generation = AtomicInteger(0)

    fun connectWithFailover(localUrl: String, externalUrl: String, bearerToken: String) {
        disconnect()
        val gen = generation.incrementAndGet()
        val cleanLocal = normalizeWsUrl(localUrl)
        val cleanExternal = normalizeWsUrl(externalUrl)

        val tryExternalFirst = preferExternalFirst && cleanExternal.isNotEmpty()
        when {
            tryExternalFirst -> {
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
                    fallbackClient = null,
                    fallbackUrl = null,
                    fallbackLabel = null
                )
            }
            else -> listener.onDisconnected("Keine Server-URL konfiguriert")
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
                preferExternalFirst = (routeLabel == "EXTERN")
                listener.onConnected(routeLabel)
            }

            override fun onMessage(webSocket: WebSocket, text: String) {
                if (generation.get() != gen) return
                try {
                    listener.onJsonMessage(JSONObject(text))
                } catch (e: Exception) {
                    Log.w(TAG, "Failed to parse JSON message", e)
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
                listener.onDisconnected(reason.ifBlank { "Verbindung geschlossen ($code)" })
            }

            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                if (generation.get() != gen) return
                isConnected = false
                if (!fallbackUrl.isNullOrBlank() && fallbackClient != null && fallbackLabel != null) {
                    Log.i(TAG, "Route $routeLabel unreachable ($url), failing over to $fallbackLabel")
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
        webSocket?.close(1000, "Client disconnect")
        webSocket = null
    }

    fun sendAudioChunk(pcm16k: ByteArray): Boolean {
        val ws = webSocket ?: return false
        if (!isConnected) return false
        return ws.send(pcm16k.toByteString())
    }

    fun sendJson(obj: JSONObject): Boolean {
        val ws = webSocket ?: return false
        if (!isConnected) return false
        return ws.send(obj.toString())
    }

    fun sendStartLive(mode: String = "live") {
        sendJson(JSONObject().put("type", "start_live").put("mode", mode))
    }

    fun sendStopLive() {
        sendJson(JSONObject().put("type", "stop_live"))
    }

    fun sendAudioEnd() {
        sendJson(JSONObject().put("type", "audio_end"))
    }

    fun sendTextPrompt(text: String) {
        sendJson(JSONObject().put("type", "text_prompt").put("text", text))
    }

    fun sendApproval(approvalId: String, approved: Boolean) {
        sendJson(
            JSONObject()
                .put("type", "approval_response")
                .put("approval_id", approvalId)
                .put("approved", approved)
        )
    }

    fun sendNewConversation() {
        sendJson(JSONObject().put("type", "new_conversation"))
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
        private const val TAG = "JarvisWS"
    }
}
