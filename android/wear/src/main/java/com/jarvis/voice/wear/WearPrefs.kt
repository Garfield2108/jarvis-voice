package com.jarvis.voice.wear

import android.content.Context
import android.content.SharedPreferences

class WearPrefs(context: Context) {
    private val prefs: SharedPreferences =
        context.getSharedPreferences("jarvis_wear_prefs", Context.MODE_PRIVATE)

    var serverUrl: String
        get() = prefs.getString(KEY_SERVER_URL, DEFAULT_SERVER_URL) ?: DEFAULT_SERVER_URL
        set(value) = prefs.edit().putString(KEY_SERVER_URL, value.trim()).apply()

    var externalUrl: String
        get() = prefs.getString(KEY_EXTERNAL_URL, DEFAULT_EXTERNAL_URL) ?: DEFAULT_EXTERNAL_URL
        set(value) = prefs.edit().putString(KEY_EXTERNAL_URL, value.trim()).apply()

    var bridgeToken: String
        get() = prefs.getString(KEY_BRIDGE_TOKEN, "") ?: ""
        set(value) = prefs.edit().putString(KEY_BRIDGE_TOKEN, value.trim()).apply()

    companion object {
        const val DEFAULT_SERVER_URL = "ws://192.168.0.8:8765/ws"
        const val DEFAULT_EXTERNAL_URL = "wss://jarvis-voice.tail67be4e.ts.net/ws"
        private const val KEY_SERVER_URL = "server_url"
        private const val KEY_EXTERNAL_URL = "external_url"
        private const val KEY_BRIDGE_TOKEN = "bridge_token"
    }
}
