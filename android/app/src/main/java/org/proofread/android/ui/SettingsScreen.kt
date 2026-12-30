package org.proofread.android.ui

import android.content.res.Resources
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.selection.selectableGroup
import androidx.compose.foundation.selection.toggleable
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Delete
import androidx.compose.material3.Button
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.RadioButton
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.proofread.android.R
import org.proofread.android.core.Health
import org.proofread.android.core.HealthStatus
import org.proofread.android.core.OpenAiHttpClient
import org.proofread.android.core.Preset
import org.proofread.android.core.ServerConfig
import org.proofread.android.core.Settings
import org.proofread.android.core.SettingsStore
import org.proofread.android.core.UiLanguage
import org.proofread.android.core.dictionaryWord
import org.proofread.android.core.normalizeBaseUrl
import java.net.URI

private val TIMEOUT_RANGE = 5..300

/** Every change is saved at once. */
@Composable
fun SettingsScreen(store: SettingsStore, onUiLanguageChanged: () -> Unit) {
    var settings by remember { mutableStateOf(store.load()) }
    fun update(changed: Settings) {
        settings = changed
        store.save(changed)
    }

    ServerSettings(settings.server) { update(settings.copy(server = it)) }

    SectionTitle(stringResource(R.string.settings_language))
    Choices(
        listOf(
            Preset.DE_EN to stringResource(R.string.preset_de_en_long),
            Preset.DE to stringResource(R.string.preset_de_long),
            Preset.EN to stringResource(R.string.preset_en_long),
            Preset.CUSTOM to stringResource(R.string.preset_custom_long),
        ),
        settings.preset,
    ) { update(settings.copy(preset = it)) }
    if (settings.preset == Preset.CUSTOM) {
        OutlinedTextField(
            settings.customPrompt,
            { update(settings.copy(customPrompt = it)) },
            Modifier.fillMaxWidth(),
            label = { Text(stringResource(R.string.settings_custom_prompt)) },
            supportingText = { Text(stringResource(R.string.settings_custom_prompt_hint)) },
            minLines = 4,
            maxLines = 12,
        )
    }

    SectionTitle(stringResource(R.string.settings_ui_language))
    Choices(
        listOf(
            UiLanguage.AUTO to stringResource(R.string.ui_language_auto),
            UiLanguage.DE to stringResource(R.string.ui_language_de),
            UiLanguage.EN to stringResource(R.string.ui_language_en),
        ),
        settings.uiLanguage,
    ) {
        if (it != settings.uiLanguage) {
            update(settings.copy(uiLanguage = it))
            onUiLanguageChanged()
        }
    }
}

@Composable
private fun ServerSettings(server: ServerConfig, onChange: (ServerConfig) -> Unit) {
    val scope = rememberCoroutineScope()
    var testing by remember { mutableStateOf(false) }
    var health by remember(server) { mutableStateOf<Health?>(null) }
    var timeout by remember { mutableStateOf(server.timeoutS.toString()) }
    val url = normalizeBaseUrl(server.baseUrl)

    SectionTitle(stringResource(R.string.settings_server))
    OutlinedTextField(
        server.baseUrl,
        { onChange(server.copy(baseUrl = it)) },
        Modifier.fillMaxWidth(),
        label = { Text(stringResource(R.string.settings_base_url)) },
        supportingText = { Text(stringResource(R.string.settings_base_url_hint)) },
        isError = server.baseUrl.isNotBlank() && url == null,
        singleLine = true,
        keyboardOptions = KeyboardOptions(autoCorrectEnabled = false, keyboardType = KeyboardType.Uri),
    )
    if (url != null && isUnencrypted(url)) {
        Text(
            stringResource(R.string.settings_http_warning),
            color = palette.warn,
            style = MaterialTheme.typography.bodySmall,
        )
    }
    OutlinedTextField(
        server.model,
        { onChange(server.copy(model = it)) },
        Modifier.fillMaxWidth(),
        label = { Text(stringResource(R.string.settings_model)) },
        singleLine = true,
        keyboardOptions = KeyboardOptions(autoCorrectEnabled = false),
    )
    OutlinedTextField(
        server.apiKey,
        { onChange(server.copy(apiKey = it)) },
        Modifier.fillMaxWidth(),
        label = { Text(stringResource(R.string.settings_api_key)) },
        singleLine = true,
        visualTransformation = PasswordVisualTransformation(),
        keyboardOptions = KeyboardOptions(autoCorrectEnabled = false, keyboardType = KeyboardType.Password),
    )
    OutlinedTextField(
        timeout,
        { typed ->
            timeout = typed.filter(Char::isDigit).take(3)
            timeout.toIntOrNull()?.takeIf { it in TIMEOUT_RANGE }?.let { onChange(server.copy(timeoutS = it)) }
        },
        Modifier.fillMaxWidth(),
        label = { Text(stringResource(R.string.settings_timeout)) },
        supportingText = {
            Text(stringResource(R.string.settings_timeout_hint, TIMEOUT_RANGE.first, TIMEOUT_RANGE.last))
        },
        isError = timeout.toIntOrNull() !in TIMEOUT_RANGE,
        singleLine = true,
        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
    )
    Row(
        Modifier.fillMaxWidth().toggleable(server.disableThinking, role = Role.Switch) {
            onChange(server.copy(disableThinking = it))
        },
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(16.dp),
    ) {
        Column(Modifier.weight(1f)) {
            Text(stringResource(R.string.settings_disable_thinking))
            Hint(stringResource(R.string.settings_disable_thinking_hint))
        }
        Switch(server.disableThinking, onCheckedChange = null)
    }
    OutlinedButton(
        onClick = {
            testing = true
            health = null
            scope.launch {
                health = withContext(Dispatchers.IO) { OpenAiHttpClient(server).checkHealth() }
                testing = false
            }
        },
        enabled = !testing && server.baseUrl.isNotBlank(),
    ) {
        Text(stringResource(if (testing) R.string.settings_testing else R.string.settings_test))
    }
    health?.let {
        Text(
            LocalContext.current.resources.healthText(it),
            color = if (it.status == HealthStatus.OK) palette.good else palette.warn,
        )
    }
}

