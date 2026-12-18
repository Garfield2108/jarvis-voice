package com.jarvis.voice.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Slider
import androidx.compose.material3.SliderDefaults
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.jarvis.voice.JarvisUiState

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun SettingsSheet(
    state: JarvisUiState,
    onDismiss: () -> Unit,
    onOpenBatterySettings: () -> Unit,
    onSyncToWatch: () -> Unit,
    onSave: (serverUrl: String, externalUrl: String, token: String, threshold: Float, preferFallback: Boolean) -> Unit
) {
    var serverUrl by remember { mutableStateOf(state.serverUrl) }
    var externalUrl by remember { mutableStateOf(state.externalUrl) }
    var token by remember { mutableStateOf(state.bridgeToken) }
    var threshold by remember { mutableFloatStateOf(state.wakeThreshold) }
    var preferFallback by remember { mutableStateOf(state.preferFallback) }
    var watchSynced by remember { mutableStateOf(false) }

    ModalBottomSheet(
        onDismissRequest = onDismiss,
        containerColor = Color(0xFF0A1426),
        contentColor = Color(0xFFE2E8F0)
    ) {
        Column(
            modifier = Modifier
                .fillMaxWidth()
                .padding(horizontal = 20.dp, vertical = 8.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp)
        ) {
            Text(
                text = "J.A.R.V.I.S. KONFIGURATION",
                color = Color(0xFF22D3EE),
                fontSize = 14.sp,
                fontWeight = FontWeight.Bold,
                letterSpacing = 1.6.sp
            )

            OutlinedTextField(
                value = serverUrl,
                onValueChange = { serverUrl = it },
                label = { Text("Heim-URL (WLAN)") },
                singleLine = true,
                modifier = Modifier.fillMaxWidth()
            )

            OutlinedTextField(
                value = externalUrl,
                onValueChange = { externalUrl = it },
                label = { Text("Externe WSS-URL (unterwegs ohne Tailscale)") },
                placeholder = { Text("wss://jarvis.deinedomain.ch/ws") },
                singleLine = true,
                modifier = Modifier.fillMaxWidth()
            )

            OutlinedTextField(
                value = token,
                onValueChange = { token = it },
                label = { Text("Bridge Bearer Token") },
                visualTransformation = PasswordVisualTransformation(),
                singleLine = true,
                modifier = Modifier.fillMaxWidth()
            )

            Column {
                Text(
                    text = "„Hey Jarvis“-Schwelle: ${"%.2f".format(threshold)} (niedriger = empfindlicher)",
                    fontSize = 12.sp,
                    color = Color(0xFF94A3B8)
                )
                Slider(
                    value = threshold,
                    onValueChange = { threshold = it },
                    valueRange = 0.25f..0.85f,
                    colors = SliderDefaults.colors(
                        thumbColor = Color(0xFF22D3EE),
                        activeTrackColor = Color(0xFF22D3EE)
                    )
                )
            }

            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically
            ) {
                Column(modifier = Modifier.weight(1f)) {
                    Text("0-€-Fallback erzwingen", fontSize = 14.sp, fontWeight = FontWeight.Medium)
                    Text(
                        "Nutzt Android STT/TTS direkt mit agy statt Gemini Live",
                        fontSize = 11.sp,
                        color = Color(0xFF94A3B8)
                    )
                }
                Switch(checked = preferFallback, onCheckedChange = { preferFallback = it })
            }

            OutlinedButton(
                onClick = onOpenBatterySettings,
                modifier = Modifier.fillMaxWidth()
            ) {
                Text(
                    text = if (state.batteryOptimizationIgnored) {
                        "✅ Hintergrund-Akku: Uneingeschränkt"
                    } else {
                        "⚠️ Hintergrund-Akku optimieren → Uneingeschränkt setzen"
                    },
                    fontSize = 12.sp,
                    color = if (state.batteryOptimizationIgnored) Color(0xFF10B981) else Color(0xFFF59E0B)
                )
            }

            OutlinedButton(
                onClick = {
                    onSyncToWatch()
                    watchSynced = true
                },
                modifier = Modifier.fillMaxWidth()
            ) {
                Text(
                    text = if (watchSynced) "✅ Konfiguration an Pixel Watch gesendet" else "⌚ An Pixel Watch senden",
                    fontSize = 12.sp,
                    color = Color(0xFF22D3EE)
                )
            }

            Button(
                onClick = {
                    onSave(serverUrl, externalUrl, token, threshold, preferFallback)
                    onDismiss()
                },
                modifier = Modifier.fillMaxWidth(),
                colors = ButtonDefaults.buttonColors(containerColor = Color(0xFF0E7490))
            ) {
                Text("Speichern & Verbinden", fontWeight = FontWeight.Bold)
            }

            Spacer(modifier = Modifier.height(20.dp))
        }
    }
}
