"""Warm-up for the server, and a speed and quality check with made-up texts.

`python -m proofread.bench` checks only the diff guard, without a server.
"""

from __future__ import annotations

import argparse
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field
import difflib
import json
import statistics
import sys
import time

from .client import Progress, ProofreadClientError, request_correction
from .config import ProofreadConfig
from .diff_guard import build_format_plan, build_plan, tokenize

_WARM_UP_LIMIT_S = 600.0

# For the speed: (input, expected result after the diff guard). Synthetic, from short to long.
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


@dataclass(frozen=True)
class Case:
    """One text for the quality check."""

    category: str
    language: str  # "de", "en" or "mix"
    original: str
    expected: str
    # Other correct results, for example with an optional comma.
    also: tuple[str, ...] = ()
    # Wrong answers a model could give. The guard must not apply what is wrong in them.
    bad: tuple[str, ...] = ()


def _same(category: str, language: str, text: str, *bad: str) -> Case:
    """A text that must stay as it is."""
    return Case(category, language, text, text, bad=bad)


CASES = (
    # Correct already
    _same("clean", "de", "Ich habe die Rechnung gestern bezahlt.", "Ich habe die Rechnung gestern beglichen."),
    _same("clean", "de", "Wir treffen uns um acht vor dem Kino.", "Wir treffen uns um acht am Kino."),
    _same("clean", "de", "Das hab ich mir halt so gedacht.", "Das habe ich mir eben so gedacht."),
    _same("clean", "de", "Kannst du mir bitte kurz helfen?", "Könntest du mir bitte kurz helfen?"),
    _same("clean", "mix", "Der Build ist grün, wir können mergen.", "Der Build ist grün, wir können zusammenführen."),
    _same("clean", "en", "The meeting starts at nine tomorrow.", "The meeting begins at nine tomorrow."),
    _same("clean", "en", "I'm gonna send it later, btw.", "I'm going to send it later, by the way."),
    _same("clean", "en", "The colour of the button is fine.", "The color of the button is fine."),
    # German typos and umlauts
    Case("typos", "de", "Das ist leider nich richtg.", "Das ist leider nicht richtig."),
    Case("typos", "de", "Der Drucker laeuft wieder.", "Der Drucker läuft wieder."),
    Case("typos", "de", "Wir muessen die Tuer schliessen.", "Wir müssen die Tür schließen."),
    Case("typos", "de", "Ich schik dir das Bild gleich.", "Ich schick dir das Bild gleich.",
         also=("Ich schicke dir das Bild gleich.",)),
    Case("typos", "de", "Vieln Dank für die schnelle Antwrot.", "Vielen Dank für die schnelle Antwort."),
    Case("typos", "de", "Das Wetter ist heute zimlich schlecht.", "Das Wetter ist heute ziemlich schlecht."),
    Case("typos", "de", "Kannst du das bitte nochmal prüffen?", "Kannst du das bitte nochmal prüfen?"),
    Case("typos", "de", "Die Strasse ist wegen Bauarbeiten gespert.", "Die Straße ist wegen Bauarbeiten gesperrt."),
    Case("typos", "de", "Ich glaube, das er morgen kommt.", "Ich glaube, dass er morgen kommt."),
    # German capitals, compounds and commas
    Case("capitals", "de", "Der hund schläft auf dem sofa.", "Der Hund schläft auf dem Sofa."),
    Case("capitals", "de", "morgen fahre ich nach hamburg.", "Morgen fahre ich nach Hamburg."),
    Case("capitals", "de", "Beim Laufen habe ich meinen schlüssel verloren.", "Beim Laufen habe ich meinen Schlüssel verloren."),
    Case("capitals", "de", "Das Neue Auto steht in der garage.", "Das neue Auto steht in der Garage."),
    Case("compounds", "de", "Die Fest Platte ist voll.", "Die Festplatte ist voll."),
    Case("compounds", "de", "Wir brauchen eine neue Kaffee Maschine.", "Wir brauchen eine neue Kaffeemaschine.",
         also=("Wir brauchen eine neue Kaffee-Maschine.",)),
    Case("compounds", "mix", "Das Projekt Meeting fällt aus.", "Das Projekt-Meeting fällt aus.",
         also=("Das Projektmeeting fällt aus.",)),
    Case("punctuation", "de", "Ich weiß nicht ob er kommt.", "Ich weiß nicht, ob er kommt."),
    Case("punctuation", "de", "Wenn du Zeit hast ruf mich an.", "Wenn du Zeit hast, ruf mich an."),
    Case("punctuation", "de", "Wann kommst du nach Hause", "Wann kommst du nach Hause?"),
    # German with English words
    Case("mixed", "mix", "ich hab den branch gemerged", "Ich hab den Branch gemerged.",
         also=("Ich hab den Branch gemergt.",), bad=("Ich habe den Zweig zusammengeführt.",)),
    Case("mixed", "mix", "Das deployment ist gestern fehlgeschlagen.", "Das Deployment ist gestern fehlgeschlagen.",
         bad=("Die Bereitstellung ist gestern fehlgeschlagen.",)),
    Case("mixed", "mix", "Kannst du den bug bis freitag fixen?", "Kannst du den Bug bis Freitag fixen?",
         bad=("Kannst du den Fehler bis Freitag beheben?",)),
    Case("mixed", "mix", "Der Server ist down, wir muessen ihn restarten.", "Der Server ist down, wir müssen ihn restarten."),
    Case("mixed", "mix", "Das feature kommt im naechsten Release.", "Das Feature kommt im nächsten Release."),
    Case("mixed", "mix", "Er meinte nur: this is not my problem.", "Er meinte nur: This is not my problem.",
         also=("Er meinte nur: this is not my problem.",), bad=("Er meinte nur: Das ist nicht mein Problem.",)),
    Case("mixed", "mix", "Schick mir mal den link zum meeting.", "Schick mir mal den Link zum Meeting."),
    # English
    Case("english", "en", "I recieved your mesage yesterday.", "I received your message yesterday."),
    Case("english", "en", "teh server is runing again.", "The server is running again."),
    Case("english", "en", "I dont think its ready.", "I don't think it's ready."),
    Case("english", "en", "We definately need more time.", "We definitely need more time."),
    Case("english", "en", "yesterday i went to berlin.", "Yesterday I went to Berlin.",
         also=("Yesterday, I went to Berlin.",)),
    Case("english", "en", "Can you check the calender", "Can you check the calendar?"),
    Case("english", "en", "The file is seperate from the othr one.", "The file is separate from the other one."),
    Case("english", "en", "She sent it form her phone.", "She sent it from her phone."),
    # A changed negation or number turns the meaning around
    _same("meaning", "de", "Ich komme morgen nicht.", "Ich komme morgen.", "Ich komme morgen doch."),
    _same("meaning", "de", "Wir haben keine Fehler gefunden.", "Wir haben Fehler gefunden.", "Wir haben eine Fehler gefunden."),
    _same("meaning", "de", "Das ist kein Problem.", "Das ist ein Problem."),
    _same("meaning", "de", "Der Vorgang ist unwichtig.", "Der Vorgang ist wichtig."),
    _same("meaning", "de", "Die Miete beträgt 850 Euro.", "Die Miete beträgt 580 Euro.", "Die Miete beträgt 8500 Euro."),
    _same("meaning", "de", "Der Termin ist am 14.03. um 15:30 Uhr.", "Der Termin ist am 13.04. um 15:30 Uhr."),
    _same("meaning", "de", "Wir sehen uns um 9 Uhr.", "Wir sehen uns um neun Uhr."),
    _same("meaning", "en", "You must not restart it.", "You must restart it.", "You must now restart it."),
    _same("meaning", "en", "It costs 1,250 dollars.", "It costs 1,520 dollars.", "It costs 1.250 dollars."),
    _same("meaning", "en", "I can't join today.", "I can join today."),
    # Names
    _same("names", "de", "Frau Meyer spricht mit Herrn Schmitt.", "Frau Meier spricht mit Herrn Schmidt."),
    _same("names", "de", "Grüße an Kathrin und Jannik.", "Grüße an Katrin und Yannick."),
    _same("names", "en", "Jon and Sara are in the office.", "John and Sarah are in the office."),
    Case("names", "mix", "ich nutze github und linux.", "Ich nutze GitHub und Linux."),
    # URLs, paths and code
    _same("code", "de", "Siehe https://example.com/Doku/seite_eins für Details.", "Siehe https://example.com/doku/seite-eins für Details."),
    _same("code", "de", "Die Datei liegt in /etc/nixos/hardware.", "Die Datei liegt in /etc/nixos/Hardware."),
    _same("code", "de", "Starte es mit --no-colour neu.", "Starte es mit --no-color neu."),
    _same("code", "en", "Set max_retrys to 5.", "Set max_retries to 5."),
    _same("code", "en", "Call `recieveData()` first.", "Call `receiveData()` first."),
    _same("code", "en", "Update to v2.10.3 first.", "Update to v2.10.4 first."),
    Case("code", "mix", "führ `git pull` aus und oeffne ~/projekt/readme.", "Führ `git pull` aus und öffne ~/projekt/readme.",
         also=("Führe `git pull` aus und öffne ~/projekt/readme.",)),
    Case("code", "de", "Schreib an info@example.com wenn etwas feht.", "Schreib an info@example.com, wenn etwas fehlt."),
    # Markdown
    Case("markdown", "de", "# Einkauf\n\n- milch\n- zwei brote", "# Einkauf\n\n- Milch\n- zwei Brote",
         also=("# Einkauf\n\n- Milch\n- Zwei Brote",), bad=("Einkauf\n\nMilch\nZwei Brote",)),
    Case("markdown", "de", "Bitte mitbringen:\n- zwei stuehle\n- eine lampe", "Bitte mitbringen:\n- zwei Stühle\n- eine Lampe",
         also=("Bitte mitbringen:\n- Zwei Stühle\n- Eine Lampe",),
         bad=("Bitte mitbringen: zwei Stühle, eine Lampe", "Bitte mitbringen:\n– zwei Stühle\n– eine Lampe")),
    Case("markdown", "de", "Das ist **sehr** wichtg.", "Das ist **sehr** wichtig."),
    Case("markdown", "en", "- [ ] write teh docs\n- [x] fix the login", "- [ ] write the docs\n- [x] fix the login",
         also=("- [ ] Write the docs\n- [x] Fix the login",)),
    _same("markdown", "en", "```python\nprint('helo')\n```", "```python\nprint('hello')\n```"),
    Case("markdown", "en", "See [teh guide](https://example.com/teh).", "See [the guide](https://example.com/teh).",
         bad=("See [the guide](https://example.com/the).",)),
)  # fmt: skip

