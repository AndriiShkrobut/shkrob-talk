# shkrob-talk

Local speech-to-text dictation tool for Linux and macOS. Runs entirely offline using [sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx) with Whisper, Moonshine, and Parakeet models. Features a floating overlay with animated waveform visualization and automatic clipboard paste.

## Requirements

- Python 3.10 or later
- Linux (Ubuntu/Debian 22.04+) or macOS
- A working microphone

### System dependencies

**Ubuntu/Debian (X11):**

```bash
sudo apt install xclip xdotool libportaudio2
```

**Ubuntu/Debian (Wayland/GNOME):**

```bash
sudo apt install wl-clipboard ydotool libportaudio2
```

`ydotool` requires access to `/dev/uinput`. Add a udev rule and add your user to the `input` group:

```bash
# Create udev rule for uinput
echo 'KERNEL=="uinput", GROUP="input", MODE="0660"' | sudo tee /etc/udev/rules.d/80-uinput.rules

# Add your user to the input group
sudo usermod -aG input "$USER"

# Reload udev rules and log out/in for group change to take effect
sudo udevadm control --reload-rules
sudo udevadm trigger
```

**macOS:**

```bash
brew install portaudio
```

`pbcopy` and `osascript` are built-in on macOS -- no additional clipboard tools needed.

## Installation

### From source

```bash
git clone <repository-url> /path/to/shkrob-talk
cd /path/to/shkrob-talk
pip install -e .
```

### Verify installation

```bash
shkrob-talk --help
```

If `shkrob-talk` is not found in your PATH, use `python -m shkrob_talk` instead in all commands below.

## Setup

Run the setup wizard to download the speech recognition model and check dependencies:

```bash
shkrob-talk setup
```

This will:

1. Check that system clipboard/paste tools are installed
2. Check that Python dependencies are importable
3. Download the default Whisper small model (~610 MB) and Silero VAD model (~0.6 MB)
4. Create a default config file at `~/.config/shkrob-talk/config.toml`

To re-download models (e.g., after corruption):

```bash
shkrob-talk setup --force
```

## Quick start

**Terminal 1** -- start the daemon:

```bash
shkrob-talk start
```

**Terminal 2** -- toggle recording:

```bash
shkrob-talk toggle    # start recording (overlay appears)
# speak...
shkrob-talk toggle    # stop recording, transcribe, paste into focused app
```

To run the daemon in the background:

```bash
shkrob-talk start -d
```

## Keyboard shortcut

For hands-free use, bind a system keyboard shortcut to `shkrob-talk toggle`. The daemon auto-starts on first toggle if not already running.

### GNOME (Ubuntu)

```bash
# Bind Shift+Space to toggle recording
SCHEMA="org.gnome.settings-daemon.plugins.media-keys.custom-keybinding"
PATH_KEY="/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/shkrob-talk/"

gsettings set org.gnome.settings-daemon.plugins.media-keys custom-keybindings \
  "['/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/shkrob-talk/']"

gsettings set "$SCHEMA:$PATH_KEY" name "shkrob-talk toggle"
gsettings set "$SCHEMA:$PATH_KEY" command "python -m shkrob_talk toggle"
gsettings set "$SCHEMA:$PATH_KEY" binding "<Shift>space"
```

Replace `python -m shkrob_talk` with the full path to your `python` binary if you are using asdf, pyenv, or a similar version manager (e.g., `~/.asdf/shims/python -m shkrob_talk`).

**To unbind:**

```bash
gsettings set org.gnome.settings-daemon.plugins.media-keys custom-keybindings "[]"
```

### macOS

System Settings > Keyboard > Keyboard Shortcuts > App Shortcuts. Add a shortcut that runs `shkrob-talk toggle`.

Alternatively, create an Automator Quick Action that runs the command, then assign a shortcut to it in System Settings.

### KDE

System Settings > Shortcuts > Custom Shortcuts. Add a new command shortcut pointing to `shkrob-talk toggle`.

## CLI reference

| Command | Description |
|---|---|
| `shkrob-talk start` | Start the daemon in the foreground |
| `shkrob-talk start -d` | Start the daemon in the background (daemonize) |
| `shkrob-talk toggle` | Toggle recording on/off. Auto-starts daemon if needed |
| `shkrob-talk cancel` | Cancel recording without transcribing |
| `shkrob-talk stop` | Stop the daemon |
| `shkrob-talk status` | Show daemon state (idle/recording/transcribing) and model |
| `shkrob-talk setup` | Download models and check system dependencies |
| `shkrob-talk setup --force` | Re-download models even if already present |
| `shkrob-talk config` | Print current config file contents |
| `shkrob-talk config set <key> <value>` | Set a config value (e.g., `behavior.auto_paste false`) |
| `shkrob-talk config edit` | Open config file in `$EDITOR` |

All commands accept `-v` / `--verbose` before the subcommand for debug logging:

```bash
shkrob-talk -v start
```

## Configuration

Config file location:

