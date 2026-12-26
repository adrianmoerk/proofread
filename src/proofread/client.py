"""Deterministic copy-editing client for llama-server and other OpenAI-compatible servers."""

from __future__ import annotations

from dataclasses import dataclass, field
import http.client
import json
import os
from pathlib import Path
import socket
import struct
import threading
import time
from typing import Any, Callable
import urllib.parse

from .config import EndpointConfig, ProofreadConfig
from .prompts import DEFAULT_PRESET, PRESETS

# How long to wait for a server that is up but still loading its model.
STARTUP_WAIT_S = 45.0
_STARTUP_POLL_S = 0.25
# Upper bound for one answer; the endpoint timeout only limits silence.
_MAX_ANSWER_S = 180.0


class ProofreadClientError(RuntimeError):
    """Raised when no configured LLM endpoint can answer.

    `kind` selects the wording in the popup (see messages.py), and `command` can name
    what to run in a terminal.
    """

    def __init__(self, message: str, *, kind: str = "error", command: str = "") -> None:
        super().__init__(message)
        self.kind = kind
        self.command = command


class RequestCancelled(ProofreadClientError):
    """The user cancelled; never shown as an error."""

    def __init__(self) -> None:
        super().__init__("Abgebrochen.", kind="cancelled")


class _ServerStarting(Exception):
    """The server is up but its model isn't loaded yet."""


class _UnknownParameter(Exception):
    """The server doesn't accept one of the optional parameters."""


class CancelToken:
    """Lets another thread abort a running request by closing its connection."""

    def __init__(self) -> None:
        self._event = threading.Event()
        self._lock = threading.Lock()
        self._sock: socket.socket | None = None

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()

    def raise_if_cancelled(self) -> None:
        if self.cancelled:
            raise RequestCancelled()

    def wait(self, seconds: float) -> None:
        if self._event.wait(seconds):
            raise RequestCancelled()

    def attach(self, sock: socket.socket | None) -> None:
        with self._lock:
            self._sock = sock
        if sock is not None:
            self.raise_if_cancelled()

    def cancel(self) -> None:
        with self._lock:
            self._event.set()
            if self._sock is not None:
                # Wakes up the blocked reader; llama-server sees the closed
                # connection and stops generating.
                try:
                    self._sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass


@dataclass(frozen=True)
class Progress:
    """What a running request is doing: asking, starting, reading or writing."""

    phase: str
    fraction: float = 0.0


@dataclass(frozen=True)
class CompletionResult:
    text: str
    endpoint_name: str
    model: str
    timings: dict[str, Any] = field(default_factory=dict)
    backend_note: str = ""


def _estimate_max_tokens(text: str) -> int:
    # ~3 chars/token worst case for German + headroom for punctuation/umlauts.
    est = int(len(text) / 2.2) + 96
    return max(128, min(est, 4096))


def server_problem(ep: EndpointConfig) -> ProofreadClientError | None:
    """Explain from the module's state files why the local server isn't running."""
    if ep.off_file and os.path.exists(ep.off_file):
        return ProofreadClientError(
            f"{ep.name}: ausgeschaltet — mit 'proofread-llm-on' einschalten", kind="off"
        )
    if not ep.weights_file:
        return None
    weights = Path(ep.weights_file)
    try:
        weights.stat()
        return None
    except FileNotFoundError:
        pass
    except OSError:
        return None  # not readable for this user, so nothing is known
    try:
        done = weights.with_name(f"{weights.name}.part").stat().st_size
    except OSError:
        return ProofreadClientError(f"{ep.name}: Modell noch nicht heruntergeladen", kind="weights-missing")
    percent = f" ({min(99, done * 100 // ep.weights_bytes)} %)" if ep.weights_bytes else ""
    return ProofreadClientError(f"{ep.name}: Modell wird heruntergeladen{percent}", kind="downloading")


