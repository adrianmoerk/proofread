# The popup, its config and its keybinds for one user.
{
  config,
  lib,
  # null without NixOS
  osConfig,
  pkgs,
  ...
}: let
  inherit (lib) mkOption types;
  cfg = config.programs.proofread;
  json = pkgs.formats.json {};
  server = osConfig.services.proofread-llm or null;
  # The server has read its own instruction at start, so better use the same.
  systemPrompt =
    if cfg.promptPreset == "custom" && cfg.systemPrompt == null && cfg.systemPromptFile == null
    then server.systemPrompt or null
    else cfg.systemPrompt;

  # The same as services.proofread-llm.clientEndpoint, for a Home Manager that
  # can't see the NixOS config.
  standardEndpoint = {
    name = "local-proofread";
    base_url = "http://127.0.0.1:18475/v1";
    model = "proofread";
    api_key_file = "/var/lib/proofread-llm/api-key";
    off_file = "/var/lib/proofread-llm.off";
    backend_file = "/run/proofread-llm/backend";
  };

  hyprland = config.wayland.windowManager.hyprland;
  sway = config.wayland.windowManager.sway;
  texts = import ./keybinds.nix {inherit lib;} {
    program = lib.getExe' cfg.package "proofread-desktop";
    inherit (cfg.keybinds) selection field quick format both settleMs;
  };

  # Lua drops nil from tables, so "no key" has to be false.
  orFalse = key:
    if key == null
    then false
    else key;

  # Where Home Manager writes the compositor's config, the keybinds become part of
  # it. Otherwise they go to a file that the user's own config includes.
  compositor = name: how: managed: {
    enable = mkOption {
      type = types.bool;
      default = managed;
      defaultText = lib.literalMD "whether Home Manager manages ${name}";
      description = "Whether to set the keybinds and the window rule for ${name}. ${how}";
    };
  };
