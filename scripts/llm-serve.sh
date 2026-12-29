#!/usr/bin/env bash
# Runs llama-server for proofreading. Both the NixOS module and install-linux.sh
# start this script from their systemd unit, which sets:
#
#   LLM_SERVER    the llama-server program
#   LLM_CLIENT    the proofread program, which warms the server up with the
#                 instruction from its config; PROOFREAD_CONFIG says where that is
#   LLM_MODEL     the GGUF file
#   LLM_KEY_FILE  the API key; every request except /health needs it
#   LLM_RUN_DIR   gets two status files the popup reads: `backend`, and `ready`
#                 once the server has answered
#   LLM_OFF_FILE  exists while the server is switched off
#   LLM_BACKEND   cpu (default), vulkan or cuda
#   LLM_PORT      default 18475
#   LLM_CONTEXT   context size in tokens for each request, default 4096
#   LLM_THREADS   CPU threads; empty lets llama-server decide
#   LLM_VULKAN_WAIT_SECONDS    how long to wait for the GPU at boot, default 20
#   LLM_HEALTHY_AFTER_SECONDS  when to forget earlier crashes, default 600
#
# For tuning, all optional:
#
#   PROOFREAD_SPEC_NGRAM_N  how many repeated tokens start a guess, default 1
#   PROOFREAD_SPEC_NGRAM_M  how many tokens to guess, default 3 on the CPU, 8 on a GPU
#   PROOFREAD_PARALLEL      requests at the same time on a GPU, default 4; always 1 on
#                           the CPU
#   PROOFREAD_CTX_SIZE      context for all of them together, default LLM_CONTEXT for each
#
# `llm-serve.sh stopped` is the unit's ExecStopPost.
set -euo pipefail

run_dir=${LLM_RUN_DIR:?}

# Two crashes within ten minutes make the next start use the CPU.
if [ "${1:-}" = stopped ]; then
  rm -f "$run_dir/ready"
  if [ "${SERVICE_RESULT:-success}" = success ]; then
    rm -f "$run_dir/backend" "$run_dir/vulkan-failures"
  elif [ "$(cat "$run_dir/backend" 2>/dev/null)" = vulkan ]; then
    find "$run_dir" -maxdepth 1 -name vulkan-failures -mmin +10 -delete
    echo "$SERVICE_RESULT" >>"$run_dir/vulkan-failures"
  fi
  exit 0
fi

server=${LLM_SERVER:?}
client=${LLM_CLIENT:?}
model=${LLM_MODEL:?}
key_file=${LLM_KEY_FILE:?}
off_file=${LLM_OFF_FILE:?}
backend=${LLM_BACKEND:-cpu}
port=${LLM_PORT:-18475}

# Without a usable Vulkan device llama-server would exit at once, so look first.
vulkan_works() {
  local failures devices deadline
  failures=$(wc -l 2>/dev/null <"$run_dir/vulkan-failures" || true)
  if [ "${failures:-0}" -ge 2 ]; then
    echo "The server failed twice with Vulkan. Using the CPU until it is switched off and on, or the next boot." >&2
    return 1
  fi
  # The graphics driver may still be loading during boot.
  deadline=$((SECONDS + ${LLM_VULKAN_WAIT_SECONDS:-20}))
  while :; do
    devices=$(timeout 20 "$server" --list-devices 2>&1 || true)
    if grep 'Vulkan0:' <<<"$devices"; then
      return 0
    fi
    [ "$SECONDS" -lt "$deadline" ] || break
    sleep 1
  done
  echo "No Vulkan device found. Using the CPU instead, which is slower." >&2
  return 1
}

# Creates a status file that the group may read, whatever the umask is.
status_file() {
  install -m 0640 /dev/null "$run_dir/$1"
}

