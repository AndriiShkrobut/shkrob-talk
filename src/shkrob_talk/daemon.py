import logging
import os
import signal
import sys
import threading
import time
from enum import Enum
from pathlib import Path

import numpy as np

from shkrob_talk.audio import AudioCapture
from shkrob_talk.clipboard import copy_and_paste
from shkrob_talk.config import Config
from shkrob_talk.ipc import IPCServer
from shkrob_talk.overlay import OverlayState, create_overlay, setup_wayland_env
from shkrob_talk.platform import PlatformInfo, detect_platform
from shkrob_talk.stt import STTEngine

log = logging.getLogger(__name__)


class DaemonState(Enum):
    IDLE = "idle"
    RECORDING = "recording"
    TRANSCRIBING = "transcribing"


class Daemon:
    def __init__(self, config: Config):
        self._config = config
        self._platform = detect_platform()
        self._state = DaemonState.IDLE
        self._accumulated_text: list[str] = []
        self._silence_start: float | None = None
        self._last_toggle_time: float = 0.0

        self._stt: STTEngine | None = None
        self._audio: AudioCapture | None = None
        self._ipc: IPCServer | None = None
        self._overlay = None
        self._app = None

        self._stt_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._cancelled = threading.Event()

    def run(self):
        """Main entry point — blocks until stopped."""
        setup_wayland_env()
        self._setup_macos_background()

        from PySide6.QtCore import QTimer
        from PySide6.QtWidgets import QApplication

        self._app = QApplication.instance() or QApplication(sys.argv)

        # Re-apply after QApplication — Qt may reset the policy during init
        self._setup_macos_background()

        log.info("Loading STT engine...")
        self._stt = STTEngine(self._config)
        log.info("STT engine ready")

        self._audio = AudioCapture(
            sample_rate=self._config.audio.sample_rate,
            device=self._config.audio.device,
            on_audio=self._on_audio,
            on_rms=self._on_rms,
        )

        if self._config.overlay.enabled:
            self._overlay = create_overlay(self._config.config_file)
            self._overlay.set_cancel_callback(self._cancel_recording)

        self._ipc = IPCServer(self._config.socket_path, self._handle_command)
        self._ipc.start()

        self._write_pid()

        # Poll for stop/auto-stop every 100ms on the main thread
        self._tick_timer = QTimer()
        self._tick_timer.timeout.connect(self._main_tick)
        self._tick_timer.start(100)

        signal.signal(signal.SIGTERM, lambda *_: self._request_quit())
        signal.signal(signal.SIGINT, lambda *_: self._request_quit())

        log.info("Daemon running (model=%s)", self._config.model.name)
        self._app.exec()

        self._cleanup()

    @staticmethod
    def _setup_macos_background():
        """Hide from Dock and prevent focus stealing on macOS."""
        if sys.platform != "darwin":
            return
        try:
            import ctypes
            import ctypes.util
            objc = ctypes.cdll.LoadLibrary(ctypes.util.find_library("objc"))
            objc.objc_getClass.restype = ctypes.c_void_p
            objc.sel_registerName.restype = ctypes.c_void_p
            objc.objc_msgSend.restype = ctypes.c_void_p
            objc.objc_msgSend.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
            ns_app = objc.objc_msgSend(
                objc.objc_getClass(b"NSApplication"),
                objc.sel_registerName(b"sharedApplication"),
            )
            # NSApplicationActivationPolicyAccessory = 1
            objc.objc_msgSend.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int]
            objc.objc_msgSend(ns_app, objc.sel_registerName(b"setActivationPolicy:"), 1)
            log.info("macOS: set activation policy to accessory (no Dock icon)")
        except Exception as e:
            log.warning("macOS: failed to set activation policy: %s", e)

    def _request_quit(self):
        """Thread-safe: set a flag that the main-thread timer will pick up."""
        self._stop_event.set()

    def _main_tick(self):
        """Runs on the Qt main thread every 100ms."""
        if self._stop_event.is_set():
            self._app.quit()
            return

        # Auto-stop after prolonged silence
        if (
            self._state == DaemonState.RECORDING
            and self._config.behavior.auto_stop
            and self._silence_start is not None
        ):
            elapsed = time.monotonic() - self._silence_start
            if elapsed >= self._config.behavior.auto_stop_silence:
                log.info("Auto-stopping after %.1fs silence", elapsed)
                self._finish_recording()

    def _cleanup(self):
        """Called after the event loop exits. Runs on the main thread."""
        log.info("Cleaning up...")
        if self._audio:
            self._audio.stop()
        if self._ipc:
            self._ipc.stop()
        if self._overlay:
            self._overlay.set_state(OverlayState.HIDDEN)
        self._remove_pid()
        log.info("Daemon stopped")

    def _handle_command(self, request: dict) -> dict:
        cmd = request.get("cmd", "")

        if cmd == "toggle":
            return self._cmd_toggle()
        elif cmd == "cancel":
            return self._cmd_cancel()
        elif cmd == "stop":
            self._request_quit()
            return {"status": "stopping"}
        elif cmd == "status":
            return {
                "status": "ok",
                "state": self._state.value,
                "model": self._config.model.name,
                "text_segments": len(self._accumulated_text),
            }
        else:
            return {"error": f"Unknown command: {cmd}"}

    def _cmd_toggle(self) -> dict:
        now = time.monotonic()

        # Debounce: ignore rapid toggles within 0.5s
        if now - self._last_toggle_time < 0.5:
            return {"status": self._state.value, "message": "debounced"}
        self._last_toggle_time = now

        if self._state == DaemonState.IDLE:
            self._start_recording()
            return {"status": "recording"}
        elif self._state == DaemonState.RECORDING:
            self._finish_recording()
            return {"status": "finished", "text": " ".join(self._accumulated_text)}
        else:
            return {"status": self._state.value, "message": "busy transcribing"}

    def _cmd_cancel(self) -> dict:
        if self._state in (DaemonState.RECORDING, DaemonState.TRANSCRIBING):
            self._cancel_recording()
            return {"status": "cancelled"}
        return {"status": self._state.value}

    def _cancel_recording(self):
        log.info("Recording cancelled")
        self._cancelled.set()
        if self._audio:
            self._audio.stop()
        if self._overlay:
            self._overlay.set_state(OverlayState.HIDDEN)
        self._accumulated_text.clear()
        if self._stt:
            self._stt.reset()
        self._state = DaemonState.IDLE

    def _start_recording(self):
        self._state = DaemonState.RECORDING
        self._accumulated_text.clear()
        self._silence_start = None
        self._cancelled.clear()

        if self._stt:
            self._stt.reset()
        if self._overlay:
            self._overlay.set_state(OverlayState.RECORDING)
        if self._audio:
            self._audio.start()

        self._play_sound("start")
        log.info("Recording started")

    def _finish_recording(self):
        self._state = DaemonState.TRANSCRIBING

        if self._overlay:
            self._overlay.set_state(OverlayState.TRANSCRIBING)
        if self._audio:
            self._audio.stop()

        self._play_sound("stop")

        threading.Thread(target=self._transcribe_and_deliver, daemon=True).start()

    def _transcribe_and_deliver(self):
        """Runs in a background thread so the overlay keeps animating."""
        if self._cancelled.is_set():
            return

        if self._stt:
            with self._stt_lock:
                results = self._stt.flush()
                self._accumulated_text.extend(results)

        if self._cancelled.is_set():
            return

        full_text = " ".join(self._accumulated_text)
        if full_text.strip():
            log.info("Transcribed: %s", full_text[:100])
            copy_and_paste(
                full_text.strip(),
                self._platform,
                auto_paste=self._config.behavior.auto_paste,
            )
        else:
            log.info("No speech detected")

        if self._overlay:
            self._overlay.set_state(OverlayState.HIDDEN)

        self._state = DaemonState.IDLE

    def _on_audio(self, samples: np.ndarray):
        """Called from audio thread with new samples."""
        if self._state != DaemonState.RECORDING or not self._stt:
            return

        with self._stt_lock:
            results = self._stt.feed_audio(samples)
            speech_active = self._stt.is_speech_active

        if results:
            self._accumulated_text.extend(results)
            log.debug("Segment: %s", results[-1][:80])

        if speech_active:
            self._silence_start = None
        elif self._silence_start is None:
            self._silence_start = time.monotonic()

    def _on_rms(self, levels: list[float]):
        """Called from audio thread with RMS levels for overlay."""
        if self._overlay and self._state == DaemonState.RECORDING:
            self._overlay.update_rms(levels)

    MAX_SOUND_DURATION = 0.5

    def _play_sound(self, which: str):
        if not self._config.sounds.enabled:
            return
        sound_file = getattr(self._config.sounds, which, "default")
        if sound_file == "default":
            assets = Path(__file__).parent.parent.parent / "assets" / "sounds"
            sound_file = str(assets / f"{which}.wav")

        path = Path(sound_file)
        if not path.exists():
            return

        try:
            import sounddevice as sd
            import soundfile as sf

            data, rate = sf.read(str(path), dtype="float32")
            max_samples = int(rate * self.MAX_SOUND_DURATION)
            if len(data) > max_samples:
                data = data[:max_samples]
            sd.play(data, samplerate=rate)
        except Exception as e:
            log.debug("Sound playback failed: %s", e)

    def _write_pid(self):
        self._config.runtime_dir.mkdir(parents=True, exist_ok=True)
        self._config.pid_file.write_text(str(os.getpid()))

    def _remove_pid(self):
        if self._config.pid_file.exists():
            self._config.pid_file.unlink()
