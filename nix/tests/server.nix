# The server's units in a real systemd, without any model:
# - `server` runs a stub instead of llama-server and checks who can reach it, that off
#   stays off, that Vulkan failures fall back to the CPU, and what the popup is told.
# - `vulkan` runs the real llama-server in the same sandbox with Mesa's software driver
#   and a dummy file, so the loader, the driver path and the options are real.
{pkgs}: let
  user = "alice";
  stateDir = "/var/lib/proofread-llm";
  stub = pkgs.writeScriptBin "llama-server" ''
    #!${pkgs.python3.interpreter}
    ${builtins.readFile ./stub-server.py}
  '';
  # Takes the server's port and tells how much it is sent.
  squatter = pkgs.writers.writePython3 "squatter" {} ''
    import socket

    listener = socket.create_server(("127.0.0.1", 18475))
    while True:
        connection = listener.accept()[0]
        connection.settimeout(5)
        try:
            print("received", len(connection.recv(65536)), "bytes", flush=True)
            connection.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n")
        except OSError:
            pass
        connection.close()
  '';

  common = {config, ...}: {
    imports = [../nixos-module.nix];
    users.users = {
      ${user}.isNormalUser = true;
      # Isn't in allowedUsers.
      mallory.isNormalUser = true;
    };
    hardware.graphics.enable = true;
    services.proofread-llm = {
      enable = true;
      backend = "vulkan";
      allowedUsers = [user];
      promptPreset = "en";
      threads = 1;
      vulkanWaitSeconds = 3;
      healthyAfterSeconds = 10;
    };
    # Reachability must depend on the server and its unit, not on this firewall.
    networking.firewall.enable = false;
    # Shows that the two machines do reach each other.
    systemd.services.open-port = {
      wantedBy = ["multi-user.target"];
      serviceConfig = {
        DynamicUser = true;
        WorkingDirectory = "/var/empty";
        ExecStart = "${pkgs.python3}/bin/python3 -m http.server 18999";
      };
    };
    # A virtio GPU has a render node, like a real one.
    virtualisation = {
      memorySize = 1536;
      qemu.options = ["-vga none" "-device virtio-gpu-pci"];
    };
    environment = {
      systemPackages = [config.services.proofread-llm.clientPackage pkgs.curl];
      # What the Home Manager module writes.
      etc."proofread.json".text = builtins.toJSON {
        endpoints = [config.services.proofread-llm.clientEndpoint];
        prompt_preset = config.services.proofread-llm.promptPreset;
      };
    };
  };
