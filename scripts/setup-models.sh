#!/usr/bin/env bash
# Guided setup of a local model on Debian, Ubuntu, other Linux and macOS, right from this
# checkout. Checks for Python 3.11 and passes all options on to `proofread setup-models`.
# Try it with --dry-run first. scripts/install-linux.sh installs the app itself.
#
# Works with the bash 3.2 of macOS.
set -euo pipefail

case ${BASH_SOURCE[0]} in
  */*) here=${BASH_SOURCE[0]%/*} ;;
  *) here=. ;;
esac
root=$(cd -- "$here/.." && pwd)

python=
found=
for name in python3 python3.14 python3.13 python3.12 python3.11; do
  command -v "$name" >/dev/null 2>&1 || continue
  version=$("$name" -c 'import sys; print("%d.%d" % sys.version_info[:2])' 2>/dev/null) || continue
  if "$name" -c 'import sys; sys.exit(sys.version_info < (3, 11))' 2>/dev/null; then
    python=$name
    break
  fi
  found=${found:-$version}
done

install_hint() {
  local ids='' key value
  if [ "$(uname -s 2>/dev/null)" = Darwin ]; then
    echo "  brew install python@3.13"
    echo "  or the installer from https://www.python.org/downloads/macos/"
    return
  fi
  if [ -r /etc/os-release ]; then
    while IFS='=' read -r key value; do
      case $key in
        ID | ID_LIKE) ids="$ids ${value//\"/}" ;;
      esac
    done </etc/os-release
  fi
  case " $ids " in
    *" nixos "*)
      echo "  nix shell nixpkgs#python3"
      echo "  or use the flake's modules, see docs/nixos.md"
      ;;
    *" debian "* | *" ubuntu "*)
      echo "  sudo apt install python3        # Debian 12, Ubuntu 24.04 or newer"
      echo "  sudo apt install python3.11     # Ubuntu 22.04"
      ;;
    *" fedora "* | *" rhel "*) echo "  sudo dnf install python3.13" ;;
    *" arch "*) echo "  sudo pacman -S python" ;;
    *" suse "* | *" opensuse "*) echo "  sudo zypper install python313" ;;
    *) echo "  Install python3 (3.11 or newer) with your package manager." ;;
  esac
}

if [ -z "$python" ]; then
  {
    if [ -n "$found" ]; then
      echo "Error: Python 3.11 or newer is required, but this is Python $found. To install it:"
    else
      echo "Error: Python 3.11 or newer is required, but python3 was not found. To install it:"
    fi
    install_hint
  } >&2
  exit 1
fi

export PYTHONPATH="$root/src${PYTHONPATH:+:$PYTHONPATH}"
exec "$python" -m proofread setup-models "$@"
