# scripts/pins.env as an attribute set.
let
  lines = builtins.filter builtins.isString (builtins.split "\n" (builtins.readFile ../scripts/pins.env));
  parse = line: builtins.match "([A-Z0-9_]+)=(.*)" line;
in
  builtins.listToAttrs (map (line: {
    name = builtins.elemAt (parse line) 0;
    value = builtins.elemAt (parse line) 1;
  }) (builtins.filter (line: parse line != null) lines))