def _stopped(ep: EndpointConfig) -> ProofreadClientError | None:
    """Why nothing may be sent now. While the service isn't running, any local user can
    listen on its port, and would get the key and the text."""
    problem = server_problem(ep)
    if problem is not None or not ep.backend_file or ep.on_demand:
        return problem
    try:
        os.stat(ep.backend_file)
    except FileNotFoundError:
        return ProofreadClientError(f"{ep.name}: der Dienst läuft nicht", kind="down")
    except OSError:
        pass  # not readable for this user, so nothing is known
    return None


def _listener_owners(host: str, port: int) -> set[int] | None:
    """User ids of the programs that get connections to this local address. None: unknown."""
    exact: set[int] = set()
    any_address: set[int] = set()
    address = socket.inet_pton(socket.AF_INET6 if ":" in host else socket.AF_INET, host)
    for path in ("/proc/net/tcp", "/proc/net/tcp6"):
        try:
            rows = Path(path).read_text(encoding="ascii").splitlines()[1:]
        except FileNotFoundError:
            if path.endswith("6"):
                continue  # IPv6 is off
            return None
        except OSError:
            return None
        for row in rows:
            # number, local address, remote address, state, queues, timer, retransmits, user id
            fields = row.split()
            words, _, hex_port = fields[1].partition(":")
            if fields[3] != "0A" or int(hex_port, 16) != port:  # 0A: listens
                continue
            local = b"".join(struct.pack("=I", int(words[i : i + 8], 16)) for i in range(0, len(words), 8))
            if local in (address, b"\0" * 10 + b"\xff\xff" + address):
                exact.add(int(fields[7]))
            elif not any(local):
                any_address.add(int(fields[7]))
    return exact or any_address  # the kernel prefers the exact address, too


def _check_listener(ep: EndpointConfig, sock: socket.socket) -> None:
    """Make sure that the service itself has its port, before anything is sent.

    After a crash its files can still be there, and someone else may have been faster.
    Whoever wrote backend_file runs the server. Root and the user's own programs could
    read the text and the key anyway.
    """
    host, port = sock.getpeername()[:2]
    if not ep.backend_file or not (host.startswith("127.") or host == "::1"):
        return
    trusted = {0, os.getuid()}
    try:
        trusted.add(os.stat(ep.backend_file).st_uid)
    except FileNotFoundError:
        pass
    except OSError:
        return
    owners = _listener_owners(host, port)
    if owners is not None and (not owners or not owners <= trusted):
        who = ", ".join(map(str, sorted(owners))) or "unbekannt"
        raise ProofreadClientError(f"{ep.name}: Port {port} gehört einem anderen Benutzer ({who})", kind="foreign")


def backend_note(ep: EndpointConfig) -> str:
    """Say when the server fell back to the CPU, else return an empty string."""
    try:
        backend = Path(ep.backend_file).read_text(encoding="utf-8").strip() if ep.backend_file else ""
    except OSError:
        return ""
    return "CPU statt GPU" if backend == "cpu-fallback" else ""


def _connect(endpoint: EndpointConfig, timeout_s: float) -> tuple[http.client.HTTPConnection, str]:
    """A connection to the server, and the path in front of /chat/completions.

    http.client ignores proxies and never follows redirects, so the bearer key only ever
    reaches the configured address.
    """
    url = urllib.parse.urlsplit(endpoint.base_url)
    kind = http.client.HTTPSConnection if url.scheme == "https" else http.client.HTTPConnection
    return kind(url.hostname or "127.0.0.1", url.port, timeout=timeout_s), url.path.rstrip("/")


