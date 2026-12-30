"""The GTK4 window: opens at once, shows progress, then lets the user review each change."""

from __future__ import annotations

import os
import time
from typing import Callable

import gi

# Cairo starts without setting up a GPU context, and leaves the GPU to the
# language model. Set GSK_RENDERER to override it.
os.environ.setdefault("GSK_RENDERER", "cairo")
gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, Gio, GLib, Gtk, Pango  # type: ignore  # noqa: E402

if (Gtk.get_major_version(), Gtk.get_minor_version()) < (4, 12):
    raise ImportError(f"GTK 4.12 oder neuer wird gebraucht, hier ist {Gtk.get_major_version()}.{Gtk.get_minor_version()}")

from .client import Progress  # noqa: E402
from .config import EndpointConfig  # noqa: E402
from .diff_guard import ProofreadPlan, format_material  # noqa: E402
from .i18n import t  # noqa: E402
from .messages import error_text, hunk_explanation, hunk_label, warning_text  # noqa: E402
from .popup import (  # noqa: E402
    APP_ID,
    PREVIEW_MODES,
    PopupResult,
    PopupState,
    add_to_dictionary,
    build_preview_segments,
    build_stream_segments,
    can_apply_unseen,
    endpoint_labels,
    format_apply,
    format_count,
    format_held_back,
    format_progress,
    hunk_parts,
    selected_preview_offset,
    used_endpoint,
)
from .prompts import AUTO, detect_language  # noqa: E402
from .review import Checked, Loader, LoadTask  # noqa: E402
from .theme import DARK, LIGHT, Palette, css, is_dark  # noqa: E402

_POLL_MS = 30
# A result must be visible this long before Enter or a click can accept it.
_ACCEPT_DELAY_S = 0.3
# How often the text that the model is writing is drawn again.
_STREAM_INTERVAL_S = 0.1
_STATUS_MS = 2500
_ENTER_KEYS = (Gdk.KEY_Return, Gdk.KEY_KP_Enter, Gdk.KEY_ISO_Enter)
_TAB_KEYS = (Gdk.KEY_Tab, Gdk.KEY_ISO_Left_Tab)
_PRESET_KEYS = {
    Gdk.KEY_1: "de-en", Gdk.KEY_KP_1: "de-en",
    Gdk.KEY_2: "de", Gdk.KEY_KP_2: "de",
    Gdk.KEY_3: "en", Gdk.KEY_KP_3: "en",
}  # fmt: skip
_PRESETS = ("de-en", "de", "en")


def _label(text: str = "", *classes: str, **props: object) -> Gtk.Label:
    label = Gtk.Label(label=text, **props)
    for name in classes:
        label.add_css_class(name)
    return label


def _button(text: str, key: str, on_click: object, *classes: str) -> Gtk.Button:
    """A button that also shows its shortcut."""
    box = Gtk.Box(spacing=8, halign=Gtk.Align.CENTER)
    box.append(_label(text))
    box.append(_label(key, "proofread-key", valign=Gtk.Align.CENTER))
    button = Gtk.Button(child=box, focusable=False)
    for name in classes:
        button.add_css_class(name)
    button.connect("clicked", lambda _button: on_click())
    return button


def _hint(*keys: str, text: str) -> Gtk.Box:
    box = Gtk.Box(spacing=5, valign=Gtk.Align.CENTER)
    for key in keys:
        box.append(_label(key, "proofread-key", valign=Gtk.Align.CENTER))
    box.append(_label(text, "proofread-dim"))
    return box


def _set_button_text(button: Gtk.Button, text: str) -> None:
    button.get_child().get_first_child().set_text(text)


# One provider for each display. Another one for every window would pile up, and all of
# them would be asked for every widget.
_styles: dict[Gdk.Display, tuple[Gtk.CssProvider, Palette]] = {}


# As low as the title next to it, or the window would have to be higher.
_ENDPOINT_CSS = ".proofread-endpoint > button { padding: 0 8px; min-height: 20px; font-size: 12px; }"


