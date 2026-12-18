package com.jarvis.voice

import android.app.Application
import androidx.lifecycle.AndroidViewModel
import kotlinx.coroutines.flow.StateFlow

/**
 * Thin ViewModel delegating all state & voice control to the app-scoped JarvisSessionManager,
 * so the HUD seamlessly shares the exact same live voice session with WakeWordService.
 */
class JarvisViewModel(application: Application) : AndroidViewModel(application) {

    private val session = JarvisSessionManager.getInstance(application.applicationContext)
    val ui: StateFlow<JarvisUiState> = session.ui

    fun connect() = session.connect()

    fun saveSettings(
        serverUrl: String,
        externalUrl: String,
        bridgeToken: String,
        wakeThreshold: Float,
        preferFallback: Boolean
    ) = session.saveSettings(serverUrl, externalUrl, bridgeToken, wakeThreshold, preferFallback)

    fun setWakeWordEnabled(enabled: Boolean) = session.setWakeWordEnabled(enabled)
    fun ensureWakeWordServiceIfEnabled() = session.ensureWakeWordServiceIfEnabled()
    fun refreshBatteryOptimizationState() = session.refreshBatteryOptimizationState()
    fun onOrbTapped() = session.onOrbTapped()
    fun triggerAutoStartFromWakeWord() = session.triggerAutoStartFromWakeWord()
    fun startVoiceSession() = session.startVoiceSession()
    fun stopVoiceSession() = session.stopVoiceSession()
    fun sendTextPrompt(text: String) = session.sendTextPrompt(text)
    fun respondApproval(approved: Boolean) = session.respondApproval(approved)
    fun resetConversation() = session.resetConversation()
}
