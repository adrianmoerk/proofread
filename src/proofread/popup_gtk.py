"""The GTK4 window: opens at once, shows progress, then lets the user review each change."""

from __future__ import annotations

import os
import time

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
from .messages import error_text, hunk_explanation, hunk_label  # noqa: E402
from .popup import (  # noqa: E402
    APP_ID,
    PREVIEW_MODE_LABELS,
    PREVIEW_MODES,
    PopupResult,
    PopupState,
    build_preview_segments,
    format_apply,
    format_count,
    format_held_back,
    format_progress,
    hunk_parts,
    selected_preview_offset,
)
from .review import Checked, Loader, LoadTask  # noqa: E402
from .theme import DARK, LIGHT, css, is_dark  # noqa: E402

_POLL_MS = 30
# A result must be visible this long before Enter or a click can accept it.
_ACCEPT_DELAY_S = 0.3
_ENTER_KEYS = (Gdk.KEY_Return, Gdk.KEY_KP_Enter, Gdk.KEY_ISO_Enter)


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
    ) -> None:
        self.original = original.replace("\r\n", "\n")
        self.result: str | None = None
        self.view = "loading"
        self.state: PopupState | None = None
        self.kept_focus = False
        self._load = load
        self._task = task
        self._notice = notice
        self._copies = copies
        self._was_active = False
        self._mode = 0
        self._closed = False
        self._accept_from = 0.0
        self._enter_held = False
        self._syncing = False
        self._shown_plan: object = None
        self._rows: list[tuple[Gtk.ListBoxRow, Gtk.CheckButton, Gtk.Label, Gtk.Label]] = []
        self._ranges: list[tuple[int, int, int]] = []

        self.window = Gtk.ApplicationWindow(application=app, title="Schreibprüfung")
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
            GLib.timeout_add(_POLL_MS, self._poll)

    # ----- layout -----

    def _apply_theme(self) -> None:
        colour = self.window.get_color()
        self._palette = DARK if is_dark(colour.red, colour.green, colour.blue) else LIGHT
        provider = Gtk.CssProvider()
        provider.load_from_string(css(self._palette))
        Gtk.StyleContext.add_provider_for_display(
            self.window.get_display(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )

    def _build(self) -> None:
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        root.add_css_class("proofread-root")
        self.window.set_child(root)

        header = Gtk.Box(spacing=10)
        header.append(_label("Schreibprüfung", "proofread-title"))
        self._pill = _label("", "proofread-pill", valign=Gtk.Align.CENTER)
        header.append(self._pill)
        self._meta = _label("", "proofread-dim", hexpand=True, halign=Gtk.Align.END)
        header.append(self._meta)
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
        waiting = self._text_view()
        waiting.add_css_class("is-waiting")
        waiting.get_buffer().set_text(self.original)
        page.append(self._status)
        page.append(self._bar)
        page.append(self._framed(waiting, 90))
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
            button = Gtk.ToggleButton(label=PREVIEW_MODE_LABELS[mode], focusable=False)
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
        bar.append(_label("Änderungen", "proofread-heading"))
        bar.append(_hint("j", "k", text="wählen"))
        bar.append(_hint("Leertaste", text="ein/aus"))
        bar.append(Gtk.Box(hexpand=True))
        self._undo_button = _button("Rückgängig", "u", self.undo, "flat")
        self._all_button = _button("Alle sicheren", "a", self.enable_safe, "flat")
        self._all_button.set_tooltip_text("Alle unbedenklichen Änderungen einschalten")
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
        self._rewrites_button.set_tooltip_text(
            "Schaltet alle ein, die hier noch aus sind. Geschützte Stellen wie URLs und Code bleiben aus."
        )
        self._held_back.append(self._rewrites_button)
        page.append(self._held_back)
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
        page, title, body = self._build_message("✓", "proofread-tick")
        title.set_text("Alles korrekt")
        body.set_text("Es gibt nichts zu ändern.")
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
        footer.append(Gtk.Box(hexpand=True))
        self._cancel_button = _button("Abbrechen", "Esc", self.cancel)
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
        _set_button_text(self._cancel_button, "Schließen" if view in ("clean", "error") else "Abbrechen")
        self._cancel_button.set_visible(view != "clean")
        self._update_banner()

    def _update_banner(self) -> None:
        warning = self.state.plan.warning if self.state and self.view == "review" else ""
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

    def show_checked(self, checked: Checked) -> None:
        plan = checked.plan
        self.state = PopupState(plan=plan, meta_label=checked.meta) if plan.has_changes or plan.suspicious else None
        if self.state is None:
            self._meta.set_text(checked.meta)
            self._show("clean")
            # Stays open until a key or click: if it closed by itself, an Enter meant
            # for it could send a message or run a command in the window below.
            _set_button_text(self._main_button, "Schließen")
            return
        self._show("review")
        self.refresh()

    def show_error(self, exc: BaseException) -> None:
        text = error_text(exc)
        self._error_title.set_text(text.title)
        self._error_body.set_text(text.body)
        self._error_command.set_text(text.command)
        self._error_command.set_visible(bool(text.command))
        self._error_detail.set_text(str(exc).split(": ", 1)[-1])  # without the endpoint name
        self._error_detail.set_visible(text.show_detail)
        self._show("error")
        _set_button_text(self._main_button, "Noch einmal")

    def refresh(self) -> None:
        """Redraw the review from the state."""
        state = self.state
        if state is None:
            return
        if self._shown_plan is not state.plan:
            self._rebuild_rows()
            self._shown_plan = state.plan

        enabled, total, _blocked = state.counts()
        self._pill.set_text(format_count(enabled, total) if total else "Keine Änderungen")
        if enabled:
            self._pill.remove_css_class("is-off")
        else:
            self._pill.add_css_class("is-off")
        self._meta.set_text(state.meta_label)
        _set_button_text(self._main_button, format_apply(enabled, copies=self._copies))
        self._undo_button.set_sensitive(bool(state.undo_stack))
        held_back = state.held_back
        self._held_back.set_visible(bool(held_back))
        if held_back:
            text, button = format_held_back(held_back)
            self._held_back_text.set_text(text)
            _set_button_text(self._rewrites_button, button)
        self._update_banner()

        comparing = PREVIEW_MODES[self._mode] == "diff"
        self._preview_heading.set_text("Das ändert sich" if comparing else "So sieht dein Text danach aus")
        self._syncing = True
        self._mode_buttons[self._mode].set_active(True)
        for index, (row, check, badge, explanation) in enumerate(self._rows):
            hunk = state.hunks[index]
            check.set_active(hunk.enabled)
            badge.set_text(hunk_label(hunk) + ("" if hunk.enabled else " · aus"))
            if hunk.enabled:
                row.remove_css_class("is-off")
            else:
                row.add_css_class("is-off")
            explanation.set_visible(index == state.selected_index)
        if self._rows:
            row = self._rows[state.selected_index][0]
            self._list.select_row(row)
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
        for index, hunk in enumerate(self.state.hunks):
            before, after = hunk_parts(hunk)
            check = Gtk.CheckButton(focusable=False, valign=Gtk.Align.CENTER)
            check.connect("toggled", self._on_check_toggled, index)
            line = Gtk.Box(spacing=8)
            line.append(_label(before, "hunk-before", ellipsize=Pango.EllipsizeMode.END))
            line.append(_label("→", "hunk-arrow"))
            line.append(_label(after, "hunk-after", ellipsize=Pango.EllipsizeMode.END))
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

    # ----- background work -----

    def _poll(self) -> bool:
        task = self._task
        if self._closed or task is None:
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

    def _start(self, load: Loader) -> None:
        self._task = LoadTask(load).start()
        GLib.timeout_add(_POLL_MS, self._poll)

    # ----- actions -----

    def _close(self, result: str | None) -> None:
        if self._closed:
            return
        self.result = None if result == self.original else result
        self.window.close()

    def _on_close_request(self, _window: Gtk.Window) -> bool:
        self._closed = True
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
        if self.view == "review":
            self._close(self.state.current_text())
        elif self.view == "clean":
            self._close(None)
        elif self.view == "error":
            self.show_loading(Progress("asking"), 0.0)
            self._start(self._load)

    def toggle(self, index: int) -> None:
        if self.state is not None:
            self.state.select_index(index)
            self.state.toggle_index(index)
            self.refresh()

    def undo(self) -> None:
        if self.state is not None and self.state.undo():
            self.refresh()

    def enable_safe(self) -> None:
        if self.state is not None:
            self.state.enable_all_safe()
            self.refresh()

    def enable_rewrites(self) -> None:
        if self.state is not None:
            self.state.enable_rewrites()
            self.refresh()

    # ----- mouse and keyboard -----

    def _on_mode_toggled(self, button: Gtk.ToggleButton, index: int) -> None:
        if button.get_active() and not self._syncing and self.state is not None:
            self._mode = index
            self.refresh()

    def _on_check_toggled(self, _check: Gtk.CheckButton, index: int) -> None:
        if not self._syncing:
            self.toggle(index)

    def _on_row_selected(self, _list: Gtk.ListBox, row: Gtk.ListBoxRow | None) -> None:
        if not self._syncing and row is not None and self.state is not None:
            self.state.select_index(row.get_index())
            self.refresh()

    def _on_row_clicked(self, _gesture: Gtk.GestureClick, presses: int, _x: float, _y: float, index: int) -> None:
        if presses == 2:
            self.toggle(index)

    def _on_preview_clicked(self, _gesture: Gtk.GestureClick, _presses: int, x: float, y: float) -> None:
        """Clicking a highlighted word selects its change in the list."""
        bx, by = self._preview.window_to_buffer_coords(Gtk.TextWindowType.WIDGET, int(x), int(y))
        _over_text, position = self._preview.get_iter_at_location(bx, by)
        offset = position.get_offset()
        for start, end, index in self._ranges:
            if start <= offset < end:
                self.state.select_index(index)
                self.refresh()
                return

    def handle_key(self, keyval: int, modifiers: Gdk.ModifierType = Gdk.ModifierType(0)) -> bool:
        ctrl = bool(modifiers & Gdk.ModifierType.CONTROL_MASK)
        if keyval in (Gdk.KEY_Escape, Gdk.KEY_q):
            self.cancel()
            return True
        too_early = self.view == "loading" or time.monotonic() < self._accept_from
        if keyval in _ENTER_KEYS:
            # Enter pressed too early only counts after it was released, or its
            # key repeat would accept the result a moment later.
            self._enter_held = self._enter_held or too_early
            if not self._enter_held:
                self.confirm()
            return True
        if self.view == "loading":
            return True  # keys typed too early must not change anything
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
        elif keyval == Gdk.KEY_u:
            self.undo()
            return True
        else:
            return False
        self.refresh()
        return True

    def _on_active_changed(self, window: Gtk.Window, _property: object) -> None:
        if self._closed:
            return
        if window.is_active():
            self.kept_focus = not self._was_active
            self._was_active = True
        else:
            self.kept_focus = False
            self._enter_held = False  # another window gets the release

    def handle_key_release(self, keyval: int) -> None:
        if keyval in _ENTER_KEYS:
            self._enter_held = False


def make_app() -> Gtk.Application:
    # On X11 the window class comes from the program name, on Wayland from the id below.
    GLib.set_prgname(APP_ID)
    return Gtk.Application(application_id=APP_ID, flags=Gio.ApplicationFlags.NON_UNIQUE)


def run(original: str, load: Loader, task: LoadTask, *, notice: str, copies: bool) -> PopupResult:
    app = make_app()
    popups: list[ProofreadPopup] = []

    def on_activate(gtk_app: Gtk.Application) -> None:
        popup = ProofreadPopup(gtk_app, original, load, task, notice=notice, copies=copies)
        popups.append(popup)
        popup.window.present()

    app.connect("activate", on_activate)
    app.run(None)
    if not popups:
        raise RuntimeError("Das Fenster konnte nicht geöffnet werden.")
    return PopupResult(popups[0].result, popups[0].kept_focus)
