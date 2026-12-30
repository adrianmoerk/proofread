package org.proofread.android

import android.content.SharedPreferences
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import org.proofread.android.core.Preset
import org.proofread.android.core.ServerConfig
import org.proofread.android.core.Settings
import org.proofread.android.core.SettingsStore
import org.proofread.android.core.UiLanguage

class SettingsStoreTest {
    private val store = SettingsStore(FakePreferences())

    @Test
    fun settingsSurvive() {
        assertEquals(Settings(), store.load())
        val settings = Settings(
            ServerConfig("http://192.168.1.10:11434/v1", "m", "key", timeoutS = 90, disableThinking = false),
            Preset.CUSTOM, "Nur Kommas.", UiLanguage.EN,
        )
        store.save(settings)
        assertEquals(settings, store.load())
    }

    @Test
    fun dictionaryKeepsItsOrderAndHasNoDuplicates() {
        for (word in listOf("deployen", "Grüße", "Deployen", " nix ")) assertTrue(store.addWord(word))
        assertFalse(store.addWord(" , "))
        assertEquals(listOf("deployen", "Grüße", "nix"), store.dictionary())
        store.removeWord("Grüße")
        assertEquals(listOf("deployen", "nix"), store.dictionary())
    }

    private class FakePreferences : SharedPreferences, SharedPreferences.Editor {
        private val values = mutableMapOf<String, Any?>()

        @Suppress("UNCHECKED_CAST")
        private fun <T> read(key: String, default: T): T = (values[key] ?: default) as T

        private fun write(key: String, value: Any?) = apply { values[key] = value }

        override fun getAll() = values
        override fun contains(key: String) = key in values
        override fun getString(key: String, defValue: String?) = read(key, defValue)
        override fun getStringSet(key: String, defValues: Set<String>?) = read(key, defValues)
        override fun getInt(key: String, defValue: Int) = read(key, defValue)
        override fun getLong(key: String, defValue: Long) = read(key, defValue)
        override fun getFloat(key: String, defValue: Float) = read(key, defValue)
        override fun getBoolean(key: String, defValue: Boolean) = read(key, defValue)
        override fun edit() = this
        override fun registerOnSharedPreferenceChangeListener(
            listener: SharedPreferences.OnSharedPreferenceChangeListener?,
        ) = Unit
        override fun unregisterOnSharedPreferenceChangeListener(
            listener: SharedPreferences.OnSharedPreferenceChangeListener?,
        ) = Unit
        override fun putString(key: String, value: String?) = write(key, value)
        override fun putStringSet(key: String, values: Set<String>?) = write(key, values)
        override fun putInt(key: String, value: Int) = write(key, value)
        override fun putLong(key: String, value: Long) = write(key, value)
        override fun putFloat(key: String, value: Float) = write(key, value)
        override fun putBoolean(key: String, value: Boolean) = write(key, value)
        override fun remove(key: String) = write(key, null)
        override fun clear() = apply { values.clear() }
        override fun commit() = true
        override fun apply() = Unit
    }
}
