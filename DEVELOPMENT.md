# shkrob-talk — Developer Documentation

## Architecture overview

shkrob-talk is a single-process Python application that runs as a daemon. It combines a Qt event loop (for the overlay GUI), an audio capture thread (sounddevice), and a Unix socket IPC server (for CLI commands) in one process.

```
┌─────────────────────────────────────────────────────────────┐
│  Daemon (daemon.py) — state machine + orchestration         │
│                                                             │
│  ┌────────────┐   ┌──────────┐   ┌───────────────────────┐ │
│  │ AudioCapture│──>│ STTEngine│──>│ Clipboard + paste     │ │
│  │ (audio.py)  │   │ (stt.py) │   │ (clipboard.py)        │ │
│  │ sounddevice │   │ VAD +    │   │ wl-copy/xclip/pbcopy  │ │
│  │ callback    │   │ Whisper/ │   │ + wtype/xdotool/      │ │
│  │ thread      │   │ Moonshine│   │   osascript            │ │
│  └──────┬─────┘   └──────────┘   └───────────────────────┘ │
│         │ RMS                                               │
│  ┌──────▼──────┐   ┌──────────┐                             │
│  │ Overlay     │   │ IPCServer│◀── Unix socket ◀── CLI      │
│  │ (overlay.py)│   │ (ipc.py) │                             │
│  │ PySide6/Qt6 │   │ JSON     │                             │
│  │ event loop  │   │ protocol │                             │
│  └─────────────┘   └──────────┘                             │
└─────────────────────────────────────────────────────────────┘
```

### Threading model

- **Main thread**: Qt event loop (`QApplication.exec()`). Owns the overlay widget, handles QTimer-based auto-stop checks, and processes IPC responses.
- **Audio thread**: Created by sounddevice. Calls `AudioCapture._callback()` ~20 times/second (50ms blocks). The callback feeds samples to `STTEngine.feed_audio()` under `_stt_lock` and pushes RMS levels to the overlay.
- **IPC thread**: Created by `IPCServer`. Accepts connections on the Unix socket, deserializes JSON, calls `Daemon._handle_command()`, and sends back the JSON response.

The STT engine is protected by `_stt_lock` (threading.Lock) because both the audio thread (via `feed_audio`) and the IPC thread (via `flush` during `_finish_recording`) access it.

### State machine

The daemon has three states, defined in `DaemonState`:

```
   toggle/record           toggle/finish
IDLE ──────────> RECORDING ──────────> TRANSCRIBING ──> IDLE
                    │                                     ▲
                    └── auto-stop (silence timeout) ──────┘
```

- **IDLE**: Daemon running, audio stopped, overlay hidden, waiting for commands.
- **RECORDING**: Audio capture active, VAD processing, overlay showing waveform bars. Speech segments are transcribed as they complete.
- **TRANSCRIBING**: Audio stopped, final VAD flush in progress, overlay showing pulsing dots. After transcription, text goes to clipboard/paste, then returns to IDLE.

## Module reference

### `cli.py` — Command-line interface

Click-based CLI with subcommands. Entry point registered as `shkrob-talk` in `pyproject.toml`. Each command either starts the daemon directly or sends a message to a running daemon via `ipc.send_command()`.

The `toggle` command auto-starts the daemon if it's not running, by spawning `python -m shkrob_talk start` as a detached subprocess and polling the socket for up to 5 seconds.

### `daemon.py` — Core orchestration

The `Daemon` class creates and owns all other components. Key methods:

- `run()`: Initializes everything (STT engine, audio capture, overlay, IPC server) and enters the Qt event loop. Sets up signal handlers for SIGTERM/SIGINT.
- `_handle_command(request)`: IPC dispatch. Routes `toggle`, `record`, `finish`, `stop`, `status` to internal methods.
- `_start_recording()`: Resets state, starts audio capture, shows overlay, plays start sound.
- `_finish_recording()`: Stops audio, flushes VAD, transcribes remaining audio, copies text to clipboard, pastes, hides overlay, plays stop sound.
- `_on_audio(samples)`: Called from the audio thread. Feeds samples to `STTEngine.feed_audio()` and tracks silence duration for auto-stop.
- `_check_auto_stop()`: Called every 500ms by a QTimer. If in toggle mode and silence exceeds `auto_stop_silence`, triggers `_finish_recording()`.

