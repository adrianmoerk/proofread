# Both modules in complete configurations: what they set, which mistakes they catch,
# and whether the compositors accept the generated keybinds.
{
  pkgs,
  nixpkgs,
  home-manager,
}: let
  inherit (pkgs) lib;

  nixos = modules:
    (nixpkgs.lib.nixosSystem {
      modules =
        [
          ../nixos-module.nix
          home-manager.nixosModules.home-manager
          {
            nixpkgs.hostPlatform = pkgs.stdenv.hostPlatform.system;
            boot.loader.grub.enable = false;
            fileSystems."/" = {
              device = "none";
              fsType = "tmpfs";
            };
            system.stateVersion = "26.05";
            users.users.alice.isNormalUser = true;
            home-manager = {
              useGlobalPkgs = true;
              sharedModules = [../home-module.nix];
              users.alice = {
                home.stateVersion = "26.05";
                programs.proofread.enable = true;
              };
            };
          }
        ]
        ++ modules;
    })
    .config;
  standalone = module:
    (home-manager.lib.homeManagerConfiguration {
      inherit pkgs;
      modules = [
        ../home-module.nix
        {
          home = {
            username = "bob";
            homeDirectory = "/home/bob";
            # Hyprland still gets a hyprland.conf with this version.
            stateVersion = "25.11";
          };
          programs.proofread.enable = true;
        }
        module
      ];
    })
    .config;
  failed = config: map (entry: entry.message) (lib.filter (entry: !entry.assertion) config.assertions);
  # Only Alice's assertions and warnings, with these settings for the popup
  alicesMistakes = settings: let
    alice = (nixos [{home-manager.users.alice.programs.proofread = settings;}]).home-manager.users.alice;
  in {
    errors = lib.length (failed alice);
    warnings = lib.length alice.warnings;
  };

  full = nixos [
    {
      hardware.graphics.enable = true;
      programs.dconf.enable = true;
      programs.zsh.enable = true;
      services.proofread-llm = {
        enable = true;
        backend = "vulkan";
        allowedUsers = ["alice"];
        port = 18999;
      };
      home-manager.users.alice = {
        programs.zsh.enable = true;
        programs.proofread = {
          systemPrompt = "Nur Kommas.";
          extraSettings = {
            paste_mode = "clipboard-safe";
            ui_language = "en";
          };
          daemon.enable = true;
          keybinds = {
            field = "Ctrl+Alt+F9";
            niri.enable = true;
            gnome.enable = true;
          };
          zsh.enable = true;
          neovim.enable = true;
          neovim.autoKey = null;
        };
        wayland.windowManager.hyprland.enable = true;
        wayland.windowManager.sway.enable = true;
      };
    }
  ];
  alice = full.home-manager.users.alice;
  server = full.systemd.services.proofread-llm;
  cuda = nixos [
    {
      hardware.graphics.enable = true;
      nixpkgs.config.allowUnfree = true;
      services.proofread-llm = {
        enable = true;
        backend = "cuda";
        model = "e4b";
        package = pkgs.hello; # must not evaluate the default one
        systemPrompt = "Only commas.";
        threads = 6;
      };
    }
  ];
  # The optional second module, beside the first one
  both = extra:
    nixos [
      ../local-model-module.nix
      {
        services.proofread-llm.enable = true;
        services.proofread-local-model = {enable = true;} // extra;
      }
    ];
  localModel = both {};
  localModelArgs = config: lib.splitString " " (builtins.unsafeDiscardStringContext config.systemd.services.proofread-local-model.serviceConfig.ExecStart);

  bob = standalone {
    programs.proofread.keybinds = {
      hyprland.enable = true;
      sway.enable = true;
    };
  };

  # The lines about the quick keybind, with this value for the option
  quickBinds = quick:
    lib.filter (lib.hasInfix ''"quick"'') (lib.splitString "\n"
      (standalone {programs.proofread.keybinds = {inherit quick;};}).programs.proofread.keybinds.niri.text);

  # name = [actual expected]
  expectations = {
    "the module's assertions hold" = [(failed full ++ failed alice ++ failed cuda ++ failed bob) []];
    "allowed users can read the key" = [full.users.groups.proofread-llm.members ["alice"]];
    "the server only reaches this machine" = [
      [server.serviceConfig.IPAddressDeny server.serviceConfig.IPAddressAllow]
      ["any" ["localhost"]]
    ];
    "Vulkan gets the graphics devices only" = [
      [server.serviceConfig.PrivateDevices server.serviceConfig.DevicePolicy server.serviceConfig.DeviceAllow]
      [false "closed" ["char-drm rw" "char-nvidia* rw"]]
    ];
    "CUDA gets NVIDIA's devices only" = [cuda.systemd.services.proofread-llm.serviceConfig.DeviceAllow ["char-nvidia* rw"]];
    "the model can be changed" = [
      (let
        endpoint = cuda.services.proofread-llm.clientEndpoint;
        path = cuda.systemd.services.proofread-llm.environment.LLM_MODEL;
        fetch = cuda.systemd.services.proofread-llm-fetch.script;
      in [
        (baseNameOf path)
        (baseNameOf (dirOf path))
        (endpoint.weights_file == path)
        endpoint.weights_bytes
        (lib.hasInfix "gemma-4-E4B-it-qat-GGUF/resolve/" fetch)
        (lib.hasInfix "E2B" fetch)
      ])
      [
        "gemma-4-E4B-it-qat-UD-Q4_K_XL.gguf"
        "df0fd4ee07072c607c29a0a1cb4f98918426cca12f45a2776bdd6ee6d09a4de3"
        true
        4215695776
        true
        false
      ]
    ];
    "the local model is optional and leaves the other server alone" = [
      [
        (failed localModel)
        ((nixos [../local-model-module.nix]).systemd.services ? proofread-local-model)
        localModel.services.proofread-llm.port
        localModel.services.proofread-local-model.port
      ]
      [[] false 18475 18478]
    ];
    "the local model comes from the store and only this machine reaches it" = [
      (let
        args = localModelArgs localModel;
        unit = localModel.systemd.services.proofread-local-model.serviceConfig;
        after = flag: lib.elemAt args (1 + lib.lists.findFirstIndex (arg: arg == flag) null args);
      in [
        (lib.hasPrefix "/nix/store/" (after "--model"))
        (lib.hasSuffix "gemma-4-E2B-it-qat-UD-Q4_K_XL.gguf" (after "--model"))
        (map after ["--host" "--port" "--ctx-size"])
        (lib.elem "--threads" args)
        [unit.IPAddressDeny unit.IPAddressAllow unit.DynamicUser]
      ])
      [true true ["127.0.0.1" "18478" "4096"] false ["any" ["localhost"] true]]
    ];
    "the local model can be changed" = [
      (let
        args = localModelArgs (both {
          model = "e4b";
          port = 18999;
          contextSize = 8192;
          threads = 6;
        });
      in [(lib.any (lib.hasSuffix "gemma-4-E4B-it-qat-UD-Q4_K_XL.gguf") args) (lib.all (arg: lib.elem arg args) ["18999" "8192" "--threads" "6"])])
      [true true]
    ];
    "threads are only set on request" = [
      [(server.environment ? LLM_THREADS) cuda.systemd.services.proofread-llm.environment.LLM_THREADS]
      [false "6"]
    ];
    "a GPU backend needs the graphics driver" = [
      (failed (nixos [{services.proofread-llm = {enable = true;} // {backend = "vulkan";};}]))
      [''services.proofread-llm.backend = "vulkan" needs hardware.graphics.enable = true for the graphics driver.'']
    ];
    "a popup without any server is a mistake" = [
      (alicesMistakes {})
      {
        errors = 1;
        warnings = 0;
      }
    ];
    "two prompts at once are a mistake" = [
      (alicesMistakes {
        endpoints = [{base_url = "http://127.0.0.1:1/v1";}];
        systemPrompt = "a";
        systemPromptFile = "/b";
      })
      {
        errors = 1;
        warnings = 0;
      }
    ];
    "a key in the store causes a warning" = [
      (alicesMistakes {
        endpoints = [
          {
            base_url = "http://127.0.0.1:1/v1";
            api_key = "secret";
          }
        ];
      })
      {
        errors = 0;
        warnings = 1;
      }
    ];
    "GNOME's shortcuts" = [
      (lib.mapAttrs (_: lib.mapAttrs (_: toString)) alice.dconf.settings)
      (let
        mediaKeys = "org/gnome/settings-daemon/plugins/media-keys";
        program = "${alice.programs.proofread.package}/bin/proofread-desktop";
      in {
        ${mediaKeys}.custom-keybindings = "@as ['/${mediaKeys}/custom-keybindings/proofread-selection/','/${mediaKeys}/custom-keybindings/proofread-field/','/${mediaKeys}/custom-keybindings/proofread-quick/']";
        "${mediaKeys}/custom-keybindings/proofread-selection" = {
          name = "Schreibprüfung: markierter Text";
          binding = "<Super>p";
          command = "${program} --mode selection --settle-ms 200";
        };
        "${mediaKeys}/custom-keybindings/proofread-field" = {
          name = "Schreibprüfung: ganzes Eingabefeld";
          binding = "<Control><Alt>F9";
          command = "${program} --mode field --settle-ms 200";
        };
        "${mediaKeys}/custom-keybindings/proofread-quick" = {
          name = "Schreibprüfung: markierten Text sofort korrigieren";
          binding = "<Super><Alt>p";
          command = "${program} --mode quick --settle-ms 200";
        };
        "org/gnome/mutter/keybindings".switch-monitor = "@as ['XF86Display']";
      })
    ];
    "the quick keybind can be changed" = [
      (map (lib.hasInfix "    Ctrl+Alt+F10 repeat=false ") (quickBinds "Ctrl+Alt+F10"))
      [true]
    ];
    "the quick keybind can be switched off" = [(quickBinds null) []];
    "the daemon runs in the graphical session" = [
      (let
        unit = alice.systemd.user.services.proofread-daemon;
      in {
        inherit (unit.Unit) After PartOf;
        inherit (unit.Service) ExecStart Restart;
        inherit (unit.Install) WantedBy;
      })
      {
        After = ["graphical-session.target"];
        PartOf = ["graphical-session.target"];
        ExecStart = ["${alice.programs.proofread.package}/bin/proofread-daemon"];
        Restart = "on-failure";
        WantedBy = ["graphical-session.target"];
      }
    ];
    "the daemon only runs on request" = [(bob.systemd.user.services ? proofread-daemon) false];
  };

  # What Alice's config.json has to say
  expectedSettings = {
    endpoints = [
      {
        name = "local-proofread";
        base_url = "http://127.0.0.1:18999/v1";
        model = "proofread";
        api_key_file = "/var/lib/proofread-llm/api-key";
        off_file = "/var/lib/proofread-llm.off";
        weights_file = server.environment.LLM_MODEL;
        weights_bytes = 2620370976;
        backend_file = "/run/proofread-llm/backend";
        disable_thinking = true;
        health_timeout_s = 0.5;
        timeout_s = 25;
      }
    ];
    prompt_preset = "custom";
    system_prompt = "Nur Kommas.";
    paste_mode = "clipboard-safe";
    ui_language = "en";
  };
  wrong = lib.filterAttrs (_: pair: lib.head pair != lib.last pair) expectations;
in
  if wrong != {}
  then throw "module checks failed: ${lib.generators.toPretty {} wrong}"
  else
    pkgs.runCommand "proofread-modules-test" {
      nativeBuildInputs = [
        pkgs.hyprland
        pkgs.jq
        pkgs.niri
        pkgs.sway-unwrapped
      ];
      alice = alice.home-files;
      inheriting = cuda.home-manager.users.alice.home-files;
      bob = bob.home-files;
      # Evaluates everything else, without building it.
      systems = map (config: builtins.unsafeDiscardStringContext config.system.build.toplevel.drvPath) [full cuda];
    } ''
      export HOME=$TMPDIR XDG_RUNTIME_DIR=$TMPDIR
      find "$alice/" "$bob/" -name '*proofread*'

      echo "== config.json"
      jq --sort-keys . ${builtins.toFile "expected.json" (builtins.toJSON expectedSettings)} > expected
      jq --sort-keys . "$alice/.config/proofread/config.json" | diff expected -
      # Without NixOS: the server's standard address and the default prompt
      jq --exit-status '
        .prompt_preset == "de-en"
        and .endpoints[0].base_url == "http://127.0.0.1:18475/v1"
        and .endpoints[0].api_key_file == "/var/lib/proofread-llm/api-key"
      ' "$bob/.config/proofread/config.json"

      # The popup and the server's warm-up use the same prompt.
      for config in "$inheriting/.config/proofread/config.json" \
        ${cuda.systemd.services.proofread-llm.environment.PROOFREAD_CONFIG}; do
        jq --exit-status '.prompt_preset == "custom" and .system_prompt == "Only commas."' "$config"
      done

      echo "== daemon"
      test -e "$alice/.config/systemd/user/graphical-session.target.wants/proofread-daemon.service"
      test -x ${alice.programs.proofread.package}/bin/proofread-daemon

      echo "== niri"
      echo 'include "${alice.xdg.configFile."niri/proofread.kdl".source}"' > config.kdl
      niri validate -c config.kdl
      grep -F 'Super+p repeat=false' ${alice.xdg.configFile."niri/proofread.kdl".source}
      grep -F 'Super+Alt+p repeat=false' ${alice.xdg.configFile."niri/proofread.kdl".source}

      echo "== Sway"
      for config in "$alice/.config/sway/config" "$bob/.config/sway/proofread.conf"; do
        grep -F 'bindsym --no-repeat Mod4+p exec' "$config"
        grep -F 'bindsym --no-repeat Mod4+Mod1+p exec' "$config"
        # Without a graphics device, only the checks of the config itself run.
        WLR_BACKENDS=headless WLR_RENDERER=pixman sway --validate --config "$config"
      done

      echo "== Hyprland"
      echo 'source = ${bob.xdg.configFile."hypr/proofread.conf".source}' > hyprland.conf
      cp ${bob.xdg.configFile."hypr/proofread.lua".source} proofread.lua
      echo 'require("proofread")' > hyprland.lua
      for config in hyprland.conf hyprland.lua "$alice/.config/hypr/hyprland.lua"; do
        Hyprland --verify-config --config "$config" | tee result
        grep -q 'config ok' result
      done
      grep -F 'hl.bind("SUPER + p", ' "$alice/.config/hypr/hyprland.lua"
      grep -F 'hl.bind("SUPER + ALT + p", ' "$alice/.config/hypr/hyprland.lua"

      touch "$out"
    ''
