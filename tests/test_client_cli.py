"""Unit tests for the OpenAI-compatible client, fallback, and CLI."""

from __future__ import annotations

from dataclasses import replace
import http.server
import io
import json
import os
from pathlib import Path
import socketserver
import tempfile
import threading
import unittest
from unittest import mock

from proofread import cli, config as config_module
from proofread.client import CompletionResult, ProofreadClientError, check_endpoint_health, proofread_with_fallback
from proofread.config import EndpointConfig, ProofreadConfig
from proofread.daemon import Daemon
from proofread.dictionary import add_to_personal_dictionary
from proofread.messages import error_text


class _FakeLLMHandler(http.server.BaseHTTPRequestHandler):
    expected_key = "secret-token"
    last_payload: dict | None = None
    last_auth: str | None = None
    response_text = "Ich hab das getestet."
    finish_reason = "stop"

    def log_message(self, format: str, *args: object) -> None:
        return

    def do_GET(self) -> None:
        if self.path == "/health":
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"status":"ok"}')
            return
        self.send_response(404)
        self.end_headers()

    def do_POST(self) -> None:
        if self.path != "/v1/chat/completions":
            self.send_response(404)
            self.end_headers()
            return
        auth = self.headers.get("Authorization")
        type(self).last_auth = auth
        if self.expected_key and auth != f"Bearer {self.expected_key}":
            self.send_response(401)
            self.end_headers()
            self.wfile.write(b'{"error":"unauthorized"}')
            return
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length).decode("utf-8")
        type(self).last_payload = json.loads(body)
        resp = {
            "model": "gemma-4-e2b",
            "choices": [
                {
                    "finish_reason": self.finish_reason,
                    "message": {"role": "assistant", "content": self.response_text},
                }
            ],
        }
        raw = json.dumps(resp).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


class ClientAndCliTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.httpd = socketserver.TCPServer(("127.0.0.1", 0), _FakeLLMHandler)
        cls.port = cls.httpd.server_address[1]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def setUp(self) -> None:
        # Neither the daemon nor the dictionary of whoever runs the tests may matter.
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        env = {k: v for k, v in os.environ.items() if not k.startswith("PROOFREAD_")}
        env |= {"XDG_CONFIG_HOME": str(self.dir), "XDG_RUNTIME_DIR": str(self.dir)}
        self.enterContext(mock.patch.dict(os.environ, env, clear=True))

    def test_fallback_skips_down_primary_and_disables_thinking(self) -> None:
        _FakeLLMHandler.response_text = "Ich hab das getestet."
        cfg = ProofreadConfig(
            endpoints=[
                EndpointConfig(
                    name="down-primary",
                    base_url="http://127.0.0.1:1/v1",
                    model="gemma-4-e2b",
                    health_timeout_s=0.2,
                ),
                EndpointConfig(
                    name="warm-local",
                    base_url=f"http://127.0.0.1:{self.port}/v1",
                    model="gemma-4-e2b",
                    api_key="secret-token",
                ),
            ]
        )
        res = proofread_with_fallback("ich hab das getestet", cfg)
        self.assertEqual(res.endpoint_name, "warm-local")
        self.assertEqual(res.text, "Ich hab das getestet.")
        assert _FakeLLMHandler.last_payload is not None
        self.assertEqual(_FakeLLMHandler.last_payload["temperature"], 0.0)
        self.assertEqual(
            _FakeLLMHandler.last_payload["chat_template_kwargs"],
            {"enable_thinking": False},
        )

    def test_all_endpoints_down_raises(self) -> None:
        cfg = ProofreadConfig(
            endpoints=[
                EndpointConfig(name="a", base_url="http://127.0.0.1:1/v1", model="m", health_timeout_s=0.1),
                EndpointConfig(name="b", base_url="http://127.0.0.1:2/v1", model="m", health_timeout_s=0.1),
            ]
        )
        with self.assertRaises(ProofreadClientError):
            proofread_with_fallback("hallo welt", cfg)

    def test_cli_json_and_auto_output(self) -> None:
        _FakeLLMHandler.expected_key = ""
        _FakeLLMHandler.response_text = "Ich muss das bereitstellen und testen."
        stdin_text = "ich muss das deployen und testen"
        stdout = io.StringIO()
        with mock.patch("sys.stdin", io.StringIO(stdin_text)), mock.patch("sys.stdout", stdout):
            rc = cli.main(["--endpoint", f"http://127.0.0.1:{self.port}/v1", "--json"])
        self.assertEqual(rc, 0)
        data = json.loads(stdout.getvalue())
        # Rewrite "deployen -> bereitstellen" must be blocked in reconstructed result!
        self.assertEqual(data["result"], "Ich muss das deployen und testen.")
        self.assertTrue(any(h["kind"] == "rewrite" and not h["enabled"] for h in data["hunks"]))

        stdout2 = io.StringIO()
        with mock.patch("sys.stdin", io.StringIO(stdin_text)), mock.patch("sys.stdout", stdout2):
            rc2 = cli.main(["--endpoint", f"http://127.0.0.1:{self.port}/v1", "--auto"])
        self.assertEqual(rc2, 0)
        self.assertEqual(stdout2.getvalue(), "Ich muss das deployen und testen.")
        _FakeLLMHandler.expected_key = "secret-token"

    def test_finish_reason_length_raises_error(self) -> None:
        _FakeLLMHandler.finish_reason = "length"
        try:
            cfg = ProofreadConfig(
                endpoints=[
                    EndpointConfig(
                        name="warm-local",
                        base_url=f"http://127.0.0.1:{self.port}/v1",
                        model="gemma-4-e2b",
                        api_key="secret-token",
                    )
                ]
            )
            with self.assertRaises(ProofreadClientError) as ctx:
                proofread_with_fallback("hallo welt", cfg)
            self.assertIn("abgeschnitten", str(ctx.exception))
        finally:
            _FakeLLMHandler.finish_reason = "stop"

    def test_health_reports_unreadable_api_key_file(self) -> None:
        ep = EndpointConfig(
            name="warm-local",
            base_url=f"http://127.0.0.1:{self.port}/v1",
            model="gemma-4-e2b",
            api_key_file="/nonexistent/proofread/api-key",
        )
        ok, detail = check_endpoint_health(ep)
        self.assertFalse(ok)
        self.assertIn("API-Key", detail)

    def run_cli(self, *args: str, stdin: str = "") -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch("sys.stdin", io.StringIO(stdin)), mock.patch("sys.stdout", out), mock.patch("sys.stderr", err),
        ):
            return cli.main(list(args)), out.getvalue(), err.getvalue()

    def config(self, *endpoints: dict, **settings: object) -> str:
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "config.json"
        path.write_text(json.dumps({"endpoints": list(endpoints), **settings}), encoding="utf-8")
        return str(path)

    def test_text_can_be_an_argument(self) -> None:
        _FakeLLMHandler.response_text = "Hallo, Welt."
        path = self.config({"base_url": f"http://127.0.0.1:{self.port}/v1", "api_key": "secret-token"})
        self.assertEqual(self.run_cli("--config", path, "hallo", "welt"), (0, "Hallo, Welt.\n", ""))
        self.assertEqual(self.run_cli("--config", path, stdin="hallo welt"), (0, "Hallo, Welt.", ""))

    def test_words_from_the_personal_dictionary_stay(self) -> None:
        _FakeLLMHandler.response_text = "Das Output, bitte."
        path = self.config({"base_url": f"http://127.0.0.1:{self.port}/v1", "api_key": "secret-token"})
        self.assertEqual(self.run_cli("--config", path, stdin="das ouput bitte")[1], "Das Output, bitte.")
        add_to_personal_dictionary("ouput")
        self.assertEqual(self.run_cli("--config", path, stdin="das ouput bitte")[1], "Das ouput, bitte.")
        data = json.loads(self.run_cli("--config", path, "--json", "--include-rewrites", stdin="das ouput bitte")[1])
        self.assertEqual(data["result"], "Das ouput, bitte.")
        self.assertNotIn("ouput", [h["orig_text"] for h in data["hunks"]])

    def test_json_says_if_not_everything_was_checked(self) -> None:
        path = self.config({"base_url": f"http://127.0.0.1:{self.port}/v1"})
        for warning in ("Nicht alles geprüft: 1 von 2 Absätzen sind unverändert (zu lang)", ""):
            completion = CompletionResult("Hallo Welt.", "stub", "m", warning=warning)
            with mock.patch.object(cli, "proofread_with_fallback", return_value=completion):
                data = json.loads(self.run_cli("--config", path, "--json", stdin="hallo welt")[1])
            self.assertEqual((data["warning"], data.get("partial", False)), (warning, bool(warning)))

    def test_a_running_daemon_answers(self) -> None:
        path = self.config({"base_url": "http://127.0.0.1:1/v1"})  # nobody else can
        reply = {"ok": True, "model_output": "Das Output ist hier.", "endpoint": "warm", "model": "m"}
        with mock.patch.object(cli, "send_daemon_request", return_value=reply) as send:
            done = self.run_cli("--config", path, stdin="das ouput ist hier")
            self.assertEqual(done, (0, "Das Output ist hier.", ""))
            send.assert_called_once_with({"command": "check", "text": "das ouput ist hier", "config": path})
            # It doesn't know the personal dictionary, so this side applies it.
            add_to_personal_dictionary("ouput")
            data = json.loads(self.run_cli("--config", path, "--json", stdin="das ouput ist hier")[1])
        self.assertEqual((data["result"], data["endpoint"]), ("Das ouput ist hier.", "warm"))

    def test_the_real_daemon_gives_the_same_answer(self) -> None:
        _FakeLLMHandler.response_text = "Ich muss das bereitstellen und testen."
        path = self.config({"base_url": f"http://127.0.0.1:{self.port}/v1", "api_key": "secret-token"})
        for args in ((), ("--json",), ("--json", "--include-rewrites")):
            args, text = ("--config", path, *args), "ich muss das deployen und testen"
            expected = self.run_cli(*args, stdin=text)
            running = Daemon(preload=False)
            running.open()
            try:
                with mock.patch.object(cli, "proofread_with_fallback", side_effect=AssertionError):
                    self.assertEqual(self.run_cli(*args, stdin=text), expected)
            finally:
                running.close()

    def test_without_the_daemon_nothing_changes(self) -> None:
        _FakeLLMHandler.response_text = "Hallo, Welt."
        url = f"http://127.0.0.1:{self.port}/v1"
        path = self.config({"base_url": url, "api_key": "secret-token"})
        for reply in (None, {"ok": False, "error": "unreachable"}, {"ok": True}):
            with self.subTest(reply), mock.patch.object(cli, "send_daemon_request", return_value=reply) as send:
                self.assertEqual(self.run_cli("--config", path, stdin="hallo welt"), (0, "Hallo, Welt.", ""))
                send.assert_called_once()

    def test_the_daemon_is_not_asked_for_what_it_cant_know(self) -> None:
        _FakeLLMHandler.response_text = "Hallo, Welt."
        path = self.config({"base_url": f"http://127.0.0.1:{self.port}/v1", "api_key": "secret-token"})
        for args, env, text in (
            (("--endpoint", f"http://127.0.0.1:{self.port}/v1"), {}, "hallo welt"),
            (("--model", "other"), {}, "hallo welt"),
            ((), {"PROOFREAD_NO_DAEMON": "1"}, "hallo welt"),
            ((), {"PROOFREAD_CONFIG": path}, "hallo welt"),
            (("--check-health",), {}, ""),
        ):
            with (
                self.subTest(args=args, env=env),
                mock.patch.dict(os.environ, env),
                mock.patch.object(cli, "send_daemon_request") as send,
            ):
                self.assertEqual(self.run_cli("--config", path, *args, stdin=text)[0], 0)
                send.assert_not_called()

    def test_check_health_never_wakes_a_server_that_starts_on_demand(self) -> None:
        endpoint = {"base_url": "http://127.0.0.1:18476/v1", "api_key": "secret-token", "on_demand": True}
        for extra, ok, mark in (({}, True, "ON-DEMAND"), ({"ready_file": "/nonexistent/ready"}, False, "NOT-READY")):
            path = self.config({**endpoint, **extra})
            with mock.patch("proofread.cli.check_endpoint_health") as probe:
                # Also when the address is overridden and /v1 is missing.
                args = ("--config", path, "--endpoint", "http://127.0.0.1:18476", "--check-health")
                code, out, _ = self.run_cli(*args)
                rows = json.loads(self.run_cli(*args, "--json")[1])
            probe.assert_not_called()
            self.assertEqual((code, len(rows), rows[0]["ok"]), (0 if ok else 1, 1, ok))
            self.assertIn(mark, out)

    def test_check_health_mentions_an_unused_prompt(self) -> None:
        path = self.config({"base_url": f"http://127.0.0.1:{self.port}/v1"}, prompt_preset="de", system_prompt="x")
        code, out, err = self.run_cli("--config", path, "--check-health")
        self.assertEqual(code, 0)
        self.assertIn("[OK]", out)
        self.assertIn("system_prompt bleibt ungenutzt", err)

    def test_mistakes_are_explained_without_a_traceback(self) -> None:
        # Without a config the CLI asks the local service, which may really run on this computer.
        absent = replace(config_module.DEFAULT_ENDPOINT, base_url="http://127.0.0.1:2/v1", api_key_file="/nonexistent/key")
        self.enterContext(mock.patch.object(config_module, "DEFAULT_ENDPOINT", absent))
        for args, message in (
            (("--config", "/nonexistent.json"), "gibt es nicht"),
            (("--config", self.config()), "proofread setup"),
            (("--config", self.config({"base_url": "localhost:11434"})), "Ungültige base_url"),
            (("--endpoint", "http://127.0.0.1:1/v1"), "http://127.0.0.1:1/v1 antwortet nicht"),
            ((), "proofread setup"),
        ):
            with self.subTest(args), mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": "/nonexistent"}):
                code, out, err = self.run_cli(*args, stdin="hallo welt")
                self.assertEqual((code, out), (1, ""))
                self.assertIn(message, err)


