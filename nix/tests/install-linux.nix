# scripts/install-linux.sh as a normal user, with a stub in place of llama.cpp and a
# small file in place of the model. A fake os-release stands for the distribution,
# whose packages aren't part of this test.
{pkgs}: let
  user = "alice";
  proofread = pkgs.callPackage ../package.nix {};

  files = pkgs.runCommand "install-linux-files" {} ''
    mkdir -p "$out" llama-test
    {
      echo '#!${pkgs.python3.interpreter}'
      cat ${./stub-server.py}
    } > llama-test/llama-server
    chmod +x llama-test/llama-server
    tar -czf "$out/llama.tar.gz" llama-test
    echo "not a real model" > "$out/model.gguf"

    sum() { sha256sum "$out/$1" | cut -d ' ' -f 1; }
    pins() { # SHA256 of the model
      echo "MODEL_FILE=model.gguf"
      echo "MODEL_URL=http://127.0.0.1:8000/model.gguf"
      echo "MODEL_BYTES=$(stat -c %s "$out/model.gguf")"
      echo "MODEL_SHA256=$1"
      echo "LLAMA_VERSION=$2"
      echo "LLAMA_URL=http://127.0.0.1:8000"
      for backend in CPU VULKAN; do
        echo "LLAMA_X86_64_$backend=llama.tar.gz"
        echo "LLAMA_X86_64_''${backend}_SHA256=$(sum llama.tar.gz)"
        echo "LLAMA_AARCH64_$backend=llama.tar.gz"
        echo "LLAMA_AARCH64_''${backend}_SHA256=$(sum llama.tar.gz)"
      done
    }
    pins "$(sum model.gguf)" test > "$out/pins.env"
    pins "$(sum model.gguf)" test2 > "$out/pins-update.env"
    pins "$(sum llama.tar.gz)" test > "$out/pins-wrong.env"
    echo 'ID=debian' > "$out/os-release"
  '';
  # What the script needs from a checkout of the repository
  repository = pkgs.lib.fileset.toSource {
    root = ../../.;
    fileset = pkgs.lib.fileset.unions [../../scripts ../../pyproject.toml];
  };
