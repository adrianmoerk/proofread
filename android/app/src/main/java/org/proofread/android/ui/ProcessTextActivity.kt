package org.proofread.android.ui

import android.content.Context
import android.content.Intent
import android.os.Bundle
import android.widget.Toast
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.viewModels
import org.proofread.android.R

/**
 * Opens over another app, from the toolbar that Android shows for selected text
 * (ACTION_PROCESS_TEXT) or from the share sheet (ACTION_SEND).
 */
class ProcessTextActivity : ComponentActivity() {
    private val model: ReviewViewModel by viewModels()

    override fun attachBaseContext(newBase: Context) = super.attachBaseContext(newBase.withUiLanguage())

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setResult(RESULT_CANCELED) // the text stays as it is, unless the user accepts a correction

        val isShare = intent.action == Intent.ACTION_SEND
        val text = intent.getCharSequenceExtra(if (isShare) Intent.EXTRA_TEXT else Intent.EXTRA_PROCESS_TEXT)
        if (text.isNullOrBlank()) {
            Toast.makeText(this, R.string.no_text, Toast.LENGTH_SHORT).show()
            finish()
            return
        }
        val action = when {
            isShare -> ResultAction.COPY_OR_SHARE
            intent.getBooleanExtra(Intent.EXTRA_PROCESS_TEXT_READONLY, false) -> ResultAction.COPY
            else -> ResultAction.REPLACE
        }
        if (model.ui == ReviewUi.Idle) model.start(text.toString()) // else the screen was only rotated

        enableEdgeToEdge()
        setContent {
            ProofreadTheme {
                ReviewSheet(
                    model = model,
                    action = action,
                    onAccept = { accept(it, action) },
                    onOpenSettings = { startActivity(MainActivity.settingsIntent(this)) },
                    onDismiss = ::finish,
                )
            }
        }
    }

    private fun accept(text: String, action: ResultAction) {
        if (action == ResultAction.REPLACE) {
            setResult(RESULT_OK, Intent().putExtra(Intent.EXTRA_PROCESS_TEXT, text))
        } else {
            copyText(text)
        }
        finish()
    }
}
