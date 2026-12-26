# shellcheck shell=bash
# CUDA only works with the library that belongs to the loaded kernel driver.
if ! version=$(cat /sys/module/nvidia/version 2>/dev/null); then
  echo "llama-server: the NVIDIA kernel driver isn't loaded." >&2
  exit 1
fi

driver=/run/opengl-driver/lib
if [ ! -e "$driver/libcuda.so.$version" ]; then
  # After an update the new library is there at once, but the new kernel driver
  # only after a reboot. Until then, use the library of the booted system.
  while IFS= read -r package; do
    if [[ $package == *-nvidia-x11-"$version" && -e "$package/lib/libcuda.so.$version" ]]; then
      driver=$package/lib
      break
    fi
  done < <(nix-store --query --requisites /run/booted-system 2>/dev/null)
fi

if [ ! -e "$driver/libcuda.so.$version" ]; then
  echo "llama-server: no CUDA library for the loaded NVIDIA driver $version found." >&2
  exit 1
fi

LD_LIBRARY_PATH="$driver${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}" exec "$LLAMA_SERVER" "$@"
