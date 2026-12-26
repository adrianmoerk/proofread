"""Requests against a stub server: streaming, cancelling, waiting, and clear errors."""

from __future__ import annotations

import contextlib
from dataclasses import replace
import io
import json
import os
from pathlib import Path
import socket
import struct
import tempfile
import threading
import time
import unittest
from unittest import mock

from proofread import bench, cli, client
from proofread.client import (
    CancelToken,
    ProofreadClientError,
    RequestCancelled,
    check_endpoint_health,
    proofread_with_fallback,
    request_correction,
)
from proofread.config import EndpointConfig, ProofreadConfig, load_config
from proofread.messages import error_text
from proofread.prompts import PRESETS
from proofread.review import LoadTask, check_loader, format_meta, format_model
from tests.stub_server import StubServer


class RequestTests(unittest.TestCase):
    def setUp(self) -> None:
        self.stub = StubServer()
        self.addCleanup(self.stub.close)

    def test_request_reuses_the_cached_instruction(self) -> None:
        for text in ("hallo welt", "noch ein text"):
            request_correction(text, self.stub.endpoint())
        first, second = self.stub.requests
        self.assertTrue(first["cache_prompt"])
        self.assertTrue(first["stream"])
        # Reuse only works while everything before the text is the same in every request.
        self.assertEqual(first["messages"][0], {"role": "system", "content": PRESETS["de-en"]})
        self.assertEqual({**first, "messages": 0, "max_tokens": 0}, {**second, "messages": 0, "max_tokens": 0})
        self.assertEqual(second["messages"][1:], [{"role": "user", "content": "noch ein text"}])

    def test_the_configured_instruction_is_sent_everywhere(self) -> None:
        config = self.stub.config(prompt_preset="custom", system_prompt="Nur Kommas.")
        proofread_with_fallback("hallo welt", config)
        bench.warm_up(config)  # or the server would keep the wrong instruction in its cache
        with contextlib.redirect_stdout(io.StringIO()):
            bench.run_bench(config, rounds=1)
        self.assertEqual({r["messages"][0]["content"] for r in self.stub.requests}, {"Nur Kommas."})

    def test_servers_that_reject_unknown_parameters_get_simpler_requests(self) -> None:
        for rejected, sent in (((), 1), (("reasoning_effort",), 2), (("chat_template_kwargs",), 3), (("cache_prompt",), 3)):
            for status in (400, 422):
                self.stub.requests.clear()
                self.stub.rejects, self.stub.reject_status = rejected, status
                with self.subTest(rejected=rejected, status=status):
                    self.assertEqual(request_correction("hallo welt", self.stub.endpoint()).text, "Hallo Welt.")
                    self.assertEqual(len(self.stub.requests), sent)
                    self.assertFalse(set(rejected) & set(self.stub.requests[-1]))
        self.assertEqual(self.stub.requests[0]["reasoning_effort"], "none")  # Ollama
        self.assertEqual(self.stub.requests[0]["chat_template_kwargs"], {"enable_thinking": False})  # vLLM

        self.stub.requests.clear()
        self.stub.rejects = ("messages",)
        with self.assertRaises(ProofreadClientError) as caught:
            request_correction("hallo welt", self.stub.endpoint(disable_thinking=False))
        self.assertEqual((caught.exception.kind, len(self.stub.requests)), ("http", 2))
        self.assertIn("unbekannt: messages", str(caught.exception))
        self.assertNotIn("reasoning_effort", self.stub.requests[0])

    def test_streamed_answer_with_progress(self) -> None:
        seen = []
        result = request_correction("hallo welt", self.stub.endpoint(), on_progress=seen.append)
        self.assertEqual(result.text, "Hallo Welt.")
        self.assertEqual(result.timings["cache_n"], 400)
        self.assertEqual([(p.phase, p.fraction) for p in seen][:3], [("reading", 0.5), ("writing", 0.5), ("writing", 1.0)])

    def test_cut_off_answers_are_never_used(self) -> None:
        for reason, kind in ((None, "bad-answer"), ("length", "too-long")):
            self.stub.finish_reason = reason
            with self.subTest(reason), self.assertRaises(ProofreadClientError) as caught:
                request_correction("hallo welt", self.stub.endpoint())
            self.assertEqual(caught.exception.kind, kind)

    def test_cancel_closes_the_connection_at_once(self) -> None:
        self.stub.gate.clear()
        token = CancelToken()
        errors = []

        def ask() -> None:
            try:
                request_correction("hallo welt", self.stub.endpoint(), cancel=token)
            except ProofreadClientError as exc:
                errors.append(exc)

        thread = threading.Thread(target=ask)
        thread.start()
        self.assertTrue(self.stub.received.wait(5))
        started = time.monotonic()
        token.cancel()
        thread.join(5)
        self.assertLess(time.monotonic() - started, 1)
        self.assertIsInstance(errors[0], RequestCancelled)
        # llama-server stops generating when the client is gone.
        self.assertTrue(self.stub.client_left.wait(5))

    def test_cancel_before_the_request_sends_nothing(self) -> None:
        token = CancelToken()
        token.cancel()
        with self.assertRaises(RequestCancelled):
            proofread_with_fallback("hallo welt", self.stub.config(), cancel=token)
        self.assertEqual(self.stub.requests, [])

    def test_waits_while_the_model_loads(self) -> None:
        self.stub.loading_replies = 2
        seen = []
        with mock.patch.object(client, "_STARTUP_POLL_S", 0.01):
            result = request_correction("hallo welt", self.stub.endpoint(), on_progress=seen.append)
        self.assertEqual(result.text, "Hallo Welt.")
        self.assertEqual([p.phase for p in seen][:2], ["starting", "starting"])

        self.stub.loading_replies = 10_000
        with (
            mock.patch.object(client, "_STARTUP_POLL_S", 0.01),
            mock.patch.object(client, "STARTUP_WAIT_S", 0.05),
            self.assertRaises(ProofreadClientError) as caught,
        ):
            request_correction("hallo welt", self.stub.endpoint())
        self.assertEqual(caught.exception.kind, "starting")

    def test_silent_server_times_out(self) -> None:
        self.stub.gate.clear()
        with self.assertRaises(ProofreadClientError) as caught:
            request_correction("hallo welt", self.stub.endpoint(), timeout_s=0.1)
        self.assertEqual(caught.exception.kind, "timeout")

    def test_key_is_not_sent_to_a_redirect_target(self) -> None:
        target = StubServer()
        self.addCleanup(target.close)
        self.stub.status = 307
        self.stub.headers = {"Location": f"http://127.0.0.1:{target.port}/v1/chat/completions"}
        endpoint = self.stub.endpoint(api_key="secret")
        with self.assertRaises(ProofreadClientError):
            request_correction("hallo welt", endpoint)
        self.assertEqual(check_endpoint_health(endpoint), (False, "HTTP 307"))
        self.assertEqual((target.requests, target.gets), ([], []))
        self.assertEqual(self.stub.gets, ["/health", "/v1/models"])

    def test_the_key_never_appears_in_an_error(self) -> None:
        """Not from a broken key file, and not when the server repeats the key."""
        secret = "geheim0123456789"
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "api-key"
        texts = []

        def fail(endpoint: EndpointConfig, kind: str) -> None:
            with self.assertRaises(ProofreadClientError) as caught:
                request_correction("hallo welt", endpoint)
            self.assertEqual(caught.exception.kind, kind)
            texts.append(str(caught.exception))
            texts.append(check_endpoint_health(endpoint)[1])

        broken = (f"{secret}\n{secret}", f"{secret} {secret}", f"{secret}\r\nX-Other: 1", f"{secret}ä", f"{secret}\0", " \n")
        for content in broken:
            with self.subTest(content):
                path.write_text(content, encoding="utf-8")
                fail(self.stub.endpoint(api_key_file=str(path)), "auth")
                fail(self.stub.endpoint(api_key=content), "auth")
        path.write_bytes(b"\xff\xfe" + secret.encode())
        fail(self.stub.endpoint(api_key_file=str(path)), "auth")
        self.assertEqual(self.stub.requests, [])

        path.write_text(f"{secret}\n", encoding="utf-8")  # a normal file ends with a newline
        # 154 (HTTP body) and 177 (stream) put the key where the text is cut at 200.
        for padding in (0, 154, 177):
            self.stub.error = {"error": {"message": "x" * padding + f"bad key Bearer {secret}"}}
            self.stub.status = 401
            fail(self.stub.endpoint(api_key_file=str(path)), "auth")
            self.stub.status = 200
            self.stub.error_in_stream = True
            fail(self.stub.endpoint(api_key_file=str(path)), "http")
            self.stub.error_in_stream = False
        for text in texts:
            self.assertNotIn(secret[:6], text)

    def test_benchmark_reports_speed_and_quality(self) -> None:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(bench.run_bench(self.stub.config(), as_json=True, rounds=2), 0)
        runs = json.loads(out.getvalue())["runs"]
        self.assertEqual(len(runs), 2 * len(bench.SAMPLES))
        self.assertEqual((runs[0]["prompt_tokens_cached"], runs[0]["tokens_per_s"]), (400, 30.0))
        for original, expected in bench.SAMPLES + bench.ENGLISH_SAMPLES:
            self.assertEqual(bench.score(original, expected, expected)[0], len(expected.split()))
            self.assertLess(bench.score(original, original, expected)[0], len(expected.split()))

    def test_warm_up_waits_for_the_server(self) -> None:
        down = ProofreadClientError("aus", kind="down")
        with (
            mock.patch.object(bench, "request_correction", side_effect=[down, None]) as ask,
            mock.patch.object(bench.time, "sleep"),
        ):
            self.assertEqual(bench.warm_up(self.stub.config()), 0)
        self.assertEqual(ask.call_count, 2)


