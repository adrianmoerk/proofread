{
  description = "Local German/English proofreading popup for Linux desktops";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-26.05";
    # Only the check of the Home Manager module needs this one.
    home-manager = {
      url = "github:nix-community/home-manager/release-26.05";
      inputs.nixpkgs.follows = "nixpkgs";
    };
  };

  outputs = {
    self,
    nixpkgs,
    home-manager,
  }: let
    inherit (nixpkgs) lib;
    forAllSystems = f:
      lib.genAttrs ["x86_64-linux" "aarch64-linux"] (system:
        f (import nixpkgs {
          inherit system;
          # NVIDIA's CUDA runtime is the only unfree part.
          config.allowUnfreePredicate = pkg: lib.getName pkg == "llama-server-cuda";
        }));
  in {
    packages = forAllSystems (pkgs: let
      models = import ./nix/models.nix {inherit (pkgs) fetchurl lib;};
    in
      {
        default = self.packages.${pkgs.stdenv.hostPlatform.system}.proofread;
        proofread = pkgs.callPackage ./nix/package.nix {};
        llama-server-cpu = pkgs.callPackage ./nix/llama-server.nix {backend = "cpu";};
        llama-server-vulkan = pkgs.callPackage ./nix/llama-server.nix {backend = "vulkan";};
        # Only downloaded when something builds them (2.6 and 4.2 GB).
        gemma-4-e2b-model = models.e2b;
        gemma-4-e4b-model = models.e4b;
      }
      // lib.optionalAttrs pkgs.stdenv.hostPlatform.isx86_64 {
        llama-server-cuda = pkgs.callPackage ./nix/llama-server.nix {backend = "cuda";};
      });

    nixosModules.default = ./nix/nixos-module.nix;
    # On request, also beside the default one: the model as a part of the system.
    nixosModules.local-model = ./nix/local-model-module.nix;
    homeManagerModules.default = ./nix/home-module.nix;

    # `nix run .#screenshots -- DIR` draws the popup with made-up text, on a private
    # X server. It never looks at your screen.
    apps = forAllSystems (pkgs: {
      screenshots = {
        type = "app";
        meta.description = "Draw screenshots of the popup with made-up text";
        program = lib.getExe (pkgs.writeShellApplication {
          name = "proofread-screenshots";
          runtimeInputs = [pkgs.xvfb-run];
          text = ''
            export PROOFREAD_SCREENSHOT_XVFB=1
            # Large enough that the pointer in the middle doesn't hover the popup.
            exec xvfb-run -a -s "-screen 0 2400x1400x24 -noreset" \
              ${self.packages.${pkgs.stdenv.hostPlatform.system}.proofread}/libexec/proofread-render-screenshots "$@"
          '';
        });
      };
    });

    checks = forAllSystems (pkgs: let
      packages = self.packages.${pkgs.stdenv.hostPlatform.system};
    in {
      # Runs the unit tests and the GTK tests.
      inherit (packages) proofread llama-server-cpu llama-server-vulkan;
      modules = import ./nix/tests/modules.nix {inherit pkgs nixpkgs home-manager;};
      integrations = import ./nix/tests/integrations.nix {inherit pkgs;};
      server = import ./nix/tests/server.nix {inherit pkgs;};
      install-linux = import ./nix/tests/install-linux.nix {inherit pkgs;};
    });

    formatter = forAllSystems (pkgs: pkgs.alejandra);
  };
}
