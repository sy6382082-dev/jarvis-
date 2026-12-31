package com.jarvis.assistant

import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject
import java.io.BufferedReader
import java.io.InputStreamReader
import java.io.OutputStreamWriter
import java.net.HttpURLConnection
import java.net.URL

class GeminiClient {

    private var activeModel = PRIMARY_MODEL

    suspend fun ask(prompt: String, apiKey: String): String = withContext(Dispatchers.IO) {
        if (apiKey.isBlank()) {
            return@withContext "I am running in offline mode. Add a Gemini API key in settings for online questions, or ask me to open apps, check battery and RAM, control volume, or toggle the flashlight."
        }

        val firstAttempt = callGenerateContent(activeModel, prompt, apiKey)
        if (firstAttempt.first == 404 && activeModel != FALLBACK_MODEL) {
            activeModel = FALLBACK_MODEL
            val retry = callGenerateContent(activeModel, prompt, apiKey)
            return@withContext formatResponse(retry)
        }
        return@withContext formatResponse(firstAttempt)
    }

    private fun callGenerateContent(model: String, prompt: String, apiKey: String): Pair<Int, String> {
        val endpoint =
            "https://generativelanguage.googleapis.com/v1beta/models/$model:generateContent?key=$apiKey"
        val conn = (URL(endpoint).openConnection() as HttpURLConnection).apply {
            requestMethod = "POST"
            connectTimeout = 10_000
            readTimeout = 20_000
            doOutput = true
            setRequestProperty("Content-Type", "application/json; charset=UTF-8")
        }

        return try {
            val payload = JSONObject().apply {
                put(
                    "systemInstruction",
                    JSONObject().put(
                        "parts",
                        JSONArray().put(JSONObject().put("text", SYSTEM_INSTRUCTION))
                    )
                )
                put(
                    "contents",
                    JSONArray().put(
                        JSONObject().put(
                            "parts",
                            JSONArray().put(JSONObject().put("text", prompt))
                        )
                    )
                )
            }

            OutputStreamWriter(conn.outputStream, Charsets.UTF_8).use { writer ->
                writer.write(payload.toString())
            }

            val code = conn.responseCode
            val stream = if (code in 200..299) conn.inputStream else conn.errorStream
            val body = stream?.let {
                BufferedReader(InputStreamReader(it, Charsets.UTF_8)).use { reader ->
                    reader.readText()
                }
            }.orEmpty()
            code to body
        } catch (e: Exception) {
            -1 to (e.localizedMessage ?: "Network error")
        } finally {
            conn.disconnect()
        }
    }

    private fun formatResponse(result: Pair<Int, String>): String {
        val (code, body) = result
        if (code !in 200..299) {
            return "I could not reach Gemini right now. Please check your connection or API key."
        }

        return try {
            val json = JSONObject(body)
            val candidates = json.optJSONArray("candidates") ?: return "Done."
            if (candidates.length() == 0) return "Done."
            val parts = candidates.getJSONObject(0)
                .optJSONObject("content")
                ?.optJSONArray("parts") ?: return "Done."
            val text = StringBuilder()
            for (i in 0 until parts.length()) {
                text.append(parts.getJSONObject(i).optString("text"))
            }
            sanitizeForSpeech(text.toString()).ifBlank { "Done." }
        } catch (_: Exception) {
            "I received an unexpected response from Gemini."
        }
    }

    private fun sanitizeForSpeech(text: String): String {
        return text
            .replace(Regex("[*_`#~>|]"), "")
            .replace(Regex("\\s+"), " ")
            .trim()
    }

    companion object {
        private const val PRIMARY_MODEL = "gemini-3.5-flash-lite"
        private const val FALLBACK_MODEL = "gemini-2.5-flash"
        private const val SYSTEM_INSTRUCTION =
            "You are PinkMen, a helpful Android voice assistant. Jarvis is your supported legacy name, not your preferred name. Keep replies short, 1 to 3 sentences, plain spoken text with no markdown or emojis."
    }
}
