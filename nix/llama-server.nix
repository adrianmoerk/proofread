# llama-server from the official llama.cpp release.
#
# nixpkgs has llama.cpp too, and it knows Gemma 4 and all the options in
# scripts/llm-serve.sh. Two things speak for the release:
# - nixpkgs builds the CPU part without AVX, for the oldest x86-64 machines. The
#   release brings one build per processor generation and picks at start.
# - CUDA builds aren't in the public cache and take hours to compile.
{
  lib,
  stdenv,
  fetchurl,
  autoPatchelfHook,
  openssl,
  vulkan-loader,
  writeShellApplication,
  coreutils,
  nix,
  # "cpu", "vulkan" (AMD, Intel and NVIDIA) or "cuda" (NVIDIA)
  backend ? "vulkan",
}: let
  pins = import ./pins.nix;
  inherit (stdenv.hostPlatform) system;
  arch =
    {
      x86_64-linux = "X86_64";
      aarch64-linux = "AARCH64";
    }.${
      system
    } or (throw "llama-server: no pinned release for ${system}");
  archive = name:
    fetchurl {
      url = "${pins.LLAMA_URL}/${pins."LLAMA_${arch}_${name}"}";
      sha256 = pins."LLAMA_${arch}_${name}_SHA256";
    };
  cuda = backend == "cuda";

  server = stdenv.mkDerivation {
    pname = "llama-server-${backend}";
    version = pins.LLAMA_VERSION;

    srcs = [(archive (lib.toUpper backend))] ++ lib.optional cuda (archive "CUDART");
    sourceRoot = ".";

    nativeBuildInputs = [autoPatchelfHook];
    buildInputs =
      [
        stdenv.cc.cc.lib
        openssl
      ]
      ++ lib.optional (backend == "vulkan") vulkan-loader;
    # Comes from the machine's own NVIDIA driver.
    autoPatchelfIgnoreMissingDeps = lib.optional cuda "libcuda.so.1";
    dontStrip = true;

    # llama-server looks for its backends next to the program itself, so a link in
    # bin/ is enough. The other programs and the RPC backend stay out.
    installPhase = ''
      runHook preInstall
      lib=$out/lib/llama-server
      mkdir -p "$lib" "$out/bin"
      cd llama-${pins.LLAMA_VERSION}
      cp -P llama-server libggml*.so* libllama.so* libllama-common.so* libllama-server-impl.so libmtmd.so* "$lib"
      rm "$lib/libggml-rpc.so"
      ${lib.optionalString cuda ''cp -P ../cudart-llama-*/*.so* "$lib"''}
      install -Dm644 LICENSE "$out/share/licenses/llama.cpp/LICENSE"
      ln -s "$lib/llama-server" "$out/bin/llama-server"
      runHook postInstall
    '';

    doInstallCheck = !cuda && stdenv.buildPlatform.canExecute stdenv.hostPlatform;
    installCheckPhase = ''
      runHook preInstallCheck
      "$out/bin/llama-server" --version
      runHook postInstallCheck
    '';

    inherit meta;
  };

  meta = {
    description = "llama.cpp server (${backend}) from the official release";
    homepage = "https://github.com/ggml-org/llama.cpp";
    license =
      [lib.licenses.mit]
      # The CUDA runtime libraries
      ++ lib.optional cuda lib.licenses.unfreeRedistributable;
    sourceProvenance = [lib.sourceTypes.binaryNativeCode];
    platforms = ["x86_64-linux"] ++ lib.optional (!cuda) "aarch64-linux";
    mainProgram = "llama-server";
  };
in
  assert lib.assertOneOf "backend" backend ["cpu" "vulkan" "cuda"];
    if !cuda
    then server
    else
      # Loads the CUDA library of the driver that is running, see the script.
      writeShellApplication {
        name = "llama-server";
        runtimeInputs = [coreutils nix];
        runtimeEnv.LLAMA_SERVER = lib.getExe server;
        text = builtins.readFile ./llama-server-cuda.sh;
        derivationArgs = {
          pname = "llama-server-cuda";
          version = pins.LLAMA_VERSION;
          passthru = {inherit server;};
        };
        inherit meta;
      }
