import hashlib
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
from pathlib import Path

from shkrob_talk.config import Config

BASE_URL = "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models"
VAD_URL = "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/silero_vad.onnx"

MODEL_REGISTRY: dict[str, dict] = {
    "whisper-small": {
        "archive": "sherpa-onnx-whisper-small.tar.bz2",
        "dir_name": "sherpa-onnx-whisper-small",
        "type": "whisper",
        "size_mb": 610,
        "multilingual": True,
    },
    "whisper-base": {
        "archive": "sherpa-onnx-whisper-base.tar.bz2",
        "dir_name": "sherpa-onnx-whisper-base",
        "type": "whisper",
        "size_mb": 198,
        "multilingual": True,
    },
    "whisper-tiny": {
        "archive": "sherpa-onnx-whisper-tiny.tar.bz2",
        "dir_name": "sherpa-onnx-whisper-tiny",
        "type": "whisper",
        "size_mb": 111,
        "multilingual": True,
    },
    "whisper-small-en": {
        "archive": "sherpa-onnx-whisper-small.en.tar.bz2",
        "dir_name": "sherpa-onnx-whisper-small.en",
        "type": "whisper",
        "size_mb": 606,
        "multilingual": False,
    },
    "moonshine-base-en": {
        "archive": "sherpa-onnx-moonshine-base-en-int8.tar.bz2",
        "dir_name": "sherpa-onnx-moonshine-base-en-int8",
        "type": "moonshine",
        "size_mb": 239,
        "multilingual": False,
        "language": "en",
    },
    "moonshine-base-uk": {
        "archive": "sherpa-onnx-moonshine-base-uk-quantized-2026-02-27",
        "dir_name": "sherpa-onnx-moonshine-base-uk-quantized-2026-02-27",
        "type": "moonshine",
        "size_mb": 106,
        "multilingual": False,
        "language": "uk",
    },
    "moonshine-base": {
        "alias_for": "moonshine-base-en",
    },
    "parakeet-tdt-v3": {
        "archive": "sherpa-onnx-nemo-parakeet-tdt-0.6b-v3-int8.tar.bz2",
        "dir_name": "sherpa-onnx-nemo-parakeet-tdt-0.6b-v3-int8",
        "type": "nemo_transducer",
        "size_mb": 465,
        "multilingual": True,
    },
}


def resolve_model_name(name: str) -> str:
    info = MODEL_REGISTRY.get(name, {})
    return info.get("alias_for", name)


def get_model_info(name: str) -> dict:
    name = resolve_model_name(name)
    info = MODEL_REGISTRY.get(name)
    if not info:
        raise ValueError(
            f"Unknown model: {name}. Available: {', '.join(k for k in MODEL_REGISTRY if 'alias_for' not in MODEL_REGISTRY[k])}"
        )
    return info


def model_dir(config: Config) -> Path:
    name = resolve_model_name(config.model.name)
    if config.model.path:
        return Path(config.model.path)
    info = get_model_info(name)
    return config.models_dir / info["dir_name"]


def vad_model_path(config: Config) -> Path:
    return config.models_dir / "silero_vad.onnx"


def is_model_downloaded(config: Config) -> bool:
    md = model_dir(config)
    vad = vad_model_path(config)
    return md.exists() and vad.exists()


def _download_with_progress(url: str, dest: Path, label: str = "") -> None:
    """Download a file with progress reporting."""
    label = label or dest.name
    req = urllib.request.Request(url)
    with urllib.request.urlopen(req) as resp:
        total = int(resp.headers.get("Content-Length", 0))
        downloaded = 0
        block_size = 64 * 1024

        dest.parent.mkdir(parents=True, exist_ok=True)
        with open(dest, "wb") as f:
            while True:
                chunk = resp.read(block_size)
                if not chunk:
                    break
                f.write(chunk)
                downloaded += len(chunk)
                if total:
                    pct = downloaded * 100 // total
                    mb = downloaded / (1024 * 1024)
                    total_mb = total / (1024 * 1024)
                    print(f"\r  {label}: {mb:.1f}/{total_mb:.1f} MB ({pct}%)", end="", flush=True)
                else:
                    mb = downloaded / (1024 * 1024)
                    print(f"\r  {label}: {mb:.1f} MB", end="", flush=True)
        print()


def download_model(config: Config, force: bool = False) -> Path:
    """Download the STT model and Silero VAD."""
    name = resolve_model_name(config.model.name)
    info = get_model_info(name)
    models_path = config.models_dir
    models_path.mkdir(parents=True, exist_ok=True)

    md = model_dir(config)
    if md.exists() and not force:
        print(f"Model already downloaded: {md}")
    else:
        archive_name = info["archive"]
        url = f"{BASE_URL}/{archive_name}"
        print(f"Downloading {name} ({info['size_mb']} MB)...")

        with tempfile.TemporaryDirectory() as tmpdir:
            archive_path = Path(tmpdir) / archive_name
            _download_with_progress(url, archive_path, name)
            print("  Extracting...")
            with tarfile.open(archive_path, "r:bz2") as tar:
                tar.extractall(path=models_path)
        print(f"  Installed to {md}")

    vad = vad_model_path(config)
    if vad.exists() and not force:
        print(f"VAD model already downloaded: {vad}")
    else:
        print("Downloading Silero VAD model...")
        _download_with_progress(VAD_URL, vad, "silero_vad.onnx")
        print(f"  Installed to {vad}")

    return md


def list_downloaded_models(config: Config) -> list[str]:
    """List models that are already downloaded."""
    models_path = config.models_dir
    if not models_path.exists():
        return []

    downloaded = []
    for name, info in MODEL_REGISTRY.items():
        if "alias_for" in info:
            continue
        expected_dir = models_path / info["dir_name"]
        if expected_dir.exists():
            downloaded.append(name)
    return downloaded
