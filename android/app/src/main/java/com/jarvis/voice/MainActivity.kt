package com.jarvis.voice

import android.Manifest
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.provider.Settings
import androidx.activity.ComponentActivity
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.compose.setContent
import androidx.activity.result.contract.ActivityResultContracts
import androidx.activity.viewModels
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.safeDrawingPadding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material.icons.filled.Settings
import androidx.compose.material.icons.filled.Stop
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Surface
import androidx.compose.material3.Switch
import androidx.compose.material3.SwitchDefaults
import androidx.compose.material3.Text
import androidx.compose.material3.darkColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.core.content.ContextCompat
import com.jarvis.voice.ui.ArcReactorOrb
import com.jarvis.voice.ui.SettingsSheet
import com.jarvis.voice.ui.WorkbenchPanel
import com.jarvis.voice.wear.WearConfigSync

class MainActivity : ComponentActivity() {

    private val vm: JarvisViewModel by viewModels()

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        handleLaunchIntent(intent)

        setContent {
            MaterialTheme(
                colorScheme = darkColorScheme(
                    primary = Color(0xFF22D3EE),
                    background = Color(0xFF050A14),
                    surface = Color(0xFF0A1426)
                )
            ) {
                JarvisHudScreen(vm)
            }
        }
    }

    override fun onResume() {
        super.onResume()
        vm.refreshBatteryOptimizationState()
        vm.ensureWakeWordServiceIfEnabled()
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        handleLaunchIntent(intent)
    }

    private fun handleLaunchIntent(intent: Intent?) {
        val autoStart = intent?.getBooleanExtra(EXTRA_AUTO_START_LIVE, false) == true ||
            intent?.action == Intent.ACTION_ASSIST ||
            intent?.action == Intent.ACTION_VOICE_COMMAND
        if (autoStart) {
            vm.triggerAutoStartFromWakeWord()
        }
    }

    companion object {
        const val EXTRA_AUTO_START_LIVE = "com.jarvis.voice.AUTO_START_LIVE"
    }
}

@Composable
private fun JarvisHudScreen(vm: JarvisViewModel) {
    val state by vm.ui.collectAsState()
    val context = LocalContext.current
    var showSettings by remember { mutableStateOf(false) }

    val permissionsToRequest = remember {
        buildList {
            add(Manifest.permission.RECORD_AUDIO)
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
                add(Manifest.permission.BLUETOOTH_CONNECT)
            }
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                add(Manifest.permission.POST_NOTIFICATIONS)
            }
        }.toTypedArray()
    }

    val permLauncher = rememberLauncherForActivityResult(
        contract = ActivityResultContracts.RequestMultiplePermissions()
    ) {
        vm.ensureWakeWordServiceIfEnabled()
    }

    LaunchedEffect(Unit) {
        val missing = permissionsToRequest.any {
            ContextCompat.checkSelfPermission(context, it) != PackageManager.PERMISSION_GRANTED
        }
        if (missing) {
            permLauncher.launch(permissionsToRequest)
        } else {
            vm.ensureWakeWordServiceIfEnabled()
        }
    }

    Surface(
        modifier = Modifier
            .fillMaxSize()
            .background(
                Brush.radialGradient(
                    colors = listOf(Color(0xFF0C1C38), Color(0xFF050A14))
                )
            ),
        color = Color.Transparent
    ) {
        Column(
            modifier = Modifier
                .fillMaxSize()
                .safeDrawingPadding()
                .padding(14.dp)
        ) {
            TopHudBar(
                state = state,
                onOpenSettings = { showSettings = true },
                onReconnect = { vm.connect() }
            )

            Spacer(modifier = Modifier.height(12.dp))

            // Pixel 10 Pro Fold adaptive layout: unfolded (>= 600dp) = 2-pane Stark Workbench
            BoxWithConstraints(modifier = Modifier.weight(1f)) {
                val isUnfolded = maxWidth >= 600.dp
                if (isUnfolded) {
                    Row(
                        modifier = Modifier.fillMaxSize(),
                        horizontalArrangement = Arrangement.spacedBy(14.dp)
                    ) {
                        VoiceControlColumn(
                            state = state,
                            onOrbClick = { vm.onOrbTapped() },
                            onStopClick = { vm.stopVoiceSession() },
                            onResetClick = { vm.resetConversation() },
                            onWakeToggle = { vm.setWakeWordEnabled(it) },
                            onOpenBatterySettings = { openBatterySettings(context) },
                            modifier = Modifier
                                .width(320.dp)
                                .fillMaxHeight()
                        )
                        WorkbenchPanel(
                            feed = state.feed,
                            pendingApproval = state.pendingApproval,
                            onSendPrompt = { vm.sendTextPrompt(it) },
                            onApprovalDecision = { vm.respondApproval(it) },
                            modifier = Modifier
                                .weight(1f)
                                .fillMaxHeight()
                        )
                    }
                } else {
                    Column(
                        modifier = Modifier.fillMaxSize(),
                        verticalArrangement = Arrangement.spacedBy(12.dp)
                    ) {
                        VoiceControlColumn(
                            state = state,
                            onOrbClick = { vm.onOrbTapped() },
                            onStopClick = { vm.stopVoiceSession() },
                            onResetClick = { vm.resetConversation() },
                            onWakeToggle = { vm.setWakeWordEnabled(it) },
                            onOpenBatterySettings = { openBatterySettings(context) },
                            compact = true,
                            modifier = Modifier.fillMaxWidth()
                        )
                        WorkbenchPanel(
                            feed = state.feed,
                            pendingApproval = state.pendingApproval,
                            onSendPrompt = { vm.sendTextPrompt(it) },
                            onApprovalDecision = { vm.respondApproval(it) },
                            modifier = Modifier
                                .weight(1f)
                                .fillMaxWidth()
                        )
                    }
                }
            }
        }
    }

    if (showSettings) {
        SettingsSheet(
            state = state,
            onDismiss = { showSettings = false },
            onOpenBatterySettings = { openBatterySettings(context) },
            onSyncToWatch = { WearConfigSync.pushCurrentPrefs(context) },
            onSave = { url, ext, tok, thr, fb -> vm.saveSettings(url, ext, tok, thr, fb) }
        )
    }
}

