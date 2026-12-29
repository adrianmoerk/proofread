# NixOS and Home Manager

Two modules belong together: the NixOS module runs the language model, and the Home
Manager module installs the popup and its keybinds.

## Setup

Add the flake:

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

Both modules build everything from your own nixpkgs, so there is no need for
`inputs.nixpkgs.follows`. They are tested with NixOS 26.05.

Turn on the server in the system's config:

```nix
services.proofread-llm = {
  enable = true;
  backend = "vulkan"; # AMD, Intel or NVIDIA graphics; or "cuda", or "cpu"
  allowedUsers = ["alice"];
};
hardware.graphics.enable = true; # not needed for "cpu"
```

And the popup in Home Manager:

```nix
programs.proofread = {
  enable = true;
  zsh.enable = true;    # Ctrl+X, then p, corrects the command line
  neovim.enable = true; # <leader>p opens the popup, <leader>P corrects right away
};
```

After the rebuild, **log out and in once**, so that you belong to the group that may
read the server's key. Meanwhile the model is downloaded (2.6 GB). `proofread-llm-status`
shows the progress, and the server starts by itself afterwards.

## Keybinds

Change them, for example to `"Ctrl+Alt+P"`, or to `null` for none:

| Option of `programs.proofread.keybinds` | Default | |
| --- | --- | --- |
| `selection` | `"Super+P"` | review the selected text |
| `field` | `"Super+Shift+P"` | review the whole text field |
| `quick` | `"Super+Alt+P"` | correct the selected text at once, see [Quick apply](desktops.md#quick-apply) |

| Desktop | What to do |
| --- | --- |
| Hyprland, Sway | Nothing, if Home Manager manages the compositor. Otherwise set `keybinds.hyprland.enable` or `keybinds.sway.enable`, and load the file it writes: `source = ~/.config/hypr/proofread.conf`, `require("proofread")` in `hyprland.lua`, or `include ~/.config/sway/proofread.conf`. |
| niri | Set `keybinds.niri.enable = true` and add `include "proofread.kdl"` to your `config.kdl`. If a module generates that file, give it the text in `config.programs.proofread.keybinds.niri.text`. |
| GNOME | Set `keybinds.gnome.enable = true`. This replaces the list of custom shortcuts from GNOME's settings, so add those to `dconf.settings` too. Or run `proofread setup-keybinds --apply` once instead, which keeps them. |
| KDE Plasma | Home Manager can't set Plasma's shortcuts. Run `proofread setup-keybinds`, which shows the steps. |

Hyprland's example config already uses Super+P for `pseudo`, and Hyprland runs both
actions. Remove that line if it is in your config. See [desktops.md](desktops.md) for
what works on which desktop.

### Replacing text on KDE Plasma and GNOME

With Wayland, these two only let programs type through the kernel. Without that, the
corrected text goes to the clipboard and you paste it yourself. To have it replaced, turn on
`ydotool` in NixOS, and log in again:

```nix
programs.ydotool.enable = true;
users.users.alice.extraGroups = ["ydotool"];
```

This lets every program you start press keys in any other. Read
[dotool and ydotool](desktops.md#dotool-and-ydotool) first.

## Faster popup

```nix
programs.proofread.daemon.enable = true;
```

This runs `proofread-daemon` as a service of your user. It keeps the app loaded, so that the
keybinds open the popup sooner. It is off by default, and everything works without it too. The service
starts with `graphical-session.target`, so your desktop has to start that. GNOME, KDE Plasma
and niri do, and so do Hyprland and Sway if Home Manager manages them.

```sh
proofread-daemon --status
journalctl --user -u proofread-daemon -b # its log
```

## Another prompt or server

```nix
programs.proofread = {
  promptPreset = "de"; # "de-en" (default), "de" or "en"
  # Or your own instruction for the model:
  # systemPrompt = "Correct only the punctuation. Answer with the text alone.";

  # Any OpenAI-compatible server, here Ollama. Tried in this order.
  endpoints = [
    {
      name = "ollama";
      base_url = "http://127.0.0.1:11434/v1";
      model = "gemma4:e2b";
    }
  ];

  # Everything else from docs/config.md
  extraSettings = {
    ui_language = "en"; # language of the popup: "auto" (default), "de" or "en"
    paste_mode = "clipboard-safe";
  };
};
```

The local server reads its instruction once at start, so that already the first correction
is fast. If all users share a prompt, set it in NixOS instead, with
`services.proofread-llm.promptPreset` or `.systemPrompt`. Home Manager then uses the same.

Setting `endpoints` replaces the local server. To have both, add
`osConfig.services.proofread-llm.clientEndpoint` to the list.

Don't write `api_key` here: the config ends up in the Nix store, which every user of the
machine can read. Use `api_key_file` with a path outside of it.

With Home Manager on its own, without the NixOS module system around it, the popup
expects the server at its standard address. If you changed `port`, set `endpoints`.

## The server

| Option of `services.proofread-llm` | Default | |
| --- | --- | --- |
| `backend` | `"cpu"` | `"vulkan"`, `"cuda"` or `"cpu"` |
| `allowedUsers` | `[]` | who may use the server |
| `package` | release for `backend` | your own llama.cpp, see below |
| `port` | `18475` | on 127.0.0.1 only |
| `threads` | llama.cpp decides | CPU threads |
| `contextSize` | `4096` | in tokens, for the instruction, the text and its correction together. On a GPU, each of the `parallel` requests gets this much. |
| `parallel` | `null`: 4 | how many requests a GPU works on at the same time. Each one needs memory for its context, so `1` saves some. The CPU always does one after the other. |
| `specNgramN` | `null`: 1 | how many tokens must repeat before the server guesses from your text how the correction goes on |
| `specNgramM` | `null`: 3 on the CPU, 8 on a GPU | how many tokens it guesses at once |
| `promptPreset`, `systemPrompt` | `"de-en"` | the instruction to read at start, see above |
| `autoStart` | `true` | start at boot |

The two `specNgram` options only change the speed, not the result (speculative decoding). A
wrong guess costs time, so compare with `proofread --bench` before and after.

`proofread-llm-off` frees the memory and keeps the server off, also after a reboot or a
rebuild. `proofread-llm-on` starts it again. Both ask for your sudo password.

If the graphics driver has no Vulkan, or the server crashes twice within ten minutes,
it continues on the CPU, and the popup says so. Switching it off and on tries Vulkan again.
With several GPUs, Vulkan takes the first one. To choose another, set its number:

```nix
systemd.services.proofread-llm.environment.GGML_VK_VISIBLE_DEVICES = "1";
```

`backend = "cuda"` includes NVIDIA's CUDA libraries, so it needs
`nixpkgs.config.allowUnfree = true` and downloads 0.8 GB. Vulkan works on NVIDIA cards too.

### Your own llama.cpp

By default the module uses the official llama.cpp release, which has a fast build for
each CPU generation. The one in nixpkgs works as well, but its CPU part is built
without AVX and therefore slower. Any package with `bin/llama-server` is fine, for
example one that is on your system already:

```nix
services.proofread-llm.package = pkgs.llama-cpp.override {vulkanSupport = true;};
```

If the program has another name or place, a link is enough:

```nix
services.proofread-llm.package = pkgs.runCommand "llama-server" {} ''
  mkdir -p $out/bin
  ln -s ${myLlama}/libexec/llama-server $out/bin/llama-server
'';
```

### What it may do

Your texts stay on the machine. The server listens on 127.0.0.1 only, and systemd
blocks every connection from it to other addresses. Each request needs the key in
`/var/lib/proofread-llm/api-key`, which is generated on your machine and readable for
`allowedUsers`. The server runs as its own user, without access to home directories, and
sees no devices apart from the GPU. Only the separate download unit reaches the internet;
it checks the model's SHA-256 before the server may load it.

## Without the modules

```sh
nix run github:adrianmoerk/proofread -- setup
nix run github:adrianmoerk/proofread#screenshots -- DIR # draws the popup with made-up text
nix flake check github:adrianmoerk/proofread            # all tests, two of them in a VM
```

`packages` also has `llama-server-vulkan`, `llama-server-cuda` and `llama-server-cpu`.
