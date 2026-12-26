"""proofread-desktop on every supported desktop, against a stand-in for its tools."""

from __future__ import annotations

import contextlib
import fcntl
import io
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest import mock

from proofread import desktop_cli
from proofread.client import CancelToken
from proofread.config import ProofreadConfig
from proofread.desktop import DesktopError, detect, keys, open_desktop, run
from proofread.desktop.clipboard import MAX_BACKUP_BYTES, WlClipboard
from proofread.desktop.windows import Window
from proofread.popup import APP_ID, PopupResult
from tests.fake_desktop import FakeDesktop, text_entry
from tests.stub_server import StubServer

NEW = "Hallo, Welt."
EDITOR = {"id": 7, "app": "org.example.Editor", "pid": 70}
OTHER = {"id": 8, "app": "org.example.Chat", "pid": 80}
TOOLS = {
    "niri": ("niri", "wtype", "wl-copy", "wl-paste"),
    "hyprland": ("hyprctl", "wtype", "wl-copy", "wl-paste"),
    "sway": ("swaymsg", "wtype", "wl-copy", "wl-paste"),
    "kde": ("kdotool", "dotool", "wl-copy", "wl-paste"),
    "x11": ("xdotool", "xclip"),
}


class DesktopTestCase(unittest.TestCase):
    def fake(self, kind: str, *tools: str, uinput: bool = True, **state: object) -> FakeDesktop:
        """A desktop with the given tools, or with everything it can use."""
        directory = self.enterContext(tempfile.TemporaryDirectory())
        fake = FakeDesktop(directory, kind, *(tools or TOOLS[kind]), "notify-send", **state)
        self.enterContext(mock.patch.dict(os.environ, fake.patch, clear=True))
        self.enterContext(mock.patch.object(run.subprocess, "run", fake.run))
        device = Path(directory) / "uinput"
        if uinput:
            device.touch()
        self.enterContext(mock.patch.object(keys.Dotool, "uinput", str(device)))
        return fake

    def check(
        self, *args: str, answer: str | None = NEW, kept_focus: bool = True, meanwhile: object = None, **config: object
    ) -> tuple[int, mock.Mock]:
        """Run proofread-desktop with a stand-in for the popup, and return (exit code, popup)."""

        def popup(_text: str, _load: object, **_options: object) -> PopupResult:
            if meanwhile is not None:
                meanwhile()
            return PopupResult(answer, kept_focus)

        config = {"paste_delay_ms": 0, "clipboard_restore_delay_ms": 0, **config}
        with (
            mock.patch.object(desktop_cli, "load_config", return_value=ProofreadConfig(**config)),
            mock.patch.object(desktop_cli, "preload_gtk"),
            mock.patch.object(desktop_cli, "run_gtk_popup", side_effect=popup) as popup_mock,
        ):
            return desktop_cli.main(["--settle-ms", "0", *args]), popup_mock


class RunTests(unittest.TestCase):
    """The only place that starts real programs."""

    PYTHON = (sys.executable, "-SEc")

    def test_output_exit_code_and_input(self) -> None:
        self.assertEqual(run.output([*self.PYTHON, "print('ä; $HOME')"]), "ä; $HOME\n".encode())
        self.assertIsNone(run.output([*self.PYTHON, "raise SystemExit(3)"]))
        self.assertEqual(run.capture([*self.PYTHON, "raise SystemExit('weg')"]).stderr, b"weg\n")
        check_input = "import sys; sys.exit(sys.stdin.read() != 'ja')"
        self.assertTrue(run.succeeds([*self.PYTHON, check_input], data=b"ja"))
        self.assertFalse(run.succeeds([*self.PYTHON, check_input], data=b"nein"))

    def test_missing_and_hanging_programs_are_no_crash(self) -> None:
        for argv in (["/nonexistent/program"], [*self.PYTHON, "import time; time.sleep(60)"]):
            self.assertIsNone(run.capture(argv, timeout=0.3))
            self.assertIsNone(run.output(argv, timeout=0.3))
            self.assertFalse(run.succeeds(argv, timeout=0.3))

    def test_a_tool_that_stays_in_the_background_doesnt_block(self) -> None:
        """wl-copy and xclip leave a process behind that owns the clipboard."""
        code = "import os, time\nif os.fork() == 0:\n  time.sleep(3)"
        started = time.monotonic()
        self.assertTrue(run.succeeds([*self.PYTHON, code], timeout=30))
        self.assertLess(time.monotonic() - started, 3)

    def test_without_notify_send_the_message_goes_to_stderr(self) -> None:
        with mock.patch.dict(os.environ, {"PATH": "/nonexistent"}), contextlib.redirect_stderr(io.StringIO()) as err:
            run.notify("Text kopiert", "Mit Strg+V einfügen.")
        self.assertEqual(err.getvalue(), "Text kopiert: Mit Strg+V einfügen.\n")


