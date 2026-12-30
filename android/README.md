# Android

Select text in any app, tap **Proofread** in the toolbar above it, and review the corrections
before they replace your text. The model runs on a server that you choose, such as your
computer at home.

Works on Android 8.0 or newer, with **FUTO Keyboard** and every other keyboard.

## Install

1. Get `proofread-release.apk` from the [releases](https://github.com/adrianmoerk/proofread/releases),
   or from the latest run of
   [`build-android.yml`](../.github/workflows/build-android.yml) under *Actions* (needs a GitHub
   login). `proofread-release.apk.sha256` is its checksum.
2. Open it on the phone and allow your browser or file manager to install apps.
3. Open **proofread**, go to *Settings*, enter your [server](#connect-to-a-server), and tap
   *Test connection*.

Unless a release keystore is configured in GitHub Secrets (`ANDROID_KEYSTORE_BASE64`,
`ANDROID_KEYSTORE_PASSWORD`, `ANDROID_KEY_ALIAS`, `ANDROID_KEY_PASSWORD`), CI signs the release
build with a fresh debug key per run, so updating across CI runs requires uninstalling the old
version first (which deletes settings and dictionary). Builds signed with the same key install
cleanly over each other.

## Use it with FUTO Keyboard

There is nothing to set up in the keyboard. The entry comes from Android itself
(`ACTION_PROCESS_TEXT`):

1. Select text, for example with a long press and then *Select all*.
2. Tap **Proofread** (**Schreibprüfung** on a German phone) in the toolbar above the text. It is
   often behind ⋮.
3. Review the changes, then tap *Apply*. The selected text is replaced.

| If … | then |
| --- | --- |
| the text can't be edited, such as a message you received | the correction is copied instead |
| an app has its own toolbar without the entry | share the text to **Proofread**, then copy or share the result |
| an app ignores the corrected text | tap *Copy* in the review and paste it |

Bold text, links and other formatting in the selection are lost, because Android only passes plain
text back in.

In the review, every change can be switched on and off. Tap one to see why it is on or off, to type
your own wording, or to ignore the word and add it to your dictionary. Changes in wording, numbers,
links, paths and code start switched off, by the same rules as on the desktop. One difference:
Android has no word list to look things up in, so the swap of one real word for a similar one
(“adapt” → “adopt”) can start switched on.

The app also has a field to paste text into, the personal dictionary, and settings for the language
of your texts and of the app.

## Connect to a server

Any OpenAI-compatible server works. The address usually ends in `/v1`, and that is added if you
leave the path out.

| Server | Address | Model |
| --- | --- | --- |
| Ollama | `http://192.168.1.10:11434/v1` | `gemma4:e2b` |
| LM Studio | `http://192.168.1.10:1234/v1` | the name that *Test connection* shows |
| `proofread-llm`, through Tailscale | `https://my-pc.my-tailnet.ts.net/v1` | `proofread` |

Most servers only listen to their own computer at first, so they have to be opened to the phone:

- **`proofread-llm`** always listens on `127.0.0.1` only. With [Tailscale](https://tailscale.com) on
  the computer and the phone, this makes it reachable for your own devices, with https:

  ```sh
  tailscale serve --bg 18475
  tailscale serve status # shows the address
  ```

  Enter the content of `/var/lib/proofread-llm/api-key` (NixOS) or
  `~/.local/state/proofread-llm/api-key` (installer) as API key. If you changed the port, use yours.
- **Ollama:** set `OLLAMA_HOST=0.0.0.0` in the environment of its server. It asks nobody for a
  password, so everyone in the network can then use it. The computer's Tailscale address instead of
  `0.0.0.0` limits it to your own devices.
- **LM Studio:** turn on *Serve on Local Network* in the settings of its server.

The firewall of the computer may also have to allow the port. *Never* forward it to the internet.

Over `http`, others in the same network can read your texts and the API key. That is all right at
home if you trust everyone there. Elsewhere, use Tailscale or `https`.

If the first check after a break runs into a timeout, the server is loading its model. Raise the
timeout in the settings, or [keep the model loaded](../docs/config.md#ollama).

## Without a computer

The app has no built-in model yet. A server on the phone works like any other, for example
llama.cpp in Termux, with `http://127.0.0.1:8080/v1` as address. This is **not tested**, and:

- Gemma 4 E2B needs about 3 GB of free memory, so expect to need a phone with at least 8 GB. With
  less, Android closes the server or your other apps.
- A phone is slower than a computer, gets warm, and uses a lot of battery.
- Android stops programs in the background, unless you exclude Termux from battery optimization.

[docs/hardware.md](../docs/hardware.md) says more about the model.

## Privacy

- The text only goes to the address in the settings. The app follows no redirects, ignores proxies,
  has no analytics, and keeps no history.
- The API key and your dictionary are stored inside the app, and are left out of backups and
  transfers to a new phone.
- The only permission is internet access.

## Build

You need JDK 17 or newer, Gradle 8.11.1 and the Android SDK (platform 35, build tools 35.0.0), with
`ANDROID_HOME` pointing to it. Android Studio can also open this folder.

```sh
gradle -p android testDebugUnitTest assembleRelease
adb install android/app/build/outputs/apk/release/app-release.apk
```

On NixOS, Gradle can't run the `aapt2` that it downloads. Use the one of your SDK:
`-Pandroid.aapt2FromMavenOverride=$ANDROID_HOME/build-tools/35.0.0/aapt2`.

| | |
| --- | --- |
| [`core/DiffGuard.kt`](app/src/main/java/org/proofread/android/core/DiffGuard.kt) | port of [`diff_guard.py`](../src/proofread/diff_guard.py). Change both together. |
| [`core/Prompts.kt`](app/src/main/java/org/proofread/android/core/Prompts.kt) | the same bytes as [`prompts.py`](../src/proofread/prompts.py), checked by a test |
| [`core/ReviewState.kt`](app/src/main/java/org/proofread/android/core/ReviewState.kt) | the review without its UI, as in [`popup.py`](../src/proofread/popup.py) |
| [`core/ProofreadClient.kt`](app/src/main/java/org/proofread/android/core/ProofreadClient.kt) | requests to the server, one paragraph at a time |
| [`ui/`](app/src/main/java/org/proofread/android/ui) | the screens, in Jetpack Compose |