private fun openBatterySettings(context: Context) {
    val intent = Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS).apply {
        data = Uri.fromParts("package", context.packageName, null)
        addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
    }
    runCatching { context.startActivity(intent) }
}

@Composable
private fun TopHudBar(
    state: JarvisUiState,
    onOpenSettings: () -> Unit,
    onReconnect: () -> Unit
) {
    val budgetColor = when {
        state.budget.capped -> Color(0xFFEF4444)
        state.budget.warn -> Color(0xFFF59E0B)
        else -> Color(0xFF22D3EE)
    }
    val tierLabel = if (state.budget.freeTierMode) "FREE" else "PAID"

    Row(
        modifier = Modifier.fillMaxWidth(),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.SpaceBetween
    ) {
        Column {
            Text(
                text = "J.A.R.V.I.S.",
                color = Color(0xFF22D3EE),
                fontSize = 18.sp,
                fontWeight = FontWeight.ExtraBold,
                letterSpacing = 4.sp
            )
            Text(
                text = if (state.connected) {
                    val route = state.routeLabel.ifBlank { "ONLINE" }
                    "$route · ${state.model.ifBlank { state.mode.uppercase() }}"
                } else {
                    "OFFLINE"
                },
                color = if (state.connected) Color(0xFF10B981) else Color(0xFFEF4444),
                fontSize = 10.sp,
                letterSpacing = 1.5.sp
            )
        }

        Row(verticalAlignment = Alignment.CenterVertically) {
            Card(
                shape = RoundedCornerShape(999.dp),
                colors = CardDefaults.cardColors(containerColor = Color(0xFF0A1426)),
                border = BorderStroke(1.dp, budgetColor.copy(alpha = 0.65f))
            ) {
                Text(
                    text = "$tierLabel · $${"%.2f".format(state.budget.spentUsd)}/$${"%.2f".format(state.budget.limitUsd)}",
                    color = budgetColor,
                    fontSize = 11.sp,
                    fontWeight = FontWeight.SemiBold,
                    modifier = Modifier.padding(horizontal = 10.dp, vertical = 5.dp)
                )
            }
            IconButton(onClick = onReconnect) {
                Icon(Icons.Default.Refresh, contentDescription = "Neu verbinden", tint = Color(0xFF7B93B8))
            }
            IconButton(onClick = onOpenSettings) {
                Icon(Icons.Default.Settings, contentDescription = "Einstellungen", tint = Color(0xFF22D3EE))
            }
        }
    }
}