class DetectionTests(DesktopTestCase):
    def test_every_desktop_is_recognized(self) -> None:
        for kind in ("niri", "hyprland", "sway", "kde", "gnome", "wayland", "x11"):
            with self.subTest(kind):
                self.assertEqual(detect(FakeDesktop(self.enterContext(tempfile.TemporaryDirectory()), kind).patch), kind)

    def test_a_variable_left_over_from_another_session_doesnt_count(self) -> None:
        stale = {"NIRI_SOCKET": "/nonexistent/niri.sock", "SWAYSOCK": "/nonexistent/sway.sock"}
        self.assertEqual(detect({**stale, "WAYLAND_DISPLAY": "w", "XDG_CURRENT_DESKTOP": "KDE"}), "kde")

    def test_wayland_variables_dont_count_in_an_x11_session(self) -> None:
        self.assertEqual(detect({"WAYLAND_DISPLAY": "w", "DISPLAY": ":0", "XDG_SESSION_TYPE": "x11"}), "x11")

    def test_two_compositors(self) -> None:
        fake = FakeDesktop(self.enterContext(tempfile.TemporaryDirectory()), "niri")
        both = {**fake.patch, "SWAYSOCK": fake.socket("sway.sock")}
        self.assertEqual(detect({**both, "XDG_CURRENT_DESKTOP": "sway"}), "sway")
        self.assertEqual(detect({**both, "XDG_CURRENT_DESKTOP": "niri"}), "niri")

    def test_kde_and_gnome_on_x11_use_the_x11_tools(self) -> None:
        for name in ("KDE", "GNOME"):
            self.assertEqual(detect({"DISPLAY": ":0", "XDG_SESSION_TYPE": "x11", "XDG_CURRENT_DESKTOP": name}), "x11")

    def test_without_a_session_it_says_so(self) -> None:
        with self.assertRaisesRegex(DesktopError, "Keine grafische Sitzung"):
            detect({"XDG_CURRENT_DESKTOP": "KDE"})

    def test_the_config_can_name_the_desktop(self) -> None:
        self.fake("niri")
        self.assertEqual(open_desktop("sway").name, "sway")


