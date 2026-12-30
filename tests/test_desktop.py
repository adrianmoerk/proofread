"""proofread-desktop on every supported desktop, against a stand-in for its tools."""

from __future__ import annotations

import contextlib
import fcntl
from functools import partial
import io
import json
import os
from pathlib import Path
import socket
import struct
import sys
import tempfile
import threading
import time
from typing import Callable
import unittest
from unittest import mock

from proofread import desktop_cli, keybinds
from proofread.client import CancelToken
from proofread.config import ProofreadConfig
from proofread.daemon import Daemon
from proofread.desktop import DesktopError, detect, keys, open_desktop, run
from proofread.desktop import windows as windows_module
from proofread.desktop.clipboard import MAX_BACKUP_BYTES, WlClipboard
from proofread.desktop.windows import Window
from proofread.diff_guard import Hunk, ProofreadPlan
from proofread.popup import APP_ID, PopupResult
from proofread.prompts import PRESETS
from proofread.review import Checked
from tests import fake_desktop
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


SECRET_MARK = "x-kde-passwordManagerHint"
_press, _clipboard_tool = fake_desktop.press, fake_desktop.clipboard_tool


def press(state: FakeDesktop, shortcut: str) -> None:
    """Also moves the cursor with Right, and copies the line if nothing is highlighted."""
    if shortcut.lower() == "right":
        state.selection = ""
    elif shortcut.lower() == "ctrl+c" and not state.selection and getattr(state, "line", ""):
        state.clipboard = text_entry(state.line)
    else:
        _press(state, shortcut)


def clipboard_tool(state: FakeDesktop, name: str, args: list[str], data: bytes) -> None:
    """Also knows wl-copy --sensitive, unless the desktop has an `old_wl_copy`."""
    sensitive = "--sensitive" in args
    if sensitive and getattr(state, "old_wl_copy", False):
        sys.exit("wl-copy: unrecognized option '--sensitive'")
    _clipboard_tool(state, name, args, data)
    if sensitive:
        state.clipboard = {**state.clipboard, "types": [*state.clipboard["types"], SECRET_MARK]}


def run_tool(state: FakeDesktop, argv: list[str], **options: object) -> object:
    """Without the process that offers HTML together with plain text; test_html_clipboard.py has it."""
    if argv[0] == sys.executable:
        raise FileNotFoundError(argv[0])
    return state.run(argv, **options)


class DesktopTestCase(unittest.TestCase):
    run_tool = staticmethod(run_tool)

    def setUp(self) -> None:
        self.enterContext(mock.patch.object(fake_desktop, "press", press))
        self.enterContext(mock.patch.object(fake_desktop, "clipboard_tool", clipboard_tool))
        self.enterContext(mock.patch.dict(fake_desktop.KEY_NAMES, {106: "right"}))

    def fake(self, kind: str, *tools: str, uinput: bool = True, **state: object) -> FakeDesktop:
        """A desktop with the given tools, or with everything it can use."""
        directory = self.enterContext(tempfile.TemporaryDirectory())
        fake = FakeDesktop(directory, kind, *(tools or TOOLS[kind]), "notify-send", **state)
        self.enterContext(mock.patch.dict(os.environ, fake.patch, clear=True))
        self.enterContext(mock.patch.object(run.subprocess, "run", partial(self.run_tool, fake)))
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
                options = popup.call_args.kwargs
                self.assertEqual((options["notice"], options["copies"]), ("", False))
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
        fake = self.fake("kde", "kdotool", "ydotool", "wl-copy", "wl-paste")
        fake.socket(".ydotool_socket", socket.SOCK_DGRAM)
        path = fake.dir / ".ydotool_socket"
        path.unlink()
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as daemon:
            daemon.bind(str(path))
            self.assertEqual(self.check("--mode", "field")[0], 0)
            self.assertEqual((fake.content, fake.clipboard["data"]), (NEW, "alt"))
            self.assertEqual(self.check("--mode", "field", answer=None)[0], 0)
            self.assertEqual(fake.selection, "")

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
        desktop.clipboard.set_marker.side_effect = lambda text: marker.append(text) or True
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
        desktop.clipboard.set_marker.side_effect = lambda text: marker.append(text) or True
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

    def test_popup_gets_the_language_and_a_loader_for_each_preset(self) -> None:
        for mode in ("selection", "field", "clipboard"):
            self.fake("niri", selection="hallo welt", clipboard=text_entry("hallo welt"), content="hallo welt")
            config = {"prompt_preset": "en", "system_prompt": PRESETS["en"], "ui_language": "en"}
            options = self.check("--mode", mode, **config)[1].call_args.kwargs
            self.assertEqual((options["current_preset"], options["ui_language"]), ("en", "en"))
            with mock.patch("proofread.popup.check_loader") as check:
                options["make_loader"]("de")
            text, used = check.call_args.args
            self.assertEqual((text, used.prompt_preset, used.system_prompt), ("hallo welt", "de", PRESETS["de"]))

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


