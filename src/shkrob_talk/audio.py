import logging
import math
import threading
from collections import deque
from typing import Callable

import numpy as np

log = logging.getLogger(__name__)

RMS_HISTORY = 12


class AudioCapture:
    """Captures audio from a microphone via sounddevice."""

    def __init__(
        self,
        sample_rate: int = 16000,
        device: str | None = None,
        on_audio: Callable[[np.ndarray], None] | None = None,
        on_rms: Callable[[list[float]], None] | None = None,
    ):
        self._sample_rate = sample_rate
        self._device = None if device == "default" else device
        self._on_audio = on_audio
        self._on_rms = on_rms
        self._stream = None
        self._running = False
        self._rms_history: deque[float] = deque(maxlen=RMS_HISTORY)
        self._smoothed_rms = [0.0] * RMS_HISTORY
        self._noise_floor = 0.001

    def _callback(self, indata: np.ndarray, frames: int, time_info, status):
        if status:
            log.debug("Audio status: %s", status)

        samples = indata[:, 0].copy()

        rms = float(np.sqrt(np.mean(samples ** 2)))

        # Adaptive noise floor: tracks silence level automatically
        if rms < self._noise_floor:
            self._noise_floor = 0.7 * self._noise_floor + 0.3 * rms
        else:
            self._noise_floor *= 0.9995

        # Subtract noise floor so silence → 0, speech → positive
        signal = max(0.0, rms - self._noise_floor * 2.0)
        # Power-law compression: sqrt expands quiet speech, compresses loud
        boosted = min(1.0, math.sqrt(signal * 400))

        self._rms_history.append(boosted)

        for i in range(RMS_HISTORY):
            idx = min(i, len(self._rms_history) - 1)
            target = self._rms_history[idx]
            old = self._smoothed_rms[i]
            self._smoothed_rms[i] = 0.4 * target + 0.6 * old

        if self._on_rms:
            self._on_rms(list(self._smoothed_rms))

        if self._on_audio:
            self._on_audio(samples)

    def start(self):
        import sounddevice as sd

        if self._running:
            return

        self._rms_history.clear()
        self._smoothed_rms = [0.0] * RMS_HISTORY

        self._stream = sd.InputStream(
            samplerate=self._sample_rate,
            channels=1,
            dtype="float32",
            blocksize=int(self._sample_rate * 0.05),  # 50ms blocks
            device=self._device,
            callback=self._callback,
        )
        self._stream.start()
        self._running = True
        log.info("Audio capture started (rate=%d)", self._sample_rate)

    def stop(self):
        if not self._running:
            return
        if self._stream:
            self._stream.stop()
            self._stream.close()
            self._stream = None
        self._running = False
        log.info("Audio capture stopped")

    @property
    def is_running(self) -> bool:
        return self._running
