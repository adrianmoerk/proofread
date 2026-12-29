"""proofread-daemon: its socket, its answers, and what clients do without it."""

from __future__ import annotations

import contextlib
import io
import json
import os
from pathlib import Path
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

from proofread import daemon, desktop_cli
from proofread.client import CompletionResult
from proofread.daemon import Daemon, DaemonError, is_daemon_running, send_daemon_request
from tests.stub_server import StubServer

SOURCE = Path(__file__).parent.parent / "src"


def wait_until(condition: object, seconds: float = 5.0) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.005)
    return False


class DaemonTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.socket = self.dir / "proofread-daemon.sock"
        self.config = self.dir / "config.json"
        env = {"XDG_RUNTIME_DIR": str(self.dir), "PROOFREAD_CONFIG": str(self.config), "PATH": os.environ["PATH"]}
        self.enterContext(mock.patch.dict(os.environ, env, clear=True))

    def write_config(self, **settings: object) -> None:
        self.config.write_text(json.dumps(settings), encoding="utf-8")

    def start(self) -> Daemon:
        running = Daemon(preload=False)
        running.open()
        thread = threading.Thread(target=running.serve_forever, daemon=True)
        thread.start()

        def end() -> None:
            running.stop()
            running.close()
            thread.join(5)
            self.assertFalse(thread.is_alive())

        self.addCleanup(end)
        self.thread = thread
        return running

    def abandoned_socket(self) -> None:
        with socket.socket(socket.AF_UNIX) as crashed:
            crashed.bind(str(self.socket))


class SocketTests(DaemonTestCase):
    def test_only_the_user_can_open_it_and_it_goes_away_again(self) -> None:
        running = self.start()
        mode = self.socket.lstat().st_mode
        self.assertTrue(stat.S_ISSOCK(mode))
        self.assertEqual(stat.S_IMODE(mode), 0o600)
        self.assertTrue(is_daemon_running())
        running.stop()
        running.close()
        self.assertFalse(self.socket.exists())
        self.assertFalse(is_daemon_running())

    def test_the_socket_of_a_crashed_daemon_is_replaced(self) -> None:
        self.abandoned_socket()
        self.assertFalse(is_daemon_running())
        self.start()
        self.assertTrue(is_daemon_running())

    def test_a_second_daemon_leaves_the_first_alone(self) -> None:
        self.start()
        with self.assertRaisesRegex(DaemonError, "läuft schon"):
            Daemon(preload=False).open()
        self.assertTrue(is_daemon_running())

    def test_a_listener_without_our_lock_is_left_alone_too(self) -> None:
        with socket.socket(socket.AF_UNIX) as other:
            other.bind(str(self.socket))
            other.listen()
            with self.assertRaisesRegex(DaemonError, "anderes Programm"):
                Daemon(preload=False).open()
            self.assertTrue(self.socket.exists())

    def test_a_file_that_isnt_a_socket_is_never_deleted(self) -> None:
        self.socket.write_text("wichtig", encoding="utf-8")
        with self.assertRaisesRegex(DaemonError, "kein Socket"):
            Daemon(preload=False).open()
        self.assertEqual(self.socket.read_text(encoding="utf-8"), "wichtig")

    def test_closing_keeps_the_socket_of_a_successor(self) -> None:
        running = self.start()
        self.socket.rename(self.dir / "old")  # so that the inode can't be used again
        self.abandoned_socket()
        running.close()
        self.assertTrue(self.socket.exists())

    def test_another_users_listener_is_not_trusted(self) -> None:
        self.start()
        with mock.patch.object(daemon, "_peer_uid", return_value=os.getuid() + 1):
            self.assertIsNone(send_daemon_request({"command": "check", "text": "geheim"}))
        self.assertTrue(is_daemon_running())

    def test_without_a_runtime_directory(self) -> None:
        with mock.patch.dict(os.environ, {"XDG_RUNTIME_DIR": ""}):
            self.assertIn(str(os.getuid()), daemon.default_socket_path().name)