class ReplaceTests(DesktopTestCase):
    """Where keys can be pressed and the window is known, the text is replaced."""

    def test_selection_is_replaced_and_the_clipboard_restored(self) -> None:
        for kind in TOOLS:
            with self.subTest(kind):
                fake = self.fake(kind, content="Oh, hallo welt da", selection="hallo welt")
                code, popup = self.check()
                self.assertEqual((code, fake.notes), (0, []))
                self.assertEqual(popup.call_args.args[0], "hallo welt")
                self.assertEqual(popup.call_args.kwargs, {"notice": "", "copies": False})
                self.assertEqual(fake.content, "Oh, Hallo, Welt. da")
                self.assertEqual(fake.clipboard["data"], "alt")

    def test_field_is_selected_first(self) -> None:
        for kind in TOOLS:
            with self.subTest(kind):
                fake = self.fake(kind)
                self.assertEqual(self.check("--mode", "field")[0], 0)
                self.assertEqual((fake.content, fake.clipboard["data"]), (NEW, "alt"))

    def test_cancel_changes_nothing(self) -> None:
        for kind in TOOLS:
            with self.subTest(kind):
                fake = self.fake(kind, selection="hallo welt")
                fake.write(windows=[EDITOR, OTHER])
                self.assertEqual(self.check(answer=None, meanwhile=lambda: fake.write(active=8))[0], 0)
                self.assertEqual((fake.content, fake.clipboard["data"]), ("hallo welt", "alt"))
                self.assertEqual(fake.active, 7)  # the focus goes back

    def test_hyprland_before_lua(self) -> None:
        fake = self.fake("hyprland", selection="hallo welt", lua=False)
        fake.write(windows=[EDITOR, OTHER])
        self.check(meanwhile=lambda: fake.write(active=8))
        self.assertEqual(fake.content, NEW)

    def test_ydotool_when_dotool_is_missing(self) -> None:
        import socket

        fake = self.fake("kde", "kdotool", "ydotool", "wl-copy", "wl-paste")
        fake.socket(".ydotool_socket", socket.SOCK_DGRAM)
        path = fake.dir / ".ydotool_socket"
        path.unlink()
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as daemon:
            daemon.bind(str(path))
            self.assertEqual(self.check("--mode", "field")[0], 0)
        self.assertEqual((fake.content, fake.clipboard["data"]), (NEW, "alt"))

    def test_text_never_lands_in_another_window(self) -> None:
        for kind in TOOLS:
            with self.subTest(kind):
                fake = self.fake(kind, selection="hallo welt")
                fake.write(windows=[EDITOR])
                # The window is gone when the popup closes, so another one is active.
                code, _ = self.check(meanwhile=lambda: fake.write(windows=[OTHER], active=8, content="", selection=""))
                self.assertEqual(code, 0)
                self.assertEqual(fake.content, "")
                self.assertEqual(fake.clipboard["data"], NEW)
                self.assertIn("Fokus gewechselt", fake.notes[0])

    def test_the_focus_moves_in_the_last_moment(self) -> None:
        """The window had the focus again, but another one gets it right before Ctrl+V."""
        for kind in TOOLS:
            with self.subTest(kind):
                fake = self.fake(kind, selection="hallo welt", windows=[EDITOR, OTHER])
                real = desktop_cli.time.sleep
                copied = lambda: (fake.clipboard or {}).get("data") == NEW  # noqa: E731
                sleep = mock.Mock(side_effect=lambda s, real=real: fake.write(active=8) if copied() else real(s))
                with mock.patch.object(desktop_cli.time, "sleep", sleep):
                    self.assertEqual(self.check()[0], 0)
                self.assertEqual((fake.content, fake.clipboard["data"]), ("hallo welt", NEW))
                self.assertIn("Fokus gewechselt", fake.notes[0])

    def test_terminal_is_read_but_not_changed(self) -> None:
        for app in ("com.mitchellh.ghostty", "org.kde.konsole", "gnome-terminal-server", "XTerm"):
            with self.subTest(app):
                fake = self.fake("sway", selection="hallo welt", windows=[{**EDITOR, "app": app}])
                code, popup = self.check()
                self.assertEqual(code, 0)
                self.assertTrue(popup.call_args.kwargs["copies"])
                self.assertIn("nur kopiert", popup.call_args.kwargs["notice"])
                self.assertEqual((fake.content, fake.clipboard["data"]), ("hallo welt", NEW))
                self.assertIn("wtype -M ctrl -M shift -k c -m shift -m ctrl", fake.calls)  # Ctrl+C would interrupt
                self.assertIn("Strg+Umschalt+V", fake.notes[0])
        fake = self.fake("sway", windows=[{**EDITOR, "app": "foot"}])
        self.check("--mode", "field")
        self.assertIn("Strg+X p", fake.notes[0])
        self.assertFalse([call for call in fake.calls if call.startswith("wtype")])

    def test_x11_apps_get_no_keys_from_wtype(self) -> None:
        for kind in ("hyprland", "sway"):
            with self.subTest(kind):
                fake = self.fake(kind, windows=[{**EDITOR, "x11": True}], primary=text_entry("hallo welt"))
                _, popup = self.check()
                self.assertIn("XWayland", popup.call_args.kwargs["notice"])
                self.assertFalse([call for call in fake.calls if call.startswith("wtype")])
                self.assertEqual(fake.clipboard["data"], NEW)

    def test_niri_x11_apps_are_found_by_their_bridge(self) -> None:
        self.fake("niri")
        for comm, bridge in (("xwayland-satell\n", True), (".xwayland-satel\n", True), ("firefox\n", False)):
            with mock.patch.object(Path, "read_text", return_value=comm):
                self.assertEqual(open_desktop().windows.active().xwayland, bridge)


