"""proofread setup and setup-keybinds: what they print, write, and leave alone."""

from __future__ import annotations

import contextlib
import io
import json
import os
from pathlib import Path
import shlex
import tempfile
import tomllib
import unittest
from unittest import mock

from proofread import cli, keybinds, setup_cli
from proofread.client import server_problem
from proofread.config import load_config
from proofread.desktop import run
from tests.fake_desktop import FakeDesktop

MEDIA_KEYS = "org.gnome.settings-daemon.plugins.media-keys"
PATHS = f"/{MEDIA_KEYS.replace('.', '/')}/custom-keybindings"
MONITOR = "org.gnome.mutter.keybindings switch-monitor"


class SetupTestCase(unittest.TestCase):
    def fake(self, kind: str, *tools: str, **state: object) -> FakeDesktop:
        fake = FakeDesktop(self.enterContext(tempfile.TemporaryDirectory()), kind, *tools, **state)
        self.enterContext(mock.patch.dict(os.environ, fake.patch, clear=True))
        self.enterContext(mock.patch.object(run.subprocess, "run", fake.run))
        self.config_home = fake.dir / "config"
        return fake

    def proofread(self, *args: str, answers: list[str] | None = None) -> tuple[int, str, str]:
        """Run the command; with `answers` as if on a terminal."""
        out, err, stdin = io.StringIO(), io.StringIO(), mock.Mock()
        stdin.isatty.return_value = answers is not None
        with (
            contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), mock.patch("sys.stdin", stdin),
            mock.patch("builtins.input", side_effect=answers or []) as asked,
        ):
            code = cli.main(list(args))
        self.questions = [call.args[0] for call in asked.call_args_list]
        return code, out.getvalue(), err.getvalue()

    def file(self, name: str, text: str = "") -> Path:
        path = self.config_home / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path