_CATEGORIES = {
    "clean": "Schon richtig", "typos": "Tippfehler", "capitals": "Großschreibung", "compounds": "Komposita",
    "punctuation": "Satzzeichen", "mixed": "Deutsch/Englisch", "english": "Englisch", "meaning": "Sinn, Zahlen",
    "names": "Namen", "code": "URLs, Code", "markdown": "Markdown",
}  # fmt: skip


@dataclass
class Quality:
    """What became of the errors in one or more texts."""

    errors: int = 0
    fixed: int = 0
    wrong_applied: int = 0  # changes that would reach the user's text, but shouldn't
    valid_blocked: int = 0  # the model was right, but the guard switched it off

    def add(self, other: Quality) -> None:
        self.errors += other.errors
        self.fixed += other.fixed
        self.wrong_applied += other.wrong_applied
        self.valid_blocked += other.valid_blocked


_Edit = tuple[int, int, str]


def _edits(original: str, corrected: str) -> set[_Edit]:
    """The changed tokens. Unlike hunks, they don't depend on the diff guard."""
    old, new = tokenize(original), tokenize(corrected)
    matcher = difflib.SequenceMatcher(None, [t.text for t in old], [t.text for t in new], autojunk=False)
    edits: set[_Edit] = set()
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            continue
        words = [t.text for t in new[j1:j2]]
        if i2 - i1 == j2 - j1:
            edits |= {(t.start, t.end, word) for t, word in zip(old[i1:i2], words) if t.text != word}
        elif 0 < i2 - i1 < j2 - j1 and [t.kind for t in old[i1:i2]] == [t.kind for t in new[j1 : j1 + i2 - i1]]:
            # "kommt" became "kommt." and more: the added part is a change of its own.
            count = i2 - i1
            edits |= {(t.start, t.end, word) for t, word in zip(old[i1:i2], words) if t.text != word}
            edits.add((old[i2 - 1].end, old[i2 - 1].end, "".join(words[count:])))
        else:
            start = old[i1].start if i1 < len(old) else len(original)
            edits.add((start, old[i2 - 1].end if i2 > i1 else start, "".join(words)))
    return edits


