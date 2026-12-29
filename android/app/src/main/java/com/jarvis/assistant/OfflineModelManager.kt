package com.jarvis.assistant

import android.content.Context
import android.content.res.AssetManager
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import org.vosk.Model
import java.io.File
import java.io.FileOutputStream

object OfflineModelManager {
    private const val ASSET_MODEL_DIR = "model-en-us"
    private const val MARKER_FILE = ".jarvis_model_ready"

    suspend fun loadModel(context: Context): Model = withContext(Dispatchers.IO) {
        val targetDir = File(context.filesDir, ASSET_MODEL_DIR)
        val marker = File(targetDir, MARKER_FILE)

        if (!marker.exists()) {
            if (targetDir.exists()) {
                targetDir.deleteRecursively()
            }
            copyAssetDir(context.assets, ASSET_MODEL_DIR, targetDir)
            marker.createNewFile()
        }

        Model(targetDir.absolutePath)
    }

    private fun copyAssetDir(assets: AssetManager, assetPath: String, outDir: File) {
        val children = assets.list(assetPath) ?: return
        if (children.isEmpty()) {
            outDir.parentFile?.mkdirs()
            assets.open(assetPath).use { input ->
                FileOutputStream(outDir).use { output ->
                    input.copyTo(output)
                }
            }
            return
        }

        if (!outDir.exists()) {
            outDir.mkdirs()
        }
        for (child in children) {
            val childAssetPath = "$assetPath/$child"
            val childOut = File(outDir, child)
            copyAssetDir(assets, childAssetPath, childOut)
        }
    }
}