class IncludeTests(SetupTestCase):
    """niri, Hyprland and Sway get a file of our own and one line in the main config."""

    CASES = (
        ("niri", "niri/config.kdl", "niri/proofread.kdl", 'include "proofread.kdl"'),
        ("hyprland", "hypr/hyprland.lua", "hypr/proofread.lua", 'require("proofread")'),
        ("hyprland", "hypr/hyprland.conf", "hypr/proofread.conf", "source = {own}"),
        ("sway", "sway/config", "sway/proofread.conf", "include {own}"),
    )
    TOOLS = ("niri", "hyprctl", "swaymsg")

    def test_print_shows_everything_and_changes_nothing(self) -> None:
        for kind, main, own, line in self.CASES:
            with self.subTest(main):
                self.fake(kind, *self.TOOLS)
                path = self.file(main, "alt\n")
                for args in ((), ("--print",), ("--desktop", kind)):
                    code, out, _ = self.proofread("setup-keybinds", *args)
                    self.assertEqual(code, 0)
                    for mode in ("selection", "field", "quick", "format", "both"):
                        self.assertIn(mode, out)
                    self.assertIn("proofread-desktop", out)
                    self.assertIn(line.format(own=self.config_home / own), out)
                self.assertEqual([p.name for p in path.parent.iterdir()], [path.name])
                self.assertEqual(path.read_text(encoding="utf-8"), "alt\n")

    def test_apply_asks_before_it_touches_the_main_config(self) -> None:
        for kind, main, own, line in self.CASES:
            line = line.format(own="{own}")
            for answer in ("n", "", "j"):
                with self.subTest(main=main, answer=answer):
                    self.fake(kind, *self.TOOLS)
                    path = self.file(main, "alt")
                    code, out, _ = self.proofread("setup-keybinds", "--apply", answers=[answer])
                    self.assertEqual((code, len(self.questions)), (0, 1))
                    self.assertTrue((self.config_home / own).is_file())
                    expected = line.format(own=self.config_home / own)
                    lines = path.read_text(encoding="utf-8").splitlines()
                    if answer == "j":
                        self.assertEqual((lines[0], lines[-1]), ("alt", expected))
                        backup = path.with_name(path.name + ".before-proofread")
                        self.assertEqual(backup.read_text(encoding="utf-8"), "alt")
                    else:
                        self.assertEqual(lines, ["alt"])
                        self.assertIn(expected, out)

    def test_without_a_terminal_only_yes_counts_as_consent(self) -> None:
        for kind, main, own, _line in self.CASES:
            with self.subTest(main):
                self.fake(kind, *self.TOOLS)
                path = self.file(main, "alt\n")
                self.proofread("setup-keybinds", "--apply")
                self.assertEqual(path.read_text(encoding="utf-8"), "alt\n")
                self.proofread("setup-keybinds", "--apply", "--yes")
                once = path.read_text(encoding="utf-8")
                self.assertNotEqual(once, "alt\n")
                self.proofread("setup-keybinds", "--apply", "--yes")
                self.assertEqual(path.read_text(encoding="utf-8"), once)  # not added twice
                self.assertTrue((self.config_home / own).is_file())

    def test_an_own_include_line_is_recognized_but_a_comment_isnt(self) -> None:
        cases = (
            ("niri", "niri/config.kdl", 'include "./proofread.kdl"', '// include "proofread.kdl"'),
            ("sway", "sway/config", "include ~/.config/sway/proofread.conf", "# include proofread.conf"),
            ("hyprland", "hypr/hyprland.conf", "source=~/.config/hypr/proofread.conf", "# source = proofread.conf"),
            ("hyprland", "hypr/hyprland.lua", "require('proofread')", '-- require("proofread")'),
        )
        for kind, main, included, comment in cases:
            for text, untouched in ((included, True), (comment, False)):
                with self.subTest(text):
                    self.fake(kind, *self.TOOLS)
                    path = self.file(main, text + "\n")
                    self.proofread("setup-keybinds", "--apply", "--yes")
                    self.assertEqual(path.read_text(encoding="utf-8") == text + "\n", untouched)

    def test_a_config_that_the_desktop_rejects_is_put_back(self) -> None:
        for reject in (lambda text: 1 if "include" in text else 0, None):
            fake = self.fake("sway", "swaymsg", "sway")
            path = self.file("sway/config", "alt\n")
            real = fake.run

            def check(argv: list[str], **options: object) -> object:
                if argv[0] != "sway":
                    return real(argv, **options)
                self.assertEqual(options["env"]["WLR_BACKENDS"], "headless")  # never touches the screen
                broken = "include" in path.read_text(encoding="utf-8")
                # Sway exits with 0 although an included file is broken.
                stderr = b"Error(s) loading config!" if broken and reject is None else b""
                return mock.Mock(returncode=reject(path.read_text(encoding="utf-8")) if reject else 0, stderr=stderr)

            with mock.patch.object(run.subprocess, "run", check):
                code, out, _ = self.proofread("setup-keybinds", "--apply", "--yes")
            self.assertEqual(code, 1)
            self.assertIn("alles wieder wie vorher", out)
            self.assertEqual(path.read_text(encoding="utf-8"), "alt\n")
            self.assertFalse((path.parent / "proofread.conf").exists())

    def test_foreign_missing_and_nix_files_are_left_alone(self) -> None:
        self.fake("sway", "swaymsg")
        (self.config_home / "sway").mkdir(parents=True)
        code, out, _ = self.proofread("setup-keybinds", "--apply", "--yes")
        self.assertEqual(code, 1)
        self.assertIn("gibt es nicht, deshalb wurde nichts geändert", out)
        # A config with only our line would hide the one that comes with Sway.
        self.assertEqual(list((self.config_home / "sway").iterdir()), [])

        path = self.file("sway/config", "alt\n")
        self.file("sway/proofread.conf", "mein eigenes\n")
        self.assertEqual(self.proofread("setup-keybinds", "--apply", "--yes")[0], 1)
        self.assertEqual((path.parent / "proofread.conf").read_text(encoding="utf-8"), "mein eigenes\n")

        (path.parent / "proofread.conf").unlink()
        with mock.patch.object(keybinds, "_in_nix_store", return_value=True):
            code, out, _ = self.proofread("setup-keybinds", "--apply", "--yes")
        self.assertEqual((code, path.read_text(encoding="utf-8")), (1, "alt\n"))
        self.assertIn("Home-Manager-Modul", out)

    def test_a_linked_config_stays_a_link(self) -> None:
        fake = self.fake("sway", "swaymsg")
        dotfiles = fake.dir / "dotfiles"
        dotfiles.write_text("alt\n", encoding="utf-8")
        (self.config_home / "sway").mkdir(parents=True)
        (self.config_home / "sway/config").symlink_to(dotfiles)
        self.proofread("setup-keybinds", "--apply", "--yes")
        self.assertTrue((self.config_home / "sway/config").is_symlink())
        self.assertIn("include", dotfiles.read_text(encoding="utf-8"))

    def test_hyprland_window_rules_follow_the_version(self) -> None:
        for version, rule in (("0.52.1", "windowrule = float, class:"), ("0.54.0", "windowrule = float on, size 780 540")):
            self.fake("hyprland", "hyprctl", version=version)
            self.assertIn(rule, self.proofread("setup-keybinds")[1])

    def test_old_niri_has_no_include(self) -> None:
        for version, code in ((b"niri 25.08 (x)", 1), (b"niri 25.11 (x)", 0), (b"niri 26.04", 0)):
            fake = self.fake("niri", "niri")
            path = self.file("niri/config.kdl", "alt\n")
            answer = mock.Mock(returncode=0, stdout=version, stderr=b"")
            with mock.patch.object(run.subprocess, "run", return_value=answer):
                self.assertEqual(self.proofread("setup-keybinds", "--apply", "--yes")[0], code)
            self.assertEqual((path.parent / "proofread.kdl").exists(), code == 0)
            self.assertEqual(fake.notes, [])

    def test_the_program_is_named_so_that_it_keeps_working(self) -> None:
        fake = self.fake("sway", "swaymsg")
        with mock.patch("sys.argv", ["/nonexistent/proofread"]):
            self.assertEqual(keybinds.program(), "proofread-desktop")
            fake.add("proofread-desktop")  # for example ~/.local/bin, which the desktop's PATH may lack
            self.assertEqual(keybinds.program(), str(fake.dir / "bin/proofread-desktop"))
            with mock.patch.object(keybinds, "which", return_value="/nix/store/x-proofread/bin/proofread-desktop"):
                self.assertEqual(keybinds.program(), "proofread-desktop")
        with mock.patch.object(keybinds, "program", return_value='/a b/"x"\\y'):
            self.assertIn('"/a b/\\"x\\"\\\\y" "--mode"', keybinds.describe("niri"))
            self.assertIn(f"exec {shlex.quote('/a b/' + chr(34) + 'x' + chr(34) + chr(92) + 'y')} --mode", keybinds.describe("sway"))