@Composable
private fun VoiceControlColumn(
    state: JarvisUiState,
    onOrbClick: () -> Unit,
    onStopClick: () -> Unit,
    onResetClick: () -> Unit,
    onWakeToggle: (Boolean) -> Unit,
    onOpenBatterySettings: () -> Unit,
    compact: Boolean = false,
    modifier: Modifier = Modifier
) {
    Card(
        modifier = modifier,
        shape = RoundedCornerShape(18.dp),
        colors = CardDefaults.cardColors(containerColor = Color(0xFF0A1426)),
        border = BorderStroke(1.dp, Color(0xFF17335C))
    ) {
        Column(
            modifier = Modifier
                .fillMaxWidth()
                .padding(14.dp),
            horizontalAlignment = Alignment.CenterHorizontally,
            verticalArrangement = Arrangement.spacedBy(10.dp)
        ) {
            ArcReactorOrb(
                state = state.voiceState,
                amplitude = state.amplitude,
                size = if (compact) 168.dp else 210.dp,
                onClick = onOrbClick
            )

            Text(
                text = state.detail,
                color = Color(0xFF94A3B8),
                fontSize = 12.sp,
                textAlign = TextAlign.Center
            )

            // "Werkstatt-Modus" Always-Listening Wake Word Toggle
            Card(
                modifier = Modifier.fillMaxWidth(),
                shape = RoundedCornerShape(12.dp),
                colors = CardDefaults.cardColors(containerColor = Color(0xFF071021)),
                border = BorderStroke(1.dp, Color(0xFF17335C))
            ) {
                Row(
                    modifier = Modifier
                        .fillMaxWidth()
                        .padding(horizontal = 12.dp, vertical = 6.dp),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.SpaceBetween
                ) {
                    Column(modifier = Modifier.weight(1f)) {
                        Text(
                            text = "„Hey Jarvis“ (Werkstatt-Modus)",
                            color = Color(0xFFE2E8F0),
                            fontSize = 13.sp,
                            fontWeight = FontWeight.SemiBold
                        )
                        Text(
                            text = if (!state.wakeModelsPresent) {
                                "ONNX-Modelle werden im CI-Build eingebettet"
                            } else if (state.wakeWordEnabled) {
                                "Aktiv · Score ${"%.2f".format(state.wakeLastScore)} · Peak ${"%.2f".format(state.wakePeakScore)} / ${"%.2f".format(state.wakeThreshold)} · RMS ${state.wakeRms}"
                            } else {
                                "Lokal aktiv – auch bei Display aus"
                            },
                            color = Color(0xFF64748B),
                            fontSize = 10.sp
                        )
                    }
                    Switch(
                        checked = state.wakeWordEnabled,
                        onCheckedChange = onWakeToggle,
                        colors = SwitchDefaults.colors(
                            checkedThumbColor = Color(0xFF050A14),
                            checkedTrackColor = Color(0xFF22D3EE)
                        )
                    )
                }
            }

            if (state.wakeWordEnabled && !state.batteryOptimizationIgnored) {
                OutlinedButton(
                    onClick = onOpenBatterySettings,
                    modifier = Modifier.fillMaxWidth(),
                    border = BorderStroke(1.dp, Color(0xFFF59E0B))
                ) {
                    Text(
                        text = "⚠️ Akku-Optimierung ausstellen (App-Akku → Uneingeschränkt)",
                        fontSize = 11.sp,
                        color = Color(0xFFF59E0B),
                        textAlign = TextAlign.Center
                    )
                }
            }

            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(8.dp)
            ) {
                OutlinedButton(
                    onClick = onResetClick,
                    modifier = Modifier.weight(1f),
                    border = BorderStroke(1.dp, Color(0xFF1E3A5F))
                ) {
                    Text("Neue Session", fontSize = 12.sp, color = Color(0xFF94A3B8))
                }
                OutlinedButton(
                    onClick = onStopClick,
                    modifier = Modifier.weight(1f),
                    border = BorderStroke(1.dp, Color(0xFF7F1D1D))
                ) {
                    Icon(Icons.Default.Stop, contentDescription = null, tint = Color(0xFFEF4444))
                    Spacer(Modifier.width(4.dp))
                    Text("Stop", fontSize = 12.sp, color = Color(0xFFEF4444))
                }
            }
        }
    }
}
