"""proofread setup-models. No test installs, downloads or asks anything real."""

from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

from proofread import cli, setup_models
from proofread.config import DEFAULT_ENDPOINT, load_config
from proofread.setup_models import GgufModel, SetupError, SetupOptions, detect_platform, run_setup

REPO = Path(__file__).resolve().parent.parent
PLATFORMS = ("windows", "macos", "nixos", "debian", "linux")
CONTENT = bytes(range(256)) * 40
REAL_RUN = subprocess.run
MODEL = GgufModel("Test", "m.gguf", "http://127.0.0.1:1/m.gguf", len(CONTENT), hashlib.sha256(CONTENT).hexdigest())


class SetupModelsTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.config = self.tmp / "config" / "config.json"
        env = {"HOME": str(self.tmp), "PATH": os.environ.get("PATH", ""), "PROOFREAD_CONFIG": str(self.config)}
        self.enterContext(mock.patch.dict(os.environ, env, clear=True))
        # Fail loudly if a test reaches a real process, server or question it did not plan for.
        self.run_mock = self.patch(setup_models.subprocess, "run", side_effect=AssertionError)
        self.open_mock = self.enterContext(
            mock.patch("urllib.request.OpenerDirector.open", side_effect=AssertionError)
        )
        self.input_mock = self.enterContext(mock.patch("builtins.input", side_effect=AssertionError))
        self.health_mock = self.patch(setup_models, "check_endpoint_health", return_value=(False, "down"))

    def patch(self, target: object, name: str, **options: object) -> mock.Mock:
        return self.enterContext(mock.patch.object(target, name, **options))

    def ollama(self, binary: str | None = "/bin/ollama", models: list[str] | None = None) -> None:
        self.patch(setup_models, "find_ollama", return_value=binary)
        self.patch(setup_models, "ollama_models", return_value=models)

    def setup_run(self, platform: str = "debian", **options: object) -> tuple[int, str]:
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(out):
            code = run_setup(SetupOptions(**options), platform=platform)
        return code, out.getvalue()

    def write_config(self, data: object) -> None:
        self.config.parent.mkdir(exist_ok=True)
        self.config.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")

    def read_config(self) -> dict:
        return json.loads(self.config.read_text(encoding="utf-8"))