### `stt.py` — Speech-to-text engine

Wraps sherpa-onnx's `OfflineRecognizer` and `VoiceActivityDetector` behind a unified interface.

**Model loading**: The `_create_recognizer()` method dispatches based on model type:
- Whisper models use `sherpa_onnx.OfflineRecognizer.from_whisper()` with encoder/decoder/tokens paths and language setting.
- Moonshine models use `sherpa_onnx.OfflineRecognizer.from_moonshine()` with preprocessor/encoder/cached-decoder/uncached-decoder/tokens paths.

**File discovery**: `_find_file()` uses simple substring matching to locate model files (e.g., `*encoder*.onnx`). This handles naming variations across model versions without hardcoding exact filenames.

**Audio pipeline**:

```
feed_audio(samples)
  └─> VAD.accept_waveform(512-sample chunks)
       └─> when speech segment ends: VAD.front → transcribe → result
            └─> OfflineRecognizer.create_stream() → accept_waveform → decode_stream → .result.text

flush()
  └─> VAD.flush() → transcribe any remaining segments
```

VAD processes audio in 512-sample windows (32ms at 16kHz). When it detects the end of a speech segment (silence exceeding `min_silence_duration`), the segment's samples are extracted and passed to the offline recognizer for transcription.

### `audio.py` — Microphone capture

Uses `sounddevice.InputStream` with a callback that fires every 50ms (blocksize = `sample_rate * 0.05 = 800` samples).

**RMS computation**: Each callback computes the RMS (root-mean-square) of the audio block, boosts it 8x, and clamps to [0.02, 1.0]. RMS values are stored in a 7-element deque (one per overlay bar). Exponential smoothing (`0.3 * new + 0.7 * old`) with sinusoidal phase modulation creates the wave animation effect.

Two callbacks are exposed:
- `on_audio(samples: np.ndarray)`: Raw float32 mono samples at the configured sample rate.
- `on_rms(levels: list[float])`: 7 smoothed RMS values for overlay visualization.

### `overlay.py` — Floating pill widget

A PySide6 `QWidget` rendered as a frameless, always-on-top, non-focusable pill shape with translucent background.

**Window flags**: `FramelessWindowHint | WindowStaysOnTopHint | Tool | WindowDoesNotAcceptFocus` plus `WA_TranslucentBackground` and `WA_ShowWithoutActivating` attributes. This combination ensures the overlay floats above all windows without stealing keyboard focus from the user's active application.

**Wayland handling**: `setup_wayland_env()` detects `XDG_SESSION_TYPE=wayland` and sets `QT_QPA_PLATFORM=xcb` to force XWayland. This is necessary because GNOME's Mutter compositor does not support the wlr-layer-shell protocol, and Qt6's `WindowStaysOnTopHint` is silently ignored on native Wayland. XWayland provides reliable always-on-top via the X11 `_NET_WM_STATE_ABOVE` property.

**Visual states**:
- **RECORDING**: 7 vertical bars with rounded caps. Bar heights are driven by RMS levels modulated by a sinusoidal wave (`sin(phase + i * 0.9)`) to create an animated wave pattern. Accent color: light blue (115, 200, 255).
- **TRANSCRIBING**: 3 pulsing dots with sinusoidal alpha and vertical bounce. Indicates processing in progress.
- **HIDDEN**: Widget hidden, animation timer stopped.

**Sizing**: Normal mode: 160x44 px. Small mode: 120x36 px. Bars: 4px wide, 5px gap, 3px minimum height, max height 65% of pill height.

**Positioning**: Centered horizontally on the primary screen, 50px from the top or bottom edge (configurable). Recalculated on each show to handle monitor changes.

### `clipboard.py` — Clipboard and paste

Platform-specific clipboard operations using subprocess calls to system tools.

| Platform | Copy | Paste (keystroke simulation) |
|---|---|---|
| Linux X11 | `xclip -selection clipboard` | `xdotool key ctrl+v` |
| Linux Wayland | `wl-copy` | `wtype -M ctrl -P v -p v -m ctrl` or `ydotool key 29:1 47:1 47:0 29:0` |
| macOS | `pbcopy` | `osascript -e 'tell application "System Events" to keystroke "v" using command down'` |

A 50ms delay is inserted before paste simulation to let the clipboard settle.

