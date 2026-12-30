# Arch, Fedora, Debian and Ubuntu

For NixOS, see [nixos.md](nixos.md).

```sh
git clone https://github.com/adrianmoerk/proofread
cd proofread
./scripts/install-linux.sh --dry-run # only shows what it would do
./scripts/install-linux.sh
```

The script asks before it installs packages with sudo and before it changes your
desktop's keybinds. Everything else belongs to your user. Running it again repairs or
updates the installation and keeps your settings.

You need GTK 4.12, PyGObject 3.46 and Python 3.11. Fedora, Arch, Debian 13 and Ubuntu
24.04 have them; Debian 12 and Ubuntu 22.04 don't. The script knows other distributions by
the `ID_LIKE` in their `/etc/os-release`. On all others it lists what you need.

## What it does

1. **Packages:** GTK 4 and PyGObject, `libnotify`, `wl-clipboard` and `wtype` for Wayland,
   `xclip` and `xdotool` for X11, `pipx`, and Vulkan with the driver for AMD and Intel. For
   NVIDIA it needs the vendor's driver, such as `nvidia-utils` on Arch, which you install
   yourself. Without a Vulkan driver the model runs on the CPU.
2. **App:** installs `proofread`, `proofread-popup` and `proofread-desktop` with `pipx` into
   `~/.local/bin`. It uses the PyGObject of your distribution, so nothing is compiled.
   With `--installer uv` it uses `uv tool install`, which has to compile PyGObject and
   needs a few more packages for that.
