"""A stand-in for llama-server: streams a fixed answer and notices cancelled requests."""

from __future__ import annotations

import http.server
import json
import select
import socket
import threading

from proofread.config import EndpointConfig, ProofreadConfig


class StubServer:
    """`gate` holds the answer back until it is set, so tests control the timing."""

    def __init__(self, answer: str = "Hallo Welt.") -> None:
        self.answer = answer
        self.gate = threading.Event()
        self.gate.set()
        self.received = threading.Event()
        self.client_left = threading.Event()
        self.requests: list[dict] = []
        self.loading_replies = 0  # answer this many requests with "Loading model"
        self.status = 200
        self.finish_reason: str | None = "stop"
        self.headers: dict[str, str] = {}
        self.error: dict = {"error": "stub"}
        self.error_in_stream = False
        self.rejects: tuple[str, ...] = ()  # parameters this server doesn't know
        self.reject_status = 400
        self.gets: list[str] = []
        stub = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_args: object) -> None:
                return

            def do_GET(self) -> None:
                stub.gets.append(self.path)
                stub._send(self, stub.status if stub.status != 200 else 404, b"{}")

            def do_POST(self) -> None:
                body = self.rfile.read(int(self.headers["Content-Length"]))
                if not body:  # cancelled before the text was sent
                    stub.client_left.set()
                    return
                stub.requests.append(json.loads(body))
                try:
                    stub._reply(self)
                except OSError:
                    stub.client_left.set()

        self._httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._httpd.daemon_threads = True
        self.port = self._httpd.server_address[1]
        threading.Thread(target=self._httpd.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.gate.set()
        self._httpd.shutdown()
        self._httpd.server_close()

    def endpoint(self, **extra: object) -> EndpointConfig:
        return EndpointConfig(
            name="stub", base_url=f"http://127.0.0.1:{self.port}/v1", model="gemma-4-e2b", **extra
        )

    def config(self, **extra: object) -> ProofreadConfig:
        return ProofreadConfig(endpoints=[self.endpoint()], **extra)

    def _reply(self, handler: http.server.BaseHTTPRequestHandler) -> None:
        if self.loading_replies or self.status != 200:
            loading = bool(self.loading_replies)
            self.loading_replies = max(0, self.loading_replies - 1)
            raw = b'{"error":{"message":"Loading model","code":503}}' if loading else json.dumps(self.error).encode()
            self._send(handler, 503 if loading else self.status, raw)
            return
        unknown = [name for name in self.rejects if name in self.requests[-1]]
        if unknown:
            self._send(handler, self.reject_status, json.dumps({"error": f"unbekannt: {unknown[0]}"}).encode())
            return
        handler.send_response(200)
        handler.send_header("Content-Type", "text/event-stream")
        handler.end_headers()
        self._event(handler, {"choices": [{"delta": {}}], "prompt_progress": {"total": 100, "processed": 50}})
        self.received.set()
        while not self.gate.wait(0.01):
            if self._left(handler.connection):
                self.client_left.set()
                return
        if self.error_in_stream:
            self._event(handler, self.error)
            return
        for word in self.answer.split(" "):
            piece = word if word == self.answer.split(" ")[0] else f" {word}"
            self._event(handler, {"model": "gemma-4-e2b", "choices": [{"delta": {"content": piece}}]})
        if self.finish_reason is None:
            return  # the connection drops in the middle of the answer
        self._event(
            handler,
            {
                "choices": [{"delta": {}, "finish_reason": self.finish_reason}],
                "timings": {"cache_n": 400, "prompt_n": 20, "predicted_per_second": 30.0},
            },
        )
        handler.wfile.write(b"data: [DONE]\n\n")

    def _send(self, handler: http.server.BaseHTTPRequestHandler, status: int, raw: bytes) -> None:
        handler.send_response(status)
        for name, value in self.headers.items():
            handler.send_header(name, value)
        handler.send_header("Content-Length", str(len(raw)))
        handler.end_headers()
        handler.wfile.write(raw)

    @staticmethod
    def _event(handler: http.server.BaseHTTPRequestHandler, data: dict) -> None:
        handler.wfile.write(b"data: " + json.dumps(data).encode() + b"\n\n")
        handler.wfile.flush()

    @staticmethod
    def _left(connection: socket.socket) -> bool:
        readable, _, _ = select.select([connection], [], [], 0)
        return bool(readable) and connection.recv(1, socket.MSG_PEEK) == b""
