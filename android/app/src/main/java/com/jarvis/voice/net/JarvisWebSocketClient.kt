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

interface JarvisSocketListener {
    fun onConnected()
    fun onDisconnected(reason: String)
    fun onJsonMessage(json: JSONObject)
    fun onAudioBytes(pcm24k: ByteArray)
}

class JarvisWebSocketClient(
    private val listener: JarvisSocketListener
) {
    private val client = OkHttpClient.Builder()
        .pingInterval(20, TimeUnit.SECONDS)
        .connectTimeout(10, TimeUnit.SECONDS)
        .readTimeout(0, TimeUnit.MILLISECONDS)
        .build()

    @Volatile
    private var webSocket: WebSocket? = null

    @Volatile
    var isConnected: Boolean = false
        private set

    fun connect(serverUrl: String, bearerToken: String) {
        disconnect()
        val trimmedUrl = serverUrl.trim()
        if (trimmedUrl.isEmpty()) {
            listener.onDisconnected("Keine Server-URL konfiguriert")
            return
        }

        val reqBuilder = Request.Builder().url(trimmedUrl)
        if (bearerToken.isNotBlank()) {
            reqBuilder.addHeader("Authorization", "Bearer ${bearerToken.trim()}")
        }

        webSocket = client.newWebSocket(reqBuilder.build(), object : WebSocketListener() {
            override fun onOpen(webSocket: WebSocket, response: Response) {
                isConnected = true
                listener.onConnected()
            }

            override fun onMessage(webSocket: WebSocket, text: String) {
                try {
                    listener.onJsonMessage(JSONObject(text))
                } catch (e: Exception) {
                    Log.w(TAG, "Failed to parse JSON message", e)
                }
            }

            override fun onMessage(webSocket: WebSocket, bytes: ByteString) {
                listener.onAudioBytes(bytes.toByteArray())
            }

            override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
                isConnected = false
                webSocket.close(1000, null)
                listener.onDisconnected(reason.ifBlank { "Verbindung geschlossen ($code)" })
            }

            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                isConnected = false
                val codeInfo = response?.code?.let { "HTTP $it · " } ?: ""
                listener.onDisconnected("$codeInfo${t.message ?: "Verbindungsfehler"}")
            }
        })
    }

    fun disconnect() {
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

    companion object {
        private const val TAG = "JarvisWS"
    }
}
