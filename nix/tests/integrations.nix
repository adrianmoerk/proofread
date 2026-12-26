# The Neovim module against a stand-in for proofread-popup: it must replace text only on
# exit code 0, stay quiet on 3 whatever GTK wrote to stderr, and show the reason of any
# other failure. And the shell scripts are linted. The package tests the zsh widget.
{pkgs}: let
  popup = pkgs.writeShellScriptBin "proofread-popup" ''
    ${pkgs.coreutils}/bin/cat > "$POPUP_INPUT"
    printf '%s' "$POPUP_STDOUT"
    printf '%s' "$POPUP_STDERR" >&2
    exit "$POPUP_CODE"
  '';
in
  pkgs.runCommand "proofread-integrations-test" {
    nativeBuildInputs = [
      pkgs.neovim-unwrapped
      pkgs.shellcheck
      popup
    ];
  } ''
    export HOME="$TMPDIR/home" POPUP_INPUT="$TMPDIR/input"

    # As the Home Manager module installs it, once alone and once with lazy.nvim,
    # which replaces Neovim's search path.
    site="$HOME/.local/share/nvim/site"
    mkdir -p "$site/lua" "$site/plugin" "$HOME/.config/nvim"
    cp ${../../editors/nvim/proofread.lua} "$site/lua/proofread.lua"
    echo 'require("proofread").setup({ keys = { popup = "<leader>p", auto = false } })' > "$site/plugin/proofread.lua"
    export LAZY=${pkgs.vimPlugins.lazy-nvim}
    for config in plain lazy; do
      echo "== Neovim, $config"
      install -m 644 ${./nvim-init.lua} "$HOME/.config/nvim/init.lua"
      CONFIG=$config nvim --headless -i NONE -c 'luafile ${./integrations.lua}'
    done

    shellcheck -x -P ${../../.} ${../../scripts}/*.sh ${../llama-server-cuda.sh}
    touch "$out"
  ''
