"""Tkinter review popup & first-run setup wizard for Windows.

Reuses PopupState, build_preview_segments, build_stream_segments, i18n, messages, and theme
directly from the shared core.
"""

from __future__ import annotations

from dataclasses import dataclass
import threading
import time
import tkinter as tk
from tkinter import ttk
from typing import Callable

from ..i18n import set_language, t
from ..messages import error_text, hunk_explanation, hunk_label, warning_text
from ..popup import (
    PREVIEW_MODES,
    PopupResult,
    PopupState,
    add_to_dictionary,
    build_preview_segments,
    build_stream_segments,
    can_apply_unseen,
    format_apply,
    format_count,
    format_held_back,
    format_progress,
    hunk_parts,
)
from ..review import Checked, Loader, LoadTask
from ..theme import DARK, LIGHT
from .llm_manager import DownloadProgress, LocalLLMManager, write_windows_config
from .win32 import is_windows_dark_mode

_POLL_MS = 35
_ACCEPT_DELAY_S = 0.25
_STREAM_INTERVAL_S = 0.1
_PRESETS = ("de-en", "de", "en")


@dataclass(frozen=True)
class _TkColors:
    bg: str
    surface: str
    border: str
    fg: str
    dim: str
    good: str
    warn: str
    bad: str
    good_bg: str
    warn_bg: str
    bad_bg: str
    selected_bg: str
    accent: str
    accent_fg: str
    button_bg: str


def _palette() -> _TkColors:
    if is_windows_dark_mode():
        return _TkColors(
            bg="#1b1d21",
            surface="#24272d",
            border="#383d47",
            fg="#e8eaed",
            dim="#9aa0a6",
            good=DARK.good,
            warn=DARK.warn,
            bad=DARK.bad,
            good_bg="#1f3b28",
            warn_bg="#3d321c",
            bad_bg="#422224",
            selected_bg="#263c5e",
            accent="#2e7d47",
            accent_fg="#ffffff",
            button_bg="#2f333b",
        )
    return _TkColors(
        bg="#f7f8fa",
        surface="#ffffff",
        border="#d8dce3",
        fg="#1c1f24",
        dim="#5f6672",
        good=LIGHT.good,
        warn=LIGHT.warn,
        bad=LIGHT.bad,
        good_bg="#e2f4e7",
        warn_bg="#fdf0d5",
        bad_bg="#fde6e4",
        selected_bg="#dce8fc",
        accent="#146c2e",
        accent_fg="#ffffff",
        button_bg="#eceff4",
    )