class GnomeTests(SetupTestCase):
    def gnome(self, **settings: str) -> FakeDesktop:
        values = {f"{MEDIA_KEYS} custom-keybindings": "@as []", MONITOR: "['<Super>p', 'XF86Display']", **settings}
        return self.fake("gnome", "gsettings", gsettings=values)

    def test_shortcuts_are_added_to_the_existing_ones(self) -> None:
        mine = f"{PATHS}/custom0/"
        fake = self.gnome(**{f"{MEDIA_KEYS} custom-keybindings": f"['{mine}']"})
        self.assertEqual(self.proofread("setup-keybinds", "--apply", "--yes")[0], 0)
        listed = fake.gsettings[f"{MEDIA_KEYS} custom-keybindings"]
        self.assertEqual(listed, f"['{mine}', '{PATHS}/proofread-selection/', '{PATHS}/proofread-field/', '{PATHS}/proofread-quick/', '{PATHS}/proofread-format/', '{PATHS}/proofread-both/']")
        schema = f"{MEDIA_KEYS}.custom-keybinding:{PATHS}/proofread-field/"
        self.assertEqual(fake.gsettings[f"{schema} binding"], "'<Super><Shift>p'")
        self.assertEqual(fake.gsettings[f"{schema} command"], "'proofread-desktop --mode field --settle-ms 200'")
        # The list comes after the shortcuts in it, or GNOME would see half of them.
        sets = [call for call in fake.calls if call.startswith("gsettings set")]
        self.assertIn("custom-keybindings [", sets[-2])
        self.assertIn("switch-monitor", sets[-1])

    def test_a_second_run_changes_nothing(self) -> None:
        fake = self.gnome()
        self.proofread("setup-keybinds", "--apply", "--yes")
        before, fake.calls = dict(fake.gsettings), []
        code, out, _ = self.proofread("setup-keybinds", "--apply", "--yes")
        self.assertEqual((code, fake.gsettings), (0, before))
        self.assertFalse([call for call in fake.calls if call.startswith("gsettings set")])
        self.assertIn("schon eingerichtet", out)

    def test_super_p_is_only_taken_from_the_monitors_with_consent(self) -> None:
        for answers, left in ((None, "['<Super>p', 'XF86Display']"), (["n"], "['<Super>p', 'XF86Display']"), (["j"], "['XF86Display']")):
            fake = self.gnome()
            _, out, _ = self.proofread("setup-keybinds", "--apply", answers=answers)
            self.assertEqual(fake.gsettings[MONITOR], left)
            self.assertEqual("Super+P bleibt beim Bildschirm-Umschalter" in out, answers != ["j"])

    def test_the_first_state_is_kept_as_a_backup(self) -> None:
        fake = self.gnome()
        self.proofread("setup-keybinds", "--apply")  # without Super+P
        self.proofread("setup-keybinds", "--apply", "--yes")
        backup = json.loads((fake.dir / "state/proofread/gnome-before-setup.json").read_text(encoding="utf-8"))
        self.assertEqual(backup, [[MEDIA_KEYS, "custom-keybindings", []], [*MONITOR.split(), ["<Super>p", "XF86Display"]]])

    def test_the_printed_commands_do_the_same(self) -> None:
        fake = self.gnome()
        out = self.proofread("setup-keybinds", "--print")[1]
        self.assertFalse([call for call in fake.calls if call.startswith("gsettings set")])
        for line in out.splitlines():
            if line.startswith("gsettings"):
                fake.run(shlex.split(line))
        printed = dict(fake.gsettings)
        fake = self.gnome()
        self.proofread("setup-keybinds", "--apply", "--yes")
        self.assertEqual(printed, fake.gsettings)

    def test_without_gnome_settings_nothing_happens(self) -> None:
        self.fake("gnome", "gsettings")
        code, out, _ = self.proofread("setup-keybinds", "--apply", "--yes")
        self.assertEqual(code, 1)
        self.assertIn("nichts geändert", out)