class FieldCancelTests(DesktopTestCase):
    """Ctrl+A highlights the whole field: the next key must not replace it."""

    def test_nothing_stays_highlighted(self) -> None:
        for kind in TOOLS:
            with self.subTest(kind):
                fake = self.fake(kind, windows=[EDITOR, OTHER])
                self.assertEqual(self.check("--mode", "field", answer=None, meanwhile=lambda: fake.write(active=8))[0], 0)
                self.assertEqual((fake.active, fake.selection), (7, ""))
                self.assertEqual((fake.content, fake.clipboard["data"]), ("hallo welt", "alt"))

    def test_the_users_own_selection_stays(self) -> None:
        fake = self.fake("niri", selection="hallo")
        self.check(answer=None)
        self.assertEqual(fake.selection, "hallo")

    def test_no_key_reaches_another_window(self) -> None:
        fake = self.fake("niri")
        gone = lambda: fake.write(windows=[OTHER], active=8, selection="wichtig")  # noqa: E731
        self.check("--mode", "field", answer=None, meanwhile=gone)
        self.assertEqual(fake.selection, "wichtig")

    def test_unknown_windows_need_a_popup_that_kept_the_focus(self) -> None:
        for kept_focus, selection in ((True, ""), (False, "hallo welt")):
            fake = self.fake("gnome", "dotool", "wl-copy", "wl-paste")
            self.check("--mode", "field", answer=None, kept_focus=kept_focus)
            self.assertEqual(fake.selection, selection)

    def test_also_without_a_review(self) -> None:
        def fail() -> None:
            raise RuntimeError("GTK fehlt")

        for options in ({"max_input_chars": 5}, {"meanwhile": fail}):
            fake = self.fake("niri")
            self.assertEqual(self.check("--mode", "field", **options)[0], 1)
            self.assertEqual((fake.content, fake.selection), ("hallo welt", ""))


class RecheckTests(DesktopTestCase):
    """The popup lost the focus: the right window could show another tab by now."""

    def test_focus_follows_mouse_still_replaces(self) -> None:
        for kind in TOOLS:
            for mode in ("selection", "field"):
                with self.subTest(kind=kind, mode=mode):
                    fake = self.fake(kind, selection="hallo welt")
                    self.assertEqual(self.check("--mode", mode, kept_focus=False)[0], 0)
                    self.assertEqual((fake.content, fake.clipboard["data"], fake.notes), (NEW, "alt", []))

    def test_another_tab_only_gets_a_copy(self) -> None:
        for kind in TOOLS:
            for mode in ("selection", "field"):
                for selection in ("", "anderer"):
                    with self.subTest(kind=kind, mode=mode, selection=selection):
                        fake = self.fake(kind, selection="hallo welt")
                        switch = lambda: fake.write(content="anderer Chat", selection=selection)  # noqa: B023, E731
                        self.assertEqual(self.check("--mode", mode, kept_focus=False, meanwhile=switch)[0], 0)
                        self.assertEqual((fake.content, fake.clipboard["data"]), ("anderer Chat", NEW))
                        self.assertIn("Text gewechselt", fake.notes[0])
                        self.assertEqual(fake.selection, "" if mode == "field" else selection)

    def test_with_the_focus_kept_nothing_is_copied_again(self) -> None:
        fake = self.fake("niri", selection="hallo welt")
        self.check()
        self.assertEqual(sum("-k c" in call for call in fake.calls), 1)

    def test_what_was_copied_in_the_meantime_is_restored(self) -> None:
        fake = self.fake("niri", selection="hallo welt")
        self.check(kept_focus=False, meanwhile=lambda: fake.write(clipboard=text_entry("neu kopiert")))
        self.assertEqual((fake.content, fake.clipboard["data"]), (NEW, "neu kopiert"))


