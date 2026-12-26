"""Drives the real GTK window on a private X server, with a stub model server."""

from __future__ import annotations

import os
import time
import unittest
from unittest import mock

from proofread.client import RequestCancelled
from proofread.desktop.windows import Window
from proofread.desktop_cli import _copy_notice
from proofread.diff_guard import build_plan
from proofread.popup import APP_ID
from proofread.review import Checked, LoadTask, check_loader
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
        self.press(popup, "j")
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
                self.press(popup, "space")  # "Ich" is off now and must stay off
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
        self.press(popup, "space", "G", "space")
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

    def test_r_is_no_shortcut(self) -> None:
        """There is one model. Asking it the same again would give the same answer."""
        popup = self.reviewed()
        self.press(popup, "r")
        self.assertEqual((popup.view, len(self.stub.requests)), ("review", 1))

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
        words = " ".join(f"fehlr{i}" for i in range(40))
        plan = build_plan(words, words.replace("fehlr", "Fehler"))
        popup = self.reviewed(copies=True, notice=_copy_notice(Window(), "Automatisch ersetzen geht hier nicht: " + "x " * 50))
        popup.show_checked(Checked(plan, "Gemma 4 E2B · 12,3 s · CPU statt GPU"))
        for show in (lambda: None, lambda: popup.show_error(ValueError("x" * 40 + " " + "lang " * 60))):
            show()
            width = popup.window.measure(Gtk.Orientation.HORIZONTAL, -1).minimum
            height = popup.window.measure(Gtk.Orientation.VERTICAL, 780).minimum
            self.assertLessEqual(width, 780)
            self.assertLessEqual(height, 540)


if __name__ == "__main__":
    unittest.main()
