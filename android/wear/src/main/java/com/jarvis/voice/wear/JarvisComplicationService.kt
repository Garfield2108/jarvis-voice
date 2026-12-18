package com.jarvis.voice.wear

import android.app.PendingIntent
import android.content.Intent
import android.graphics.drawable.Icon
import androidx.wear.watchface.complications.data.ComplicationData
import androidx.wear.watchface.complications.data.ComplicationType
import androidx.wear.watchface.complications.data.MonochromaticImage
import androidx.wear.watchface.complications.data.MonochromaticImageComplicationData
import androidx.wear.watchface.complications.data.PlainComplicationText
import androidx.wear.watchface.complications.data.ShortTextComplicationData
import androidx.wear.watchface.complications.data.SmallImage
import androidx.wear.watchface.complications.data.SmallImageComplicationData
import androidx.wear.watchface.complications.data.SmallImageType
import androidx.wear.watchface.complications.datasource.ComplicationRequest
import androidx.wear.watchface.complications.datasource.SuspendingComplicationDataSourceService

/**
 * Watch Face Complication placing a 1-tap J.A.R.V.I.S. Arc Reactor icon directly on
 * Andy's Pixel Watch 5 watch face — tapping opens and immediately starts listening!
 */
class JarvisComplicationService : SuspendingComplicationDataSourceService() {

    private fun tapPendingIntent(): PendingIntent {
        val intent = Intent(this, WearMainActivity::class.java).apply {
            action = WearMainActivity.ACTION_AUTO_START
            putExtra(WearMainActivity.EXTRA_AUTO_START, true)
            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP)
        }
        return PendingIntent.getActivity(
            this,
            5202,
            intent,
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT
        )
    }

    override fun getPreviewData(type: ComplicationType): ComplicationData? = buildData(type)

    override suspend fun onComplicationRequest(request: ComplicationRequest): ComplicationData? {
        return buildData(request.complicationType)
    }

    private fun buildData(type: ComplicationType): ComplicationData? {
        val desc = PlainComplicationText.Builder("J.A.R.V.I.S. Sprachassistent starten").build()
        val monoIcon = MonochromaticImage.Builder(
            Icon.createWithResource(this, R.drawable.ic_jarvis_notification)
        ).build()
        val tapAction = tapPendingIntent()

        return when (type) {
            ComplicationType.SHORT_TEXT -> {
                ShortTextComplicationData.Builder(
                    text = PlainComplicationText.Builder("JARVIS").build(),
                    contentDescription = desc
                )
                    .setMonochromaticImage(monoIcon)
                    .setTapAction(tapAction)
                    .build()
            }

            ComplicationType.MONOCHROMATIC_IMAGE -> {
                MonochromaticImageComplicationData.Builder(
                    monochromaticImage = monoIcon,
                    contentDescription = desc
                )
                    .setTapAction(tapAction)
                    .build()
            }

            ComplicationType.SMALL_IMAGE -> {
                val img = SmallImage.Builder(
                    Icon.createWithResource(this, R.drawable.ic_jarvis_notification),
                    SmallImageType.ICON
                ).build()
                SmallImageComplicationData.Builder(
                    smallImage = img,
                    contentDescription = desc
                )
                    .setTapAction(tapAction)
                    .build()
            }

            else -> null
        }
    }
}
