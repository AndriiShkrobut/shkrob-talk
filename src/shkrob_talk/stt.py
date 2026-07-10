import logging
from pathlib import Path

import numpy as np

from shkrob_talk.config import Config, VADConfig
from shkrob_talk.models import get_model_info, model_dir, resolve_model_name, vad_model_path

log = logging.getLogger(__name__)


class STTEngine:
    """Wraps sherpa-onnx OfflineRecognizer + Silero VAD."""

    def __init__(self, config: Config):
        import sherpa_onnx

        self._config = config
        name = resolve_model_name(config.model.name)
        info = get_model_info(name)
        md = model_dir(config)
        vad_path = vad_model_path(config)

        if not md.exists():
            raise FileNotFoundError(f"Model not found: {md}. Run 'shkrob-talk setup' first.")
        if not vad_path.exists():
            raise FileNotFoundError(f"VAD model not found: {vad_path}. Run 'shkrob-talk setup' first.")

        self._recognizer = self._create_recognizer(sherpa_onnx, info, md, config)
        self._vad = self._create_vad(sherpa_onnx, vad_path, config.vad)

        self._sample_rate = config.audio.sample_rate
        self._window_size = 512

    def _create_recognizer(self, sherpa_onnx, info: dict, md: Path, config: Config):
        model_type = info["type"]
        if model_type == "whisper":
            return self._create_whisper_recognizer(sherpa_onnx, md, config)
        elif model_type == "moonshine":
            return self._create_moonshine_recognizer(sherpa_onnx, md, info, config)
        elif model_type == "nemo_transducer":
            return self._create_nemo_transducer_recognizer(sherpa_onnx, md, config)
        else:
            raise ValueError(f"Unknown model type: {model_type}")

    def _create_whisper_recognizer(self, sherpa_onnx, md: Path, config: Config):
        # Find encoder/decoder/tokens files
        encoder = self._find_file(md, "*encoder*.onnx")
        decoder = self._find_file(md, "*decoder*.onnx")
        tokens = self._find_file(md, "*tokens*.txt")

        language = config.model.language if config.model.language != "auto" else ""

        log.info("Loading Whisper model from %s (language=%s)", md, language or "auto")
        return sherpa_onnx.OfflineRecognizer.from_whisper(
            encoder=str(encoder),
            decoder=str(decoder),
            tokens=str(tokens),
            language=language,
            task="transcribe",
            num_threads=4,
        )

    def _create_moonshine_recognizer(self, sherpa_onnx, md: Path, info: dict, config: Config):
        preprocessor = self._find_file(md, "*preprocess*")
        encoder = self._find_file(md, "*encode*", exclude="decode")
        uncached = self._find_file(md, "*uncached*")
        cached = self._find_file(md, "*cached_decode*")
        tokens = self._find_file(md, "*tokens*")

        log.info("Loading Moonshine model from %s", md)
        return sherpa_onnx.OfflineRecognizer.from_moonshine(
            preprocessor=str(preprocessor),
            encoder=str(encoder),
            uncached_decoder=str(uncached),
            cached_decoder=str(cached),
            tokens=str(tokens),
            num_threads=4,
        )

    def _create_nemo_transducer_recognizer(self, sherpa_onnx, md: Path, config: Config):
        encoder = self._find_file(md, "*encoder*")
        decoder = self._find_file(md, "*decoder*")
        joiner = self._find_file(md, "*joiner*")
        tokens = self._find_file(md, "*tokens*")

        log.info("Loading NeMo Parakeet model from %s", md)
        return sherpa_onnx.OfflineRecognizer.from_transducer(
            encoder=str(encoder),
            decoder=str(decoder),
            joiner=str(joiner),
            tokens=str(tokens),
            model_type="nemo_transducer",
            num_threads=4,
        )

    def _create_vad(self, sherpa_onnx, vad_path: Path, vad_config: VADConfig):
        config = sherpa_onnx.VadModelConfig(
            silero_vad=sherpa_onnx.SileroVadModelConfig(
                model=str(vad_path),
                threshold=vad_config.threshold,
                min_silence_duration=vad_config.min_silence_duration,
                min_speech_duration=vad_config.min_speech_duration,
                max_speech_duration=vad_config.max_speech_duration,
                window_size=512,
            ),
            sample_rate=16000,
            num_threads=1,
        )
        return sherpa_onnx.VoiceActivityDetector(config, buffer_size_in_seconds=60)

    def _find_file(self, directory: Path, pattern: str, exclude: str | None = None) -> Path:
        for f in sorted(directory.iterdir()):
            if not f.is_file():
                continue
            name_lower = f.name.lower()
            # Simple pattern matching
            parts = pattern.strip("*").split("*")
            if all(p.lower() in name_lower for p in parts if p):
                if exclude and exclude.lower() in name_lower:
                    continue
                return f
        raise FileNotFoundError(f"No file matching '{pattern}' in {directory}")

    def feed_audio(self, samples: np.ndarray) -> list[str]:
        """Feed audio samples (float32, 16kHz) and return any completed transcriptions."""
        results = []

        # Feed to VAD in window-sized chunks
        idx = 0
        while idx + self._window_size <= len(samples):
            chunk = samples[idx : idx + self._window_size]
            self._vad.accept_waveform(chunk)
            idx += self._window_size

            # Check for completed speech segments
            while not self._vad.empty():
                segment = self._vad.front
                text = self._transcribe(segment.samples)
                if text.strip():
                    results.append(text.strip())
                self._vad.pop()

        return results

    def flush(self) -> list[str]:
        """Flush VAD to get any remaining speech, then transcribe."""
        results = []
        self._vad.flush()
        while not self._vad.empty():
            segment = self._vad.front
            text = self._transcribe(segment.samples)
            if text.strip():
                results.append(text.strip())
            self._vad.pop()
        return results

    def _transcribe(self, samples: np.ndarray) -> str:
        stream = self._recognizer.create_stream()
        stream.accept_waveform(self._sample_rate, samples)
        self._recognizer.decode_stream(stream)
        return stream.result.text

    @property
    def is_speech_active(self) -> bool:
        """Check if the VAD is currently detecting speech."""
        return self._vad.is_speech_detected()

    def reset(self):
        """Reset VAD state for a new recording session."""
        self._vad.reset()