class WholeLineTests(DesktopTestCase):
    """VS Code copies the line if nothing is highlighted. Pasting would duplicate it."""

    def test_a_line_that_nobody_highlighted_is_only_copied(self) -> None:
        for kind in TOOLS:
            for primary in (None, text_entry("etwas anderes")):
                with self.subTest(kind=kind, primary=primary):
                    fake = self.fake(kind, line="hallo welt\n", primary=primary)
                    code, popup = self.check()
                    self.assertEqual(code, 0)
                    self.assertTrue(popup.call_args.kwargs["copies"])
                    self.assertIn("ganze Zeile", popup.call_args.kwargs["notice"])
                    self.assertEqual((fake.content, fake.clipboard["data"]), ("hallo welt", NEW))

    def test_a_highlighted_line_is_replaced(self) -> None:
        for primary in ("hallo welt\n", "hallo welt\r\n"):
            fake = self.fake("niri", content="hallo welt\n", selection="hallo welt\n", primary=text_entry(primary))
            self.check()
            self.assertEqual(fake.content, NEW)

    def test_only_what_is_known_counts(self) -> None:
        """Without a line break, or without a readable primary selection, nothing changes."""
        fake = self.fake("niri", selection="hallo welt", primary=text_entry("etwas anderes"))
        self.check()
        self.assertEqual(fake.content, NEW)
        fake = self.fake("niri", content="hallo welt\n", selection="hallo welt\n")
        with mock.patch.object(WlClipboard, "highlighted", return_value=None):
            self.check()
        self.assertEqual(fake.content, NEW)

    def test_what_is_highlighted(self) -> None:
        fake = self.fake("niri", primary=text_entry("x"))
        clipboard = open_desktop().clipboard
        self.assertEqual(clipboard.highlighted(), "x")
        fake.write(primary=None)
        self.assertEqual(clipboard.highlighted(), "")
        fake.write(primary={"types": ["text/plain", SECRET_MARK], "data": "geheim"})
        self.assertIsNone(clipboard.highlighted())
        fake.write(broken=["wl-paste"])
        self.assertIsNone(clipboard.highlighted())


class ClipboardContentTests(DesktopTestCase):
    def test_files_come_before_plain_text_and_formatting_after_it(self) -> None:
        plain = ["text/plain;charset=utf-8", "text/plain", "UTF8_STRING"]
        for types, kept in (
            ([*plain, "text/uri-list", "x-special/gnome-copied-files"], "x-special/gnome-copied-files"),
            ([*plain, "text/uri-list"], "text/uri-list"),
            (["text/html", *plain, "image/png"], "text/plain;charset=utf-8"),  # no tags in a terminal
            (["text/html", "UTF8_STRING"], "UTF8_STRING"),
            ([*plain, "image/png"], "text/plain;charset=utf-8"),
            (["text/html", "image/png"], "image/png"),  # "copy image" in a browser
            (["text/html"], "text/html"),
        ):
            for kind in ("niri", "x11"):
                with self.subTest(types=types, kind=kind):
                    fake = self.fake(kind, clipboard={"types": types, "data": "x"}, selection="hallo welt")
                    self.assertEqual(open_desktop().clipboard.backup().mime_type, kept)
                    self.check()
                    self.assertIn(kept, fake.clipboard["types"])
                    self.assertEqual((fake.content, fake.clipboard["data"]), (NEW, "x"))

    def test_the_marker_is_kept_out_of_the_history(self) -> None:
        fake = self.fake("niri", selection="hallo welt")
        self.check()
        writes = [call for call in fake.calls if call.startswith("wl-copy")]
        self.assertEqual([("--sensitive" in call) for call in writes], [True, False, False, False])

    def test_an_old_wl_copy_works_without_it(self) -> None:
        fake = self.fake("niri", selection="hallo welt", old_wl_copy=True)
        self.check(kept_focus=False)  # needs the marker twice
        self.assertEqual((fake.content, fake.clipboard["data"]), (NEW, "alt"))
        self.assertEqual(sum("--sensitive" in call for call in fake.calls), 1)

    def test_only_the_own_marker_is_read_although_it_is_sensitive(self) -> None:
        fake = self.fake("niri")
        clipboard = open_desktop().clipboard
        self.assertTrue(clipboard.set_marker("MARKE"))
        self.assertIn(SECRET_MARK, fake.clipboard["types"])
        self.assertEqual(clipboard.text(), "MARKE")
        secret = {"types": ["text/plain", SECRET_MARK], "data": "geheim"}
        fake.write(clipboard=secret)
        self.assertEqual(clipboard.text(), "")
        clipboard.set_text("x")
        fake.write(clipboard=secret, calls=[])
        self.assertEqual(clipboard.text(), "")
        self.assertEqual(len(fake.calls), 1)  # with no marker around, it isn't even read

    def test_without_a_marker_old_content_is_not_taken_for_the_text(self) -> None:
        fake = self.fake("niri", selection="hallo welt", primary=text_entry("hallo welt"), broken=["wl-copy"])
        code, popup = self.check(answer=None)
        self.assertEqual((code, popup.call_args.args[0]), (0, "hallo welt"))
        self.assertTrue(popup.call_args.kwargs["copies"])
        self.assertFalse([call for call in fake.calls if call.startswith("wtype")])


