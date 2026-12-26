#!/usr/bin/env bash
# Switches the proofreading server on and off. The commands proofread-llm-on, -off
# and -status call it with on, off or status, after setting:
#
#   LLM_UNITS       the systemd units, space-separated
#   LLM_SYSTEMCTL   `systemctl` for the system, `systemctl --user` for a user unit
#   LLM_JOURNALCTL  the command that shows the server's log
#   LLM_OFF_FILE    exists while the server is switched off; the units check it
#   LLM_MODEL       the GGUF file, which is `$LLM_MODEL.part` while it downloads
#   LLM_MODEL_BYTES its full size
#   LLM_RUN_DIR     where llm-serve.sh writes `backend`
set -euo pipefail

read -ra units <<<"${LLM_UNITS:?}"
read -ra systemctl <<<"${LLM_SYSTEMCTL:?}"

case "${1:-}" in
  on)
    rm -f "${LLM_OFF_FILE:?}"
    "${systemctl[@]}" reset-failed "${units[@]}" 2>/dev/null || true
    "${systemctl[@]}" start --no-block "${units[@]}"
    echo "The proofreading server is starting."
    ;;
  off)
    touch "${LLM_OFF_FILE:?}"
    "${systemctl[@]}" stop "${units[@]}"
    echo "The proofreading server is off until you run proofread-llm-on, also after a reboot."
    ;;
  status)
    if [ -e "${LLM_OFF_FILE:?}" ]; then
      echo "Switched off. Turn it on with proofread-llm-on."
    elif size=$(stat -c %s "${LLM_MODEL:?}.part" 2>/dev/null); then
      echo "Downloading the model: $((size * 100 / ${LLM_MODEL_BYTES:?})) %"
    elif [ "$(cat "${LLM_RUN_DIR:?}/backend" 2>/dev/null)" = cpu-fallback ]; then
      echo "Running on the CPU, because Vulkan doesn't work. Details: ${LLM_JOURNALCTL:?}"
    fi
    "${systemctl[@]}" status --no-pager "${units[@]}" || true
    ;;
  *)
    echo "usage: proofread-llm-on | proofread-llm-off | proofread-llm-status" >&2
    exit 2
    ;;
esac