**Design decision**: Direct subprocess calls to clipboard tools instead of library-based clipboard access (like pyperclip) or keyboard simulation (like enigo/pynput). This avoids the issues encountered with Handy: `enigo` requires free X11 keycodes (fails with multiple keyboard layouts), and `wlr-data-control` doesn't work on GNOME Wayland.

### `ipc.py` — Inter-process communication

Unix domain socket-based IPC. The daemon runs an `IPCServer` that listens on `$XDG_RUNTIME_DIR/shkrob-talk/daemon.sock`.

**Protocol**: Newline-delimited JSON over a stream socket. One request-response per connection.

Request format:
```json
{"cmd": "toggle"}
{"cmd": "record"}
{"cmd": "finish"}
{"cmd": "stop"}
{"cmd": "status"}
```

Response format:
```json
{"status": "recording"}
{"status": "finished", "text": "transcribed text here"}
{"status": "ok", "state": "idle", "mode": "toggle", "model": "whisper-small", "text_segments": 0}
{"error": "error message"}
```

`send_command()` is the client-side function. It connects to the socket, sends JSON, reads the response, and returns it as a dict. Handles socket-not-found and connection-refused gracefully.

### `config.py` — Configuration management

TOML-based configuration with layered defaults. Uses `tomllib` (Python 3.11+ stdlib) for parsing.

**Loading**: `load_config()` merges hardcoded `DEFAULTS` dict with the user's TOML file (if present). Missing sections or keys fall back to defaults. Unknown keys are silently ignored.

**Paths**: Uses XDG Base Directory spec on Linux (`$XDG_CONFIG_HOME`, `$XDG_DATA_HOME`, `$XDG_RUNTIME_DIR`) and `~/Library/Application Support/` on macOS.

### `platform.py` — Platform detection

Detects OS (Linux/macOS), session type (X11/Wayland/macOS), and available clipboard/paste tools at runtime.

`detect_platform()` returns a `PlatformInfo` dataclass with:
- `os`: `OS.LINUX` or `OS.MACOS`
- `session`: `SessionType.X11`, `SessionType.WAYLAND`, or `SessionType.MACOS`
- `clipboard_cmd`: Path to the clipboard copy tool (`wl-copy`, `xclip`, or `pbcopy`)
- `paste_cmd`: Full command list for paste simulation

`check_dependencies()` returns a dict of tool names to availability (bool), used by `shkrob-talk setup`.

### `models.py` — Model download and management

`MODEL_REGISTRY` maps model names to their download metadata (archive filename, directory name, type, size, multilingual flag, language). Supports aliases (e.g., `moonshine-base` → `moonshine-base-en`).

`download_model()` downloads the model archive from GitHub releases, extracts it to `~/.local/share/shkrob-talk/models/`, and also downloads the Silero VAD model. Uses `urllib.request` with a progress callback.

## Adding a new model