def _headers(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"} if key else {}


def _get(endpoint: EndpointConfig, path: str, key: str) -> tuple[int, Any]:
    """Return (status, JSON or None). `path` starts at the root for /health, else after /v1."""
    conn, prefix = _connect(endpoint, endpoint.health_timeout_s)
    try:
        conn.connect()
        _check_listener(endpoint, conn.sock)
        conn.request("GET", (prefix.removesuffix("/v1") if path == "/health" else prefix) + path, headers=_headers(key))
        with conn.getresponse() as resp:
            body = resp.read(1_000_000).decode("utf-8", errors="replace")
            try:
                return resp.status, json.loads(body)
            except json.JSONDecodeError:
                return resp.status, None
    finally:
        conn.close()


def _check_models(endpoint: EndpointConfig, key: str) -> tuple[bool, str]:
    """For servers without llama-server's /health, such as Ollama, LM Studio and vLLM."""
    status, body = _get(endpoint, "/models", key)
    if status in (401, 403):
        return False, "der Server lehnt den API-Key ab"
    if status != 200:
        return False, f"HTTP {status}"
    rows = body.get("data") if isinstance(body, dict) else None
    models = [str(row.get("id")) for row in rows or [] if isinstance(row, dict)]
    if models and not {endpoint.model, f"{endpoint.model}:latest"} & set(models):
        shown = ", ".join(models[:5]) + (" …" if len(models) > 5 else "")
        return True, f"ok, aber das Modell {endpoint.model} steht nicht in seiner Liste ({shown})"
    return True, "ok"


def check_endpoint_health(ep: EndpointConfig) -> tuple[bool, str]:
    """Quickly ask whether the server is up, and verify that the API key is readable."""
    key, key_err = ep.resolve_api_key()
    if key_err:
        return False, str(server_problem(ep) or key_err)
    problem = _stopped(ep)
    if problem is not None:
        return False, str(problem)
    try:
        status, body = _get(ep, "/health", key)
        if status == 503:
            return False, "Modell wird geladen"
        if status == 200 and isinstance(body, dict) and "status" in body:
            state, note = str(body["status"]), backend_note(ep)
            return state in ("ok", "ready", "no slot available"), f"{state} ({note})" if note else state
        return _check_models(ep, key)
    except Exception as exc:
        return False, _without_key(str(exc), key)


def _payloads(text: str, endpoint: EndpointConfig, system_prompt: str) -> list[dict]:
    """The request in up to three versions, for servers that reject what they don't know."""
    plain: dict = {
        "model": endpoint.model,
        "temperature": 0.0,
        "top_p": 1.0,
        "seed": 42,
        "stream": True,
        "max_tokens": _estimate_max_tokens(text),
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": text},
        ],
    }
    llama = {**plain, "return_progress": True, "cache_prompt": True}  # llama-server
    if not endpoint.disable_thinking:
        return [llama, plain]
    # Thinking costs seconds and can use up max_tokens. vLLM and llama-server know the
    # first switch, Ollama only the second one.
    quiet = {**llama, "chat_template_kwargs": {"enable_thinking": False}}
    return [{**quiet, "reasoning_effort": "none"}, quiet, plain]


def _read_answer(
    resp: http.client.HTTPResponse,
    endpoint: EndpointConfig,
    text: str,
    key: str,
    token: CancelToken,
    report: Callable[[Progress], None],
) -> CompletionResult:
    """Collect a streamed answer, or a plain JSON one from servers without streaming."""
    parts: list[str] = []
    finish_reason = ""
    model = endpoint.model
    timings: dict[str, Any] = {}

    if "text/event-stream" in (resp.getheader("Content-Type") or ""):
        deadline = time.monotonic() + _MAX_ANSWER_S
        written = 0
        for raw in resp:
            token.raise_if_cancelled()
            if time.monotonic() > deadline:
                raise TimeoutError("Antwort dauert zu lange")
            line = raw.decode("utf-8", errors="replace").strip()
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                break
            chunk = json.loads(data)
            if chunk.get("error"):
                raise ProofreadClientError(f"{endpoint.name}: {_without_key(_error_message(chunk), key)}", kind="http")
            model = str(chunk.get("model") or model)
            timings = chunk.get("timings") or timings
            for choice in chunk.get("choices") or []:
                piece = (choice.get("delta") or {}).get("content")
                if piece:
                    parts.append(str(piece))
                    written += len(piece)
                finish_reason = choice.get("finish_reason") or finish_reason
            prompt = chunk.get("prompt_progress") or {}
            if written:
                report(Progress("writing", min(1.0, written / max(1, len(text)))))
            elif prompt.get("total"):
                report(Progress("reading", min(1.0, prompt.get("processed", 0) / prompt["total"])))
        token.raise_if_cancelled()
        if not finish_reason:
            # A dropped connection must never pass as a corrected text.
            raise ProofreadClientError(f"{endpoint.name}: Antwort unvollständig", kind="bad-answer")
    else:
        data = json.loads(resp.read().decode("utf-8", errors="replace"))
        token.raise_if_cancelled()
        choice = data["choices"][0]
        if choice["message"].get("content") is None:
            raise KeyError("empty content")
        parts.append(str(choice["message"]["content"]))
        finish_reason = choice.get("finish_reason") or "stop"
        model = str(data.get("model") or model)
        timings = data.get("timings") or {}

    if finish_reason == "length":
        raise ProofreadClientError(
            f"{endpoint.name}: Antwort wurde am Token-Limit abgeschnitten (Text ggf. kürzen).",
            kind="too-long",
        )
    return CompletionResult(
        text="".join(parts),
        endpoint_name=endpoint.name,
        model=model,
        timings=timings,
        backend_note=backend_note(endpoint),
    )