class StoppedServerTests(unittest.TestCase):
    """What the module's status files tell the user when nothing answers."""

    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.dir = Path(directory.name)
        self.endpoint = EndpointConfig(
            name="local",
            base_url="http://127.0.0.1:1/v1",
            model="m",
            off_file=str(self.dir / "off"),
            weights_file=str(self.dir / "model.gguf"),
            weights_bytes=1000,
            backend_file=str(self.dir / "backend"),
        )

    def failure(self) -> ProofreadClientError:
        with self.assertRaises(ProofreadClientError) as caught:
            request_correction("hallo welt", self.endpoint)
        return caught.exception

    def test_missing_downloading_and_crashed(self) -> None:
        self.assertEqual(self.failure().kind, "weights-missing")

        (self.dir / "model.gguf.part").write_bytes(b"x" * 430)
        error = self.failure()
        self.assertEqual(error.kind, "downloading")
        self.assertIn("43 %", str(error))
        self.assertIn("43 %", check_endpoint_health(self.endpoint)[1])

        (self.dir / "model.gguf").touch()
        error = self.failure()
        self.assertEqual(error.kind, "down")
        self.assertEqual(error_text(error).command, "proofread-llm-status")

    def test_switched_off_names_the_command_to_turn_it_on(self) -> None:
        (self.dir / "model.gguf").touch()
        (self.dir / "off").touch()
        error = self.failure()
        self.assertEqual(error.kind, "off")
        self.assertEqual(error_text(error).command, "proofread-llm-on")

    def test_running_unit_without_a_listening_server_is_starting(self) -> None:
        (self.dir / "model.gguf").touch()
        (self.dir / "backend").write_text("vulkan\n", encoding="utf-8")
        with mock.patch.object(client, "STARTUP_WAIT_S", 0.05), mock.patch.object(client, "_STARTUP_POLL_S", 0.01):
            self.assertEqual(self.failure().kind, "starting")

    def test_cpu_fallback_is_visible(self) -> None:
        (self.dir / "backend").write_text("cpu-fallback\n", encoding="utf-8")
        result = client.CompletionResult("x", "local", "gemma-4-e2b", backend_note=client.backend_note(self.endpoint))
        self.assertEqual(format_meta(result, 1.24), "Gemma 4 E2B · 1,2 s · CPU statt GPU")

    def test_model_names_are_readable(self) -> None:
        for model, shown in (
            ("gemma-4-e2b", "Gemma 4 E2B"), ("gemma4:e2b", "Gemma 4 E2B"), ("gemma3:12b", "Gemma 3 12B"),
            ("proofread", "Lokales Modell"), ("org/Some-Model-GGUF", "Some-Model-GGUF"), ("x" * 99, "x" * 32),
        ):
            self.assertEqual(format_model(model), shown)

    def test_only_an_on_demand_server_waits_for_its_ready_file(self) -> None:
        stub = StubServer()
        self.addCleanup(stub.close)
        missing = str(self.dir / "ready")
        self.assertEqual(request_correction("hallo", stub.endpoint(ready_file=missing)).text, "Hallo Welt.")
        with self.assertRaises(ProofreadClientError) as caught:
            request_correction("hallo", stub.endpoint(ready_file=missing, on_demand=True))
        self.assertEqual((caught.exception.kind, len(stub.requests)), ("not-ready", 1))
        (self.dir / "ready").touch()
        request_correction("hallo", stub.endpoint(ready_file=missing, on_demand=True))

    def test_the_advice_fits_the_kind_of_server(self) -> None:
        other = EndpointConfig(name="x", base_url="http://127.0.0.1:1/v1", model="m")
        guessed = EndpointConfig(name="x", base_url="http://127.0.0.1:1/v1", model="m", guessed=True)
        no_key = EndpointConfig(name="x", base_url="http://127.0.0.1:1/v1", model="m", guessed=True, api_key_file="/none")
        for endpoint, command in (
            (other, "proofread --check-health"), (guessed, "proofread setup"), (no_key, "proofread setup"),
        ):
            with self.assertRaises(ProofreadClientError) as caught:
                request_correction("hallo welt", endpoint)
            self.assertEqual(error_text(caught.exception).command, command)

    def test_status_files_come_from_the_config(self) -> None:
        path = self.dir / "config.json"
        fields = {"off_file": "/o", "weights_file": "/w", "weights_bytes": 7, "backend_file": "/b"}
        path.write_text(json.dumps({"endpoints": [{"base_url": "http://x/v1", **fields}]}), encoding="utf-8")
        endpoint = load_config(path).endpoints[0]
        self.assertEqual({name: getattr(endpoint, name) for name in fields}, fields)