class DelayTests(DesktopTestCase):
    def sleeps(self, **config: object) -> list[float]:
        """How long it waits between copying the correction and pasting it."""
        fake = self.fake("niri", selection="hallo welt")
        waited = []
        record = lambda s: waited.append(s) if fake.clipboard["data"] == NEW else None  # noqa: E731
        with mock.patch.object(desktop_cli.time, "sleep", side_effect=record):
            self.check(**config)
        self.assertEqual(fake.content, NEW)
        return waited

    def test_the_default_is_short_and_an_own_value_counts(self) -> None:
        default = ProofreadConfig.paste_delay_ms
        for delay_ms, expected in ((default, 0.04), (300, 0.3), (60, 0.06), (0, 0.04)):
            self.assertEqual(self.sleeps(paste_delay_ms=delay_ms), [expected, 0.0])

    def test_no_waiting_if_the_window_has_the_focus_already(self) -> None:
        desktop = mock.Mock()
        desktop.windows.focus_timeout_s = 0.4
        desktop.windows.active_id.return_value = 7
        with mock.patch.object(desktop_cli.time, "sleep") as sleep:
            self.assertTrue(desktop_cli._restore_focus(desktop, Window(7), 0.12))
            sleep.assert_not_called()
            desktop.windows.focus.assert_not_called()
            desktop.windows.active_id.side_effect = [8, None, 7]
            self.assertTrue(desktop_cli._restore_focus(desktop, Window(7), 0.12))
        self.assertEqual(desktop.windows.focus.call_count, 2)


def hunk(old: str, new: str, *, enabled: bool = True, start: int = 0) -> Hunk:
    return Hunk(0, start, start + len(old), old, new, "typo" if enabled else "rewrite", enabled)