def _down_kind(endpoint: EndpointConfig) -> str:
    return "not-set-up" if endpoint.guessed else "down" if endpoint.is_managed else "unreachable"


def _error_message(body: dict) -> str:
    error = body.get("error")
    return str(error.get("message") if isinstance(error, dict) else error)


def _without_key(message: str, key: str) -> str:
    """Shorten foreign error text, and never repeat the key a server or library quotes."""
    return (message.replace(key, "…") if key else message)[:200]


def _request_once(
    text: str,
    endpoint: EndpointConfig,
    payload: dict,
    key: str,
    timeout_s: float,
    token: CancelToken,
    report: Callable[[Progress], None],
) -> CompletionResult:
    problem = _stopped(endpoint)
    if problem is not None:
        raise problem
    conn, prefix = _connect(endpoint, timeout_s)
    try:
        conn.connect()
        token.attach(conn.sock)
        _check_listener(endpoint, conn.sock)
        body = json.dumps(payload).encode("utf-8")
        headers = {"Content-Type": "application/json", **_headers(key)}
        conn.request("POST", f"{prefix}/chat/completions", body=body, headers=headers)
        with conn.getresponse() as resp:
            if resp.status == 200:
                return _read_answer(resp, endpoint, text, key, token, report)
            detail = resp.read().decode("utf-8", errors="replace")
            if resp.status == 503 and "Loading model" in detail:
                raise _ServerStarting
            message = f"{endpoint.name}: HTTP {resp.status}: {_without_key(detail, key)}"
            if resp.status in (400, 422):
                raise _UnknownParameter(message)
            if resp.status == 404 and "model" in detail.lower():
                ollama = "ollama" in endpoint.name.lower() or conn.port == 11434
                command = f"ollama pull {endpoint.model}" if ollama else ""
                raise ProofreadClientError(message, kind="model-missing", command=command)
            raise ProofreadClientError(message, kind="auth" if resp.status in (401, 403) else "http")
    except (ProofreadClientError, _ServerStarting, _UnknownParameter):
        raise
    except Exception as exc:
        token.raise_if_cancelled()
        no_answer = f"{endpoint.name}: {endpoint.base_url} antwortet nicht ({_without_key(str(exc), key)})"
        # The unit is active, but llama-server doesn't listen yet.
        if isinstance(exc, ConnectionRefusedError) and endpoint.backend_file and os.path.exists(endpoint.backend_file):
            raise _ServerStarting from exc
        if isinstance(exc, OSError):
            kind = "timeout" if isinstance(exc, TimeoutError) else _down_kind(endpoint)
            raise ProofreadClientError(no_answer, kind=kind) from exc
        raise ProofreadClientError(f"{endpoint.name}: {_without_key(str(exc), key)}", kind="bad-answer") from exc
    finally:
        token.attach(None)
        conn.close()


