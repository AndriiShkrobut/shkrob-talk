from unittest.mock import MagicMock, patch
from shkrob_talk.daemon import Daemon, DaemonState
from shkrob_talk.config import load_config
from pathlib import Path


def _make_daemon():
    config = load_config(Path("/nonexistent/config.toml"))
    daemon = Daemon(config)
    daemon._stt = MagicMock()
    daemon._audio = MagicMock()
    daemon._overlay = MagicMock()
    daemon._play_sound = MagicMock()
    return daemon


def test_cancel_during_idle():
    daemon = _make_daemon()
    result = daemon._cmd_cancel()
    assert result["status"] == "idle"
    daemon._audio.stop.assert_not_called()


def test_cancel_during_recording():
    daemon = _make_daemon()
    daemon._state = DaemonState.RECORDING
    daemon._accumulated_text = ["some text"]

    result = daemon._cmd_cancel()

    assert result["status"] == "cancelled"
    assert daemon._state == DaemonState.IDLE
    assert daemon._accumulated_text == []
    daemon._audio.stop.assert_called_once()
    daemon._overlay.set_state.assert_called()
    daemon._stt.reset.assert_called()


def test_cancel_during_transcribing():
    daemon = _make_daemon()
    daemon._state = DaemonState.TRANSCRIBING

    result = daemon._cmd_cancel()

    assert result["status"] == "cancelled"
    assert daemon._state == DaemonState.IDLE
    assert daemon._cancelled.is_set()


def test_cancelled_flag_blocks_delivery():
    daemon = _make_daemon()
    daemon._state = DaemonState.TRANSCRIBING
    daemon._cancelled.set()

    with patch("shkrob_talk.daemon.copy_and_paste") as mock_paste:
        daemon._transcribe_and_deliver()
        mock_paste.assert_not_called()


def test_cancel_doesnt_affect_toggle_debounce():
    daemon = _make_daemon()
    daemon._state = DaemonState.RECORDING
    daemon._last_toggle_time = 999999.0

    daemon._cmd_cancel()

    assert daemon._state == DaemonState.IDLE
    assert daemon._last_toggle_time == 999999.0


def test_start_recording_clears_cancelled():
    daemon = _make_daemon()
    daemon._cancelled.set()
    daemon._start_recording()
    assert not daemon._cancelled.is_set()
