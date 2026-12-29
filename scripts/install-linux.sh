#!/usr/bin/env bash
# Installs proofread for one user on Arch, Fedora, Debian, Ubuntu and their
# relatives. See docs/install-linux.md, and try it with --dry-run first.
#
# Running it again is safe: it repairs what is missing and keeps the rest. Only the
# distribution's packages need sudo, and it asks before using it.
set -euo pipefail

usage() {
  cat <<'USAGE'
Usage: scripts/install-linux.sh [options]

  --backend llama|ollama|none  the model server: llama.cpp as a service of yours,
                               the Ollama that is already installed, or none
  --gpu vulkan|cuda|cpu        what llama.cpp uses (default: Vulkan if there is a GPU)
  --installer pipx|uv          how to install the app (default: pipx)
  --preset de-en|de|en         the language of your texts: German with English terms, only
                               German, or only English (default: asks, or goes by $LANG)
  --desktop NAME               niri, hyprland, sway, kde, gnome or x11 (default: detected)
  --no-deps                    leave the distribution's packages alone
  --no-app                     the app is installed already
  --no-keybinds                don't set up keybinds
  --no-extras                  don't offer a test, the Neovim plugin and the zsh widget
  --yes                        don't ask, and allow sudo for the packages
  --dry-run                    only show what would happen
  --help
USAGE
}

root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
backend='' gpu='' installer=pipx desktop='' preset=''
deps=true app=true keybinds=true extras=true yes=false dry_run=false

say() { printf '%s\n' "$*"; }
step() { printf '\n== %s\n' "$*"; }
warn() { printf 'Note: %s\n' "$*" >&2; }
die() {
  printf 'Error: %s\n' "$*" >&2
  exit 1
}

one_of() { # OPTION VALUE ALLOWED...
  local option=$1 value=$2 allowed
  shift 2
  for allowed; do
    [ "$value" != "$allowed" ] || return 0
  done
  die "$option must be one of: $*"
}

while [ $# -gt 0 ]; do
  case $1 in
    --backend | --gpu | --installer | --desktop | --preset)
      [ $# -ge 2 ] || die "$1 needs a value."
      case $1 in
        --backend) one_of "$1" "$2" llama ollama none && backend=$2 ;;
        --gpu) one_of "$1" "$2" vulkan cuda cpu && gpu=$2 ;;
        --installer) one_of "$1" "$2" pipx uv && installer=$2 ;;
        --desktop) one_of "$1" "$2" niri hyprland sway kde gnome x11 && desktop=$2 ;;
        --preset) one_of "$1" "$2" de-en de en && preset=$2 ;;
      esac
      shift
      ;;
    --no-deps) deps=false ;;
    --no-app) app=false ;;
    --no-keybinds) keybinds=false ;;
    --no-extras) extras=false ;;
    --yes) yes=true ;;
    --dry-run) dry_run=true ;;
    --help | -h)
      usage
      exit 0
      ;;
    *)
      usage >&2
      die "unknown option $1"
      ;;
  esac
  shift
done

# ---------------------------------------------------------------- helpers

# Everything that changes something goes through run or write_file.
run() {
  if $dry_run; then
    printf 'would run:'
    printf ' %q' "$@"
    printf '\n'
  else
    "$@"
  fi
}

write_file() { # PATH MODE, content on stdin
  local path=$1 mode=$2 content
  content=$(cat)
  if $dry_run; then
    say "would write $path (mode $mode)"
  elif [ -f "$path" ] && [ "$(cat "$path")" = "$content" ]; then
    chmod "$mode" "$path"
  else
    mkdir -p "$(dirname "$path")"
    rm -f "$path.new"
    (umask 077 && printf '%s\n' "$content" >"$path.new")
    chmod "$mode" "$path.new"
    mv "$path.new" "$path"
    say "wrote $path"
  fi
}

confirm() { # QUESTION; no without a terminal
  local answer
  if $yes; then return 0; fi
  if $dry_run; then
    say "would ask: $1"
    return 0
  fi
  [ -t 0 ] || return 1
  read -r -p "$1 [y/N] " answer
  [[ $answer == [yYjJ]* ]]
}