class PlatformTests(unittest.TestCase):
    def test_detects_each_platform(self) -> None:
        for (name, os_release), expected in {
            ("win32", ""): "windows",
            ("darwin", ""): "macos",
            ("linux", 'NAME=NixOS\nID=nixos\nID_LIKE=""\n'): "nixos",
            ("linux", "ID=debian\n"): "debian",
            ("linux", "ID=ubuntu\nID_LIKE=debian\n"): "debian",
            ("linux", 'ID=linuxmint\nID_LIKE="ubuntu debian"\n'): "debian",
            ("linux", 'ID="fedora"\nVARIANT_ID=debian\n'): "linux",
            ("linux", ""): "linux",
        }.items():
            with self.subTest(name=name, os_release=os_release):
                self.assertEqual(detect_platform(name, os_release), expected)

    def test_install_command_per_platform(self) -> None:
        plan = {name: setup_models.ollama_install_plan(name) for name in PLATFORMS}
        self.assertEqual(plan["windows"].command, ("winget", "install", "-e", "--id", "Ollama.Ollama"))
        self.assertEqual(plan["macos"].command, ("brew", "install", "--cask", "ollama-app"))
        self.assertEqual(plan["debian"].command, ("sh", "-c", "curl -fsSL https://ollama.com/install.sh | sh"))
        self.assertEqual(plan["linux"], plan["debian"])
        self.assertEqual(plan["nixos"].command, ())
        for option in ("services.ollama.enable", "services.proofread-local-model.enable"):
            self.assertIn(f"{option} = true;", plan["nixos"].manual)
        for name in PLATFORMS:
            self.assertIn("OLLAMA_CONTEXT_LENGTH", setup_models.ollama_start_hint(name))

    def test_finds_ollama_where_a_fresh_installation_puts_it(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(setup_models.shutil, "which", return_value=None):
            program = Path(tmp, "Programs", "Ollama", "ollama.exe")
            with mock.patch.dict(os.environ, {"LOCALAPPDATA": tmp}):
                self.assertIsNone(setup_models.find_ollama("windows"))
                program.parent.mkdir(parents=True)
                program.touch()
                self.assertEqual(setup_models.find_ollama("windows"), str(program))
            self.assertIsNone(setup_models.find_ollama("linux"))

    def test_default_directories(self) -> None:
        home = Path.home()
        with mock.patch.dict(os.environ, {"LOCALAPPDATA": "/local", "XDG_DATA_HOME": "/data"}):
            self.assertEqual(setup_models.default_gguf_dir("windows"), Path("/local/proofread/models"))
            self.assertEqual(setup_models.default_gguf_dir("linux"), Path("/data/proofread/models"))
            self.assertEqual(
                setup_models.default_gguf_dir("macos"), home / "Library/Application Support/proofread/models"
            )
        with mock.patch.dict(os.environ):
            os.environ.pop("XDG_DATA_HOME", None)
            self.assertEqual(setup_models.default_gguf_dir("debian"), home / ".local/share/proofread/models")

    def test_llama_command(self) -> None:
        command = setup_models.llama_server_command(Path("/my models/a.gguf"))
        text = setup_models.format_command(command, "linux")
        self.assertIn("'/my models/a.gguf'", text)
        self.assertIn("--host 127.0.0.1 --port 18478 ", text)
        self.assertIn('"/my models/a.gguf"', setup_models.format_command(command, "windows").replace("\\", "/"))


class PinTests(unittest.TestCase):
    def test_the_constants_are_the_same_as_in_pins_env(self) -> None:
        lines = (REPO / "scripts/pins.env").read_text(encoding="utf-8").splitlines()
        pins = dict(line.split("=", 1) for line in lines if line.startswith("MODEL_"))
        self.assertEqual(pins, setup_models.FALLBACK_PINS)
        if Path(setup_models.__file__).is_relative_to(REPO / "src"):  # else it is an installed package
            self.assertEqual(setup_models.PINS_FILE, REPO / "scripts/pins.env")

    def test_pins_env_wins_and_may_be_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "pins.env")
            missing = setup_models.load_model("e4b", path)
            self.assertEqual((missing.size, missing.filename), (4215695776, "gemma-4-E4B-it-qat-UD-Q4_K_XL.gguf"))
            path.write_text("# comment\nMODEL_BYTES=7\n", encoding="utf-8")
            self.assertEqual(setup_models.load_model("e2b", path).size, 7)
            self.assertEqual(setup_models.load_model("e4b", path), missing)

    def test_the_nixos_module_has_the_same_port(self) -> None:
        module = (REPO / "nix/local-model-module.nix").read_text(encoding="utf-8")
        self.assertIn(f"default = {setup_models.LLAMA_PORT};", module)


class DryRunTests(SetupModelsTestCase):
    def test_no_processes_network_questions_or_files(self) -> None:
        download = self.patch(setup_models, "download_gguf", side_effect=AssertionError)
        self.patch(setup_models, "ollama_models", side_effect=AssertionError)
        for platform in PLATFORMS:
            for backend in ("ollama", "gguf"):
                for installed in (None, "/bin/ollama"):
                    for yes in (False, True):
                        with (
                            self.subTest(platform=platform, backend=backend, installed=installed, yes=yes),
                            mock.patch.object(setup_models, "find_ollama", return_value=installed),
                        ):
                            code, out = self.setup_run(platform, backend=backend, variant="e4b", dry_run=True, yes=yes)
                            self.assertEqual(code, 0, out)
                            self.assertTrue(out.isascii())
                            self.assertIn("Nothing was changed", out)
                            if backend == "gguf":
                                self.assertIn(setup_models.load_model("e4b").url, out)
                                self.assertIn("llama-server --model", out)
                            else:
                                self.assertIn("ollama pull gemma4:e4b", out)
        for forbidden in (self.run_mock, self.open_mock, self.input_mock, self.health_mock, download):
            forbidden.assert_not_called()
        self.assertEqual(list(self.tmp.iterdir()), [])

    def test_an_existing_config_is_only_read(self) -> None:
        self.write_config({"endpoints": [{"base_url": "http://127.0.0.1:1/v1"}]})
        before = self.config.read_bytes()
        code, out = self.setup_run(dry_run=True)
        self.assertEqual((code, self.config.read_bytes()), (0, before))
        self.assertIn("would ask, then update this file", out)
        self.assertEqual(list(self.config.parent.iterdir()), [self.config])


