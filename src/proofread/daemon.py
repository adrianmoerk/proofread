"""proofread-daemon: keeps Python, GTK and the config loaded, so that the popup opens at once.

It listens on a Unix socket that only its user can open. Every line is a JSON object, and
so is every reply: {"ok": true, ...} or {"ok": false, "error": KIND, "message": TEXT}.

  {"command": "ping"}
  {"command": "trigger", "mode": "selection"}  also "field", "quick", "format" and
      "both". Optional:
      "activation_token", "settle_ms", "config". The reply comes at once, with the status
      "accepted", or "busy" if a check is open already, which then comes to the front.
  {"command": "check", "text": "..."}  Optional: "preset", "include_rewrites", "config".
      The reply has the same keys as the output of `proofread --json`.
  {"command": "shutdown"}

Clients call send_daemon_request(). It returns None if no daemon answers, and then they do
the work themselves. So do they after an error like "no_display" or "unsupported_mode".

Only the light modules are imported up here, because every client imports this file.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
from pathlib import Path
import queue
import signal
import socket
import stat
import struct
import sys
import tempfile
import threading
import traceback
from typing import TYPE_CHECKING, Any, Callable, Iterator, TextIO

try:
    import fcntl
except ImportError:  # Windows, where only the client part below is imported
    fcntl = None  # type: ignore[assignment]

if TYPE_CHECKING:
    from .config import ProofreadConfig

TRIGGER_MODES = ("selection", "field", "quick", "format", "both")
_TOKEN = "XDG_ACTIVATION_TOKEN"
_MAX_LINE = 4 * 1024 * 1024
_CONNECT_TIMEOUT_S = 0.5
_REPLY_TIMEOUT_S = 2.0
# A model that is still loading takes its time, and so does a long text on the CPU.
_CHECK_TIMEOUT_S = 240.0
# How long a connected client may stay silent.
_IDLE_TIMEOUT_S = 30.0

# Set while a thread works on a trigger: the code it runs must not ask the daemon again.
_inside = threading.local()


class DaemonError(RuntimeError):
    """The daemon can't start; the message says why."""


class RequestError(Exception):
    """A request that can't be answered. `kind` is for programs, the message for people."""

    def __init__(self, kind: str, message: str) -> None:
        super().__init__(message)
        self.kind = kind


# ---------------------------------------------------------------- client


def default_socket_path() -> Path:
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    if runtime:
        return Path(runtime) / "proofread-daemon.sock"
    return Path(tempfile.gettempdir()) / f"proofread-daemon-{os.getuid()}.sock"


def _peer_uid(connection: socket.socket) -> int:
    credentials = connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
    return struct.unpack("3i", credentials)[1]


def _connect(path: Path) -> socket.socket:
    """Raises OSError if nobody listens there, or if another user does."""
    connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        connection.settimeout(_CONNECT_TIMEOUT_S)
        connection.connect(str(path))
        if _peer_uid(connection) != os.getuid():
            raise PermissionError(f"{path} belongs to another user")
    except BaseException:
        connection.close()
        raise
    return connection


def send_daemon_request(
    payload: dict[str, Any], socket_path: Path | str | None = None, timeout: float | None = None
) -> dict[str, Any] | None:
    """Ask the daemon. None: it isn't running or didn't answer, so do the work here.

    A trigger takes the activation token of this process along, unless it has its own.
    """
    if getattr(_inside, "trigger", False) or fcntl is None:  # there is no daemon on Windows
        return None
    if payload.get("command") == "trigger" and "activation_token" not in payload and os.environ.get(_TOKEN):
        payload = {**payload, "activation_token": os.environ[_TOKEN]}
    if timeout is None:
        timeout = _CHECK_TIMEOUT_S if payload.get("command") == "check" else _REPLY_TIMEOUT_S
    try:
        with _connect(Path(socket_path) if socket_path else default_socket_path()) as connection:
            connection.settimeout(timeout)
            connection.sendall(_line(payload))
            with connection.makefile("rb") as replies:
                reply = json.loads(replies.readline())
    except (OSError, ValueError):  # ValueError: it stopped in the middle of its answer
        return None
    return reply if isinstance(reply, dict) else None


