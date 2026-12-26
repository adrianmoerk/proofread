# Windows helper (experimental)

A small script that corrects the text in the clipboard. It uses the same client and the
same safety check as the Linux version, but has no popup.

**Not tested on a real Windows computer yet.** The tests only cover the part that doesn't
depend on Windows. Reports are welcome.

## Setup

1. Install [Python 3.11](https://www.python.org/downloads/windows/) or newer (with tcl/tk,
   which is the default) and [Ollama](https://ollama.com/download/windows).
2. Get the model: `ollama pull gemma4:e2b`
3. Save this as `%USERPROFILE%\.config\proofread\config.json`:

   ```json
   {
     "endpoints": [
       { "name": "ollama", "base_url": "http://127.0.0.1:11434/v1", "model": "gemma4:e2b" }
     ],
     "prompt_preset": "de-en"
   }
   ```

4. Start it from a copy of this repository: `py contrib\windows\proofread_windows.py`

A `llama-server.exe` works too, with its own address in `base_url`. The other settings are
in [docs/config.md](../../docs/config.md); those about desktops and pasting don't apply.

## Use

1. Copy text with `Ctrl+C`.
2. Press `Ctrl+Alt+P` and wait for the sound.
3. Paste with `Ctrl+V`.

Capitalization, punctuation and typos are corrected. Changes in wording are left out,
because there is no popup to review them. Entries that a password manager marks as secret
aren't read.
