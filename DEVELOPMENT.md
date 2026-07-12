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
│  │ sounddevice │   │ VAD +    │   │ ydotool type /        │ │
│  │ callback    │   │ Whisper/ │   │ Qt clipboard /        │ │
│  │ thread      │   │ Moonshine│   │ wl-copy/xclip/pbcopy  │ │
│  └──────┬─────┘   └──────────┘   │ + wtype/xdotool/      │ │
│         │ RMS                     │   osascript            │ │
│  ┌──────▼──────┐   ┌──────────┐  └───────────────────────┘ │
│  │ Overlay     │   │ IPCServer│◀── Unix socket ◀── CLI      │
│  │ (overlay.py)│   │ (ipc.py) │                             │
│  │ PySide6/Qt6 │   │ JSON     │                             │
│  │ event loop  │   │ protocol │                             │
│  └─────────────┘   └──────────┘                             │
└─────────────────────────────────────────────────────────────┘
```

### Threading model

- **Main thread**: Qt event loop (`QApplication.exec()`). Owns the overlay widget, runs `_main_tick()` every 100ms (handles quit requests and auto-stop checks), and processes IPC responses.
- **Audio thread**: Created by sounddevice. Calls `AudioCapture._callback()` ~20 times/second (50ms blocks). The callback feeds samples to `STTEngine.feed_audio()` under `_stt_lock` and pushes RMS levels to the overlay.
- **IPC thread**: Created by `IPCServer`. Accepts connections on the Unix socket, deserializes JSON, calls `Daemon._handle_command()`, and sends back the JSON response.
- **Transcription thread**: Spawned by `_finish_recording()`. Runs `_transcribe_and_deliver()` in a background thread so the overlay keeps animating its transcribing dots while STT completes.

The STT engine is protected by `_stt_lock` (threading.Lock) because both the audio thread (via `feed_audio`) and the transcription thread (via `flush` during `_transcribe_and_deliver`) access it.

### State machine

The daemon has three states, defined in `DaemonState`:

```
   toggle                toggle
IDLE ──────────> RECORDING ──────────> TRANSCRIBING ──> IDLE
                    │          │                          ▲
                    │          └── cancel ──> IDLE        │
                    │                                     │
                    └── auto-stop (silence timeout) ──────┘