def is_daemon_running(socket_path: Path | str | None = None) -> bool:
    reply = send_daemon_request({"command": "ping"}, socket_path, timeout=_CONNECT_TIMEOUT_S)
    return reply is not None and reply.get("ok") is True


def _line(message: dict[str, Any]) -> bytes:
    # ASCII, so that half a surrogate pair in a text can't break the encoding.
    return json.dumps(message).encode("ascii") + b"\n"


# ---------------------------------------------------------------- daemon


class ConfigCache:
    """Reads a config again only if its file changed."""

    def __init__(self) -> None:
        self._known: dict[Path, tuple[object, ProofreadConfig]] = {}
        self._lock = threading.Lock()

    def load(self, override: Path | None = None) -> ProofreadConfig:
        from .config import config_path, load_config
        from .prompts import CUSTOM

        path = config_path(override)
        try:
            info = path.stat()
            version: object = (info.st_mtime_ns, info.st_size, info.st_ino)
        except OSError:
            version = None
        with self._lock:
            known = self._known.get(path)
        if known is not None and known[0] == version:
            return known[1]
        config = load_config(override)
        # An own instruction can be in another file, which may change on its own. And that
        # a named config is missing is an error every time.
        if config.prompt_preset != CUSTOM and version is not None:
            with self._lock:
                self._known[path] = (version, config)
        return config