def _center_window(win: tk.Tk | tk.Toplevel, width: int, height: int) -> None:
    win.update_idletasks()
    sw = win.winfo_screenwidth()
    sh = win.winfo_screenheight()
    x = max(20, (sw - width) // 2)
    y = max(20, (sh - height) // 3)
    win.geometry(f"{width}x{height}+{x}+{y}")


class TkReviewPopup:
    """Modal review popup backed by PopupState."""

    def __init__(
        self,
        original: str,
        load: Loader,
        task: LoadTask,
        *,
        notice: str = "",
        copies: bool = False,
        make_loader: Callable[[str], Loader] | None = None,
        current_preset: str | None = None,
        icon_path: str | None = None,
    ) -> None:
        self._original = original
        self._load = load
        self._task = task
        self._notice = notice
        self._copies = copies
        self._make_loader = make_loader
        self._current_preset = current_preset or "de-en"
        self._icon_path = icon_path

        self._colors = _palette()
        self._state: PopupState | None = None
        self._mode = "output"
        self._view = "loading"
        self._queued_accept = False
        self._review_shown_at = 0.0
        self._last_stream_at = 0.0
        self._last_stream_len = -1
        self._editing = False
        self._kept_focus = True
        self._had_focus = False
        self._accepted_text: str | None = None
        self._status_clear_job: str | None = None

        self._root = tk.Tk()
        self._root.title(t("app.title"))
        self._root.configure(bg=self._colors.bg)
        self._root.minsize(640, 460)
        self._root.attributes("-topmost", True)
        if self._icon_path:
            try:
                self._root.iconbitmap(self._icon_path)
            except Exception:
                pass
        _center_window(self._root, 780, 580)

        self._style = ttk.Style(self._root)
        try:
            self._style.theme_use("clam")
        except Exception:
            pass
        self._configure_styles()

        self._container = tk.Frame(self._root, bg=self._colors.bg, padx=16, pady=14)
        self._container.pack(fill="both", expand=True)

        self._root.protocol("WM_DELETE_WINDOW", self._cancel)
        self._root.bind("<FocusIn>", self._on_focus_in)
        self._root.bind("<FocusOut>", self._on_focus_out)
        self._root.bind("<Key>", self._on_key)

        self._build_loading_view()
        self._root.after(10, self._grab_focus)
        self._root.after(_POLL_MS, self._poll_task)

    def _configure_styles(self) -> None:
        c = self._colors
        self._style.configure(
            "Proofread.Horizontal.TProgressbar",
            troughcolor=c.surface,
            background=c.accent,
            bordercolor=c.border,
            lightcolor=c.accent,
            darkcolor=c.accent,
        )

    def _grab_focus(self) -> None:
        try:
            self._root.lift()
            self._root.focus_force()
            self._had_focus = True
        except Exception:
            pass

    def _on_focus_in(self, _event: tk.Event) -> None:
        self._had_focus = True

    def _on_focus_out(self, _event: tk.Event) -> None:
        if self._had_focus and self._root.focus_displayof() is None:
            self._kept_focus = False

    def _clear_container(self) -> None:
        for child in self._container.winfo_children():
            child.destroy()

    def _make_btn(
        self,
        parent: tk.Widget,
        text: str,
        command: Callable[[], None],
        *,
        primary: bool = False,
        small: bool = False,
    ) -> tk.Button:
        c = self._colors
        bg = c.accent if primary else c.button_bg
        fg = c.accent_fg if primary else c.fg
        font = ("Segoe UI", 9 if small else 10, "bold" if primary else "normal")
        return tk.Button(
            parent,
            text=text,
            command=command,
            bg=bg,
            fg=fg,
            activebackground=bg,
            activeforeground=fg,
            relief="flat",
            bd=0,
            padx=10 if small else 14,
            pady=4 if small else 7,
            font=font,
            cursor="hand2",
            highlightthickness=1,
            highlightbackground=c.border,
        )

    # ---------------------------------------------------------------- loading

    def _build_loading_view(self) -> None:
        self._view = "loading"
        self._editing = False
        self._clear_container()
        c = self._colors

        header = tk.Frame(self._container, bg=c.bg)
        header.pack(fill="x", pady=(0, 8))
        tk.Label(
            header, text=t("app.title"), bg=c.bg, fg=c.fg, font=("Segoe UI", 13, "bold")
        ).pack(side="left")
        self._load_status = tk.Label(
            header, text=t("loading.checking"), bg=c.bg, fg=c.dim, font=("Segoe UI", 10)
        )
        self._load_status.pack(side="right")

        self._progress = ttk.Progressbar(
            self._container,
            mode="indeterminate",
            style="Proofread.Horizontal.TProgressbar",
        )
        self._progress.pack(fill="x", pady=(0, 10))
        self._progress.start(14)

        frame = tk.Frame(self._container, bg=c.surface, highlightbackground=c.border, highlightthickness=1)
        frame.pack(fill="both", expand=True)
        self._stream_text = tk.Text(
            frame,
            wrap="word",
            bg=c.surface,
            fg=c.fg,
            font=("Segoe UI", 11),
            relief="flat",
            padx=12,
            pady=10,
            state="normal",
        )
        self._stream_text.pack(fill="both", expand=True)
        self._stream_text.tag_configure("plain", foreground=c.fg)
        self._stream_text.tag_configure("pending", foreground=c.dim)
        self._stream_text.tag_configure("ins", foreground=c.good, background=c.good_bg)
        self._stream_text.insert("1.0", self._original, "pending")
        self._stream_text.configure(state="disabled")

        footer = tk.Frame(self._container, bg=c.bg)
        footer.pack(fill="x", pady=(10, 0))
        self._queue_label = tk.Label(
            footer,
            text=f"Enter: {t('loading.queue_hint')}",
            bg=c.bg,
            fg=c.dim,
            font=("Segoe UI", 9),
        )
        self._queue_label.pack(side="left")
        self._make_btn(footer, f"{t('button.cancel')} (Esc)", self._cancel).pack(side="right")

    def _poll_task(self) -> None:
        if self._view != "loading":
            return
        if self._task.done:
            if self._task.error is not None:
                self._build_error_view(self._task.error)
                return
            assert self._task.result is not None
            self._on_loaded(self._task.result)
            return

        label, fraction = format_progress(self._task.progress, self._task.elapsed)
        self._load_status.configure(text=label)
        if fraction is not None:
            if str(self._progress["mode"]) != "determinate":
                self._progress.stop()
                self._progress.configure(mode="determinate", maximum=100.0)
            self._progress["value"] = fraction * 100.0

        written = getattr(self._task.progress, "text", "") or ""
        now = time.monotonic()
        if written and len(written) != self._last_stream_len and now - self._last_stream_at >= _STREAM_INTERVAL_S:
            self._last_stream_at = now
            self._last_stream_len = len(written)
            self._stream_text.configure(state="normal")
            self._stream_text.delete("1.0", "end")
            for seg, tag in build_stream_segments(self._original, written):
                self._stream_text.insert("end", seg, tag)
            self._stream_text.configure(state="disabled")

        self._root.after(_POLL_MS, self._poll_task)

    def _on_loaded(self, checked: Checked) -> None:
        plan = checked.plan
        if not plan.hunks and not plan.warning and not plan.suspicious:
            self._build_clean_view(checked.meta)
            return
        if self._queued_accept and can_apply_unseen(plan):
            self._accepted_text = plan.apply()
            self._root.destroy()
            return
        self._state = PopupState(plan=plan, meta_label=checked.meta)
        self._state.select_first_held_back()
        self._review_shown_at = time.monotonic()
        self._build_review_view()

    # ---------------------------------------------------------------- review

    def _build_review_view(self) -> None:
        assert self._state is not None
        self._view = "review"
        self._editing = False
        self._clear_container()
        c = self._colors

        # Top bar: title + count pill + presets + meta
        top = tk.Frame(self._container, bg=c.bg)
        top.pack(fill="x", pady=(0, 8))
        tk.Label(top, text=t("app.title"), bg=c.bg, fg=c.fg, font=("Segoe UI", 13, "bold")).pack(side="left")
        self._count_pill = tk.Label(top, text="", bg=c.good_bg, fg=c.good, font=("Segoe UI", 9, "bold"), padx=8, pady=2)
        self._count_pill.pack(side="left", padx=(10, 0))

        if self._make_loader is not None:
            preset_box = tk.Frame(top, bg=c.bg)
            preset_box.pack(side="right")
            for idx, preset in enumerate(_PRESETS, 1):
                active = preset == self._current_preset
                btn = self._make_btn(
                    preset_box,
                    f"{idx}:{t(f'preset.{preset}')}",
                    lambda p=preset: self._rerun_preset(p),
                    primary=active,
                    small=True,
                )
                btn.pack(side="left", padx=2)

        tk.Label(
            top, text=self._state.meta_label, bg=c.bg, fg=c.dim, font=("Segoe UI", 9)
        ).pack(side="right", padx=(0, 10))

        # Banners container
        self._banners = tk.Frame(self._container, bg=c.bg)
        self._banners.pack(fill="x")

        # Preview header + view mode buttons
        prev_hdr = tk.Frame(self._container, bg=c.bg)
        prev_hdr.pack(fill="x", pady=(6, 4))
        self._prev_title = tk.Label(
            prev_hdr, text=t("review.result"), bg=c.bg, fg=c.fg, font=("Segoe UI", 10, "bold")
        )
        self._prev_title.pack(side="left")
        self._mode_buttons: dict[str, tk.Button] = {}
        mode_box = tk.Frame(prev_hdr, bg=c.bg)
        mode_box.pack(side="right")
        for mode in PREVIEW_MODES:
            b = self._make_btn(
                mode_box,
                t(f"mode.{mode}"),
                lambda m=mode: self._set_mode(m),
                primary=(mode == self._mode),
                small=True,
            )
            b.pack(side="left", padx=2)
            self._mode_buttons[mode] = b

        # Preview text box
        prev_frame = tk.Frame(self._container, bg=c.surface, highlightbackground=c.border, highlightthickness=1)
        prev_frame.pack(fill="both", expand=True, pady=(0, 8))
        prev_scroll = tk.Scrollbar(prev_frame)
        prev_scroll.pack(side="right", fill="y")
        self._preview = tk.Text(
            prev_frame,
            wrap="word",
            height=7,
            bg=c.surface,
            fg=c.fg,
            font=("Segoe UI", 11),
            relief="flat",
            padx=12,
            pady=8,
            yscrollcommand=prev_scroll.set,
            cursor="arrow",
        )
        self._preview.pack(fill="both", expand=True)
        prev_scroll.configure(command=self._preview.yview)
        self._configure_preview_tags()

        # Hunks list header + status toast
        list_hdr = tk.Frame(self._container, bg=c.bg)
        list_hdr.pack(fill="x", pady=(2, 4))
        tk.Label(list_hdr, text=t("review.changes"), bg=c.bg, fg=c.fg, font=("Segoe UI", 10, "bold")).pack(
            side="left"
        )
        self._status_toast = tk.Label(list_hdr, text="", bg=c.bg, fg=c.good, font=("Segoe UI", 9, "bold"))
        self._status_toast.pack(side="right")

        # Scrollable hunk list
        list_outer = tk.Frame(self._container, bg=c.surface, highlightbackground=c.border, highlightthickness=1)
        list_outer.pack(fill="both", expand=True)
        self._list_canvas = tk.Canvas(list_outer, bg=c.surface, highlightthickness=0, height=160)
        list_sb = tk.Scrollbar(list_outer, orient="vertical", command=self._list_canvas.yview)
        self._list_inner = tk.Frame(self._list_canvas, bg=c.surface)
        self._list_window = self._list_canvas.create_window((0, 0), window=self._list_inner, anchor="nw")
        self._list_canvas.configure(yscrollcommand=list_sb.set)
        self._list_canvas.pack(side="left", fill="both", expand=True)
        list_sb.pack(side="right", fill="y")
        self._list_inner.bind(
            "<Configure>",
            lambda _e: self._list_canvas.configure(scrollregion=self._list_canvas.bbox("all")),
        )
        self._list_canvas.bind(
            "<Configure>",
            lambda e: self._list_canvas.itemconfigure(self._list_window, width=e.width),
        )
        self._list_canvas.bind(
            "<MouseWheel>",
            lambda e: self._list_canvas.yview_scroll(int(-1 * (e.delta / 120)), "units"),
        )

        # Inline edit bar (hidden until 'e' is pressed)
        self._edit_bar = tk.Frame(self._container, bg=c.bg)
        self._edit_entry = tk.Entry(
            self._edit_bar, bg=c.surface, fg=c.fg, insertbackground=c.fg, font=("Segoe UI", 10), relief="solid", bd=1
        )
        self._edit_entry.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self._edit_entry.bind("<Return>", lambda _e: self._commit_inline_edit())
        self._edit_entry.bind("<Escape>", lambda _e: self._cancel_inline_edit())
        self._make_btn(self._edit_bar, "OK", self._commit_inline_edit, primary=True, small=True).pack(side="left", padx=2)
        self._make_btn(self._edit_bar, t("button.cancel"), self._cancel_inline_edit, small=True).pack(side="left")

        # Footer action bar
        footer = tk.Frame(self._container, bg=c.bg)
        footer.pack(fill="x", pady=(10, 0))
        self._undo_btn = self._make_btn(footer, f"{t('button.undo')} (u)", self._undo, small=True)
        self._undo_btn.pack(side="left", padx=(0, 4))
        self._make_btn(footer, f"{t('button.safe')} (a)", self._enable_safe, small=True).pack(side="left", padx=4)
        self._make_btn(footer, f"{t('hint.edit')} (e)", self._start_inline_edit, small=True).pack(side="left", padx=4)
        self._make_btn(footer, f"{t('hint.ignore')} (i)", self._ignore_selected, small=True).pack(side="left", padx=4)

        self._apply_btn = self._make_btn(footer, "", self._accept, primary=True)
        self._apply_btn.pack(side="right", padx=(6, 0))
        self._make_btn(footer, f"{t('button.cancel')} (Esc)", self._cancel).pack(side="right")

        # Shortcuts hint line
        hints = tk.Label(
            self._container,
            text=(
                f"↑/↓ j/k: {t('hint.select')} · Space: {t('hint.toggle')} · "
                f"Tab: {t('hint.held_back')} · v: {t('mode.diff')} · r: {t('hint.rerun')}"
            ),
            bg=c.bg,
            fg=c.dim,
            font=("Segoe UI", 8),
        )
        hints.pack(anchor="w", pady=(6, 0))

        self._render_review()

    def _configure_preview_tags(self) -> None:
        c = self._colors
        p = self._preview
        p.tag_configure("plain", foreground=c.fg)
        p.tag_configure("ins", foreground=c.good, background=c.good_bg)
        p.tag_configure("typo", foreground=c.good, background=c.good_bg)
        p.tag_configure("added", foreground=c.good, background=c.good_bg)
        p.tag_configure("ins_active", foreground=c.good, background=c.selected_bg, underline=True)
        p.tag_configure("added_active", foreground=c.good, background=c.selected_bg, underline=True)
        p.tag_configure("del", foreground=c.bad, background=c.bad_bg, overstrike=True)
        p.tag_configure("del_active", foreground=c.bad, background=c.selected_bg, overstrike=True)
        p.tag_configure("disabled", foreground=c.warn, background=c.warn_bg)
        p.tag_configure("disabled_active", foreground=c.warn, background=c.selected_bg, underline=True)
        p.tag_configure("rewrite_active", foreground=c.warn, background=c.selected_bg, underline=True)

    def _render_review(self) -> None:
        assert self._state is not None
        c = self._colors
        st = self._state
        enabled, total, _ = st.counts()

        self._count_pill.configure(
            text=format_count(enabled, total),
            fg=c.good if enabled else c.warn,
            bg=c.good_bg if enabled else c.warn_bg,
        )
        self._apply_btn.configure(text=f"{format_apply(enabled, copies=self._copies)} (Enter)")
        self._undo_btn.configure(state="normal" if st.undo_stack else "disabled")
        self._prev_title.configure(
            text=t("review.comparison") if self._mode == "diff" else t("review.result")
        )
        for mode, btn in self._mode_buttons.items():
            active = mode == self._mode
            btn.configure(
                bg=c.accent if active else c.button_bg,
                fg=c.accent_fg if active else c.fg,
            )

        # Banners
        for child in self._banners.winfo_children():
            child.destroy()
        if self._notice:
            self._add_banner(self._notice)
        if st.plan.warning:
            self._add_banner(warning_text(st.plan.warning))
        held = st.held_back
        if held:
            msg, btn_text = format_held_back(held)
            bar = tk.Frame(self._banners, bg=c.warn_bg, padx=10, pady=5)
            bar.pack(fill="x", pady=(0, 4))
            tk.Label(bar, text=msg, bg=c.warn_bg, fg=c.warn, font=("Segoe UI", 9, "bold")).pack(side="left")
            self._make_btn(bar, f"{btn_text} (Shift+A)", self._enable_rewrites, small=True).pack(side="right")

        # Preview text
        self._preview.configure(state="normal")
        self._preview.delete("1.0", "end")
        for seg, tag, _hidx in build_preview_segments(st.plan.original, st.hunks, st.selected_index, mode=self._mode):
            self._preview.insert("end", seg, tag)
        self._preview.configure(state="disabled")

        # Hunk rows
        for child in self._list_inner.winfo_children():
            child.destroy()
        for idx, h in enumerate(st.hunks):
            selected = idx == st.selected_index
            row_bg = c.selected_bg if selected else c.surface
            row = tk.Frame(self._list_inner, bg=row_bg, padx=10, pady=6, cursor="hand2")
            row.pack(fill="x")

            before, after = hunk_parts(h)
            check_sym = "☑" if h.enabled else "☐"
            check_fg = c.good if h.enabled else c.warn

            top_line = tk.Frame(row, bg=row_bg)
            top_line.pack(fill="x")
            lbl_chk = tk.Label(top_line, text=check_sym, bg=row_bg, fg=check_fg, font=("Segoe UI", 11))
            lbl_chk.pack(side="left", padx=(0, 6))
            lbl_before = tk.Label(
                top_line,
                text=before,
                bg=row_bg,
                fg=c.bad if h.enabled else c.fg,
                font=("Segoe UI", 10, "overstrike" if h.enabled else "bold"),
            )
            lbl_before.pack(side="left")
            lbl_arrow = tk.Label(top_line, text=" → ", bg=row_bg, fg=c.dim, font=("Segoe UI", 10))
            lbl_arrow.pack(side="left")
            lbl_after = tk.Label(
                top_line,
                text=after,
                bg=row_bg,
                fg=c.good if h.enabled else c.warn,
                font=("Segoe UI", 10, "bold" if h.enabled else "normal"),
            )
            lbl_after.pack(side="left")

            badge_text = hunk_label(h) if h.enabled else t("hunk.off", label=hunk_label(h))
            lbl_badge = tk.Label(
                top_line,
                text=badge_text,
                bg=c.warn_bg if not h.enabled else c.button_bg,
                fg=c.warn if not h.enabled else c.dim,
                font=("Segoe UI", 8, "bold"),
                padx=6,
                pady=1,
            )
            lbl_badge.pack(side="right")

            lbl_exp = tk.Label(
                row,
                text=hunk_explanation(h),
                bg=row_bg,
                fg=c.dim,
                font=("Segoe UI", 9),
                anchor="w",
                justify="left",
            )
            lbl_exp.pack(fill="x", padx=(22, 0))

            for widget in (row, top_line, lbl_chk, lbl_before, lbl_arrow, lbl_after, lbl_badge, lbl_exp):
                widget.bind("<Button-1>", lambda _e, i=idx: self._click_hunk(i))
                widget.bind("<Double-Button-1>", lambda _e, i=idx: self._toggle_hunk(i))

            tk.Frame(self._list_inner, bg=c.border, height=1).pack(fill="x")

    def _add_banner(self, text: str) -> None:
        c = self._colors
        bar = tk.Frame(self._banners, bg=c.warn_bg, padx=10, pady=6)
        bar.pack(fill="x", pady=(0, 4))
        tk.Label(bar, text=text, bg=c.warn_bg, fg=c.warn, font=("Segoe UI", 9), wraplength=720, justify="left").pack(
            anchor="w"
        )

    def _show_toast(self, message: str) -> None:
        self._status_toast.configure(text=message)
        if self._status_clear_job:
            self._root.after_cancel(self._status_clear_job)
        self._status_clear_job = self._root.after(2500, lambda: self._status_toast.configure(text=""))

    # ---------------------------------------------------------------- clean & error

    def _build_clean_view(self, meta: str) -> None:
        self._view = "clean"
        self._clear_container()
        c = self._colors
        box = tk.Frame(self._container, bg=c.bg)
        box.place(relx=0.5, rely=0.45, anchor="center")
        tk.Label(box, text="✓", bg=c.bg, fg=c.good, font=("Segoe UI", 36, "bold")).pack()
        tk.Label(box, text=t("clean.title"), bg=c.bg, fg=c.fg, font=("Segoe UI", 16, "bold")).pack(pady=(4, 2))
        tk.Label(box, text=t("clean.body"), bg=c.bg, fg=c.dim, font=("Segoe UI", 11)).pack()
        tk.Label(box, text=meta, bg=c.bg, fg=c.dim, font=("Segoe UI", 9)).pack(pady=(6, 16))
        self._make_btn(box, f"{t('button.close')} (Enter)", self._cancel, primary=True).pack()

    def _build_error_view(self, exc: BaseException) -> None:
        self._view = "error"
        self._clear_container()
        c = self._colors
        info = error_text(exc)
        box = tk.Frame(self._container, bg=c.bg)
        box.place(relx=0.5, rely=0.45, anchor="center")
        tk.Label(box, text="!", bg=c.bg, fg=c.warn, font=("Segoe UI", 34, "bold")).pack()
        tk.Label(box, text=info.title, bg=c.bg, fg=c.fg, font=("Segoe UI", 15, "bold")).pack(pady=(4, 4))
        tk.Label(box, text=info.body, bg=c.bg, fg=c.dim, font=("Segoe UI", 10), wraplength=540, justify="center").pack()
        if info.show_detail and str(exc):
            tk.Label(
                box,
                text=str(exc),
                bg=c.surface,
                fg=c.fg,
                font=("Consolas", 9),
                padx=10,
                pady=6,
                wraplength=540,
            ).pack(pady=(10, 0))
        btns = tk.Frame(box, bg=c.bg)
        btns.pack(pady=(16, 0))
        self._make_btn(btns, f"{t('button.retry')} (r)", self._retry, primary=True).pack(side="left", padx=4)
        self._make_btn(btns, f"{t('button.close')} (Esc)", self._cancel).pack(side="left", padx=4)

    # ---------------------------------------------------------------- actions

    def _click_hunk(self, idx: int) -> None:
        if not self._state:
            return
        if self._state.selected_index == idx:
            self._state.toggle_index(idx)
        else:
            self._state.select_index(idx)
        self._render_review()

    def _toggle_hunk(self, idx: int) -> None:
        if not self._state:
            return
        self._state.select_index(idx)
        self._state.toggle_index(idx)
        self._render_review()

    def _set_mode(self, mode: str) -> None:
        self._mode = mode
        self._render_review()

    def _undo(self) -> None:
        if self._state and self._state.undo():
            self._render_review()

    def _enable_safe(self) -> None:
        if self._state and self._state.enable_all_safe():
            self._render_review()

    def _enable_rewrites(self) -> None:
        if self._state and self._state.enable_rewrites():
            self._render_review()

    def _ignore_selected(self) -> None:
        if not self._state or not self._state.hunks:
            return
        h = self._state.hunks[self._state.selected_index]
        try:
            added = add_to_dictionary(h.orig_text)
        except OSError:
            self._show_toast(t("dictionary.failed"))
            return
        if not added:
            self._show_toast(t("dictionary.no_word"))
            return
        self._state.ignore_word(self._state.selected_index)
        self._render_review()
        self._show_toast(t("dictionary.added"))

    def _start_inline_edit(self) -> None:
        if not self._state or not self._state.hunks or self._editing:
            return
        self._editing = True
        h = self._state.hunks[self._state.selected_index]
        self._edit_entry.delete(0, "end")
        self._edit_entry.insert(0, h.new_text)
        self._edit_bar.pack(fill="x", pady=(8, 0))
        self._edit_entry.focus_set()
        self._edit_entry.select_range(0, "end")

    def _commit_inline_edit(self) -> None:
        if not self._state or not self._editing:
            return
        new_text = self._edit_entry.get()
        self._editing = False
        self._edit_bar.pack_forget()
        self._state.edit_hunk(self._state.selected_index, new_text)
        self._render_review()
        self._root.focus_set()

    def _cancel_inline_edit(self) -> None:
        self._editing = False
        self._edit_bar.pack_forget()
        self._root.focus_set()

    def _retry(self) -> None:
        self._task.cancel()
        self._task = LoadTask(self._load).start()
        self._queued_accept = False
        self._build_loading_view()
        self._root.after(_POLL_MS, self._poll_task)

    def _rerun_preset(self, preset: str) -> None:
        if not self._make_loader:
            return
        self._current_preset = preset
        self._load = self._make_loader(preset)
        self._retry()

    def _accept(self) -> None:
        if self._state is None:
            return
        if time.monotonic() - self._review_shown_at < _ACCEPT_DELAY_S:
            return
        enabled, _, _ = self._state.counts()
        self._accepted_text = self._state.current_text() if enabled else None
        self._root.destroy()

    def _cancel(self) -> None:
        self._task.cancel()
        self._accepted_text = None
        self._root.destroy()

    def _on_key(self, event: tk.Event) -> None:
        if self._editing:
            return
        sym = event.keysym
        ch = event.char

        if sym == "Escape":
            self._cancel()
            return
        if self._view == "clean":
            if sym in ("Return", "KP_Enter", "space"):
                self._cancel()
            return
        if self._view == "error":
            if ch.lower() == "r":
                self._retry()
            return
        if self._view == "loading":
            if sym in ("Return", "KP_Enter"):
                self._queued_accept = not self._queued_accept
                self._queue_label.configure(
                    text=t("loading.queued") if self._queued_accept else f"Enter: {t('loading.queue_hint')}",
                    fg=self._colors.good if self._queued_accept else self._colors.dim,
                )
            return

        # Review view shortcuts
        assert self._state is not None
        if sym in ("Return", "KP_Enter"):
            self._accept()
        elif sym in ("Down", "j"):
            self._state.select_next()
            self._render_review()
        elif sym in ("Up", "k"):
            self._state.select_prev()
            self._render_review()
        elif sym == "Tab":
            self._state.select_held_back(1)
            self._render_review()
        elif sym == "ISO_Left_Tab":
            self._state.select_held_back(-1)
            self._render_review()
        elif sym == "space":
            self._state.toggle_current()
            self._render_review()
        elif ch == "a":
            self._enable_safe()
        elif ch == "A":
            self._enable_rewrites()
        elif ch == "u":
            self._undo()
        elif ch == "e":
            self._start_inline_edit()
        elif ch == "i":
            self._ignore_selected()
        elif ch == "v":
            idx = (PREVIEW_MODES.index(self._mode) + 1) % len(PREVIEW_MODES)
            self._set_mode(PREVIEW_MODES[idx])
        elif ch == "r":
            self._retry()
        elif ch in ("1", "2", "3") and self._make_loader:
            self._rerun_preset(_PRESETS[int(ch) - 1])

    def run(self) -> PopupResult:
        self._root.mainloop()
        return PopupResult(text=self._accepted_text, kept_focus=self._kept_focus)


def run_tk_popup(
    original: str,
    load: Loader,
    *,
    notice: str = "",
    copies: bool = False,
    task: LoadTask | None = None,
    make_loader: Callable[[str], Loader] | None = None,
    current_preset: str | None = None,
    ui_language: str = "auto",
    icon_path: str | None = None,
) -> PopupResult:
    """Open the Tkinter review popup and return the user's decision."""
    task = task or LoadTask(load).start()
    try:
        set_language(ui_language)
        popup = TkReviewPopup(
            original,
            load,
            task,
            notice=notice,
            copies=copies,
            make_loader=make_loader,
            current_preset=current_preset,
            icon_path=icon_path,
        )
        return popup.run()
    finally:
        task.cancel()


def run_setup_dialog(manager: LocalLLMManager, *, icon_path: str | None = None) -> bool:
    """First-run / Settings wizard for Windows. Returns True if configuration succeeded."""
    c = _palette()
    root = tk.Tk()
    root.title("proofread – Einrichtung / Setup")
    root.configure(bg=c.bg)
    root.resizable(False, False)
    if icon_path:
        try:
            root.iconbitmap(icon_path)
        except Exception:
            pass
    _center_window(root, 560, 470)

    style = ttk.Style(root)
    try:
        style.theme_use("clam")
    except Exception:
        pass
    style.configure(
        "Setup.Horizontal.TProgressbar",
        troughcolor=c.surface,
        background=c.accent,
        bordercolor=c.border,
    )

    body = tk.Frame(root, bg=c.bg, padx=20, pady=16)
    body.pack(fill="both", expand=True)

    tk.Label(body, text="proofread für Windows", bg=c.bg, fg=c.fg, font=("Segoe UI", 15, "bold")).pack(anchor="w")
    tk.Label(
        body,
        text="Lokale Schreibprüfung für jedes Textfeld. Tastenkürzel: Strg+Alt+P (Auswahl), Strg+Alt+Shift+P (Feld), Strg+Alt+Q (Schnell).",
        bg=c.bg,
        fg=c.dim,
        font=("Segoe UI", 9),
        wraplength=510,
        justify="left",
    ).pack(anchor="w", pady=(2, 12))

    # Language preset
    tk.Label(body, text="Sprache deiner Texte:", bg=c.bg, fg=c.fg, font=("Segoe UI", 10, "bold")).pack(anchor="w")
    preset_var = tk.StringVar(value="de-en")
    preset_row = tk.Frame(body, bg=c.bg)
    preset_row.pack(fill="x", pady=(4, 12))
    for val, lbl in (("de-en", "Deutsch + engl. Begriffe"), ("de", "Nur Deutsch"), ("en", "English")):
        tk.Radiobutton(
            preset_row,
            text=lbl,
            variable=preset_var,
            value=val,
            bg=c.bg,
            fg=c.fg,
            selectcolor=c.surface,
            activebackground=c.bg,
            activeforeground=c.fg,
            font=("Segoe UI", 9),
        ).pack(side="left", padx=(0, 12))

    # Backend choice
    tk.Label(body, text="Sprachmodell:", bg=c.bg, fg=c.fg, font=("Segoe UI", 10, "bold")).pack(anchor="w")
    mode_var = tk.StringVar(value="local")
    for val, lbl in (
        ("local", "Lokal: Gemma 4 E2B automatisch laden (~2,6 GB, 100 % offline)"),
        ("ollama", "Ollama (http://127.0.0.1:11434/v1 · Modell: gemma4:e2b)"),
        ("custom", "Eigener OpenAI-kompatibler Server (LM Studio, Remote …)"),
    ):
        tk.Radiobutton(
            body,
            text=lbl,
            variable=mode_var,
            value=val,
            bg=c.bg,
            fg=c.fg,
            selectcolor=c.surface,
            activebackground=c.bg,
            activeforeground=c.fg,
            font=("Segoe UI", 9),
        ).pack(anchor="w", pady=2)

    # Custom endpoint fields
    custom_box = tk.Frame(body, bg=c.surface, padx=10, pady=8, highlightbackground=c.border, highlightthickness=1)
    custom_box.pack(fill="x", pady=(6, 10))
    url_var = tk.StringVar(value="http://127.0.0.1:1234/v1")
    model_var = tk.StringVar(value="google/gemma-4-e2b")
    key_var = tk.StringVar(value="")

    for row_idx, (lbl, var, secret) in enumerate(
        (("Server-URL:", url_var, False), ("Modellname:", model_var, False), ("API-Key (optional):", key_var, True))
    ):
        tk.Label(custom_box, text=lbl, bg=c.surface, fg=c.dim, font=("Segoe UI", 9)).grid(
            row=row_idx, column=0, sticky="w", pady=2
        )
        tk.Entry(
            custom_box,
            textvariable=var,
            show="*" if secret else "",
            bg=c.bg,
            fg=c.fg,
            insertbackground=c.fg,
            relief="solid",
            bd=1,
            width=42,
        ).grid(row=row_idx, column=1, sticky="ew", padx=(8, 0), pady=2)
    custom_box.columnconfigure(1, weight=1)

    # Progress & status
    status_lbl = tk.Label(body, text="", bg=c.bg, fg=c.dim, font=("Segoe UI", 9), wraplength=510, justify="left")
    status_lbl.pack(anchor="w", pady=(4, 2))
    bar = ttk.Progressbar(body, mode="determinate", maximum=100.0, style="Setup.Horizontal.TProgressbar")
    bar.pack(fill="x", pady=(0, 12))

    result_ok = False
    cancel_ev = threading.Event()
    busy = False

    def finish_ok() -> None:
        nonlocal result_ok
        result_ok = True
        root.destroy()

    def on_cancel() -> None:
        cancel_ev.set()
        root.destroy()

    def on_start() -> None:
        nonlocal busy
        if busy:
            return
        mode = mode_var.get()
        preset = preset_var.get()
        if mode == "ollama":
            write_windows_config(
                endpoints=[
                    {
                        "name": "ollama",
                        "base_url": "http://127.0.0.1:11434/v1",
                        "model": "gemma4:e2b",
                    }
                ],
                prompt_preset=preset,
            )
            finish_ok()
            return
        if mode == "custom":
            url = url_var.get().strip()
            model = model_var.get().strip() or "proofread"
            if not url.startswith(("http://", "https://")):
                status_lbl.configure(text="Bitte eine gültige http:// oder https:// URL eingeben.", fg=c.warn)
                return
            ep: dict[str, object] = {"name": "custom", "base_url": url, "model": model}
            if key_var.get().strip():
                ep["api_key"] = key_var.get().strip()
            write_windows_config(endpoints=[ep], prompt_preset=preset)
            finish_ok()
            return

        # Local Gemma 4 E2B download
        busy = True
        start_btn.configure(state="disabled")
        status_lbl.configure(text="Starte Download …", fg=c.fg)

        def on_prog(p: DownloadProgress) -> None:
            def _ui() -> None:
                if p.total > 0:
                    mb_done = p.downloaded / (1024 * 1024)
                    mb_tot = p.total / (1024 * 1024)
                    status_lbl.configure(text=f"{p.message} ({mb_done:.0f} / {mb_tot:.0f} MB)")
                    bar["value"] = (p.fraction or 0.0) * 100.0
                else:
                    status_lbl.configure(text=p.message)

            root.after(0, _ui)

        def worker() -> None:
            try:
                manager.download_all(on_progress=on_prog, cancel=cancel_ev)
                write_windows_config(endpoints=[manager.endpoint_dict()], prompt_preset=preset)
                root.after(0, finish_ok)
            except InterruptedError:
                pass
            except Exception as exc:
                err_msg = str(exc)

                def _fail() -> None:
                    nonlocal busy
                    busy = False
                    start_btn.configure(state="normal")
                    status_lbl.configure(text=f"Fehler: {err_msg}", fg=c.bad)

                root.after(0, _fail)

        threading.Thread(target=worker, daemon=True).start()

    btn_row = tk.Frame(body, bg=c.bg)
    btn_row.pack(fill="x")
    start_btn = tk.Button(
        btn_row,
        text="Einrichten & Starten",
        command=on_start,
        bg=c.accent,
        fg=c.accent_fg,
        relief="flat",
        padx=14,
        pady=7,
        font=("Segoe UI", 10, "bold"),
        cursor="hand2",
    )
    start_btn.pack(side="right")
    tk.Button(
        btn_row,
        text="Abbrechen",
        command=on_cancel,
        bg=c.button_bg,
        fg=c.fg,
        relief="flat",
        padx=14,
        pady=7,
        font=("Segoe UI", 10),
        cursor="hand2",
    ).pack(side="right", padx=(0, 8))

    root.protocol("WM_DELETE_WINDOW", on_cancel)
    root.mainloop()
    return result_ok