in
  pkgs.testers.runNixOSTest {
    name = "proofread-install-linux";
    nodes.machine = {
      users.users.${user} = {
        isNormalUser = true;
        uid = 1000;
        linger = true; # starts the user's systemd without a login
      };
      environment.systemPackages = [proofread pkgs.curl pkgs.python3];
      systemd.services.files = {
        wantedBy = ["multi-user.target"];
        serviceConfig = {
          DynamicUser = true;
          WorkingDirectory = files;
          ExecStart = "${pkgs.python3}/bin/python3 -m http.server --bind 127.0.0.1 8000";
        };
      };
      virtualisation = {
        memorySize = 1024;
        diskSize = 4096; # the script wants room for the model
      };
    };
    testScript = ''
      import json
      import shlex

      HOME = "/home/${user}"
      STATE = f"{HOME}/.local/state/proofread-llm"
      DATA = f"{HOME}/.local/share/proofread-llm"
      CONFIG = f"{HOME}/.config/proofread/config.json"


      def as_user(command):
          environment = "XDG_RUNTIME_DIR=/run/user/1000 PATH=$HOME/.local/bin:$PATH"
          return f"su - ${user} -c {shlex.quote(f'export {environment}; {command}')} 2>&1"


      def install(*options, pins="pins.env", protocols="=http"):
          environment = f"PROOFREAD_PINS=${files}/{pins} PROOFREAD_OS_RELEASE=${files}/os-release"
          environment += f" PROOFREAD_TEST_PROTOCOLS={protocols}"
          arguments = " ".join(("--no-deps --no-app --no-keybinds", *options))
          return as_user(f"{environment} ${repository}/scripts/install-linux.sh {arguments} < /dev/null")


      def everything():
          """All files of the user and their contents, apart from what the running server writes."""
          return machine.succeed(
              f"cd {HOME} && find . -type f ! -path '*/proofread-llm/ready' ! -path '*/.cache/*' -exec sha256sum {{}} + | sort -k 2"
          )


      machine.wait_for_unit("multi-user.target")
      machine.wait_for_unit("user@1000.service")
      machine.wait_for_open_port(8000)

      with subtest("it refuses NixOS, root and unclear orders"):
          t.assertIn("docs/nixos.md", machine.fail(as_user("${repository}/scripts/install-linux.sh --yes")))
          t.assertIn("not as root", machine.fail("${repository}/scripts/install-linux.sh --yes 2>&1"))
          t.assertIn("--backend must be one of", machine.fail(install("--backend", "lama")))
          t.assertIn("Choose the model server with --backend", machine.fail(install()))

      with subtest("a dry run changes nothing"):
          before = everything()
          output = machine.succeed(install("--dry-run"))
          t.assertIn("would run: curl", output)
          t.assertIn("would write", output)
          t.assertEqual(everything(), before)

      with subtest("downloads need HTTPS, unless a test says otherwise"):
          output = machine.fail(install("--backend llama --gpu cpu", protocols=""))
          t.assertIn("disabled", output)
          machine.fail(f"find {HOME} -name '*.tar.gz*' | grep .")

      with subtest("a download with the wrong checksum is thrown away"):
          output = machine.fail(install("--backend llama --gpu cpu", pins="pins-wrong.env"))
          t.assertIn("wrong checksum", output)
          machine.fail(f"find {HOME} -name 'model.gguf*' | grep .")
          machine.fail(f"ls {HOME}/.config/systemd/user/proofread-llm.service")

      with subtest("it installs a server that only answers with the key"):
          print(machine.succeed(install("--backend llama --gpu cpu")))
          t.assertEqual(machine.succeed(f"cat {STATE}/backend").strip(), "cpu")
          t.assertIn("[OK]", machine.succeed(as_user("proofread --check-health")))
          t.assertIn("Hallo", machine.succeed(as_user("echo hallo | proofread")))
          body = '{"messages": [{"role": "user", "content": "hallo"}]}'
          ask = f"curl -s -o /dev/null -w '%{{http_code}}' -d '{body}' http://127.0.0.1:18475/v1/chat/completions"
          t.assertEqual(machine.succeed(ask), "401")
          t.assertEqual(machine.succeed("ss -Hltn sport = :18475 | awk '{print $4}'").split(), ["127.0.0.1:18475"])

      with subtest("only the user can read the key and the state"):
          t.assertEqual(machine.succeed(f"stat -c '%a %U' {STATE}/api-key").strip(), "600 ${user}")
          t.assertEqual(machine.succeed(f"stat -c %a {STATE}").strip(), "700")
          key = machine.succeed(f"cat {STATE}/api-key").strip()
          t.assertRegex(key, "^[0-9a-f]{64}$")
          t.assertNotIn(key, machine.succeed("ps axww -o args"))

      with subtest("the service is sandboxed as far as systemd allows it for users"):
          def show(name):
              return machine.succeed(as_user(f"systemctl --user show -P {name} proofread-llm")).strip()


          t.assertEqual(show("NoNewPrivileges"), "yes")
          t.assertEqual(show("ProtectSystem"), "strict")
          t.assertEqual(show("ProtectHome"), "read-only")

      with subtest("running it again changes nothing, and keeps the user's own settings"):
          config = json.loads(machine.succeed(f"cat {CONFIG}"))
          config["paste_mode"] = "clipboard-safe"
          config["endpoints"].append({"name": "mine", "base_url": "http://127.0.0.1:1/v1"})
          machine.succeed(as_user(f"echo {shlex.quote(json.dumps(config))} > {CONFIG}"))
          machine.succeed(install("--backend llama --gpu cpu"))
          t.assertEqual(json.loads(machine.succeed(f"cat {CONFIG}")), config)
          before = everything()
          t.assertNotIn("wrote", machine.succeed(install("--backend llama --gpu cpu")))
          t.assertEqual(everything(), before)

      with subtest("a config that can't be read stays as it is"):
          machine.succeed(as_user(f"cp {CONFIG} saved && echo oops > {CONFIG}"))
          t.assertIn("stays as it is", machine.fail(install("--backend llama --gpu cpu")))
          t.assertEqual(machine.succeed(f"cat {CONFIG}"), "oops\n")
          machine.succeed(as_user(f"mv saved {CONFIG}"))

      with subtest("API keys in the config stay private, and so do those in its backup"):
          def modes():
              return machine.succeed(f"stat -c %a {CONFIG} {CONFIG}.bak").split()


          own = {"endpoints": [{"name": "mine", "base_url": "http://127.0.0.1:1/v1", "api_key": "my-secret"}]}
          machine.succeed(
              as_user(f"mv {CONFIG} saved && echo {shlex.quote(json.dumps(own))} > {CONFIG} && chmod 600 {CONFIG}"),
              as_user(f"echo old > {CONFIG}.bak && chmod 644 {CONFIG}.bak"),
          )
          machine.succeed(install("--backend llama --gpu cpu"))
          t.assertEqual(modes(), ["600", "600"])
          for file in (CONFIG, f"{CONFIG}.bak"):
              machine.succeed(f"grep my-secret {file}")
          machine.fail(f"ls {CONFIG}*.new")
          # Also when there is nothing to change
          machine.succeed(f"chmod 644 {CONFIG} {CONFIG}.bak")
          t.assertIn("up to date", machine.succeed(install("--backend llama --gpu cpu")))
          t.assertEqual(modes(), ["600", "600"])
          # A stricter mode stays.
          machine.succeed(as_user(f"echo {shlex.quote(json.dumps(own))} > {CONFIG} && chmod 400 {CONFIG}"))
          machine.succeed(install("--backend llama --gpu cpu"))
          t.assertEqual(modes(), ["400", "600"])
          machine.succeed(as_user(f"mv -f saved {CONFIG}"))

      with subtest("off stays off, also when the script runs again"):
          machine.succeed(as_user("proofread-llm-off"))
          machine.succeed(as_user("systemctl --user start proofread-llm"))
          machine.fail(as_user("systemctl --user is-active proofread-llm"))
          t.assertIn("ausgeschaltet", machine.fail(as_user("proofread --check-health")))
          t.assertIn("stays off", machine.succeed(install("--backend llama --gpu cpu")))
          machine.fail(as_user("systemctl --user is-active proofread-llm"))
          t.assertIn("Switched off", machine.succeed(as_user("proofread-llm-status")))
          machine.fail(f"ls {STATE}/backend")
          machine.succeed(as_user("proofread-llm-on"))
          machine.wait_for_file(f"{STATE}/ready", timeout=30)

      with subtest("an update replaces the old version"):
          machine.succeed(install("--backend llama --gpu vulkan", pins="pins-update.env"))
          t.assertEqual(machine.succeed(f"ls -d {DATA}/llama.cpp-*").split(), [f"{DATA}/llama.cpp-test2-vulkan"])
          t.assertEqual(machine.succeed(f"cat {STATE}/backend").strip(), "vulkan")

      with subtest("without a Vulkan driver the user learns what to install"):
          machine.succeed(as_user(f"touch {STATE}/no-vulkan"))
          output = machine.succeed(install("--backend llama --gpu vulkan", pins="pins-update.env"))
          t.assertIn("running on: cpu-fallback", output)
          t.assertIn("vulkan-radeon", output)
          machine.succeed(as_user(f"rm {STATE}/no-vulkan"))
          t.assertNotIn("vulkan-radeon", machine.succeed(install("--backend llama --gpu vulkan", pins="pins-update.env")))

      with subtest("repeated Vulkan crashes fall back to the CPU"):
          machine.succeed(as_user(f"touch {STATE}/vulkan-crash"))
          machine.succeed(as_user("systemctl --user kill --signal=SEGV proofread-llm"))
          machine.wait_until_succeeds(f"grep -qx cpu-fallback {STATE}/backend", timeout=60)
          machine.wait_for_open_port(18475)
          t.assertIn("CPU statt", machine.succeed(as_user("proofread --check-health")))
    '';
  }
