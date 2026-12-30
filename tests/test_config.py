"""config.json, the environment overrides and the prompt presets."""

from __future__ import annotations

from dataclasses import asdict
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from proofread.bench import CASES, ENGLISH_SAMPLES, SAMPLES
from proofread.config import ConfigError, ProofreadConfig, config_path, load_config, parse_config
from proofread.prompts import PRESETS, detect_language

ENDPOINT = {
    "name": "server", "base_url": "http://127.0.0.1:18475/v1/", "model": "proofread", "api_key": "k",
    "api_key_file": "/key", "ready_file": "/ready", "timeout_s": 25, "health_timeout_s": 0.5,
    "disable_thinking": False, "on_demand": True, "off_file": "/off", "weights_file": "/w", "weights_bytes": 7,
    "backend_file": "/b",
}  # fmt: skip


class ConfigTests(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        env = {"HOME": str(self.dir), "XDG_CONFIG_HOME": str(self.dir)}
        self.enterContext(mock.patch.dict(os.environ, env, clear=True))

    def write(self, data: object) -> None:
        path = config_path()
        path.parent.mkdir(exist_ok=True)
        path.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")

    def test_every_documented_key_is_read(self) -> None:
        settings = {
            "max_input_chars": 10, "request_timeout_s": 11.0, "paste_delay_ms": 12, "clipboard_restore_delay_ms": 13,
            "prompt_preset": "de", "desktop": "sway", "paste_mode": "clipboard-safe",
        }
        self.write({"endpoints": [ENDPOINT], "blocked_apps": ["Org.Example"], **settings})
        config = load_config()
        self.assertEqual({key: getattr(config, key) for key in settings}, settings)
        self.assertEqual(config.blocked_apps, ("org.example",))
        endpoint = config.endpoints[0]
        expected = {**ENDPOINT, "base_url": "http://127.0.0.1:18475/v1"}
        self.assertEqual({key: getattr(endpoint, key) for key in expected}, expected)
        self.assertTrue(endpoint.is_managed)
        text = (Path(__file__).parent.parent / "docs/config.md").read_text(encoding="utf-8")
        for key in (*settings, *ENDPOINT, "blocked_apps", "endpoints", "system_prompt", "system_prompt_file"):
            self.assertIn(f"`{key}`", text)

    def test_without_a_file_it_guesses_the_local_service(self) -> None:
        config = load_config()
        endpoint = config.endpoints[0]
        self.assertEqual((endpoint.base_url, endpoint.model), ("http://127.0.0.1:18475/v1", "proofread"))
        self.assertEqual(endpoint.api_key_file, "/var/lib/proofread-llm/api-key")
        self.assertTrue(endpoint.guessed)
        self.assertEqual((config.prompt_preset, config.desktop, config.paste_mode), ("de-en", "auto", "auto"))

    def test_environment_replaces_the_server_but_not_the_other_settings(self) -> None:
        self.write({"endpoints": [ENDPOINT], "prompt_preset": "en"})
        env = {
            "PROOFREAD_BASE_URL": "http://h:1/v1/", "PROOFREAD_MODEL": "m", "PROOFREAD_API_KEY": "k",
            "PROOFREAD_API_KEY_FILE": "/f", "PROOFREAD_TIMEOUT": "7", "PROOFREAD_OFF_FILE": "/off",
            "PROOFREAD_WEIGHTS_FILE": "/w", "PROOFREAD_BACKEND_FILE": "/b",
        }
        with mock.patch.dict(os.environ, env):
            config = load_config()
            os.environ["PROOFREAD_TIMEOUT"] = "bald"
            self.assertRaisesRegex(ConfigError, "PROOFREAD_TIMEOUT", load_config)
        (endpoint,) = config.endpoints
        self.assertEqual(
            (endpoint.base_url, endpoint.model, endpoint.api_key, endpoint.api_key_file, endpoint.timeout_s),
            ("http://h:1/v1", "m", "k", "/f", 7.0),
        )
        self.assertEqual((endpoint.off_file, endpoint.weights_file, endpoint.backend_file), ("/off", "/w", "/b"))
        self.assertEqual(config.system_prompt, PRESETS["en"])

    def test_mistakes_are_named(self) -> None:
        for data, message in (
            ("{", "ist nicht lesbar"),
            ([], "JSON-Objekt"),
            ({"endpoints": {}, "desktop": "kde"}, None),  # an empty value means the default
            ({"endpoints": {"a": 1}}, "muss eine Liste"),
            ({"endpoints": ["http://x/v1"]}, "Objekt mit"),
            ({"endpoints": [{"model": "m"}]}, "Ungültige base_url"),
            ({"endpoints": [{"base_url": "127.0.0.1:11434/v1"}]}, "Beispiel: http"),
            ({"endpoints": [{"base_url": "http://x:port/v1"}]}, "Ungültige base_url"),
            ({"endpoints": [{"base_url": "http://x/v1", "timeout_s": "bald"}]}, "falschen Wert"),
            ({"max_input_chars": "viele"}, "falschen Wert"),
            ({"desktop": "plasma"}, "auto, niri, hyprland, sway, kde, gnome, x11"),
            ({"ui_language": "fr"}, "„ui_language“ kennt „fr“ nicht. Möglich sind: auto, de, en"),
            ({"paste_mode": "wtype"}, "auto, type, clipboard-safe"),
            ({"prompt_preset": "fr"}, "de-en, de, en, custom"),
            ({"prompt_preset": "custom"}, "braucht einen Text"),
            ({"system_prompt_file": "/nonexistent"}, "nicht lesbar"),
        ):
            with self.subTest(data):
                self.write(data)
                if message is None:
                    load_config()
                else:
                    self.assertRaisesRegex(ConfigError, message, load_config)

    def test_language_of_the_popup(self) -> None:
        self.assertEqual(load_config().ui_language, "auto")
        for data, expected in (({}, "auto"), ({"ui_language": None}, "auto"), ({"ui_language": "en"}, "en")):
            self.write(data)
            self.assertEqual(load_config().ui_language, expected)
        again = json.loads(json.dumps(asdict(parse_config({"ui_language": "de"}))))
        self.assertEqual(parse_config(again).ui_language, "de")

    def test_a_password_in_the_address_is_refused_without_repeating_it(self) -> None:
        with self.assertRaises(ConfigError) as caught:
            parse_config({"endpoints": [{"base_url": "https://ich:geheim@example.org/v1"}]})
        self.assertNotIn("geheim", str(caught.exception))

    def test_unknown_and_empty_keys_are_ignored(self) -> None:
        config = parse_config({"unbekannt": {}, "system_prompt": "", "system_prompt_file": None, "desktop": None})
        self.assertEqual(config, ProofreadConfig())


class PromptTests(unittest.TestCase):
    def test_presets(self) -> None:
        self.assertEqual(set(PRESETS), {"de-en", "de", "en"})
        for name, text in PRESETS.items():
            self.assertEqual(parse_config({"prompt_preset": name}).system_prompt, text)
            # Read again for every new server start, so it has to stay short.
            self.assertLess(len(text), 1600)
        self.assertEqual(parse_config({}).system_prompt, PRESETS["de-en"])

    def test_own_instruction(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "prompt.txt"
            path.write_text("\nAus der Datei.\n", encoding="utf-8")
            for data, text in (
                ({"prompt_preset": "custom", "system_prompt": "Text."}, "Text."),
                ({"prompt_preset": "custom", "system_prompt_file": str(path)}, "Aus der Datei."),
                ({"system_prompt_file": str(path)}, "Aus der Datei."),  # no preset needed
                ({"system_prompt": "Text.", "system_prompt_file": str(path)}, "Text."),
            ):
                config = parse_config(data)
                self.assertEqual((config.prompt_preset, config.system_prompt, config.warnings), ("custom", text, ()))

    def test_an_instruction_that_isnt_used_is_reported(self) -> None:
        config = parse_config({"prompt_preset": "de", "system_prompt": "Text."})
        self.assertEqual(config.system_prompt, PRESETS["de"])
        self.assertIn("system_prompt bleibt ungenutzt", config.warnings[0])

    def test_android_has_the_same_instructions(self) -> None:
        path = Path(__file__).parent.parent / "android/app/src/main/java/org/proofread/android/core/Prompts.kt"
        if not path.is_file():  # the Nix package is built without it
            self.skipTest("the Android sources are not here")
        kotlin = path.read_text(encoding="utf-8")
        for name, text in PRESETS.items():
            self.assertIn(f'"""{text}"""', kotlin, name)


class LanguageDetectionTests(unittest.TestCase):
    def test_clear_texts(self) -> None:
        for expected, texts in {
            "en": (
                "can you send me the file again", "teh server is runing again.", "im not sure its the best idea",
                "I’m sure it’s fine", "Look at https://example.org/der/die/das, is that what you want?",
            ),
            "de": (
                "Der Drucker laeuft wieder, ist aber sehr laut.", "ich weiß nicht ob er kommt",
                "Die IT-Abteilung ist heute nicht da.", "i. d. R. ist das nicht so", "Siehe https://example.org/the/is/of, das ist es.",
            ),
            "de-en": (
                "", "ok", "Hallo", "hello", "1234 !?", "HELLO THIS IS IT", "`this is the code of it`",
                "ich hab den branch gemerged", "wir muessen das nochmal deployen", "Führ `ls` aus und dann ist es gut.",
                "Er meinte nur: this is not my problem.", "Kannst du please the file schicken",
                "please check the Rechnung for the Müller account", "Je ne sais pas si on va au restaurant",
            ),
        }.items():  # fmt: skip
            for text in texts:
                with self.subTest(text):
                    self.assertEqual(detect_language(text), expected)

    def test_the_texts_of_the_benchmark_never_get_a_wrong_language(self) -> None:
        found = {"de": 0, "en": 0, "mix": 0}
        for case in CASES:
            with self.subTest(case.original):
                language = detect_language(case.original)
                self.assertIn(language, ("de-en", case.language))
                found[case.language] += language == case.language
        # Very short ones may stay undecided.
        for language in ("de", "en"):
            self.assertGreater(found[language], 0.6 * sum(case.language == language for case in CASES))
        self.assertEqual({detect_language(text) for text, _ in SAMPLES}, {"de-en"})
        self.assertEqual({detect_language(text) for text, _ in ENGLISH_SAMPLES}, {"en"})

    def test_auto_is_a_choice_and_not_the_default(self) -> None:
        self.assertEqual(ProofreadConfig().prompt_preset, "de-en")
        config = parse_config({"prompt_preset": "auto"})
        self.assertEqual((config.prompt_preset, config.system_prompt), ("auto", PRESETS["de-en"]))
        english = config.for_text("This is the text.")
        self.assertEqual((english.prompt_preset, english.system_prompt), ("en", PRESETS["en"]))
        self.assertEqual(config.prompt_preset, "auto")
        for data in ({"prompt_preset": "de"}, {"system_prompt": "Nur Kommas."}):
            config = parse_config(data)
            self.assertIs(config.for_text("This is the text."), config)


if __name__ == "__main__":
    unittest.main()