class QuickTests(DesktopTestCase):
    """--mode quick replaces the text without a popup, if there is nothing to decide."""

    TEXT = "hallo welt"
    SAFE = (hunk("hallo", "Hallo"), hunk("welt", "Welt", start=6))

    def quick(
        self, *hunks: Hunk, meanwhile: Callable[[], object] = lambda: None, plan: dict | None = None, **options: object
    ) -> tuple[int, mock.Mock]:
        def loader(text: str, _config: ProofreadConfig) -> object:
            def load(_cancel: object, _on_progress: object) -> Checked:
                self.asked += 1
                meanwhile()
                return Checked(ProofreadPlan(text, "", list(hunks), **(plan or {})), "")

            return load

        self.asked = 0
        with mock.patch.object(desktop_cli, "check_loader", loader):
            return self.check("--mode", "quick", **options)

    def test_safe_changes_are_applied_without_a_popup(self) -> None:
        for kind in TOOLS:
            with self.subTest(kind):
                fake = self.fake(kind, selection=self.TEXT, content="Oh, hallo welt")
                code, popup = self.quick(*self.SAFE)
                self.assertEqual(code, 0)
                popup.assert_not_called()
                self.assertEqual((fake.content, fake.clipboard["data"]), ("Oh, Hallo Welt", "alt"))
                self.assertEqual(fake.notes, ["2 Korrekturen angewendet"])

    def test_one_change(self) -> None:
        fake = self.fake("niri", selection=self.TEXT)
        self.quick(self.SAFE[0])
        self.assertEqual(fake.notes, ["1 Korrektur angewendet"])

    def test_it_never_asks_for_the_focus(self) -> None:
        for active in (7, 8):
            fake = self.fake("niri", selection=self.TEXT, windows=[EDITOR, OTHER])
            self.quick(*self.SAFE, meanwhile=lambda: fake.write(active=active))  # noqa: B023
            self.assertFalse([call for call in fake.calls if "focus-window" in call])

    def test_nothing_to_change(self) -> None:
        fake = self.fake("niri", selection=self.TEXT)
        code, popup = self.quick()
        self.assertEqual((code, fake.notes), (0, ["Alles korrekt"]))
        popup.assert_not_called()
        self.assertEqual((fake.content, fake.clipboard["data"]), (self.TEXT, "alt"))

    def test_anything_to_decide_opens_the_popup_with_the_finished_check(self) -> None:
        off = hunk("welt", "Erde", start=6, enabled=False)
        for hunks, plan in (
            ((self.SAFE[0], off), {}),
            ((off,), {}),
            (self.SAFE, {"suspicious": True}),
            ((), {"suspicious": True}),
            ((), {"warning": "Nicht alles geprüft"}),
        ):
            with self.subTest(hunks=len(hunks), plan=plan):
                fake = self.fake("niri", selection=self.TEXT)
                code, popup = self.quick(*hunks, plan=plan)
                self.assertEqual(code, 0)
                load = popup.call_args.args[1]
                self.assertEqual(load(CancelToken(), lambda _progress: None).plan.hunks, list(hunks))
                self.assertEqual(self.asked, 1)
                self.assertEqual((fake.content, fake.clipboard["data"], fake.notes), (NEW, "alt", []))
                load(CancelToken(), lambda _progress: None)  # "check again" does ask again
                self.assertEqual(self.asked, 2)

    def test_a_popup_after_the_user_went_on_typing_only_copies(self) -> None:
        fake = self.fake("niri", selection=self.TEXT)
        self.quick(meanwhile=lambda: fake.write(selection="", content="ganz neu"), plan={"suspicious": True})
        self.assertEqual((fake.content, fake.clipboard["data"]), ("ganz neu", NEW))

    def test_cancelling_the_popup_goes_back_to_where_the_user_was(self) -> None:
        fake = self.fake("niri", selection=self.TEXT, windows=[EDITOR, OTHER])
        self.quick(meanwhile=lambda: fake.write(active=8), plan={"suspicious": True}, answer=None)
        self.assertEqual((fake.active, fake.content, fake.clipboard["data"]), (8, self.TEXT, "alt"))

    def test_a_text_that_changed_is_left_alone(self) -> None:
        for change, title in (
            ({"content": "hallo welt und", "selection": ""}, "Text gewechselt"),
            ({"selection": "hallo"}, "Text gewechselt"),
            ({"active": 8}, "Fokus gewechselt"),
        ):
            for kind in TOOLS:
                with self.subTest(change=change, kind=kind):
                    fake = self.fake(kind, selection=self.TEXT, windows=[EDITOR, OTHER])
                    code, popup = self.quick(*self.SAFE, meanwhile=lambda: fake.write(**change))  # noqa: B023
                    self.assertEqual(code, 0)
                    popup.assert_not_called()
                    self.assertEqual(fake.content, change.get("content", self.TEXT))
                    self.assertEqual(fake.clipboard["data"], "Hallo Welt")
                    self.assertIn(title, fake.notes[0])

    def test_what_the_user_copied_in_the_meantime_survives(self) -> None:
        fake = self.fake("niri", selection=self.TEXT)
        self.quick(*self.SAFE, meanwhile=lambda: fake.write(clipboard=text_entry("neu")))
        self.assertEqual((fake.content, fake.clipboard["data"]), ("Hallo Welt", "neu"))
        secret = {"types": ["text/plain", SECRET_MARK], "data": "geheim"}
        fake = self.fake("niri", selection=self.TEXT)
        self.quick(*self.SAFE, meanwhile=lambda: fake.write(clipboard=secret))
        self.assertEqual((fake.content, fake.clipboard), (self.TEXT, secret))
        self.assertIn("Passwort", fake.notes[0])

    def test_where_it_cant_replace_it_copies(self) -> None:
        terminal = {"selection": self.TEXT, "windows": [{**EDITOR, "app": "foot"}]}
        for kind, tools, state, keys_ in (
            ("sway", TOOLS["sway"], terminal, "Strg+Umschalt+V"),
            ("kde", ("wl-copy", "wl-paste"), {"primary": text_entry(self.TEXT)}, "Strg+V"),
            ("x11", ("xdotool", "xsel"), {"primary": text_entry(self.TEXT)}, "Strg+V"),
        ):
            with self.subTest(kind):
                fake = self.fake(kind, *tools, **state)
                code, popup = self.quick(*self.SAFE)
                self.assertEqual(code, 0)
                popup.assert_not_called()
                self.assertEqual((fake.content, fake.clipboard["data"]), (self.TEXT, "Hallo Welt"))
                self.assertEqual(fake.notes, [f"2 Korrekturen kopiert: Mit {keys_} einfügen."])

    def test_unknown_windows(self) -> None:
        """The same text is still highlighted, so it's the right place. It stays at hand, too."""
        fake = self.fake("gnome", "dotool", "wl-copy", "wl-paste", selection=self.TEXT)
        self.quick(*self.SAFE)
        self.assertEqual((fake.content, fake.clipboard["data"]), ("Hallo Welt", "Hallo Welt"))
        self.assertIn("2 Korrekturen angewendet", fake.notes[0])
        fake = self.fake("sway", active=None, selection=self.TEXT)  # could name it, but didn't
        self.quick(*self.SAFE)
        self.assertEqual(fake.content, self.TEXT)

    def test_errors_are_explained_and_change_nothing(self) -> None:
        def fail() -> None:
            raise RuntimeError("kaputt")

        fake = self.fake("niri", selection=self.TEXT)
        code, popup = self.quick(meanwhile=fail)
        self.assertEqual(code, 1)
        popup.assert_not_called()
        self.assertEqual((fake.content, fake.clipboard["data"]), (self.TEXT, "alt"))
        self.assertIn("kaputt", fake.notes[0])

    def test_with_a_real_server(self) -> None:
        stub = StubServer("Hallo Welt.")
        self.addCleanup(stub.close)
        fake = self.fake("niri", selection=self.TEXT)
        with (
            mock.patch.object(desktop_cli, "load_config", return_value=stub.config()),
            mock.patch.object(desktop_cli, "run_gtk_popup") as popup,
        ):
            self.assertEqual(desktop_cli.main(["--mode", "quick", "--settle-ms", "0"]), 0)
        popup.assert_not_called()
        self.assertEqual((fake.content, fake.clipboard["data"]), ("Hallo Welt.", "alt"))