class ClipboardSafeTests(DesktopTestCase):
    """Where keys can't be pressed, the popup says so and the result is copied."""

    def test_kde_and_gnome_without_a_keyboard_tool(self) -> None:
        # wtype is installed, but must not even be tried: KWin and Mutter reject it.
        for kind in ("kde", "gnome"):
            for source, state in (
                ("primary", {"primary": text_entry("hallo welt")}),
                ("clipboard", {"clipboard": text_entry("hallo welt")}),
            ):
                with self.subTest(kind=kind, source=source):
                    fake = self.fake(kind, "wtype", "wl-copy", "wl-paste", **state)
                    code, popup = self.check()
                    self.assertEqual(code, 0)
                    self.assertEqual(popup.call_args.args[0], "hallo welt")
                    self.assertTrue(popup.call_args.kwargs["copies"])
                    notice = popup.call_args.kwargs["notice"]
                    self.assertIn("mit Strg+V einfügen", notice)
                    self.assertIn("dotool ist nicht installiert; ydotool ist nicht installiert", notice)
                    self.assertEqual((fake.content, fake.clipboard["data"]), ("hallo welt", NEW))
                    self.assertEqual(fake.notes, ["Text kopiert: Mit Strg+V einfügen."])
                    self.assertFalse([call for call in fake.calls if call.startswith("wtype")])

    def test_nothing_to_read_explains_the_steps(self) -> None:
        for mode, step in (("selection", "den Text markieren und mit Strg+C"), ("field", "das Feld mit Strg+A")):
            fake = self.fake("kde", "wl-copy", "wl-paste", clipboard=None)
            code, popup = self.check("--mode", mode)
            self.assertEqual(code, 0)
            popup.assert_not_called()
            self.assertIn(step, fake.notes[0])

    def test_no_permission_for_the_virtual_keyboard(self) -> None:
        self.fake("kde", uinput=False)
        self.assertIn("keinen Zugriff", open_desktop().typer_problem)

    def test_paste_mode_can_be_forced(self) -> None:
        fake = self.fake("niri", primary=text_entry("hallo welt"))
        _, popup = self.check(paste_mode="clipboard-safe")
        self.assertIn("Strg+V", popup.call_args.kwargs["notice"])
        self.assertNotIn("geht hier nicht", popup.call_args.kwargs["notice"])
        self.assertFalse([call for call in fake.calls if call.startswith("wtype")])

        fake = self.fake("kde", "wl-copy", "wl-paste", primary=text_entry("hallo welt"))
        code, popup = self.check(paste_mode="type")
        self.assertEqual(code, 1)
        popup.assert_not_called()
        self.assertIn("dotool ist nicht installiert", fake.notes[0])

    def test_keys_that_dont_arrive_fall_back_to_the_highlighted_text(self) -> None:
        for state, reason in (({"broken": ["wtype"]}, "wtype konnte"), ({"deaf": True}, "nicht reagiert")):
            fake = self.fake("sway", primary=text_entry("hallo welt"), **state)
            _, popup = self.check()
            self.assertIn(reason, popup.call_args.kwargs["notice"])
            self.assertEqual((fake.content, fake.clipboard["data"]), ("hallo welt", NEW))

    def test_failed_copy_is_not_reported_as_success(self) -> None:
        fake = self.fake("kde", "wl-copy", "wl-paste", primary=text_entry("hallo welt"), broken=["wl-copy"])
        self.assertEqual(self.check()[0], 1)
        self.assertIn("Kopieren hat nicht geklappt", fake.notes[0])

    def test_a_missing_clipboard_tool_is_named(self) -> None:
        for kind, tools, name in (("sway", ("swaymsg", "wtype"), "wl-clipboard"), ("x11", ("xdotool",), "xclip")):
            fake = self.fake(kind, *tools)
            self.assertEqual(self.check()[0], 1)
            self.assertIn(name, fake.notes[0])

    def test_a_hanging_clipboard_tool_ends_with_a_message(self) -> None:
        fake = self.fake("sway", hanging=["wl-paste"])
        self.assertEqual(self.check()[0], 1)
        self.assertIn("antwortet nicht", fake.notes[0])

    def test_xsel_only_reads_the_highlighted_text(self) -> None:
        """It can't tell a password from text, so the clipboard is never read."""
        fake = self.fake("x11", "xdotool", "xsel", selection="hallo welt", primary=text_entry("hallo welt"))
        _, popup = self.check()
        self.assertIn("xclip", popup.call_args.kwargs["notice"])
        self.assertEqual(fake.clipboard["data"], NEW)
        fake = self.fake("x11", "xdotool", "xsel")
        self.check()
        self.assertEqual([call for call in fake.calls if call.startswith("xsel")], ["xsel --primary --output"])

    def test_gnome_prefers_xclip(self) -> None:
        """wl-paste needs the focus there and can hang."""
        fake = self.fake("gnome", "xclip", "wl-copy", "wl-paste", primary=text_entry("hallo welt"))
        self.assertEqual(self.check()[0], 0)
        self.assertEqual(fake.clipboard["data"], NEW)
        self.assertFalse([call for call in fake.calls if call.startswith("wl-")])


