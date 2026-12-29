package com.jarvis.assistant

import android.Manifest
import android.content.Context
import android.content.pm.PackageManager
import android.os.Bundle
import android.view.inputmethod.EditorInfo
import android.widget.EditText
import android.widget.Toast
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AlertDialog
import androidx.appcompat.app.AppCompatActivity
import androidx.core.content.ContextCompat
import com.jarvis.assistant.databinding.ActivityMainBinding
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.launch
import org.json.JSONObject
import org.vosk.Model
import org.vosk.Recognizer
import org.vosk.android.RecognitionListener
import org.vosk.android.SpeechService
import java.io.IOException

class MainActivity : AppCompatActivity(), RecognitionListener {

    private lateinit var binding: ActivityMainBinding
    private lateinit var tools: DeviceControlTools
    private lateinit var speaker: VoiceSpeaker
    private val gemini = GeminiClient()
    private val scope = CoroutineScope(Dispatchers.Main + Job())

    private var voskModel: Model? = null
    private var speechService: SpeechService? = null
    private var isListening = false
    private var awaitingFollowUp = false

    private val micPermissionLauncher =
        registerForActivityResult(ActivityResultContracts.RequestPermission()) { granted ->
            if (granted) {
                initOfflineSpeechModel()
            } else {
                binding.statusBadge.text = "Microphone permission required for voice input"
                Toast.makeText(this, "Microphone permission denied", Toast.LENGTH_LONG).show()
            }
        }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        binding = ActivityMainBinding.inflate(layoutInflater)
        setContentView(binding.root)

        tools = DeviceControlTools(this)
        speaker = VoiceSpeaker(this) { speaking ->
            if (speaking) {
                speechService?.setPause(true)
            } else {
                speechService?.setPause(false)
            }
        }

        setupUi()
        refreshNetworkBadge()
        appendLog("JARVIS", "Booting offline speech engine...")