class ProtocolTests(DaemonTestCase):
    def test_ping(self) -> None:
        self.start()
        reply = send_daemon_request({"command": "ping"})
        self.assertEqual((reply["ok"], reply["pid"], reply["gtk"]), (True, os.getpid(), False))

    def test_shutdown_answers_first(self) -> None:
        self.start()
        self.assertEqual(send_daemon_request({"command": "shutdown"}), {"ok": True})
        self.thread.join(5)
        self.assertFalse(self.thread.is_alive())

    def test_one_connection_can_ask_several_times_and_survives_nonsense(self) -> None:
        self.start()
        with socket.socket(socket.AF_UNIX) as client:
            client.settimeout(5)
            client.connect(str(self.socket))
            client.sendall(b'kaputt\n\n[]\n{"command": "tanzen"}\n{"command": "check"}\n{"command": "ping"}\n')
            with client.makefile("rb") as replies:
                answers = [json.loads(replies.readline()) for _ in range(5)]
        self.assertEqual([a.get("error") for a in answers], ["bad_request"] * 4 + [None])

    def test_endless_lines_are_refused(self) -> None:
        self.start()
        with mock.patch.object(daemon, "_MAX_LINE", 100):
            self.assertEqual(send_daemon_request({"command": "ping", "x": "y" * 80})["error"], "too_long")
        self.assertTrue(is_daemon_running())

    def test_a_silent_daemon_doesnt_hold_the_client(self) -> None:
        with socket.socket(socket.AF_UNIX) as deaf:
            deaf.bind(str(self.socket))
            deaf.listen()
            self.assertIsNone(send_daemon_request({"command": "ping"}, timeout=0.05))

    def test_a_bug_is_reported_to_the_client(self) -> None:
        self.start()
        with mock.patch.object(Daemon, "_ping", side_effect=ZeroDivisionError("oh")), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(send_daemon_request({"command": "ping"}), {"ok": False, "error": "internal", "message": "oh"})


