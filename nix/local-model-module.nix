# A plain llama-server with Gemma 4 from the Nix store, so the model is there right after
# the rebuild. Independent of ./nixos-module.nix: other names, and another port.
{
  config,
  lib,
  pkgs,
  ...
}: let
  inherit (lib) mkOption types;
  cfg = config.services.proofread-local-model;
  models = import ./models.nix {inherit (pkgs) fetchurl lib;};
  # llama-server listens here only; nothing in this module can change that.
  host = "127.0.0.1";
in {
  options.services.proofread-local-model = {
    enable = lib.mkEnableOption ''
      a local Gemma 4 for proofread, with the weights in the Nix store. The rebuild
      downloads them. Every program on this machine can use the server, it has no API key;
      `services.proofread-llm` has one'';

    model = mkOption {
      type = types.enum ["e2b" "e4b"];
      default = "e2b";
      description = "Which Gemma 4 to run: `e2b` (2.6 GB) or the larger `e4b` (4.2 GB).";
    };

    port = mkOption {
      type = types.port;
      default = 18478;
      description = "TCP port on ${host}. The server never listens on other addresses.";
    };

    contextSize = mkOption {
      type = types.ints.positive;
      default = 4096;
      description = ''
        Context size in tokens, for the instruction, the text and its correction together.
        More needs more memory.
      '';
    };

    threads = mkOption {
      type = types.nullOr types.ints.positive;
      default = null;
      example = 8;
      description = "Number of CPU threads. By default llama-server decides.";
    };

    package = lib.mkPackageOption pkgs "llama-cpp" {
      example = "pkgs.llama-cpp.override { vulkanSupport = true; }";
      extraDescription = ''
        The default runs on the CPU. For a GPU, override it with `vulkanSupport`,
        `cudaSupport` or `rocmSupport`, and set `hardware.graphics.enable = true`. The
        `llama-server-*` packages of this flake work as well.
      '';
    };
  };

  config = lib.mkIf cfg.enable {
    systemd.services.proofread-local-model = {
      description = "Local Gemma 4 ${lib.toUpper cfg.model} for proofread";
      wantedBy = ["multi-user.target"];
      after = ["network.target"];
      environment = {
        # Compiled shaders and kernels
        XDG_CACHE_HOME = "/var/cache/proofread-local-model";
        CUDA_CACHE_PATH = "/var/cache/proofread-local-model";
      };
      serviceConfig = {
        ExecStart = lib.escapeShellArgs ([
            (lib.getExe' cfg.package "llama-server")
            "--model"
            models.${cfg.model}
            "--alias"
            "proofread"
            "--host"
            host
            "--port"
            cfg.port
            "--ctx-size"
            cfg.contextSize
            "--parallel"
            1
            "--offline"
            "--no-webui"
            "--no-slots"
            "--jinja"
            "--reasoning"
            "off"
            # Otherwise older prompts, so private texts, stay in memory.
            "--cache-ram"
            0
          ]
          ++ lib.optionals (cfg.threads != null) ["--threads" cfg.threads]);
        Restart = "on-failure";
        RestartSec = 5;
        RestartSteps = 4;
        RestartMaxDelaySec = 120;

        DynamicUser = true;
        CacheDirectory = "proofread-local-model";
        CacheDirectoryMode = "0700";
        UMask = "0077";
        # The GPU's device nodes, for packages that can use one, and no others.
        DevicePolicy = "closed";
        DeviceAllow = [
          "char-drm rw"
          "char-nvidia* rw"
          "char-kfd rw"
        ];
        SupplementaryGroups = ["render" "video"];
        # Never reaches the local network or the internet.
        IPAddressDeny = "any";
        IPAddressAllow = ["localhost"];
        CapabilityBoundingSet = "";
        LockPersonality = true;
        NoNewPrivileges = true;
        PrivateTmp = true;
        ProtectClock = true;
        ProtectControlGroups = true;
        ProtectHome = true;
        ProtectHostname = true;
        ProtectKernelLogs = true;
        ProtectKernelModules = true;
        ProtectKernelTunables = true;
        ProtectProc = "invisible";
        ProtectSystem = "strict";
        RestrictAddressFamilies = [
          "AF_INET"
          "AF_INET6"
          "AF_UNIX"
        ];
        RestrictNamespaces = true;
        RestrictRealtime = true;
        RestrictSUIDSGID = true;
        SystemCallArchitectures = "native";
      };
    };
  };
}