class ForeignListenerTests(unittest.TestCase):
    """Someone else has the port of the local service: they must get neither text nor key."""

    def setUp(self) -> None:
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (self.dir / "model.gguf").touch()
        (self.dir / "backend").write_text("cpu\n", encoding="utf-8")
        self.received = b""
        self.connections = 0
        listener = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(listener.close)
        self.port = listener.getsockname()[1]
        threading.Thread(target=self.listen, args=(listener,), daemon=True).start()
        self.endpoint = EndpointConfig(
            name="local", base_url=f"http://127.0.0.1:{self.port}/v1", model="m", api_key="geheim", timeout_s=5,
            health_timeout_s=5, off_file=str(self.dir / "off"), weights_file=str(self.dir / "model.gguf"),
            weights_bytes=1000, backend_file=str(self.dir / "backend"),
        )  # fmt: skip

    def listen(self, listener: socket.socket) -> None:
        with contextlib.suppress(OSError):
            while True:
                connection, _ = listener.accept()
                self.connections += 1
                with connection:
                    data = chunk = connection.recv(65536)
                    while chunk and data.startswith(b"POST") and not data.endswith(b"}"):  # then the body
                        chunk = connection.recv(65536)
                        data += chunk
                    self.received += data
                    connection.sendall(b"HTTP/1.1 500 x\r\nContent-Length: 0\r\n\r\n")

    def ask_everything(self) -> str:
        """Every way to send something; return the kind of the error."""
        self.assertFalse(check_endpoint_health(self.endpoint)[0])
        with self.assertRaises(ProofreadClientError) as caught:
            request_correction("privater text", self.endpoint)
        both = ProofreadConfig(endpoints=[self.endpoint, self.endpoint])
        with self.assertRaises(ProofreadClientError):
            proofread_with_fallback("privater text", both)
        return caught.exception.kind

    def test_nothing_is_sent_while_the_service_is_not_running(self) -> None:
        for kind, change in (
            ("off", (self.dir / "off").touch),
            ("down", (self.dir / "backend").unlink),
            ("weights-missing", (self.dir / "model.gguf").unlink),
            ("downloading", (self.dir / "model.gguf.part").touch),
        ):
            with self.subTest(kind):
                change()
                self.assertEqual(self.ask_everything(), kind)
                (self.dir / "off").unlink(missing_ok=True)
                (self.dir / "backend").touch()
        self.assertEqual((self.connections, self.received), (0, b""))

    def test_nothing_is_sent_to_another_user_after_a_crash(self) -> None:
        for owners in ({4711}, {os.getuid(), 4711}, set()):
            with self.subTest(owners), mock.patch.object(client, "_listener_owners", return_value=owners):
                self.assertEqual(self.ask_everything(), "foreign")
        self.assertEqual(self.received, b"")

    def test_the_service_root_and_own_programs_are_trusted(self) -> None:
        service = os.stat(self.dir / "backend").st_uid
        for owners in ({service}, {0}, {os.getuid()}, None):  # None: /proc doesn't say
            self.received = b""
            with self.subTest(owners), mock.patch.object(client, "_listener_owners", return_value=owners):
                self.assertEqual(self.ask_everything(), "http")
            self.assertIn(b"privater text", self.received)
        # The service has its own user. Its status file tells which one.
        real_stat = os.stat
        fake_stat = lambda path, **kw: mock.Mock(st_uid=4711) if str(path).endswith("backend") else real_stat(path, **kw)  # noqa: E731
        with mock.patch.object(client.os, "stat", fake_stat), mock.patch.object(client, "_listener_owners", return_value={4711}):
            self.assertEqual(self.ask_everything(), "http")

    def test_the_warm_up_of_the_service_sends_nothing_to_someone_else(self) -> None:
        """It gets its server from the environment. The port may be taken before the server starts."""
        (self.dir / "key").write_text("geheim", encoding="utf-8")
        env = {
            "PROOFREAD_BASE_URL": self.endpoint.base_url, "PROOFREAD_API_KEY_FILE": str(self.dir / "key"),
            "PROOFREAD_OFF_FILE": self.endpoint.off_file, "PROOFREAD_WEIGHTS_FILE": self.endpoint.weights_file,
            "PROOFREAD_BACKEND_FILE": self.endpoint.backend_file, "XDG_CONFIG_HOME": str(self.dir),
        }

        def warm_up() -> str:
            err = io.StringIO()
            with mock.patch.dict(os.environ, env, clear=True), contextlib.redirect_stderr(err):
                self.assertEqual(cli.main(["--warm-up"]), 1)
            return err.getvalue()

        with mock.patch.object(client, "_listener_owners", return_value={4711}):
            self.assertIn("gehört einem anderen Benutzer (4711)", warm_up())
        (self.dir / "off").touch()
        self.assertIn("ausgeschaltet", warm_up())
        (self.dir / "off").unlink()
        (self.dir / "model.gguf").unlink()
        self.assertIn("noch nicht heruntergeladen", warm_up())
        (self.dir / "model.gguf.part").touch()
        self.assertIn("Modell wird heruntergeladen\n", warm_up())  # without a wrong "0 %"
        self.assertEqual(self.received, b"")

        (self.dir / "model.gguf").touch()
        self.assertIn("HTTP 500", warm_up())  # its own server gets the request
        self.assertIn(b"Bearer geheim", self.received)

    def test_other_servers_are_not_checked(self) -> None:
        """Ollama, for example, runs as its own user."""
        plain = EndpointConfig(name="x", base_url=self.endpoint.base_url, model="m")
        with mock.patch.object(client, "_listener_owners", side_effect=AssertionError):
            with self.assertRaises(ProofreadClientError) as caught:
                request_correction("hallo", plain)
        self.assertEqual(caught.exception.kind, "http")

    def test_real_listeners_are_found(self) -> None:
        self.assertEqual(client._listener_owners("127.0.0.1", self.port), {os.getuid()})
        with socket.create_server(("0.0.0.0", 0)) as everywhere:
            self.assertEqual(client._listener_owners("127.0.0.1", everywhere.getsockname()[1]), {os.getuid()})
        with socket.socket() as unused:
            unused.bind(("127.0.0.1", 0))  # has the port, but doesn't listen
            self.assertEqual(client._listener_owners("127.0.0.1", unused.getsockname()[1]), set())

    def test_the_kernel_table(self) -> None:
        def words(address: str) -> str:
            """How this computer writes an address in /proc/net/tcp."""
            raw = socket.inet_pton(socket.AF_INET6 if ":" in address else socket.AF_INET, address)
            return "".join(f"{word:08X}" for word in struct.unpack(f"={len(raw) // 4}I", raw))

        def table(*rows: tuple[str, int, str, int]) -> str:
            lines = [f"{i}: {words(a)}:{port:04X} 0:0 {state} 0:0 0:0 0 {uid} 0" for i, (a, port, state, uid) in enumerate(rows)]
            return "\n".join(["  sl  local_address", *lines]) + "\n"

        cases = (
            ([("127.0.0.1", 80, "0A", 5)], [], {5}),
            ([("127.0.0.1", 81, "0A", 5), ("127.0.0.1", 80, "01", 6), ("192.0.2.1", 80, "0A", 7)], [], set()),
            ([], [("::ffff:127.0.0.1", 80, "0A", 8)], {8}),
            ([], [("::", 80, "0A", 9)], {9}),
            # The kernel prefers the exact address, so the other one gets nothing.
            ([("127.0.0.1", 80, "0A", 5)], [("::", 80, "0A", 9), ("::1", 80, "0A", 9)], {5}),
            ([("0.0.0.0", 80, "0A", 5)], None, {5}),  # without IPv6
            (None, [], None),
        )
        for tcp, tcp6, expected in cases:
            files = {"/proc/net/tcp": tcp, "/proc/net/tcp6": tcp6}

            def read(path: Path, files: dict = files, **_options: object) -> str:
                if files[str(path)] is None:
                    raise FileNotFoundError
                return table(*files[str(path)])

            with self.subTest(tcp=tcp, tcp6=tcp6), mock.patch.object(Path, "read_text", read):
                self.assertEqual(client._listener_owners("127.0.0.1", 80), expected)

    def test_an_on_demand_service_has_no_status_file_before_the_first_request(self) -> None:
        (self.dir / "backend").unlink()
        self.endpoint = replace(self.endpoint, on_demand=True)
        with mock.patch.object(client, "_listener_owners", return_value={0}):  # systemd's socket
            with self.assertRaises(ProofreadClientError) as caught:
                request_correction("privater text", self.endpoint)
        self.assertEqual(caught.exception.kind, "http")


class LoadTaskTests(unittest.TestCase):
    def test_result_error_and_cancel(self) -> None:
        stub = StubServer()
        self.addCleanup(stub.close)
        task = LoadTask(check_loader("hallo welt", stub.config())).start()
        self.assertTrue(task.join(5))
        self.assertEqual(task.result.plan.apply(), "Hallo Welt.")

        def broken(_cancel: object, _progress: object) -> None:
            raise ValueError("Fehler im Programm")

        task = LoadTask(broken).start()
        self.assertTrue(task.join(5))
        self.assertIsInstance(task.error, ValueError)

        stub.gate.clear()
        task = LoadTask(check_loader("hallo welt", stub.config())).start()
        self.assertTrue(stub.received.wait(5))
        task.cancel()
        self.assertTrue(task.join(5))
        self.assertIsNone(task.result)
        self.assertIsInstance(task.error, RequestCancelled)


if __name__ == "__main__":
    unittest.main()