in {
  options.programs.proofread = {
    enable = lib.mkEnableOption "the proofread popup";

    package = mkOption {
      type = types.package;
      default = pkgs.callPackage ./package.nix {};
      defaultText = lib.literalMD "the `proofread` package of this flake";
      description = "The proofread package to use.";
    };

    promptPreset = mkOption {
      type = types.enum [
        "auto"
        "de-en"
        "de"
        "en"
        "custom"
      ];
      default =
        if cfg.systemPrompt != null || cfg.systemPromptFile != null
        then "custom"
        else server.promptPreset or "de-en";
      defaultText = lib.literalMD ''`"custom"` with your own prompt, otherwise the one of `services.proofread-llm`, or `"de-en"`'';
      description = ''
        The instruction for the model: `de-en` for German with English technical terms,
        `de`, `en`, or `custom` for your own.
      '';
    };

    systemPrompt = mkOption {
      type = types.nullOr types.lines;
      default = null;
      description = "Your own instruction for the model.";
    };

    systemPromptFile = mkOption {
      type = types.nullOr (types.either types.path types.str);
      default = null;
      example = "/home/alice/prompt.txt";
      description = "A file with your own instruction for the model.";
    };

    endpoints = mkOption {
      type = types.listOf json.type;
      default =
        if server == null
        then [standardEndpoint]
        else lib.optional server.enable server.clientEndpoint;
      defaultText = lib.literalMD "the server from `services.proofread-llm`";
      example = lib.literalExpression ''
        [
          {
            name = "ollama";
            base_url = "http://127.0.0.1:11434/v1";
            model = "gemma4:e2b";
          }
        ]
      '';
      description = ''
        OpenAI-compatible servers, tried in this order. The config ends up in the
        world-readable Nix store, so give a key as `api_key_file`, not as `api_key`.
      '';
    };

    extraSettings = mkOption {
      inherit (json) type;
      default = {};
      example = {
        ui_language = "en";
        paste_mode = "clipboard-safe";
      };
      description = ''
        More settings for {file}`config.json`, such as `ui_language` for the language of
        the popup. See docs/config.md.
      '';
    };

    keybinds = {
      selection = mkOption {
        type = types.nullOr types.str;
        default = "Super+P";
        description = "Keys that proofread the selected text. `null` for none.";
      };
      field = mkOption {
        type = types.nullOr types.str;
        default = "Super+Shift+P";
        description = "Keys that proofread the whole text field. `null` for none.";
      };
      quick = mkOption {
        type = types.nullOr types.str;
        default = "Super+Alt+P";
        description = ''
          Keys that correct the selected text at once. The popup only opens if there is
          something to decide. `null` for none.
        '';
      };
      format = mkOption {
        type = types.nullOr types.str;
        default = null;
        example = "Super+Ctrl+P";
        description = "Keys that split the selected text into paragraphs, without changing a word. `null` for none.";
      };
      both = mkOption {
        type = types.nullOr types.str;
        default = null;
        example = "Super+Ctrl+Shift+P";
        description = "Keys that proofread the selected text and split it into paragraphs. `null` for none.";
      };
      settleMs = mkOption {
        type = types.ints.unsigned;
        default = 200;
        description = "Milliseconds to wait until the keys are released, before text is copied.";
      };

      hyprland =
        compositor "Hyprland" ''
          Without `wayland.windowManager.hyprland.enable`, add
          `source = ~/.config/hypr/proofread.conf` to your {file}`hyprland.conf`, or
          `require("proofread")` to your {file}`hyprland.lua`.
        ''
        hyprland.enable;
      sway =
        compositor "Sway" ''
          Without `wayland.windowManager.sway.enable`, add
          `include ~/.config/sway/proofread.conf` to your config.
        ''
        sway.enable;
      niri =
        compositor "niri" ''
          Add `include "proofread.kdl"` to your {file}`config.kdl`.
        ''
        false
        // {
          text = mkOption {
            type = types.lines;
            readOnly = true;
            default = texts.niri;
            defaultText = lib.literalMD "generated";
            description = "The same config as text, for a module that generates your {file}`config.kdl`.";
          };
        };
      gnome.enable = mkOption {
        type = types.bool;
        default = false;
        description = ''
          Whether to set GNOME's custom shortcuts. This replaces the list of custom
          shortcuts from GNOME's settings; add those to `dconf.settings` too. If a
          keybind is Super+P, GNOME no longer switches monitors with it.
        '';
      };
    };

    daemon.enable = mkOption {
      type = types.bool;
      default = false;
      description = ''
        Whether to run `proofread-daemon` in the graphical session. It keeps the app
        loaded, so that the popup opens sooner. Everything works without it too.
      '';
    };

    zsh.enable = lib.mkEnableOption "correcting the zsh command line with Ctrl+X P";

    neovim = {
      enable = lib.mkEnableOption "correcting text in Neovim, also with a config that Home Manager doesn't manage";
      popupKey = mkOption {
        type = types.nullOr types.str;
        default = "<leader>p";
        description = "Opens the popup for the selection or paragraph. An existing mapping of yours stays.";
      };
      autoKey = mkOption {
        type = types.nullOr types.str;
        default = "<leader>P";
        description = "Applies the safe corrections without asking. An existing mapping of yours stays.";
      };
    };
  };

  config = lib.mkIf cfg.enable {
    assertions = [
      {
        assertion = cfg.endpoints != [];
        message = "programs.proofread has no server: enable services.proofread-llm in NixOS, or set programs.proofread.endpoints.";
      }
      {
        assertion = (cfg.promptPreset == "custom") == ((systemPrompt != null) != (cfg.systemPromptFile != null));
        message = ''programs.proofread: set either systemPrompt or systemPromptFile, together with promptPreset = "custom" or without promptPreset.'';
      }
    ];
    warnings =
      lib.optional (lib.any (endpoint: (endpoint.api_key or "") != "") cfg.endpoints)
      "programs.proofread.endpoints: api_key ends up in the world-readable Nix store. Use api_key_file.";

    home.packages = [cfg.package];

    xdg.configFile = lib.mkMerge [
      {
        "proofread/config.json".source = json.generate "proofread-config.json" (
          {
            inherit (cfg) endpoints;
            prompt_preset = cfg.promptPreset;
          }
          // lib.optionalAttrs (systemPrompt != null) {system_prompt = systemPrompt;}
          // lib.optionalAttrs (cfg.systemPromptFile != null) {system_prompt_file = "${cfg.systemPromptFile}";}
          // cfg.extraSettings
        );
      }
      (lib.mkIf cfg.keybinds.niri.enable {
        "niri/proofread.kdl".text = texts.niri;
      })
      (lib.mkIf (cfg.keybinds.hyprland.enable && !hyprland.enable) {
        "hypr/proofread.conf".text = texts.hyprlang;
        "hypr/proofread.lua".text = texts.lua;
      })
      (lib.mkIf (cfg.keybinds.sway.enable && !sway.enable) {
        "sway/proofread.conf".text = texts.sway;
      })
    ];

    wayland.windowManager.hyprland.extraConfig = lib.mkIf (cfg.keybinds.hyprland.enable && hyprland.enable) (
      if hyprland.configType == "lua"
      then texts.lua
      else texts.hyprlang
    );
    wayland.windowManager.sway.extraConfig = lib.mkIf (cfg.keybinds.sway.enable && sway.enable) texts.sway;
    dconf.settings = lib.mkIf cfg.keybinds.gnome.enable texts.gnome;

    systemd.user.services.proofread-daemon = lib.mkIf cfg.daemon.enable {
      Unit = {
        Description = "Keeps the proofread popup loaded";
        After = ["graphical-session.target"];
        PartOf = ["graphical-session.target"];
      };
      Service = {
        ExecStart = "${cfg.package}/bin/proofread-daemon";
        Restart = "on-failure";
        # Not the wl-copy or xclip that still holds what the user copied.
        KillMode = "process";
      };
      Install.WantedBy = ["graphical-session.target"];
    };

    programs.zsh.initContent = lib.mkIf cfg.zsh.enable (lib.mkAfter ''
      source ${cfg.package}/share/proofread/proofread.zsh
    '');

    # Neovim looks into this directory by itself, and so does lazy.nvim. Only the
    # small file in plugin/ is loaded at start.
    xdg.dataFile = lib.mkIf cfg.neovim.enable {
      "nvim/site/lua/proofread.lua".source = "${cfg.package}/share/proofread/proofread.lua";
      "nvim/site/plugin/proofread.lua".text = ''
        require("proofread").setup(${lib.generators.toLua {} {
          keys = {
            popup = orFalse cfg.neovim.popupKey;
            auto = orFalse cfg.neovim.autoKey;
          };
        }})
      '';
    };
  };
}
