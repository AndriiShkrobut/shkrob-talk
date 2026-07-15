import dataclasses
import os
import sys
from dataclasses import dataclass, field, fields
from pathlib import Path

if sys.version_info >= (3, 11):
    import tomllib
else:
    try:
        import tomllib
    except ImportError:
        import tomli as tomllib  # type: ignore[no-redef]


def _config_dir() -> Path:
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "shkrob-talk"
    xdg = os.environ.get("XDG_CONFIG_HOME")
    if xdg:
        return Path(xdg) / "shkrob-talk"
    return Path.home() / ".config" / "shkrob-talk"


def _data_dir() -> Path:
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "shkrob-talk"
    xdg = os.environ.get("XDG_DATA_HOME")
    if xdg:
        return Path(xdg) / "shkrob-talk"
    return Path.home() / ".local" / "share" / "shkrob-talk"


def _runtime_dir() -> Path:
    if sys.platform == "darwin":
        return Path(os.environ.get("TMPDIR", "/tmp")) / "shkrob-talk"
    xdg = os.environ.get("XDG_RUNTIME_DIR")
    if xdg:
        return Path(xdg) / "shkrob-talk"
    return Path("/tmp") / f"shkrob-talk-{os.getuid()}"


# --- Section dataclasses: single source of truth for defaults ---

@dataclass
class ModelConfig:
    name: str = "parakeet-tdt-v3"
    language: str = "auto"
    path: str | None = None


@dataclass
class AudioConfig:
    device: str = "default"
    sample_rate: int = 16000


@dataclass
class VADConfig:
    threshold: float = 0.4
    min_silence_duration: float = 1.0
    min_speech_duration: float = 0.25
    max_speech_duration: float = 30.0


@dataclass
class BehaviorConfig:
    auto_paste: bool = True
    auto_stop: bool = True
    auto_stop_silence: float = 5.0


@dataclass
class OverlayConfig:
    enabled: bool = True
    position: str = "top"
    size: str = "normal"
    opacity: float = 0.9
    background_color: str = "#000000"
    color: str = "#ffffff"


@dataclass
class SoundsConfig:
    enabled: bool = True
    start: str = "default"
    stop: str = "default"


# Map section names to their dataclass types
SECTIONS: dict[str, type] = {
    "model": ModelConfig,
    "audio": AudioConfig,
    "vad": VADConfig,
    "behavior": BehaviorConfig,
    "overlay": OverlayConfig,
    "sounds": SoundsConfig,
}

# Comments for the generated TOML (section.key -> comment)
_COMMENTS: dict[str, str] = {
    "model.name": '"parakeet-tdt-v3" (default) or "whisper-small" (multilingual) or "moonshine-base" (faster)',
    "model.language": '"auto" (whisper only), "en", "uk"',
    "model.path": "custom model path override",
    "behavior.auto_stop": "stop after prolonged silence",
    "overlay.position": '"top" or "bottom"',
    "overlay.size": '"small" or "normal"',
    "overlay.background_color": "hex color",
    "overlay.color": "hex color",
}


@dataclass
class Config:
    model: ModelConfig = field(default_factory=ModelConfig)
    audio: AudioConfig = field(default_factory=AudioConfig)
    vad: VADConfig = field(default_factory=VADConfig)
    behavior: BehaviorConfig = field(default_factory=BehaviorConfig)
    overlay: OverlayConfig = field(default_factory=OverlayConfig)
    sounds: SoundsConfig = field(default_factory=SoundsConfig)

    config_dir: Path = field(default_factory=_config_dir)
    data_dir: Path = field(default_factory=_data_dir)
    runtime_dir: Path = field(default_factory=_runtime_dir)

    @property
    def config_file(self) -> Path:
        return self.config_dir / "config.toml"

    @property
    def models_dir(self) -> Path:
        return self.data_dir / "models"

    @property
    def socket_path(self) -> Path:
        return self.runtime_dir / "daemon.sock"

    @property
    def pid_file(self) -> Path:
        return self.runtime_dir / "daemon.pid"


def _defaults_dict() -> dict[str, dict]:
    """Build DEFAULTS from the dataclass defaults."""
    result = {}
    for section_name, cls in SECTIONS.items():
        instance = cls()
        result[section_name] = {
            f.name: getattr(instance, f.name)
            for f in fields(cls)
            if getattr(instance, f.name) is not None
        }
    return result


DEFAULTS = _defaults_dict()


def _merge(defaults: dict, overrides: dict) -> dict:
    result = dict(defaults)
    for k, v in overrides.items():
        if k in result and isinstance(result[k], dict) and isinstance(v, dict):
            result[k] = _merge(result[k], v)
        else:
            result[k] = v
    return result


def _build_section(data: dict, key: str, cls: type):
    section = data.get(key, {})
    valid_fields = {f.name for f in fields(cls)}
    filtered = {k: v for k, v in section.items() if k in valid_fields}
    return cls(**filtered)


def load_config(path: Path | None = None) -> Config:
    cfg_path = path or _config_dir() / "config.toml"
    raw = _defaults_dict()

    if cfg_path.exists():
        with open(cfg_path, "rb") as f:
            user = tomllib.load(f)
        raw = _merge(raw, user)

    return Config(**{
        name: _build_section(raw, name, cls)
        for name, cls in SECTIONS.items()
    })


def save_default_config(path: Path | None = None) -> Path:
    cfg_path = path or _config_dir() / "config.toml"
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_text(_generate_toml())
    return cfg_path


def _format_toml_value(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return f'"{value}"'
    return str(value)


def _generate_toml() -> str:
    """Generate TOML config from dataclass defaults."""
    lines = []
    for section_name, cls in SECTIONS.items():
        instance = cls()
        lines.append(f"[{section_name}]")
        for f in fields(cls):
            value = getattr(instance, f.name)
            if value is None:
                comment_key = f"{section_name}.{f.name}"
                comment = _COMMENTS.get(comment_key, "")
                lines.append(f'# {f.name} = ""' + (f"  # {comment}" if comment else ""))
                continue
            formatted = _format_toml_value(value)
            comment_key = f"{section_name}.{f.name}"
            comment = _COMMENTS.get(comment_key)
            if comment:
                lines.append(f"{f.name} = {formatted:<20s} # {comment}")
            else:
                lines.append(f"{f.name} = {formatted}")
        lines.append("")
    return "\n".join(lines) + "\n"