have() { command -v "$1" >/dev/null 2>&1; }

# Downloads to PATH.part, continues there after an interruption, and gives the file
# its name only when the checksum is right. So an existing PATH is always complete.
download() { # URL SHA256 PATH
  local url=$1 sha256=$2 path=$3
  if [ -f "$path" ]; then
    say "already there: $path"
    return
  fi
  run mkdir -p "$(dirname "$path")"
  if ! $dry_run && printf '%s  %s\n' "$sha256" "$path.part" | sha256sum --check --status 2>/dev/null; then
    mv "$path.part" "$path"
    return
  fi
  run curl --proto "$protocols" --proto-redir "$protocols" \
    --fail --location --show-error --progress-bar --retry 3 --connect-timeout 30 \
    --speed-limit 1024 --speed-time 60 --continue-at - --output "$path.part" "$url" ||
    die "the download of $url stopped. Run this script again to continue it."
  if $dry_run; then
    say "would check that its SHA-256 is $sha256"
    return
  fi
  if ! printf '%s  %s\n' "$sha256" "$path.part" | sha256sum --check --quiet; then
    rm -f "$path.part"
    die "$url has the wrong checksum. The file was deleted."
  fi
  mv "$path.part" "$path"
}

# ---------------------------------------------------------------- checks

[ "$(uname -s)" = Linux ] || die "this script is for Linux."
[ "$(id -u)" != 0 ] || die "run this as your own user, not as root. It asks before it uses sudo."

# Only the tests set PROOFREAD_*: they have their own small files, on a local server
# without TLS.
protocols=${PROOFREAD_TEST_PROTOCOLS:-=https}
pins=${PROOFREAD_PINS:-$root/scripts/pins.env}
for file in "$pins" "$root/pyproject.toml" "$root/scripts/llm-serve.sh" "$root/scripts/llm-control.sh"; do
  [ -f "$file" ] || die "$file is missing. Run this script from a complete copy of the repository."
done
# shellcheck source=scripts/pins.env
. "$pins"

case $(uname -m) in
  x86_64) arch=X86_64 ;;
  aarch64 | arm64) arch=AARCH64 ;;
  *) arch= ;;
esac

config_dir=${XDG_CONFIG_HOME:-$HOME/.config}
data_dir=${XDG_DATA_HOME:-$HOME/.local/share}/proofread-llm
state_dir=${XDG_STATE_HOME:-$HOME/.local/state}/proofread-llm
bin_dir=$HOME/.local/bin
# These end up in unit files, JSON and small scripts, so rule out all quoting trouble.
for directory in "$config_dir" "$data_dir" "$state_dir" "$bin_dir"; do
  [[ $directory == /* && $directory != *[\"\'\\\$\`]* && $directory != *$'\n'* ]] ||
    die "this script can't handle the path $directory."
done
users_path=$PATH
export PATH="$bin_dir:$PATH"

# ---------------------------------------------------------------- packages

distro=unknown
os_release=${PROOFREAD_OS_RELEASE:-/etc/os-release}
if [ -r "$os_release" ]; then
  # shellcheck disable=SC1090
  ids=$(. "$os_release" && printf '%s %s' "${ID:-}" "${ID_LIKE:-}")
  for id in $ids; do
    case $id in
      nixos) die "on NixOS, use the module instead: docs/nixos.md" ;;
      arch | fedora | debian)
        distro=$id
        break
        ;;
      ubuntu)
        distro=debian
        break
        ;;
    esac
  done
fi

# GTK and PyGObject come from the distribution, because the GTK libraries do too.
# The rest: clipboard and typing tools, and what the llama.cpp release needs.
packages=() app_packages=() nvidia_hint=false
case $distro in
  arch)
    packages=(python python-gobject gtk4 libnotify wl-clipboard wtype xclip xdotool curl gcc-libs openssl vulkan-icd-loader)
    app_packages=(python-pipx)
    if [ "$installer" = uv ]; then app_packages=(uv gcc pkgconf cairo gobject-introspection); fi
    installed() { pacman -Qq "$1" >/dev/null 2>&1; }
    # The Vulkan driver is a separate package for each vendor.
    while read -r vendor; do
      case $vendor in
        0x1002) packages+=(vulkan-radeon) ;;
        0x8086) packages+=(vulkan-intel) ;;
        # Not added, because it switches off the free nouveau driver.
        0x10de) installed nvidia-utils || installed vulkan-nouveau || nvidia_hint=true ;;
      esac
    done < <(cat "${PROOFREAD_TEST_DRM:-/sys/class/drm}"/renderD*/device/vendor 2>/dev/null | sort -u)
    install_command=(sudo pacman -S --needed)
    ;;
  fedora)
    packages=(python3 python3-gobject gtk4 libnotify wl-clipboard wtype xclip xdotool curl tar libgomp openssl-libs vulkan-loader mesa-vulkan-drivers)
    app_packages=(pipx)
    if [ "$installer" = uv ]; then app_packages=(uv gcc pkgconf-pkg-config python3-devel cairo-gobject-devel gobject-introspection-devel); fi
    installed() { rpm -q "$1" >/dev/null 2>&1; }
    install_command=(sudo dnf install)
    ;;
  debian)
    packages=(python3 python3-gi gir1.2-gtk-4.0 libnotify-bin wl-clipboard wtype xclip xdotool curl ca-certificates libgomp1 libvulkan1 mesa-vulkan-drivers)
    app_packages=(pipx)
    # uv itself isn't packaged there.
    if [ "$installer" = uv ]; then app_packages=(gcc pkg-config python3-dev libcairo2-dev libgirepository-2.0-dev); fi
    installed() { dpkg-query -W -f '${Status}' "$1" 2>/dev/null | grep -q '^install ok installed'; }
    install_command=(sudo apt-get install)
    ;;
