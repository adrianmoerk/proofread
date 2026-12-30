# Desktops

`Super+P` checks the highlighted text, `Super+Shift+P` the whole input field, and
`Super+Alt+P` corrects the highlighted text [without asking](#quick-apply). With `Ctrl`, it is split into
[paragraphs](#paragraphs). All of them start
`proofread-desktop`, which has to do three things that every desktop handles differently:
copy the text, open the popup, and put the correction back into the same window.

## What works where

| Desktop | Replaces the text | Checks which window is active | Needs |
| --- | --- | --- | --- |
| Niri | yes | yes | `wtype`, `wl-clipboard` |
| Hyprland | yes | yes | `wtype`, `wl-clipboard` |
| Sway | yes | yes | `wtype`, `wl-clipboard` |
| KDE Plasma, Wayland | with `dotool` or `ydotool` | with `kdotool` | `wl-clipboard` |
| GNOME, Wayland | with `dotool` or `ydotool` | no | `xclip` (recommended) or `wl-clipboard` |
| Any desktop on X11 | yes | yes | `xdotool`, `xclip` |
| Other Wayland compositors | if they support `wtype` | no | `wtype`, `wl-clipboard` |

All of them also use `notify-send` (libnotify) for messages. `proofread setup` shows what
is missing on your desktop.

Niri, Hyprland and Sway are asked through their own socket (`NIRI_SOCKET`,
`HYPRLAND_INSTANCE_SIGNATURE` and `SWAYSOCK`), which takes less than a millisecond. If it
doesn't answer, `niri msg`, `hyprctl` or `swaymsg` do the same, only slower.

How far this is tested:

- **X11** (i3) and **Sway**: the whole way with the real programs.
- **Niri, Hyprland, GNOME**: the shortcut setup with the real programs (`niri validate`,
  `Hyprland --verify-config`, `gsettings`), everything else against stand-ins.
- **KDE Plasma**, `kdotool` and `dotool`: only against stand-ins.
- **`ydotool`**: the real client sends the right key codes, but they were never pressed in a
  real session.

## The three modes

**Replace.** `proofread-desktop` presses `Ctrl+C`, shows the popup, gives the focus back,
makes sure that the original window has it, and presses `Ctrl+V`. Then it restores what
was in the clipboard, but only in one format: copied files stay files, while formatted text
comes back without its formatting. If another window is active by then, nothing is typed: the
correction is copied and a notification says so.

If you were in another window while the popup was open, `proofread-desktop` first copies the
text once more. If something else is highlighted by now, for example because you switched to
another tab, the correction is only copied too.

**Replace without checking the window.** GNOME tells no program which window is active,
and neither does KDE without `kdotool`. The text is then copied with `Ctrl+Insert`, because
`Ctrl+C` would stop a program if the window is a terminal. The correction is only pasted if the popup
had the focus the whole time, because closing it gives the focus back to the window from
before. If you clicked anywhere else in between, it is copied instead. It also stays in
the clipboard, in case it didn't arrive.

**Copy (clipboard-safe).** Where no keys can be pressed, `proofread-desktop` takes the
highlighted text, or else the text you copied with `Ctrl+C`. The popup says that the
result will be copied: press `Enter`, then `Ctrl+V`. `"paste_mode": "clipboard-safe"` in
[config.json](config.md) always works like this.

The result is always only copied for:

- **Terminals**, because what the mouse highlights there can't be replaced. In zsh use
  `Ctrl+X p`, in Neovim the plugin.
- **Whole lines that nobody highlighted.** With nothing highlighted, VS Code and others copy
  the whole line on `Ctrl+C`. Pasting would add it a second time.
- **X11 apps on Niri, Hyprland and Sway**, because they misread the keys from `wtype`.
  `dotool` and `ydotool` don't have that problem.

## Quick apply

`Super+Alt+P` (`--mode quick`) is for text that you don't want to review. It works in the
background and leaves the focus where it is:

- If all changes are safe, it replaces the text and a notification says how many there were.
- If one is held back, such as a change in wording, or if there is a warning, the popup opens
  with the result.
- If there is nothing to correct, a notification says so.

You can go on working meanwhile. Before it pastes, it copies the text once more and
compares. If you have changed it, highlighted something else or switched to another window,
the correction is copied instead. Where the text can't be replaced, the correction is copied
as well.

## Paragraphs

`Super+Ctrl+P` (`--mode format`) splits the highlighted text into paragraphs.
`Super+Ctrl+Shift+P` (`--mode both`) corrects it first. Both always open the popup, where each
new paragraph is a change of its own. The popup of a normal check has a button for it, too:
`¶`, or the key `f`.

- Only blank lines between two sentences are added, or after a greeting. No word, number or
  punctuation mark can change, because nothing else of the model's answer is used.
- Lists, code blocks, quotes, tables, headings and indented lines stay as they are.
- A paragraph with less than 150 characters or three sentences is never split. If the whole
  text is that short, the model isn't even asked, and the popup has no button for it.
- `--mode both` asks the model twice, so it takes about twice as long.

## Passwords

- Windows of common password managers are never read, and neither are those in
  `blocked_apps`. That needs the window's name, so it doesn't work on GNOME, and on KDE
  only with `kdotool`.
- If the clipboard holds an entry that a password manager marked as secret, nothing is
  read or overwritten. This works on every desktop, except with `xsel` instead of `xclip`.
  `xsel` can't show the mark, so with it only the highlighted text is used.

## Setting up the shortcuts

```sh
proofread setup-keybinds            # show what to add
proofread setup-keybinds --apply    # add it
```

`--apply` writes a file of its own, such as `~/.config/sway/proofread.conf`. It asks
before it adds the one line to your main config that loads this file, and keeps a copy
(`config.before-proofread`). If the desktop then rejects the config, everything is put
back. You can run it again at any time.

To undo it, remove that line and the file.

### Niri

Needs Niri 25.11 or newer for `include`. The line has to stay at the end of `config.kdl`,
because it replaces earlier bindings. In Niri's default config, `Mod+Shift+P` turns the
monitors off.

### Hyprland

Writes `proofread.lua` if you have a `hyprland.lua` (0.55 or newer), else
`proofread.conf`. Earlier bindings of the three shortcuts are removed. In Hyprland's
example config, `Super+P` is `pseudo`.

### Sway

Run `swaymsg reload` afterwards.

### KDE Plasma

You have to add the shortcuts in System Settings:

1. System Settings → Keyboard → Shortcuts → Add New → Command or Script.
2. Enter `proofread-desktop --mode selection --settle-ms 200` and give it `Meta+P`.
3. `Meta+P` switches displays by default. Choose *Reassign* when Plasma asks.
4. Do the same with `--mode field` and `Meta+Shift+P`, and with `--mode quick` and
   `Meta+Alt+P`, `--mode format` and `Meta+Ctrl+P`, `--mode both` and `Meta+Ctrl+Shift+P`.

There is no command for this, because on Wayland the shortcuts live inside KWin. It reads
their file only at login and may write over changes.

`dotool` or `ydotool` let the text be replaced, see [below](#dotool-and-ydotool).
[`kdotool`](https://github.com/jinliu/kdotool) lets `proofread-desktop` check the window.

### GNOME

`--apply` adds three custom shortcuts with `gsettings`. `Super+P` switches displays by
default, so it asks before it takes that key away. The values from before are in
`~/.local/state/proofread/gnome-before-setup.json`. To undo it, delete the three shortcuts
in Settings → Keyboard, and run:

```sh
gsettings reset org.gnome.mutter.keybindings switch-monitor
```

Install `xclip`, although this is Wayland: on GNOME `wl-paste` needs the focus for a moment
and can hang. If a popup is already open, GNOME doesn't let it come to the front by itself.
Switch to it with `Alt+Tab`.

### X11 and other desktops

Bind these three commands in the settings of your desktop:

```sh
proofread-desktop --mode selection --settle-ms 200
proofread-desktop --mode field --settle-ms 200
proofread-desktop --mode quick --settle-ms 200
```

`--settle-ms` is the time you have to release the shortcut before `Ctrl+C` is pressed. For
a key without `Super`, such as a macro key, `25` is enough.

## dotool and ydotool

KWin and Mutter don't let programs press keys the way `wtype` does it. `dotool` and
`ydotool` go through the kernel instead and work everywhere.

**This is a permission to think about:** who may write to `/dev/uinput` can press any key
in any program, and so can every program you start. Without it you still have the copy mode.

[`dotool`](https://sr.ht/~geb/dotool/) is preferred. It needs no daemon, only write access
to `/dev/uinput`, usually through the group `input`. It assumes a US keyboard. With another
layout, set it in the environment of your session:

```sh
DOTOOL_XKB_LAYOUT=de
```

[`ydotool`](https://github.com/ReimuNotMoe/ydotool) 1.0 or newer needs its daemon
`ydotoold`. It is found through `YDOTOOL_SOCKET`, `$XDG_RUNTIME_DIR/.ydotool_socket` or
`/tmp/.ydotool_socket`. It presses key *positions*, so it only fits layouts that have `A`,
`C` and `V` where a US keyboard has them. German QWERTZ does, but Neo, Dvorak and AZERTY
don't.

## If something doesn't work

| What happens | What helps |
| --- | --- |
| Nothing at all | Run `proofread-desktop` in a terminal and read the message. The desktop may not find the program: use its full path in the shortcut. |
| "Kein Text gefunden" although text is highlighted | Raise `--settle-ms`, or release the shortcut faster. |
| The old clipboard content is pasted | Raise `clipboard_restore_delay_ms`. |
| The correction doesn't arrive | Raise `paste_delay_ms`. |
| The wrong desktop is detected | Set `desktop` in [config.json](config.md). |
| The popup is tiled | `proofread setup-keybinds` prints a rule that lets it float. Its window class is `org.proofread.popup`. |