in
  pkgs.testers.runNixOSTest {
    name = "proofread-llm";
    nodes = {
      server = {
        imports = [common];
        services.proofread-llm.package = stub;
      };
      vulkan = {
        imports = [common];
        # Software drivers are only used when they are asked for by number.
        systemd.services.proofread-llm.environment.GGML_VK_VISIBLE_DEVICES = "0";
      };
    };
    testScript = {nodes, ...}: let
      endpoint = nodes.server.services.proofread-llm.clientEndpoint;
    in ''
      import json

      WEIGHTS = "${endpoint.weights_file}"
      RUN = "/run/proofread-llm"
      UNITS = "proofread-llm.service proofread-llm-fetch.service"


      def seed_weights(machine):
          """A dummy file instead of the model; the fetch unit only checks that it exists."""
          machine.succeed(
              f"su -s /bin/sh proofread-llm -c 'mkdir -p $(dirname {WEIGHTS}) && echo dummy > {WEIGHTS}'",
          )


      def health(user="${user}"):
          return server.execute(f"su - {user} -c 'proofread --config /etc/proofread.json --check-health'")[1]


      def wait_for_backend(name):
          server.wait_until_succeeds(f"grep -qx {name} {RUN}/backend", timeout=60)
          server.wait_for_open_port(18475)


      def stays_off():
          server.succeed("sleep 4")
          server.fail("systemctl is-active proofread-llm.service")
          server.fail("pgrep -f bin/llama-server")
          server.fail(f"ls {RUN}")


      start_all()

      with subtest("a missing or partly downloaded model is explained to the user"):
          server.wait_for_unit("multi-user.target")
          server.wait_for_file("${stateDir}/api-key")
          # The download can't work here, and must leave nothing that looks like a model.
          server.wait_until_succeeds("journalctl -u proofread-llm-fetch | grep 'Could not resolve host'", timeout=60)
          t.assertIn("noch nicht heruntergeladen", health())
          server.succeed(f"truncate -s $((${toString endpoint.weights_bytes} / 4)) {WEIGHTS}.part")
          t.assertIn("heruntergeladen (25 %)", health())
          t.assertIn("Downloading the model: 25 %", server.succeed("proofread-llm-status"))

      with subtest("a download with the wrong checksum is thrown away"):
          server.succeed(f"truncate -s ${toString endpoint.weights_bytes} {WEIGHTS}.part")
          server.succeed("systemctl restart proofread-llm-fetch.service")
          server.wait_until_succeeds("journalctl -u proofread-llm-fetch | grep 'computed checksum did NOT match'", timeout=120)
          server.wait_until_fails(f"ls {WEIGHTS}.part", timeout=30)
          server.fail(f"ls {WEIGHTS}")

      with subtest("the server starts by itself after the download, with the GPU, and is warmed up"):
          server.fail("systemctl is-active proofread-llm.service")
          seed_weights(server)
          server.succeed("systemctl restart proofread-llm-fetch.service")  # what its retry does
          wait_for_backend("vulkan")
          server.succeed("journalctl -u proofread-llm | grep 'stub opened the render node'")
          server.wait_for_file(f"{RUN}/ready", timeout=30)
          t.assertIn("[OK]", health())
          t.assertIn("Hallo", server.succeed("echo hallo | su - ${user} -c 'proofread --config /etc/proofread.json'"))
          # The warm-up put the instruction into the cache that the user's request needs.
          requests = server.succeed("journalctl -o cat -u proofread-llm | grep 'stub request:'").splitlines()
          warm_up, request = [json.loads(line.split(":", 1)[1]) for line in requests]
          t.assertTrue(warm_up["cache_prompt"])
          t.assertEqual(warm_up["messages"][0]["role"], "system")
          t.assertEqual(warm_up["messages"][0], request["messages"][0])

      with subtest("the GPU's device nodes are the only ones the server gets"):
          join = "echo $$ > /sys/fs/cgroup/system.slice/proofread-llm.service/cgroup.procs"
          server.succeed(f"sh -c '{join} && exec 3<>/dev/dri/renderD128'")
          server.succeed("sh -c 'exec 3</dev/vda'")
          server.fail(f"sh -c '{join} && exec 3</dev/vda'")

      with subtest("nobody gets an answer without the key"):
          def ask(*headers):
              options = " ".join(f"-H '{header}'" for header in headers)
              body = '{"messages": [{"role": "user", "content": "hallo"}]}'
              url = "http://127.0.0.1:18475/v1/chat/completions"
              return server.succeed(f"curl -s -o /dev/null -w '%{{http_code}}' {options} -d '{body}' {url}")


          key = server.succeed("cat ${stateDir}/api-key").strip()
          t.assertEqual(ask(), "401")
          t.assertEqual(ask("Authorization: Bearer wrong"), "401")
          t.assertEqual(ask(f"Authorization: Bearer {key}"), "200")

      with subtest("only allowed users can read the key"):
          t.assertRegex(key, "^[0-9a-f]{64}$")
          t.assertEqual(
              server.succeed("stat -c '%a %U:%G' ${stateDir}/api-key").strip(), "640 proofread-llm:proofread-llm"
          )
          server.succeed("su - ${user} -c 'cat ${stateDir}/api-key'")
          server.fail("su - mallory -c 'cat ${stateDir}/api-key'")
          t.assertNotIn("[OK]", health("mallory"))
          t.assertNotIn(key, server.succeed("ps axww -o args; systemctl show proofread-llm.service"))

      with subtest("the server listens on loopback only, and other machines can't reach it"):
          listening = server.succeed("ss -Hltn sport = :18475 | awk '{print $4}'").split()
          t.assertEqual(listening, ["127.0.0.1:18475"])
          vulkan.wait_for_open_port(18999)
          server.wait_for_open_port(18999)
          vulkan.succeed("curl -s --max-time 5 http://server:18999/")
          vulkan.fail("curl -s --max-time 5 http://server:18475/health")

      with subtest("the server's processes can't reach other machines"):
          def networks(name):
              return sorted(server.succeed(f"systemctl show -P {name} proofread-llm.service").split())


          t.assertEqual(networks("IPAddressDeny"), ["0.0.0.0/0", "::/0"])
          t.assertEqual(networks("IPAddressAllow"), ["127.0.0.0/8", "::1/128"])
          # The same from inside: a shell in the unit's control group.
          server.succeed("curl -s --max-time 5 http://vulkan:18999/")
          server.succeed(f"sh -c '{join} && curl -s --max-time 5 http://127.0.0.1:18475/health'")
          server.fail(f"sh -c '{join} && curl -s --max-time 5 http://vulkan:18999/'")

      with subtest("off stays off: by itself, when a rebuild starts the units, and after a reboot"):
          server.succeed("proofread-llm-off")
          stays_off()
          server.succeed(f"systemctl start {UNITS}")
          stays_off()
          t.assertIn("ausgeschaltet", health())
          t.assertIn("Switched off", server.succeed("su - ${user} -c proofread-llm-status"))
          server.shutdown()
          server.start()
          server.wait_for_unit("multi-user.target")
          stays_off()

      with subtest("on brings it back, and it then starts at boot"):
          server.fail("su - ${user} -c 'proofread-llm-on < /dev/null'")  # only for administrators
          server.succeed("proofread-llm-on")
          wait_for_backend("vulkan")
          t.assertIn("[OK]", health())
          server.shutdown()
          server.start()
          wait_for_backend("vulkan")
          # The fetch unit runs once the network is up and starts the server too.
          # After that, nothing cuts the waits between restarts short any more.
          server.wait_until_succeeds("journalctl -b -u proofread-llm-fetch | grep 'Triggering OnSuccess'", timeout=60)

      with subtest("another user who takes the port first gets neither the key nor a text"):
          server.succeed("systemctl stop proofread-llm.service", "touch ${stateDir}/wait-for-port")
          server.succeed("systemd-run --unit=squatter --uid=mallory ${squatter}")
          server.wait_for_open_port(18475)
          server.succeed("systemctl start proofread-llm.service")
          server.wait_until_succeeds("journalctl -b -u proofread-llm | grep 'gehört einem anderen Benutzer'", timeout=60)
          server.fail("echo geheim | su - ${user} -c 'proofread --config /etc/proofread.json'")
          received = server.succeed("journalctl -b -o cat -u squatter | grep received").splitlines()
          t.assertGreaterEqual(len(received), 3)  # this test, the warm-up and the user did connect
          t.assertEqual(set(received), {"received 0 bytes"})
          server.succeed("systemctl stop squatter.service", "rm ${stateDir}/wait-for-port")

      with subtest("after the restart reset, systemd ignores the service's messages until its next start"):
          def show(name):
              return server.succeed(f"systemctl show -P {name} proofread-llm.service").strip()


          def send_from_inside(message):
              """As any process of the unit could, from its control group and as its user."""
              notify = f"NOTIFY_SOCKET=/run/systemd/notify systemd-notify {message}"
              server.succeed(f"sh -c '{join} && setpriv --reuid=proofread-llm --clear-groups sh -c \"{notify}; true\"'")


          server.succeed("systemctl restart proofread-llm.service")
          wait_for_backend("vulkan")
          # Shows that these messages do arrive while the channel is open.
          t.assertEqual(show("NotifyAccess"), "all")
          send_from_inside("STATUS=before")
          t.assertEqual(show("StatusText"), "before")

          server.wait_until_succeeds("systemctl show -P NotifyAccess proofread-llm.service | grep -qx none", timeout=60)
          resets = "journalctl -b -o cat -u proofread-llm | grep -c 'Got RESTART_RESET=1'"
          count = server.succeed(resets)
          send_from_inside("STATUS=after")
          send_from_inside("RESTART_RESET=1")
          send_from_inside("NOTIFYACCESS=all")
          t.assertEqual(show("StatusText"), "before")
          t.assertEqual(server.succeed(resets), count)
          t.assertEqual(show("NotifyAccess"), "none")

      with subtest("the channel is closed as well when the warm-up fails"):
          server.succeed("touch ${stateDir}/no-answers", "systemctl restart proofread-llm.service")
          wait_for_backend("vulkan")
          server.wait_until_succeeds("systemctl show -P NotifyAccess proofread-llm.service | grep -qx none", timeout=60)
          server.succeed("systemctl is-active proofread-llm.service")
          server.fail(f"ls {RUN}/ready")
          t.assertEqual(server.succeed(resets), count)  # it wasn't healthy
          server.succeed("rm ${stateDir}/no-answers", "systemctl restart proofread-llm.service")
          # The next subtest starts with a closed channel again.
          server.wait_until_succeeds("systemctl show -P NotifyAccess proofread-llm.service | grep -qx none", timeout=60)
          server.succeed(f"ls {RUN}/ready")

      with subtest("repeated Vulkan crashes fall back to the CPU"):
          server.succeed("touch ${stateDir}/vulkan-crash")
          server.succeed("systemctl kill --signal=SEGV proofread-llm.service")
          wait_for_backend("cpu-fallback")
          # Restarts keep their distance instead of running into the start limit.
          server.succeed("journalctl -b -u proofread-llm | grep 'Scheduled restart job, restart counter is at 2'")
          server.fail("journalctl -b -u proofread-llm | grep start-limit-hit")
          t.assertIn("CPU statt", health())
          # Running well for a while makes the next failure a first one again.
          # That the reset arrives also shows that a crash opened the channel again.
          server.wait_until_succeeds("systemctl show -P NRestarts proofread-llm.service | grep -qx 0", timeout=60)
          server.succeed("systemctl is-active proofread-llm.service")
          t.assertIn("Running on the CPU", server.succeed("proofread-llm-status"))

      with subtest("off and on try Vulkan again"):
          server.succeed("rm ${stateDir}/vulkan-crash", "proofread-llm-off", "proofread-llm-on")
          wait_for_backend("vulkan")

      with subtest("without a Vulkan device it uses the CPU right away"):
          server.succeed("touch ${stateDir}/no-vulkan", "systemctl restart proofread-llm.service")
          wait_for_backend("cpu-fallback")

      server.shutdown()

      with subtest("the real llama-server finds the driver inside the sandbox and accepts all options"):
          vulkan.wait_for_unit("multi-user.target")
          vulkan.wait_for_file("${stateDir}/api-key")
          seed_weights(vulkan)
          vulkan.succeed("systemctl restart proofread-llm-fetch.service")
          vulkan.wait_until_succeeds("journalctl -u proofread-llm | grep 'Vulkan0:.*llvmpipe'", timeout=120)
          # It gets as far as reading the dummy file, so every argument was valid.
          vulkan.wait_until_succeeds("journalctl -u proofread-llm | grep 'error loading model'", timeout=120)
          vulkan.fail("journalctl -u proofread-llm | grep -E 'invalid argument|error while handling'")
          # The CPU arguments of the fallback are valid too.
          vulkan.wait_until_succeeds(f"grep -qx cpu-fallback {RUN}/backend", timeout=120)
          vulkan.succeed("sleep 5")
          vulkan.fail("journalctl -u proofread-llm | grep -E 'invalid argument|error while handling'")
    '';
  }
