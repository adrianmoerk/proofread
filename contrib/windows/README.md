# Windows (`proofread.exe`)

Standalone portable Windows app with a system tray icon, global shortcuts, full review popup,
auto-replace, and optional self-contained Gemma 4 E2B + `llama-server.exe` management.

## Download or build `proofread.exe`

- **GitHub Actions / Releases:** Push to `main` or tag `v*` to run
  [`.github/workflows/build-windows.yml`](../../.github/workflows/build-windows.yml), which
  builds and uploads `proofread.exe` (+ SHA-256) automatically on `windows-latest`.
- **Build locally on Windows:**

  ```powershell
  .\packaging\windows\build.ps1
  ```

  This produces a single portable `dist\proofread.exe` that you can send around without
  requiring Python on the target machine.

## First run

Double-click `proofread.exe`. On the first launch, the setup window lets you pick:

1. **Text language:** German + English technical terms (`de-en`), German (`de`), or English (`en`).
2. **Model backend:**
   - **Local Gemma 4 E2B (recommended):** Automatically downloads `llama-server.exe` (Vulkan
     GPU with CPU fallback) and the SHA-256-verified Gemma 4 E2B GGUF (~2.6 GB) into
     `%LOCALAPPDATA%\proofread\llm\` and runs it silently in the background while
     `proofread.exe` is open.
   - **Ollama** (`http://127.0.0.1:11434/v1`, model `gemma4:e2b`)
   - **LM Studio / Custom OpenAI-compatible server**

### Another model, or Ollama

[`scripts/install-windows.ps1`](../../scripts/install-windows.ps1) sets up Ollama with Gemma 4, or
downloads the weights for your own `llama-server`. It needs Python 3.11 or newer and a checkout of
this repository, and asks before each step:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\install-windows.ps1 -SetupModels -DryRun
powershell -ExecutionPolicy Bypass -File .\scripts\install-windows.ps1 -SetupModels
powershell -ExecutionPolicy Bypass -File .\scripts\install-windows.ps1 -SetupModels -Backend gguf -Variant e4b
```

It writes the same `config.json` that `proofread.exe` reads, and keeps the old one as
`config.json.bak`. With `-Backend gguf` you start `llama-server` yourself, on port 18478, so it
doesn't get in the way of the one that `proofread.exe` manages (18475). See
[docs/config.md](../../docs/config.md#guided-model-setup).

## Shortcuts

| Shortcut | Action |
| --- | --- |
| `Ctrl+Alt+P` | Review highlighted text in the popup and replace it |
| `Ctrl+Alt+Shift+P` | Select and review the whole text field |
| `Ctrl+Alt+Q` | Quick-apply safe fixes without opening the popup (opens popup if anything is held back) |

Right-click the green checkmark icon in the Windows system tray to check the clipboard,
start/stop the local model (to free ~3 GB RAM), switch between Auto-replace and
Clipboard-safe mode, edit `config.json` / `dictionary.txt`, or re-run Setup.

## Safety

- Password manager windows (KeePass, Bitwarden, 1Password, Proton Pass, etc.) and clipboard
  entries marked as secret (`ExcludeClipboardContentFromMonitorProcessing`,
  `Clipboard Viewer Ignore`, `CanIncludeInClipboardHistory = 0`) are never read.
- Terminal windows (`WindowsTerminal.exe`, `pwsh.exe`, `powershell.exe`, `cmd.exe`, etc.)
  always use clipboard-safe mode instead of typing over the terminal.
- `llama-server.exe` is attached to a Win32 Job Object so it shuts down automatically when
  `proofread.exe` exits.

## Minimal legacy script

The older clipboard-only Python script without a popup is still available as
`py contrib\windows\proofread_windows.py` (requires Python 3.11+ and Ollama).