esac

if $app; then packages+=("${app_packages[@]}"); fi

if $deps; then
  step "Packages ($distro)"
  if [ "$distro" = unknown ]; then
    warn "this distribution isn't known here. Please install: Python 3.11, PyGObject 3.46, GTK 4.12,
      pipx, curl, libnotify; for Wayland wl-clipboard and wtype, for X11 xclip and xdotool."
  else
    missing=()
    for package in "${packages[@]}"; do
      installed "$package" || missing+=("$package")
    done
    if [ ${#missing[@]} = 0 ]; then
      say "Everything is installed."
    elif [ -e /run/ostree-booted ]; then
      die "this system is image-based. Install these yourself, restart, and run this script again:
  rpm-ostree install ${missing[*]}"
    else
      say "Missing: ${missing[*]}"
      if confirm "Install them with '${install_command[*]}'?"; then
        if $yes; then
          case $distro in
            arch) install_command+=(--noconfirm) ;;
            *) install_command+=(-y) ;;
          esac
        fi
        run "${install_command[@]}" "${missing[@]}"
      else
        say "Install them yourself:"
        say "  ${install_command[*]} ${missing[*]}"
        warn "continuing without them."
      fi
    fi
    if $nvidia_hint; then
      warn "Vulkan on your NVIDIA GPU needs nvidia-utils, or vulkan-nouveau with the nouveau driver.
      Without one of them the model server uses the CPU."
    fi
  fi
fi

# ---------------------------------------------------------------- app

# A copy, so that the app can be reinstalled without this repository, and so that
# nothing is built inside it.
source_dir=${XDG_DATA_HOME:-$HOME/.local/share}/proofread/source

# Whether it runs, which it no longer does after an update of Python, and whether it
# is the version of this repository.
app_is_current() {
  proofread --help >/dev/null 2>&1 &&
    cmp --silent "$root/pyproject.toml" "$source_dir/pyproject.toml" &&
    diff -r --brief --exclude=__pycache__ --exclude='*.egg-info' "$root/src" "$source_dir/src" >/dev/null 2>&1
}

if $app && app_is_current; then
  step "App"
  say "Already installed: $(command -v proofread)"
elif $app; then
  step "App"
  if ! $dry_run; then
    /usr/bin/python3 - <<'PYTHON' || die "the app can't run here, see above. docs/install-linux.md lists the packages."
import sys
if sys.version_info < (3, 11):
    sys.exit(f"Python 3.11 or newer is needed, this is {sys.version.split()[0]}.")
