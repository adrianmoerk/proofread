"""Warm-up for the server and a small speed and quality check with made-up texts."""

from __future__ import annotations

import difflib
import json
import statistics
import sys
import time

from .client import Progress, ProofreadClientError, request_correction
from .config import ProofreadConfig
from .diff_guard import build_plan

_WARM_UP_LIMIT_S = 600.0

# (input, expected result after the diff guard). Synthetic, from short to long.
SAMPLES = (
    (
        "kannst du mir das file nochmal schicken",
        "Kannst du mir das File nochmal schicken?",
    ),
    (
        "ich hab das update gestern eingespielt und jetzt laeuft der server wieder",
        "Ich hab das Update gestern eingespielt, und jetzt läuft der Server wieder.",
    ),
    (
        "das backup laeuft jede nacht um drei und schickt danach eine mail an das team aber "
        "am wochenende bricht die verbindung manchmal ab",
        "Das Backup läuft jede Nacht um drei und schickt danach eine Mail an das Team, aber "
        "am Wochenende bricht die Verbindung manchmal ab.",
    ),
    (
        "hallo zusammen, wir muessen das release leider verschieben weil im letzten test noch zwei fehler "
        "aufgetaucht sind. der erste betrifft den login und der zweite die suche. ich kuemmere mich heute "
        "um beide und melde mich sobald der fix deployed ist. bitte testet danach nochmal alles auf euren "
        "geraeten und schreibt mir falls euch etwas auffaellt",
        "Hallo zusammen, wir müssen das Release leider verschieben, weil im letzten Test noch zwei Fehler "
        "aufgetaucht sind. Der erste betrifft den Login und der zweite die Suche. Ich kümmere mich heute "
        "um beide und melde mich, sobald der Fix deployed ist. Bitte testet danach nochmal alles auf euren "
        "Geräten und schreibt mir, falls euch etwas auffällt.",
    ),
)

ENGLISH_SAMPLES = (
    (
        "can you send me the file again",
        "Can you send me the file again?",
    ),
    (
        "i installed teh update yesterday and now the server works again",
        "I installed the update yesterday, and now the server works again.",
    ),
    (
        "hi everyone, we have to move the release because the last test still showed two bugs. the first "
        "one breaks the login and the second one the search. i will recieve the fix today and let you know "
        "as soon as its deployed. please test everything again and tell me if you notice anything",
        "Hi everyone, we have to move the release because the last test still showed two bugs. The first "
        "one breaks the login and the second one the search. I will receive the fix today and let you know "
        "as soon as it's deployed. Please test everything again and tell me if you notice anything.",
    ),
)


def warm_up(config: ProofreadConfig) -> int:
    """Wait until the server answers and leave the system prompt in its cache."""
    give_up = time.monotonic() + _WARM_UP_LIMIT_S
    while True:
        try:
            request_correction("ok", config.endpoints[0], system_prompt=config.system_prompt)
            return 0
        except ProofreadClientError as exc:
            if exc.kind not in ("down", "starting") or time.monotonic() >= give_up:
                print(f"Aufwärmen übersprungen: {exc}", file=sys.stderr)
                return 1
            time.sleep(1.0)


def score(original: str, answer: str, expected: str) -> tuple[int, int]:
    """(correct words, all words) of the guarded result compared with the expected one."""
    got, want = build_plan(original, answer).apply().split(), expected.split()
    matcher = difflib.SequenceMatcher(None, got, want, autojunk=False)
    return sum(block.size for block in matcher.get_matching_blocks()), len(want)


def _measure(config: ProofreadConfig, original: str, expected: str) -> dict:
    first: list[float] = []
    started = time.monotonic()

    def on_progress(progress: Progress) -> None:
        if progress.phase == "writing" and not first:
            first.append(time.monotonic() - started)

    done = request_correction(
        original, config.endpoints[0], system_prompt=config.system_prompt, on_progress=on_progress
    )
    total = time.monotonic() - started
    timings = done.timings
    right, words = score(original, done.text, expected)
    return {
        "chars": len(original),
        "first_word_s": round(first[0] if first else total, 3),
        "total_s": round(total, 3),
        "prompt_tokens_cached": timings.get("cache_n"),
        "prompt_tokens_read": timings.get("prompt_n"),
        "tokens_per_s": round(timings.get("predicted_per_second") or 0.0, 1),
        "draft_tokens": timings.get("draft_n", 0),
        "draft_tokens_accepted": timings.get("draft_n_accepted", 0),
        "words_right": right,
        "words": words,
        "backend_note": done.backend_note,
    }


def run_bench(config: ProofreadConfig, *, as_json: bool = False, rounds: int = 3) -> int:
    """Alternate the samples, so only the shared instruction can come from the cache."""
    endpoint = config.endpoints[0]
    samples = ENGLISH_SAMPLES if config.prompt_preset == "en" else SAMPLES
    rows: list[dict] = []
    try:
        # Not measured: loads the instruction.
        request_correction("ok", endpoint, system_prompt=config.system_prompt)
        for _ in range(rounds):
            for original, expected in samples:
                rows.append(_measure(config, original, expected))
    except ProofreadClientError as exc:
        print(f"Fehler: {exc}", file=sys.stderr)
        return 1

    if as_json:
        print(json.dumps({"model": endpoint.model, "runs": rows}, ensure_ascii=False, indent=2))
        return 0

    note = next((r["backend_note"] for r in rows if r["backend_note"]), "")
    print(f"{endpoint.model}{f' ({note})' if note else ''}, Median aus {rounds} Runden")
    print(f"{'Zeichen':>8} {'1. Wort':>9} {'fertig':>9} {'Token/s':>8} {'Wörter richtig':>15}")
    for index, (original, _expected) in enumerate(samples):
        runs = rows[index :: len(samples)]
        first, total, speed = (
            statistics.median(r[key] for r in runs) for key in ("first_word_s", "total_s", "tokens_per_s")
        )
        right = f"{runs[0]['words_right']}/{runs[0]['words']}"
        print(f"{len(original):>8} {first:>7.2f} s {total:>7.2f} s {speed:>8.1f} {right:>15}")
    cached = sum(r["prompt_tokens_cached"] or 0 for r in rows)
    read = sum(r["prompt_tokens_read"] or 0 for r in rows)
    drafted = sum(r["draft_tokens"] or 0 for r in rows)
    accepted = sum(r["draft_tokens_accepted"] or 0 for r in rows)
    if cached + read:
        print(f"Aus dem Cache: {cached * 100 // (cached + read)} % der Eingabe")
    if drafted:
        print(f"Vorhergesagte Token übernommen: {accepted * 100 // drafted} %")
    return 0
