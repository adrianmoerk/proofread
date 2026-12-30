package org.proofread.android.core

import android.content.Context
import android.content.SharedPreferences

enum class UiLanguage(val id: String) {
    AUTO("auto"),
    DE("de"),
    EN("en");

    companion object {
        fun fromId(id: String?): UiLanguage = entries.firstOrNull { it.id == id } ?: AUTO
    }
}

data class Settings(
    val server: ServerConfig = ServerConfig(baseUrl = "", model = "gemma4:e2b"),
    val preset: Preset = Preset.DEFAULT,
    val customPrompt: String = "",
    val uiLanguage: UiLanguage = UiLanguage.AUTO,
)

/** Settings and personal dictionary, private to the app and excluded from backups. */
class SettingsStore(private val prefs: SharedPreferences) {
    constructor(context: Context) : this(context.getSharedPreferences("proofread", Context.MODE_PRIVATE))

    fun load(): Settings {
        val defaults = Settings()
        return Settings(
            server = ServerConfig(
                baseUrl = prefs.getString(BASE_URL, null) ?: defaults.server.baseUrl,
                model = prefs.getString(MODEL, null) ?: defaults.server.model,
                apiKey = prefs.getString(API_KEY, null) ?: defaults.server.apiKey,
                timeoutS = prefs.getInt(TIMEOUT_S, defaults.server.timeoutS),
                disableThinking = prefs.getBoolean(DISABLE_THINKING, defaults.server.disableThinking),
            ),
            preset = Preset.fromId(prefs.getString(PRESET, null)),
            customPrompt = prefs.getString(CUSTOM_PROMPT, null) ?: defaults.customPrompt,
            uiLanguage = UiLanguage.fromId(prefs.getString(UI_LANGUAGE, null)),
        )
    }

    fun save(settings: Settings) {
        prefs.edit()
            .putString(BASE_URL, settings.server.baseUrl.trim())
            .putString(MODEL, settings.server.model.trim())
            .putString(API_KEY, settings.server.apiKey.trim())
            .putInt(TIMEOUT_S, settings.server.timeoutS)
            .putBoolean(DISABLE_THINKING, settings.server.disableThinking)
            .putString(PRESET, settings.preset.id)
            .putString(CUSTOM_PROMPT, settings.customPrompt)
            .putString(UI_LANGUAGE, settings.uiLanguage.id)
            .apply()
    }

    /** The words in the order they were added. */
    fun dictionary(): List<String> = prefs.getString(DICTIONARY, null).orEmpty().lines().filter { it.isNotBlank() }

    /** Adds a word, if it is new. False: there is no word in the text. */
    fun addWord(text: String): Boolean {
        val word = dictionaryWord(text) ?: return false
        val words = dictionary()
        if (words.none { foldWord(it) == foldWord(word) }) saveDictionary(words + word)
        return true
    }

    fun removeWord(word: String) = saveDictionary(dictionary() - word)

    private fun saveDictionary(words: List<String>) =
        prefs.edit().putString(DICTIONARY, words.joinToString("\n")).apply()

    private companion object {
        const val BASE_URL = "base_url"
        const val MODEL = "model"
        const val API_KEY = "api_key"
        const val TIMEOUT_S = "timeout_s"
        const val DISABLE_THINKING = "disable_thinking"
        const val PRESET = "prompt_preset"
        const val CUSTOM_PROMPT = "system_prompt"
        const val UI_LANGUAGE = "ui_language"
        const val DICTIONARY = "dictionary"
    }
}