TRANSCRIBING ──cancel──> IDLE (via _cancelled event)
```

- **IDLE**: Daemon running, audio stopped, overlay hidden, waiting for commands.
- **RECORDING**: Audio capture active, VAD processing, overlay showing waveform bars. Speech segments are transcribed as they complete. Can be cancelled to return to IDLE immediately.
- **TRANSCRIBING**: Audio stopped, final VAD flush in progress, overlay showing pulsing dots. After transcription, text goes to clipboard/paste, then returns to IDLE. Cancel sets the `_cancelled` event, which `_transcribe_and_deliver` checks before pasting.

## Module reference

### `cli.py` — Command-line interface

Click-based CLI with subcommands. Entry point registered as `shkrob-talk` in `pyproject.toml`. Each command either starts the daemon directly or sends a message to a running daemon via `ipc.send_command()`.

The `toggle` command auto-starts the daemon if it's not running, by spawning `python -m shkrob_talk start` as a detached subprocess and polling the socket for up to 5 seconds.

### `daemon.py` — Core orchestration

The `Daemon` class creates and owns all other components. Key methods:

- `run()`: Initializes everything (STT engine, audio capture, overlay, IPC server) and enters the Qt event loop. Sets up signal handlers for SIGTERM/SIGINT.
- `_handle_command(request)`: IPC dispatch. Routes `toggle`, `cancel`, `stop`, `status` to internal methods.
- `_start_recording()`: Resets state, clears `_cancelled` event, starts audio capture, shows overlay, plays start sound.
- `_finish_recording()`: Sets state to TRANSCRIBING, stops audio, plays stop sound, spawns `_transcribe_and_deliver` in a background thread so the overlay keeps animating.
- `_transcribe_and_deliver()`: Runs in a background thread. Checks `_cancelled` event before flushing STT and before pasting. If not cancelled, flushes VAD, copies text to clipboard, pastes, hides overlay, returns to IDLE.
- `_cancel_recording()`: Stops audio, hides overlay, clears accumulated text, resets STT engine, sets `_cancelled` event, returns to IDLE. Works from both RECORDING and TRANSCRIBING states.
- `_on_audio(samples)`: Called from the audio thread. Feeds samples to `STTEngine.feed_audio()` and tracks silence duration for auto-stop.
- `_main_tick()`: Called every 100ms by a QTimer. Single timer replaces separate auto-stop and quit checks. Picks up `_stop_event` for quit requests and checks silence duration for auto-stop.

**Stop mechanism**: `_request_quit()` sets `_stop_event` (threading.Event). `_main_tick` picks it up on the next tick and calls `_app.quit()`. Cleanup happens in `_cleanup()` after the event loop exits.

### `stt.py` — Speech-to-text engine

Wraps sherpa-onnx's `OfflineRecognizer` and `VoiceActivityDetector` behind a unified interface.

**Model loading**: The `_create_recognizer()` method dispatches based on model type:
- Whisper models use `sherpa_onnx.OfflineRecognizer.from_whisper()` with encoder/decoder/tokens paths and language setting.
- Moonshine models use `sherpa_onnx.OfflineRecognizer.from_moonshine()` with preprocessor/encoder/cached-decoder/uncached-decoder/tokens paths.
- NeMo Transducer models use `sherpa_onnx.OfflineRecognizer.from_transducer()` with encoder/decoder/joiner/tokens paths.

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

Uses `sounddevice.InputStream` with a callback that fires every 50ms (blocksize = `sample_rate * 0.05 = 800` samples at 16kHz).

**Adaptive noise floor**: Learns the mic's silence level and subtracts it so silence maps to zero. The floor drops quickly toward quieter input (`NOISE_FLOOR_DOWN_RATE = 0.3`) and rises slowly during speech (`NOISE_FLOOR_DECAY = 0.9995`, ~10s to double). Signal must exceed the floor by `NOISE_FLOOR_MARGIN = 2.0x` to count as speech.

**Adaptive gain normalization**: Tracks a running peak signal level and normalizes against it, so bars look consistent across different mics regardless of sensitivity. Peak rises quickly to louder speech (`PEAK_ATTACK = 0.5`) and decays slowly during silence (`PEAK_DECAY = 0.9995`). Minimum peak `MIN_PEAK = 0.0005` prevents amplifying silence noise. Normalized signal is scaled to `TARGET_PEAK = 0.65`.

**Power-law compression**: `sqrt()` applied to the normalized signal expands quiet speech and compresses loud peaks, keeping bars visually balanced.

**Temporal smoothing**: Light smoothing (`SMOOTHING_NEW = 0.6` new + `SMOOTHING_OLD = 0.4` old) reduces frame-to-frame spikes.

**Scrolling timeline**: A 20-element deque (`RMS_HISTORY = 20`). Each callback appends one smoothed value; the newest enters on the right, the oldest scrolls off on the left. The deque is sent directly to the overlay — no per-bar smoothing or sine modulation in audio.py.

Two callbacks are exposed:
- `on_audio(samples: np.ndarray)`: Raw float32 mono samples at the configured sample rate (unmodified, for STT).
- `on_rms(levels: list[float])`: Smoothed RMS values from the deque, for overlay visualization.

All constants are named: `NOISE_FLOOR_INITIAL`, `NOISE_FLOOR_DOWN_RATE`, `NOISE_FLOOR_DECAY`, `NOISE_FLOOR_MARGIN`, `TARGET_PEAK`, `MIN_PEAK`, `PEAK_ATTACK`, `PEAK_DECAY`, `SMOOTHING_NEW`, `SMOOTHING_OLD`.

### `overlay.py` — Floating pill widget

A PySide6 `QWidget` rendered as a frameless, always-on-top, non-focusable pill shape with translucent background.

**Window flags**: `ToolTip | FramelessWindowHint | WindowStaysOnTopHint | WindowDoesNotAcceptFocus` plus `WA_TranslucentBackground` and `WA_ShowWithoutActivating` attributes. The `ToolTip` window type (not `Tool`) prevents focus stealing on GNOME.

**Wayland handling**: `setup_wayland_env()` detects `XDG_SESSION_TYPE=wayland` and sets `QT_QPA_PLATFORM=xcb` to force XWayland. This is necessary because GNOME's Mutter compositor does not support the wlr-layer-shell protocol, and Qt6's `WindowStaysOnTopHint` is silently ignored on native Wayland. XWayland provides reliable always-on-top via the X11 `_NET_WM_STATE_ABOVE` property.

**Hot-reload**: `_reload_config()` re-reads the config file from disk on every state transition (HIDDEN to RECORDING, HIDDEN to TRANSCRIBING, etc.). Overlay config (colors, size, position, opacity) can be changed without restart.

**`create_overlay(config_file_path)`**: Takes a config file path, not a config object. The overlay loads config internally and re-reads it on each state transition.

**Visual states**:
- **RECORDING**: 20 vertical bars representing a scrolling temporal audio timeline (newest right, oldest left). Bar heights are driven by RMS levels from the deque. A subtle idle wave (`IDLE_WAVE_AMPLITUDE = 0.8`) provides gentle animation during silence. No sine wave modulation on speech bars. Bar dimensions: `BAR_WIDTH = 2`, `BAR_GAP = 2`. Accent color from config (default white).
- **TRANSCRIBING**: 3 pulsing dots with sinusoidal alpha and vertical bounce. Indicates processing in progress.
- **HIDDEN**: Widget hidden, animation timer stopped.

**Cancel button**: A circle with an X cross on the right side of the pill. Clickable via `mousePressEvent` hit-testing against the circle radius. Shows a pointer cursor on hover via `mouseMoveEvent`. Smooth scale transition on hover (`CANCEL_HOVER_SCALE = 1.15`).

**Pill sizing**: Dynamic width computed from `NUM_BARS` (imported from `audio.py` as `RMS_HISTORY`) + cancel button. Height: normal mode 30px, small mode 24px.

**Positioning**: Centered horizontally on the primary screen, positioned at the top or bottom edge with a configurable margin. Recalculated on each show to handle monitor changes.

**Animation**: 60fps (`ANIMATION_FPS = 60`).

**Thread safety**: All state changes use a lock + desired/current state pattern. `set_state()` and `update_rms()` are called from IPC/audio threads and set desired values under `_lock`. The `_tick()` method runs on the Qt main thread and applies state transitions.

### `clipboard.py` — Clipboard and paste

Three delivery methods, prioritized by quality:

1. **`ydotool type`** for text <= 300 chars (`DIRECT_TYPE_MAX_LENGTH = 300`): Direct character injection at kernel level. No focus loss, no clipboard involvement. Falls back to clipboard for long text since typing is slow.

2. **Qt clipboard + paste simulation** for text > 300 chars: `QApplication.clipboard().setText()` reuses the app's existing display connection — no new Wayland client, no focus loss. Combined with paste simulation (`wtype`/`xdotool`/`ydotool key`) for instant delivery.

3. **External clipboard** (`wl-copy`/`xclip`/`pbcopy`) + paste simulation as final fallback: Uses subprocess calls to system clipboard tools.

`copy_text_qt()` tries Qt clipboard first, falls back to `copy_text_external()`.

| Platform | Direct type | Copy | Paste (keystroke simulation) |
|---|---|---|---|
| Linux Wayland | `ydotool type` (<=300 chars) | Qt clipboard / `wl-copy` | `wtype` / `ydotool key` / `xdotool key ctrl+v` |
| Linux X11 | *(n/a)* | Qt clipboard / `xclip` | `xdotool key ctrl+v` |
| macOS | *(n/a)* | Qt clipboard / `pbcopy` | `osascript` Cmd+V via System Events |

A 50ms delay is inserted before paste simulation to let the clipboard settle.

**Design decision**: Direct subprocess calls to clipboard tools instead of library-based clipboard access (like pyperclip) or keyboard simulation (like enigo/pynput). This avoids the issues encountered with Handy: `enigo` requires free X11 keycodes (fails with multiple keyboard layouts), and `wlr-data-control` doesn't work on GNOME Wayland.

### `ipc.py` — Inter-process communication

Unix domain socket-based IPC. The daemon runs an `IPCServer` that listens on `$XDG_RUNTIME_DIR/shkrob-talk/daemon.sock`.

**Protocol**: Newline-delimited JSON over a stream socket. One request-response per connection.

Request format:
```json
{"cmd": "toggle"}
{"cmd": "cancel"}
{"cmd": "stop"}
{"cmd": "status"}
```

Response format:
```json
{"status": "recording"}
{"status": "finished", "text": "transcribed text here"}
{"status": "cancelled"}
{"status": "ok", "state": "idle", "model": "whisper-small", "text_segments": 0}
{"error": "error message"}
```

`send_command()` is the client-side function. It connects to the socket, sends JSON, reads the response, and returns it as a dict. Handles socket-not-found and connection-refused gracefully.

### `config.py` — Configuration management

TOML-based configuration with layered defaults. Uses `tomllib` (Python 3.11+ stdlib) for parsing. Single source of truth: dataclass defaults drive everything.

**Section dataclasses**: Each config section (`model`, `audio`, `vad`, `behavior`, `overlay`, `sounds`) is a `@dataclass` with typed fields and default values. The `SECTIONS` dict maps section names to their dataclass types.

**Generated defaults**: `_defaults_dict()` builds the `DEFAULTS` dict from the dataclass instances. `_generate_toml()` produces a TOML template from the dataclass fields, with inline comments from the `_COMMENTS` dict.

**Loading**: `load_config()` merges generated defaults with the user's TOML file (if present). Missing sections or keys fall back to defaults. Unknown keys are silently ignored.

**CLI validation**: `config set` validates against `SECTIONS` — rejects unknown sections and keys.

**Paths**: Uses XDG Base Directory spec on Linux (`$XDG_CONFIG_HOME`, `$XDG_DATA_HOME`, `$XDG_RUNTIME_DIR`) and `~/Library/Application Support/` on macOS.

### `platform.py` — Platform detection

Detects OS (Linux/macOS), session type (X11/Wayland/macOS), and available clipboard/paste/type tools at runtime.

`detect_platform()` returns a `PlatformInfo` dataclass with:
- `os`: `OS.LINUX` or `OS.MACOS`
- `session`: `SessionType.X11`, `SessionType.WAYLAND`, or `SessionType.MACOS`
- `clipboard_cmd`: Path to the clipboard copy tool (`wl-copy`, `xclip`, or `pbcopy`)
- `paste_cmd`: Full command list for paste simulation
- `type_cmd`: Path to `ydotool` for direct text injection (Linux only, `None` on macOS)

**`_wtype_works()`**: Probes the compositor before selecting wtype. wtype exits with "Compositor does not support" on GNOME, so it is skipped in that case.

**`_ydotool_ctrl_v()`**: Detects ydotool version. v0.1.x uses `ctrl+v` syntax, v1.x uses raw keycodes `29:1 47:1 47:0 29:0`.

**Paste tool priority on Wayland**: wtype (if compositor supports it) -> ydotool key -> xdotool (fallback).

**Clipboard tool priority on Wayland**: wl-copy -> xclip -> xsel (fallback).

`check_dependencies()` returns a dict of tool names to availability (bool), used by `shkrob-talk setup`.

### `models.py` — Model download and management

`MODEL_REGISTRY` maps model names to their download metadata (archive filename, directory name, type, size, multilingual flag, language). Supports aliases (e.g., `moonshine-base` -> `moonshine-base-en`).

`download_model()` downloads the model archive from GitHub releases, extracts it to `~/.local/share/shkrob-talk/models/`, and also downloads the Silero VAD model. Uses `urllib.request` with a progress callback.

## Adding a new model

1. Find the model on [sherpa-onnx releases](https://github.com/k2-fsa/sherpa-onnx/releases/tag/asr-models).

2. Add an entry to `MODEL_REGISTRY` in `models.py`:
   ```python
   "my-new-model": {
       "archive": "sherpa-onnx-my-model.tar.bz2",
       "dir_name": "sherpa-onnx-my-model",
       "type": "whisper",  # or "moonshine" or "nemo_transducer"
       "size_mb": 300,
       "multilingual": True,
   },
   ```

3. If the model uses a new architecture (not Whisper, Moonshine, or NeMo Transducer), add a new `_create_*_recognizer()` method in `stt.py` and handle it in `_create_recognizer()`.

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
| Overlay render (60 FPS) | <1ms per frame |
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
- `tests/test_daemon.py`: Cancel behavior tests (6 tests) — cancel during idle, recording, transcribing; cancelled flag blocks delivery; cancel does not affect toggle debounce; start recording clears cancelled flag.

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
overlay = create_overlay(load_config().config_file)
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
| `soundfile` | >=0.11 | Multi-format audio playback (WAV, OGG, MP3, FLAC) |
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
| wtype | `wtype` | *(n/a)* | Wayland paste simulation (does not work on GNOME) |
| ydotool | `ydotool` | *(n/a)* | Direct text injection + Wayland paste simulation fallback |

### Model files

Downloaded by `shkrob-talk setup`, stored in `~/.local/share/shkrob-talk/models/`:

- **Silero VAD** (`silero_vad.onnx`, 0.6 MB): Voice activity detection model. Always required.
- **Whisper small** (`sherpa-onnx-whisper-small/`, 610 MB): Default STT model. Contains `small-encoder.int8.onnx`, `small-decoder.int8.onnx`, `small-tokens.txt`.
- **Moonshine base** (`sherpa-onnx-moonshine-base-en-int8/`, 239 MB): Optional speed-focused model. Contains `preprocess.onnx`, `encode.int8.onnx`, `cached_decode.int8.onnx`, `uncached_decode.int8.onnx`, `tokens.txt`.

## Project structure

```
shkrob-talk/
├── .gitignore                  # Git ignore rules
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
    ├── test_clipboard.py       # Clipboard tool selection (mocked)
    └── test_daemon.py          # Cancel behavior tests (6 tests)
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

### Why ydotool type over clipboard paste

- `ydotool type` injects text at kernel level via `/dev/uinput`, causing no focus loss at all
- `wl-copy` steals focus on GNOME Wayland because it creates a new Wayland client that becomes the data source
- For short text (<=300 chars), direct typing is fast enough and provides a seamless experience
- For long text (>300 chars), fall back to clipboard paste since character-by-character typing is slow

### Why Qt clipboard over wl-copy

- Qt's clipboard API (`QApplication.clipboard().setText()`) reuses the app's existing display connection — no new Wayland client, no focus loss
- Same principle as Handy's Tauri clipboard: an in-process clipboard API shares the app's connection to the compositor
- External tools like `wl-copy` spawn a new process that becomes a Wayland data source, which can cause a brief focus flicker on some compositors

### Why adaptive gain normalization

- A fixed boost factor (e.g., 8x) produced wildly different visual results on different microphones — a sensitive condenser mic would clip while a laptop mic barely moved the bars
- Adaptive gain tracks a running peak signal level and normalizes against it, so bars reach a consistent visual height regardless of mic sensitivity
- Power-law compression (`sqrt`) further stabilizes the display by expanding quiet speech and compressing loud peaks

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
