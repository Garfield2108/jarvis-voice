package com.jarvis.voice.wear

import androidx.compose.animation.core.FastOutSlowInEasing
import androidx.compose.animation.core.LinearEasing
import androidx.compose.animation.core.RepeatMode
import androidx.compose.animation.core.animateFloat
import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.animation.core.infiniteRepeatable
import androidx.compose.animation.core.rememberInfiniteTransition
import androidx.compose.animation.core.tween
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.clickable
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.size
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.drawscope.rotate
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.wear.compose.material.Text

@Composable
fun WearArcReactor(
    state: String,
    amplitude: Float,
    size: Dp = 112.dp,
    onClick: () -> Unit
) {
    val primaryColor = when (state) {
        "listening" -> Color(0xFF10B981)
        "building", "thinking" -> Color(0xFFF59E0B)
        "error" -> Color(0xFFEF4444)
        else -> Color(0xFF22D3EE)
    }

    val transition = rememberInfiniteTransition(label = "wearArc")
    val outerAngle by transition.animateFloat(
        initialValue = 0f,
        targetValue = 360f,
        animationSpec = infiniteRepeatable(
            animation = tween(durationMillis = if (state == "building") 2200 else 8000, easing = LinearEasing)
        ),
        label = "wearOuter"
    )
    val innerAngle by transition.animateFloat(
        initialValue = 360f,
        targetValue = 0f,
        animationSpec = infiniteRepeatable(
            animation = tween(durationMillis = 5000, easing = LinearEasing)
        ),
        label = "wearInner"
    )
    val pulse by transition.animateFloat(
        initialValue = 0.94f,
        targetValue = 1.04f,
        animationSpec = infiniteRepeatable(
            animation = tween(durationMillis = 1400, easing = FastOutSlowInEasing),
            repeatMode = RepeatMode.Reverse
        ),
        label = "wearPulse"
    )
    val smoothAmp by animateFloatAsState(
        targetValue = amplitude.coerceIn(0f, 1f),
        animationSpec = tween(durationMillis = 80),
        label = "wearAmp"
    )

    val label = when (state) {
        "connecting" -> "VERBINDE"
        "listening" -> "HÖRE ZU"
        "speaking" -> "SPRICHT"
        "building" -> "BAUT…"
        "thinking" -> "DENKT"
        "error" -> "OFFLINE"
        else -> "JARVIS"
    }

    Box(
        modifier = Modifier
            .size(size)
            .clickable(
                indication = null,
                interactionSource = remember { MutableInteractionSource() },
                onClick = onClick
            ),
        contentAlignment = Alignment.Center
    ) {
        Canvas(modifier = Modifier.size(size)) {
            val c = Offset(this.size.width / 2f, this.size.height / 2f)
            val baseR = this.size.minDimension * 0.43f
            val reactR = baseR * (pulse + smoothAmp * 0.14f)

            drawCircle(
                brush = Brush.radialGradient(
                    colors = listOf(
                        primaryColor.copy(alpha = 0.34f + smoothAmp * 0.25f),
                        primaryColor.copy(alpha = 0.09f),
                        Color.Transparent
                    ),
                    center = c,
                    radius = this.size.minDimension * 0.52f
                ),
                center = c,
                radius = this.size.minDimension * 0.52f
            )

            rotate(degrees = outerAngle, pivot = c) {
                val topLeft = Offset(c.x - reactR, c.y - reactR)
                val arcSize = Size(reactR * 2f, reactR * 2f)
                for (i in 0 until 6) {
                    drawArc(
                        color = primaryColor.copy(alpha = 0.9f),
                        startAngle = i * 60f + 8f,
                        sweepAngle = 42f,
                        useCenter = false,
                        topLeft = topLeft,
                        size = arcSize,
                        style = Stroke(width = 3.5.dp.toPx(), cap = StrokeCap.Round)
                    )
                }
            }

            rotate(degrees = innerAngle, pivot = c) {
                val r = reactR * 0.76f
                val topLeft = Offset(c.x - r, c.y - r)
                val arcSize = Size(r * 2f, r * 2f)
                for (i in 0 until 3) {
                    drawArc(
                        color = primaryColor.copy(alpha = 0.55f),
                        startAngle = i * 120f + 12f,
                        sweepAngle = 80f,
                        useCenter = false,
                        topLeft = topLeft,
                        size = arcSize,
                        style = Stroke(width = 2.dp.toPx(), cap = StrokeCap.Round)
                    )
                }
            }

            drawCircle(color = Color(0xFF061124), radius = reactR * 0.62f, center = c)
            drawCircle(
                color = primaryColor.copy(alpha = 0.95f),
                radius = reactR * 0.62f,
                center = c,
                style = Stroke(width = 1.6.dp.toPx())
            )
        }

        Text(
            text = label,
            color = Color(0xFFE0F9FF),
            fontSize = 11.sp,
            fontWeight = FontWeight.Bold,
            letterSpacing = 1.4.sp
        )
    }
}
