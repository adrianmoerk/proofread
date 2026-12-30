package org.proofread.android.ui

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Check
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.Warning
import androidx.compose.material3.Button
import androidx.compose.material3.Checkbox
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.FilterChip
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedCard
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.SegmentedButton
import androidx.compose.material3.SegmentedButtonDefaults
import androidx.compose.material3.SingleChoiceSegmentedButtonRow
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.rememberModalBottomSheetState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextDecoration
import androidx.compose.ui.text.withStyle
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.delay
import org.proofread.android.R
import org.proofread.android.core.ErrorKind
import org.proofread.android.core.Hunk
import org.proofread.android.core.Preset
import org.proofread.android.core.PreviewMode
import org.proofread.android.core.PreviewSegment
import org.proofread.android.core.SegmentStyle
import org.proofread.android.core.dictionaryWord
import org.proofread.android.core.warningText

/** What happens with the corrected text. */
enum class ResultAction { REPLACE, COPY, COPY_OR_SHARE }

private val ReviewUi.Failed.needsSettings: Boolean
    get() = kind in setOf(
        ErrorKind.NOT_SET_UP, ErrorKind.BAD_URL, ErrorKind.UNREACHABLE, ErrorKind.AUTH, ErrorKind.MODEL_MISSING,
    )

/** The review in a bottom sheet over whatever is behind it. */
@Composable
fun ReviewSheet(
    model: ReviewViewModel,
    action: ResultAction,
    onAccept: (String) -> Unit,
    onOpenSettings: () -> Unit,
    onDismiss: () -> Unit,
) {
    ModalBottomSheet(
        onDismissRequest = onDismiss,
        sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true),
    ) {
        ReviewContent(model, action, onAccept, onOpenSettings, onDismiss)
    }
}

