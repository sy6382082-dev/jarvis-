package com.jarvis.assistant

import android.app.ActivityManager
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.hardware.camera2.CameraCharacteristics
import android.hardware.camera2.CameraManager
import android.media.AudioManager
import android.net.ConnectivityManager
import android.net.NetworkCapabilities
import android.net.Uri
import android.os.BatteryManager
import android.os.Build
import android.os.Environment
import android.os.StatFs
import android.provider.Settings
import android.view.KeyEvent
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import kotlin.math.roundToInt

class DeviceControlTools(private val context: Context) {

    fun isOnline(): Boolean {
        val cm = context.getSystemService(Context.CONNECTIVITY_SERVICE) as ConnectivityManager
        val network = cm.activeNetwork ?: return false
        val caps = cm.getNetworkCapabilities(network) ?: return false
        return caps.hasCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET) &&
            caps.hasCapability(NetworkCapabilities.NET_CAPABILITY_VALIDATED)
    }

    /**
     * Tries to handle commands locally and offline first.
     * Returns null when the query should be sent to Gemini (if online).
     */
    fun tryHandleOfflineCommand(rawCommand: String): String? {
        val cmd = rawCommand.trim().lowercase(Locale.US)
        if (cmd.isEmpty()) return null

        return when {
            cmd in setOf("hello", "hi", "hey", "good morning", "good evening", "good afternoon") ->
                "Hello sir. I am online and ready to help."

            cmd.contains("who are you") || cmd.contains("your name") ->
                "I am PinkMen, your offline capable Android assistant. Jarvis is also supported as a legacy name."

            cmd.contains("time") && !cmd.contains("timer") -> {
                val now = SimpleDateFormat("h:mm a", Locale.US).format(Date())
                "The current time is $now."
            }

            cmd.contains("date") || cmd.contains("what day is it") -> {
                val today = SimpleDateFormat("EEEE, MMMM d, yyyy", Locale.US).format(Date())
                "Today is $today."
            }

            cmd.contains("system status") ||
                cmd.contains("battery") ||
                cmd.contains("ram") ||
                cmd.contains("memory") ||
                cmd.contains("storage") -> getSystemStatus()

            cmd.contains("volume up") || cmd.contains("louder") || cmd.contains("increase volume") ->
                controlVolume(AudioManager.ADJUST_RAISE, "Increased media volume.")

            cmd.contains("volume down") || cmd.contains("quieter") || cmd.contains("decrease volume") ->
                controlVolume(AudioManager.ADJUST_LOWER, "Decreased media volume.")

            cmd == "mute" || cmd.contains("mute volume") || cmd.contains("mute audio") ->
                controlVolume(AudioManager.ADJUST_MUTE, "Muted audio.")

            cmd.contains("unmute") ->
                controlVolume(AudioManager.ADJUST_UNMUTE, "Unmuted audio.")

            cmd == "play" || cmd == "pause" || cmd.contains("play pause") || cmd.contains("resume music") ->
                sendMediaKey(KeyEvent.KEYCODE_MEDIA_PLAY_PAUSE, "Toggled media playback.")

            cmd.contains("next track") || cmd.contains("next song") || cmd == "next" ->
                sendMediaKey(KeyEvent.KEYCODE_MEDIA_NEXT, "Skipped to the next track.")

            cmd.contains("previous track") || cmd.contains("previous song") || cmd == "previous" ->
                sendMediaKey(KeyEvent.KEYCODE_MEDIA_PREVIOUS, "Returned to the previous track.")

            cmd.contains("flashlight on") || cmd.contains("torch on") || cmd.contains("turn on flashlight") ->
                setFlashlight(true)

            cmd.contains("flashlight off") || cmd.contains("torch off") || cmd.contains("turn off flashlight") ->
                setFlashlight(false)

            cmd.contains("wifi settings") || cmd.contains("wi-fi settings") ->
                openSettingsPanel(Settings.ACTION_WIFI_SETTINGS, "Opening Wi-Fi settings.")

            cmd.contains("bluetooth settings") ->
                openSettingsPanel(Settings.ACTION_BLUETOOTH_SETTINGS, "Opening Bluetooth settings.")

            cmd.startsWith("search for ") || cmd.startsWith("search ") || cmd.startsWith("google ") -> {
                val query = cmd
                    .removePrefix("search for ")
                    .removePrefix("search ")
                    .removePrefix("google ")
                    .trim()
                searchWeb(query)
            }

            cmd.startsWith("open ") -> {
                val appName = cmd.removePrefix("open ").trim()
                openApplication(appName)
            }

            cmd.startsWith("launch ") -> {
                val appName = cmd.removePrefix("launch ").trim()
                openApplication(appName)
            }

            else -> null
        }
    }

    fun openApplication(appQuery: String): String {
        val normalized = appQuery.trim().lowercase(Locale.US)
        if (normalized.isEmpty()) return "Please tell me which app to open."

        if (normalized == "settings") {
            return openSettingsPanel(Settings.ACTION_SETTINGS, "Opening Settings.")
        }

        val pm = context.packageManager
        val launcherIntent = Intent(Intent.ACTION_MAIN).apply {
            addCategory(Intent.CATEGORY_LAUNCHER)
        }
        val apps = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            pm.queryIntentActivities(launcherIntent, PackageManager.ResolveInfoFlags.of(0))
        } else {
            @Suppress("DEPRECATION")
            pm.queryIntentActivities(launcherIntent, 0)
        }

        val match = apps.firstOrNull { info ->
            val label = info.loadLabel(pm).toString().lowercase(Locale.US)
            label == normalized
        } ?: apps.firstOrNull { info ->
            val label = info.loadLabel(pm).toString().lowercase(Locale.US)
            label.contains(normalized) || normalized.contains(label)
        }

        if (match == null) {
            return "I could not find an installed app named $appQuery."
        }

        val packageName = match.activityInfo.packageName
        val launchIntent = pm.getLaunchIntentForPackage(packageName)?.apply {
            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        } ?: return "Unable to launch $appQuery."

        context.startActivity(launchIntent)
        val appLabel = match.loadLabel(pm).toString()
        return "Opening $appLabel."
    }

    fun getSystemStatus(): String {
        val bm = context.getSystemService(Context.BATTERY_SERVICE) as BatteryManager
        val batteryPct = bm.getIntProperty(BatteryManager.BATTERY_PROPERTY_CAPACITY)
        val isCharging = bm.isCharging
        val chargeState = if (isCharging) "charging" else "on battery"

        val am = context.getSystemService(Context.ACTIVITY_SERVICE) as ActivityManager
        val memInfo = ActivityManager.MemoryInfo()
        am.getMemoryInfo(memInfo)
        val usedRamGb = (memInfo.totalMem - memInfo.availMem) / (1024.0 * 1024.0 * 1024.0)
        val totalRamGb = memInfo.totalMem / (1024.0 * 1024.0 * 1024.0)
        val ramPct = (((memInfo.totalMem - memInfo.availMem).toDouble() / memInfo.totalMem) * 100).roundToInt()

        val stat = StatFs(Environment.getDataDirectory().path)
        val freeStorageGb = stat.availableBytes / (1024.0 * 1024.0 * 1024.0)

        return String.format(
            Locale.US,
            "Battery is at %d percent and %s. RAM usage is %d percent (%.1f of %.1f gigabytes). Free storage is %.1f gigabytes.",
            batteryPct,
            chargeState,
            ramPct,
            usedRamGb,
            totalRamGb,
            freeStorageGb
        )
    }

    fun searchWeb(query: String): String {
        if (query.isBlank()) return "Please tell me what to search for."
        if (!isOnline()) {
            return "You are currently offline. Connect to the internet to search Google for $query."
        }
        val uri = Uri.parse("https://www.google.com/search?q=${Uri.encode(query)}")
        val intent = Intent(Intent.ACTION_VIEW, uri).apply {
            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        }
        context.startActivity(intent)
        return "Searching Google for $query."
    }

    private fun controlVolume(direction: Int, response: String): String {
        val audioManager = context.getSystemService(Context.AUDIO_SERVICE) as AudioManager
        audioManager.adjustStreamVolume(
            AudioManager.STREAM_MUSIC,
            direction,
            AudioManager.FLAG_SHOW_UI
        )
        return response
    }

    private fun sendMediaKey(keyCode: Int, response: String): String {
        val audioManager = context.getSystemService(Context.AUDIO_SERVICE) as AudioManager
        audioManager.dispatchMediaKeyEvent(KeyEvent(KeyEvent.ACTION_DOWN, keyCode))
        audioManager.dispatchMediaKeyEvent(KeyEvent(KeyEvent.ACTION_UP, keyCode))
        return response
    }

    private fun setFlashlight(enabled: Boolean): String {
        return try {
            val cameraManager = context.getSystemService(Context.CAMERA_SERVICE) as CameraManager
            val cameraId = cameraManager.cameraIdList.firstOrNull { id ->
                val chars = cameraManager.getCameraCharacteristics(id)
                chars.get(CameraCharacteristics.FLASH_INFO_AVAILABLE) == true
            } ?: return "No camera flashlight was found on this device."

            cameraManager.setTorchMode(cameraId, enabled)
            if (enabled) "Flashlight turned on." else "Flashlight turned off."
        } catch (e: Exception) {
            "Unable to change flashlight state: ${e.localizedMessage ?: "unknown error"}."
        }
    }

    private fun openSettingsPanel(action: String, response: String): String {
        val intent = Intent(action).apply {
            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        }
        context.startActivity(intent)
        return response
    }
}