class CliTests(SetupModelsTestCase):
    def cli(self, *args: str) -> tuple[int, str]:
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(out):
            code = cli.main(["setup-models", *args])
        return code, out.getvalue()

    def test_options_arrive(self) -> None:
        self.assertIn("ollama pull my-model:1b", self.cli("--dry-run", "--model", "my-model:1b")[1])
        code, out = self.cli(
            "--backend", "gguf", "--variant", "e4b", "--gguf-dir", str(self.tmp / "g"), "--no-config", "--dry-run"
        )
        self.assertEqual(code, 0)
        self.assertIn(str(self.tmp / "g" / "gemma-4-E4B-it-qat-UD-Q4_K_XL.gguf"), out)
        self.assertIn("stays as it is (--no-config)", out)
        self.assertIn(str(self.tmp / "own.json"), self.cli("--dry-run", "--config", str(self.tmp / "own.json"))[1])

    def test_options_that_do_not_fit_are_errors(self) -> None:
        for args in (("--backend", "gguf", "--model", "x"), ("--gguf-dir", "x"), ("--model=-x",)):
            with self.subTest(args):
                self.assertEqual(self.cli("--dry-run", *args)[0], 2)

    def test_help_mentions_it(self) -> None:
        for args in (["--help"], ["setup", "--help"]):
            out = io.StringIO()
            with redirect_stdout(out), self.assertRaises(SystemExit):
                cli.main(args)
            self.assertIn("setup-models", " ".join(out.getvalue().split()))

    def test_starts_on_windows(self) -> None:
        """Python there has neither these modules nor Unix sockets and user ids."""
        code = (
            "import os, socket, sys\n"
            "for name in ('fcntl', 'grp', 'pwd', 'termios', 'gi'): sys.modules[name] = None\n"
            "for name in ('AF_UNIX', 'SO_PEERCRED'): delattr(socket, name)\n"
            "del os.getuid\n"
            "from proofread import cli, daemon\n"
            "assert daemon.send_daemon_request({'command': 'ping'}) is None\n"
            "sys.exit(cli.main(['setup-models', '--dry-run']))\n"
        )
        env = {**os.environ, "PYTHONPATH": str(REPO / "src")}
        with mock.patch.object(setup_models.subprocess, "run", REAL_RUN):
            done = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("Nothing was changed", done.stdout)