def _has_display() -> bool:
    return bool(os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DISPLAY"))


@contextlib.contextmanager
def _activation_token(token: str) -> Iterator[None]:
    """Allow the window that opens in here to take the focus.

    GTK reads the variable only once, when it is loaded. After that, the window itself has
    to be told, as soon as it is there.
    """
    os.environ.pop(_TOKEN, None)
    if not token:
        yield
        return
    if sys.modules.get("gi.repository.Gtk") is None:
        os.environ[_TOKEN] = token
        try:
            yield
        finally:
            os.environ.pop(_TOKEN, None)  # it is only good for one window
        return

    from gi.repository import GLib, Gtk

    windows = Gtk.Window.get_toplevels()
    waiting = [token]

    def pass_on() -> bool:
        for window in list(windows):
            if waiting and window.get_mapped():
                window.set_startup_id(waiting.pop())
        return False

    def changed(_windows: object, _position: int, _removed: int, added: int) -> None:
        if added and waiting:  # the new window isn't finished yet, so a moment later
            GLib.idle_add(pass_on, priority=GLib.PRIORITY_HIGH)

    handler = windows.connect("items-changed", changed)
    try:
        yield
    finally:
        windows.disconnect(handler)


class Daemon:
    """The socket has its own threads. GTK only works in one, so checks with a popup run
    in the thread that calls serve_forever(), one at a time."""

    def __init__(
        self, socket_path: Path | str | None = None, *, config: Path | None = None, preload: bool = True
    ) -> None:
        self.path = Path(socket_path) if socket_path else default_socket_path()
        self.gtk_ready = False
        self._config_override = config
        self._preload = preload
        self._configs = ConfigCache()
        self._listener: socket.socket | None = None
        self._lock_file: TextIO | None = None
        self._identity: tuple[int, int] | None = None
        # None ends serve_forever(). SimpleQueue, because a signal handler may use it.
        self._jobs: queue.SimpleQueue[tuple[list[str], str] | None] = queue.SimpleQueue()
        self._wake: Callable[[], object] = lambda: None
        self._busy = threading.Lock()
        self._stopping = threading.Event()

    # ----- socket -----

    def open(self) -> None:
        """Listen. Raises DaemonError if another daemon does already."""
        try:
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            self._take_lock()
            self._remove_stale_socket()
            listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            old_umask = os.umask(0o177)  # so that the socket is never open to others
            try:
                listener.bind(str(self.path))
            except BaseException:
                listener.close()
                raise
            finally:
                os.umask(old_umask)
            self._listener = listener
            info = os.lstat(self.path)
            self._identity = (info.st_dev, info.st_ino)
            listener.listen(16)
        except BaseException as exc:
            self.close()
            if isinstance(exc, OSError):
                raise DaemonError(f"{self.path}: {exc.strerror or exc}") from exc
            raise
        threading.Thread(target=self._accept, args=(listener,), daemon=True).start()

    def _take_lock(self) -> None:
        """Two daemons that start together must not remove each other's socket."""
        path = self.path.with_name(self.path.name + ".lock")
        lock = os.fdopen(os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600), "r+")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            lock.close()
            raise DaemonError(f"proofread-daemon läuft schon ({self.path}).") from None
        self._lock_file = lock

    def _remove_stale_socket(self) -> None:
        """A daemon that crashed leaves its socket behind. Anything else there stays."""
        try:
            info = os.lstat(self.path)
        except FileNotFoundError:
            return
        if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid():
            raise DaemonError(f"{self.path} ist kein Socket von dir und bleibt deshalb liegen.")
        try:
            _connect(self.path).close()
        except ConnectionRefusedError:
            self.path.unlink(missing_ok=True)
        else:
            raise DaemonError(f"Unter {self.path} antwortet schon ein anderes Programm.")

    def close(self) -> None:
        """Remove the socket, unless it is another daemon's by now."""
        self._stopping.set()
        listener, self._listener = self._listener, None
        if listener is not None:
            try:
                listener.shutdown(socket.SHUT_RDWR)  # wakes accept(), which close() doesn't
            except OSError:
                pass
            listener.close()
        identity, self._identity = self._identity, None
        if identity is not None:
            try:
                info = os.lstat(self.path)
                if (info.st_dev, info.st_ino) == identity:
                    self.path.unlink()
            except FileNotFoundError:
                pass
        lock, self._lock_file = self._lock_file, None
        if lock is not None:
            lock.close()

    def _accept(self, listener: socket.socket) -> None:
        while not self._stopping.is_set():
            try:
                connection, _address = listener.accept()
            except OSError:
                if self._stopping.wait(0.1):  # not closed, but for example out of files
                    return
                continue
            threading.Thread(target=self._talk, args=(connection,), daemon=True).start()

    def _talk(self, connection: socket.socket) -> None:
        try:
            with connection:
                if _peer_uid(connection) != os.getuid():
                    return
                connection.settimeout(_IDLE_TIMEOUT_S)
                with connection.makefile("rb") as requests:
                    for line in _lines(requests):
                        reply, afterwards = self._answer(line)
                        connection.sendall(_line(reply))
                        if afterwards is not None:
                            afterwards()
        except OSError:
            pass  # the client left

    def _answer(self, line: bytes | None) -> tuple[dict[str, Any], Callable[[], None] | None]:
        """The reply, and what to do once it is sent."""
        try:
            if line is None:
                raise RequestError("too_long", "Die Anfrage ist zu lang.")
            try:
                request = json.loads(line)
            except ValueError as exc:
                raise RequestError("bad_request", f"Kein gültiges JSON: {exc}") from exc
            if not isinstance(request, dict):
                raise RequestError("bad_request", "Eine Anfrage muss ein JSON-Objekt sein.")
            command = request.get("command")
            if command == "ping":
                return self._ping(), None
            if command == "check":
                return self._check(request), None
            if command == "trigger":
                return self._trigger(request)
            if command == "shutdown":
                return {"ok": True}, self.stop
            raise RequestError("bad_request", f"Unbekannter Befehl: {command!r}")
        except RequestError as exc:
            return {"ok": False, "error": exc.kind, "message": str(exc)}, None
        except Exception as exc:  # a bug must not leave the client without an answer
            traceback.print_exc()
            return {"ok": False, "error": "internal", "message": str(exc)}, None

    # ----- commands -----

    def _ping(self) -> dict[str, Any]:
        from . import __version__

        return {"ok": True, "pid": os.getpid(), "version": __version__, "gtk": self.gtk_ready}

    def _config(self, request: dict[str, Any]) -> Path | None:
        """The config to use. The client's working directory is another one."""
        value = _field(request, "config", str, "")
        if value and not os.path.isabs(value):
            raise RequestError("bad_request", "„config“ muss ein absoluter Pfad sein.")
        return Path(value) if value else self._config_override

    def _check(self, request: dict[str, Any]) -> dict[str, Any]:
        from dataclasses import replace

        from .client import ProofreadClientError, proofread_with_fallback
        from .config import ConfigError
        from .messages import error_text
        from .prompts import CUSTOM, PRESETS
        from .review import plan_for

        if "text" not in request:
            raise RequestError("bad_request", "Es fehlt „text“.")
        text = _field(request, "text", str, "")
        preset = _field(request, "preset", str, "")
        include_rewrites = _field(request, "include_rewrites", bool, False)
        try:
            cfg = self._configs.load(self._config(request))
        except ConfigError as exc:
            raise RequestError("config", str(exc)) from exc
        if preset and preset != cfg.prompt_preset:
            if preset not in PRESETS:
                known = ", ".join((*PRESETS, CUSTOM))
                raise RequestError("bad_request", f"„preset“ kennt „{preset}“ nicht. Möglich sind: {known}.")
            cfg = replace(cfg, prompt_preset=preset, system_prompt=PRESETS[preset])
        if not text.strip():
            return {"ok": True, "original": text, "result": text, "hunks": [], "endpoint": None}
        if len(text) > cfg.max_input_chars:
            raise RequestError("too_long", f"Eingabe zu lang ({len(text)} Zeichen, Limit {cfg.max_input_chars}).")
        if not cfg.endpoints:
            raise RequestError("config", "In config.json steht kein Server (endpoints).")
        try:
            completion = proofread_with_fallback(text, cfg)
        except ProofreadClientError as exc:
            advice = error_text(exc)
            hint = f"\n{advice.body} {advice.command}" if advice.command else ""
            raise RequestError(exc.kind, f"{exc}{hint}") from exc
        plan = plan_for(text, completion)
        if include_rewrites and not plan.suspicious:
            for hunk in plan.hunks:
                if hunk.reason != "protected":
                    hunk.enabled = True
        reply: dict[str, Any] = {
            "ok": True,
            **plan.to_dict(),
            "endpoint": completion.endpoint_name,
            "model": completion.model,
        }
        if completion.partial:
            reply["partial"] = True
        if completion.warning:
            reply["completion_warning"] = completion.warning
            reply["warning"] = f"{plan.warning}\n{completion.warning}" if plan.warning else completion.warning
        return reply

    def _trigger(self, request: dict[str, Any]) -> tuple[dict[str, Any], Callable[[], None] | None]:
        mode = _field(request, "mode", str, "selection")
        token = _field(request, "activation_token", str, "")
        settle_ms = _field(request, "settle_ms", int, None)
        config = self._config(request)
        if mode not in TRIGGER_MODES:
            raise RequestError("bad_request", f"„mode“ kennt „{mode}“ nicht. Möglich: {', '.join(TRIGGER_MODES)}.")
        if not _has_display():
            raise RequestError("no_display", "Der Daemon wurde außerhalb der grafischen Sitzung gestartet.")
        argv = ["--mode", mode]
        if settle_ms is not None:
            argv += ["--settle-ms", str(settle_ms)]
        if config is not None:
            argv += ["--config", str(config)]

        from . import desktop_cli

        try:
            desktop_cli.build_parser().parse_args(argv)
        except SystemExit:
            raise RequestError("unsupported_mode", f"proofread-desktop kennt --mode {mode} nicht.") from None
        if self._stopping.is_set():
            raise RequestError("stopping", "Der Daemon wird gerade beendet.")
        if not self._busy.acquire(blocking=False):
            return {"ok": True, "status": "busy"}, lambda: self._show_running(config)
        self._jobs.put((argv, token))
        self._wake()
        return {"ok": True, "status": "accepted"}, None

    def _show_running(self, config: Path | None) -> None:
        from .config import ConfigError
        from .desktop_cli import show_running_check

        try:
            desktop = self._configs.load(config).desktop
        except ConfigError:
            desktop = "auto"
        show_running_check(desktop)

    # ----- main thread -----

    def serve_forever(self) -> None:
        """Run the checks that open a window, until stop() is called."""
        self._warm_up()
        while (job := self._next_job()) is not None:
            argv, token = job
            try:
                self._run_trigger(argv, token)
            except Exception as exc:
                traceback.print_exc()
                from .desktop.run import notify

                notify("Schreibprüfung nicht möglich", str(exc), urgency="critical", timeout_ms=6000)
            finally:
                self._busy.release()

    def stop(self) -> None:
        """End serve_forever(), and an open popup like a cancelled one. Safe in signal handlers."""
        self._stopping.set()
        self._jobs.put(None)
        self._wake()
        if "gi.repository.Gtk" in sys.modules:
            from gi.repository import Gio, GLib

            def quit_popup() -> bool:
                app = Gio.Application.get_default()
                if app is not None:
                    app.quit()
                return False

            GLib.idle_add(quit_popup)

    def _warm_up(self) -> None:
        """Import now what the first request would otherwise wait for."""
        from . import client, desktop_cli, diff_guard, messages  # noqa: F401
        from .config import ConfigError
        from .popup import preload_gtk

        try:
            self._configs.load(self._config_override)
        except ConfigError as exc:
            print(f"proofread-daemon: {exc}", file=sys.stderr)  # it may be repaired later
        if self._preload and _has_display():
            preload_gtk()
            self._look_for_gtk()

    def _look_for_gtk(self) -> None:
        """Whether GTK is loaded and connected to the display, maybe by the last check."""
        gtk = sys.modules.get("gi.repository.Gtk")
        self.gtk_ready = gtk is not None and "proofread.popup_gtk" in sys.modules and bool(gtk.is_initialized())

    def _next_job(self) -> tuple[list[str], str] | None:
        if self._stopping.is_set():
            return None
        if self.gtk_ready:
            # GTK's connection to the display needs attention also between the checks:
            # the compositor drops clients that don't read what it sends.
            from gi.repository import GLib

            loop = GLib.MainLoop()
            self._wake = lambda: GLib.idle_add(loop.quit)
            while self._jobs.empty():
                loop.run()
        job = self._jobs.get()
        return None if self._stopping.is_set() else job

    def _run_trigger(self, argv: list[str], token: str) -> None:
        from . import desktop_cli

        _inside.trigger = True
        try:
            with _activation_token(token):
                desktop_cli.main(argv)
        finally:
            _inside.trigger = False
            if self._preload:
                self._look_for_gtk()