def request_correction(
    text: str,
    endpoint: EndpointConfig,
    *,
    system_prompt: str = PRESETS[DEFAULT_PRESET],
    timeout_s: float | None = None,
    cancel: CancelToken | None = None,
    on_progress: Callable[[Progress], None] | None = None,
) -> CompletionResult:
    """Send a deterministic (temperature=0) proofreading request to one endpoint.

    `timeout_s` limits how long the server may stay silent, not the whole answer,
    so long texts on slow hardware still finish.
    """
    token = cancel or CancelToken()
    report = on_progress or (lambda _progress: None)

    # A server that starts on demand must not be woken up for nothing. Any other server
    # is simply asked: if it answers, it doesn't matter what the file says.
    ready_err = endpoint.check_ready() if endpoint.on_demand else ""
    if ready_err:
        raise ProofreadClientError(f"{endpoint.name}: {ready_err}", kind="not-ready")

    key, key_err = endpoint.resolve_api_key()
    if key_err:
        kind = "not-set-up" if endpoint.guessed else "auth"
        raise server_problem(endpoint) or ProofreadClientError(f"{endpoint.name}: {key_err}", kind=kind)

    effective_timeout = timeout_s if timeout_s is not None else endpoint.timeout_s
    payloads = _payloads(text, endpoint, system_prompt)
    give_up = time.monotonic() + STARTUP_WAIT_S
    while True:
        token.raise_if_cancelled()
        try:
            return _request_once(text, endpoint, payloads[0], key, effective_timeout, token, report)
        except _UnknownParameter as exc:
            payloads.pop(0)
            if not payloads:
                raise ProofreadClientError(str(exc), kind="http") from exc
        except _ServerStarting as exc:
            if time.monotonic() >= give_up:
                raise ProofreadClientError(f"{endpoint.name}: Modell startet noch", kind="starting") from exc
            report(Progress("starting"))
            token.wait(_STARTUP_POLL_S)


def proofread_with_fallback(
    text: str,
    config: ProofreadConfig,
    *,
    cancel: CancelToken | None = None,
    on_progress: Callable[[Progress], None] | None = None,
) -> CompletionResult:
    """Try configured endpoints in priority order, picking the first healthy responder."""
    if not config.endpoints:
        raise ProofreadClientError("In config.json steht kein Server (endpoints).", kind="not-set-up")

    # With several endpoints, ask first which ones are up, so a stopped server costs
    # milliseconds and not a whole timeout.
    ordered = list(config.endpoints)
    if len(ordered) > 1:
        healthy: list[EndpointConfig] = []
        skipped: list[str] = []
        for ep in ordered:
            if cancel is not None:
                cancel.raise_if_cancelled()
            if ep.on_demand:
                # Never wake an on-demand socket during health pre-probing.
                err = ep.check_ready() or ep.resolve_api_key()[1]
                if not err:
                    healthy.append(ep)
                else:
                    skipped.append(f"{ep.name} ({err})")
                continue
            ok, detail = check_endpoint_health(ep)
            if ok:
                healthy.append(ep)
            else:
                skipped.append(f"{ep.name} ({detail})")
        if not healthy:
            problem = server_problem(ordered[-1])
            raise ProofreadClientError(
                "Kein Server erreichbar: " + "; ".join(skipped),
                kind=problem.kind if problem else _down_kind(ordered[-1]),
            )
        ordered = healthy

    errors: list[ProofreadClientError] = []
    for ep in ordered:
        try:
            return request_correction(
                text,
                ep,
                system_prompt=config.system_prompt,
                timeout_s=min(ep.timeout_s, config.request_timeout_s),
                cancel=cancel,
                on_progress=on_progress,
            )
        except RequestCancelled:
            raise
        except ProofreadClientError as exc:
            errors.append(exc)

    if len(errors) == 1:
        raise errors[0]
    raise ProofreadClientError(
        "Kein Server hat geantwortet: " + "; ".join(str(e) for e in errors),
        kind=errors[-1].kind,
        command=errors[-1].command,
    )