class ConfigTests(SetupModelsTestCase):
    OLLAMA = {"name": "ollama", "base_url": "http://127.0.0.1:11434/v1", "model": "gemma4:e2b"}

    def setUp(self) -> None:
        super().setUp()
        self.ollama(models=["gemma4:e2b", "gemma4:e4b"])

    def test_new_file_is_private_and_can_be_loaded(self) -> None:
        code, out = self.setup_run(yes=True)
        self.assertEqual(code, 0, out)
        self.assertEqual(self.read_config(), {"endpoints": [self.OLLAMA]})
        self.assertEqual(self.config.stat().st_mode & 0o777, 0o600)
        self.assertEqual(load_config().endpoints[0].model, "gemma4:e2b")

    def test_everything_else_is_kept(self) -> None:
        local = {"name": "local", "base_url": DEFAULT_ENDPOINT.base_url, "api_key_file": "/key"}
        old = {
            "paste_mode": "clipboard-safe",
            "my_own_key": "\u00fc",
            "endpoints": [local, {"name": "x", "base_url": "http://127.0.0.1:11434/v1/", "model": "x", "timeout_s": 40}],
        }
        self.write_config(old)
        before = self.config.read_bytes()
        self.assertEqual(self.setup_run(yes=True, variant="e4b")[0], 0)
        new = self.read_config()
        self.assertEqual(new["endpoints"], [{**self.OLLAMA, "model": "gemma4:e4b", "timeout_s": 40}, local])
        self.assertEqual({**new, "endpoints": 0}, {**old, "endpoints": 0})
        backup = self.config.with_name("config.json.bak")
        self.assertEqual((backup.read_bytes(), backup.stat().st_mode & 0o777), (before, 0o600))

        backup.unlink()
        self.assertIn("Already up to date", self.setup_run(yes=True, variant="e4b")[1])
        self.assertFalse(backup.exists())

    def test_declining_and_no_config_write_nothing(self) -> None:
        self.input_mock.side_effect = [""]
        code, out = self.setup_run()
        self.assertEqual(code, 1)
        self.assertIn("Add the server to", out)
        self.assertEqual(self.setup_run(no_config=True, yes=True)[0], 0)
        self.assertFalse(self.config.parent.exists())

    def test_broken_config_is_not_overwritten(self) -> None:
        for text in ("{", "[]", '{"endpoints": 5}', '{"endpoints": [5]}'):
            with self.subTest(text):
                self.write_config(text)
                self.assertEqual(self.setup_run(yes=True)[0], 2)
                self.assertEqual(self.config.read_text(encoding="utf-8"), text)

    def test_a_config_from_nix_is_left_alone(self) -> None:
        self.write_config({})
        real = Path.resolve
        store = Path("/nix/store/abc-home-manager-files/config.json")
        with mock.patch.object(Path, "resolve", lambda path, **kw: store if path == self.config else real(path, **kw)):
            code, out = self.setup_run("nixos", yes=True)
        self.assertEqual(code, 1)
        self.assertIn("programs.proofread.endpoints", out)
        self.assertEqual(self.read_config(), {})


class OllamaTests(SetupModelsTestCase):
    def test_declining_installs_nothing(self) -> None:
        self.ollama(binary=None)
        self.patch(setup_models.shutil, "which", return_value="/bin/tool")
        for answer in ("n", ""):
            self.input_mock.side_effect = [answer]
            code, out = self.setup_run()
            self.assertEqual(code, 1)
            self.assertIn("ollama-install.sh", out)
        self.run_mock.assert_not_called()
        self.assertFalse(self.config.exists())

    def test_no_terminal_means_no(self) -> None:
        self.ollama(models=[])
        self.input_mock.side_effect = EOFError
        code, out = self.setup_run()
        self.assertEqual(code, 1)
        self.assertIn("Run: ollama pull gemma4:e2b", out)
        self.run_mock.assert_not_called()
        self.assertFalse(self.config.exists())  # a server without its model must not come first

    def test_yes_installs_and_pulls(self) -> None:
        self.run_mock.side_effect = None
        self.run_mock.return_value.returncode = 0
        self.patch(setup_models, "find_ollama", side_effect=[None, "/bin/ollama"])
        self.patch(setup_models, "ollama_models", side_effect=[None, []])
        self.patch(setup_models.shutil, "which", return_value="winget")
        code, out = self.setup_run("windows", yes=True)
        self.assertEqual(code, 0, out)
        self.assertEqual(
            [call.args[0] for call in self.run_mock.call_args_list],
            [("winget", "install", "-e", "--id", "Ollama.Ollama"), ("/bin/ollama", "pull", "gemma4:e2b")],
        )
        self.assertEqual(self.read_config()["endpoints"][0]["model"], "gemma4:e2b")

    def test_a_failed_download_is_reported(self) -> None:
        self.ollama(models=[])
        self.run_mock.side_effect = None
        self.run_mock.return_value.returncode = 1
        code, out = self.setup_run(yes=True)
        self.assertEqual(code, 1)
        self.assertIn("failed with exit code 1", out)
        self.assertFalse(self.config.exists())

    def test_stopped_server_and_nixos_without_ollama(self) -> None:
        self.ollama()
        for platform in PLATFORMS:
            code, out = self.setup_run(platform, yes=True)
            self.assertEqual(code, 1)
            self.assertIn("server is not running", out)
        self.ollama(binary=None)
        code, out = self.setup_run("nixos", yes=True)
        self.assertEqual(code, 1)
        self.assertIn("services.ollama.enable = true;", out)
        self.run_mock.assert_not_called()

    def test_reads_the_list_of_models(self) -> None:
        self.open_mock.side_effect = None
        read = self.open_mock.return_value.__enter__.return_value.read
        for answer, expected in (
            (b'{"models": [{"name": "gemma4:e2b"}]}', ["gemma4:e2b"]),
            (b'{"models": null}', []),
            (b"<html>", None),
            (b"[]", None),
        ):
            read.return_value = answer
            self.assertEqual(setup_models.ollama_models(), expected)
        self.open_mock.side_effect = ConnectionRefusedError
        self.assertIsNone(setup_models.ollama_models())