        if (ContextCompat.checkSelfPermission(this, Manifest.permission.RECORD_AUDIO)
            == PackageManager.PERMISSION_GRANTED
        ) {
            initOfflineSpeechModel()
        } else {
            micPermissionLauncher.launch(Manifest.permission.RECORD_AUDIO)
        }
    }

    private fun setupUi() {
        binding.micButton.isEnabled = false
        binding.micButton.setOnClickListener {
            if (isListening) {
                stopListening()
            } else {
                startListening()
            }
        }

        binding.sendButton.setOnClickListener { submitTypedCommand() }
        binding.commandInput.setOnEditorActionListener { _, actionId, _ ->
            if (actionId == EditorInfo.IME_ACTION_SEND) {
                submitTypedCommand()
                true
            } else {
                false
            }
        }

        binding.apiKeyButton.setOnClickListener { showApiKeyDialog() }
    }

    private fun initOfflineSpeechModel() {
        scope.launch {
            try {
                binding.statusBadge.text = "Preparing offline Vosk model..."
                voskModel = OfflineModelManager.loadModel(this@MainActivity)
                binding.statusBadge.text = "Offline voice model ready"
                binding.micButton.isEnabled = true
                appendLog("JARVIS", "Offline voice model loaded. Tap Start Listening and say \"Jarvis\".")
                startListening()
            } catch (e: Exception) {
                binding.statusBadge.text = "Failed to load offline model: ${e.message}"
                appendLog("ERROR", e.localizedMessage ?: "Model initialization failed")
            }
        }
    }

    private fun startListening() {
        val model = voskModel ?: return
        if (isListening) return

        try {
            val recognizer = Recognizer(model, 16000.0f)
            speechService = SpeechService(recognizer, 16000.0f).also {
                it.startListening(this)
            }
            isListening = true
            binding.micButton.text = "Listening... (Tap to Pause)"
            binding.statusBadge.text = "Listening offline"
        } catch (e: IOException) {
            binding.statusBadge.text = "Microphone error: ${e.message}"
        }
    }

    private fun stopListening() {
        speechService?.stop()
        speechService?.shutdown()
        speechService = null
        isListening = false
        binding.micButton.text = "Start Listening"
        binding.statusBadge.text = "Paused"
    }

    override fun onPartialResult(hypothesis: String?) {
        val partial = extractVoskText(hypothesis, "partial")
        if (partial.isNotBlank()) {
            binding.liveTranscriptText.text = "Hearing: $partial"
        }
    }

    override fun onResult(hypothesis: String?) {
        val transcript = extractVoskText(hypothesis, "text")
        if (transcript.isBlank()) return

        binding.liveTranscriptText.text = "Heard: $transcript"
        handleVoiceTranscript(transcript)
    }

    override fun onFinalResult(hypothesis: String?) {
        val transcript = extractVoskText(hypothesis, "text")
        if (transcript.isNotBlank()) {
            handleVoiceTranscript(transcript)
        }
    }

    override fun onError(exception: Exception?) {
        binding.statusBadge.text = "Speech error: ${exception?.localizedMessage}"
    }

    override fun onTimeout() {
        stopListening()
    }

    private fun handleVoiceTranscript(transcript: String) {
        val wakeWordEnabled = binding.wakeWordSwitch.isChecked
        val command: String? = if (!wakeWordEnabled || awaitingFollowUp) {
            awaitingFollowUp = false
            stripWakeWord(transcript) ?: transcript
        } else {
            stripWakeWord(transcript)
        }

        if (command == null) return

        if (command.isBlank()) {
            awaitingFollowUp = true
            respond("Yes?")
            return
        }

        processCommand(command)
    }

    private fun stripWakeWord(transcript: String): String? {
        val regex = Regex("\\bjarvis\\b[\\s,.:;!?-]*", RegexOption.IGNORE_CASE)
        val match = regex.find(transcript) ?: return null
        return transcript.substring(match.range.last + 1).trim()
    }

    private fun submitTypedCommand() {
        val text = binding.commandInput.text?.toString()?.trim().orEmpty()
        if (text.isEmpty()) return
        binding.commandInput.setText("")
        val stripped = stripWakeWord(text)
        processCommand(if (stripped != null && stripped.isNotBlank()) stripped else text)
    }

    private fun processCommand(command: String) {
        refreshNetworkBadge()
        appendLog("YOU", command)

        val offlineReply = tools.tryHandleOfflineCommand(command)
        if (offlineReply != null) {
            respond(offlineReply)
            return
        }

        if (!tools.isOnline()) {
            respond(
                "You are offline. I can still open apps, check battery and RAM, tell the time, control volume or media, and toggle the flashlight."
            )
            return
        }

        scope.launch {
            binding.statusBadge.text = "Asking Gemini..."
            val apiKey = getSavedApiKey()
            val reply = gemini.ask(command, apiKey)
            binding.statusBadge.text = if (isListening) "Listening offline" else "Ready"
            respond(reply)
        }
    }

    private fun respond(reply: String) {
        appendLog("JARVIS", reply)
        speaker.speak(reply)
    }

    private fun refreshNetworkBadge() {
        if (tools.isOnline()) {
            binding.networkStatusText.text = "ONLINE + OFFLINE"
            binding.networkStatusText.setTextColor(getColor(R.color.jarvis_green))
        } else {
            binding.networkStatusText.text = "OFFLINE READY"
            binding.networkStatusText.setTextColor(getColor(R.color.jarvis_amber))
        }
    }

    private fun showApiKeyDialog() {
        val input = EditText(this).apply {
            hint = "Paste Gemini API key (optional for offline mode)"
            setText(getSavedApiKey())
        }
        AlertDialog.Builder(this)
            .setTitle("Gemini API Key")
            .setMessage("Saved locally on your phone for online Gemini answers. Offline voice commands work without a key.")
            .setView(input)
            .setPositiveButton("Save") { _, _ ->
                getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
                    .edit()
                    .putString(KEY_GEMINI_API, input.text.toString().trim())
                    .apply()
                Toast.makeText(this, "API key saved", Toast.LENGTH_SHORT).show()
            }
            .setNegativeButton("Cancel", null)
            .show()
    }

    private fun getSavedApiKey(): String {
        return getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
            .getString(KEY_GEMINI_API, "")
            .orEmpty()
    }

    private fun appendLog(sender: String, message: String) {
        val existing = binding.conversationLog.text.toString()
        val line = "$sender: $message"
        binding.conversationLog.text = if (existing.isBlank()) line else "$existing\n\n$line"
        binding.logScroll.post { binding.logScroll.fullScroll(android.view.View.FOCUS_DOWN) }
    }

    private fun extractVoskText(jsonText: String?, key: String): String {
        if (jsonText.isNullOrBlank()) return ""
        return try {
            JSONObject(jsonText).optString(key, "").trim()
        } catch (_: Exception) {
            ""
        }
    }

    override fun onDestroy() {
        super.onDestroy()
        stopListening()
        speaker.shutdown()
    }

    companion object {
        private const val PREFS_NAME = "jarvis_prefs"
        private const val KEY_GEMINI_API = "gemini_api_key"
    }
}
