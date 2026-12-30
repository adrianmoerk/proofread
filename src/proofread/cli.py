"""proofread: filter for text from stdin or the command line, plus checks and setup."""

from __future__ import annotations

import argparse
from dataclasses import replace
import json
import os
from pathlib import Path
import sys

from .bench import run_bench, warm_up
from .client import (
    CancelToken,
    CompletionResult,
    ProofreadClientError,
    check_endpoint_health,
    proofread_with_fallback,
)
from .config import ConfigError, EndpointConfig, ProofreadConfig, checked_base_url, config_path, load_config
from .daemon import send_daemon_request
from .messages import error_text
from .review import format_loader, plan_for, proofread_and_format_loader


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="proofread",
        description="Lokale Schreibprüfung für Deutsch und Englisch (stdin -> stdout oder JSON).",
        epilog="Einrichten: „proofread setup“ (Server, Sprache, Tastenkürzel), „proofread setup-models“ "
        "(ein lokales Modell laden) und „proofread setup-keybinds“ (nur die Tastenkürzel), jeweils mit --help.",
    )
    p.add_argument("text", nargs="*", help="Zu prüfender Text. Ohne ihn wird stdin gelesen.")
    p.add_argument(
        "--auto",
        action="store_true",
        help="Nur sichere Änderungen anwenden (Groß-/Kleinschreibung, Satzzeichen, Tippfehler). Ist der Standard.",
    )
    task = p.add_mutually_exclusive_group()
    task.add_argument(
        "--format",
        action="store_true",
        help="Den Text nur in Absätze gliedern. Es kommen Leerzeilen dazu, die Wörter bleiben, wie sie sind.",
    )
    task.add_argument("--both", "--format-too", action="store_true", help="Korrigieren und in Absätze gliedern.")
    p.add_argument("--json", dest="as_json", action="store_true", help="Änderungen und Ergebnis als JSON ausgeben.")
    p.add_argument("--include-rewrites", action="store_true", help="Auch Umformulierungen anwenden.")
    p.add_argument(
        "--config", type=Path, default=None, help="Pfad zur config.json (Standard: ~/.config/proofread/config.json)."
    )
    p.add_argument("--endpoint", default=None, help="Adresse des Servers überschreiben (OpenAI-kompatibel, mit /v1).")
    p.add_argument("--model", default=None, help="Modellname überschreiben.")
    p.add_argument("--check-health", action="store_true", help="Prüfen, ob die Server aus der config.json antworten.")
    p.add_argument("--bench", action="store_true", help="Tempo und Trefferquote mit eingebauten Beispieltexten messen.")
    p.add_argument(
        "--warm-up",
        action="store_true",
        help="Auf den Server warten und die feste Anweisung in seinen Cache laden (für den Server-Dienst).",
    )
    return p


def _normalize_root(url: str) -> str:
    return url.rstrip("/").removesuffix("/v1")


def _override_config(cfg: ProofreadConfig, endpoint: str | None, model: str | None) -> ProofreadConfig:
    if endpoint:
        url = checked_base_url(endpoint)
        # Keep the key and the other settings of a known server, even if /v1 is missing.
        known = next((e for e in cfg.endpoints if _normalize_root(e.base_url) == _normalize_root(url)), None)
        if known is None:
            fallback_model = cfg.endpoints[0].model if cfg.endpoints else "proofread"
            known = EndpointConfig(name="cli", base_url=url, model=fallback_model, timeout_s=cfg.request_timeout_s)
        cfg = replace(cfg, endpoints=[replace(known, base_url=url)])
    if model:
        cfg = replace(cfg, endpoints=[replace(e, model=model) for e in cfg.endpoints])
    return cfg


def probe_health(ep: EndpointConfig) -> dict:
    """One row of --check-health. Never wakes a server that starts on demand."""
    row = {"name": ep.name, "base_url": ep.base_url, "model": ep.model, "on_demand": ep.on_demand}
    if not ep.on_demand:
        ok, detail = check_endpoint_health(ep)
        return {**row, "ok": ok, "detail": detail}
    problem = ep.check_ready()
    if problem:
        return {**row, "ok": False, "not_ready": True, "detail": problem}
    problem = ep.resolve_api_key()[1]
    return {**row, "ok": not problem, "detail": problem or "startet erst bei der ersten Prüfung"}