class CheckTests(DaemonTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.server = StubServer("Hallo Welt.")
        self.addCleanup(self.server.close)
        self.settings = {"endpoints": [{"name": "stub", "base_url": f"http://127.0.0.1:{self.server.port}/v1", "model": "m"}]}
        self.write_config(**self.settings)

    def test_the_answer_is_the_same_as_proofread_json(self) -> None:
        self.start()
        reply = send_daemon_request({"command": "check", "text": "hallo welt"})
        self.assertEqual((reply["ok"], reply["original"], reply["result"]), (True, "hallo welt", "Hallo Welt."))
        self.assertEqual((reply["endpoint"], reply["model"]), ("stub", "gemma-4-e2b"))
        self.assertTrue(all("orig_start" in hunk for hunk in reply["hunks"]))

    def test_an_empty_text_needs_no_server(self) -> None:
        self.start()
        self.assertEqual(send_daemon_request({"command": "check", "text": " \n"})["result"], " \n")
        self.assertEqual(self.server.requests, [])

    def test_preset_for_one_request(self) -> None:
        self.start()
        with mock.patch(
            "proofread.client.proofread_with_fallback", return_value=CompletionResult("hi", "stub", "m")
        ) as asked:
            for preset in ("en", None):
                self.assertTrue(send_daemon_request({"command": "check", "text": "hi", "preset": preset})["ok"])
        self.assertEqual([call.args[1].prompt_preset for call in asked.call_args_list], ["en", "de-en"])
        self.assertIn("English text", asked.call_args_list[0].args[1].system_prompt)
        self.assertEqual(send_daemon_request({"command": "check", "text": "x", "preset": "fr"})["error"], "bad_request")

    def test_errors_name_their_kind(self) -> None:
        self.start()
        self.assertEqual(send_daemon_request({"command": "check", "text": "x" * 4000})["error"], "too_long")
        self.assertEqual(send_daemon_request({"command": "check", "text": 5})["error"], "bad_request")
        self.assertEqual(send_daemon_request({"command": "check", "text": "x", "config": "a.json"})["error"], "bad_request")
        self.server.close()
        reply = send_daemon_request({"command": "check", "text": "hallo"})
        self.assertFalse(reply["ok"])
        self.assertTrue(reply["message"])

    def test_the_config_is_read_again_only_after_a_change(self) -> None:
        from proofread import config

        self.start()
        ask = {"command": "check", "text": "hallo welt"}
        self.assertTrue(send_daemon_request(ask)["ok"])
        with mock.patch.object(config, "load_config", wraps=config.load_config) as load:
            send_daemon_request(ask)
            load.assert_not_called()
            self.write_config(**self.settings, max_input_chars=3)
            self.assertEqual(send_daemon_request(ask)["error"], "too_long")
            load.assert_called_once()
            self.config.write_text("{kaputt", encoding="utf-8")
            self.assertEqual(send_daemon_request(ask)["error"], "config")
            self.write_config(**self.settings)
            self.assertTrue(send_daemon_request(ask)["ok"])

    def test_an_own_instruction_file_is_always_current(self) -> None:
        prompt = self.dir / "prompt.txt"
        self.write_config(**self.settings, system_prompt_file=str(prompt))
        cache = daemon.ConfigCache()
        for text in ("Nur Kommas.", "Nur Punkte."):
            prompt.write_text(text, encoding="utf-8")
            self.assertEqual(cache.load().system_prompt, text)


class TriggerTests(DaemonTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.write_config(desktop="sway")
        os.environ["WAYLAND_DISPLAY"] = "none"
        self.calls: list[tuple[list[str], str | None]] = []
        self.gate = threading.Event()
        self.gate.set()
        self.nested: object = "not asked"

        def check(argv: list[str]) -> int:
            self.calls.append((argv, os.environ.get("XDG_ACTIVATION_TOKEN")))
            self.nested = send_daemon_request({"command": "ping"})
            self.gate.wait(5)
            return 0

        self.main = self.enterContext(mock.patch.object(desktop_cli, "main", side_effect=check))

    def trigger(self, **fields: object) -> dict:
        return send_daemon_request({"command": "trigger", **fields})

    def test_it_runs_the_desktop_check_with_the_token(self) -> None:
        self.start()
        with mock.patch.dict(sys.modules, {"gi.repository.Gtk": None}):
            self.assertEqual(self.trigger(mode="field", activation_token="abc", settle_ms=25)["status"], "accepted")
            self.assertTrue(wait_until(lambda: self.calls))
        self.assertEqual(self.calls, [(["--mode", "field", "--settle-ms", "25"], "abc")])
        # The check must not hand its work to the daemon it runs in.
        self.assertTrue(wait_until(lambda: self.nested is None))
        self.assertTrue(wait_until(lambda: "XDG_ACTIVATION_TOKEN" not in os.environ))

    def test_the_client_takes_its_own_token_along(self) -> None:
        with mock.patch.object(daemon, "_connect", side_effect=OSError), mock.patch.object(daemon, "_line") as line:
            with mock.patch.dict(os.environ, {"XDG_ACTIVATION_TOKEN": "mine"}):
                self.trigger()
        line.assert_not_called()
        self.start()
        real, sent = daemon._line, []
        with (
            mock.patch.object(daemon, "_line", side_effect=lambda message: sent.append(message) or real(message)),
            mock.patch.dict(os.environ, {"XDG_ACTIVATION_TOKEN": "mine"}),
        ):
            self.trigger(mode="selection")
        self.assertEqual(sent[0]["activation_token"], "mine")

    def test_a_second_trigger_shows_the_open_window(self) -> None:
        self.gate.clear()
        self.start()
        shown = self.enterContext(mock.patch.object(desktop_cli, "show_running_check"))
        self.assertEqual(self.trigger()["status"], "accepted")
        self.assertEqual(self.trigger()["status"], "busy")
        self.assertTrue(wait_until(lambda: shown.called))
        shown.assert_called_once_with("sway")
        self.gate.set()
        self.assertTrue(wait_until(lambda: self.trigger()["status"] == "accepted"))
        self.assertTrue(wait_until(lambda: len(self.calls) == 2))

    def test_a_failing_check_doesnt_end_the_daemon(self) -> None:
        self.main.side_effect = [RuntimeError("kaputt"), 0]
        self.start()
        with mock.patch("proofread.desktop.run.notify") as notify, contextlib.redirect_stderr(io.StringIO()):
            self.trigger()
            self.assertTrue(wait_until(lambda: notify.called))
        self.assertTrue(wait_until(lambda: self.trigger()["status"] == "accepted"))
        self.assertTrue(wait_until(lambda: self.main.call_count == 2))

    def test_what_it_cant_do_is_left_to_the_client(self) -> None:
        self.start()
        self.assertEqual(self.trigger(mode="tanzen")["error"], "bad_request")
        self.assertEqual(self.trigger(settle_ms=-1)["error"], "bad_request")
        with mock.patch.object(desktop_cli, "build_parser") as parser:
            parser.return_value.parse_args.side_effect = SystemExit(2)
            self.assertEqual(self.trigger(mode="quick")["error"], "unsupported_mode")
        del os.environ["WAYLAND_DISPLAY"]
        self.assertEqual(self.trigger()["error"], "no_display")
        self.assertEqual(self.calls, [])


class ClientWithoutDaemonTests(DaemonTestCase):
    def test_every_request_says_quickly_that_nobody_is_there(self) -> None:
        for prepare in (lambda: None, self.abandoned_socket):
            prepare()
            started = time.monotonic()
            for command in ("ping", "trigger", "check", "shutdown"):
                self.assertIsNone(send_daemon_request({"command": command, "text": "x"}))
            self.assertFalse(is_daemon_running())
            self.assertLess(time.monotonic() - started, 1.0)

    def test_a_daemon_that_dies_while_it_answers(self) -> None:
        for half in (b"", b'{"ok": tr'):
            with self.subTest(half), socket.socket(socket.AF_UNIX) as dying:
                dying.bind(str(self.socket))
                dying.listen()

                def answer() -> None:
                    connection, _ = dying.accept()
                    with connection:
                        connection.recv(1000)
                        connection.sendall(half)

                thread = threading.Thread(target=answer)
                thread.start()
                self.assertIsNone(send_daemon_request({"command": "ping"}))
                thread.join()
                self.socket.unlink()


class ProcessTests(DaemonTestCase):
    """The real program, without a display."""

    def launch(self, *args: str) -> subprocess.Popen:
        process = subprocess.Popen(
            [sys.executable, "-m", "proofread.daemon", *args], env={**os.environ, "PYTHONPATH": str(SOURCE)},
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )  # fmt: skip
        self.addCleanup(process.communicate)
        self.addCleanup(process.kill)
        return process

    def test_signals_end_it_cleanly(self) -> None:
        for number in (signal.SIGTERM, signal.SIGINT):
            with self.subTest(number):
                process = self.launch()
                self.assertTrue(wait_until(is_daemon_running))
                process.send_signal(number)
                _, err = process.communicate(timeout=10)
                self.assertEqual((process.returncode, err), (0, ""))
                self.assertFalse(self.socket.exists())

    def test_after_a_crash_the_next_one_starts(self) -> None:
        process = self.launch()
        self.assertTrue(wait_until(is_daemon_running))
        process.kill()
        process.wait(10)
        self.assertTrue(self.socket.exists())
        self.launch()
        self.assertTrue(wait_until(is_daemon_running))

    def test_status_and_stop(self) -> None:
        def ask(*args: str) -> tuple[int, str]:
            out = io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                return daemon.main(list(args)), out.getvalue()

        self.assertEqual(ask("--status")[0], 1)
        self.assertEqual(ask("--stop")[0], 1)
        process = self.launch()
        self.assertTrue(wait_until(is_daemon_running))
        self.assertEqual(ask("--status"), (0, f"proofread-daemon läuft (PID {process.pid}).\n"))
        code, out = ask()  # a second one
        self.assertEqual(code, 1)
        self.assertIn("läuft schon", out)
        self.assertEqual(ask("--stop")[0], 0)
        self.assertEqual(process.wait(10), 0)


if __name__ == "__main__":
    unittest.main()
