# Configuration

`proofread` reads one JSON file:

```
$XDG_CONFIG_HOME/proofread/config.json    (usually ~/.config/proofread/config.json)
```

`proofread setup` writes it for you. `PROOFREAD_CONFIG` or `--config FILE` can point to
another file. Without a file, `proofread` expects the `proofread-llm` service of the
NixOS module on `http://127.0.0.1:18475/v1`.

`proofread --check-health` shows which servers answer, and names mistakes in the file.

## Example

```json
{
  "endpoints": [
    {
      "name": "ollama",
      "base_url": "http://127.0.0.1:11434/v1",
      "model": "gemma4:e2b"
    }
  ],
  "prompt_preset": "de-en",
  "desktop": "auto",
  "paste_mode": "auto"
}
```

## Settings

| Key | Default | Meaning |
| --- | --- | --- |
| `endpoints` | the local service | servers to ask, see [below](#servers) |
| `prompt_preset` | `"de-en"` | `"de-en"`: German with English technical terms, `"de"`: German, `"en"`: English, `"custom"`: your own instruction |
| `system_prompt` | – | the instruction for `"custom"` |
| `system_prompt_file` | – | a text file with the instruction, if `system_prompt` is empty |
| `ui_language` | `"auto"` | language of the popup: `"de"`, `"en"`, or `"auto"` for the one of your system, see [below](#language-of-the-popup) |
| `desktop` | `"auto"` | `"niri"`, `"hyprland"`, `"sway"`, `"kde"`, `"gnome"` or `"x11"`, if the detection is wrong |
| `paste_mode` | `"auto"` | how the corrected text gets back, see [below](#replacing-or-copying) |
| `blocked_apps` | `[]` | more apps to leave alone, as parts of their window class. Common password managers are always blocked. |
| `max_input_chars` | `3500` | longer texts are refused |
| `request_timeout_s` | `30` | upper limit for every endpoint's `timeout_s` |
| `paste_delay_ms` | `120` | wait before pasting. With the default, it is only 40 ms where `proofread` can see that the window has the focus. Any other value counts everywhere, but at least 40. Raise it if the text sometimes doesn't arrive. |
| `clipboard_restore_delay_ms` | `250` | wait after pasting, before the old clipboard content comes back. Raise it if the old content is pasted instead of the correction. |

An empty value or `null` means the default. Unknown keys are ignored.

### Replacing or copying

- `"auto"`: replace the text where that is possible and safe. Everywhere else, copy the
  corrected text and say so in the popup. [desktops.md](desktops.md) lists what works where.
- `"clipboard-safe"`: never press any keys. Take the highlighted text, or else what you
  copied, and copy the result.
- `"type"`: like `"auto"`, but stop with an explanation where no keys can be pressed.

### Your own instruction

```json
{
  "prompt_preset": "custom",
  "system_prompt_file": "~/.config/proofread/prompt.txt"
}
```

Keep it short and tell the model to return only the corrected text. The server keeps the
instruction in its cache, so only the first request after a server start has to read it.
Changes in wording stay switched off in the popup whatever the instruction says, because
that check doesn't depend on the model.

The presets only change what the model is told. The language of the popup is a setting of
its own.

### Language of the popup

```json
{
  "ui_language": "en"
}
```

`"auto"` takes the first of `LC_ALL`, `LC_MESSAGES` and `LANG` that is set. If that is neither
German nor English, the popup is in German. The setting has nothing to do with the language of
your texts, which is `prompt_preset`. The notifications, and what the programs print in a
terminal, are always in German.

## Your own words

`proofread` leaves the words in your personal dictionary alone:

```
$XDG_CONFIG_HOME/proofread/dictionary.txt    (usually ~/.config/proofread/dictionary.txt)
```

Press `i` in the popup to add the original word of the selected change, or edit the file. It
has one word per line, and lines that start with `#` are comments:

```
# Names
Meier
foobr
```

Upper and lower case don't matter: `foobr` also covers `Foobr`. Each form of a word needs a line
of its own. The file stays on your computer, and the model isn't told about it.

## Guided model setup

```sh
proofread setup-models --dry-run                    # only shows the steps
proofread setup-models                              # Ollama with gemma4:e2b
proofread setup-models --backend gguf --variant e4b # the weights for llama-server
```

It asks before it installs, downloads or writes anything. Without a terminal the answer is no,
unless you pass `--yes`.

| Option | Meaning |
| --- | --- |
| `--backend ollama` | the default. Offers to install Ollama (`winget`, Homebrew or Ollama's own script; on NixOS it only shows the option) and to pull the model. |
| `--backend gguf` | downloads the weights that [`scripts/pins.env`](../scripts/pins.env) names, continues an interrupted download, checks the SHA-256, and prints the `llama-server` command for `127.0.0.1:18478`. You start that server yourself. |
| `--variant e2b`, `e4b` | the size of Gemma 4, for both backends |
| `--model NAME` | another model of Ollama |
| `--gguf-dir DIR` | by default `%LOCALAPPDATA%\proofread\models`, `~/Library/Application Support/proofread/models` or `$XDG_DATA_HOME/proofread/models` |
| `--config FILE`, `--no-config` | another `config.json`, or none |

The new server becomes the first of the `endpoints`. Your other servers stay behind it as
fallbacks, all other settings stay too, and the old file is kept as `config.json.bak`. A
`config.json` from Home Manager is left alone. The exit code is `0` when everything is done, `1` if
steps are left, and `2` after an error.

From a checkout, [`scripts/setup-models.sh`](../scripts/setup-models.sh) (Linux, macOS) and
[`scripts/install-windows.ps1`](../scripts/install-windows.ps1) with `-SetupModels` do the same.

## Servers

Any server with an OpenAI-compatible `/v1/chat/completions` works. With several entries,
`proofread` first asks which ones are up (`health_timeout_s` each) and takes the first one
that is.

| Key | Default | Meaning |
| --- | --- | --- |
| `base_url` | required | address including `/v1` |
| `model` | `"proofread"` | the name of the model on that server |
| `name` | the address | shown in messages |
| `api_key` | – | the key itself. Better use a file. |
| `api_key_file` | – | a file that contains only the key |
| `timeout_s` | `20` | how long the server may stay silent. Long answers may take longer. |
| `health_timeout_s` | `0.6` | how long the check may take. Raise it for servers on the internet. |
| `disable_thinking` | `true` | ask the model not to think first, which would take seconds, see [below](#thinking) |
| `on_demand` | `false` | the server starts with the first request, so never wake it just to check it. `timeout_s` is then `45` by default. |
| `ready_file` | – | for `on_demand`: send nothing before this file exists |

These describe the state of the `proofread-llm` service, so that the popup can say why
nothing answers. The NixOS module and the installer fill them in:

| Key | Meaning |
| --- | --- |
| `off_file` | exists while the service is switched off |
| `weights_file` | the model file; next to it, `<name>.part` is a running download |
| `weights_bytes` | its full size, for the progress |
| `backend_file` | exists while the service runs; `cpu-fallback` in it means that the GPU didn't work |

They also protect your texts. While the service is off, any user of the computer could
listen on its port. So nothing is sent, not even the key, if one of these files says that
the service isn't running. With `backend_file`, the program on the port must also belong to
the user who runs the service, to you, or to root.

### Local service

What the NixOS module sets up. The key file is readable for the users in `allowedUsers`.

```json
{
  "endpoints": [
    {
      "name": "local-proofread",
      "base_url": "http://127.0.0.1:18475/v1",
      "model": "proofread",
      "api_key_file": "/var/lib/proofread-llm/api-key",
      "off_file": "/var/lib/proofread-llm.off",
      "backend_file": "/run/proofread-llm/backend"
    }
  ]
}
```

### Ollama

```sh
ollama pull gemma4:e2b
proofread setup --endpoint ollama
```

```json
{
  "endpoints": [
    { "name": "ollama", "base_url": "http://127.0.0.1:11434/v1", "model": "gemma4:e2b" }
  ]
}
```

Ollama unloads a model after a few idle minutes, so the first check after a break takes
longer. `OLLAMA_KEEP_ALIVE=-1` in the environment of the Ollama server keeps it loaded. If
the popup reports a timeout, raise `timeout_s`.

`proofread` needs a context of 4096 tokens. Ollama takes more on large graphics cards, which only
costs memory here. `OLLAMA_CONTEXT_LENGTH=4096` in the server's environment sets it.

### LM Studio

Start the server in LM Studio, load a model, and use the name that
`curl http://127.0.0.1:1234/v1/models` shows.

```json
{
  "endpoints": [
    { "name": "lm-studio", "base_url": "http://127.0.0.1:1234/v1", "model": "google/gemma-4-e2b" }
  ]
}
```

### vLLM or a remote server

```json
{
  "endpoints": [
    {
      "name": "remote",
      "base_url": "https://llm.example.org/v1",
      "model": "gemma-4-e2b",
      "api_key_file": "~/.config/proofread/remote-key",
      "timeout_s": 40,
      "health_timeout_s": 3
    },
    { "name": "ollama", "base_url": "http://127.0.0.1:11434/v1", "model": "gemma4:e2b" }
  ]
}
```

Your texts then leave this computer. Use `https`: over `http` both the texts and the key
can be read on the way. The key is only ever sent to the configured address, because
redirects aren't followed and proxy settings are ignored.

`proofread` sends a few extra parameters that save time with llama-server, vLLM and
Ollama. If a server rejects them, it asks again without them.

### Thinking

Many models can think before they answer. For corrections that only costs time, and the thoughts
count towards the length limit of the answer. With `disable_thinking` (the default), each request
therefore has two switches, because no single one works everywhere:

| | `"reasoning_effort": "none"` | `"chat_template_kwargs": {"enable_thinking": false}` |
| --- | --- | --- |
| **Ollama** | turns thinking off, from 0.12.4 on | ignored, without an error |
| **llama-server** | turns thinking off in current versions | turns thinking off |
| **vLLM** | turns thinking off in current versions | turns thinking off |

- Ollama's own switch, `"think": false`, belongs to its `/api/chat`. `proofread` only uses
  `/v1/chat/completions`, which every server has, and there `reasoning_effort` is translated to it.
- A server that rejects a parameter is asked again, first without `reasoning_effort`, then without
  any extras. Thinking may then be on. Ollama 0.12.3 is such a case: it knows
  `reasoning_effort`, but not `"none"`.
- Some models can't stop. For GPT-OSS, Ollama turns `"none"` into `"low"`. `proofread` never uses the
  thoughts as text, but if they use up the limit, it says that the answer was cut off. Choose
  another model then.
- Models that can't think accept `"none"` in Ollama.
- `"disable_thinking": false` sends neither switch, so the server decides. In Ollama, most models
  that can think then do; Gemma 4 doesn't in current versions.

## Environment variables

`PROOFREAD_BASE_URL` and those that belong to it replace the servers from the file. All other
settings stay.

| Variable | Meaning |
| --- | --- |
| `PROOFREAD_BASE_URL` | address including `/v1`; the other variables only count together with it |
| `PROOFREAD_MODEL` | name of the model (default `proofread`) |
| `PROOFREAD_API_KEY`, `PROOFREAD_API_KEY_FILE` | the key, or a file with it |
| `PROOFREAD_TIMEOUT` | like `timeout_s` (default `25`) |
| `PROOFREAD_DISABLE_THINKING` | `0` lets the model think first |
| `PROOFREAD_OFF_FILE`, `PROOFREAD_WEIGHTS_FILE`, `PROOFREAD_BACKEND_FILE` | like `off_file`, `weights_file` and `backend_file`. The service sets them for its `proofread --warm-up`. |
| `PROOFREAD_CONFIG` | path of `config.json` |
| `PROOFREAD_NO_DAEMON` | `1`: don't use a running `proofread-daemon` |
| `GSK_RENDERER` | how GTK draws the popup (default `cairo`, which leaves the GPU to the model) |

For the zsh widget, `PROOFREAD_POPUP` can name another command than `proofread-popup`.

## Programs and exit codes

| Program | Reads | Writes | Exit code |
| --- | --- | --- | --- |
| `proofread [TEXT]` | the arguments or stdin | the text with all safe changes | `0` done, `1` error, `2` too long |
| `proofread-popup` | stdin | the text you accepted | `0` changed, `3` unchanged or cancelled, `1` error (the reason is on stderr) |
| `proofread-desktop` | the active window | the active window or the clipboard | `0` done or refused for safety, `1` error (shown as a notification) |
| `proofread-daemon` | requests on a socket that only you can open | the answers | `0` stopped, `1` error, such as when it runs already |

`proofread-wayland` is another name for `proofread-desktop`.

`proofread-desktop --mode` takes `selection`, `field`, `clipboard`, `quick`, `format` or `both`, see
[desktops.md](desktops.md#quick-apply). `proofread --format` only splits the text into
[paragraphs](desktops.md#paragraphs), and `proofread --both` corrects it as well. `proofread-daemon --status` says whether the daemon runs, with
exit code `0` or `1`, and `--stop` ends it. Its socket is `$XDG_RUNTIME_DIR/proofread-daemon.sock`.
`proofread-desktop` and `proofread` use the daemon if it runs, and otherwise do the work
themselves. `proofread-popup`, and so zsh and `:Proofread`, never uses it.