- **Linux:** `~/.config/shkrob-talk/config.toml`
- **macOS:** `~/Library/Application Support/shkrob-talk/config.toml`

Created automatically by `shkrob-talk setup`. All values have defaults -- the config file is optional.

### `[model]` -- Speech recognition model

| Key | Type | Default | Description |
|---|---|---|---|
| `name` | string | `"whisper-small"` | Model to use. See [Available models](#available-models) |
| `language` | string | `"auto"` | Language for transcription. `"auto"` = auto-detect (Whisper multilingual only). `"en"` = English. `"uk"` = Ukrainian. Other Whisper language codes also accepted |
| `path` | string | *(none)* | Override path to a custom model directory. Bypasses the built-in model registry |

### `[audio]` -- Microphone input

| Key | Type | Default | Description |
|---|---|---|---|
| `device` | string | `"default"` | Audio input device. `"default"` uses the system default microphone. Set to a device name or index to use a specific microphone (list devices with `python -c "import sounddevice; print(sounddevice.query_devices())"`) |
| `sample_rate` | integer | `16000` | Audio sample rate in Hz. All models expect 16000 Hz. Only change if your microphone doesn't support 16 kHz (sounddevice will resample automatically) |

### `[vad]` -- Voice Activity Detection

Controls how the Silero VAD model detects speech boundaries in the audio stream.

| Key | Type | Default | Range | Description |
|---|---|---|---|---|
| `threshold` | float | `0.5` | 0.0--1.0 | Speech detection sensitivity. Lower = more sensitive (catches quieter speech but may trigger on noise). Higher = less sensitive (requires louder speech) |
| `min_silence_duration` | float | `0.5` | seconds | Minimum silence duration to end a speech segment. Shorter = faster response but may split mid-sentence pauses. Longer = more tolerant of pauses |
| `min_speech_duration` | float | `0.25` | seconds | Minimum speech duration to count as a valid segment. Filters out short clicks and noise bursts |
| `max_speech_duration` | float | `30` | seconds | Maximum speech segment length before forced split. Prevents memory buildup on very long utterances |

### `[behavior]` -- Recording and paste behavior

| Key | Type | Default | Options | Description |
|---|---|---|---|---|
| `auto_paste` | boolean | `true` | | Automatically paste transcribed text into the focused application after transcription. When `false`, text is copied to clipboard only |
| `auto_stop` | boolean | `true` | | Automatically stop recording after prolonged silence |
| `auto_stop_silence` | float | `5.0` | seconds | Duration of continuous silence before auto-stop triggers. Only applies when `auto_stop = true` |

### `[overlay]` -- Visual overlay widget

| Key | Type | Default | Options | Description |
|---|---|---|---|---|
| `enabled` | boolean | `true` | | Show the floating pill overlay during recording/transcription. Set to `false` for a fully headless experience (audio feedback still works) |
| `position` | string | `"top"` | `"top"`, `"bottom"` | Screen position of the overlay pill |
| `size` | string | `"normal"` | `"normal"`, `"small"` | Overlay size. Pill width adjusts dynamically to fit bars and cancel button |
| `opacity` | float | `0.9` | 0.0--1.0 | Background opacity of the pill. 1.0 = fully opaque, 0.0 = fully transparent |
| `background_color` | string | `"#000000"` | | Hex color for the pill background |
| `color` | string | `"#ffffff"` | | Hex color for bars, dots, and cancel button |

### `[sounds]` -- Audio feedback

| Key | Type | Default | Description |
|---|---|---|---|
| `enabled` | boolean | `true` | Play beep sounds on recording start/stop |
| `start` | string | `"default"` | Path to an audio file (WAV, OGG, MP3, FLAC, and more) for the recording-start sound. Playback is capped at 500ms. `"default"` uses the bundled ascending beep |
| `stop` | string | `"default"` | Path to an audio file (WAV, OGG, MP3, FLAC, and more) for the recording-stop sound. Playback is capped at 500ms. `"default"` uses the bundled descending beep |

### Example config

```toml
[model]
name = "whisper-small"
language = "auto"

[audio]
device = "default"
sample_rate = 16000

[vad]
threshold = 0.5
min_silence_duration = 0.5
min_speech_duration = 0.25
max_speech_duration = 30

[behavior]
auto_paste = true
auto_stop = true
auto_stop_silence = 5.0

[overlay]
enabled = true
position = "top"
opacity = 0.9
background_color = "#000000"
color = "#ffffff"

[sounds]
enabled = true
start = "default"
stop = "default"
```

## Available models

All models are downloaded from [sherpa-onnx releases](https://github.com/k2-fsa/sherpa-onnx/releases/tag/asr-models) and stored in `~/.local/share/shkrob-talk/models/` (Linux) or `~/Library/Application Support/shkrob-talk/models/` (macOS).

| Name | Size | Languages | Speed (5s audio) | Accuracy | Best for |
|---|---|---|---|---|---|
| `whisper-small` | 610 MB | Multilingual (auto-detect EN/UK/100+) | ~1s | High (3.4% WER) | Default. Best accuracy with auto language detection |
| `whisper-base` | 198 MB | Multilingual | ~0.4s | Good (5.2% WER) | Faster alternative with decent accuracy |
| `whisper-tiny` | 111 MB | Multilingual | ~0.2s | Fair (7.7% WER) | Fastest Whisper, lower accuracy |
| `whisper-small-en` | 606 MB | English only | ~1s | High (3.4% WER) | English only, slightly faster than multilingual |
| `parakeet-tdt-v3` | 465 MB | Multilingual | ~0.6s | High (6.05% WER) | Fast with good accuracy, supports EN+UK |
| `moonshine-base-en` | 239 MB | English only | ~0.1s | Good (~7% WER) | Near-instant transcription, English only |
| `moonshine-base-uk` | 106 MB | Ukrainian only | ~0.1s | Good | Near-instant transcription, Ukrainian only |
| `moonshine-base` | *(alias)* | | | | Alias for `moonshine-base-en` |

To switch models:

```bash
shkrob-talk config set model.name whisper-base
shkrob-talk setup    # downloads the new model if needed
```

When using Moonshine models, set the language explicitly:

```bash
shkrob-talk config set model.name moonshine-base-en
shkrob-talk config set model.language en
```

## How it works

1. The **daemon** starts a Qt event loop (for the overlay) and opens a Unix socket for IPC
2. On **toggle**, the audio capture starts (via sounddevice/PortAudio)
3. Audio samples are fed through **Silero VAD** to detect speech segments
4. Each completed speech segment is transcribed by the **Whisper/Moonshine/Parakeet** model (via sherpa-onnx)
5. On **toggle**, any remaining audio is flushed through VAD and transcribed
6. Text is delivered via `ydotool type` (short text) or clipboard paste (long text), and copied to Qt clipboard as backup
7. The **overlay pill** shows a scrolling real-time waveform during recording, pulsing dots during transcription, and a clickable cancel button

## Data locations

| What | Linux | macOS |
|---|---|---|
| Config | `~/.config/shkrob-talk/config.toml` | `~/Library/Application Support/shkrob-talk/config.toml` |
| Models | `~/.local/share/shkrob-talk/models/` | `~/Library/Application Support/shkrob-talk/models/` |
| Socket | `$XDG_RUNTIME_DIR/shkrob-talk/daemon.sock` | `$TMPDIR/shkrob-talk/daemon.sock` |
| PID file | `$XDG_RUNTIME_DIR/shkrob-talk/daemon.pid` | `$TMPDIR/shkrob-talk/daemon.pid` |

## Troubleshooting

### "Daemon not running (socket not found)"

The daemon isn't started. Run `shkrob-talk start` in a terminal, or use `shkrob-talk toggle` which auto-starts it.

### "Model not downloaded"

Run `shkrob-talk setup` to download the model.

### Overlay doesn't appear on Wayland

The overlay uses XWayland on GNOME Wayland (sets `QT_QPA_PLATFORM=xcb` automatically). If the overlay still doesn't appear, check that XWayland is available: `echo $DISPLAY` should show `:0` or similar.

### Paste doesn't work

Check that the paste tool is installed:
- X11: `xdotool` (`sudo apt install xdotool`)
- Wayland: `ydotool` (`sudo apt install ydotool`). See [System dependencies](#system-dependencies) for setup
- macOS: works out of the box via `osascript`

On GNOME Wayland, `wtype` does not work (the compositor doesn't support the virtual keyboard protocol). Use `ydotool` instead.

To set up `ydotool`:

```bash
sudo apt install ydotool
sudo usermod -aG input "$USER"
echo 'KERNEL=="uinput", GROUP="input", MODE="0660"' | sudo tee /etc/udev/rules.d/80-uinput.rules
sudo udevadm control --reload-rules
sudo udevadm trigger
# Log out and back in for group changes to take effect
```

You can disable auto-paste and paste manually with Ctrl+V:

```bash
shkrob-talk config set behavior.auto_paste false
```

### No audio / wrong microphone

List available audio devices:

```bash
python -c "import sounddevice; print(sounddevice.query_devices())"
```

Set the desired device by name or index:

```bash
shkrob-talk config set audio.device "USB Microphone"
```

### High CPU usage during transcription

Switch to a smaller model:

```bash
shkrob-talk config set model.name whisper-tiny
shkrob-talk setup
```

Or use Moonshine for near-instant transcription:

```bash
shkrob-talk config set model.name moonshine-base-en
shkrob-talk config set model.language en
shkrob-talk setup
```

### Transcription cuts off mid-sentence

Increase the silence duration threshold so VAD waits longer before splitting:

```bash
shkrob-talk config set vad.min_silence_duration 1.0
```

### Auto-stop triggers too early / too late

Adjust the silence threshold for auto-stop:

```bash
shkrob-talk config set behavior.auto_stop_silence 5.0
```

Or disable auto-stop entirely:

```bash
shkrob-talk config set behavior.auto_stop false
```
