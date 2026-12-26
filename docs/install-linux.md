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
3. **Model server:** one of these, which the script asks for:
   - **llama.cpp** (`--backend llama`) as a service of your user. It downloads the
     official release and Gemma 4 E2B (2.6 GB) and checks both against the SHA-256 in
     [`scripts/pins.env`](../scripts/pins.env). An interrupted download continues the next
     time.
   - **Ollama** (`--backend ollama`), if it is installed already. The script pulls
     `gemma4:e2b`.
   - **none** (`--backend none`): you enter a server in `config.json`, see
     [config.md](config.md).
4. **Config:** puts that server at the front of `~/.config/proofread/config.json`. Your
   other settings stay, and the old file is kept as `config.json.bak`. Only you can read
   the two, because they can contain API keys.
5. **Keybinds:** runs `proofread setup-keybinds --apply` for Super+P and Super+Shift+P.

`--help` lists the options, such as `--no-deps`, or `--yes` to answer every question with yes,
including the one about sudo.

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

## Neovim and zsh

```sh
mkdir -p ~/.config/nvim/lua
cp editors/nvim/proofread.lua ~/.config/nvim/lua/
echo 'require("proofread").setup()' >> ~/.config/nvim/init.lua

cp shell/proofread.zsh ~/.config/proofread/
echo 'source ~/.config/proofread/proofread.zsh' >> ~/.zshrc
```

In Neovim (0.11 or newer), `<leader>p` opens the popup for the selection or paragraph, and
`<leader>P` applies the safe corrections right away. In zsh, Ctrl+X P corrects the
command line.

## Update and removal

To update, run `git pull` and the script again. Also run it again if `proofread` stops
working after your distribution moved to a new Python version.

To remove everything:

```sh
systemctl --user disable --now proofread-llm
pipx uninstall proofread # or: uv tool uninstall proofread
rm -r ~/.config/systemd/user/proofread-llm.service* ~/.local/bin/proofread-llm-* \
  ~/.local/share/proofread-llm ~/.local/state/proofread-llm ~/.local/share/proofread \
  ~/.config/proofread
systemctl --user daemon-reload
```

The keybinds stay in your desktop's config until you remove them there.
