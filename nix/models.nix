# The pinned Gemma 4 weights as packages. Nothing is downloaded before one is built.
{
  fetchurl,
  lib,
}: let
  pins = import ./pins.nix;
  fetch = prefix:
    fetchurl {
      name = pins."${prefix}_FILE";
      url = pins."${prefix}_URL";
      sha256 = pins."${prefix}_SHA256";
      meta = {
        description = "Weights of Gemma 4 for llama.cpp (GGUF)";
        homepage = lib.head (lib.splitString "/resolve/" pins."${prefix}_URL");
        license = lib.licenses.asl20;
      };
    };
in {
  e2b = fetch "MODEL";
  e4b = fetch "MODEL_E4B";
}
