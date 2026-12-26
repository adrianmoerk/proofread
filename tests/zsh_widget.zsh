# Runs the real widget with ZLE's builtins replaced by recorders. See test_zsh.py.
typeset -g message= failures=0
zle() { [[ "$1" == -M ]] && message="$2"; return 0 }
bindkey() { : }
source "$1"

# check NAME CODE STDOUT STDERR EXPECTED_INPUT EXPECTED_BUFFER EXPECTED_MESSAGE
# BUFFER, CURSOR, MARK, REGION_ACTIVE and KEYMAP come from the caller.
check() {
  export POPUP_CODE=$2 POPUP_STDOUT=$3 POPUP_STDERR=$4
  message=
  : > "$POPUP_INPUT"
  local shown
  { _proofread_zle } 2>"$TMPDIR/shown"
  shown="$(<"$TMPDIR/shown")"
  if [[ "$(<"$POPUP_INPUT")" == "$5" && "$BUFFER" == "$6" && "$message" == "$7" && -z "$shown" ]]; then
    print -r -- "ok: $1"
  else
    print -r -- "FAILED: $1: input=[$(<"$POPUP_INPUT")] buffer=[$BUFFER] message=[$message] terminal=[$shown]"
    (( failures++ ))
  fi
}
line() { BUFFER='echo hallo welt' CURSOR=3 MARK=0 REGION_ACTIVE=0 KEYMAP=viins }

gtk='Gtk-WARNING **: harmless'
line; check 'a correction replaces the line' 0 'echo Hallo Welt' "$gtk" 'echo hallo welt' 'echo Hallo Welt' ''
line; check 'unchanged text stays, without noise' 3 '' "$gtk" 'echo hallo welt' 'echo hallo welt' ''
line; check 'an error is shown and changes nothing' 1 'half an ans' "$gtk"$'\n''Text zu lang' 'echo hallo welt' 'echo hallo welt' 'Text zu lang'
line; check 'a silent failure is shown too' 1 '' '' 'echo hallo welt' 'echo hallo welt' 'Schreibprüfung fehlgeschlagen (Code 1).'
line; check 'line breaks at the end survive' 0 $'Hallo\n\n' '' 'echo hallo welt' $'Hallo\n\n' ''
line; REGION_ACTIVE=1 MARK=5 CURSOR=10 KEYMAP=emacs; check 'only the region is replaced' 0 'Hallo' '' 'hallo' 'echo Hallo welt' ''
line; REGION_ACTIVE=1 MARK=9 CURSOR=5 KEYMAP=visual; check 'vi visual mode includes the last character' 0 'Hallo' '' 'hallo' 'echo Hallo welt' ''
line; BUFFER=$'eins\nzwei drei\nvier' REGION_ACTIVE=2 MARK=7 CURSOR=8 KEYMAP=visual; check 'vi linewise mode takes the whole line' 0 'Zwei' '' 'zwei drei' $'eins\nZwei\nvier' ''
BUFFER='   ' REGION_ACTIVE=0; check 'an empty line opens nothing' 0 'x' '' '' '   ' ''
unset WAYLAND_DISPLAY; line; check 'without a display nothing happens' 0 'x' '' '' 'echo hallo welt' ''
export DISPLAY=:9; line; check 'X11 works too' 0 'Hallo' '' 'echo hallo welt' 'Hallo' ''
[[ -z "$(command ls "$TMPDIR" | command grep '^tmp\.')" ]] || { print 'FAILED: temporary files are left'; (( failures++ )) }
exit $(( failures > 0 ))
