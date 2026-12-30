"""Drives the real GTK window on a private X server, with a stub model server."""

from __future__ import annotations

from dataclasses import replace
import os
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest import mock

from proofread import i18n
from proofread.client import Progress, RequestCancelled
from proofread.desktop.windows import Window
from proofread.desktop_cli import _copy_notice
from proofread.dictionary import default_dictionary_path
from proofread.diff_guard import build_plan
from proofread.popup import APP_ID, preset_loaders
from proofread.prompts import PRESETS
from proofread.review import Checked, LoadTask, add_format_loader, check_loader, format_loader
from tests.stub_server import StubServer

try:
    from proofread import popup_gtk
    from proofread.popup_gtk import Gdk, GLib, Gtk

    HAVE_DISPLAY = Gdk.Display.get_default() is not None
except (ImportError, ValueError):
    HAVE_DISPLAY = False
if os.environ.get("PROOFREAD_REQUIRE_GTK") and not HAVE_DISPLAY:
    raise RuntimeError("GTK or a display is missing, so the popup would go untested")

TEXT = "ich muss das deployen und testen"
ANSWER = "Ich muss das bereitstellen und testen."
GUARDED = "Ich muss das deployen und testen."


@unittest.skipUnless(HAVE_DISPLAY, "needs GTK 4 and a display")
class GtkPopupTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = popup_gtk.make_app()
        cls.app.register(None)

    def setUp(self) -> None:
        self.stub = StubServer(ANSWER)
        self.addCleanup(self.stub.close)
        # Never touch the dictionary of whoever runs the tests.
        self.config_dir = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": self.config_dir}))

    def spin(self, until: object, seconds: float = 5.0) -> None:
        """Run GTK's main loop until the condition holds."""
        context = GLib.MainContext.default()
        end = time.monotonic() + seconds
        while not until():
            self.assertLess(time.monotonic(), end, "timed out")
            context.iteration(False)
            time.sleep(0.002)

    def open(self, text: str = TEXT, **options: object) -> popup_gtk.ProofreadPopup:
        load = check_loader(text, self.stub.config())
        options.setdefault("make_loader", preset_loaders(text, self.stub.config()))
        options.setdefault("current_preset", "de-en")
        popup = popup_gtk.ProofreadPopup(self.app, text, load, LoadTask(load).start(), **options)
        popup.window.present()
        self.addCleanup(popup.window.destroy)
        self.spin(popup.window.get_mapped)
        return popup

    def reviewed(self, **options: object) -> popup_gtk.ProofreadPopup:
        popup = self.open(**options)
        self.spin(lambda: popup.view == "review")
        return popup

    def press(self, popup: popup_gtk.ProofreadPopup, *names: str) -> None:
        for name in names:
            popup.handle_key(getattr(Gdk, f"KEY_{name}"))

    def tap(self, popup: popup_gtk.ProofreadPopup, name: str = "Return") -> None:
        self.press(popup, name)
        popup.handle_key_release(getattr(Gdk, f"KEY_{name}"))

    def accept(self, popup: popup_gtk.ProofreadPopup) -> None:
        """Press and release Enter once the result has been visible for long enough."""
        self.spin(lambda: time.monotonic() >= popup._accept_from)
        self.press(popup, "Return")
        popup.handle_key_release(Gdk.KEY_Return)

    def main_button(self, popup: popup_gtk.ProofreadPopup) -> str:
        return popup._main_button.get_child().get_first_child().get_text()

    def test_window_is_open_while_the_model_still_works(self) -> None:
        self.stub.gate.clear()
        popup = self.open()
        self.assertTrue(self.stub.received.wait(5))
        self.assertEqual(popup.view, "loading")
        self.assertIn("wird geprüft", popup._status.get_text())
        self.assertFalse(popup._main_button.get_visible())
        # Keys typed too early must not accept or close anything.
        self.press(popup, "Return", "space", "j", "a")
        self.assertFalse(popup._closed)
        self.stub.gate.set()
        self.spin(lambda: popup.view == "review")
        self.assertEqual(self.main_button(popup), "2 Änderungen übernehmen")
        popup.handle_key_release(Gdk.KEY_Return)
        self.accept(popup)
        self.assertEqual(popup.result, GUARDED)

    def test_a_new_result_is_not_accepted_unseen(self) -> None:
        popup = self.reviewed()
        # Enter, or a click aimed at "Abbrechen", which was in the same place.
        self.press(popup, "Return")
        popup.handle_key_release(Gdk.KEY_Return)
        popup._main_button.emit("clicked")
        self.assertFalse(popup._closed)
        shown = time.monotonic()
        self.accept(popup)
        self.assertTrue(popup._closed)
        self.assertLess(time.monotonic() - shown, 1)
        self.assertEqual(popup.result, GUARDED)

    def test_enter_held_since_before_the_result_does_not_accept_it(self) -> None:
        self.stub.gate.clear()
        popup = self.open()
        self.press(popup, "Return")
        self.stub.gate.set()
        self.spin(lambda: popup.view == "review")
        self.spin(lambda: time.monotonic() >= popup._accept_from)
        self.press(popup, "Return", "Return")  # key repeat, without a release
        self.assertFalse(popup._closed)
        popup.handle_key_release(Gdk.KEY_Return)
        self.press(popup, "Return")
        self.assertEqual(popup.result, GUARDED)

    def test_escape_while_loading_aborts_the_request(self) -> None:
        self.stub.gate.clear()
        popup = self.open()
        self.assertTrue(self.stub.received.wait(5))
        task = popup._task
        self.press(popup, "Escape")
        self.assertTrue(popup._closed)
        self.assertIsNone(popup.result)
        self.assertTrue(task.join(5))
        self.assertIsInstance(task.error, RequestCancelled)
        self.assertTrue(self.stub.client_left.wait(5))

    def test_blocked_change_is_off_explained_and_can_be_turned_on(self) -> None:
        popup = self.reviewed()
        self.assertEqual(popup.state.selected_index, 1)  # starts where a decision is needed
        row, check, badge, explanation = popup._rows[1]
        self.assertFalse(check.get_active())
        self.assertEqual(badge.get_text(), "Umformulierung · aus")
        self.assertTrue(explanation.get_visible())
        self.assertFalse(popup._rows[0][3].get_visible())
        self.assertIn("2 von 3", popup._pill.get_text())
        self.press(popup, "space")
        self.assertTrue(check.get_active())
        self.assertEqual(self.main_button(popup), "3 Änderungen übernehmen")
        self.press(popup, "u")
        self.accept(popup)
        self.assertEqual(popup.result, GUARDED)

    def test_rewrites_can_be_turned_on_together(self) -> None:
        for how in ("button", "Shift+A"):
            with self.subTest(how):
                popup = self.reviewed()
                self.assertTrue(popup._held_back.get_visible())
                self.assertEqual(popup._held_back_text.get_text(), "1 Umformulierung ist noch aus")
                self.assertEqual(popup._rewrites_button.get_child().get_last_child().get_text(), "Shift+A")
                self.press(popup, "g", "space")  # "Ich" is off now and must stay off
                if how == "button":
                    popup._rewrites_button.emit("clicked")
                else:
                    self.press(popup, "A")
                self.assertEqual(popup.state.current_text(), "ich muss das bereitstellen und testen.")
                self.assertFalse(popup._held_back.get_visible())
                self.assertTrue(popup._rows[1][1].get_active())
                self.press(popup, "u")
                self.assertEqual(popup.state.current_text(), "ich muss das deployen und testen.")
                self.assertTrue(popup._held_back.get_visible())

    def test_no_rewrites_button_without_held_back_rewrites(self) -> None:
        self.stub.answer = "Ich muss das deployen und testen."
        self.assertFalse(self.reviewed()._held_back.get_visible())
        # Protected spans are held back too, but this button never turns them on.
        self.stub.answer = "Siehe /tmp/Liste bitte."
        popup = self.open(text="siehe /tmp/liste bitte")
        self.spin(lambda: popup.view == "review")
        self.assertEqual([h.reason for h in popup.state.hunks if not h.enabled], ["protected"])
        self.assertFalse(popup._held_back.get_visible())

    def test_checkbox_and_view_buttons_work_with_the_mouse(self) -> None:
        popup = self.reviewed()
        popup._rows[0][1].set_active(False)  # what a click on the checkbox does
        self.assertEqual(popup.state.current_text(), "ich muss das deployen und testen.")
        popup._mode_buttons[1].set_active(True)
        buffer = popup._preview.get_buffer()
        self.assertEqual(popup._preview_heading.get_text(), "Das ändert sich")
        self.assertIn("deployen", buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), False))
        self.accept(popup)
        self.assertEqual(popup.result, "ich muss das deployen und testen.")

    def test_nothing_selected_changes_nothing(self) -> None:
        popup = self.reviewed(copies=True)
        self.assertEqual(self.main_button(popup), "Korrigierten Text kopieren")
        self.press(popup, "g", "space", "G", "space")
        self.assertEqual(self.main_button(popup), "Nichts ändern")
        self.accept(popup)
        self.assertIsNone(popup.result)

    def test_correct_text_says_so_and_stays_until_a_key_is_pressed(self) -> None:
        """If it closed by itself, an Enter meant for it could reach the window below."""
        self.stub.answer = GUARDED
        popup = self.open(text=GUARDED)
        self.spin(lambda: popup.view == "clean")
        self.assertEqual(self.main_button(popup), "Schließen")
        end = time.monotonic() + 2.5
        self.spin(lambda: popup._closed or time.monotonic() > end)
        self.assertFalse(popup._closed)
        self.accept(popup)
        self.assertTrue(popup._closed)
        self.assertIsNone(popup.result)

    def test_error_is_explained_and_can_be_retried(self) -> None:
        self.stub.status = 500
        popup = self.open()
        self.spin(lambda: popup.view == "error")
        self.assertIn("nicht geklappt", popup._error_title.get_text())
        self.assertIn("HTTP 500", popup._error_detail.get_text())
        self.assertEqual(self.main_button(popup), "Noch einmal")
        self.stub.status = 200
        self.accept(popup)
        self.spin(lambda: popup.view == "review")

    def test_early_enter_is_shown_and_applies_a_harmless_result_at_once(self) -> None:
        self.stub.answer = GUARDED
        self.stub.gate.clear()
        popup = self.open()
        self.assertTrue(popup._queue_hint.get_visible())
        self.press(popup, "Return", "Return", "Return")  # key repeat doesn't take it back
        self.assertTrue(popup.apply_when_ready)
        self.assertEqual(popup._queued_badge.get_text(), "Wird übernommen…")
        self.assertTrue(popup._queued_badge.get_visible())
        self.assertFalse(popup._queue_hint.get_visible())
        popup.handle_key_release(Gdk.KEY_Return)
        self.stub.gate.set()
        self.spin(lambda: popup._closed)
        self.assertEqual(popup.result, GUARDED)

    def test_early_enter_can_be_taken_back(self) -> None:
        self.stub.answer = GUARDED
        self.stub.gate.clear()
        popup = self.open()
        self.tap(popup)
        self.tap(popup)
        self.assertFalse(popup.apply_when_ready)
        self.assertFalse(popup._queued_badge.get_visible())
        self.stub.gate.set()
        self.spin(lambda: popup.view == "review")
        self.spin(lambda: time.monotonic() >= popup._accept_from + 0.1)
        self.assertFalse(popup._closed)
        self.stub.gate.clear()
        popup = self.open()
        self.tap(popup)
        self.press(popup, "Escape")
        self.assertTrue(popup._closed)
        self.assertIsNone(popup.result)

    def test_early_enter_waits_for_the_user_if_something_is_held_back(self) -> None:
        suspicious = build_plan("ich mag das hier sehr", "Apfel Birne Kirsche Traube Melone")
        warned = Checked(replace(build_plan("hallo", "Hallo"), warning="Nicht alles geprüft"), "")
        for checked in (None, Checked(suspicious, ""), warned):
            with self.subTest(checked and checked.plan.warning):
                self.stub.gate.clear()
                popup = self.open()
                self.tap(popup)
                if checked is None:
                    self.stub.gate.set()
                    self.spin(lambda: popup.view == "review")
                else:
                    popup.show_checked(checked)
                self.assertFalse(popup.apply_when_ready)
                self.assertNotIn("Wird", self.main_button(popup))
                self.spin(lambda: time.monotonic() >= popup._accept_from + 0.1)
                self.assertFalse(popup._closed)

    def test_early_enter_that_is_still_held_waits_for_the_release(self) -> None:
        """If the popup closed before, the key repeat would go to the window below."""
        popup = self.open()
        self.press(popup, "Return")
        popup.show_checked(Checked(build_plan("hallo", "Hallo"), ""))
        self.press(popup, "Return")
        self.assertFalse(popup._closed)
        popup.handle_key_release(Gdk.KEY_Return)
        self.assertTrue(popup._closed)
        self.assertEqual(popup.result, "Hallo")

    def test_early_enter_right_after_the_result(self) -> None:
        self.stub.answer = GUARDED
        popup = self.reviewed()
        self.tap(popup)
        self.assertFalse(popup._closed)
        self.assertEqual(self.main_button(popup), "Wird übernommen…")
        self.spin(lambda: popup._closed)
        self.assertGreaterEqual(time.monotonic(), popup._accept_from)
        self.assertEqual(popup.result, GUARDED)
        self.stub.answer = ANSWER  # with a rewrite that is held back
        popup = self.reviewed()
        self.tap(popup)
        self.assertTrue(popup.apply_when_ready)
        self.spin(lambda: not popup.apply_when_ready)
        self.assertFalse(popup._closed)
        self.assertEqual(self.main_button(popup), "2 Änderungen übernehmen")

    def test_early_enter_does_not_retry_after_an_error(self) -> None:
        self.stub.status = 500
        popup = self.open()
        self.tap(popup)
        self.spin(lambda: popup.view == "error")
        self.tap(popup)
        self.spin(lambda: time.monotonic() >= popup._accept_from + 0.1)
        self.assertEqual((popup.view, popup.apply_when_ready, len(self.stub.requests)), ("error", False, 1))

    def test_text_is_shown_while_it_is_written(self) -> None:
        self.stub.gate.clear()
        popup = self.open()
        buffer = popup._waiting.get_buffer()

        def shown() -> str:
            return buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), False)

        def show(text: str) -> None:
            popup.show_loading(SimpleNamespace(phase="writing", fraction=0.5, text=text), 0.0)

        self.assertEqual(shown(), TEXT)
        show("Ich muss")
        self.assertEqual(shown(), "Ich muss das deployen und testen")
        show("Ich muss das bereit")  # too soon to draw again
        self.assertEqual(shown(), "Ich muss das deployen und testen")
        self.spin(lambda: time.monotonic() - popup._streamed_at >= 0.1)
        show("Ich muss das bereit")
        self.assertEqual(shown(), "Ich muss das bereit und testen")
        self.tap(popup)
        self.assertTrue(popup.apply_when_ready)  # still only a preview
        self.assertFalse(popup._closed)
        popup.show_loading(Progress("reading", 0.5), 0.0)  # may not have any text

    def test_tab_goes_through_the_changes_that_are_off(self) -> None:
        popup = self.open()
        answer = "Ich muss das bereitstellen und /tmp/Liste reparieren."
        plan = build_plan("ich muss das deployen und /tmp/liste fixen", answer)
        popup.show_checked(Checked(plan, ""))
        off = [i for i, h in enumerate(plan.hunks) if not h.enabled]
        visited = [popup.state.selected_index]
        for _ in off:
            self.press(popup, "Tab")
            visited.append(popup.state.selected_index)
        self.assertEqual(visited, [*off, off[0]])
        self.press(popup, "ISO_Left_Tab")
        self.assertEqual(popup.state.selected_index, off[-1])
        popup.handle_key(Gdk.KEY_Tab, Gdk.ModifierType.SHIFT_MASK)
        self.assertEqual(popup.state.selected_index, off[-2])

    def test_a_change_can_be_edited_in_place(self) -> None:
        popup = self.reviewed()
        self.press(popup, "e")
        entry = popup._entry
        self.assertEqual(entry.get_text(), "bereitstellen")
        self.assertTrue(entry.get_delegate().has_focus() or popup.window.get_focus() is entry.get_delegate())
        for name in ("j", "k", "q", "space", "u", "i", "r", "1"):
            self.assertFalse(popup.handle_key(getattr(Gdk, f"KEY_{name}")), name)  # goes to the entry
        self.assertIs(popup._entry, entry)
        entry.set_text("ausrollen")
        self.spin(lambda: time.monotonic() >= popup._accept_from)
        self.press(popup, "Return", "Return")  # the repeat must not accept the whole text
        self.assertFalse(popup._closed)
        self.assertIsNone(popup._entry)
        self.assertIsNone(entry.get_parent())
        self.assertEqual(popup._row_words[1][1].get_text(), "ausrollen")
        self.assertTrue(popup._row_words[1][1].get_visible())
        self.assertTrue(popup._rows[1][1].get_active())
        self.assertEqual(popup.state.current_text(), "Ich muss das ausrollen und testen.")
        self.press(popup, "u")
        self.assertEqual(popup._row_words[1][1].get_text(), "bereitstellen")
        self.assertEqual(popup.state.current_text(), GUARDED)

    def test_escape_leaves_the_entry_but_not_the_popup(self) -> None:
        popup = self.reviewed()
        self.press(popup, "e")
        popup._entry.set_text("x")
        self.press(popup, "Escape", "Escape")  # key repeat
        self.assertIsNone(popup._entry)
        self.assertFalse(popup._closed)
        self.assertEqual((popup.state.current_text(), popup.state.undo_stack), (GUARDED, []))
        popup.handle_key_release(Gdk.KEY_Escape)
        self.press(popup, "Escape")
        self.assertTrue(popup._closed)

    def test_the_mouse_keeps_what_was_typed(self) -> None:
        popup = self.reviewed()
        self.press(popup, "e")
        popup._entry.set_text("ausrollen")
        popup._rows[1][1].set_active(True)  # its own checkbox: on, not off again
        self.assertEqual(popup.state.current_text(), "Ich muss das ausrollen und testen.")
        self.press(popup, "e")
        popup._entry.set_text("verteilen")
        self.spin(lambda: time.monotonic() >= popup._accept_from)
        popup._main_button.emit("clicked")
        self.assertEqual(popup.result, "Ich muss das verteilen und testen.")

    def test_a_word_can_be_put_in_the_dictionary(self) -> None:
        popup = self.open()
        popup.show_checked(Checked(build_plan("das ouput und ouput", "Das Output und Output."), ""))
        self.press(popup, "j", "i")
        self.assertEqual(default_dictionary_path().read_text(encoding="utf-8"), "ouput\n")
        self.assertEqual(popup.state.current_text(), "Das ouput und ouput.")
        self.assertEqual(popup._key_status.get_text(), "Wort ignoriert")
        self.press(popup, "u")
        self.assertEqual(popup.state.current_text(), "Das Output und Output.")
        self.press(popup, "G", "i")  # only a full stop
        self.assertEqual(popup._key_status.get_text(), "Kein Wort zum Ignorieren")
        self.assertEqual(default_dictionary_path().read_text(encoding="utf-8"), "ouput\n")
        default_dictionary_path().unlink()
        Path(self.config_dir, "proofread").rmdir()
        Path(self.config_dir, "proofread").touch()  # in the way
        self.press(popup, "g", "i")
        self.assertEqual(popup._key_status.get_text(), "Wörterbuch nicht gespeichert")
        self.assertEqual(popup.state.current_text(), "Das Output und Output.")

    def test_r_checks_again(self) -> None:
        popup = self.reviewed()
        self.press(popup, "space")
        self.stub.gate.clear()
        self.press(popup, "r", "r")  # the second one comes while it is loading
        self.assertEqual(popup.view, "loading")
        self.stub.gate.set()
        self.spin(lambda: popup.view == "review")
        self.assertEqual(len(self.stub.requests), 2)
        self.assertEqual((popup.state.current_text(), popup.state.undo_stack), (GUARDED, []))

    def test_number_keys_switch_the_preset(self) -> None:
        def prompts() -> list[str]:
            return [request["messages"][0]["content"] for request in self.stub.requests]

        popup = self.reviewed()
        self.press(popup, "1")  # in use already
        self.assertEqual(popup.view, "review")
        self.press(popup, "3")
        self.assertEqual((popup.view, popup.preset), ("loading", "en"))
        self.assertTrue(popup._preset_buttons["en"].get_active())
        self.spin(lambda: popup.view == "review")
        self.assertEqual(prompts(), [PRESETS["de-en"], PRESETS["en"]])
        self.press(popup, "r")
        self.spin(lambda: popup.view == "review")
        self.assertEqual(prompts()[2], PRESETS["en"])
        popup._preset_buttons["de"].emit("clicked")
        self.spin(lambda: popup.view == "review")
        self.assertEqual((popup.preset, prompts()[3]), ("de", PRESETS["de"]))

    def test_switching_while_loading_drops_the_first_request(self) -> None:
        self.stub.gate.clear()
        popup = self.open()
        self.assertTrue(self.stub.received.wait(5))
        first = popup._task
        self.tap(popup)
        self.press(popup, "2")
        self.assertFalse(popup._queued_badge.get_visible())  # it was meant for the other result
        self.assertTrue(self.stub.client_left.wait(5))
        self.assertTrue(first.join(5))
        self.stub.gate.set()
        self.spin(lambda: popup.view == "review")
        self.assertFalse(popup._closed)
        self.assertEqual(popup.state.current_text(), GUARDED)

    def test_without_other_loaders_there_are_no_presets(self) -> None:
        popup = self.reviewed(make_loader=None, current_preset=None)
        self.press(popup, "3")
        self.assertEqual((popup.view, popup._preset_buttons), ("review", {}))

    def two_servers(self, **options: object) -> tuple[StubServer, popup_gtk.ProofreadPopup]:
        """The first one is self.stub. The other one has a larger model."""
        other = StubServer(GUARDED)
        self.addCleanup(other.close)
        large = replace(other.endpoint(), name="gross", model="gemma-4-e4b")
        config = replace(self.stub.config(**options), endpoints=[self.stub.endpoint(), large])
        self.enterContext(mock.patch("proofread.client.check_endpoint_health", return_value=(True, "ok")))
        popup = popup_gtk.ProofreadPopup(
            self.app, TEXT, check_loader(TEXT, config), LoadTask(check_loader(TEXT, config)).start(),
            make_loader=preset_loaders(TEXT, config), current_preset=config.prompt_preset,
        )  # fmt: skip
        popup.window.present()
        self.addCleanup(popup.window.destroy)
        self.spin(lambda: popup.view == "review")
        return other, popup

    def test_a_single_server_has_no_menu(self) -> None:
        popup = self.reviewed()
        self.assertIsNone(popup._endpoint_menu)
        self.press(popup, "m")
        self.assertEqual(popup.view, "review")

    def test_another_model_checks_again(self) -> None:
        other, popup = self.two_servers()
        self.assertEqual((len(self.stub.requests), len(other.requests)), (1, 0))
        popup._endpoint_menu.set_selected(1)  # what a click in the list does
        self.assertEqual((popup.view, popup.endpoint), ("loading", 1))
        self.spin(lambda: popup.view == "review")
        self.assertEqual((len(self.stub.requests), len(other.requests)), (1, 1))
        # The language and "r" keep the model, and the model keeps the language.
        self.press(popup, "3")
        self.spin(lambda: popup.view == "review")
        self.press(popup, "r")
        self.spin(lambda: popup.view == "review")
        self.assertEqual((len(self.stub.requests), len(other.requests)), (1, 3))
        popup.switch_endpoint(0)
        self.spin(lambda: popup.view == "review")
        self.assertEqual(popup._endpoint_menu.get_selected(), 0)
        self.assertEqual(len(self.stub.requests), 2)
        self.assertEqual(self.stub.requests[1]["messages"][0]["content"], PRESETS["en"])

    def test_a_chosen_model_never_falls_back(self) -> None:
        other, popup = self.two_servers()
        other.status = 500
        popup.switch_endpoint(1)
        self.spin(lambda: popup.view == "error")
        self.assertEqual(len(self.stub.requests), 1)
        popup.switch_endpoint(0)
        self.spin(lambda: popup.view == "review")

    def test_the_menu_shows_who_answered(self) -> None:
        other = StubServer(GUARDED)
        self.addCleanup(other.close)
        self.stub.status = 500
        second = replace(other.endpoint(), name="zweiter")
        config = replace(self.stub.config(), endpoints=[self.stub.endpoint(), second])
        with mock.patch("proofread.client.check_endpoint_health", return_value=(True, "ok")):
            popup = popup_gtk.ProofreadPopup(
                self.app, TEXT, check_loader(TEXT, config), LoadTask(check_loader(TEXT, config)).start(),
                make_loader=preset_loaders(TEXT, config), current_preset="de-en",
            )  # fmt: skip
            self.addCleanup(popup.window.destroy)
            self.spin(lambda: popup.view == "review")
        self.assertEqual((popup._endpoint_menu.get_selected(), popup.endpoint), (1, 1))
        self.assertEqual((popup.view, len(other.requests)), ("review", 1))  # not taken for a choice

    def test_keys_belong_to_the_open_menu(self) -> None:
        _other, popup = self.two_servers()
        self.press(popup, "m")
        self.assertTrue(popup._endpoint_menu_open())
        self.spin(lambda: time.monotonic() >= popup._accept_from)
        for name in ("Down", "Escape", "Return"):
            self.assertFalse(popup.handle_key(getattr(Gdk, f"KEY_{name}")))
        self.assertFalse(popup._closed)

    def test_auto_presses_the_button_of_the_language(self) -> None:
        popup = self.open("this is teh text", make_loader=preset_loaders("this is teh text", self.stub.config()), current_preset="auto")
        self.assertEqual([name for name, button in popup._preset_buttons.items() if button.get_active()], ["en"])

    def test_the_style_is_added_once(self) -> None:
        self.open()
        with mock.patch.object(popup_gtk.Gtk.StyleContext, "add_provider_for_display") as add:
            self.open()
            add.assert_not_called()
            display = Gdk.Display.get_default()
            provider = popup_gtk._styles[display][0]
            other = popup_gtk.LIGHT if popup_gtk._styles[display][1] is popup_gtk.DARK else popup_gtk.DARK
            popup_gtk._style_display(display, other)
            add.assert_not_called()
            self.assertEqual(popup_gtk._styles[display], (provider, other))

    def test_everything_is_english_if_wanted(self) -> None:
        self.addCleanup(i18n.set_language, i18n.language())
        i18n.set_language("en")
        popup = self.reviewed()
        self.assertEqual(popup.window.get_title(), "Proofreading")
        words: list[str] = []

        def collect(widget: Gtk.Widget) -> None:
            if isinstance(widget, Gtk.Label):
                words.append(widget.get_text())
            child = widget.get_first_child()
            while child is not None:
                collect(child)
                child = child.get_next_sibling()

        collect(popup.window)
        for expected in ("Apply 2 changes", "1 rewording is still off", "Rewording · off", "Space", "Undo", "edit"):
            self.assertIn(expected, words)
        german = {text for key, text in i18n.CATALOG["de"].items() if text != i18n.CATALOG["en"][key]}
        self.assertEqual(german & set(words), set())

    def test_clipboard_safe_mode_is_announced_before_and_during_the_review(self) -> None:
        self.stub.gate.clear()
        popup = self.open(copies=True, notice="Der korrigierte Text wird kopiert.")
        self.assertTrue(popup._banner.get_visible())
        self.stub.gate.set()
        self.spin(lambda: popup.view == "review")
        self.assertTrue(popup._banner.get_visible())
        self.assertEqual(popup._banner.get_text(), "Der korrigierte Text wird kopiert.")
        self.assertEqual(self.main_button(popup), "Korrigierten Text kopieren")
        self.assertFalse(self.reviewed()._banner.get_visible())

    def test_kept_focus_is_lost_for_good_when_another_window_was_active(self) -> None:
        popup = self.reviewed()
        window = mock.Mock()
        popup.kept_focus = popup._was_active = False  # whatever Xvfb did so far

        def active(value: bool) -> bool:
            window.is_active.return_value = value
            popup._on_active_changed(window, None)
            return popup.kept_focus

        self.assertTrue(active(True))
        self.assertFalse(active(False))
        self.assertFalse(active(True))
        popup.kept_focus, popup._was_active = True, True
        popup._close("x")
        self.assertTrue(popup._closed)
        self.assertTrue(active(False))  # closing itself doesn't count

    def test_the_window_can_be_found_by_its_class(self) -> None:
        popup_gtk.make_app()
        self.assertEqual((APP_ID, GLib.get_prgname()), ("org.proofread.popup", "org.proofread.popup"))

    def test_every_view_fits_the_window_rules(self) -> None:
        """keybinds.py lets the desktops open the popup at 780x540."""
        self.addCleanup(i18n.set_language, i18n.language())
        for language in i18n.LANGUAGES:
            with self.subTest(language):
                i18n.set_language(language)
                self.check_size()

    def check_size(self) -> None:
        words = " ".join(f"fehlr{i}" for i in range(40))
        plan = build_plan(words, words.replace("fehlr", "Fehler"))
        servers = [replace(self.stub.endpoint(), name=f"server{i}", model="m" * 40) for i in range(2)]
        loaders = preset_loaders(TEXT, replace(self.stub.config(), endpoints=servers))
        notice = _copy_notice(Window(), "Automatisch ersetzen geht hier nicht: " + "x " * 50)
        popup = self.reviewed(copies=True, notice=notice, make_loader=loaders)
        popup.show_checked(Checked(plan, "Gemma 4 E2B · 12,3 s · CPU statt GPU"))
        for show in (lambda: None, popup.edit, popup.ignore_word, lambda: popup.show_error(ValueError("x" * 40 + " " + "lang " * 60))):
            show()
            width = popup.window.measure(Gtk.Orientation.HORIZONTAL, -1).minimum
            height = popup.window.measure(Gtk.Orientation.VERTICAL, 780).minimum
            self.assertLessEqual(width, 780)
            self.assertLessEqual(height, 540)

    LONG = (
        "ich habe das neue Release gestern getestet und es läuft gut. Nur der Export macht noch Probleme. "
        "Wegen Freitag wollte ich noch fragen, wer zum Essen mitkommt. Ich würde dann einen Tisch reservieren."
    )

    def test_format_adds_paragraphs_to_the_changes(self) -> None:
        config = self.stub.config()
        self.stub.answer = self.LONG.replace("ich", "Ich", 1)
        popup = self.open(self.LONG, add_format=lambda checked: add_format_loader(checked, config))
        self.assertFalse(popup._format_button.get_visible())  # not while loading
        self.spin(lambda: popup.view == "review")
        self.assertTrue(popup._format_button.get_visible())
        self.press(popup, "space")  # switched off by the user, and stays that way
        self.stub.answer = self.LONG.replace("Probleme. ", "Probleme.\n\n")
        self.press(popup, "f")
        self.assertEqual(popup.view, "loading")
        self.spin(lambda: popup.view == "review")
        self.assertEqual([h.enabled for h in popup.state.hunks], [False, True])
        self.assertEqual(popup._row_words[1][1].get_text(), "Probleme. ↵↵ Wegen")
        self.accept(popup)
        self.assertEqual(popup.result, self.LONG.replace("Probleme. ", "Probleme.\n\n"))

    def test_format_works_when_the_spelling_is_right(self) -> None:
        config = self.stub.config()
        self.stub.answer = self.LONG
        popup = self.open(self.LONG, add_format=lambda checked: add_format_loader(checked, config))
        self.spin(lambda: popup.view == "clean")
        self.stub.answer = self.LONG.replace("Probleme. ", "Probleme.\n\n")
        popup._format_button.emit("clicked")
        self.spin(lambda: popup.view == "review")
        self.assertEqual(len(popup.state.hunks), 1)

    def test_the_button_fits_into_the_window(self) -> None:
        for language in i18n.LANGUAGES:
            i18n.set_language(language)
            self.addCleanup(i18n.set_language, "de")
            servers = [replace(self.stub.endpoint(), name=f"server{i}", model="m" * 40) for i in range(2)]
            loaders = preset_loaders(self.LONG, replace(self.stub.config(), endpoints=servers))
            popup = self.open(self.LONG, copies=True, make_loader=loaders, add_format=lambda _checked: None)
            popup.show_checked(Checked(build_plan(self.LONG, self.LONG.replace("ich", "Ich", 1)), "Gemma 4 E2B · 1,2 s"))
            self.assertLessEqual(popup.window.measure(Gtk.Orientation.HORIZONTAL, -1).minimum, 780)

    def test_short_texts_have_no_format_button(self) -> None:
        popup = self.reviewed(add_format=lambda checked: add_format_loader(checked, self.stub.config()))
        self.assertFalse(popup._format_button.get_visible())
        self.press(popup, "f")
        self.assertEqual(popup.view, "review")

    def test_without_a_check_the_popup_doesnt_say_that_all_is_correct(self) -> None:
        popup = self.reviewed()
        popup.show_checked(format_loader("Kurz.", self.stub.config())(None, None))
        self.assertEqual((popup.view, popup._clean_title.get_text()), ("clean", "Keine neuen Absätze"))
        popup.show_checked(Checked(build_plan("Gut.", "Gut."), ""))
        self.assertEqual(popup._clean_title.get_text(), "Alles korrekt")


if __name__ == "__main__":
    unittest.main()