try:
    import gi
    gi.check_version("3.46")
    gi.require_version("Gtk", "4.0")
    from gi.repository import Gtk
except (ImportError, ValueError) as error:
    sys.exit(f"PyGObject 3.46 with GTK 4 is needed: {error}")
version = (Gtk.get_major_version(), Gtk.get_minor_version())
if version < (4, 12):
    sys.exit("GTK 4.12 or newer is needed, this is {}.{}.".format(*version))
PYTHON
  fi
  if ! $dry_run && ! have "$installer"; then
    die "$installer isn't installed."
  fi
  run rm -rf "$source_dir"
  run mkdir -p "$source_dir"
  run cp -R "$root/pyproject.toml" "$root/src" "$source_dir"
  for file in README.md LICENSE; do
    if [ -f "$root/$file" ]; then run cp "$root/$file" "$source_dir"; fi
  done
  if [ "$installer" = pipx ]; then
    # With the distribution's Python and its PyGObject, so nothing gets compiled.
    # pipx's uv backend would ignore the system's packages. An older installation goes
    # first: pipx would keep its Python, and compile PyGObject for it.
    if $dry_run || have proofread; then run pipx uninstall proofread || true; fi
    run env PIPX_DEFAULT_BACKEND=pip PIPX_BIN_DIR="$bin_dir" \
      pipx install --force --python /usr/bin/python3 --system-site-packages "$source_dir"
  else
    # uv can't use the system's PyGObject for a tool, so it compiles its own.
    run env UV_TOOL_BIN_DIR="$bin_dir" uv tool install --force --reinstall --python /usr/bin/python3 "$source_dir"
  fi
fi
$dry_run || have proofread || die "the command 'proofread' isn't there."

# ---------------------------------------------------------------- language

# What config.json says already: a preset, or "custom" for an own instruction.
saved_preset() {
  [ -r "$config_dir/proofread/config.json" ] && have python3 || return 0
  python3 - "$config_dir/proofread/config.json" <<'PYTHON'
import json, sys

try:
    with open(sys.argv[1], encoding="utf-8") as file:
        config = json.load(file)
    own = config.get("system_prompt") or config.get("system_prompt_file")
    print(config.get("prompt_preset") or ("custom" if own else ""))
except (OSError, ValueError, AttributeError):
    pass  # write_config says what is wrong
PYTHON
}

# Sets $preset, or leaves it empty to keep what the config says.
choose_preset() {
  local saved suggested number answer
  [ -z "$preset" ] || return 0
  saved=$(saved_preset)
  case ${LANG:-} in
    en*) suggested=en ;;
    *) suggested=de-en ;;
  esac
  if $dry_run; then
    say "would ask for the language of your texts (default: ${saved:-$suggested})"
  elif ! $yes && [ -t 0 ]; then
    step "Language of your texts"
    say "1) German with English technical terms (de-en)"
    say "2) only German (de)"
    say "3) only English (en)"
    case ${saved:-$suggested} in
      de-en) number=1 ;;
      de) number=2 ;;
      en) number=3 ;;
      *)
        say "4) keep your own instruction"
        number=4
        ;;
    esac
    read -r -p "Which one? [$number] " answer
    case ${answer:-$number} in
      1) preset=de-en ;;
      2) preset=de ;;
      3) preset=en ;;
      4) [ "$number" = 4 ] || die "please answer 1, 2 or 3." ;;
      *) die "please answer with one of the numbers." ;;
    esac
  fi
  # Without an answer, a choice from before stays.
  if [ -z "$preset" ] && [ -z "$saved" ]; then preset=$suggested; fi
}
choose_preset

# ---------------------------------------------------------------- model server

if [ -z "$backend" ]; then
  if $yes || $dry_run; then
    backend=llama
  elif ! [ -t 0 ]; then
    die "there is no terminal to ask in. Choose the model server with --backend."
  else
    step "Model server"
    say "1) llama.cpp as a service of your user: 2.6 GB download, runs while you are logged in"
    if have ollama; then
      say "2) Ollama, which is installed here"
    else
      say "2) Ollama (not installed)"
    fi
    say "3) none: you enter a server in config.json yourself"
    read -r -p "Which one? [1] " answer
    case $answer in
      '' | 1) backend=llama ;;
      2) backend=ollama ;;
      3) backend=none ;;
      *) die "please answer 1, 2 or 3." ;;
    esac
  fi