class UnknownWindowTests(DesktopTestCase):
    """GNOME, or KDE without kdotool: keys work, but nobody says which window is active."""

    TOOLS = ("dotool", "wl-copy", "wl-paste")

    def test_pastes_only_if_the_popup_always_had_the_focus(self) -> None:
        for kind in ("gnome", "kde"):
            fake = self.fake(kind, *self.TOOLS)
            self.assertEqual(self.check("--mode", "field")[0], 0)
            self.assertEqual(fake.content, NEW)
            # It could have gone wrong unnoticed, so the correction stays at hand.
            self.assertEqual(fake.clipboard["data"], NEW)
            self.assertIn("auch in der Zwischenablage", fake.notes[0])

            fake = self.fake(kind, *self.TOOLS)
            self.assertEqual(self.check("--mode", "field", kept_focus=False)[0], 0)
            self.assertEqual((fake.content, fake.clipboard["data"]), ("hallo welt", NEW))
            self.assertIn("Fokus gewechselt", fake.notes[0])

    def test_never_presses_ctrl_c_which_could_interrupt_a_program(self) -> None:
        self.fake("gnome", *self.TOOLS)
        desktop = open_desktop()
        with mock.patch.object(keys.Dotool, "press", return_value=False) as press:
            desktop_cli.capture_text(desktop, desktop.windows.active(), "field", desktop.typer, settle_ms=0)
        press.assert_called_once_with("ctrl+a", "ctrl+Insert")

    def test_a_lost_window_is_not_an_unknown_one(self) -> None:
        """Sway can name its windows. If it named none, nothing may be typed blindly."""
        fake = self.fake("sway", active=None)
        self.check("--mode", "field")
        self.assertEqual((fake.content, fake.clipboard["data"]), ("hallo welt", NEW))
        self.assertIn("Fokus gewechselt", fake.notes[0])