def _style_display(display: Gdk.Display, palette: Palette) -> None:
    provider, shown = _styles.get(display, (None, None))
    if provider is None:
        provider = Gtk.CssProvider()
        Gtk.StyleContext.add_provider_for_display(display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
    if shown != palette:
        provider.load_from_string(css(palette) + _ENDPOINT_CSS)
        _styles[display] = (provider, palette)


class ProofreadPopup:
    """One popup window. `view` is loading, review, clean or error."""

    def __init__(
        self,
        app: Gtk.Application,
        original: str,
        load: Loader,
        task: LoadTask | None,
        *,
        notice: str = "",
        copies: bool = False,
        make_loader: Callable[[str], Loader] | None = None,
        current_preset: str | None = None,
        add_format: Callable[[Checked], Loader] | None = None,
    ) -> None:
        self.original = original.replace("\r\n", "\n")
        self.result: str | None = None
        self.view = "loading"
        self.state: PopupState | None = None
        self.kept_focus = False
        # "auto" has no button of its own: the one of the language it found is pressed.
        self.preset = detect_language(original) if current_preset == AUTO else current_preset
        # The servers to choose from. With a single one there is nothing to show.
        endpoints = getattr(make_loader, "endpoints", ())
        self._endpoints: tuple[EndpointConfig, ...] = endpoints if len(endpoints) > 1 else ()
        self.endpoint = 0  # the one on screen: chosen, or the one that answered
        self._chosen: EndpointConfig | None = None  # None: the first one that is up
        self.apply_when_ready = False  # Enter was pressed before there was a result
        self._load = load
        self._task = task
        self._make_loader = make_loader
        # Short texts have no use for paragraphs, so the button isn't even there.
        self._add_format = add_format if format_material(self.original) else None
        self._checked: Checked | None = None
        self._notice = notice
        self._copies = copies
        self._was_active = False
        self._mode = 0
        self._closed = False
        self._accept_from = 0.0
        self._enter_held = False
        self._escape_held = False
        self._syncing = False
        self._plan: ProofreadPlan | None = None
        self._streamed = ""
        self._streamed_at = 0.0
        self._entry: Gtk.Entry | None = None  # only while a change is edited
        self._edited_index = 0
        self._status_timer = 0
        self._shown_plan: object = None
        self._rows: list[tuple[Gtk.ListBoxRow, Gtk.CheckButton, Gtk.Label, Gtk.Label]] = []
        self._row_words: list[tuple[Gtk.Label, Gtk.Label]] = []  # (before, after)
        self._ranges: list[tuple[int, int, int]] = []

        self.window = Gtk.ApplicationWindow(application=app, title=t("app.title"))
        self.window.set_default_size(780, 540)
        self.window.connect("close-request", self._on_close_request)
        self._apply_theme()
        self._build()

        keys = Gtk.EventControllerKey.new()
        keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", lambda _c, keyval, _code, mods: self.handle_key(keyval, mods))
        keys.connect("key-released", lambda _c, keyval, _code, _mods: self.handle_key_release(keyval))
        self.window.add_controller(keys)
        self.window.connect("notify::is-active", self._on_active_changed)

        self._show("loading")
        self.show_loading(Progress("asking"), 0.0)
        if task is not None:
            GLib.timeout_add(_POLL_MS, self._poll, task)

    # ----- layout -----

    def _apply_theme(self) -> None:
        colour = self.window.get_color()
        self._palette = DARK if is_dark(colour.red, colour.green, colour.blue) else LIGHT
        _style_display(self.window.get_display(), self._palette)

    def _build(self) -> None:
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        root.add_css_class("proofread-root")
        self.window.set_child(root)

        header = Gtk.Box(spacing=10)
        header.append(_label(t("app.title"), "proofread-title"))
        self._pill = _label("", "proofread-pill", valign=Gtk.Align.CENTER)
        header.append(self._pill)
        self._meta = _label("", "proofread-dim", hexpand=True, halign=Gtk.Align.END)
        header.append(self._meta)
        self._endpoint_menu: Gtk.DropDown | None = None
        if self._endpoints:
            header.append(self._build_endpoint_menu())
        root.append(header)

        self._banner = _label("", "proofread-banner", xalign=0.0, wrap=True)
        root.append(self._banner)

        self._stack = Gtk.Stack(vexpand=True)
        self._stack.add_named(self._build_loading(), "loading")
        self._stack.add_named(self._build_review(), "review")
        self._stack.add_named(self._build_clean(), "clean")
        self._stack.add_named(self._build_error(), "error")
        root.append(self._stack)
        root.append(self._build_footer())

    def _build_endpoint_menu(self) -> Gtk.Widget:
        menu = self._endpoint_menu = Gtk.DropDown.new_from_strings(endpoint_labels(self._endpoints))
        # The open list shows whole names. The button gives way, so the header fits the window.
        menu.set_list_factory(menu.get_factory())
        short = Gtk.SignalListItemFactory()
        short.connect("setup", lambda _f, item: item.set_child(_label(xalign=0.0, ellipsize=Pango.EllipsizeMode.END)))
        short.connect("bind", lambda _f, item: item.get_child().set_text(item.get_item().get_string()))
        menu.set_factory(short)
        menu.set_focusable(False)
        menu.set_tooltip_text(t("endpoint.tooltip"))
        menu.connect("notify::selected", lambda menu, _property: self.switch_endpoint(menu.get_selected()))
        menu.add_css_class("proofread-endpoint")
        box = Gtk.Box(spacing=6, valign=Gtk.Align.CENTER)
        box.append(menu)
        box.append(_label("m", "proofread-key", valign=Gtk.Align.CENTER))
        return box

    def _endpoint_menu_open(self) -> bool:
        return self._endpoint_menu is not None and self._endpoint_menu.get_first_child().get_active()

    def _framed(self, child: Gtk.Widget, min_height: int) -> Gtk.ScrolledWindow:
        scroll = Gtk.ScrolledWindow(child=child, vexpand=True, min_content_height=min_height)
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.add_css_class("proofread-frame")
        return scroll

    def _text_view(self) -> Gtk.TextView:
        view = Gtk.TextView(editable=False, cursor_visible=False, focusable=False)
        view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        view.set_pixels_inside_wrap(3)
        for side in ("top", "bottom", "left", "right"):
            getattr(view, f"set_{side}_margin")(12)
        view.add_css_class("proofread-preview")
        return view

    def _build_loading(self) -> Gtk.Widget:
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self._status = _label("", "proofread-status", xalign=0.0)
        self._bar = Gtk.ProgressBar()
        self._waiting = self._text_view()
        buffer = self._waiting.get_buffer()
        faded = self.window.get_color()
        faded.alpha *= 0.5
        buffer.create_tag("ins", background=self._palette.good_bg)
        buffer.create_tag("pending", foreground_rgba=faded)
        self._written_mark = buffer.create_mark("written", buffer.get_start_iter(), True)
        self._show_stream("")
        page.append(self._status)
        page.append(self._bar)
        page.append(self._framed(self._waiting, 90))
        return page

    def _build_review(self) -> Gtk.Widget:
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)

        bar = Gtk.Box(spacing=8)
        self._preview_heading = _label("", "proofread-heading", xalign=0.0, hexpand=True)
        bar.append(self._preview_heading)
        modes = Gtk.Box()
        modes.add_css_class("linked")
        self._mode_buttons = []
        for index, mode in enumerate(PREVIEW_MODES):
            button = Gtk.ToggleButton(label=t(f"mode.{mode}"), focusable=False)
            if self._mode_buttons:
                button.set_group(self._mode_buttons[0])
            button.connect("toggled", self._on_mode_toggled, index)
            self._mode_buttons.append(button)
            modes.append(button)
        bar.append(_label("v", "proofread-key", valign=Gtk.Align.CENTER))
        bar.append(modes)
        page.append(bar)

        self._preview = self._text_view()
        buffer = self._preview.get_buffer()
        p = self._palette
        bold = {"weight": Pango.Weight.BOLD, "underline": Pango.Underline.SINGLE}
        for name, props in {
            "ins": {"background": p.good_bg},
            "typo": {"background": p.good_bg},
            "added": {"background": p.good_bg, "weight": Pango.Weight.BOLD},
            "ins_active": {"background": p.selected_bg, **bold},
            "added_active": {"background": p.selected_bg, **bold},
            "del": {"foreground": p.bad, "strikethrough": True},
            "del_active": {"foreground": p.bad, "background": p.bad_bg, "strikethrough": True},
            "disabled": {"background": p.warn_bg},
            "disabled_active": {"background": p.selected_bg, **bold},
            "rewrite_active": {"background": p.selected_bg, **bold},
        }.items():
            buffer.create_tag(name, **props)
        self._selection_mark = buffer.create_mark("selection", buffer.get_start_iter(), True)
        click = Gtk.GestureClick.new()
        click.connect("released", self._on_preview_clicked)
        self._preview.add_controller(click)
        page.append(self._framed(self._preview, 90))

        bar = Gtk.Box(spacing=12)
        bar.append(_label(t("review.changes"), "proofread-heading"))
        bar.append(_hint("j", "k", text=t("hint.select")))
        bar.append(_hint(t("key.space"), text=t("hint.toggle")))
        bar.append(Gtk.Box(hexpand=True))
        self._undo_button = _button(t("button.undo"), "u", self.undo, "flat")
        self._all_button = _button(t("button.safe"), "a", self.enable_safe, "flat")
        self._all_button.set_tooltip_text(t("button.safe.tooltip"))
        bar.append(self._undo_button)
        bar.append(self._all_button)
        page.append(bar)

        self._list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE)
        self._list.add_css_class("proofread-list")
        self._list.connect("row-selected", self._on_row_selected)
        page.append(self._framed(self._list, 90))

        # Only there while something is held back.
        self._held_back = Gtk.Box(spacing=12)
        self._held_back.add_css_class("proofread-held-back")
        self._held_back_text = _label("", xalign=0.0, hexpand=True, ellipsize=Pango.EllipsizeMode.END)
        self._held_back.append(self._held_back_text)
        self._rewrites_button = _button("", "Shift+A", self.enable_rewrites)
        self._rewrites_button.set_tooltip_text(t("button.rewrites.tooltip"))
        self._held_back.append(self._rewrites_button)
        page.append(self._held_back)

        keys = Gtk.Box(spacing=12)
        keys.append(_hint("Tab", text=t("hint.held_back")))
        keys.append(_hint("e", text=t("hint.edit")))
        keys.append(_hint("i", text=t("hint.ignore")))
        keys.append(_hint("r", text=t("hint.rerun")))
        if self._add_format is not None:
            keys.append(_hint("f", text=t("hint.format")))
        self._key_status = _label(
            "", "proofread-dim", hexpand=True, halign=Gtk.Align.END, ellipsize=Pango.EllipsizeMode.END
        )
        keys.append(self._key_status)
        page.append(keys)
        return page

    def _build_message(self, symbol: str, css_class: str) -> tuple[Gtk.Box, Gtk.Label, Gtk.Label]:
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, valign=Gtk.Align.CENTER)
        page.append(_label(symbol, css_class))
        title = _label("", "proofread-big", wrap=True, justify=Gtk.Justification.CENTER)
        body = _label("", "proofread-status", wrap=True, justify=Gtk.Justification.CENTER, max_width_chars=60)
        page.append(title)
        page.append(body)
        return page, title, body

    def _build_clean(self) -> Gtk.Widget:
        page, self._clean_title, self._clean_body = self._build_message("✓", "proofread-tick")
        return page

    def _build_error(self) -> Gtk.Widget:
        page, self._error_title, self._error_body = self._build_message("!", "proofread-cross")
        self._error_command = _label("", "proofread-command", selectable=True, halign=Gtk.Align.CENTER)
        self._error_command.set_focusable(False)
        self._error_detail = _label(
            "", "proofread-dim", wrap=True, justify=Gtk.Justification.CENTER, max_width_chars=80
        )
        page.append(self._error_command)
        page.append(self._error_detail)
        return page

    def _build_footer(self) -> Gtk.Widget:
        footer = Gtk.Box(spacing=8)
        self._preset_buttons: dict[str, Gtk.ToggleButton] = {}
        if self._make_loader is not None:
            presets = Gtk.Box()
            presets.add_css_class("linked")
            for number, preset in enumerate(_PRESETS, 1):
                text = Gtk.Box(spacing=6)
                text.append(_label(t(f"preset.{preset}")))
                text.append(_label(str(number), "proofread-key", valign=Gtk.Align.CENTER))
                button = Gtk.ToggleButton(child=text, focusable=False, active=preset == self.preset)
                button.set_tooltip_text(t(f"preset.{preset}.tooltip"))
                button.connect("clicked", lambda _button, name: self.switch_preset(name), preset)
                self._preset_buttons[preset] = button
                presets.append(button)
            footer.append(presets)
        self._format_button = _button("¶", "f", self.format)  # a word would make the window wider
        self._format_button.set_tooltip_text(t("button.format.tooltip"))
        footer.append(self._format_button)
        footer.append(Gtk.Box(hexpand=True))
        # While loading: what Enter would do, or that it was pressed already.
        self._queue_hint = _hint("Enter", text=t("loading.queue_hint"))
        self._queued_badge = _label(t("loading.queued"), "proofread-pill", valign=Gtk.Align.CENTER)
        footer.append(self._queue_hint)
        footer.append(self._queued_badge)
        self._cancel_button = _button(t("button.cancel"), "Esc", self.cancel)
        self._main_button = _button("", "Enter", self.confirm, "suggested-action")
        for button in (self._cancel_button, self._main_button):
            footer.append(button)
        return footer

    # ----- what is on screen -----

    def _show(self, view: str) -> None:
        self.view = view
        self._accept_from = time.monotonic() + _ACCEPT_DELAY_S
        self._stack.set_visible_child_name(view)
        self._pill.set_visible(view == "review")
        self._main_button.set_visible(view != "loading")
        self._format_button.set_visible(self._can_format())
        _set_button_text(self._cancel_button, t("button.close" if view in ("clean", "error") else "button.cancel"))
        self._cancel_button.set_visible(view != "clean")
        self._show_status("")
        self._update_queued()
        self._update_banner()

    def _update_queued(self) -> None:
        """Show whether Enter was pressed early: a badge, or the button if it is there."""
        loading = self.view == "loading"
        self._queued_badge.set_visible(loading and self.apply_when_ready)
        self._queue_hint.set_visible(loading and not self.apply_when_ready)
        if self.apply_when_ready:
            text = t("loading.queued")
        elif self.view == "review" and self.state is not None:
            text = format_apply(self.state.counts()[0], copies=self._copies)
        else:
            text = t("button.retry" if self.view == "error" else "button.close")
        _set_button_text(self._main_button, text)

    def _show_status(self, text: str) -> None:
        """A short message next to the shortcuts that goes away by itself."""
        if self._status_timer:
            GLib.source_remove(self._status_timer)
            self._status_timer = 0
        self._key_status.set_text(text)
        if text:
            self._status_timer = GLib.timeout_add(_STATUS_MS, self._clear_status)

    def _clear_status(self) -> bool:
        self._status_timer = 0
        self._key_status.set_text("")
        return False

    def _update_banner(self) -> None:
        warning = warning_text(self._plan.warning) if self._plan and self.view in ("review", "clean") else ""
        notice = self._notice if self.view in ("loading", "review") else ""
        text = "\n".join(part for part in (warning, notice) if part)
        self._banner.set_text(text)
        self._banner.set_visible(bool(text))

    def show_loading(self, progress: Progress, elapsed: float) -> None:
        if self.view != "loading":
            self._show("loading")
        label, position = format_progress(progress, elapsed)
        self._status.set_text(label)
        if position is None:
            self._bar.pulse()
        else:
            self._bar.set_fraction(position)
        written = getattr(progress, "text", "") or ""
        now = time.monotonic()
        if written != self._streamed and now - self._streamed_at >= _STREAM_INTERVAL_S:
            self._streamed_at = now
            self._show_stream(written)

    def _show_stream(self, written: str) -> None:
        """Draw what the model has written so far, and the rest of the original faded."""
        self._streamed = written
        buffer = self._waiting.get_buffer()
        buffer.set_text("")
        for text, tag in build_stream_segments(self.original, written):
            end = buffer.get_end_iter()
            if tag == "pending":
                buffer.move_mark(self._written_mark, end)
            if tag == "plain":
                buffer.insert(end, text)
            else:
                buffer.insert_with_tags_by_name(end, text, tag)
        if written:
            self._waiting.scroll_mark_onscreen(self._written_mark)

    def show_checked(self, checked: Checked) -> None:
        self._checked = checked
        plan = self._plan = checked.plan
        if self._endpoint_menu is not None and self._chosen is None and checked.completion is not None:
            used = used_endpoint(self._endpoints, checked.completion)
            if used is not None:
                self.endpoint = used  # first, so that this isn't taken for a choice of the user
                self._endpoint_menu.set_selected(used)
        self.state = PopupState(plan=plan, meta_label=checked.meta) if plan.has_changes or plan.suspicious else None
        self.apply_when_ready = self.apply_when_ready and can_apply_unseen(plan)
        if self.state is None:
            self._meta.set_text(checked.meta)
            kind = "clean.format" if checked.format_only else "clean"
            self._clean_title.set_text(t(f"{kind}.title"))
            self._clean_body.set_text(t(f"{kind}.body"))
            # Stays open until a key or click: if it closed by itself, an Enter meant
            # for it could send a message or run a command in the window below.
            self._show("clean")
        else:
            self.state.select_first_held_back()
            self._show("review")
            self.refresh()
        if self.apply_when_ready:
            self._accept_from = 0.0  # decided already, so there is nothing to wait for
            self._settle_queued()

    def show_error(self, exc: BaseException) -> None:
        self.apply_when_ready = False
        text = error_text(exc)
        self._error_title.set_text(text.title)
        self._error_body.set_text(text.body)
        self._error_command.set_text(text.command)
        self._error_command.set_visible(bool(text.command))
        self._error_detail.set_text(str(exc).split(": ", 1)[-1])  # without the endpoint name
        self._error_detail.set_visible(text.show_detail)
        self._show("error")

    def refresh(self) -> None:
        """Redraw the review from the state."""
        state = self.state
        if state is None:
            return
        if self._shown_plan is not state.plan:
            self._rebuild_rows()
            self._shown_plan = state.plan

        enabled, total, _blocked = state.counts()
        self._pill.set_text(format_count(enabled, total) if total else t("review.no_changes"))
        if enabled:
            self._pill.remove_css_class("is-off")
        else:
            self._pill.add_css_class("is-off")
        self._meta.set_text(state.meta_label)
        self._update_queued()
        self._undo_button.set_sensitive(bool(state.undo_stack))
        held_back = state.held_back
        self._held_back.set_visible(bool(held_back))
        if held_back:
            text, button = format_held_back(held_back)
            self._held_back_text.set_text(text)
            _set_button_text(self._rewrites_button, button)
        self._update_banner()

        comparing = PREVIEW_MODES[self._mode] == "diff"
        self._preview_heading.set_text(t("review.comparison" if comparing else "review.result"))
        self._syncing = True
        self._mode_buttons[self._mode].set_active(True)
        for index, (row, check, badge, explanation) in enumerate(self._rows):
            hunk = state.hunks[index]
            check.set_active(hunk.enabled)
            label = hunk_label(hunk)
            badge.set_text(label if hunk.enabled else t("hunk.off", label=label))
            for word, text in zip(self._row_words[index], hunk_parts(hunk)):
                word.set_text(text)
            if hunk.enabled:
                row.remove_css_class("is-off")
            else:
                row.add_css_class("is-off")
            explanation.set_visible(index == state.selected_index)
        if self._rows:
            row = self._rows[state.selected_index][0]
            self._list.select_row(row)
            if not self._endpoint_menu_open():
                row.grab_focus()
        self._syncing = False
        self._refresh_preview()

    def _refresh_preview(self) -> None:
        state = self.state
        buffer = self._preview.get_buffer()
        buffer.set_text("")
        self._ranges = []
        target: int | None = None
        for text, tag, index in build_preview_segments(
            state.plan.original, state.hunks, state.selected_index, mode=PREVIEW_MODES[self._mode]
        ):
            end = buffer.get_end_iter()
            start = end.get_offset()
            if tag == "plain":
                buffer.insert(end, text)
            else:
                buffer.insert_with_tags_by_name(end, text, tag)
            if index is not None:
                self._ranges.append((start, start + len(text), index))
                if index == state.selected_index and target is None:
                    target = start
        if target is None:
            target = selected_preview_offset(state.plan.original, state.hunks, state.selected_index)
        buffer.move_mark(self._selection_mark, buffer.get_iter_at_offset(target))
        self._preview.scroll_mark_onscreen(self._selection_mark)

    def _rebuild_rows(self) -> None:
        self._list.remove_all()
        self._rows = []
        self._row_words = []
        for index, hunk in enumerate(self.state.hunks):
            check = Gtk.CheckButton(focusable=False, valign=Gtk.Align.CENTER)
            check.connect("toggled", self._on_check_toggled, index)
            line = Gtk.Box(spacing=8)
            before = _label("", "hunk-before", ellipsize=Pango.EllipsizeMode.END)
            after = _label("", "hunk-after", ellipsize=Pango.EllipsizeMode.END)
            for part in (before, _label("→", "hunk-arrow"), after):
                line.append(part)
            badge = _label("", "hunk-badge", hexpand=True, halign=Gtk.Align.END, valign=Gtk.Align.CENTER)
            line.append(badge)
            explanation = _label(hunk_explanation(hunk), "hunk-explanation", xalign=0.0, wrap=True)
            texts = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3, hexpand=True)
            texts.append(line)
            texts.append(explanation)
            content = Gtk.Box(spacing=12)
            content.append(check)
            content.append(texts)
            row = Gtk.ListBoxRow(child=content)
            double = Gtk.GestureClick.new()
            double.connect("released", self._on_row_clicked, index)
            row.add_controller(double)
            self._list.append(row)
            self._rows.append((row, check, badge, explanation))
            self._row_words.append((before, after))

    # ----- background work -----

    def _poll(self, task: LoadTask) -> bool:
        if self._closed or task is not self._task:  # closed, or replaced by a newer one
            return False
        if not task.done:
            self.show_loading(task.progress, task.elapsed)
            return True
        self._task = None
        if task.error is None:
            self.show_checked(task.result)
        else:
            self.show_error(task.error)
        return False

    def rerun(self) -> None:
        """Ask again. An answer that isn't there yet is dropped."""
        self._start(self._load)

    def _can_format(self) -> bool:
        return self._add_format is not None and self.view in ("review", "clean")

    def format(self) -> None:
        """Split the text into paragraphs, and keep the changes as they are switched now."""
        if self._can_format() and self._checked is not None:
            self._commit_edit()
            if self._chosen is not None:
                self._start(self._make_loader.add_format(self._checked, self._chosen))
            else:
                self._start(self._add_format(self._checked))

    def _start(self, load: Loader) -> None:
        if self._task is not None:
            self._task.cancel()
        self._discard_edit()
        self.apply_when_ready = False
        self.state = self._plan = None
        self._meta.set_text("")
        self._show_stream("")
        self.show_loading(Progress("asking"), 0.0)
        self._update_queued()
        self._task = LoadTask(load).start()
        GLib.timeout_add(_POLL_MS, self._poll, self._task)

    def switch_preset(self, preset: str) -> None:
        """Check again as another language. The preset in use needs no second check."""
        if self._make_loader is not None and preset != self.preset:
            self.preset = preset
            # Any function of the preset will do, as long as there are no servers to choose from.
            self._load = self._make_loader(preset, self._chosen) if self._chosen else self._make_loader(preset)
            self.rerun()
        for name, button in self._preset_buttons.items():
            button.set_active(name == self.preset)

    def switch_endpoint(self, index: int) -> None:
        """Check again with only this server. The one that is shown needs no second check."""
        if index == self.endpoint or not 0 <= index < len(self._endpoints):
            return
        self.endpoint = index
        self._chosen = self._endpoints[index]
        self._endpoint_menu.set_selected(index)
        self._load = self._make_loader(self.preset, self._chosen)
        self.rerun()

    # ----- actions -----

    def _close(self, result: str | None) -> None:
        if self._closed:
            return
        self.result = None if result == self.original else result
        self.window.close()

    def _on_close_request(self, _window: Gtk.Window) -> bool:
        self._closed = True
        self._show_status("")
        if self._task is not None:
            self._task.cancel()
        return False

    def cancel(self) -> None:
        self._close(None)

    def confirm(self) -> None:
        """The highlighted button: apply, retry or close.

        Ignored right after the view changed: the user was still aiming at what was
        there before, for example "Abbrechen", which sat where "übernehmen" is now.
        """
        if time.monotonic() < self._accept_from:
            return
        if self.view == "error":
            self.rerun()
        elif self.view != "loading":
            self._accept()

    def _accept(self) -> None:
        self._commit_edit()
        self._close(self.state.current_text() if self.state is not None else None)

    def _toggle_queued(self) -> None:
        """Enter came too early: apply as soon as that is possible, or take that back."""
        self.apply_when_ready = not self.apply_when_ready
        self._update_queued()
        if self.apply_when_ready and self.view != "loading":
            wait = max(0.0, self._accept_from - time.monotonic())
            GLib.timeout_add(int(wait * 1000) + 1, self._settle_queued)

    def _settle_queued(self) -> bool:
        """Do what an early Enter asked for, once the result was visible long enough."""
        if self._closed or not self.apply_when_ready or self.view == "loading":
            return False
        if time.monotonic() < self._accept_from:
            return True
        if not can_apply_unseen(self._plan):
            self.apply_when_ready = False
            self._update_queued()
        elif not self._enter_held:  # else the key release comes back here
            self._accept()
        return False

    def edit(self) -> None:
        """Let the user type their own wording for the selected change."""
        state = self.state
        if state is None or not state.hunks or self._entry is not None:
            return
        index = self._edited_index = state.selected_index
        after = self._row_words[index][1]
        self._entry = Gtk.Entry(text=state.hunks[index].new_text, hexpand=True)
        after.get_parent().insert_child_after(self._entry, after)
        after.set_visible(False)
        self._entry.grab_focus_without_selecting()
        self._entry.set_position(-1)

    def _discard_edit(self) -> str | None:
        """Close the entry and return what was in it."""
        entry, self._entry = self._entry, None
        if entry is None:
            return None
        text = entry.get_text()
        self._rows[self._edited_index][0].grab_focus()
        entry.get_parent().remove(entry)
        self._row_words[self._edited_index][1].set_visible(True)
        return text

    def _commit_edit(self) -> None:
        text = self._discard_edit()
        if text is not None:
            self.state.edit_hunk(self._edited_index, text)
            self.refresh()

    def ignore_word(self) -> None:
        """Put the selected word in the personal dictionary and leave it as it is."""
        state = self.state
        if state is None or not state.hunks:
            return
        try:
            added = add_to_dictionary(state.hunks[state.selected_index].orig_text)
        except OSError:
            self._show_status(t("dictionary.failed"))
            return
        if added:
            state.ignore_word(state.selected_index)
            self.refresh()
        self._show_status(t("dictionary.added" if added else "dictionary.no_word"))

    def toggle(self, index: int) -> None:
        self._commit_edit()
        if self.state is not None:
            self.state.select_index(index)
            self.state.toggle_index(index)
            self.refresh()

    def undo(self) -> None:
        self._commit_edit()
        if self.state is not None and self.state.undo():
            self.refresh()

    def enable_safe(self) -> None:
        self._commit_edit()
        if self.state is not None:
            self.state.enable_all_safe()
            self.refresh()

    def enable_rewrites(self) -> None:
        self._commit_edit()
        if self.state is not None:
            self.state.enable_rewrites()
            self.refresh()

    # ----- mouse and keyboard -----

    def _on_mode_toggled(self, button: Gtk.ToggleButton, index: int) -> None:
        if button.get_active() and not self._syncing and self.state is not None:
            self._commit_edit()
            self._mode = index
            self.refresh()

    def _on_check_toggled(self, check: Gtk.CheckButton, index: int) -> None:
        if self._syncing:
            return
        wanted = check.get_active()
        self._commit_edit()  # this switches the edited change on already
        if self.state.hunks[index].enabled != wanted:
            self.toggle(index)

    def _on_row_selected(self, _list: Gtk.ListBox, row: Gtk.ListBoxRow | None) -> None:
        if not self._syncing and row is not None and self.state is not None:
            self._commit_edit()
            self.state.select_index(row.get_index())
            self.refresh()

    def _on_row_clicked(self, _gesture: Gtk.GestureClick, presses: int, _x: float, _y: float, index: int) -> None:
        if presses == 2 and self._entry is None:  # else it selects a word in the entry
            self.toggle(index)

    def _on_preview_clicked(self, _gesture: Gtk.GestureClick, _presses: int, x: float, y: float) -> None:
        """Clicking a highlighted word selects its change in the list."""
        bx, by = self._preview.window_to_buffer_coords(Gtk.TextWindowType.WIDGET, int(x), int(y))
        _over_text, position = self._preview.get_iter_at_location(bx, by)
        offset = position.get_offset()
        for start, end, index in self._ranges:
            if start <= offset < end:
                self._commit_edit()
                self.state.select_index(index)
                self.refresh()
                return

    def handle_key(self, keyval: int, modifiers: Gdk.ModifierType = Gdk.ModifierType(0)) -> bool:
        ctrl = bool(modifiers & Gdk.ModifierType.CONTROL_MASK)
        if self._endpoint_menu_open():
            # The open list gets the key. If that closes it, the key repeat must not do more.
            self._enter_held = self._enter_held or keyval in _ENTER_KEYS
            self._escape_held = self._escape_held or keyval == Gdk.KEY_Escape
            return False
        if self._entry is not None:
            return self._handle_edit_key(keyval)
        if keyval in (Gdk.KEY_Escape, Gdk.KEY_q):
            if not self._escape_held:
                self.cancel()
            return True
        too_early = self.view == "loading" or time.monotonic() < self._accept_from
        if keyval in _ENTER_KEYS:
            # The key repeat of an early Enter must neither take it back nor accept the
            # result a moment later. After an error there is nothing to apply.
            if self._enter_held:
                return True
            self._enter_held = too_early
            if not too_early:
                self.confirm()
            elif self.view != "error":
                self._toggle_queued()
            return True
        if keyval in _PRESET_KEYS and self._make_loader is not None and not ctrl:
            self.switch_preset(_PRESET_KEYS[keyval])
            return True
        if keyval == Gdk.KEY_m and self._endpoint_menu is not None and not ctrl:
            # Not with its "activate" signal: that waits a moment, and the next keys would go astray.
            self._endpoint_menu.get_first_child().set_active(True)
            return True
        if self.view == "loading":
            return True  # keys typed too early must not change anything
        if keyval == Gdk.KEY_r and not ctrl:
            self.rerun()
            return True
        if keyval == Gdk.KEY_f and not ctrl and self._can_format():
            self.format()
            return True
        state = self.state
        if self.view != "review" or state is None:
            return False
        if keyval == Gdk.KEY_v and not ctrl:
            self._mode = (self._mode + 1) % len(PREVIEW_MODES)
        elif keyval in (Gdk.KEY_j, Gdk.KEY_Down) or (ctrl and keyval == Gdk.KEY_n):
            state.select_next()
        elif keyval in (Gdk.KEY_k, Gdk.KEY_Up) or (ctrl and keyval == Gdk.KEY_p):
            state.select_prev()
        elif keyval == Gdk.KEY_g:
            state.select_first()
        elif keyval == Gdk.KEY_G:
            state.select_last()
        elif keyval in (Gdk.KEY_x, Gdk.KEY_d, Gdk.KEY_space):
            state.toggle_current()
        elif keyval == Gdk.KEY_a:
            state.enable_all_safe()
        elif keyval == Gdk.KEY_A:
            state.enable_rewrites()
        elif keyval in _TAB_KEYS and not ctrl:
            back = keyval == Gdk.KEY_ISO_Left_Tab or modifiers & Gdk.ModifierType.SHIFT_MASK
            state.select_held_back(-1 if back else 1)
        elif keyval == Gdk.KEY_u:
            self.undo()
            return True
        elif keyval == Gdk.KEY_e and not ctrl:
            self.edit()
            return True
        elif keyval == Gdk.KEY_i and not ctrl:
            self.ignore_word()
            return True
        else:
            return False
        self.refresh()
        return True

    def _handle_edit_key(self, keyval: int) -> bool:
        """Everything but Enter, Esc and Tab belongs to the entry."""
        if keyval in _ENTER_KEYS:
            self._enter_held = True  # its key repeat must not accept the whole text
            self._commit_edit()
        elif keyval == Gdk.KEY_Escape:
            self._escape_held = True  # or close the popup
            self._discard_edit()
        elif keyval not in _TAB_KEYS:  # Tab would leave the entry open without the focus
            return False
        return True

    def _on_active_changed(self, window: Gtk.Window, _property: object) -> None:
        if self._closed:
            return
        if window.is_active():
            self.kept_focus = not self._was_active
            self._was_active = True
        else:
            self.kept_focus = False
            self._enter_held = self._escape_held = False  # another window gets the release
            self._settle_queued()

    def handle_key_release(self, keyval: int) -> None:
        if keyval in _ENTER_KEYS:
            self._enter_held = False
            self._settle_queued()
        elif keyval == Gdk.KEY_Escape:
            self._escape_held = False


def make_app() -> Gtk.Application:
    # On X11 the window class comes from the program name, on Wayland from the id below.
    GLib.set_prgname(APP_ID)
    return Gtk.Application(application_id=APP_ID, flags=Gio.ApplicationFlags.NON_UNIQUE)


def run(
    original: str,
    load: Loader,
    task: LoadTask,
    *,
    notice: str,
    copies: bool,
    make_loader: Callable[[str], Loader] | None = None,
    current_preset: str | None = None,
    add_format: Callable[[Checked], Loader] | None = None,
) -> PopupResult:
    app = make_app()
    popups: list[ProofreadPopup] = []

    def on_activate(gtk_app: Gtk.Application) -> None:
        popup = ProofreadPopup(
            gtk_app,
            original,
            load,
            task,
            notice=notice,
            copies=copies,
            make_loader=make_loader,
            current_preset=current_preset,
            add_format=add_format,
        )
        popups.append(popup)
        popup.window.present()

    app.connect("activate", on_activate)
    app.run(None)
    if not popups:
        raise RuntimeError("Das Fenster konnte nicht geöffnet werden.")
    return PopupResult(popups[0].result, popups[0].kept_focus)