fi

# Puts one server at the front of config.json, if there is one on stdin, and the chosen
# language into it. Keeps everything else.
write_config() { # endpoint as JSON on stdin
  local path=$config_dir/proofread/config.json endpoint
  endpoint=$(cat)
  if [ -L "$path" ]; then
    if [ -n "$endpoint" ]; then
      warn "$path is a link, so another program manages it. Add this to its endpoints:"
      say "$endpoint"
    fi
    if [ -n "$preset" ]; then say "For the language of your texts, set there: \"prompt_preset\": \"$preset\""; fi
    return
  fi
  if $dry_run; then
    if [ -n "$endpoint" ]; then
      say "would put this server at the front of $path:"
      say "$endpoint"
    fi
    if [ -n "$preset" ]; then say "would set \"prompt_preset\": \"$preset\" in $path"; fi
    return
  fi
  mkdir -p "$config_dir/proofread"
  ENDPOINT=$endpoint PRESET=$preset python3 - "$path" <<'PYTHON'
import json, os, pathlib, sys

# Both files can hold API keys.
os.umask(0o077)
path = pathlib.Path(sys.argv[1])
backup = path.with_name("config.json.bak")


def private_mode(file):
    """At most 0600, or stricter if the file is."""
    return file.stat().st_mode & 0o600 if file.exists() else 0o600


def write_private(file, text, mode):
    """Never writes into an existing file: that would keep its mode."""
    draft = file.with_name(file.name + ".new")
    draft.unlink(missing_ok=True)
    with open(os.open(draft, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode), "w", encoding="utf-8") as output:
        output.write(text)
    draft.replace(file)


endpoint = json.loads(os.environ["ENDPOINT"] or "null")
preset = os.environ["PRESET"]
old = path.read_text(encoding="utf-8") if path.exists() else ""
try:
    config = json.loads(old or "{}")
    others = [e for e in config.get("endpoints") or [] if not endpoint or e.get("name") != endpoint["name"]]
except (ValueError, AttributeError) as error:
    sys.exit(f"Error: {path} can't be read, so it stays as it is: {error}")
if endpoint:
    config["endpoints"] = [endpoint, *others]
if preset:
    config["prompt_preset"] = preset
new = json.dumps(config, ensure_ascii=False, indent=2) + "\n"
if new == old:
    for file in (path, backup):
        if file.exists():
            file.chmod(private_mode(file))
    sys.exit(print(f"{path} is up to date."))
if old:
    write_private(backup, old, 0o600)
write_private(path, new, private_mode(path))
print(f"wrote {path}")
PYTHON
}

setup_ollama() {
  local model=gemma4:e2b
  step "Ollama"
  have ollama || $dry_run || die "Ollama isn't installed. See https://ollama.com/download, or use --backend llama."
  if ! $dry_run && ! curl --silent --fail --max-time 3 --output /dev/null http://127.0.0.1:11434/api/version; then
    die "Ollama doesn't answer on 127.0.0.1:11434. Start it, for example with 'ollama serve'."
  fi
  if ! $dry_run && ollama show "$model" >/dev/null 2>&1; then
    say "$model is already there."
  elif confirm "Download $model with Ollama (several GB)?"; then
    run ollama pull "$model"
  else
    warn "proofread needs the model: ollama pull $model"
  fi
  write_config <<JSON
{
  "name": "ollama",
  "base_url": "http://127.0.0.1:11434/v1",
  "model": "$model",
  "timeout_s": 60
}
JSON
}

# For a double-quoted value in a unit file.
unit() { printf '"%s"' "${1//%/%%}"; }