class SocketTests(DesktopTestCase):
    """niri, Hyprland and Sway are asked through their socket, else through their tool."""

    def serve(self, path: Path, answer: Callable[[bytes], bytes | None]) -> list[bytes]:
        """A compositor's socket. `answer` gets what came so far; None waits for more."""
        requests: list[bytes] = []
        path.unlink(missing_ok=True)
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.addCleanup(listener.close)
        listener.bind(str(path))
        listener.listen()

        def run_server() -> None:
            while True:
                try:
                    connection = listener.accept()[0]
                except OSError:
                    return
                with connection:
                    data, reply = b"", None
                    while reply is None and (chunk := connection.recv(1024)):
                        data += chunk
                        reply = answer(data)
                    requests.append(data)
                    half = len(reply or b"") // 2  # an answer can arrive in pieces
                    with contextlib.suppress(OSError):
                        connection.sendall((reply or b"")[:half])
                        time.sleep(0.005)
                        connection.sendall((reply or b"")[half:])

        threading.Thread(target=run_server, daemon=True).start()
        return requests

    def tool_calls(self, fake: FakeDesktop) -> list[str]:
        return [call for call in fake.calls if call.split()[0] in ("niri", "hyprctl", "swaymsg")]

    ROWS = ({"id": 3, "app_id": "firefox", "pid": 1}, {"id": 4, "app_id": APP_ID, "pid": 5})

    def test_niri(self) -> None:
        def answer(data: bytes) -> bytes | None:
            if not data.endswith(b"\n"):
                return None
            request = json.loads(data)
            if request == "FocusedWindow":
                ok = {"FocusedWindow": self.ROWS[0]}
            else:
                ok = {"Windows": self.ROWS} if request == "Windows" else "Handled"
            return json.dumps({"Ok": ok}).encode() + b"\n"

        fake = self.fake("niri")
        requests = self.serve(fake.dir / "niri.sock", answer)
        desktop = open_desktop().windows
        self.assertEqual((desktop.active().id, desktop.active().app_id), (3, "firefox"))
        self.assertEqual(desktop.popups(), [(4, 5)])
        self.assertTrue(desktop.focus(3))
        self.assertEqual(self.tool_calls(fake), [])
        self.assertEqual(requests[0], b'"FocusedWindow"\n')
        self.assertEqual(json.loads(requests[-1]), {"Action": {"FocusWindow": {"id": 3}}})

    def test_niri_without_a_focused_window(self) -> None:
        fake = self.fake("niri")
        self.serve(fake.dir / "niri.sock", lambda _data: b'{"Ok":{"FocusedWindow":null}}\n')
        self.assertEqual(open_desktop().windows.active(), Window())
        self.assertEqual(self.tool_calls(fake), [])  # that is an answer, not a failure

    def test_hyprland(self) -> None:
        window = {"address": "0x3", "class": "firefox", "xwayland": True}
        for lua in (True, False):
            replies = {
                b"j/activewindow": json.dumps(window).encode(),
                b"j/clients": json.dumps([window, {"address": "0x4", "class": APP_ID, "pid": 5}]).encode(),
                b'dispatch hl.dsp.focus({ window = "address:0x3" })': b"ok" if lua else b"Invalid dispatcher",
                b"dispatch focuswindow address:0x3": b"error: syntax" if lua else b"ok",
            }
            with self.subTest(lua=lua):
                fake = self.fake("hyprland")
                requests = self.serve(fake.dir / "hypr/sig/.socket.sock", replies.get)
                desktop = open_desktop().windows
                self.assertEqual(desktop.active(), Window("0x3", "firefox", True))
                self.assertEqual(desktop.popups(), [("0x4", 5)])
                self.assertTrue(desktop.focus("0x3"))
                self.assertEqual(self.tool_calls(fake), [])
                self.assertEqual(len(requests), 3 if lua else 4)

    def test_sway(self) -> None:
        header = struct.Struct("=6sII")
        tree = {"id": 1, "nodes": [{"id": 3, "pid": 1, "app_id": "firefox", "focused": True}, {"id": 4, "pid": 5, "app_id": APP_ID}]}

        def answer(data: bytes) -> bytes | None:
            magic, length, kind = header.unpack_from(data)
            self.assertEqual(magic, b"i3-ipc")
            payload = data[header.size:]
            if len(payload) < length:
                return None
            reply = tree if kind == 4 else [{"success": payload == b"[con_id=3] focus"}]
            body = json.dumps(reply).encode()
            return header.pack(b"i3-ipc", len(body), kind) + body

        fake = self.fake("sway")
        self.serve(fake.dir / "sway.sock", answer)
        desktop = open_desktop().windows
        self.assertEqual(desktop.active(), Window(3, "firefox"))
        self.assertEqual(desktop.popups(), [(4, 5)])
        self.assertTrue(desktop.focus(3))
        self.assertFalse(desktop.focus(99))
        self.assertEqual(self.tool_calls(fake), [])

    def test_without_a_useful_answer_the_tool_is_asked(self) -> None:
        paths = {"niri": "niri.sock", "hyprland": "hypr/sig/.socket.sock", "sway": "sway.sock"}
        ids = {"niri": 8, "hyprland": "0x8", "sway": 8}
        garbage = (b"", b"\n", b"{kaputt\n", b'{"Err":"unknown"}\n', b"i3-ipc", b"i3-ipc" + b"\0" * 8)
        for kind, name in paths.items():
            # Hyprland answers in plain text, so there everything but "ok" is a refusal.
            for reply in (None, b"") if kind == "hyprland" else (None, *garbage):
                with self.subTest(kind=kind, reply=reply):
                    fake = self.fake(kind, windows=[EDITOR, OTHER])
                    if reply is not None:  # otherwise nobody listens on the socket
                        self.serve(fake.dir / name, lambda _data: reply)  # noqa: B023
                    desktop = open_desktop().windows
                    self.assertEqual(desktop.active().app_id, EDITOR["app"])
                    self.assertTrue(desktop.focus(ids[kind]))
                    self.assertEqual(fake.active, 8)

    def test_hyprland_with_broken_json(self) -> None:
        fake = self.fake("hyprland")
        self.serve(fake.dir / "hypr/sig/.socket.sock", lambda _data: b"{kaputt")
        self.assertEqual(open_desktop().windows.active().app_id, EDITOR["app"])

    def test_without_the_variable_the_tool_is_asked(self) -> None:
        for kind in ("niri", "hyprland", "sway"):
            fake = self.fake(kind)
            for name in ("NIRI_SOCKET", "HYPRLAND_INSTANCE_SIGNATURE", "SWAYSOCK"):
                os.environ.pop(name, None)
            self.assertEqual(open_desktop(kind).windows.active().app_id, EDITOR["app"])
            self.assertEqual(len(self.tool_calls(fake)), 1)

    def test_a_compositor_that_hangs_doesnt_block(self) -> None:
        fake = self.fake("niri")
        self.serve(fake.dir / "niri.sock", lambda _data: None)
        started = time.monotonic()
        with mock.patch.object(windows_module, "_SOCKET_TIMEOUT_S", 0.05):
            self.assertEqual(open_desktop().windows.active().id, 7)
        self.assertLess(time.monotonic() - started, 1)


