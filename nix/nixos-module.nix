# The local model server: downloads Gemma 4 once, checks it, and keeps
# llama-server running for the popup. Nothing it does leaves this machine.
{
  config,
  lib,
  pkgs,
  ...
}: let
  inherit (lib) mkOption types;
  cfg = config.services.proofread-llm;
  pins = import ./pins.nix;
  model =
    {
      e2b = {
        file = pins.MODEL_FILE;
        url = pins.MODEL_URL;
        bytes = pins.MODEL_BYTES;
        sha256 = pins.MODEL_SHA256;
      };
      e4b = {
        file = pins.MODEL_E4B_FILE;
        url = pins.MODEL_E4B_URL;
        bytes = pins.MODEL_E4B_BYTES;
        sha256 = pins.MODEL_E4B_SHA256;
      };
    }.${
      cfg.model
    };

  # The warm-up reads its instruction from here, and its server from the unit.
  warmUpConfig = (pkgs.formats.json {}).generate "proofread-llm-warm-up.json" (
    {prompt_preset = cfg.promptPreset;}
    // lib.optionalAttrs (cfg.systemPrompt != null) {system_prompt = cfg.systemPrompt;}
  );

  stateDir = "/var/lib/proofread-llm";
  runDir = "/run/proofread-llm";
  keyFile = "${stateDir}/api-key";
  # By hash, so a new model never gets mixed up with an older download.
  modelDir = "models/${model.sha256}";
  modelPath = "${stateDir}/${modelDir}/${model.file}";

  # Set by `proofread-llm-off` and checked by both units, because every boot and
  # rebuild starts them again. `systemctl mask` can't help: NixOS owns
  # /etc/systemd/system. Kept outside the state directory, so root never writes
  # where the service user could plant a symlink.
  offFlag = "/var/lib/proofread-llm.off";
  unlessSwitchedOff = "!${offFlag}";

  serve = pkgs.writeShellApplication {
    name = "proofread-llm-serve";
    runtimeInputs = [
      pkgs.coreutils
      pkgs.findutils
      pkgs.gnugrep
      pkgs.systemd
    ];
    text = builtins.readFile ../scripts/llm-serve.sh;
  };

  control = pkgs.writeShellApplication {
    name = "proofread-llm-control";
    runtimeInputs = [
      pkgs.coreutils
      pkgs.systemd
    ];
    runtimeEnv = {
      LLM_UNITS = "proofread-llm.service proofread-llm-fetch.service";
      LLM_SYSTEMCTL = "systemctl";
      LLM_JOURNALCTL = "journalctl -u proofread-llm -b";
      LLM_OFF_FILE = offFlag;
      LLM_MODEL = modelPath;
      LLM_MODEL_BYTES = model.bytes;
      LLM_RUN_DIR = runDir;
    };
    text = builtins.readFile ../scripts/llm-control.sh;
  };

  # Switching needs root, looking doesn't. The sudo wrapper comes from the PATH.
  commands = pkgs.runCommand "proofread-llm-commands" {} ''
    mkdir -p "$out/bin"
    for action in on off status; do
      {
        echo '#!${pkgs.runtimeShell}'
        if [ "$action" != status ]; then
          echo '[ "$EUID" = 0 ] || exec sudo ${lib.getExe control}' "$action"
        fi
        echo 'exec ${lib.getExe control}' "$action"
      } > "$out/bin/proofread-llm-$action"
    done
    chmod +x "$out"/bin/*
  '';

  commonHardening = {
    User = "proofread-llm";
    Group = "proofread-llm";
    StateDirectory = "proofread-llm";
    StateDirectoryMode = "0750";
    WorkingDirectory = stateDir;
    UMask = "0077";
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

  # The GPU's own device nodes, whatever the vendor, and no others. The files in
  # /dev/dri also need the groups below, and /run/opengl-driver has the driver.
  gpuDevices = {
    vulkan = [
      "char-drm rw"
      "char-nvidia* rw"
    ];
    cuda = ["char-nvidia* rw"];
  };
in {
  options.services.proofread-llm = {
    enable = lib.mkEnableOption "the local model server for proofread";

    backend = mkOption {
      type = types.enum [
        "vulkan"
        "cuda"
        "cpu"
      ];
      default = "cpu";
      description = ''
        What the model runs on: `vulkan` for AMD, Intel and NVIDIA graphics, `cuda` for
        NVIDIA only, or `cpu`, which works everywhere and leaves the graphics memory
        free. If Vulkan doesn't work, the server uses the CPU by itself.
      '';
    };

    model = mkOption {
      type = types.enum [
        "e2b"
        "e4b"
      ];
      default = "e2b";
      description = ''
        Which Gemma 4 to run: `e2b` (2.6 GB), or `e4b` (4.2 GB), which is larger and
        needs more memory. A model that isn't there yet is downloaded after the rebuild.
      '';
    };

    allowedUsers = mkOption {
      type = types.listOf types.str;
      default = [];
      example = ["alice"];
      description = ''
        Users who may use the server. They join the group `proofread-llm`, which can
        read the API key. This takes effect at their next login.
      '';
    };

    package = mkOption {
      type = types.package;
      default = pkgs.callPackage ./llama-server.nix {inherit (cfg) backend;};
      defaultText = lib.literalMD "the official llama.cpp release for `backend`";
      example = lib.literalExpression "pkgs.llama-cpp.override { vulkanSupport = true; }";
      description = ''
        The llama.cpp build to use, for example one that is on the system already. It
        needs `bin/llama-server` with support for `backend` and Gemma 4.
      '';
    };

    clientPackage = mkOption {
      type = types.package;
      default = pkgs.callPackage ./package.nix {};
      defaultText = lib.literalMD "the `proofread` package of this flake";
      description = "The `proofread` package that warms the server up after each start.";
    };

    port = mkOption {
      type = types.port;
      default = 18475;
      description = "TCP port on 127.0.0.1. The server never listens on other addresses.";
    };

    threads = mkOption {
      type = types.nullOr types.ints.positive;
      default = null;
      example = 8;
      description = "Number of CPU threads. By default llama-server picks one per physical core.";
    };

    contextSize = mkOption {
      type = types.ints.positive;
      default = 4096;
      description = ''
        Context size in tokens, for the instruction, the text and its correction
        together. More needs more memory. On a GPU, each of the `parallel` requests
        gets this much.
      '';
    };

    parallel = mkOption {
      type = types.nullOr types.ints.positive;
      default = null;
      example = 1;
      description = ''
        How many requests a GPU works on at the same time, by default 4. Each one needs
        memory for its context. The CPU always does one after the other.
      '';
    };

    specNgramN = mkOption {
      type = types.nullOr types.ints.positive;
      default = null;
      example = 3;
      description = ''
        Speculative decoding: how many tokens must repeat before the server guesses from
        your text how the correction goes on. By default 1.
      '';
    };

    specNgramM = mkOption {
      type = types.nullOr types.ints.positive;
      default = null;
      example = 16;
      description = ''
        Speculative decoding: how many tokens the server guesses at once, by default 3 on
        the CPU and 8 on a GPU.
      '';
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
        if cfg.systemPrompt != null
        then "custom"
        else "de-en";
      defaultText = lib.literalMD ''`"custom"` with your own prompt, otherwise `"de-en"`'';
      description = ''
        The instruction that the server reads at start, so that the first correction is as
        fast as the next ones. The Home Manager module uses the same one by default. If a
        user has another one, their first correction after a start takes a little longer.
      '';
    };

    systemPrompt = mkOption {
      type = types.nullOr types.lines;
      default = null;
      description = "Your own instruction for the model, in place of a preset.";
    };

    autoStart = mkOption {
      type = types.bool;
      default = true;
      description = "Whether to start the server at boot.";
    };

    vulkanWaitSeconds = mkOption {
      type = types.ints.unsigned;
      default = 20;
      description = "How long to wait for a Vulkan device at start before using the CPU.";
    };

    healthyAfterSeconds = mkOption {
      type = types.ints.positive;
      default = 600;
      internal = true;
      description = "After this many seconds without a failure, systemd forgets earlier restarts.";
    };

    clientEndpoint = mkOption {
      type = types.attrsOf types.anything;
      internal = true;
      readOnly = true;
      default = {
        name = "local-proofread";
        base_url = "http://127.0.0.1:${toString cfg.port}/v1";
        model = "proofread";
        api_key_file = keyFile;
        timeout_s = 25;
        health_timeout_s = 0.5;
        disable_thinking = true;
        # These let the popup explain why the server doesn't answer. There is no
        # `ready_file`: it would hide the better explanations.
        off_file = offFlag;
        weights_file = modelPath;
        weights_bytes = lib.toInt model.bytes;
        backend_file = "${runDir}/backend";
      };
      description = "The entry for `endpoints` in proofread's config.json.";
    };
  };

  config = lib.mkIf cfg.enable {
    assertions = [
      {
        assertion = cfg.backend == "cpu" || config.hardware.graphics.enable;
        message = ''services.proofread-llm.backend = "${cfg.backend}" needs hardware.graphics.enable = true for the graphics driver.'';
      }
      {
        assertion = (cfg.promptPreset == "custom") == (cfg.systemPrompt != null);
        message = ''services.proofread-llm: set systemPrompt together with promptPreset = "custom", or without promptPreset.'';
      }
    ];

    users.groups.proofread-llm.members = cfg.allowedUsers;
    users.users.proofread-llm = {
      isSystemUser = true;
      group = "proofread-llm";
      extraGroups = lib.optionals (cfg.backend != "cpu") [
        "render"
        "video"
      ];
    };

    # Downloads in the background, so neither a rebuild nor the boot waits for
    # gigabytes, and tries again until there is a connection. Always creates the key
    # before the checked model appears under its final name.
    systemd.services.proofread-llm-fetch = {
      description = "Download and check the proofreading model";
      wantedBy = lib.optionals cfg.autoStart ["multi-user.target"];
      after = ["network-online.target"];
      wants = ["network-online.target"];
      unitConfig.ConditionPathExists = unlessSwitchedOff;
      # Starts the server right after the first download. Not a path unit with
      # PathExists: that restarts the server at once whenever it stops, so it
      # undoes `proofread-llm-off` and turns a crash into a start-limit failure.
      onSuccess = ["proofread-llm.service"];
      path = [
        pkgs.coreutils
        pkgs.curl
        pkgs.openssl
      ];
      script = ''
        if [ ! -s api-key ]; then
          openssl rand -hex 32 > api-key.tmp
          mv api-key.tmp api-key
        fi
        chmod 0640 api-key

        model=${lib.escapeShellArg "${modelDir}/${model.file}"}
        if [ ! -f "$model" ]; then
          mkdir -p ${modelDir}
          chmod 0750 models ${modelDir} # lets the popup show the download progress
          if [ ! -f "$model.part" ] || [ "$(stat -c %s "$model.part")" -lt ${model.bytes} ]; then
            echo "Downloading ${model.file} (${model.bytes} bytes)"
            curl --proto '=https' --proto-redir '=https' \
              --fail --location --silent --show-error --retry 3 \
              --connect-timeout 30 --speed-limit 1024 --speed-time 60 \
              --continue-at - --output "$model.part" ${lib.escapeShellArg model.url}
          fi
          if ! printf '%s  %s\n' ${model.sha256} "$model.part" | sha256sum --check; then
            rm -f "$model.part"
            exit 1
          fi
          mv "$model.part" "$model"
        fi
      '';
      serviceConfig =
        commonHardening
        // {
          Type = "simple";
          Restart = "on-failure";
          RestartSec = 60;
          PrivateDevices = true;
        };
    };

    systemd.services.proofread-llm = {
      description = "Local proofreading server (${cfg.backend})";
      # At boot, even offline. Skipped until the model is there.
      wantedBy = lib.optionals cfg.autoStart ["multi-user.target"];
      unitConfig.ConditionPathExists = [
        modelPath
        keyFile
        unlessSwitchedOff
      ];
      environment = {
        LLM_SERVER = lib.getExe' cfg.package "llama-server";
        LLM_CLIENT = lib.getExe' cfg.clientPackage "proofread";
        LLM_MODEL = modelPath;
        LLM_KEY_FILE = keyFile;
        LLM_RUN_DIR = runDir;
        LLM_OFF_FILE = offFlag;
        PROOFREAD_CONFIG = warmUpConfig;
        LLM_BACKEND = cfg.backend;
        LLM_PORT = toString cfg.port;
        LLM_CONTEXT = toString cfg.contextSize;
        LLM_THREADS = lib.mkIf (cfg.threads != null) (toString cfg.threads);
        PROOFREAD_PARALLEL = lib.mkIf (cfg.parallel != null) (toString cfg.parallel);
        PROOFREAD_SPEC_NGRAM_N = lib.mkIf (cfg.specNgramN != null) (toString cfg.specNgramN);
        PROOFREAD_SPEC_NGRAM_M = lib.mkIf (cfg.specNgramM != null) (toString cfg.specNgramM);
        LLM_VULKAN_WAIT_SECONDS = toString cfg.vulkanWaitSeconds;
        LLM_HEALTHY_AFTER_SECONDS = toString cfg.healthyAfterSeconds;
        # Compiled shaders and kernels
        XDG_CACHE_HOME = "/var/cache/proofread-llm";
        CUDA_CACHE_PATH = "/var/cache/proofread-llm";
      };
      serviceConfig =
        commonHardening
        // {
          Type = "exec";
          CacheDirectory = "proofread-llm";
          CacheDirectoryMode = "0700";
          TimeoutStartSec = "infinity";
          TimeoutStopSec = 10;
          # Kept over restarts for the failure count, removed when it stops.
          RuntimeDirectory = "proofread-llm";
          RuntimeDirectoryMode = "0750";
          RuntimeDirectoryPreserve = "restart";
          Restart = "on-failure";
          # Slow down to every 2 minutes, so a broken setup doesn't drain the battery.
          RestartSec = 5;
          RestartSteps = 4;
          RestartMaxDelaySec = 120;
          # For the one message that llm-serve.sh sends from beside the main process.
          NotifyAccess = "all";
          PrivateDevices = cfg.backend == "cpu";
          DevicePolicy = "closed";
          DeviceAllow = gpuDevices.${cfg.backend} or [];
          # Never reaches the local network or the internet.
          IPAddressDeny = "any";
          IPAddressAllow = ["localhost"];
          ExecStart = lib.getExe serve;
          ExecStopPost = "${lib.getExe serve} stopped";
        };
    };

    environment.systemPackages = [commands];
  };
}
