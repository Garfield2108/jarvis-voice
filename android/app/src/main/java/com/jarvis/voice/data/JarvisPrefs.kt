package com.jarvis.voice.data

import android.content.Context
import android.content.SharedPreferences

class JarvisPrefs(context: Context) {
    private val prefs: SharedPreferences =
        context.getSharedPreferences("jarvis_voice_prefs", Context.MODE_PRIVATE)

    var serverUrl: String
        get() = prefs.getString(KEY_SERVER_URL, DEFAULT_SERVER_URL) ?: DEFAULT_SERVER_URL
        set(value) = prefs.edit().putString(KEY_SERVER_URL, value.trim()).apply()

    var externalUrl: String
        get() = prefs.getString(KEY_EXTERNAL_URL, DEFAULT_EXTERNAL_URL) ?: DEFAULT_EXTERNAL_URL
        set(value) = prefs.edit().putString(KEY_EXTERNAL_URL, value.trim()).apply()

    var bridgeToken: String
        get() = prefs.getString(KEY_BRIDGE_TOKEN, "") ?: ""
        set(value) = prefs.edit().putString(KEY_BRIDGE_TOKEN, value.trim()).apply()

    var wakeWordEnabled: Boolean
        get() = prefs.getBoolean(KEY_WAKE_WORD_ENABLED, false)
        set(value) = prefs.edit().putBoolean(KEY_WAKE_WORD_ENABLED, value).apply()

    var wakeWordThreshold: Float
        get() {
            // Auto-migrate legacy thresholds to balanced 0.52f sweet spot for German "Hey Jarvis"
            if (!prefs.getBoolean(KEY_THRESHOLD_MIGRATED_V3, false)) {
                prefs.edit()
                    .putFloat(KEY_WAKE_WORD_THRESHOLD, DEFAULT_WAKE_THRESHOLD)
                    .putBoolean(KEY_THRESHOLD_MIGRATED_V3, true)
                    .apply()
            }
            return prefs.getFloat(KEY_WAKE_WORD_THRESHOLD, DEFAULT_WAKE_THRESHOLD)
        }
        set(value) = prefs.edit()
            .putFloat(KEY_WAKE_WORD_THRESHOLD, value.coerceIn(0.25f, 0.90f))
            .putBoolean(KEY_THRESHOLD_MIGRATED_V3, true)
            .apply()

    var preferFallbackMode: Boolean
        get() = prefs.getBoolean(KEY_PREFER_FALLBACK, false)
        set(value) = prefs.edit().putBoolean(KEY_PREFER_FALLBACK, value).apply()

    companion object {
        const val DEFAULT_SERVER_URL = "ws://192.168.0.8:8765/ws"
        const val DEFAULT_EXTERNAL_URL = "wss://jarvis-voice.tail67be4e.ts.net/ws"
        const val DEFAULT_WAKE_THRESHOLD = 0.52f
        private const val KEY_SERVER_URL = "server_url"
        private const val KEY_EXTERNAL_URL = "external_url"
        private const val KEY_BRIDGE_TOKEN = "bridge_token"
        private const val KEY_WAKE_WORD_ENABLED = "wake_word_enabled"
        private const val KEY_WAKE_WORD_THRESHOLD = "wake_word_threshold"
        private const val KEY_THRESHOLD_MIGRATED_V3 = "wake_word_threshold_migrated_v3"
        private const val KEY_PREFER_FALLBACK = "prefer_fallback"
    }
}