class GgufFlowTests(SetupModelsTestCase):
    def test_download_then_config(self) -> None:
        download = self.patch(setup_models, "download_gguf")
        code, out = self.setup_run(backend="gguf", variant="e4b", gguf_dir=self.tmp / "g", yes=True)
        self.assertEqual(code, 0, out)
        self.assertEqual(download.call_args.args[:2], (setup_models.load_model("e4b"), self.tmp / "g"))
        endpoint = load_config().endpoints[0]
        self.assertEqual((endpoint.base_url, endpoint.model), ("http://127.0.0.1:18478/v1", "proofread"))

    def test_declining_downloads_and_writes_nothing(self) -> None:
        self.input_mock.side_effect = ["n"]
        self.assertEqual(self.setup_run(backend="gguf")[0], 1)
        self.assertEqual(list(self.tmp.iterdir()), [])

    def test_a_running_server_needs_no_download(self) -> None:
        self.health_mock.return_value = (True, "ok")
        code, out = self.setup_run("nixos", backend="gguf", yes=True)
        self.assertEqual(code, 0, out)
        self.assertEqual(self.read_config()["endpoints"][0]["name"], "local-gguf")


class _FileServer(BaseHTTPRequestHandler):
    honor_range = True
    ranges: list[str | None] = []

    def do_GET(self) -> None:
        requested = self.headers.get("Range")
        self.ranges.append(requested)
        start = int(re.match(r"bytes=(\d+)-", requested)[1]) if requested and self.honor_range else 0
        self.send_response(206 if start else 200)
        if start:
            self.send_header("Content-Range", f"bytes {start}-{len(CONTENT) - 1}/{len(CONTENT)}")
        self.send_header("Content-Length", str(len(CONTENT) - start))
        self.end_headers()
        self.wfile.write(CONTENT[start:])

    def log_message(self, *_args: object) -> None:
        pass