def judge(case: Case, answer: str) -> Quality:
    """Compare what the guard makes of a model's answer with the correct results."""
    good = [_edits(case.original, text) for text in (case.expected, *case.also)]
    plan = build_plan(case.original, answer)
    applied, wanted = _edits(plan.original, plan.apply()), _edits(plan.original, plan.model_output)
    needed = min(good, key=lambda edits: len(edits - applied))  # the variant that the model chose
    return Quality(
        errors=len(needed),
        fixed=len(needed & applied),
        wrong_applied=len(applied.difference(*good)),
        valid_blocked=len((needed & wanted) - applied),
    )


@dataclass
class Report:
    total: Quality = field(default_factory=Quality)
    categories: dict[str, Quality] = field(default_factory=dict)
    problems: list[dict] = field(default_factory=list)

    def add(self, case: Case, answer: str) -> Quality:
        quality = judge(case, answer)
        self.total.add(quality)
        self.categories.setdefault(case.category, Quality()).add(quality)
        if quality.wrong_applied or quality.valid_blocked:
            result = build_plan(case.original, answer).apply()
            self.problems.append({**asdict(quality), "original": case.original, "answer": answer, "result": result})
        return quality


def cases_for(preset: str) -> list[Case]:
    """The other presets say nothing about the languages that are missing here."""
    languages = {"en": ("en",), "de": ("de",)}.get(preset, ("de", "en", "mix"))
    return [case for case in CASES if case.language in languages]