class KeybindTests(DesktopTestCase):
    def test_every_desktop_gets_the_quick_shortcut(self) -> None:
        for target, shortcut in (
            ("niri", "Mod+Alt+P "), ("hyprland", "SUPER ALT, P, exec"), ("sway", "Mod4+Mod1+p exec"),
            ("kde", "Meta+Alt+P:"), ("gnome", "<Super><Alt>p"), ("x11", "Super+Alt+P:"),
        ):  # fmt: skip
            with self.subTest(target):
                self.fake("niri", "gsettings", gsettings={f"{keybinds._MEDIA_KEYS} custom-keybindings": "@as []"})
                text = keybinds.describe(target)
                self.assertIn(shortcut, text)
                self.assertRegex(text, '--mode"? "?quick')

    def test_every_desktop_gets_the_format_shortcuts(self) -> None:
        for target, format_keys, both_keys in (
            ("niri", "Mod+Ctrl+P ", "Mod+Ctrl+Shift+P "), ("hyprland", "SUPER CTRL, P, exec", "SUPER CTRL SHIFT, P, exec"),
            ("sway", "Mod4+Ctrl+p exec", "Mod4+Ctrl+Shift+p exec"), ("kde", "Meta+Strg+P:", "Meta+Strg+Umschalt+P:"),
            ("gnome", "<Super><Control>p", "<Super><Control><Shift>p"), ("x11", "Super+Ctrl+P:", "Super+Ctrl+Shift+P:"),
        ):  # fmt: skip
            with self.subTest(target):
                self.fake("niri", "gsettings", gsettings={f"{keybinds._MEDIA_KEYS} custom-keybindings": "@as []"})
                lines = keybinds.describe(target).splitlines()
                for keys, mode in ((format_keys, "format"), (both_keys, "both")):
                    if target == "gnome":  # the keys and the command are two settings
                        self.assertTrue(any(keys in line and f"proofread-{mode}/" in line for line in lines))
                    else:
                        self.assertRegex(next(line for line in lines if keys in line), f'--mode"? "?{mode}')

    def test_no_shortcut_is_used_twice(self) -> None:
        self.fake("niri")
        keys = [line.split()[0] for line in keybinds.describe("niri").splitlines() if "hotkey-overlay-title" in line]
        self.assertEqual((len(keys), len(set(keys))), (5, 5))

    def test_nix_uses_the_same_titles(self) -> None:
        text = (Path(__file__).parent.parent / "nix/keybinds.nix").read_text(encoding="utf-8")
        for mode, title in keybinds._ACTIONS:
            self.assertIn(f'mode = "{mode}";\n      title = "{title}";', text)