setup_llama() {
  step "llama.cpp"
  [ -n "$arch" ] || die "there is no llama.cpp release for $(uname -m). Use --backend ollama."
  if ! $dry_run && ! systemctl --user show-environment >/dev/null 2>&1; then
    die "systemd doesn't run services for your user here. Use --backend ollama."
  fi
  if [ -z "$gpu" ]; then
    gpu=cpu
    if compgen -G '/dev/dri/renderD*' >/dev/null; then gpu=vulkan; fi
    say "Using ${gpu^^}. Change it with --gpu."
  fi
  if [ "$gpu" = cuda ] && [ "$arch" != X86_64 ]; then
    die "--gpu cuda needs an x86-64 machine."
  fi

  local model="$state_dir/models/$MODEL_SHA256/$MODEL_FILE"
  if ! $dry_run && [ ! -f "$model" ]; then
    local free
    mkdir -p "$state_dir"
    free=$(df --output=avail -B1 "$state_dir" | tail -n 1)
    [ "$free" -gt $((MODEL_BYTES + 1000000000)) ] ||
      die "$state_dir needs $((MODEL_BYTES / 1000000000 + 1)) GB of free space, and there are $((free / 1000000000))."
  fi

  local server_dir="$data_dir/llama.cpp-$LLAMA_VERSION-$gpu" archive name
  if [ -x "$server_dir/llama-server" ]; then
    say "already there: $server_dir"
  else
    local names=("${gpu^^}") unpacked="$data_dir/unpack"
    if [ "$gpu" = cuda ]; then names+=(CUDART); fi
    run rm -rf "$unpacked"
    run mkdir -p "$unpacked"
    for name in "${names[@]}"; do
      name=LLAMA_${arch}_$name
      archive=${!name}
      name=${name}_SHA256
      download "$LLAMA_URL/$archive" "${!name}" "$data_dir/$archive"
      # Everything in one directory: llama-server looks for its libraries there.
      run tar -xf "$data_dir/$archive" -C "$unpacked" --strip-components=1 --no-same-owner
    done
    if ! $dry_run && ! "$unpacked/llama-server" --version; then
      die "llama-server doesn't start here, see above. It needs glibc 2.34, libssl 3 and libgomp."
    fi
    run mv "$unpacked" "$server_dir"
    run rm -f "$data_dir"/*.tar.gz
  fi

  step "Model ($((MODEL_BYTES / 1000000)) MB)"
  run mkdir -p "$state_dir"
  run chmod 700 "$state_dir"
  download "$MODEL_URL" "$MODEL_SHA256" "$model"

  step "Service"
  if [ ! -s "$state_dir/api-key" ]; then
    od -An -N32 -tx1 /dev/urandom | tr -d ' \n' | write_file "$state_dir/api-key" 600
  fi
  write_file "$data_dir/llm-serve.sh" 755 <"$root/scripts/llm-serve.sh"
  write_file "$data_dir/llm-control.sh" 755 <"$root/scripts/llm-control.sh"

  local units=$config_dir/systemd/user
  write_file "$units/proofread-llm.service" 644 <<UNIT
# Written by proofread's install-linux.sh, which overwrites changes. Put your own
# into a drop-in: systemctl --user edit proofread-llm
[Unit]
Description=Local proofreading server ($gpu)
ConditionPathExists=!${state_dir//%/%%}/off
# Stops after ten failures in ten minutes, for systemd before 254, which doesn't
# know RestartSteps.
StartLimitIntervalSec=600
StartLimitBurst=10

[Service]
Type=exec
Environment=$(unit "LLM_SERVER=$server_dir/llama-server")
Environment=$(unit "PROOFREAD_CONFIG=$config_dir/proofread/config.json")
Environment=$(unit "LLM_CLIENT=$(command -v proofread || echo "$bin_dir/proofread")")
Environment=$(unit "LLM_MODEL=$model")
Environment=$(unit "LLM_KEY_FILE=$state_dir/api-key")
Environment=$(unit "LLM_RUN_DIR=$state_dir")
Environment=$(unit "LLM_OFF_FILE=$state_dir/off")
Environment=LLM_BACKEND=$gpu LLM_PORT=18475
Environment=$(unit "XDG_CACHE_HOME=$state_dir/cache")
WorkingDirectory=${state_dir//%/%%}
ExecStart=$(unit "$data_dir/llm-serve.sh")
ExecStopPost=$(unit "$data_dir/llm-serve.sh") stopped
TimeoutStopSec=10
Restart=on-failure
RestartSec=5
RestartSteps=4
RestartMaxDelaySec=120
NotifyAccess=all
UMask=0077
LockPersonality=yes
NoNewPrivileges=yes
RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX
RestrictNamespaces=yes
RestrictRealtime=yes
RestrictSUIDSGID=yes
SystemCallArchitectures=native

[Install]
WantedBy=default.target
UNIT

  # These need user namespaces, which some distributions don't allow. So try first.
  local sandbox=(
    PrivateTmp=yes
    ProtectControlGroups=yes
    ProtectHome=read-only
    ProtectKernelTunables=yes
    ProtectSystem=strict
  ) properties=() property
  for property in "${sandbox[@]}"; do properties+=(-p "$property"); done
  if $dry_run || systemd-run --user --wait --collect --quiet "${properties[@]}" true 2>/dev/null; then
    {
      echo "[Service]"
      printf '%s\n' "${sandbox[@]}"
      echo "ReadWritePaths=$(unit "$state_dir")"
    } | write_file "$units/proofread-llm.service.d/sandbox.conf" 644
  else
    rm -f "$units/proofread-llm.service.d/sandbox.conf"
    warn "this system doesn't let users sandbox their services, so the server only gets the other limits."
  fi

  local action
  for action in on off status; do
    write_file "$bin_dir/proofread-llm-$action" 755 <<COMMAND
#!/bin/sh
# Written by proofread's install-linux.sh
export LLM_UNITS=proofread-llm.service
export LLM_SYSTEMCTL='systemctl --user'
export LLM_JOURNALCTL='journalctl --user -u proofread-llm -b'
export LLM_OFF_FILE='$state_dir/off'
export LLM_MODEL='$model'
export LLM_MODEL_BYTES=$MODEL_BYTES
export LLM_RUN_DIR='$state_dir'
exec '$data_dir/llm-control.sh' $action
COMMAND
  done

  # There is no ready_file here: it would hide the popup's better explanations.
  write_config <<JSON
{
  "name": "local-proofread",
  "base_url": "http://127.0.0.1:18475/v1",
  "model": "proofread",
  "api_key_file": "$state_dir/api-key",
  "timeout_s": 25,
  "health_timeout_s": 0.5,
  "disable_thinking": true,
  "off_file": "$state_dir/off",
  "weights_file": "$model",
  "weights_bytes": $MODEL_BYTES,
  "backend_file": "$state_dir/backend"
}
JSON

  run systemctl --user daemon-reload
  run systemctl --user enable proofread-llm.service
  if [ -e "$state_dir/off" ]; then
    warn "the server stays off, because you switched it off. Turn it on with proofread-llm-on."
    return
  fi
  run systemctl --user restart proofread-llm.service
  if $dry_run; then return; fi
  say "Waiting for the server…"
  local deadline=$((SECONDS + 120))
  until [ -e "$state_dir/ready" ]; do
    [ "$SECONDS" -lt "$deadline" ] ||
      die "the server doesn't answer yet. See what it is doing with: proofread-llm-status"
    sleep 1
  done
  say "The server is running on: $(cat "$state_dir/backend")"
  if [ "$(cat "$state_dir/backend")" = cpu-fallback ]; then
    warn "Vulkan doesn't work here, so the slower CPU has to do. Install the Vulkan driver for your
      GPU: vulkan-radeon, vulkan-intel or nvidia-utils on Arch, mesa-vulkan-drivers or NVIDIA's own
      driver elsewhere. Then run proofread-llm-off and proofread-llm-on."
  fi

  # Versions from before an update
  local old
  for old in "$data_dir"/llama.cpp-* "$state_dir"/models/*; do
    if [ "$old" != "$server_dir" ] && [ "$old" != "$(dirname "$model")" ]; then
      say "removing the old $old"
      rm -rf "$old"
    fi
  done
}

case $backend in
  llama) setup_llama ;;
  ollama) setup_ollama ;;
  none)
    say "No model server. docs/config.md shows how to enter yours."
    if [ -n "$preset" ]; then write_config </dev/null; fi
    ;;
esac

# ---------------------------------------------------------------- keybinds

if $keybinds; then
  step "Keybinds"
  # Asks by itself before it changes the desktop's config.
  arguments=(setup-keybinds)
  if [ -n "$desktop" ]; then arguments+=(--desktop "$desktop"); fi
  if $yes; then
    arguments+=(--apply --yes)
  elif [ -t 0 ]; then
    arguments+=(--apply)
  else
    arguments+=(--print)
  fi
  run proofread "${arguments[@]}" || warn "the keybinds aren't set up. See docs/desktops.md."
fi

# ---------------------------------------------------------------- extras

live_test() {
  local text='das ist ein tset' answer
  if [ "${preset:-$(saved_preset)}" = en ]; then text='this is a tset'; fi
  if $dry_run; then
    say "would run: echo '$text' | proofread"
  elif answer=$(printf '%s\n' "$text" | proofread); then
    say "  $text"
    say "  -> $answer"
  else
    warn "that didn't work, see above. 'proofread --check-health' tells more."
  fi
}

# Neovim looks into this directory by itself, so the user's own config stays as it is.
setup_neovim() {
  local site=${XDG_DATA_HOME:-$HOME/.local/share}/nvim/site
  if [ -L "$site/lua/proofread.lua" ]; then
    say "Another program manages $site/lua/proofread.lua already."
    return
  fi
  write_file "$site/lua/proofread.lua" 644 <"$root/editors/nvim/proofread.lua"
  # Only the first time: the user may have changed the keys in there.
  if [ ! -e "$site/plugin/proofread.lua" ]; then
    write_file "$site/plugin/proofread.lua" 644 <<'LUA'
-- Written by proofread's install-linux.sh, which leaves your changes alone.
require("proofread").setup()
LUA
  fi
  say "In Neovim: <leader>p, or :Proofread, :ProofreadQuick and :ProofreadInline."
}

setup_zsh() {
  local widget=${XDG_DATA_HOME:-$HOME/.local/share}/proofread/proofread.zsh rc=${ZDOTDIR:-$HOME}/.zshrc line
  line="source \"$widget\""
  write_file "$widget" 644 <"$root/shell/proofread.zsh"
  if grep -Eqs '^[^#]*proofread\.zsh' "$rc"; then
    say "$rc loads it already."
  elif [ -e "$rc" ] && [ ! -w "$rc" ]; then
    warn "$rc can't be changed. Add this line to your zsh config:"
    say "$line"
    return
  elif $dry_run; then
    say "would add to $rc: $line"
  else
    if [ -s "$rc" ] && [ ! -e "$rc.before-proofread" ]; then cp -pL "$rc" "$rc.before-proofread"; fi
    # Appending keeps a link into a dotfiles repository.
    printf '\n# proofread: Ctrl+X p corrects the command line\n%s\n' "$line" >>"$rc"
    say "added to $rc: $line"
  fi
  say "In a new zsh: Ctrl+X, then p."
}

if $extras; then
  # Without a server, or with one that is switched off, a test can only fail.
  if [ "$backend" != none ] && { [ "$backend" != llama ] || [ ! -e "$state_dir/off" ]; }; then
    step "Test"
    if confirm "Correct a sentence now, to see that it works?"; then live_test; fi
  fi
  if have nvim && [ -f "$root/editors/nvim/proofread.lua" ]; then
    step "Neovim"
    if confirm "Set up the Neovim plugin?"; then setup_neovim; fi
  fi
  if have zsh && [ -f "$root/shell/proofread.zsh" ] &&
    [[ ${SHELL:-} == */zsh || -e ${ZDOTDIR:-$HOME}/.zshrc ]]; then
    step "zsh"
    if confirm "Set up Ctrl+X p for the zsh command line, with a line in your .zshrc?"; then setup_zsh; fi
  fi
fi

step "Done"
if [[ ":$users_path:" != *":$bin_dir:"* ]]; then
  warn "$bin_dir isn't in your PATH. Add it in your shell's config, then log in again."
fi
say "Try it: echo 'das ist ein tset' | proofread"
