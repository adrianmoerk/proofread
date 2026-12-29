"""Unit tests for the Windows port (platform-independent logic; runs on Linux and Windows)."""

from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from proofread import client
from proofread.config import EndpointConfig, load_config
from proofread.windows.llm_manager import (
    LocalLLMManager,
    build_llama_server_args,
    load_pins,
    write_windows_config,
)
from proofread.windows.win32 import WinWindow, make_default_ico_bytes


class WindowsPortTests(unittest.TestCase):
    def test_load_pins_reads_repo_pins_env(self) -> None:
        pins_path = Path(__file__).resolve().parents[1] / "scripts" / "pins.env"
        pins = load_pins(pins_path)
        self.assertTrue(pins.model_file.endswith(".gguf"))
        self.assertGreater(pins.model_bytes, 1_000_000_000)
        self.assertEqual(len(pins.model_sha256), 64)
        self.assertIn("win-vulkan-x64.zip", pins.llama_win_vulkan_url)
        self.assertIn("win-cpu-x64.zip", pins.llama_win_cpu_url)

    def test_build_llama_server_args_vulkan_vs_cpu(self) -> None:
        vulkan_args = build_llama_server_args(
            server_exe=Path("C:/bin/llama-server.exe"),
            model_path=Path("C:/models/gemma.gguf"),
            api_key_file=Path("C:/data/api-key"),
            backend="vulkan",
        )
        self.assertIn("--device", vulkan_args)
        self.assertEqual(vulkan_args[vulkan_args.index("--device") + 1], "Vulkan0")
        self.assertIn("--swa-full", vulkan_args)
        self.assertIn("--cache-ram", vulkan_args)
        self.assertEqual(vulkan_args[vulkan_args.index("--parallel") + 1], "4")

        cpu_args = build_llama_server_args(
            server_exe=Path("C:/bin/llama-server.exe"),
            model_path=Path("C:/models/gemma.gguf"),
            api_key_file=Path("C:/data/api-key"),
            backend="cpu-fallback",
        )
        self.assertEqual(cpu_args[cpu_args.index("--device") + 1], "none")
        self.assertEqual(cpu_args[cpu_args.index("--parallel") + 1], "1")
        self.assertEqual(cpu_args[cpu_args.index("--spec-ngram-simple-size-m") + 1], "3")

    def test_win_window_secret_and_terminal_detection(self) -> None:
        self.assertTrue(WinWindow(1, "KeePassXC.exe", "Database").is_secret())
        self.assertTrue(WinWindow(2, "Bitwarden.exe", "Vault").is_secret())
        self.assertTrue(WinWindow(3, "MyApp.exe", "Secrets").is_secret(also=("myapp",)))
        self.assertFalse(WinWindow(4, "notepad.exe", "Notes.txt").is_secret())

        self.assertTrue(WinWindow(5, "WindowsTerminal.exe", "PowerShell").is_terminal)
        self.assertTrue(WinWindow(6, "pwsh.exe", "pwsh").is_terminal)
        self.assertTrue(WinWindow(7, "cmd.exe", "Command Prompt").is_terminal)
        self.assertFalse(WinWindow(8, "Code.exe", "README.md").is_terminal)

    def test_default_ico_bytes_has_valid_header(self) -> None:
        ico = make_default_ico_bytes()
        # ICO header: reserved=0, type=1 (icon), count=1
        self.assertEqual(ico[:6], b"\x00\x00\x01\x00\x01\x00")
        self.assertGreater(len(ico), 4000)

    def test_write_windows_config_and_load_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "llm"
            cfg_file = Path(tmp) / "config.json"
            mgr = LocalLLMManager(data_dir=data_dir)
            ep = mgr.endpoint_dict()
            write_windows_config(endpoints=[ep], prompt_preset="de-en", target=cfg_file)

            loaded = load_config(cfg_file)
            self.assertEqual(loaded.prompt_preset, "de-en")
            self.assertEqual(len(loaded.endpoints), 1)
            self.assertEqual(loaded.endpoints[0].base_url, "http://127.0.0.1:18475/v1")
            self.assertEqual(loaded.endpoints[0].model, "proofread")
            raw = json.loads(cfg_file.read_text(encoding="utf-8"))
            self.assertIn("api_key_file", raw["endpoints"][0])

    def test_check_listener_skips_when_getuid_missing_on_windows(self) -> None:
        ep = EndpointConfig(
            name="local",
            base_url="http://127.0.0.1:18475/v1",
            model="proofread",
            backend_file="/nonexistent/backend",
        )
        fake_sock = mock.Mock()
        fake_sock.getpeername.return_value = ("127.0.0.1", 18475)
        with mock.patch.object(os, "getuid", create=True), mock.patch(
            "proofread.client.hasattr", return_value=False, create=True
        ):
            # Should not raise AttributeError when os.getuid is absent
            client._check_listener(ep, fake_sock)


if __name__ == "__main__":
    unittest.main()
