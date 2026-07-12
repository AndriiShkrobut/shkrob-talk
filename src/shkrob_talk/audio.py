import logging
import math
from collections import deque
from typing import Callable

import numpy as np

log = logging.getLogger(__name__)

RMS_HISTORY = 20

# Adaptive noise floor: learns the mic's silence level
NOISE_FLOOR_INITIAL = 0.001
NOISE_FLOOR_DOWN_RATE = 0.3    # how fast the floor drops toward quieter input
NOISE_FLOOR_DECAY = 0.9995     # how slowly the floor rises when speech is present (~10s to double)
NOISE_FLOOR_MARGIN = 2.0       # signal must exceed floor by this factor to count as speech

# Adaptive gain: normalizes across different microphones
TARGET_PEAK = 0.65             # bars reach this fraction of max height at peak speech
MIN_PEAK = 0.0005              # minimum peak to avoid amplifying silence noise
PEAK_ATTACK = 0.5              # how fast peak rises to louder speech (0=instant, 1=never)
PEAK_DECAY = 0.9995            # how slowly peak drops during silence (~10s half-life)

# Temporal smoothing: softens frame-to-frame spikes
SMOOTHING_NEW = 0.6            # weight of new value (higher = more responsive)
SMOOTHING_OLD = 0.4            # weight of previous value (higher = smoother)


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
        self._noise_floor = NOISE_FLOOR_INITIAL
        self._peak_signal = MIN_PEAK
        self._prev_level = 0.0

    def _callback(self, indata: np.ndarray, frames: int, time_info, status):
        if status:
            log.debug("Audio status: %s", status)

        samples = indata[:, 0].copy()
        rms = float(np.sqrt(np.mean(samples ** 2)))

        # Adaptive noise floor: drops fast toward silence, rises slowly during speech
        if rms < self._noise_floor:
            self._noise_floor = (1 - NOISE_FLOOR_DOWN_RATE) * self._noise_floor + NOISE_FLOOR_DOWN_RATE * rms
        else:
            self._noise_floor *= NOISE_FLOOR_DECAY

        # Subtract noise floor so silence → 0, speech → positive
        signal = max(0.0, rms - self._noise_floor * NOISE_FLOOR_MARGIN)

        # Adaptive gain: track running peak, normalize against it
        if signal > self._peak_signal:
            self._peak_signal = PEAK_ATTACK * self._peak_signal + (1 - PEAK_ATTACK) * signal
        else:
            self._peak_signal *= PEAK_DECAY
        self._peak_signal = max(self._peak_signal, MIN_PEAK)

        # Normalize so peak speech reaches TARGET_PEAK, compress with sqrt
        normalized = signal / self._peak_signal
        boosted = min(1.0, math.sqrt(normalized) * TARGET_PEAK)

        # Temporal smoothing to reduce frame-to-frame spikes
        smoothed = SMOOTHING_NEW * boosted + SMOOTHING_OLD * self._prev_level
        self._prev_level = smoothed

        self._rms_history.append(smoothed)

        if self._on_rms:
            self._on_rms(list(self._rms_history))

        if self._on_audio:
            self._on_audio(samples)

    def start(self):
        import sounddevice as sd

        if self._running:
            return

        self._rms_history.clear()
        self._prev_level = 0.0

        self._stream = sd.InputStream(
            samplerate=self._sample_rate,
            channels=1,
            dtype="float32",
            blocksize=int(self._sample_rate * 0.05),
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
