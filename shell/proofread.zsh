# Ctrl+X p proofreads the command line and replaces it in place. With a selection, in vi
# visual mode or between mark and cursor, it takes only that. And with the cursor in a
# quoted string, as in git commit -m "...", only the text in the quotes. Load it in ~/.zshrc:
#
#   source /path/to/proofread.zsh
#
# Needs proofread-popup in PATH. PROOFREAD_POPUP can name another command.

# Finds the quoted string around the cursor. Sets the caller's start and end to the text
# between the quotes, and quote to ' or " or $'. Fails if the cursor isn't in one.
_proofread_find_string() {
  # A continuation line can begin inside a string of the lines before it.
  [[ -z "${PREBUFFER:-}" ]] || return 1
  local char
  local -i i open=0 length=${#BUFFER}
  quote=
  for (( i = 1; i <= length + 1; i++ )); do
    if (( i > length )); then
      # The string isn't closed yet, or it is only an apostrophe.
      [[ -n "$quote" ]] || return 1
      [[ "$quote" != \' ]] || (( open == 1 )) || [[ "${BUFFER[open-1]}" != [[:alnum:]] ]] || return 1
    else
      char="${BUFFER[i]}"
      if [[ "$char" == \\ && "$quote" != \' ]]; then
        (( i++ ))
        continue
      elif [[ -z "$quote" ]]; then
        (( CURSOR >= i )) || return 1
        if [[ "$char" == [\'\"] ]]; then
          quote="$char"
          open=$i
          [[ "$char" == \' ]] && (( i > 1 )) && [[ "${BUFFER[i-1]}" == '$' ]] && quote="\$'"
        fi
        continue
      elif [[ "$char" != "${quote[-1]}" ]]; then
        continue
      fi
    fi
    # Here the string ends.
    if (( CURSOR >= open && CURSOR < i )); then
      start=$open
      end=$(( i - 1 ))
      # A command in the string can have quotes of its own, so this may not be its end.
      [[ "$quote" != \" || "${BUFFER[start+1,end]}" != *(\`|\$\()* ]]
      return
    fi
    quote=
  done
  return 1
}

# Escapes in REPLY what the correction added and what would end the string or run a command.
_proofread_escape() { # QUOTE TEXT
  local quote="$1" text="$2" char
  local -i i
  REPLY=
  if [[ "$quote" == \' ]]; then
    REPLY="${text//\'/'\\''}"
    return
  fi
  for (( i = 1; i <= ${#text}; i++ )); do
    char="${text[i]}"
    if [[ "$char" == \\ ]]; then
      (( i++ ))
      char+="${text[i]:-\\}"
    elif [[ "$char" == "${quote[-1]}" ]] || [[ "$quote" == \" && ( "$char" == \` || "${text[i,i+1]}" == '$(' ) ]]; then
      char="\\$char"
    fi
    REPLY+="$char"
  done
}

_proofread_zle() {
  emulate -L zsh
  [[ -n "${WAYLAND_DISPLAY:-}${DISPLAY:-}" ]] || return 0
  local input output prefix suffix start end tmp quote= REPLY code=0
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
  elif _proofread_find_string && [[ -n "${BUFFER[start+1,end]//[[:space:]]/}" ]]; then
    prefix="${BUFFER[1,start]}"
    input="${BUFFER[start+1,end]}"
    suffix="${BUFFER[end+1,-1]}"
  else
    quote=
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
        if [[ -n "$quote" ]]; then
          _proofread_escape "$quote" "$output"
          output="$REPLY"
        fi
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
