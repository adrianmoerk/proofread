# Keybinds and the window rule for the popup, as text for each compositor's config.
{lib}: {
  # The proofread-desktop program
  program,
  # Such as "Super+Shift+P", or null for no keybind
  selection,
  field,
  # Corrects the selection at once, and only opens the popup if there is something to decide
  quick ? "Super+Alt+P",
  # Splits the selection into paragraphs, such as "Super+Ctrl+P"
  format ? null,
  # Corrects the selection and splits it, such as "Super+Ctrl+Shift+P"
  both ? null,
  # How long the keys may still be held down before text is copied
  settleMs,
}: let
  appId = "org.proofread.popup";
  appIdRegex = "^org\\.proofread\\.popup$";
  width = 780;
  height = 540;

  parse = keys: let
    parts = lib.splitString "+" keys;
    key = lib.last parts;
  in {
    mods = map (mod: modNames.${lib.toLower mod} or (throw "proofread: unknown modifier '${mod}' in '${keys}'")) (lib.init parts);
    # Letters are the same key with and without Shift.
    key =
      if lib.stringLength key == 1
      then lib.toLower key
      else key;
  };
  modNames = {
    super = "super";
    mod = "super";
    mod4 = "super";
    shift = "shift";
    ctrl = "ctrl";
    control = "ctrl";
    alt = "alt";
  };
  # Joins the keys the way each program writes them.
  render = names: separator: keys: let
    parsed = parse keys;
  in
    lib.concatStringsSep separator (map (mod: names.${mod}) parsed.mods ++ [parsed.key]);

  # The titles are those of src/proofread/keybinds.py.
  binds =
    lib.optional (selection != null) {
      keys = selection;
      mode = "selection";
      title = "Schreibprüfung: markierter Text";
    }
    ++ lib.optional (field != null) {
      keys = field;
      mode = "field";
      title = "Schreibprüfung: ganzes Eingabefeld";
    }
    ++ lib.optional (quick != null) {
      keys = quick;
      mode = "quick";
      title = "Schreibprüfung: markierten Text sofort korrigieren";
    }
    ++ lib.optional (format != null) {
      keys = format;
      mode = "format";
      title = "Schreibprüfung: markierten Text in Absätze gliedern";
    }
    ++ lib.optional (both != null) {
      keys = both;
      mode = "both";
      title = "Schreibprüfung: markierten Text korrigieren und gliedern";
    };
  arguments = bind: ["--mode" bind.mode "--settle-ms" (toString settleMs)];
  command = bind: lib.concatStringsSep " " ([program] ++ arguments bind);
  lines = f: lib.concatMapStrings (bind: f bind + "\n") binds;
in {
  niri = let
    keys = render {
      super = "Super";
      shift = "Shift";
      ctrl = "Ctrl";
      alt = "Alt";
    } "+";
    quoted = lib.concatMapStringsSep " " (word: ''"${word}"'');
  in ''
    window-rule {
        match app-id=r#"${appIdRegex}"#
        open-floating true
        default-column-width { fixed ${toString width}; }
        default-window-height { fixed ${toString height}; }
    }

    binds {
    ${lines (bind: "    ${keys bind.keys} repeat=false hotkey-overlay-title=\"${bind.title}\" { spawn ${quoted ([program] ++ arguments bind)}; }")}}
  '';

  sway = let
    keys = render {
      super = "Mod4";
      shift = "Shift";
      ctrl = "Ctrl";
      alt = "Mod1";
    } "+";
  in ''
    for_window [app_id="${appIdRegex}"] floating enable, resize set ${toString width} ${toString height}
    ${lines (bind: "bindsym --no-repeat ${keys bind.keys} exec ${command bind}")}'';

  # hyprland.conf
  hyprlang = let
    keys = keys: let
      parsed = parse keys;
    in "${lib.concatMapStringsSep " " lib.toUpper parsed.mods}, ${parsed.key}";
  in ''
    windowrule = match:class ${appIdRegex}, float on, size ${toString width} ${toString height}
    ${lines (bind: "bind = ${keys bind.keys}, exec, ${command bind}")}'';

  # hyprland.lua
  lua = let
    keys = render {
      super = "SUPER";
      shift = "SHIFT";
      ctrl = "CTRL";
      alt = "ALT";
    } " + ";
    quote = builtins.toJSON;
  in ''
    hl.window_rule({ match = { class = ${quote appIdRegex} }, float = true, size = "${toString width} ${toString height}" })
    ${lines (bind: "hl.bind(${quote (keys bind.keys)}, hl.dsp.exec_cmd(${quote (command bind)}))")}'';

  # For dconf.settings
  gnome = let
    mediaKeys = "org/gnome/settings-daemon/plugins/media-keys";
    path = bind: "${mediaKeys}/custom-keybindings/proofread-${bind.mode}";
    keys = render {
      super = "<Super>";
      shift = "<Shift>";
      ctrl = "<Control>";
      alt = "<Alt>";
    } "";
  in
    lib.listToAttrs (map (bind: {
        name = path bind;
        value = {
          name = bind.title;
          command = command bind;
          binding = keys bind.keys;
        };
      })
      binds)
    // {
      ${mediaKeys}.custom-keybindings = map (bind: "/${path bind}/") binds;
    }
    # GNOME switches monitors with Super+P. The laptop key for that keeps working.
    // lib.optionalAttrs (lib.any (bind: keys bind.keys == "<Super>p") binds) {
      "org/gnome/mutter/keybindings".switch-monitor = ["XF86Display"];
    };

  inherit appId;
}
