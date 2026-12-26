# Ctrl+X p proofreads the command line, or the part of it selected in vi visual mode or
# between mark and cursor, and replaces it in place. Load it in ~/.zshrc:
#
#   source /path/to/proofread.zsh
#
# Needs proofread-popup in PATH. PROOFREAD_POPUP can name another command.

_proofread_zle() {
  emulate -L zsh
  [[ -n "${WAYLAND_DISPLAY:-}${DISPLAY:-}" ]] || return 0
  local input output prefix suffix start end tmp code=0
  if (( REGION_ACTIVE )); then
    if (( MARK < CURSOR )); then
      start=$MARK
      end=$CURSOR
    else
      start=$CURSOR
      end=$MARK
    fi
    if (( REGION_ACTIVE == 2 )); then
      # Vi linewise visual mode (V): expand both bounds to full lines.
      while (( start > 0 )) && [[ "${BUFFER[start]}" != $'\n' ]]; do
        (( start-- ))
      done
      while (( end < ${#BUFFER} )) && [[ "${BUFFER[end+1]}" != $'\n' ]]; do
        (( end++ ))
      done
    elif [[ "$KEYMAP" == visual ]] && (( end < ${#BUFFER} )); then
      # Vi charwise visual mode (v) includes the last character; emacs doesn't.
      (( end++ ))
    fi
    prefix="${BUFFER[1,start]}"
    input="${BUFFER[start+1,end]}"
    suffix="${BUFFER[end+1,-1]}"
  else
    prefix=""
    input="$BUFFER"
    suffix=""
  fi
  [[ -n "${input//[[:space:]]/}" ]] || return 0
  tmp="$(command mktemp -d)" || return 1
  {
    # 0: corrected text, 3: leave it as it is, anything else: stderr says why.
    printf '%s' "$input" | command "${PROOFREAD_POPUP:-proofread-popup}" >"$tmp/out" 2>"$tmp/err" || code=$?
    if (( code == 0 )); then
      # The x keeps line breaks at the end, which $(...) would remove.
      if output="$(command cat -- "$tmp/out" && printf 'x')"; then
        output="${output%x}"
        BUFFER="${prefix}${output}${suffix}"
        CURSOR=$(( ${#prefix} + ${#output} ))
        REGION_ACTIVE=0
      fi
    elif (( code != 3 )); then
      output="$(command tail -n 1 -- "$tmp/err")"
    fi
  } always {
    command rm -rf -- "$tmp"
  }
  zle reset-prompt
  if (( code != 0 && code != 3 )); then
    zle -M "${output:-Schreibprüfung fehlgeschlagen (Code $code).}"
  fi
}
zle -N _proofread_zle
bindkey -M viins '^Xp' _proofread_zle
bindkey -M vicmd '^Xp' _proofread_zle
bindkey -M visual '^Xp' _proofread_zle
bindkey -M emacs '^Xp' _proofread_zle