@Composable
fun ReviewContent(
    model: ReviewViewModel,
    action: ResultAction,
    onAccept: (String) -> Unit,
    onOpenSettings: () -> Unit,
    onDismiss: () -> Unit,
) {
    val ui = model.ui
    Column(
        Modifier.fillMaxWidth().imePadding().padding(horizontal = 16.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        Header(ui, onDismiss)
        PresetRow(model.preset, model.offersCustom) { if (it != model.preset) model.check(it) }
        if (ui is ReviewUi.Review) {
            ReviewView(ui, model, action, onAccept, onDismiss)
        } else {
            Column(
                Modifier.weight(1f, fill = false).verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(12.dp),
            ) {
                when (ui) {
                    is ReviewUi.Loading -> LoadingView(ui, model.original, onDismiss)
                    is ReviewUi.Clean -> CleanView(ui, onDismiss)
                    is ReviewUi.Failed -> ErrorView(ui, model::retry, onOpenSettings)
                    else -> Unit
                }
            }
        }
    }
}

@Composable
private fun Header(ui: ReviewUi, onDismiss: () -> Unit) {
    val meta = when (ui) {
        is ReviewUi.Review -> ui.meta
        is ReviewUi.Clean -> ui.meta
        else -> ""
    }
    Row(verticalAlignment = Alignment.CenterVertically) {
        Column(Modifier.weight(1f)) {
            Text(stringResource(R.string.app_title), style = MaterialTheme.typography.titleLarge)
            if (meta.isNotEmpty()) {
                Text(
                    meta,
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
        }
        IconButton(onDismiss) { Icon(Icons.Default.Close, stringResource(R.string.button_close)) }
    }
}

@Composable
private fun PresetRow(current: Preset, offersCustom: Boolean, onSelect: (Preset) -> Unit) {
    val presets = listOf(
        Preset.DE_EN to R.string.preset_de_en,
        Preset.DE to R.string.preset_de,
        Preset.EN to R.string.preset_en,
        Preset.CUSTOM to R.string.preset_custom,
    )
    FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        for ((preset, label) in presets) {
            if (preset == Preset.CUSTOM && !offersCustom) continue
            FilterChip(preset == current, { onSelect(preset) }, { Text(stringResource(label)) })
        }
    }
}

@Composable
private fun TextFrame(text: AnnotatedString) {
    Surface(
        Modifier.fillMaxWidth(),
        shape = RoundedCornerShape(12.dp),
        color = MaterialTheme.colorScheme.surfaceContainerLowest,
        border = BorderStroke(1.dp, MaterialTheme.colorScheme.outlineVariant),
    ) {
        Text(
            text,
            Modifier.heightIn(max = 220.dp).verticalScroll(rememberScrollState()).padding(12.dp),
            style = MaterialTheme.typography.bodyLarge,
        )
    }
}

@Composable
private fun ColumnScope.LoadingView(ui: ReviewUi.Loading, original: String, onCancel: () -> Unit) {
    var seconds by remember(ui.startedAt) { mutableIntStateOf(0) }
    LaunchedEffect(ui.startedAt) {
        while (true) {
            seconds = ((System.nanoTime() - ui.startedAt) / 1_000_000_000).toInt()
            delay(500)
        }
    }
    val (label, position) = LocalContext.current.resources.progressText(ui.progress, seconds)
    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(12.dp)) {
        CircularProgressIndicator(Modifier.size(20.dp), strokeWidth = 2.dp)
        Text(label)
    }
    if (position == null) {
        LinearProgressIndicator(Modifier.fillMaxWidth())
    } else {
        LinearProgressIndicator({ position }, Modifier.fillMaxWidth())
    }
    TextFrame(AnnotatedString(original, SpanStyle(MaterialTheme.colorScheme.onSurfaceVariant)))
    OutlinedButton(onCancel, Modifier.align(Alignment.End).padding(bottom = 16.dp)) {
        Text(stringResource(R.string.button_cancel))
    }
}

@Composable
private fun ColumnScope.CleanView(ui: ReviewUi.Clean, onClose: () -> Unit) {
    WarningBanner(ui.warning)
    Column(
        Modifier.fillMaxWidth().padding(vertical = 24.dp),
        horizontalAlignment = Alignment.CenterHorizontally,
        verticalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        Icon(Icons.Default.Check, null, Modifier.size(48.dp), tint = palette.good)
        Text(stringResource(R.string.clean_title), style = MaterialTheme.typography.titleMedium)
        Text(stringResource(R.string.clean_body), color = MaterialTheme.colorScheme.onSurfaceVariant)
    }
    Button(onClose, Modifier.align(Alignment.End).padding(bottom = 16.dp)) {
        Text(stringResource(R.string.button_close))
    }
}

@Composable
private fun ErrorView(ui: ReviewUi.Failed, onRetry: () -> Unit, onOpenSettings: () -> Unit) {
    val (title, body) = LocalContext.current.resources.errorText(ui.kind)
    Column(
        Modifier.fillMaxWidth().padding(vertical = 16.dp),
        horizontalAlignment = Alignment.CenterHorizontally,
        verticalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        Icon(Icons.Default.Warning, null, Modifier.size(40.dp), tint = palette.warn)
        Text(title, style = MaterialTheme.typography.titleMedium, textAlign = TextAlign.Center)
        Text(body, textAlign = TextAlign.Center)
        if (ui.detail.isNotEmpty()) {
            Text(
                ui.detail,
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                textAlign = TextAlign.Center,
            )
        }
    }
    FlowRow(
        Modifier.fillMaxWidth().padding(bottom = 16.dp),
        horizontalArrangement = Arrangement.spacedBy(8.dp, Alignment.End),
    ) {
        if (ui.needsSettings) {
            OutlinedButton(onOpenSettings) { Text(stringResource(R.string.button_open_settings)) }
        }
        Button(onRetry) { Text(stringResource(R.string.button_retry)) }
    }
}

@Composable
private fun WarningBanner(warning: String) {
    if (warning.isEmpty()) return
    val german = LocalContext.current.resources.configuration.locales[0].language == "de"
    Surface(
        Modifier.fillMaxWidth(),
        shape = RoundedCornerShape(8.dp),
        color = palette.warnBg,
        border = BorderStroke(1.dp, palette.warn.copy(alpha = 0.55f)),
    ) {
        Text(
            warningText(warning, german),
            Modifier.padding(horizontal = 12.dp, vertical = 8.dp),
            style = MaterialTheme.typography.bodyMedium,
        )
    }
}

@Composable
private fun HeldBackBanner(heldBack: List<Hunk>, onEnable: () -> Unit) {
    val (label, button) = LocalContext.current.resources.heldBackText(heldBack)
    Column(
        Modifier.fillMaxWidth().clip(RoundedCornerShape(8.dp)).background(palette.warnBg)
            .padding(start = 12.dp, end = 4.dp, top = 8.dp),
    ) {
        Text(label, color = palette.warn, style = MaterialTheme.typography.bodyMedium)
        TextButton(onEnable, Modifier.align(Alignment.End)) { Text(button) }
    }
}

@Composable
private fun ColumnScope.ReviewView(
    ui: ReviewUi.Review,
    model: ReviewViewModel,
    action: ResultAction,
    onAccept: (String) -> Unit,
    onDismiss: () -> Unit,
) {
    val context = LocalContext.current
    val resources = context.resources
    var editing by rememberSaveable { mutableStateOf<Int?>(null) }

    LazyColumn(
        Modifier.weight(1f, fill = false),
        verticalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        if (ui.warning.isNotEmpty()) item { WarningBanner(ui.warning) }
        if (ui.heldBack.isNotEmpty()) item { HeldBackBanner(ui.heldBack, model::enableRewrites) }
        item { PreviewModeRow(ui.mode, model::showAs) }
        item { TextFrame(previewText(ui.segments)) }
        item {
            Text(resources.countText(ui.counts), Modifier.padding(top = 4.dp), style = MaterialTheme.typography.titleSmall)
        }
        itemsIndexed(ui.hunks, key = { _, hunk -> hunk.id }) { index, hunk ->
            HunkCard(
                hunk = hunk,
                selected = index == ui.selectedIndex,
                editing = editing == hunk.id,
                onSelect = { model.select(index) },
                onToggle = { model.toggle(index) },
                onStartEdit = {
                    model.select(index)
                    editing = hunk.id
                },
                onEdit = { newText ->
                    if (newText != null) model.edit(index, newText)
                    editing = null
                },
                onIgnore = { model.ignoreWord(index) },
            )
        }
    }

    Column(Modifier.padding(bottom = 12.dp)) {
        FlowRow(horizontalArrangement = Arrangement.spacedBy(4.dp)) {
            TextButton(model::undo, enabled = ui.canUndo) { Text(stringResource(R.string.button_undo)) }
            TextButton(model::enableAllSafe, enabled = ui.canEnableSafe) { Text(stringResource(R.string.button_safe)) }
            if (action == ResultAction.REPLACE) {
                // Some apps ignore the text they get back.
                TextButton({ context.copyText(ui.text) }) { Text(stringResource(R.string.button_copy)) }
            }
            if (action == ResultAction.COPY_OR_SHARE) {
                TextButton({ context.shareText(ui.text) }) { Text(stringResource(R.string.button_share)) }
            }
        }
        Button(
            onClick = { if (ui.counts.enabled == 0) onDismiss() else onAccept(ui.text) },
            modifier = Modifier.fillMaxWidth(),
            enabled = editing == null,
        ) {
            Text(resources.applyText(ui.counts.enabled, copies = action != ResultAction.REPLACE))
        }
    }
}

@Composable
private fun PreviewModeRow(current: PreviewMode, onSelect: (PreviewMode) -> Unit) {
    val modes = listOf(
        PreviewMode.OUTPUT to R.string.mode_output,
        PreviewMode.DIFF to R.string.mode_diff,
        PreviewMode.PLAIN to R.string.mode_plain,
    )
    SingleChoiceSegmentedButtonRow(Modifier.fillMaxWidth()) {
        modes.forEachIndexed { index, (mode, label) ->
            SegmentedButton(
                selected = mode == current,
                onClick = { onSelect(mode) },
                shape = SegmentedButtonDefaults.itemShape(index, modes.size),
                icon = {},
            ) {
                Text(stringResource(label), maxLines = 1)
            }
        }
    }
}

@Composable
private fun previewText(segments: List<PreviewSegment>): AnnotatedString {
    val colors = palette
    return buildAnnotatedString {
        for (segment in segments) withStyle(spanStyle(segment.style, colors)) { append(segment.text) }
    }
}

private fun spanStyle(style: SegmentStyle, colors: Palette): SpanStyle = when (style) {
    SegmentStyle.PLAIN -> SpanStyle()
    SegmentStyle.INS, SegmentStyle.TYPO, SegmentStyle.ADDED -> SpanStyle(colors.good, background = colors.goodBg)
    SegmentStyle.INS_ACTIVE, SegmentStyle.ADDED_ACTIVE ->
        SpanStyle(colors.good, fontWeight = FontWeight.Bold, background = colors.selectedBg)
    SegmentStyle.DEL ->
        SpanStyle(colors.bad, background = colors.badBg, textDecoration = TextDecoration.LineThrough)
    SegmentStyle.DEL_ACTIVE ->
        SpanStyle(colors.bad, background = colors.selectedBg, textDecoration = TextDecoration.LineThrough)
    SegmentStyle.DISABLED -> SpanStyle(colors.warn, background = colors.warnBg)
    SegmentStyle.DISABLED_ACTIVE, SegmentStyle.REWRITE_ACTIVE ->
        SpanStyle(colors.warn, fontWeight = FontWeight.Bold, background = colors.selectedBg)
}

/** [onEdit] gets the new wording, or null if the user changed their mind. */
@Composable
private fun HunkCard(
    hunk: Hunk,
    selected: Boolean,
    editing: Boolean,
    onSelect: () -> Unit,
    onToggle: () -> Unit,
    onStartEdit: () -> Unit,
    onEdit: (String?) -> Unit,
    onIgnore: () -> Unit,
) {
    val resources = LocalContext.current.resources
    val colors = palette
    val (before, after) = resources.hunkParts(hunk)
    val accent = if (hunk.enabled) colors.good else colors.warn
    OutlinedCard(
        Modifier.fillMaxWidth().clickable(onClick = onSelect),
        border = BorderStroke(
            if (selected) 2.dp else 1.dp,
            if (selected) MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.outlineVariant,
        ),
    ) {
        Row(Modifier.padding(end = 12.dp), verticalAlignment = Alignment.CenterVertically) {
            Checkbox(
                hunk.enabled,
                { onToggle() },
                Modifier.semantics { contentDescription = "$before → $after" },
            )
            Text(
                buildAnnotatedString {
                    // For an insertion, this is only the word in front of it, and that stays.
                    val removed = SpanStyle(colors.bad, textDecoration = TextDecoration.LineThrough)
                    withStyle(if (hunk.origText.isEmpty()) SpanStyle() else removed) { append(before) }
                    append(" → ")
                    withStyle(SpanStyle(accent, fontWeight = FontWeight.SemiBold)) { append(after) }
                },
                Modifier.weight(1f).padding(vertical = 8.dp),
            )
            Spacer(Modifier.size(8.dp))
            Text(
                resources.hunkLabel(hunk),
                Modifier.clip(RoundedCornerShape(50))
                    .background(if (hunk.enabled) colors.goodBg else colors.warnBg)
                    .padding(horizontal = 8.dp, vertical = 2.dp),
                color = accent,
                style = MaterialTheme.typography.labelSmall,
            )
        }
        if (editing) {
            EditField(hunk, onEdit)
        } else if (selected) {
            Text(
                resources.hunkExplanation(hunk),
                Modifier.padding(horizontal = 16.dp),
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                style = MaterialTheme.typography.bodySmall,
            )
            FlowRow(Modifier.padding(horizontal = 4.dp)) {
                TextButton(onStartEdit) { Text(stringResource(R.string.button_edit)) }
                if (dictionaryWord(hunk.origText) != null) {
                    TextButton(onIgnore) { Text(stringResource(R.string.button_ignore)) }
                }
            }
        }
    }
}

@Composable
private fun EditField(hunk: Hunk, onEdit: (String?) -> Unit) {
    var text by rememberSaveable(hunk.id) { mutableStateOf(hunk.newText) }
    Column(Modifier.padding(start = 12.dp, end = 12.dp, bottom = 4.dp)) {
        OutlinedTextField(
            text,
            { text = it },
            Modifier.fillMaxWidth(),
            label = { Text(stringResource(R.string.hunk_edit_label)) },
        )
        Row(Modifier.align(Alignment.End)) {
            TextButton({ onEdit(null) }) { Text(stringResource(R.string.button_cancel)) }
            TextButton({ onEdit(text) }) { Text(stringResource(R.string.button_save)) }
        }
    }
}
