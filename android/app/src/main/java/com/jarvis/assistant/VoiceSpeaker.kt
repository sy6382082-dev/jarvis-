package com.jarvis.assistant

import android.content.Context
import android.os.Handler
import android.os.Looper
import android.speech.tts.TextToSpeech
import android.speech.tts.UtteranceProgressListener
import java.util.Locale
import java.util.UUID

class VoiceSpeaker(
    context: Context,
    private val onSpeakingChanged: (Boolean) -> Unit
) : TextToSpeech.OnInitListener {

    private val mainHandler = Handler(Looper.getMainLooper())
    private var tts: TextToSpeech? = TextToSpeech(context.applicationContext, this)
    private var ready = false

    override fun onInit(status: Int) {
        if (status != TextToSpeech.SUCCESS) return
        val engine = tts ?: return
        engine.language = Locale.US

        // Prefer a natural offline English male voice when present on the device.
        val preferredVoice = engine.voices?.firstOrNull { voice ->
            voice.locale.language == "en" &&
                !voice.isNetworkConnectionRequired &&
                (voice.name.contains("male", ignoreCase = true) ||
                    voice.name.contains("iol", ignoreCase = true) ||
                    voice.name.contains("tpd", ignoreCase = true))
        } ?: engine.voices?.firstOrNull { voice ->
            voice.locale == Locale.US && !voice.isNetworkConnectionRequired
        }
        if (preferredVoice != null) {
            engine.voice = preferredVoice
        }

        engine.setOnUtteranceProgressListener(object : UtteranceProgressListener() {
            override fun onStart(utteranceId: String?) {
                mainHandler.post { onSpeakingChanged(true) }
            }

            override fun onDone(utteranceId: String?) {
                mainHandler.post { onSpeakingChanged(false) }
            }

            @Deprecated("Deprecated in Java")
            override fun onError(utteranceId: String?) {
                mainHandler.post { onSpeakingChanged(false) }
            }
        })
        ready = true
    }

    fun speak(text: String) {
        val clean = text.trim()
        if (!ready || clean.isEmpty()) {
            mainHandler.post { onSpeakingChanged(false) }
            return
        }
        mainHandler.post { onSpeakingChanged(true) }
        tts?.speak(clean, TextToSpeech.QUEUE_FLUSH, null, UUID.randomUUID().toString())
    }

    fun shutdown() {
        tts?.stop()
        tts?.shutdown()
        tts = null
    }
}
