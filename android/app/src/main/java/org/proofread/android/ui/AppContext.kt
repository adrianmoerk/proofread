package org.proofread.android.ui

import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.content.Intent
import android.content.res.Configuration
import android.os.Build
import android.widget.Toast
import org.proofread.android.R
import org.proofread.android.core.SettingsStore
import org.proofread.android.core.UiLanguage
import java.util.Locale

/** The context in the language from the settings. For attachBaseContext() of every activity. */
fun Context.withUiLanguage(): Context {
    val language = SettingsStore(this).load().uiLanguage
    if (language == UiLanguage.AUTO) return this
    val override = Configuration().apply {
        fontScale = 0f // "not set"; the default of 1 would undo the user's font size
        setLocale(Locale.forLanguageTag(language.id))
    }
    return createConfigurationContext(override)
}

fun Context.copyText(text: String) {
    getSystemService(ClipboardManager::class.java).setPrimaryClip(ClipData.newPlainText("proofread", text))
    // Newer versions of Android say it themselves.
    if (Build.VERSION.SDK_INT < Build.VERSION_CODES.TIRAMISU) {
        Toast.makeText(this, R.string.copied, Toast.LENGTH_SHORT).show()
    }
}

fun Context.shareText(text: String) {
    val send = Intent(Intent.ACTION_SEND).setType("text/plain").putExtra(Intent.EXTRA_TEXT, text)
    startActivity(Intent.createChooser(send, null))
}
