import tempfile
from pathlib import Path

from shkrob_talk.config import Config, load_config, save_default_config, _generate_toml


def test_defaults():
    cfg = load_config(Path("/nonexistent/config.toml"))
    assert cfg.model.name == "parakeet-tdt-v3"
    assert cfg.model.language == "auto"
    assert cfg.behavior.auto_paste is True
    assert cfg.overlay.enabled is True
    assert cfg.overlay.opacity == 0.9
    assert cfg.vad.threshold == 0.5


def test_load_from_file():
    with tempfile.NamedTemporaryFile(mode="w", suffix=".toml", delete=False) as f:
        f.write('''
[model]
name = "moonshine-base"
language = "uk"

[behavior]
auto_paste = false
''')
        f.flush()
        cfg = load_config(Path(f.name))

    assert cfg.model.name == "moonshine-base"
    assert cfg.model.language == "uk"
    assert cfg.behavior.auto_paste is False
    # Unset values should use defaults
    assert cfg.overlay.enabled is True
    assert cfg.audio.sample_rate == 16000


def test_save_default():
    with tempfile.TemporaryDirectory() as tmpdir:
        path = Path(tmpdir) / "config.toml"
        save_default_config(path)
        assert path.exists()
        content = path.read_text()
        assert "parakeet-tdt-v3" in content
        assert "auto_paste" in content

        # Should be loadable
        cfg = load_config(path)
        assert cfg.model.name == "parakeet-tdt-v3"


def test_paths():
    cfg = Config()
    assert cfg.config_file.name == "config.toml"
    assert cfg.socket_path.name == "daemon.sock"
    assert cfg.pid_file.name == "daemon.pid"
    assert "models" in str(cfg.models_dir)