def _check_health(cfg: ProofreadConfig, *, as_json: bool) -> int:
    rows = [probe_health(ep) for ep in cfg.endpoints]
    if as_json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
    else:
        for r in rows:
            mark = "NOT-READY" if r.get("not_ready") else "DOWN" if not r["ok"] else "ON-DEMAND" if r["on_demand"] else "OK"
            print(f"[{mark}] {r['name']} ({r['base_url']}, model={r['model']}): {r['detail']}")
    for warning in cfg.warnings:
        print(f"Hinweis: {warning}", file=sys.stderr)
    return 0 if any(r["ok"] for r in rows) else 1


def _ask_daemon(text: str, args: argparse.Namespace) -> CompletionResult | None:
    """The daemon's answer, or None if this process has to ask the server itself.

    PROOFREAD_NO_DAEMON=1 switches it off, like every other PROOFREAD_ variable: the daemon
    has its own environment and would not see them.
    """
    if args.endpoint or args.model or any(k.startswith("PROOFREAD_") and v for k, v in os.environ.items()):
        return None
    request = {"command": "check", "text": text}
    path = config_path(args.config)
    if path.is_file():
        request["config"] = str(path.absolute())
    reply = send_daemon_request(request)
    if reply is None or reply.get("ok") is not True or not isinstance(reply.get("model_output"), str):
        return None
    # Only the model's answer + warning metadata: the review below applies the personal dictionary.
    return CompletionResult(
        reply["model_output"],
        str(reply.get("endpoint")),
        str(reply.get("model")),
        warning=reply.get("completion_warning") if isinstance(reply.get("completion_warning"), str) else None,
    )


def _proofread(text: str, cfg: ProofreadConfig, args: argparse.Namespace) -> int:
    if not text.strip():
        if args.as_json:
            print(json.dumps({"original": text, "result": text, "hunks": [], "endpoint": None}, ensure_ascii=False))
        else:
            sys.stdout.write(text)
        return 0
    if len(text) > cfg.max_input_chars:
        print(f"Fehler: Eingabe zu lang ({len(text)} Zeichen, Limit {cfg.max_input_chars}).", file=sys.stderr)
        return 2

    if args.format or args.both:
        load = (format_loader if args.format else proofread_and_format_loader)(text, cfg)
        checked = load(CancelToken(), lambda _progress: None)
        plan, completion = checked.plan, checked.completion
        if plan.warning and not args.as_json:  # else nobody would know why there are no paragraphs
            print(f"Hinweis: {plan.warning}", file=sys.stderr)
    else:
        completion = _ask_daemon(text, args) or proofread_with_fallback(text, cfg)
        plan = plan_for(text, completion)
    if args.include_rewrites and not plan.suspicious:
        for h in plan.hunks:
            if h.reason != "protected":
                h.enabled = True
    if args.as_json:
        # No answer: the text was too short to ask for paragraphs.
        out = {
            **plan.to_dict(),
            "endpoint": completion.endpoint_name if completion else None,
            "model": completion.model if completion else None,
        }
        if completion and completion.partial:  # "warning" says which part is missing
            out["partial"] = True
        print(json.dumps(out, ensure_ascii=False, indent=2))
    else:
        sys.stdout.write(plan.apply() + ("\n" if args.text else ""))
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv and argv[0] in ("setup", "setup-models", "setup-keybinds"):
        from . import setup_cli

        return setup_cli.main(argv)
    args = build_parser().parse_args(argv)
    try:
        cfg = _override_config(load_config(args.config), args.endpoint, args.model)
        if args.check_health:
            return _check_health(cfg, as_json=args.as_json)
        if not cfg.endpoints:
            raise ConfigError("In config.json steht kein Server (endpoints). „proofread setup“ richtet einen ein.")
        if args.warm_up:
            return warm_up(cfg)
        if args.bench:
            return run_bench(cfg, as_json=args.as_json)
        return _proofread(" ".join(args.text) if args.text else sys.stdin.read(), cfg, args)
    except (ConfigError, ProofreadClientError) as exc:
        print(f"Fehler: {exc}", file=sys.stderr)
        text = error_text(exc)
        if text.command:
            print(f"{text.body} {text.command}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