class PrivacyTests(DesktopTestCase):
    def test_password_managers_are_left_alone(self) -> None:
        apps = ("org.keepassxc.KeePassXC", "Bitwarden", "com.bitwarden.desktop", "1Password", "org.gnome.World.Secrets")
        for app in apps:
            with self.subTest(app):
                fake = self.fake("niri", windows=[{**EDITOR, "app": app}], selection="geheim")
                code, popup = self.check()
                self.assertEqual(code, 0)
                popup.assert_not_called()
                self.assertIn("Passwortmanager geschützt", fake.notes[0])
                self.assertEqual({call.split()[0] for call in fake.calls}, {"niri", "notify-send"})

    def test_own_apps_can_be_blocked(self) -> None:
        self.fake("niri", selection="geheim")
        self.check(blocked_apps=("example.editor",))[1].assert_not_called()

    def test_a_password_in_the_clipboard_is_neither_read_nor_replaced(self) -> None:
        secret = {"types": ["text/plain", "x-kde-passwordManagerHint"], "data": "geheim"}
        for kind in (*TOOLS, "gnome"):
            for mode in ("selection", "field", "clipboard"):
                with self.subTest(kind=kind, mode=mode):
                    tools = TOOLS.get(kind, ("dotool", "xclip"))
                    fake = self.fake(kind, *tools, clipboard=secret, selection="hallo welt", primary=text_entry("x"))
                    code, popup = self.check("--mode", mode)
                    self.assertEqual(code, 0)
                    popup.assert_not_called()
                    self.assertEqual(fake.clipboard, secret)
                    self.assertIn("Geschützte Zwischenablage", fake.notes[0])
                    asked = [call for call in fake.calls if call.startswith(("wl-", "xclip"))]
                    self.assertEqual(len(asked), 1)  # only what types there are
                    self.assertRegex(asked[0], "--list-types|TARGETS")

    def test_a_password_is_not_taken_from_the_highlighted_text(self) -> None:
        secret = {"types": ["text/plain", "x-kde-passwordManagerHint"], "data": "geheim"}
        self.fake("kde", "wl-copy", "wl-paste", clipboard=None, primary=secret)
        self.check()[1].assert_not_called()

    def test_clipboard_content_of_any_kind_survives(self) -> None:
        image = {"types": ["image/png", "SAVE_TARGETS"], "data": "\udc89PNG"}
        special = {"types": ["application/x-own", "SAVE_TARGETS"], "data": "x"}
        for before in (image, None, {"types": ["text/html"], "data": "<b>x</b>"}, special):
            for kind in ("niri", "x11"):
                with self.subTest(before=before, kind=kind):
                    fake = self.fake(kind, clipboard=before)
                    self.assertEqual(self.check("--mode", "field")[0], 0)
                    self.assertEqual(fake.content, NEW)
                    if before is None:
                        self.assertFalse((fake.clipboard or {"data": ""})["data"])
                    else:
                        self.assertEqual(fake.clipboard, {**before, "types": before["types"][:1]})
        fake = self.fake("x11", clipboard={**special, "types": special["types"][::-1]})
        self.check("--mode", "field")
        self.assertEqual(fake.clipboard["types"], ["application/x-own"])  # not the technical one

    def test_what_cant_be_backed_up_is_not_touched(self) -> None:
        huge = {"types": ["image/png"], "data": "x" * (MAX_BACKUP_BYTES + 1)}
        fake = self.fake("niri", clipboard=huge, selection="hallo welt")
        code, popup = self.check()
        self.assertEqual(code, 1)
        popup.assert_not_called()
        self.assertIn("größer als 10 MB", fake.notes[0])
        self.assertFalse([call for call in fake.calls if call.startswith(("wl-copy", "wtype"))])

    def test_an_error_in_between_restores_the_clipboard(self) -> None:
        fake = self.fake("niri", selection="hallo welt")
        with mock.patch.object(WlClipboard, "text", side_effect=OSError("kaputt")):
            self.assertEqual(self.check()[0], 1)
        self.assertEqual(fake.clipboard["data"], "alt")
        self.assertIn("kaputt", fake.notes[0])

    def test_window_titles_are_never_kept(self) -> None:
        self.fake("niri")
        self.assertNotIn("Titel", repr(open_desktop().windows.active()))