def _lines(requests: Any) -> Iterator[bytes | None]:
    """The requests of one client. None, as the last one, for a line without an end."""
    while line := requests.readline(_MAX_LINE + 1):
        if len(line) > _MAX_LINE:
            yield None
            return
        if line.strip():
            yield line


def _field(request: dict[str, Any], name: str, kind: type, default: Any) -> Any:
    value = request.get(name)
    if value is None:
        return default
    if not isinstance(value, kind) or (kind is int and (isinstance(value, bool) or value < 0)):
        raise RequestError("bad_request", f"„{name}“ hat einen falschen Wert.")
    return value


# ---------------------------------------------------------------- command


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="proofread-daemon",
        description="Hält die Schreibprüfung geladen, damit ihr Fenster sofort aufgeht. "
        "Ohne den Daemon funktioniert alles genauso, nur etwas langsamer.",
    )
    p.add_argument("--socket", type=Path, default=None, help="Pfad des Sockets (Standard: in $XDG_RUNTIME_DIR).")
    p.add_argument("--config", type=Path, default=None, help="Pfad zur config.json.")
    action = p.add_mutually_exclusive_group()
    action.add_argument("--status", action="store_true", help="nur sagen, ob der Daemon läuft")
    action.add_argument("--stop", action="store_true", help="den laufenden Daemon beenden")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.status or args.stop:
        reply = send_daemon_request({"command": "shutdown" if args.stop else "ping"}, args.socket)
        if reply is None or not reply.get("ok"):
            print("proofread-daemon läuft nicht.")
            return 1
        print("proofread-daemon wird beendet." if args.stop else f"proofread-daemon läuft (PID {reply['pid']}).")
        return 0

    os.environ.pop(_TOKEN, None)  # from whatever started the daemon, so long used up
    daemon = Daemon(args.socket, config=args.config.absolute() if args.config else None)
    old = {number: signal.getsignal(number) for number in (signal.SIGTERM, signal.SIGINT)}
    try:
        for number in old:
            signal.signal(number, lambda _number, _frame: daemon.stop())
        daemon.open()
        daemon.serve_forever()
    except DaemonError as exc:
        print(f"Fehler: {exc}", file=sys.stderr)
        return 1
    finally:
        daemon.close()
        for number, handler in old.items():
            signal.signal(number, handler)
    return 0


if __name__ == "__main__":
    # Not this copy of the module: desktop_cli would import another one.
    from proofread.daemon import main as run

    raise SystemExit(run())