private fun isUnencrypted(url: String): Boolean =
    URI(url).let { it.scheme.equals("http", ignoreCase = true) && it.host !in setOf("127.0.0.1", "localhost", "[::1]") }

private fun Resources.healthText(health: Health): String = when (health.status) {
    HealthStatus.OK -> getString(R.string.health_ok)
    HealthStatus.MODEL_NOT_LISTED -> getString(R.string.health_model_not_listed, health.detail)
    HealthStatus.LOADING -> getString(R.string.health_loading)
    HealthStatus.AUTH -> getString(R.string.health_auth)
    HealthStatus.HTTP_ERROR -> getString(R.string.health_http_error, health.detail)
    HealthStatus.UNREACHABLE -> getString(R.string.health_unreachable, health.detail)
    HealthStatus.BAD_URL -> getString(R.string.error_bad_url_title) + ". " + getString(R.string.error_bad_url_body)
}

@Composable
fun DictionaryScreen(store: SettingsStore) {
    var words by remember { mutableStateOf(store.dictionary()) }
    var typed by remember { mutableStateOf("") }
    fun add() {
        if (store.addWord(typed)) typed = ""
        words = store.dictionary()
    }

    Hint(stringResource(R.string.dictionary_hint))
    Row(
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        OutlinedTextField(
            typed,
            { typed = it },
            Modifier.weight(1f),
            label = { Text(stringResource(R.string.dictionary_word)) },
            singleLine = true,
            keyboardOptions = KeyboardOptions(autoCorrectEnabled = false, imeAction = ImeAction.Done),
            keyboardActions = KeyboardActions { add() },
        )
        Button(::add, enabled = dictionaryWord(typed) != null) { Text(stringResource(R.string.button_add)) }
    }
    if (words.isEmpty()) Hint(stringResource(R.string.dictionary_empty))
    Column {
        for (word in words) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text(word, Modifier.weight(1f))
                IconButton({
                    store.removeWord(word)
                    words = store.dictionary()
                }) {
                    Icon(Icons.Default.Delete, stringResource(R.string.button_remove_word, word))
                }
            }
        }
    }
}

@Composable
private fun SectionTitle(text: String) {
    Text(text, Modifier.padding(top = 8.dp), style = MaterialTheme.typography.titleMedium)
}

@Composable
private fun Hint(text: String) {
    Text(text, color = MaterialTheme.colorScheme.onSurfaceVariant, style = MaterialTheme.typography.bodySmall)
}

@Composable
private fun <T> Choices(options: List<Pair<T, String>>, selected: T, onSelect: (T) -> Unit) {
    Column(Modifier.selectableGroup()) {
        for ((option, label) in options) {
            Row(
                Modifier.fillMaxWidth()
                    .selectable(option == selected, role = Role.RadioButton) { onSelect(option) }
                    .padding(vertical = 8.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(12.dp),
            ) {
                RadioButton(option == selected, onClick = null)
                Text(label)
            }
        }
    }
}