# Runs beside the server, so starting the unit never waits for the model. A server
# that answered and then kept running is healthy: the next failure is a new one and
# starts again with the shortest wait. The same message closes the channel to
# systemd until the next start, which opens it again.
warm_up() {
  export PROOFREAD_BASE_URL="http://127.0.0.1:$port/v1" PROOFREAD_API_KEY_FILE="$key_file"
  # With these it first checks that the port belongs to this service. Otherwise someone
  # who took the port before the server could would get the key.
  export PROOFREAD_BACKEND_FILE="$run_dir/backend" PROOFREAD_OFF_FILE="$off_file" PROOFREAD_WEIGHTS_FILE="$model"
  if ! "$client" --warm-up; then
    # There will be no reset without an answer, so nothing needs the channel.
    systemd-notify NOTIFYACCESS=none
    return
  fi
  status_file ready
  sleep "${LLM_HEALTHY_AFTER_SECONDS:-600}"
  systemd-notify RESTART_RESET=1 NOTIFYACCESS=none
}

rm -f "$run_dir/ready"
case $backend in
  vulkan)
    device=Vulkan0
    vulkan_works || backend=cpu-fallback
    ;;
  cuda) device=CUDA0 ;;
  cpu) ;;
  *)
    echo "LLM_BACKEND must be cpu, vulkan or cuda, not '$backend'." >&2
    exit 2
    ;;
esac

# Only now is it known whether the GPU works.
case $backend in
  cpu | cpu-fallback)
    draft_tokens=3 # a wrong guess costs as much time as a right one
    parallel=1
    ;;
  *)
    draft_tokens=8
    parallel=${PROOFREAD_PARALLEL:-4}
    ;;
esac
match_tokens=${PROOFREAD_SPEC_NGRAM_N:-1}
draft_tokens=${PROOFREAD_SPEC_NGRAM_M:-$draft_tokens}
context=${LLM_CONTEXT:-4096}
for number in "$match_tokens" "$draft_tokens" "$parallel" "$context" "${PROOFREAD_CTX_SIZE:-1}"; do
  if ! [[ $number =~ ^[1-9][0-9]*$ ]]; then
    echo "The PROOFREAD_* settings and LLM_CONTEXT must be positive whole numbers, not '$number'." >&2
    exit 2
  fi
done
# llama-server divides its context among the parallel requests.
context=${PROOFREAD_CTX_SIZE:-$((context * parallel))}

status_file backend
echo "$backend" >"$run_dir/backend"

args=(
  --model "$model"
  --alias proofread
  --host 127.0.0.1
  --port "$port"
  --api-key-file "$key_file"
  --offline
  --no-webui
  --no-slots
  --parallel "$parallel"
  --ctx-size "$context"
  --cont-batching
  --flash-attn on
  --cache-type-k f16
  --cache-type-v f16
  --batch-size 1024
  --ubatch-size 512
  --fit off
  --no-op-offload
  --jinja
  --reasoning off
  # Requests share only the instruction at the start. Keep all of Gemma's
  # sliding-window cache, so that part is reused without extra checkpoints.
  --swa-full
  # By default, older prompts are copied to RAM, up to 8 GB. That costs time on
  # each request and keeps private texts in memory, and never helps here.
  --cache-ram 0
  # Corrections repeat most of the input, so guessing from it pays off.
  --spec-type ngram-simple
  --spec-ngram-simple-size-n "$match_tokens"
  --spec-ngram-simple-size-m "$draft_tokens"
  --spec-ngram-simple-min-hits 1
)
if [ -n "${LLM_THREADS:-}" ]; then
  args+=(--threads "$LLM_THREADS")
fi
case $backend in
  cpu | cpu-fallback)
    export CUDA_VISIBLE_DEVICES=""
    args+=(--device none)
    ;;
  *)
    args+=(
      --device "$device"
      --gpu-layers 99
      --override-tensor "(per_layer_token_embd|token_embd)[.]weight=$device"
    )
    ;;
esac

# The built-in agent tools can run commands. They are off by default; this makes
# sure of it, and unlike the flag it doesn't stop versions that don't have them.
export LLAMA_ARG_AGENT=0

(warm_up &)
exec "$server" "${args[@]}"