class DaemonTests(DesktopTestCase):
    """If proofread-daemon runs, it does the check."""

    def ask(self, reply: dict | None, *args: str, **env: str) -> tuple[mock.Mock, mock.Mock, int]:
        self.fake("niri", selection="hallo welt", clipboard=text_entry("hallo welt"))
        with (
            mock.patch.dict(os.environ, {"XDG_ACTIVATION_TOKEN": "abc", **env}),
            mock.patch.object(desktop_cli, "send_daemon_request", return_value=reply) as send,
        ):
            code, popup = self.check(*args)
        return send, popup, code

    def test_it_takes_over(self) -> None:
        for mode in ("selection", "field", "quick", "format", "both"):
            for status in ("accepted", "busy"):
                send, popup, code = self.ask({"ok": True, "status": status}, "--mode", mode)
                self.assertEqual(code, 0)
                popup.assert_not_called()
                send.assert_called_once_with(
                    {"command": "trigger", "mode": mode, "settle_ms": 0, "activation_token": "abc"}
                )

    def test_without_its_help_the_check_runs_here(self) -> None:
        for reply in (None, {"ok": False, "error": "no_display"}, {}):
            send, popup, code = self.ask(reply)
            send.assert_called_once()
            popup.assert_called_once()
            self.assertEqual(code, 0)

    def test_what_it_cant_know_is_never_sent(self) -> None:
        for args, env in (
            (("--mode", "clipboard"), {}),
            ((), {"PROOFREAD_NO_DAEMON": "1"}),
            ((), {"PROOFREAD_BASE_URL": "http://127.0.0.1:1/v1"}),
        ):
            send, popup, _code = self.ask({"ok": True}, *args, **env)
            send.assert_not_called()
            popup.assert_called_once()

    def test_it_uses_the_same_config(self) -> None:
        send, _popup, _code = self.ask({"ok": True}, "--config", "own.json")
        self.assertEqual(send.call_args.args[0]["config"], str(Path("own.json").absolute()))
        send, _popup, _code = self.ask({"ok": True}, PROOFREAD_CONFIG=__file__)
        self.assertEqual(send.call_args.args[0]["config"], __file__)

    def test_over_the_real_socket(self) -> None:
        self.fake("niri", selection="hallo welt")
        running = Daemon(preload=False)
        running.open()
        self.addCleanup(running.close)
        with mock.patch.object(desktop_cli, "run_gtk_popup") as popup:
            self.assertEqual(desktop_cli.main(["--mode", "field", "--settle-ms", "0"]), 0)
        popup.assert_not_called()
        argv, token = running._jobs.get(timeout=5)
        self.assertEqual((argv, token), (["--mode", "field", "--settle-ms", "0"], ""))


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
