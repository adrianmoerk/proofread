package org.proofread.android.ui

import android.app.Application
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.proofread.android.core.CancelToken
import org.proofread.android.core.ErrorKind
import org.proofread.android.core.Hunk
import org.proofread.android.core.OpenAiHttpClient
import org.proofread.android.core.ParagraphCache
import org.proofread.android.core.Phase
import org.proofread.android.core.Preset
import org.proofread.android.core.PreviewMode
import org.proofread.android.core.PreviewSegment
import org.proofread.android.core.Progress
import org.proofread.android.core.ProofreadBackend
import org.proofread.android.core.ProofreadException
import org.proofread.android.core.RequestCancelledException
import org.proofread.android.core.ReviewCounts
import org.proofread.android.core.ReviewState
import org.proofread.android.core.Settings
import org.proofread.android.core.SettingsStore
import org.proofread.android.core.buildPlan
import org.proofread.android.core.buildPreviewSegments
import org.proofread.android.core.filterWithDictionary
import org.proofread.android.core.systemPrompt

sealed interface ReviewUi {
    /** No text is being checked. */
    data object Idle : ReviewUi

    data class Loading(val progress: Progress, val startedAt: Long) : ReviewUi

    data class Clean(val warning: String, val meta: String) : ReviewUi

    data class Failed(val kind: ErrorKind, val detail: String) : ReviewUi

    /** A snapshot of [ReviewState], so that Compose can tell what changed. */
    data class Review(
        val hunks: List<Hunk>,
        val selectedIndex: Int,
        val segments: List<PreviewSegment>,
        val mode: PreviewMode,
        val counts: ReviewCounts,
        val heldBack: List<Hunk>,
        val canUndo: Boolean,
        val canEnableSafe: Boolean,
        val warning: String,
        val meta: String,
        val text: String,
    ) : ReviewUi
}

/** Runs one check at a time and keeps its review across rotation. */
class ReviewViewModel(app: Application) : AndroidViewModel(app) {
    private val store = SettingsStore(app)
    private val cache = ParagraphCache()
    private var token: CancelToken? = null
    private var review: ReviewState? = null
    private var mode = PreviewMode.OUTPUT
    private var warning = ""
    private var meta = ""

    var ui: ReviewUi by mutableStateOf(ReviewUi.Idle)
        private set
    var original: String by mutableStateOf("")
        private set
    var preset: Preset by mutableStateOf(Preset.DEFAULT)
        private set

    /** The custom preset is only offered if the settings use it. */
    var offersCustom: Boolean by mutableStateOf(false)
        private set

    /** For tests and later backends, such as a model on the device. */
    var backendFor: (Settings) -> ProofreadBackend = { OpenAiHttpClient(it.server, cache) }

    fun start(text: String) {
        val configured = store.load().preset
        offersCustom = configured == Preset.CUSTOM
        original = text
        check(configured)
    }

    fun retry() = check(preset)

    /** Check the same text again as another language. */
    fun check(preset: Preset) {
        token?.cancel()
        val current = CancelToken()
        token = current
        this.preset = preset
        review = null
        val started = System.nanoTime()
        ui = ReviewUi.Loading(Progress(Phase.ASKING), started)

        val text = original
        val settings = store.load()
        val words = store.dictionary()
        viewModelScope.launch {
            val result = runCatching {
                withContext(Dispatchers.IO) {
                    val done = backendFor(settings).proofread(
                        text,
                        systemPrompt(preset, settings.customPrompt),
                        current,
                    ) { progress ->
                        viewModelScope.launch {
                            if (token === current && ui is ReviewUi.Loading) {
                                ui = ReviewUi.Loading(progress, started)
                            }
                        }
                    }
                    done to filterWithDictionary(buildPlan(text, done.text), words)
                }
            }
            if (token !== current || current.isCancelled) return@launch
            result.onSuccess { (done, plan) ->
                val seconds = (System.nanoTime() - started) / 1e9
                warning = listOf(done.warning, plan.warning).filter { it.isNotEmpty() }.joinToString("\n")
                // The service at home calls whatever it runs "proofread", which says nothing here.
                meta = listOfNotNull(
                    formatModel(done.model).takeIf { it != "proofread" },
                    "%.1f s".format(seconds),
                ).joinToString(" · ")
                if (plan.hasChanges) {
                    review = ReviewState(plan).also { it.selectFirstHeldBack() }
                    publish()
                } else {
                    ui = ReviewUi.Clean(warning, meta)
                }
            }.onFailure { error ->
                if (error !is RequestCancelledException) {
                    ui = ReviewUi.Failed(
                        (error as? ProofreadException)?.kind ?: ErrorKind.GENERIC,
                        error.message.orEmpty(),
                    )
                }
            }
        }
    }

    /** Stop a running check, and forget the text and its review. */
    fun close() {
        token?.cancel()
        token = null
        review = null
        original = ""
        ui = ReviewUi.Idle
    }

    fun select(index: Int) = change { select(index) }

    fun toggle(index: Int) = change {
        select(index)
        toggle(index)
    }

    fun edit(index: Int, newText: String) = change { edit(index, newText) }

    /** Leave the word as it is, and add it to the personal dictionary. */
    fun ignoreWord(index: Int) = change {
        if (store.addWord(hunks[index].origText)) ignoreWord(index)
    }

    fun enableAllSafe() = change { enableAllSafe() }

    fun enableRewrites() = change { enableRewrites() }

    fun undo() = change { undo() }

    fun showAs(mode: PreviewMode) {
        this.mode = mode
        publish()
    }

    private fun change(action: ReviewState.() -> Unit) {
        review?.action()
        publish()
    }

    private fun publish() {
        val state = review ?: return
        ui = ReviewUi.Review(
            hunks = state.hunks,
            selectedIndex = state.selectedIndex,
            segments = buildPreviewSegments(state.plan.original, state.hunks, state.selectedIndex, mode),
            mode = mode,
            counts = state.counts,
            heldBack = state.heldBack,
            canUndo = state.canUndo,
            canEnableSafe = state.canEnableSafe,
            warning = warning,
            meta = meta,
            text = state.currentText(),
        )
    }

    override fun onCleared() {
        token?.cancel()
    }
}