class _OllamaHandler(http.server.BaseHTTPRequestHandler):
    """Ollama's OpenAI-compatible part: no /health, but a list of models."""

    models = ["gemma4:e2b", "other:latest"]

    def log_message(self, *_args: object) -> None:
        return

    def do_GET(self) -> None:
        found = self.path == "/v1/models"
        raw = json.dumps({"data": [{"id": name} for name in self.models]}).encode() if found else b"404 page not found"
        self.send_response(200 if found else 404)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_POST(self) -> None:
        self.rfile.read(int(self.headers["Content-Length"]))
        raw = b'{"error":{"message":"model \\"gemma4:e2b\\" not found, try pulling it first"}}'
        self.send_response(404)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


class OtherServerTests(unittest.TestCase):
    def setUp(self) -> None:
        httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _OllamaHandler)
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{httpd.server_address[1]}/v1"

    def endpoint(self, model: str = "gemma4:e2b") -> EndpointConfig:
        return EndpointConfig(name="ollama", base_url=self.url, model=model, health_timeout_s=5)

    def test_health_without_a_health_page(self) -> None:
        self.assertEqual(check_endpoint_health(self.endpoint()), (True, "ok"))
        self.assertEqual(check_endpoint_health(self.endpoint("other")), (True, "ok"))  # Ollama adds ":latest"
        ok, detail = check_endpoint_health(self.endpoint("gemma4:12b"))
        self.assertTrue(ok)
        self.assertIn("gemma4:12b steht nicht", detail)

    def test_a_missing_model_names_the_command_to_get_it(self) -> None:
        with self.assertRaises(ProofreadClientError) as caught:
            proofread_with_fallback("hallo welt", ProofreadConfig(endpoints=[self.endpoint()]))
        self.assertEqual(caught.exception.kind, "model-missing")
        self.assertEqual(error_text(caught.exception).command, "ollama pull gemma4:e2b")


if __name__ == "__main__":
    unittest.main()
