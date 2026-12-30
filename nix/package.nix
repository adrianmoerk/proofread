{
  lib,
  python3Packages,
  gobject-introspection,
  gtk4,
  wrapGAppsHook4,
  kdotool,
  libnotify,
  wl-clipboard,
  wtype,
  xclip,
  xdotool,
  ydotool,
  xvfb-run,
  zsh,
  makeFontsConf,
  dejavu_fonts,
}: let
  root = ../.;
  inherit (lib) fileset;
in
  python3Packages.buildPythonApplication {
    pname = "proofread";
    inherit ((lib.importTOML ../pyproject.toml).project) version;
    pyproject = true;

    src = fileset.toSource {
      inherit root;
      fileset = fileset.unions [
        ../pyproject.toml
        (fileset.maybeMissing ../README.md)
        (fileset.maybeMissing ../LICENSE)
        ../src
        ../tests
        ../tools
        ../shell
        ../editors
        # The tests read these.
        ../contrib
        ../docs/config.md
        ../nix/keybinds.nix
        ../nix/local-model-module.nix
        ../scripts/pins.env
        ../scripts/setup-models.sh
        ../scripts/install-windows.ps1
      ];
    };

    build-system = [python3Packages.setuptools];
    dependencies = [python3Packages.pygobject3];

    nativeBuildInputs = [
      gobject-introspection
      wrapGAppsHook4
    ];
    buildInputs = [gtk4];

    # The popup tests drive the real GTK window on a private X server. By default,
    # Xvfb resets itself when its last client leaves. A helper that GTK starts does
    # that, and now and then the reset cuts off GTK's own connection: -noreset.
    nativeCheckInputs = [
      xvfb-run
      zsh
    ];
    checkPhase = ''
      runHook preCheck
      export PYTHONDONTWRITEBYTECODE=1 HOME="$TMPDIR/home" XDG_RUNTIME_DIR="$TMPDIR/runtime"
      mkdir -p "$HOME" && mkdir -m 0700 "$XDG_RUNTIME_DIR"
      FONTCONFIG_FILE=${makeFontsConf {fontDirectories = [dejavu_fonts];}} \
        GDK_BACKEND=x11 GSETTINGS_BACKEND=memory GTK_A11Y=none PROOFREAD_REQUIRE_GTK=1 \
        xvfb-run -a -s "-screen 0 1280x900x24 -noreset" \
        python3 -B -m unittest discover -s tests -t . -v
      runHook postCheck
    '';

    postInstall = ''
      install -Dm644 -t "$out/share/proofread" \
        shell/proofread.zsh editors/nvim/proofread.lua tools/render-screenshots.py
      # For the flake's `screenshots` app
      mkdir -p "$out/libexec"
      cat > "$out/libexec/proofread-render-screenshots" <<PYTHON
      #!${python3Packages.python.interpreter}
      import runpy
      runpy.run_path("$out/share/proofread/render-screenshots.py", run_name="__main__")
      PYTHON
      chmod +x "$out/libexec/proofread-render-screenshots"
    '';

    # niri, hyprctl and swaymsg must fit the running desktop, so they come from its own
    # PATH. The tools for KDE and GNOME are only the last resort: ydotool, for example,
    # has to fit the running ydotoold.
    dontWrapGApps = true;
    preFixup = ''
      makeWrapperArgs+=(
        "''${gappsWrapperArgs[@]}"
        --prefix PATH : ${lib.makeBinPath [libnotify wl-clipboard wtype xclip xdotool]}
        --suffix PATH : ${lib.makeBinPath [kdotool ydotool]}
      )
    '';
    postFixup = ''
      wrapPythonProgramsIn "$out/libexec" "$out ''${pythonPath[*]}"
    '';

    meta = {
      description = "Local German/English proofreading popup for Linux desktops";
      homepage = "https://github.com/adrianmoerk/proofread";
      license = lib.licenses.mit;
      platforms = lib.platforms.linux;
      mainProgram = "proofread";
    };
  }