class ManualTests(SetupTestCase):
    def test_kde_x11_and_others_get_steps(self) -> None:
        for kind, words in (("kde", ("Systemeinstellungen", "Meta+P", "Neu zuweisen")), ("x11", ("Super+P", "i3")), ("wayland", ("Super+P",))):
            for args in ((), ("--apply", "--yes")):
                with self.subTest(kind=kind, args=args):
                    fake = self.fake(kind)
                    code, out, _ = self.proofread("setup-keybinds", *args)
                    self.assertEqual(code, 0)
                    for word in (*words, "--mode selection", "--mode field", "--mode quick", "--mode format", "--mode both"):
                        self.assertIn(word, out)
                    self.assertEqual([p.name for p in fake.dir.iterdir()], ["bin"])

    def test_kde_and_gnome_on_x11_are_still_kde_and_gnome(self) -> None:
        for name, target in (("KDE", "kde"), ("ubuntu:GNOME", "gnome"), ("XFCE", "x11")):
            env = {"DISPLAY": ":0", "XDG_SESSION_TYPE": "x11", "XDG_CURRENT_DESKTOP": name}
            self.assertEqual(keybinds.find_target(env), target)

    def test_without_a_session_the_desktop_can_be_named(self) -> None:
        self.fake("x11")
        with mock.patch.dict(os.environ, {"DISPLAY": ""}):
            code, _, err = self.proofread("setup-keybinds")
            self.assertEqual(code, 1)
            self.assertIn("Keine grafische Sitzung", err)
            self.assertEqual(self.proofread("setup-keybinds", "--desktop", "kde")[0], 0)


