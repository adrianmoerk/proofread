# proofread

Highlight text in any app, press `Super+P`, and review the corrections before they replace
your text. A small language model on your own computer does the work, so nothing you write
leaves it.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/3-review-blocked-dark.png">
  <img src="docs/screenshots/3-review-blocked-light.png" width="780" alt="The popup lists each correction. Two changes in wording are switched off, with a button to turn them on.">
</picture>

It fixes capitalization, punctuation, typos and missing umlauts, and leaves your wording
alone. It is made for German with English technical terms, and has presets for plain German
and plain English. The popup speaks German or English, like your system or as you
[choose](docs/config.md#language-of-the-popup).

**Works on** Linux with Hyprland, KDE Plasma, GNOME, Niri, Sway or X11.
**[Install](#install)** · [Shortcuts](#shortcuts) · [Hardware](#hardware) · [Privacy](#privacy-and-safety) · [Documentation](#documentation)

## What it does

- **Any app.** `Super+P` takes the highlighted text, `Super+Shift+P` the whole text field.
  Afterwards your clipboard holds what it held before.
- **In a hurry?** `Super+Alt+P` corrects the highlighted text without asking. The popup only
  opens if there is something to decide.
- **A wall of text?** `Super+Ctrl+P` splits it into paragraphs without changing a word, and
  `Super+Ctrl+Shift+P` corrects it as well.
- **You decide.** Every change can be switched on and off, with the mouse or the keyboard.
- **It doesn't rewrite you.** A check that doesn't depend on the model compares both texts
  word by word. Changes in wording, numbers, links, paths and code start switched off.
- **No waiting in the dark.** The popup opens at once and shows the progress.
- **Where you write.** There is a [Neovim plugin](#neovim-and-zsh), a zsh shortcut for the
  command line, and `proofread` for scripts.
- **Your model.** It comes with Gemma 4 E2B, and works with Ollama, LM Studio, vLLM and
  every other OpenAI-compatible server.

<details>
<summary><b>More screenshots</b> (drawn with made-up text, and the times in them are made up too)</summary>

**While the model works**

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/1-loading-dark.png">
  <img src="docs/screenshots/1-loading-light.png" width="620" alt="The original text below a progress bar.">
</picture>

**Review:** the result, with everything that changed in green

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/2-review-dark.png">
  <img src="docs/screenshots/2-review-light.png" width="620" alt="The corrected text above the list of changes.">
</picture>

**Comparison** (`v`): old and new next to each other, and in yellow what is switched off

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/4-inline-diff-dark.png">
  <img src="docs/screenshots/4-inline-diff-light.png" width="620" alt="The text with the old words struck through before the new ones.">
</picture>

**Where the desktop doesn't let programs type,** the popup says so and copies the result

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/9-clipboard-safe-dark.png">
  <img src="docs/screenshots/9-clipboard-safe-light.png" width="620" alt="A banner explains that the corrected text will be copied and pasted with Ctrl+V.">
</picture>

**Nothing to correct**

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/5-no-changes-dark.png">
  <img src="docs/screenshots/5-no-changes-light.png" width="620" alt="A tick and the words: Alles korrekt.">
</picture>

**When something is wrong,** it says what to do

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/7-error-downloading-dark.png">
  <img src="docs/screenshots/7-error-downloading-light.png" width="620" alt="The model is still being downloaded, with the command that shows the progress.">
</picture>

</details>

### In the popup

| Key | |
| --- | --- |
| `Enter` / `Esc` | use the text / leave everything as it is |
| `j` `k` or arrows | choose a change |
| `Tab` / `Shift+Tab` | next / previous change that is still off |
| `Space` | switch it on or off |
| `e` | type your own wording for it, then `Enter`, or `Esc` to drop it |
| `i` | ignore the word: leave it as it is, and add it to your [dictionary](docs/config.md#your-own-words) |
| `a` / `Shift+A` | all safe changes on / the changes in wording too |
| `u` | undo |
| `v` | result, comparison or plain text |
| `1` `2` `3` | check again as German with English terms, only German, or only English |
| `r` | check again |

You don't have to wait for the model: press `Enter` while it still works, and the text is
used as soon as it is there. Pressing `Enter` again before that takes it back. If a change is
off or there is a warning, the popup stays open for you to look at it.

## Hardware

The model needs about **3 GB of memory** the whole time, and 4 GB of disk space.

| | |
| --- | --- |
| **Processor only** | Works everywhere, also without a graphics card. Should have AVX2 (Intel since 2013, AMD since 2015). |
| **Integrated graphics** (Vulkan) | Uses normal RAM. Similar speed, but keeps the processor free. |
| **Graphics card** (Vulkan or CUDA) | 4 GB of its own memory. Clearly the fastest. |

Expect one or two seconds for a sentence without a graphics card, and up to ten for a
paragraph. **That is an estimate, not a measurement.** `proofread --bench` tells you the
truth about your computer, and [docs/hardware.md](docs/hardware.md) has the details.

## Install

### Setup by OS

The app needs a model on your computer. `proofread setup-models` sets one up: with Ollama, or
as a checked download for `llama-server` (`--backend gguf`). It asks before it installs,
downloads or writes anything, and `--dry-run` only shows the steps. `--variant e4b` takes the
larger Gemma 4 E4B (4.2 GB) in place of E2B (2.6 GB, both as GGUF). The scripts below run it from
a checkout of this repository and need Python 3.11.

| | App | Model |
| --- | --- | --- |
| **Windows** | portable [`proofread.exe`](contrib/windows/README.md), which can also load E2B itself | `powershell -ExecutionPolicy Bypass -File .\scripts\install-windows.ps1 -SetupModels` |
| **Debian, Ubuntu** | [`./scripts/install-linux.sh`](#arch-fedora-debian-ubuntu), which also offers a model | `./scripts/setup-models.sh` for Ollama's installation, E4B or only the weights |
| **Other Linux** | [`./scripts/install-linux.sh`](#arch-fedora-debian-ubuntu) on Arch and Fedora | `./scripts/setup-models.sh` |
| **macOS** | only the command line, no popup: `PYTHONPATH=src python3 -m proofread "das ist ein tset"` | `./scripts/setup-models.sh`, with Homebrew's Ollama or `--backend gguf` |
| **NixOS** | [both modules](#nixos) | included: `services.proofread-llm`, or [the model in the Nix store](docs/nixos.md#the-model-in-the-nix-store) |

With `--backend gguf` you start `llama-server` yourself, on port 18478; the script prints the
command. [docs/config.md](docs/config.md#guided-model-setup) has the options.

### NixOS

Add the flake with both modules. The first one runs the model, the second one is the popup:

```nix
{
  inputs.proofread.url = "github:adrianmoerk/proofread";

  outputs = {nixpkgs, home-manager, proofread, ...}: {
    nixosConfigurations.myhost = nixpkgs.lib.nixosSystem {
      modules = [
        ./configuration.nix
        proofread.nixosModules.default
        home-manager.nixosModules.home-manager
        {home-manager.sharedModules = [proofread.homeManagerModules.default];}
      ];
    };
  };
}
```

```nix
# In the system's config
services.proofread-llm = {
  enable = true;
  backend = "vulkan"; # or "cuda", or "cpu"
  allowedUsers = ["alice"];
};
hardware.graphics.enable = true; # not needed for "cpu"
```

```nix
# In Home Manager
programs.proofread = {
  enable = true;
  zsh.enable = true;
  neovim.enable = true;
};
```

Rebuild, then **log out and in once**. The model (2.6 GB) is downloaded in the background;
`proofread-llm-status` shows how far it is. More in [docs/nixos.md](docs/nixos.md).

If the rebuild itself should fetch the model, there is a second, optional module,
`nixosModules.local-model`, and the packages `gemma-4-e2b-model` and `gemma-4-e4b-model`. It uses
port 18478 and leaves `services.proofread-llm` (18475) alone, see
[docs/nixos.md](docs/nixos.md#the-model-in-the-nix-store).

### Arch, Fedora, Debian, Ubuntu

```sh
git clone https://github.com/adrianmoerk/proofread
cd proofread
./scripts/install-linux.sh --dry-run # shows what it would do
./scripts/install-linux.sh
```

It asks for the language of your texts and which model server you want: llama.cpp as a
service of your user, or the Ollama that you have. It also asks before it uses `sudo` and
before it sets up your shortcuts, Neovim or zsh, and you can run it again at any time. You
need GTK 4.12, so at least Debian 13 or Ubuntu 24.04. More, also about removing it, in
[docs/install-linux.md](docs/install-linux.md). The installer is tested in containers and
VMs, not yet on real Arch, Fedora, Debian or Ubuntu machines; please report what goes wrong.

### With a server you already have

Install only the app, then tell it where the server is:

```sh
./scripts/install-linux.sh --backend none

proofread setup-models                                                 # installs Ollama and its model, if you agree
proofread setup --endpoint ollama                                      # with: ollama pull gemma4:e2b
proofread setup --endpoint http://127.0.0.1:1234/v1 --model MODEL-NAME # LM Studio
proofread setup                                                        # asks for everything
```

[docs/config.md](docs/config.md) has examples for Ollama, LM Studio, vLLM and remote servers,
and explains how to use your own instruction for the model.

### Try it

```sh
echo 'das ist ein tset' | proofread # corrects without a popup
proofread --check-health            # is the server there?
```

## Shortcuts

`proofread setup-keybinds` finds out which desktop you use and shows what to add.
With `--apply` it adds that for you and keeps a copy of your old settings.

| | |
| --- | --- |
| `Super+P` | review the highlighted text |
| `Super+Shift+P` | review the whole text field |
| `Super+Alt+P` | correct the highlighted text at once |
| `Super+Ctrl+P` | split the highlighted text into paragraphs |
| `Super+Ctrl+Shift+P` | correct the highlighted text and split it into paragraphs |

| Desktop | How to set them up | Text gets replaced |
| --- | --- | --- |
| **Hyprland** | `proofread setup-keybinds --apply` | yes |
| **Niri** (25.11 or newer) | `proofread setup-keybinds --apply` | yes |
| **Sway** | `proofread setup-keybinds --apply` | yes |
| **GNOME** | `proofread setup-keybinds --apply` | on Wayland only with `dotool` or `ydotool` |
| **KDE Plasma** | by hand in System Settings, `proofread setup-keybinds` shows how | on Wayland only with `dotool` or `ydotool` |
| **X11, i3 and others** | by hand, `proofread setup-keybinds` prints the commands | yes |

On NixOS, Home Manager can set them for Hyprland, Sway, Niri and GNOME, see
[docs/nixos.md](docs/nixos.md#keybinds).

**KDE Plasma and GNOME on Wayland** don't let normal programs press keys for you. There
`proofread` works in the **clipboard-safe mode**: highlight the text, press `Super+P`, press
`Enter` in the popup, and paste with `Ctrl+V`. If it finds no text, copy it with `Ctrl+C`
first. `dotool` or `ydotool` make it possible to replace the text directly, but every program
you start can then press keys in any other. Read
[docs/desktops.md](docs/desktops.md#dotool-and-ydotool) before you decide.

If you prefer the clipboard-safe mode everywhere, put `"paste_mode": "clipboard-safe"` into
`config.json`.

## Neovim and zsh

- **Neovim** (0.11 or newer), for the selection, a range of lines, or else the paragraph:

  | Command | Key | |
  | --- | --- | --- |
  | `:Proofread` | `<leader>p` | review the changes in the popup |
  | `:ProofreadQuick` | `<leader>P` | apply the safe corrections right away |
  | `:ProofreadInline` | none | review them in the buffer: `Tab` next, `x` on or off, `Enter` apply, `q` cancel |

- **zsh:** `Ctrl+X`, then `p`, corrects the command line. If the cursor is in a quoted string,
  as in `git commit -m "..."`, it takes only the text in the quotes and escapes what the
  correction adds. With a selection, it takes only that.

On NixOS, the two options above switch them on. Elsewhere, the installer offers to set them
up, or you copy
[`editors/nvim/proofread.lua`](editors/nvim/proofread.lua) and
[`shell/proofread.zsh`](shell/proofread.zsh) as
[docs/install-linux.md](docs/install-linux.md#neovim-and-zsh) shows.

## Faster popup

`proofread-daemon` is optional. It keeps the app loaded in the background, so that the
shortcuts open the popup sooner. Everything works without it too. On NixOS, set
`programs.proofread.daemon.enable = true`. Elsewhere, see
[docs/install-linux.md](docs/install-linux.md#the-daemon).

## Windows

[contrib/windows](contrib/windows/README.md) documents the standalone portable **`proofread.exe`**
(system tray, global shortcuts `Ctrl+Alt+P` / `Ctrl+Alt+Shift+P` / `Ctrl+Alt+Q`, full review
popup, auto-replace, and automatic first-run download of `llama-server.exe` + Gemma 4 E2B or
Ollama/remote servers). Built automatically via
[`.github/workflows/build-windows.yml`](.github/workflows/build-windows.yml) or locally with
`.\packaging\windows\build.ps1`.

## Android

[android](android/README.md) has a native app for Android 8.0 or newer. Select text in any app, tap
**Proofread** in the toolbar above it, review the changes, and the text is replaced. That works with
FUTO Keyboard and every other keyboard. The model runs on your computer at home (`proofread-llm`,
Ollama or LM Studio), over your own network or Tailscale.
[`.github/workflows/build-android.yml`](.github/workflows/build-android.yml) builds the APK.

## Privacy and safety

- **Your texts stay on the computer,** unless you enter a server elsewhere. The app talks
  only to the address in `config.json`. It ignores proxies, doesn't follow redirects, and
  keeps no history.
- **The model server** listens on `127.0.0.1` only. Apart from a health check, it answers
  nobody without a random key that is generated on your computer.
  - On NixOS it runs as its own user, can't read your files, and systemd blocks its
    connections to other computers.
  - The installer's service runs as you. It gets fewer limits and could read your files, see
    [docs/install-linux.md](docs/install-linux.md#the-llamacpp-service).
- **Downloads** of the model and llama.cpp are checked against the SHA-256 in
  [`scripts/pins.env`](scripts/pins.env) before they are used.
- **Passwords:** `proofread` does nothing in the windows of common password managers, and
  neither reads nor overwrites clipboard entries that are marked as secret. GNOME doesn't
  tell which window is active, and neither does Plasma without `kdotool`, so there only the
  mark protects you. Some password managers don't set it.
- **No typing into the wrong window:** the corrected text is only pasted if the original
  window has the focus again. Where the desktop doesn't tell, the popup must have had the
  focus all the time. Otherwise the text is copied, and a notification says so.

What it can't protect you from:

- **Clipboard histories:** the text passes through the clipboard, so a clipboard manager may
  keep it.
- **Other people on the same computer:** while the server is off or has crashed, another
  user's program could listen on its port. `proofread` checks for that and then sends
  nothing. It can't check servers without a `backend_file` in `config.json`, such as Ollama,
  or systems that hide `/proc/net/tcp`, and it can't tell users apart when it runs inside a
  sandbox such as bubblewrap or an FHS environment, where all other users look the same. On
  a shared computer, use those only while you know that the server is running.
- **Mistakes of the model:** it is small. Read the changes before you press `Enter`.

## Documentation

| | |
| --- | --- |
| [docs/nixos.md](docs/nixos.md) | both modules, their options, your own llama.cpp |
| [docs/install-linux.md](docs/install-linux.md) | what the installer does, the service, updates, removal |
| [docs/desktops.md](docs/desktops.md) | what works on which desktop, shortcuts, what to do if it doesn't work |
| [docs/config.md](docs/config.md) | `config.json`, your own words, servers, environment variables, exit codes |
| [docs/hardware.md](docs/hardware.md) | memory, backends, speed |

## Development

```sh
nix flake check                    # all tests, also in virtual machines
nix run .#screenshots -- DIR       # draws the popup, without looking at your screen
```

Without Nix, with GTK 4 and PyGObject installed: `PYTHONPATH=src python3 -m unittest discover
-s tests -t .` skips what needs a display. The tests use a stand-in for the model, so they
say nothing about how good or fast it is. How far each desktop is tested is in
[docs/desktops.md](docs/desktops.md#what-works-where).

## License

[MIT](LICENSE). llama.cpp is MIT too, and Gemma 4 is under the Apache License 2.0. Neither is
part of this repository. NVIDIA's CUDA libraries, which are only downloaded for the `cuda`
backend, have their own license.