class CaptureTests(DesktopTestCase):
    class Clock:
        """Time that only passes when the code waits."""

        def __init__(self) -> None:
            self.now = 0.0

        def monotonic(self) -> float:
            return self.now

        def sleep(self, seconds: float) -> None:
            self.now += seconds

    def desktop(self, clock: Clock, active: object) -> mock.Mock:
        desktop = mock.Mock(name="desktop")
        desktop.windows.active_id.side_effect = active
        desktop.pressed_at = []
        desktop.typer.press.side_effect = lambda *_keys: desktop.pressed_at.append(clock.now) or True
        return desktop

    def test_stops_when_the_focus_moves_before_the_second_try(self) -> None:
        clock = self.Clock()
        desktop = self.desktop(clock, lambda: 1 if clock.now < 0.1 else 2)
        marker = []
        desktop.clipboard.set_text.side_effect = marker.append
        desktop.clipboard.text.side_effect = lambda primary=False: "" if primary else marker[0]
        with mock.patch.object(desktop_cli, "time", clock):
            captured = desktop_cli.capture_text(desktop, Window(1, "app"), "field", desktop.typer, settle_ms=0)
        self.assertEqual((captured.text, captured.touched), ("", True))
        self.assertEqual(len(desktop.pressed_at), 1)
        self.assertTrue(marker[0].startswith("__PROOFREAD_SENTINEL_"))

    def test_presses_once_more_while_the_shortcut_is_still_held(self) -> None:
        clock = self.Clock()
        desktop = self.desktop(clock, lambda: 1)
        marker = []
        desktop.clipboard.set_text.side_effect = marker.append
        desktop.clipboard.text.side_effect = lambda primary=False: marker[0] if len(desktop.pressed_at) < 2 else "text"
        with mock.patch.object(desktop_cli, "time", clock):
            captured = desktop_cli.capture_text(desktop, Window(1, "app"), "selection", desktop.typer, settle_ms=0)
        self.assertEqual(captured.text, "text")
        self.assertEqual(len(desktop.pressed_at), 2)

    def test_gtk_loads_during_the_settle_time_without_changing_it(self) -> None:
        for settle_ms, preloads in ((200, True), (25, False)):
            clock = self.Clock()
            desktop = self.desktop(clock, lambda: 1)
            desktop.clipboard.text.return_value = "text"
            preload = mock.Mock(side_effect=lambda clock=clock: clock.sleep(0.12))
            with self.subTest(settle_ms), mock.patch.object(desktop_cli, "time", clock):
                desktop_cli.capture_text(
                    desktop, Window(1, "app"), "selection", desktop.typer, settle_ms=settle_ms, while_settling=preload
                )
                self.assertEqual(preload.called, preloads)
                self.assertAlmostEqual(desktop.pressed_at[0], settle_ms / 1000)

    def test_popup_opens_before_the_model_is_asked(self) -> None:
        stub = StubServer("Hallo Welt.")
        self.addCleanup(stub.close)
        self.fake("niri", selection="hallo welt")
        asked = []

        def popup(_text: str, load: object, **_options: object) -> PopupResult:
            asked.append(len(stub.requests))
            self.assertEqual(load(CancelToken(), lambda _progress: None).plan.apply(), "Hallo Welt.")
            return PopupResult(None)

        with (
            mock.patch.object(desktop_cli, "load_config", return_value=stub.config()),
            mock.patch.object(desktop_cli, "run_gtk_popup", side_effect=popup),
        ):
            self.assertEqual(desktop_cli.main(["--settle-ms", "0"]), 0)
        self.assertEqual((asked, len(stub.requests)), ([0], 1))

    def test_too_long_and_broken_config_are_explained(self) -> None:
        fake = self.fake("niri", selection="hallo welt")
        self.assertEqual(self.check(max_input_chars=5)[0], 1)
        self.assertIn("Limit von 5", fake.notes[0])
        config = fake.dir / "config/proofread/config.json"
        config.parent.mkdir(parents=True)
        config.write_text('{"desktop": "cde"}', encoding="utf-8")
        self.assertEqual(desktop_cli.main([]), 1)
        self.assertIn("„desktop“ kennt „cde“ nicht", fake.notes[1])

    def test_a_popup_that_cant_open_is_explained(self) -> None:
        fake = self.fake("niri", selection="hallo welt")

        def fail() -> None:
            raise RuntimeError("GTK 4 oder PyGObject fehlt")

        self.assertEqual(self.check(meanwhile=fail)[0], 1)
        self.assertIn("GTK 4 oder PyGObject fehlt", fake.notes[0])
        self.assertEqual(fake.clipboard["data"], "alt")