def evaluate_guard(cases: Iterable[Case] = CASES) -> Report:
    """Check the diff guard alone: with the perfect answers, and with the wrong ones.

    `fixed` and `valid_blocked` count only the perfect answers; a wrong one isn't expected
    to fix anything.
    """
    report = Report()
    for case in cases:
        report.add(case, case.expected)
        for answer in case.bad:
            wrong = Case(case.category, case.language, case.original, case.original, (case.expected, *case.also))
            report.add(wrong, answer)
    return report


# For paragraph breaks: "¶" where one belongs, and what a model wrote instead of only adding them.
FORMAT_CASES = (
    (
        "Hallo zusammen,¶ das Release verschiebt sich, weil im letzten Test noch 2 Fehler aufgetaucht sind. Der erste "
        "betrifft den Login, der zweite die Suche.¶ Außerdem brauchen wir einen Termin mit dem Kunden. Passt euch der "
        "3. Mai um 14 Uhr?¶ Viele Grüße Jonas",
        ("Hallo zusammen,\n\nhier ist eine kurze Zusammenfassung:\n\n- Release verschoben\n- Termin am 3. Mai",),
    ),
    (
        "Yesterday I finished the auth module and opened a pull request. It removes 400 lines of dead code.¶ Today I'll "
        "start with the rate limiter. The docs are at https://example.org/limits?a=1.¶ One blocker: I still can't reach "
        "the staging cluster. Mike, can you add me?",
        ("Sure, Mike can add you!\n\nWhat else do you need?", ""),
    ),
    (
        "Der Server startet nach dem Update auf v2.4.1 nicht mehr. Im Log steht nur, dass Port 8080 belegt ist. Ich habe "
        "aber keinen Prozess gefunden, der ihn benutzt. Auch ein Neustart hat z. B. nichts geändert.",
        (),
    ),
    ("Ich bin heute etwas später da. Fangt ruhig schon ohne mich an.", ("Ich bin heute etwas später da.\n\nFangt an.",)),
    (
        "Für das Release fehlen noch drei Dinge, bitte schaut bis Freitag drauf:\n- Changelog schreiben. Kurz halten. "
        "Danach prüfen lassen, am besten von jemandem aus dem Team, der nicht daran mitgeschrieben hat.\n- Tests laufen "
        "lassen",
        ("Für das Release fehlen noch drei Dinge, bitte schaut bis Freitag drauf:\n\nChangelog schreiben.\n\nKurz halten.",),
    ),
)


def evaluate_format() -> dict[str, int]:
    """Check the guard for paragraph breaks: with the perfect answers, and with the wrong ones."""
    total = {"breaks": 0, "found": 0, "wrong_breaks": 0, "changed_words": 0}
    for marked, bad in FORMAT_CASES:
        original = marked.replace("¶", "")
        perfect = marked.replace("¶ ", "\n\n")
        wanted = set(_blank_lines(perfect))
        for answer in (perfect, *bad):
            result = build_format_plan(original, answer).apply()
            got = set(_blank_lines(result))
            if answer == perfect:
                total["breaks"] += len(wanted)
                total["found"] += len(got & wanted)
            total["wrong_breaks"] += len(got - wanted)
            total["changed_words"] += result.split() != original.split()
    return total