class WizardTests(SetupTestCase):
    def setUp(self) -> None:
        exists = os.path.exists  # this computer may have the NixOS service, which would become the default
        key = setup_cli.DEFAULT_ENDPOINT.api_key_file
        self.enterContext(mock.patch.object(setup_cli.os.path, "exists", lambda path: path != key and exists(path)))

    def saved(self) -> dict:
        return json.loads((self.config_home / "proofread/config.json").read_text(encoding="utf-8"))

    def test_defaults_without_a_terminal(self) -> None:
        self.fake("sway", "swaymsg", "wtype", "wl-copy", "wl-paste", "notify-send")
        with mock.patch.object(setup_cli, "check_endpoint_health") as health:
            code, out, _ = self.proofread("setup")
        self.assertEqual(code, 0)
        health.assert_not_called()  # no network without being asked
        self.assertEqual(self.saved()["endpoints"][0]["base_url"], "http://127.0.0.1:18475/v1")
        self.assertEqual(self.saved()["prompt_preset"], "de-en")
        self.assertIn("ersetzt den Text direkt (Tasten über wtype)", out)
        self.assertIn("bindsym", out)
        self.assertFalse((self.config_home / "sway").exists())
        self.assertEqual((self.config_home / "proofread/config.json").stat().st_mode & 0o777, 0o600)
        self.assertFalse(load_config().endpoints[0].guessed)

    def test_ollama_is_the_default_when_it_is_installed(self) -> None:
        self.fake("sway", "swaymsg", "ollama")
        self.proofread("setup")
        self.assertEqual(
            self.saved()["endpoints"], [{"name": "ollama", "base_url": "http://127.0.0.1:11434/v1", "model": "gemma4:e2b"}]
        )

    def test_the_server_of_the_installer_is_found(self) -> None:
        fake = self.fake("sway", "swaymsg", "ollama")
        key = fake.dir / "state/proofread-llm/api-key"
        key.parent.mkdir(parents=True)
        key.touch()
        self.proofread("setup")
        (endpoint,) = self.saved()["endpoints"]
        self.assertEqual((endpoint["base_url"], endpoint["api_key_file"]), ("http://127.0.0.1:18475/v1", str(key)))

    def installed(self) -> tuple[Path, dict]:
        """What scripts/install-linux.sh leaves behind: its directory and its entry in the config."""
        state = self.fake("sway", "swaymsg").dir / "state/proofread-llm"
        model = state / "models/0123abcd/model.gguf"
        model.parent.mkdir(parents=True)
        model.write_bytes(b"x" * 100)
        (state / "api-key").write_text("schluessel", encoding="utf-8")
        return state, {
            "name": "local-proofread", "base_url": "http://127.0.0.1:18475/v1", "model": "proofread",
            "api_key_file": str(state / "api-key"), "timeout_s": 25, "health_timeout_s": 0.5, "disable_thinking": True,
            "off_file": str(state / "off"), "weights_file": str(model), "weights_bytes": 100,
            "backend_file": str(state / "backend"),
        }  # fmt: skip

    def test_choosing_the_installed_server_again_changes_nothing(self) -> None:
        state, entry = self.installed()
        entry["weights_bytes"] = 2620370976  # the installer knows it, whatever is on the disk
        path = self.file("proofread/config.json", json.dumps({"endpoints": [entry], "prompt_preset": "de-en"}))
        for has_model in (True, False):  # it's missing while an update downloads
            if not has_model:
                Path(entry["weights_file"]).unlink()
            code, out, _ = self.proofread("setup", "--endpoint", "local")
            self.assertEqual((code, self.saved()["endpoints"]), (0, [entry]))
            self.assertIn("Unverändert", out)
        self.assertFalse(path.with_name("config.json.bak").exists())

        self.proofread("setup", "--endpoint", "local", "--model", "falsch")
        self.assertEqual(self.saved()["endpoints"], [{**entry, "model": "falsch"}])
        self.proofread("setup", "--endpoint", "local")  # repairs what can't be right
        self.assertEqual(self.saved()["endpoints"], [entry])

    def test_the_popup_can_still_say_why_the_installed_server_is_down(self) -> None:
        """Also when the entry is gone, or was written before these keys existed."""
        state, entry = self.installed()
        status = ("off_file", "weights_file", "weights_bytes", "backend_file")
        bare = {key: entry[key] for key in ("name", "base_url", "model", "api_key_file")}
        ollama = {"base_url": "http://127.0.0.1:11434/v1", "off_file": "/fremd"}
        for old in ([], [bare], [{**bare, "off_file": "", "backend_file": None}], [ollama]):
            with self.subTest(old):
                self.file("proofread/config.json", json.dumps({"endpoints": old}))
                self.proofread("setup", "--endpoint", "local")
                (saved,) = self.saved()["endpoints"]
                self.assertEqual({key: saved.get(key) for key in status}, {key: entry[key] for key in status})
        endpoint = load_config().endpoints[0]
        self.assertIsNone(server_problem(endpoint))
        (state / "off").touch()
        self.assertEqual(server_problem(endpoint).kind, "off")

    def test_two_installations_are_not_mixed(self) -> None:
        """The system's service has the same address, but other files."""
        state, entry = self.installed()
        system = {"base_url": entry["base_url"], "api_key_file": "/var/lib/proofread-llm/api-key"}
        self.file("proofread/config.json", json.dumps({"endpoints": [{**system, "off_file": "/var/lib/proofread-llm.off"}]}))
        self.proofread("setup", "--endpoint", "local")
        self.assertEqual(self.saved()["endpoints"][0]["off_file"], str(state / "off"))

        (state / "api-key").unlink()
        self.proofread("setup", "--endpoint", "local")
        (saved,) = self.saved()["endpoints"]
        self.assertEqual((saved["api_key_file"], saved["off_file"]), (system["api_key_file"], "/var/lib/proofread-llm.off"))
        self.assertNotIn("weights_file", saved)

    def test_questions_on_a_terminal(self) -> None:
        fake = self.fake("kde", "wl-copy", "wl-paste")
        prompt = fake.dir / "prompt.txt"
        prompt.write_text("Nur Kommas.", encoding="utf-8")
        answers = ["9", "3", "http://192.0.2.7:8000/v1", "mein-modell", "~/key", "4", str(prompt), "n"]
        code, out, _ = self.proofread("setup", answers=answers)
        self.assertEqual(code, 0)
        self.assertEqual(
            self.saved(),
            {
                "endpoints": [{
                    "name": "192.0.2.7", "base_url": "http://192.0.2.7:8000/v1", "model": "mein-modell",
                    "api_key_file": str(fake.dir / "key"),
                }],
                "prompt_preset": "custom", "system_prompt_file": str(prompt),
            },
        )
        self.assertIn("unverschlüsselt", out)
        self.assertIn("kopiert den korrigierten Text", out)
        self.assertIn("dafür fehlt kdotool", out)
        self.assertEqual(load_config().system_prompt, "Nur Kommas.")

    def test_the_server_is_asked_unless_the_answer_is_no(self) -> None:
        self.fake("kde", "wl-copy", "wl-paste")
        for answer, asked in (("J", 1), ("Ja", 1), ("j", 1), ("Yes", 1), ("", 1), ("n", 0), ("Nein", 0)):
            with (
                self.subTest(answer),
                mock.patch.object(setup_cli, "check_endpoint_health", return_value=(True, "ok")) as health,
            ):
                self.assertEqual(self.proofread("setup", "--endpoint", "ollama", answers=["", answer])[0], 0)
                self.assertIn("ob er läuft", self.questions[-1])
                self.assertEqual(health.call_count, asked)

    def test_options_replace_the_questions(self) -> None:
        self.fake("sway", "swaymsg")
        args = ("setup", "--endpoint", "https://llm.example.org/v1", "--model", "m", "--preset", "en", "--desktop", "gnome")
        with mock.patch.object(setup_cli, "check_endpoint_health", return_value=(True, "ok")) as health:
            code, out, _ = self.proofread(*args, "--check")
        self.assertEqual(code, 0)
        health.assert_called_once()
        self.assertIn("läuft (ok)", out)
        data = self.saved()
        self.assertEqual((data["prompt_preset"], data["desktop"], data["endpoints"][0]["model"]), ("en", "gnome", "m"))

    def test_an_own_instruction_is_kept_until_another_one_is_chosen(self) -> None:
        fake = self.fake("sway", "swaymsg")
        path = self.file("proofread/config.json", json.dumps({"system_prompt": "Nur Kommas."}))
        self.proofread("setup")
        self.assertEqual((load_config().prompt_preset, load_config().system_prompt), ("custom", "Nur Kommas."))
        prompt = fake.dir / "prompt.txt"
        prompt.write_text("Nur Punkte.", encoding="utf-8")
        self.proofread("setup", "--prompt-file", str(prompt))
        self.assertEqual(load_config().system_prompt, "Nur Punkte.")
        self.assertNotIn("Nur Kommas.", path.read_text(encoding="utf-8"))

    def test_existing_settings_survive(self) -> None:
        self.fake("sway", "swaymsg", "ollama")
        old = {"endpoints": [{"base_url": "http://x/v1", "api_key": "k"}], "paste_mode": "type", "prompt_preset": "de"}
        path = self.file("proofread/config.json", json.dumps(old))
        self.assertEqual(self.proofread("setup")[0], 0)
        self.assertEqual(self.saved(), old)
        self.assertFalse(path.with_name("config.json.bak").exists())
        self.proofread("setup", "--endpoint", "ollama")
        self.assertEqual(self.saved()["paste_mode"], "type")
        self.assertIn("neuen Server", self.proofread("setup", "--model", "m")[2])  # not silently ignored
        self.proofread("setup", "--endpoint", "local", "--model", "m", "--api-key-file", "/key")
        self.assertEqual((self.saved()["endpoints"][0]["model"], self.saved()["endpoints"][0]["api_key_file"]), ("m", "/key"))
        path.with_name("config.json.bak").unlink()
        path.write_text(json.dumps(old), encoding="utf-8")
        self.proofread("setup", "--endpoint", "ollama")
        backup = path.with_name("config.json.bak")
        self.assertEqual(json.loads(backup.read_text(encoding="utf-8")), old)
        self.assertEqual(backup.stat().st_mode & 0o777, 0o600)  # there is a key in it

    def test_broken_or_managed_config_is_not_overwritten(self) -> None:
        self.fake("sway", "swaymsg")
        path = self.file("proofread/config.json", "{kaputt")
        code, _, err = self.proofread("setup")
        self.assertEqual((code, path.read_text(encoding="utf-8")), (1, "{kaputt"))
        self.assertIn("erst reparieren", err)

        path.write_text("{}", encoding="utf-8")
        with mock.patch.object(Path, "resolve", return_value=Path("/nix/store/x-config.json")):
            code, out, _ = self.proofread("setup", "--endpoint", "ollama")
        self.assertEqual((code, path.read_text(encoding="utf-8")), (1, "{}"))
        self.assertIn("programs.proofread", out)
        self.assertIn("gemma4:e2b", out)

    def test_nothing_is_saved_when_the_answers_dont_work(self) -> None:
        self.fake("sway", "swaymsg")
        for args, message in (
            (("--endpoint", "localhost:1234"), "Ungültige base_url"),
            (("--endpoint", "http://x/v1"), "--model"),
            (("--endpoint", "keep"), "noch kein Server"),
            (("--prompt-file", "/nonexistent"), "nicht lesbar"),
        ):
            with self.subTest(args):
                code, _, err = self.proofread("setup", *args)
                self.assertEqual(code, 1)
                self.assertIn(message, err)
                self.assertFalse((self.config_home / "proofread").exists())

    def test_interrupted(self) -> None:
        self.fake("sway", "swaymsg")
        with mock.patch.object(setup_cli.Dialog, "choose", side_effect=KeyboardInterrupt):
            code, _, err = self.proofread("setup", answers=["1"])
        self.assertEqual(code, 1)
        self.assertIn("Abgebrochen", err)

    def test_report_names_what_is_missing(self) -> None:
        for kind, tools, words in (
            ("gnome", ("wl-copy", "wl-paste"), ("dotool ist nicht installiert", "kein", "empfohlen: xclip", "notify-send")),
            ("x11", ("xclip",), ("xdotool ist nicht installiert", "dafür fehlt xdotool")),
            ("x11", ("xdotool", "xsel"), ("dafür braucht es xclip",)),
            ("sway", ("swaymsg", "wtype"), ("fehlt wl-clipboard",)),
        ):
            with self.subTest(kind=kind, tools=tools):
                self.fake(kind, *tools)
                report = setup_cli.tool_report(kind)
                for word in words:
                    self.assertIn(word, report)


class PackageTests(unittest.TestCase):
    def test_every_program_can_be_started(self) -> None:
        import importlib

        project = tomllib.loads((Path(__file__).parent.parent / "pyproject.toml").read_text(encoding="utf-8"))["project"]
        self.assertLessEqual(
            {"proofread", "proofread-popup", "proofread-desktop", "proofread-wayland"}, set(project["scripts"])
        )
        for target in project["scripts"].values():
            module, function = target.split(":")
            self.assertTrue(callable(getattr(importlib.import_module(module), function)))
        self.assertEqual(project["version"], importlib.import_module("proofread").__version__)


if __name__ == "__main__":
    unittest.main()