class SecondStartTests(DesktopTestCase):
    """The shortcut is pressed while a check is running."""

    HOLDER = 4711
    MINE = {"id": 42, "app": APP_ID, "pid": HOLDER}
    FROM_ZSH = {"id": 41, "app": APP_ID, "pid": 1}

    def press_again(self, fake: FakeDesktop) -> list[str]:
        """Start proofread-desktop while another process holds the lock; return its commands."""
        with (fake.dir / "proofread-desktop.lock").open("w", encoding="utf-8") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            lock.write(str(self.HOLDER))
            lock.flush()
            code, popup = self.check()
        self.assertEqual(code, 0)
        popup.assert_not_called()
        return fake.calls

    def test_the_open_popup_comes_to_the_front(self) -> None:
        for kind in TOOLS:
            for windows in ([EDITOR, self.MINE], [self.FROM_ZSH, EDITOR, self.MINE]):
                with self.subTest(kind=kind, windows=windows):
                    fake = self.fake(kind, windows=windows)
                    calls = self.press_again(fake)
                    self.assertEqual((fake.active, fake.notes), (42, []))
                    self.assertFalse([c for c in calls if c.split()[0] in ("wtype", "dotool", "wl-copy", "wl-paste", "xclip")])

    def test_a_popup_of_another_process_is_better_than_none(self) -> None:
        fake = self.fake("niri", windows=[EDITOR, {**self.FROM_ZSH, "pid": None}])
        self.press_again(fake)
        self.assertEqual(fake.active, 41)

    def test_without_a_window_it_says_so(self) -> None:
        cases = {
            "only other windows": ("niri", {}),
            "the tool fails": ("niri", {"windows": [EDITOR, self.MINE], "broken": ["niri"]}),
            "GNOME tells nobody": ("gnome", {"windows": [EDITOR, self.MINE]}),
        }
        for name, (kind, state) in cases.items():
            with self.subTest(name):
                fake = self.fake(kind, *TOOLS["niri"], **state)
                self.press_again(fake)
                self.assertEqual(len(fake.notes), 1)
                self.assertIn("Schreibprüfung läuft schon", fake.notes[0])

    def test_the_lock_names_its_process_and_follows_no_links(self) -> None:
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        with mock.patch.dict(os.environ, {"XDG_RUNTIME_DIR": str(directory)}):
            path = desktop_cli._lock_path()
            path.write_text("99999999", encoding="utf-8")
            lock = desktop_cli._acquire_lock()
            self.addCleanup(lock.close)
            self.assertEqual(path.read_text(encoding="utf-8"), str(os.getpid()))
            self.assertIsNone(desktop_cli._acquire_lock())
            path.unlink()
            (directory / "wichtig").write_text("bleibt", encoding="utf-8")
            path.symlink_to(directory / "wichtig")
            with self.assertRaises(OSError):
                desktop_cli._acquire_lock()
            self.assertEqual((directory / "wichtig").read_text(encoding="utf-8"), "bleibt")


if __name__ == "__main__":
    unittest.main()