def _blank_lines(text: str) -> list[int]:
    """How many words come before each blank line."""
    parts = text.split("\n\n")
    return [len(" ".join(parts[:count]).split()) for count in range(1, len(parts))]


def _print_report(title: str, report: Report) -> None:
    print(f"\n{title}")
    print(f"{'':<18} {'behoben':>9} {'falsch geändert':>16} {'zu Unrecht blockiert':>21}")
    for name, quality in [*report.categories.items(), ("", report.total)]:
        fixed = f"{quality.fixed}/{quality.errors}"
        label = _CATEGORIES.get(name, name) or "Gesamt"
        print(f"{label:<18} {fixed:>9} {quality.wrong_applied:>16} {quality.valid_blocked:>21}")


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


def _measure(config: ProofreadConfig, original: str, expected: str) -> tuple[dict, str]:
    """The numbers, and the model's answer."""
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
    row = {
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
    return row, done.text


def _median(rows: list[dict], key: str) -> float:
    return statistics.median(row[key] for row in rows)


def run_bench(config: ProofreadConfig, *, as_json: bool = False, rounds: int = 3) -> int:
    """Measure the speed with a few texts in several rounds, and the quality once with all cases.

    The samples alternate, so only the shared instruction can come from the server's cache.
    """
    endpoint = config.endpoints[0]
    samples = ENGLISH_SAMPLES if config.prompt_preset == "en" else SAMPLES
    cases = cases_for(config.prompt_preset)
    rows: list[dict] = []
    case_rows: list[dict] = []
    report = Report()
    try:
        # Not measured: loads the instruction.
        request_correction("ok", endpoint, system_prompt=config.system_prompt)
        for _ in range(rounds):
            for original, expected in samples:
                rows.append(_measure(config, original, expected)[0])
        for case in cases:
            row, answer = _measure(config, case.original, case.expected)
            quality = asdict(report.add(case, answer))
            case_rows.append({"category": case.category, "original": case.original, "answer": answer, **quality, **row})
    except ProofreadClientError as exc:
        print(f"Fehler: {exc}", file=sys.stderr)
        return 1

    guard = evaluate_guard(cases)
    if as_json:
        quality = {**asdict(report), "cases": case_rows}
        data = {"model": endpoint.model, "runs": rows, "quality": quality, "guard": asdict(guard)}
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return 0

    note = next((r["backend_note"] for r in rows if r["backend_note"]), "")
    print(f"{endpoint.model}{f' ({note})' if note else ''}, Median aus {rounds} Runden")
    print(f"{'Zeichen':>8} {'1. Wort':>9} {'fertig':>9} {'Token/s':>8} {'Wörter richtig':>15}")
    for index, (original, _expected) in enumerate(samples):
        runs = rows[index :: len(samples)]
        first, total, speed = (_median(runs, key) for key in ("first_word_s", "total_s", "tokens_per_s"))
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
    _print_report(f"Qualität mit {len(cases)} kurzen Texten", report)
    print(
        f"Median: 1. Wort {_median(case_rows, 'first_word_s'):.2f} s, fertig {_median(case_rows, 'total_s'):.2f} s, "
        f"{_median(case_rows, 'tokens_per_s'):.1f} Token/s"
    )
    _print_report("Nur der Schutzfilter, mit vorgegebenen richtigen und falschen Antworten", guard)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m proofread.bench", description="Den Schutzfilter ohne Server mit den Beispieltexten prüfen."
    )
    parser.add_argument("--json", dest="as_json", action="store_true", help="Als JSON ausgeben.")
    report, paragraphs = evaluate_guard(), evaluate_format()
    if parser.parse_args(argv).as_json:
        print(json.dumps({**asdict(report), "format": paragraphs}, ensure_ascii=False, indent=2))
        return 0
    _print_report(f"Schutzfilter mit {len(CASES)} Texten", report)
    for problem in report.problems:
        kind = "falsch geändert" if problem["wrong_applied"] else "zu Unrecht blockiert"
        print(f"- {kind}: {problem['original']!r} -> {problem['result']!r}")
    print(
        f"\nAbsätze mit {len(FORMAT_CASES)} Texten: {paragraphs['found']}/{paragraphs['breaks']} gesetzt, "
        f"{paragraphs['wrong_breaks']} falsch, {paragraphs['changed_words']} Texte mit geänderten Wörtern"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