1. Find the model on [sherpa-onnx releases](https://github.com/k2-fsa/sherpa-onnx/releases/tag/asr-models).

2. Add an entry to `MODEL_REGISTRY` in `models.py`:
   ```python
   "my-new-model": {
       "archive": "sherpa-onnx-my-model.tar.bz2",
       "dir_name": "sherpa-onnx-my-model",
       "type": "whisper",  # or "moonshine"
       "size_mb": 300,
       "multilingual": True,
   },
   ```

3. If the model uses a new architecture (not Whisper or Moonshine), add a new `_create_*_recognizer()` method in `stt.py` and handle it in `_create_recognizer()`.

4. Test:
   ```bash
   shkrob-talk config set model.name my-new-model
   shkrob-talk setup
   shkrob-talk start
   ```

## Platform-specific notes

### GNOME Wayland overlay

GNOME's Mutter compositor does not implement `wlr-layer-shell`. No toolkit (GTK4, Qt6, SDL3, Electron, Tauri) can create a true always-on-top window on native GNOME Wayland — the xdg-shell protocol intentionally provides no mechanism for client-controlled stacking order.

The workaround is to force XWayland by setting `QT_QPA_PLATFORM=xcb` before creating the QApplication. This is the same approach used by Peek (screen recorder) and other Linux overlay tools. The overlay then uses X11's `_NET_WM_STATE_ABOVE` property, which XWayland translates into a compositor hint.

Trade-offs: XWayland windows may appear slightly blurry on HiDPI displays with fractional scaling, and they don't receive native Wayland input events (not relevant for a click-through overlay).

Alternative approaches considered but not implemented:
- **GNOME Shell extension**: Could create a native overlay via `Main.layoutManager.addTopChrome()`, communicating with the daemon over D-Bus. Would provide the best native experience but requires maintaining a separate extension across GNOME versions.
- **wlr-layer-shell**: Works on wlroots compositors (Sway, Hyprland) but not GNOME.

### macOS considerations

- Audio uses CoreAudio via sounddevice's PortAudio backend.
- Clipboard uses `pbcopy` (built-in).
- Paste simulation uses `osascript` to send Cmd+V via System Events.
- Qt6 overlay uses `NSWindow` level hints under the hood; `WindowStaysOnTopHint` maps to a floating window level.
- Daemonization via `os.fork()` in `cli.py` works on macOS but note that forking after loading certain macOS frameworks can cause issues. If needed, use `start -d` before the daemon loads the STT engine.

### Keyboard simulation on X11 with multiple layouts

The `xdotool key ctrl+v` approach avoids the issue that Handy encountered with `enigo`, which requires free X11 keycodes. When multiple keyboard layouts are active (e.g., `us,ua,us`), all 248 keycodes may be occupied, causing `enigo` to fail. `xdotool` works regardless of keycode availability because it uses a different mechanism.

## Performance characteristics

Measured on Intel i7-1365U (13th gen, 10 cores, 12 threads), 32 GB RAM, no GPU:

| Operation | Time |
|---|---|
| STT engine load (Whisper small) | ~1.0s |
| Transcribe 5s audio | ~1.0s |
| Transcribe 17s audio | ~5.3s |
| VAD + transcribe 6.6s audio (streaming) | ~2.0s |
| Overlay render (30 FPS) | <1ms per frame |
| Qt app startup | ~0.3s |

The STT engine loads once at daemon start. Subsequent transcriptions reuse the loaded model. VAD adds negligible overhead (<1ms per 50ms audio chunk).

## Testing

```bash
# Install dev dependencies
pip install -e ".[dev]"

# Run all tests
python -m pytest tests/ -v

# Run a specific test file
python -m pytest tests/test_config.py -v
```

### Test structure

- `tests/test_config.py`: Config loading, defaults, TOML parsing, path generation.
- `tests/test_platform.py`: Session type detection, Wayland fallback flag.
- `tests/test_clipboard.py`: Clipboard command construction and tool selection (mocked subprocess).

### Manual testing

**Test overlay rendering:**
```bash
python -c "
import sys
from shkrob_talk.overlay import setup_wayland_env, create_overlay, OverlayState
from shkrob_talk.config import load_config
setup_wayland_env()
from PySide6.QtWidgets import QApplication
from PySide6.QtCore import QTimer
app = QApplication(sys.argv)
overlay = create_overlay(load_config())
overlay.set_state(OverlayState.RECORDING)
QTimer.singleShot(3000, app.quit)
app.exec()
"
```

**Test STT transcription:**
```bash
python -c "
from shkrob_talk.config import load_config
from shkrob_talk.stt import STTEngine
import wave, numpy as np, time
config = load_config()
engine = STTEngine(config)
with wave.open(str(config.models_dir / 'sherpa-onnx-whisper-small/test_wavs/0.wav'), 'r') as wf:
    samples = np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
t0 = time.time()
print(engine._transcribe(samples))
print(f'{time.time()-t0:.2f}s')
"
```

## Dependencies

### Python packages

| Package | Version | Purpose |
|---|---|---|
| `sherpa-onnx` | >=1.10 | STT inference engine (Whisper, Moonshine, VAD) |
| `sounddevice` | >=0.4 | Audio capture via PortAudio |
| `PySide6` | >=6.5 | Qt6 GUI for overlay widget |
| `click` | >=8.0 | CLI framework |
| `numpy` | >=1.23 | Audio sample array handling |

### System libraries

| Library | Ubuntu package | macOS | Purpose |
|---|---|---|---|
| PortAudio | `libportaudio2` | `brew install portaudio` | Audio backend for sounddevice |
| xclip | `xclip` | *(n/a)* | X11 clipboard access |
| xdotool | `xdotool` | *(n/a)* | X11 paste simulation |
| wl-copy | `wl-clipboard` | *(n/a)* | Wayland clipboard access |
| wtype | `wtype` | *(n/a)* | Wayland paste simulation |

### Model files

Downloaded by `shkrob-talk setup`, stored in `~/.local/share/shkrob-talk/models/`:

- **Silero VAD** (`silero_vad.onnx`, 0.6 MB): Voice activity detection model. Always required.
- **Whisper small** (`sherpa-onnx-whisper-small/`, 610 MB): Default STT model. Contains `small-encoder.int8.onnx`, `small-decoder.int8.onnx`, `small-tokens.txt`.
- **Moonshine base** (`sherpa-onnx-moonshine-base-en-int8/`, 239 MB): Optional speed-focused model. Contains `preprocess.onnx`, `encode.int8.onnx`, `cached_decode.int8.onnx`, `uncached_decode.int8.onnx`, `tokens.txt`.

## Project structure

```
shkrob-talk/
├── pyproject.toml              # Package metadata, dependencies, entry point
├── README.md                   # User documentation
├── DEVELOPMENT.md              # This file
├── assets/
│   └── sounds/
│       ├── start.wav           # Recording start beep (ascending two-tone)
│       └── stop.wav            # Recording stop beep (descending two-tone)
├── src/
│   └── shkrob_talk/
│       ├── __init__.py         # Package version
│       ├── __main__.py         # python -m shkrob_talk entry point
│       ├── cli.py              # Click CLI commands
│       ├── daemon.py           # Daemon: state machine, component orchestration
│       ├── stt.py              # STT engine: sherpa-onnx recognizer + VAD wrapper
│       ├── audio.py            # Audio capture: sounddevice + RMS computation
│       ├── overlay.py          # Qt6 overlay: pill widget, waveform bars, pulsing dots
│       ├── clipboard.py        # Clipboard copy + paste simulation
│       ├── config.py           # TOML config loading/saving with defaults
│       ├── ipc.py              # Unix socket IPC server and client
│       ├── models.py           # Model registry, download, path resolution
│       └── platform.py         # OS/session detection, dependency checking
└── tests/
    ├── __init__.py
    ├── test_config.py          # Config loading and defaults
    ├── test_platform.py        # Platform detection
    └── test_clipboard.py       # Clipboard tool selection (mocked)
```

## Design decisions and trade-offs

### Why Python over Rust/Go

- sherpa-onnx has mature Python bindings with the same performance as native (C++ inference under the hood)
- PySide6 provides reliable cross-platform GUI with minimal code
- Faster iteration for a desktop tool where the hot path (STT inference) is in native code anyway
- Python 3.10+ ships with Ubuntu 22.04, reducing setup friction

### Why PySide6 over GTK4

- GTK4 removed `set_keep_above()` (always-on-top API) entirely
- Qt6 still has `WindowStaysOnTopHint` which works on X11 and macOS
- PySide6's `WA_TranslucentBackground` works reliably for transparent overlays

### Why XWayland instead of native Wayland overlay

- GNOME Mutter does not implement wlr-layer-shell
- No Wayland protocol exists for client-requested always-on-top on GNOME
- XWayland is pragmatic and proven (used by Peek, various screen recorders)
- The overlay is tiny (160x44 px), so HiDPI scaling artifacts are imperceptible

### Why subprocess clipboard instead of a clipboard library

- `wl-copy` works on GNOME Wayland (unlike `wlr-data-control`)
- `xclip` works regardless of keycode availability (unlike `enigo`)
- No additional native dependencies beyond what users likely have installed
- Simple, debuggable, no failure modes hidden in library internals

### Why Unix socket instead of D-Bus

- Works identically on Linux and macOS
- No D-Bus daemon dependency (macOS doesn't have D-Bus by default)
- Simple JSON protocol, easy to debug with `socat`
- Sufficient for the one-command-at-a-time use case

### Why offline (VAD + batch) instead of streaming STT

- sherpa-onnx's Moonshine and Whisper models are offline-only in the sherpa-onnx framework
- VAD + offline gives clean sentence boundaries
- Transcription latency (~1s for 5s audio) is fast enough for dictation since it runs after speech ends
- Streaming would add complexity (partial results, hallucination on silence) without meaningful UX improvement for dictation
