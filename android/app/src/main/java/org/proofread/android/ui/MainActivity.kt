package org.proofread.android.ui

import android.content.ClipboardManager
import android.content.Context
import android.content.Intent
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.viewModels
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.consumeWindowInsets
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.List
import androidx.compose.material.icons.filled.Edit
import androidx.compose.material.icons.filled.Settings
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.NavigationBar
import androidx.compose.material3.NavigationBarItem
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.unit.dp
import org.proofread.android.R
import org.proofread.android.core.SettingsStore

private enum class Tab { TEXT, DICTIONARY, SETTINGS }

/** A field to try things out, the personal dictionary, and the settings. */
class MainActivity : ComponentActivity() {
    private val model: ReviewViewModel by viewModels()
    private var tab by mutableStateOf(Tab.TEXT)

    override fun attachBaseContext(newBase: Context) = super.attachBaseContext(newBase.withUiLanguage())

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        tab = savedInstanceState?.getString(TAB)?.let(Tab::valueOf) ?: tabFor(intent)
        val store = SettingsStore(this)
        enableEdgeToEdge()
        setContent {
            ProofreadTheme {
                MainScreen(model, store, tab, onTab = { tab = it }, onUiLanguageChanged = ::recreate)
            }
        }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        tab = tabFor(intent)
    }

    override fun onSaveInstanceState(outState: Bundle) {
        super.onSaveInstanceState(outState)
        outState.putString(TAB, tab.name)
    }

    companion object {
        private const val TAB = "tab"
        private const val OPEN_SETTINGS = "org.proofread.android.OPEN_SETTINGS"

        private fun tabFor(intent: Intent) =
            if (intent.getBooleanExtra(OPEN_SETTINGS, false)) Tab.SETTINGS else Tab.TEXT

        /** In its own task, so that "back" doesn't end in the app that the text came from. */
        fun settingsIntent(context: Context): Intent = Intent(context, MainActivity::class.java)
            .putExtra(OPEN_SETTINGS, true)
            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TOP or Intent.FLAG_ACTIVITY_SINGLE_TOP)
    }
}

@Composable
private fun MainScreen(
    model: ReviewViewModel,
    store: SettingsStore,
    tab: Tab,
    onTab: (Tab) -> Unit,
    onUiLanguageChanged: () -> Unit,
) {
    var text by rememberSaveable { mutableStateOf("") }
    val tabs = listOf(
        Triple(Tab.TEXT, R.string.tab_text, Icons.Default.Edit),
        Triple(Tab.DICTIONARY, R.string.tab_dictionary, Icons.AutoMirrored.Default.List),
        Triple(Tab.SETTINGS, R.string.tab_settings, Icons.Default.Settings),
    )
    Scaffold(
        topBar = { TopAppBar({ Text(stringResource(R.string.app_title)) }) },
        bottomBar = {
            NavigationBar {
                for ((item, label, icon) in tabs) {
                    NavigationBarItem(
                        selected = item == tab,
                        onClick = { onTab(item) },
                        icon = { Icon(icon, null) },
                        label = { Text(stringResource(label)) },
                    )
                }
            }
        },
    ) { padding ->
        Column(
            Modifier.fillMaxSize().padding(padding).consumeWindowInsets(padding).imePadding()
                .verticalScroll(rememberScrollState()).padding(16.dp),
            verticalArrangement = Arrangement.spacedBy(16.dp),
        ) {
            when (tab) {
                Tab.TEXT -> ScratchpadScreen(text, { text = it }, { model.start(text) })
                Tab.DICTIONARY -> DictionaryScreen(store)
                Tab.SETTINGS -> SettingsScreen(store, onUiLanguageChanged)
            }
        }
    }
    if (model.ui != ReviewUi.Idle) {
        ReviewSheet(
            model = model,
            action = ResultAction.REPLACE,
            onAccept = {
                text = it
                model.close()
            },
            onOpenSettings = {
                model.close()
                onTab(Tab.SETTINGS)
            },
            onDismiss = model::close,
        )
    }
}

@Composable
private fun ScratchpadScreen(text: String, onText: (String) -> Unit, onCheck: () -> Unit) {
    val context = LocalContext.current
    OutlinedTextField(
        text,
        onText,
        Modifier.fillMaxWidth().heightIn(min = 160.dp, max = 360.dp),
        label = { Text(stringResource(R.string.scratch_label)) },
    )
    Button(onCheck, Modifier.fillMaxWidth(), enabled = text.isNotBlank()) {
        Text(stringResource(R.string.button_check))
    }
    FlowRow(horizontalArrangement = Arrangement.spacedBy(4.dp)) {
        TextButton({ context.clipboardText()?.let(onText) }) { Text(stringResource(R.string.button_paste)) }
        TextButton({ context.copyText(text) }, enabled = text.isNotEmpty()) {
            Text(stringResource(R.string.button_copy))
        }
        TextButton({ context.shareText(text) }, enabled = text.isNotEmpty()) {
            Text(stringResource(R.string.button_share))
        }
        TextButton({ onText("") }, enabled = text.isNotEmpty()) { Text(stringResource(R.string.button_clear)) }
    }
    Card(Modifier.fillMaxWidth()) {
        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Text(stringResource(R.string.setup_title), style = MaterialTheme.typography.titleMedium)
            Text(stringResource(R.string.setup_body), style = MaterialTheme.typography.bodyMedium)
        }
    }
}

private fun Context.clipboardText(): String? =
    getSystemService(ClipboardManager::class.java).primaryClip
        ?.takeIf { it.itemCount > 0 }?.getItemAt(0)?.coerceToText(this)?.toString()