3. **Language of your texts:** German with English technical terms, only German, or only
   English. It is saved as `prompt_preset`. `--preset de-en`, `--preset de` or `--preset en`
   answers in advance. Without an answer, a choice from before stays, and otherwise an English
   `$LANG` means `en` and any other `de-en`. The popup's own language is
   [another setting](config.md#language-of-the-popup).
4. **Model server:** one of these, which the script asks for:
   - **llama.cpp** (`--backend llama`) as a service of your user. It downloads the
     official release and Gemma 4 E2B (2.6 GB) and checks both against the SHA-256 in
     [`scripts/pins.env`](../scripts/pins.env). An interrupted download continues the next
     time.
   - **Ollama** (`--backend ollama`), if it is installed already. The script pulls
     `gemma4:e2b`. `./scripts/setup-models.sh` can install Ollama too, and set up the larger
     E4B, see [config.md](config.md#guided-model-setup).
   - **none** (`--backend none`): you enter a server in `config.json`, see
     [config.md](config.md).
5. **Config:** puts that server at the front of `~/.config/proofread/config.json`. Your
   other settings stay, and the old file is kept as `config.json.bak`. Only you can read
   the two, because they can contain API keys.
6. **Keybinds:** runs `proofread setup-keybinds --apply` for Super+P and the
   [other shortcuts](../README.md#shortcuts).
7. **Extras,** each after a question:
   - **Test:** corrects one sentence, so that you see whether it works. Not offered with
     `--backend none` or while the server is switched off.
   - **Neovim plugin,** if `nvim` is installed.
   - **zsh widget,** if zsh is your shell or you have a `.zshrc`.

`--help` lists the options, such as:

| Option | |
| --- | --- |
| `--dry-run` | only show what would happen |
| `--yes` | answer every question with yes, including the one about sudo and the extras |
| `--preset de-en`, `de` or `en` | the language of your texts |
| `--no-deps` | leave the distribution's packages alone |
| `--no-keybinds` | don't set up keybinds |
| `--no-extras` | don't offer the test, the Neovim plugin and the zsh widget |

On KDE Plasma and GNOME with Wayland, `wtype` can't type into windows. There the
corrected text goes to the clipboard, unless you set up
[`dotool` or `ydotool`](desktops.md#dotool-and-ydotool) yourself. The script doesn't, because
that lets every program of yours press keys in any other.

## The llama.cpp service

```sh
proofread-llm-status # is it running, and on what?
proofread-llm-off    # frees the memory; stays off after a reboot
proofread-llm-on
journalctl --user -u proofread-llm -b # its log
```

With a GPU it uses Vulkan, which works for AMD, Intel and NVIDIA. If Vulkan doesn't work,
or the server crashes twice within ten minutes, it continues on the CPU. Choose with
`--gpu vulkan`, `--gpu cuda` (NVIDIA, 0.8 GB more to download) or `--gpu cpu`.

The service listens on 127.0.0.1 only and answers only with the key in
`~/.local/state/proofread-llm/api-key`, which is readable for you alone. It can't gain
privileges and, where your distribution allows user namespaces, it can write only to its
own directory. Ubuntu restricts those, so the script tries it out and tells you.

This is less than on NixOS, where the server runs as a separate user: here it could read
your files, and systemd can't block its connections to the internet. It is started with
llama.cpp's offline mode and without its web page and tools.

To change something in the service, use a drop-in, because the script overwrites the unit
itself: `systemctl --user edit proofread-llm`. For example, with several GPUs:

```ini
[Service]
Environment=GGML_VK_VISIBLE_DEVICES=1
```

## The daemon

`proofread-daemon` keeps the app loaded, so that the shortcuts open the popup sooner. You don't
need it, and the script doesn't set it up. To try it, run `proofread-daemon` in a terminal of your
desktop. To start it with every login, write
`~/.config/systemd/user/proofread-daemon.service`:

```ini
[Unit]
Description=Keeps the proofread popup loaded
After=graphical-session.target
PartOf=graphical-session.target

[Service]
ExecStart=%h/.local/bin/proofread-daemon
Restart=on-failure
KillMode=process

[Install]
WantedBy=graphical-session.target
```

```sh
systemctl --user daemon-reload
systemctl --user enable --now proofread-daemon
proofread-daemon --status
```

This needs a desktop that starts `graphical-session.target` and tells systemd about its
display, as GNOME and KDE Plasma do. On others, start `proofread-daemon` from the desktop's
autostart instead. Restart it after an update: `systemctl --user restart proofread-daemon`.

## Neovim and zsh

The script offers to set both up. It writes the plugin to `~/.local/share/nvim/site`, where
Neovim finds it by itself, and the widget to `~/.local/share/proofread/proofread.zsh`, with a
line in your `.zshrc` (the old one is kept as `.zshrc.before-proofread`). By hand:

```sh
mkdir -p ~/.config/nvim/lua
cp editors/nvim/proofread.lua ~/.config/nvim/lua/
echo 'require("proofread").setup()' >> ~/.config/nvim/init.lua

mkdir -p ~/.config/proofread
cp shell/proofread.zsh ~/.config/proofread/
echo 'source ~/.config/proofread/proofread.zsh' >> ~/.zshrc
```

In Neovim (0.11 or newer), `<leader>p` or `:Proofread` opens the popup for the selection or
paragraph, and `<leader>P` or `:ProofreadQuick` applies the safe corrections right away.
`:ProofreadInline` shows them in the buffer. It has no key unless you choose one:
`require("proofread").setup({ keys = { inline = "<leader>i" } })`.

In zsh, Ctrl+X, then p, corrects the command line, or only the quoted string that the cursor is
in, as in `git commit -m "..."`.

## Update and removal

To update, run `git pull` and the script again. Also run it again if `proofread` stops
working after your distribution moved to a new Python version.

To remove everything:

```sh
systemctl --user disable --now proofread-llm
systemctl --user disable --now proofread-daemon # if you set it up
pipx uninstall proofread # or: uv tool uninstall proofread
rm -f ~/.config/systemd/user/proofread-daemon.service \
  ~/.local/share/nvim/site/{lua,plugin}/proofread.lua
rm -r ~/.config/systemd/user/proofread-llm.service* ~/.local/bin/proofread-llm-* \
  ~/.local/share/proofread-llm ~/.local/state/proofread-llm ~/.local/share/proofread \
  ~/.config/proofread
systemctl --user daemon-reload
```

This also deletes your personal dictionary, which is in `~/.config/proofread`. The keybinds
stay in your desktop's config until you remove them there, and so does the line in your
`.zshrc`.
