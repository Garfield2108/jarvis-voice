package com.jarvis.voice.wear

import android.Manifest
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import android.os.Bundle
import android.view.WindowManager
import androidx.activity.ComponentActivity
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.compose.setContent
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.core.content.ContextCompat
import androidx.wear.compose.material.Chip
import androidx.wear.compose.material.ChipDefaults
import androidx.wear.compose.material.CompactChip
import androidx.wear.compose.material.MaterialTheme
import androidx.wear.compose.material.Text

class WearMainActivity : ComponentActivity() {

    private lateinit var session: WearSessionManager

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        session = WearSessionManager.getInstance(applicationContext)
        WearConfigHelper.syncFromPhone(applicationContext)
        handleIntent(intent)

        setContent {
            MaterialTheme {
                val state by session.ui.collectAsState()
                LaunchedEffect(state.liveActive) {
                    if (state.liveActive) {
                        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
                    } else {
                        window.clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
                    }
                }
                JarvisWearScreen(session = session, state = state)
            }
        }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        handleIntent(intent)
    }

    override fun onStop() {
        super.onStop()
        // Release idle socket when user exits watch app so standby battery drain stays 0 %
        session.disconnectIfIdle()
    }

    private fun handleIntent(intent: Intent?) {
        val autoStart = intent?.getBooleanExtra(EXTRA_AUTO_START, false) == true ||
            intent?.action == ACTION_AUTO_START
        val hasMicPerm = ContextCompat.checkSelfPermission(
            this,
            Manifest.permission.RECORD_AUDIO
        ) == PackageManager.PERMISSION_GRANTED
        if (autoStart && hasMicPerm) {
            session.startOrConnectAndStart()
        } else if (WearPrefs(this).bridgeToken.isNotBlank() && !session.ui.value.connected) {
            session.connect()
        }
    }

    companion object {
        const val ACTION_AUTO_START = "com.jarvis.voice.wear.AUTO_START"
        const val EXTRA_AUTO_START = "extra_auto_start"
    }
}

@Composable
private fun JarvisWearScreen(
    session: WearSessionManager,
    state: WearUiState
) {
    val context = LocalContext.current
    val perms = remember {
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
    ) { }

    LaunchedEffect(Unit) {
        val missing = perms.any {
            ContextCompat.checkSelfPermission(context, it) != PackageManager.PERMISSION_GRANTED
        }
        if (missing) {
            permLauncher.launch(perms)
        }
    }

    Box(
        modifier = Modifier
            .fillMaxSize()
            .background(
                Brush.radialGradient(
                    colors = listOf(Color(0xFF0C1E3A), Color(0xFF050A14))
                )
            )
            .padding(horizontal = 14.dp, vertical = 10.dp),
        contentAlignment = Alignment.Center
    ) {
        Column(
            modifier = Modifier.fillMaxSize(),
            horizontalAlignment = Alignment.CenterHorizontally,
            verticalArrangement = Arrangement.Center
        ) {
            Text(
                text = if (state.connected) {
                    "● ${state.routeLabel.ifBlank { "ONLINE" }}"
                } else if (state.hasToken) {
                    "○ OFFLINE"
                } else {
                    "⌚ SYNC NÖTIG"
                },
                color = if (state.connected) Color(0xFF10B981) else Color(0xFF94A3B8),
                fontSize = 9.sp,
                fontWeight = FontWeight.Bold,
                letterSpacing = 1.4.sp
            )

            Spacer(modifier = Modifier.height(4.dp))

            WearArcReactor(
                state = state.voiceState,
                amplitude = state.amplitude,
                size = if (state.lastTranscript.isNotBlank()) 96.dp else 116.dp,
                onClick = { session.onOrbTapped() }
            )

            Spacer(modifier = Modifier.height(4.dp))

            Text(
                text = state.detail,
                color = Color(0xFF94A3B8),
                fontSize = 10.sp,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
                textAlign = TextAlign.Center
            )

            if (state.lastTranscript.isNotBlank()) {
                Spacer(modifier = Modifier.height(3.dp))
                Text(
                    text = "${state.lastSpeaker}: ${state.lastTranscript}",
                    color = Color(0xFFE2E8F0),
                    fontSize = 10.sp,
                    lineHeight = 12.sp,
                    maxLines = 2,
                    overflow = TextOverflow.Ellipsis,
                    textAlign = TextAlign.Center,
                    modifier = Modifier.fillMaxWidth(0.9f)
                )
            }

            Spacer(modifier = Modifier.height(5.dp))

            when {
                !state.hasToken -> {
                    CompactChip(
                        onClick = { session.requestSyncFromPhone() },
                        label = { Text("Vom Handy laden", fontSize = 10.sp) },
                        colors = ChipDefaults.primaryChipColors(
                            backgroundColor = Color(0xFF0E7490),
                            contentColor = Color.White
                        )
                    )
                }
                state.liveActive -> {
                    CompactChip(
                        onClick = { session.stopVoiceSession() },
                        label = { Text("Stop", fontSize = 10.sp) },
                        colors = ChipDefaults.primaryChipColors(
                            backgroundColor = Color(0xFF7F1D1D),
                            contentColor = Color.White
                        )
                    )
                }
                !state.connected -> {
                    Chip(
                        onClick = { session.connect() },
                        label = { Text("Neu verbinden", fontSize = 10.sp) },
                        colors = ChipDefaults.primaryChipColors(
                            backgroundColor = Color(0xFF0E7490),
                            contentColor = Color.White
                        ),
                        modifier = Modifier.height(32.dp)
                    )
                }
            }
        }
    }
}