class DownloadTests(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory())) / "models"
        self.dir.mkdir()
        self.part = self.dir / "m.gguf.part"
        self.handler = type("Handler", (_FileServer,), {"ranges": []})
        server = HTTPServer(("127.0.0.1", 0), self.handler)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.url = f"http://127.0.0.1:{server.server_port}/m.gguf"
        self.enterContext(mock.patch.dict(os.environ, {"no_proxy": "127.0.0.1"}))

    def download(self, **changes: object) -> Path:
        return setup_models.download_gguf(setup_models.replace(MODEL, url=self.url, **changes), self.dir)

    def test_fresh_download_then_reuse(self) -> None:
        self.assertEqual(self.download().read_bytes(), CONTENT)
        self.assertFalse(self.part.exists())
        self.download()
        self.assertEqual(self.handler.ranges, [None])

    def test_resume(self) -> None:
        self.part.write_bytes(CONTENT[:1000])
        self.assertEqual(self.download().read_bytes(), CONTENT)
        self.assertEqual(self.handler.ranges, ["bytes=1000-"])

    def test_resume_when_the_server_ignores_the_range(self) -> None:
        self.handler.honor_range = False
        self.part.write_bytes(b"x" * 1000)
        self.assertEqual(self.download().read_bytes(), CONTENT)

    def test_a_complete_part_is_only_verified(self) -> None:
        self.part.write_bytes(CONTENT)
        self.assertEqual(self.download().read_bytes(), CONTENT)
        self.assertEqual(self.handler.ranges, [])

    def test_a_mismatch_is_deleted_and_never_renamed(self) -> None:
        with self.assertRaisesRegex(SetupError, "SHA-256 mismatch"):
            self.download(sha256="0" * 64)
        self.assertEqual(list(self.dir.iterdir()), [])

    def test_a_short_download_is_kept_for_resuming(self) -> None:
        with self.assertRaisesRegex(SetupError, "resume"):
            self.download(size=len(CONTENT) + 5)
        self.assertEqual(self.part.stat().st_size, len(CONTENT))

    def test_no_server_and_a_full_disk(self) -> None:
        with self.assertRaisesRegex(SetupError, "download failed"):
            setup_models.download_gguf(MODEL, self.dir)  # nobody listens on port 1
        with (
            mock.patch.object(setup_models.shutil, "disk_usage", return_value=mock.Mock(free=10)),
            self.assertRaisesRegex(SetupError, "not enough free space"),
        ):
            self.download()
        self.assertEqual(self.handler.ranges, [])

    def test_a_foreign_file_is_not_overwritten(self) -> None:
        (self.dir / "m.gguf").write_bytes(b"mine")
        with self.assertRaisesRegex(SetupError, "not the expected file"):
            self.download()
        self.assertEqual((self.dir / "m.gguf").read_bytes(), b"mine")


class ScriptTests(unittest.TestCase):
    def test_powershell_script_is_ascii(self) -> None:
        # Windows PowerShell 5.1 misreads UTF-8 without a BOM.
        self.assertTrue((REPO / "scripts/install-windows.ps1").read_bytes().isascii())

    def run_script(self, *args: str, path: str | None = None) -> subprocess.CompletedProcess[str]:
        bash = shutil.which("bash")
        if not bash:
            self.skipTest("needs bash")
        env = {**os.environ, **({"PATH": path} if path else {})}
        return subprocess.run(
            [bash, str(REPO / "scripts/setup-models.sh"), *args], env=env, capture_output=True, text=True
        )

    def test_shell_script_passes_the_options_on(self) -> None:
        done = self.run_script("--backend", "gguf", "--variant", "e4b", "--gguf-dir", "/my models", "--dry-run")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("/my models/gemma-4-E4B", done.stdout)
        self.assertEqual(self.run_script("--backend", "gguf", "--model", "x", "--dry-run").returncode, 2)

    def test_shell_script_explains_a_missing_or_old_python(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIn("python3 was not found", self.run_script(path=tmp).stderr)
            old = Path(tmp, "python3")
            # Answers the question for the version, and says no to the comparison.
            old.write_text(f'#!{shutil.which("bash")}\ncase $2 in *print*) echo 3.9 ;; *) exit 1 ;; esac\n')
            old.chmod(0o755)
            done = self.run_script("--dry-run", path=tmp)
        self.assertEqual(done.returncode, 1)
        self.assertIn("this is Python 3.9", done.stderr)


if __name__ == "__main__":
    unittest.main()
