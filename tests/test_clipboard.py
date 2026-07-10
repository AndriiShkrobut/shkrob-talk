from unittest.mock import patch, MagicMock
from shkrob_talk.platform import PlatformInfo, OS, SessionType
from shkrob_talk.clipboard import copy_text_external as copy_text


def test_copy_xclip():
    platform = PlatformInfo(
        os=OS.LINUX,
        session=SessionType.X11,
        clipboard_cmd="xclip",
        paste_cmd=["xdotool", "key", "ctrl+v"],
        type_cmd=None,
    )
    with patch("subprocess.run") as mock_run:
        mock_run.return_value = MagicMock(returncode=0)
        result = copy_text("hello", platform)
        assert result is True
        mock_run.assert_called_once()
        args = mock_run.call_args
        assert args[0][0] == ["xclip", "-selection", "clipboard"]
        assert args[1]["input"] == b"hello"


def test_copy_wl_copy():
    platform = PlatformInfo(
        os=OS.LINUX,
        session=SessionType.WAYLAND,
        clipboard_cmd="wl-copy",
        paste_cmd=["wtype", "-M", "ctrl", "-P", "v", "-p", "v", "-m", "ctrl"],
        type_cmd=None,
    )
    with patch("subprocess.run") as mock_run:
        mock_run.return_value = MagicMock(returncode=0)
        result = copy_text("test", platform)
        assert result is True
        args = mock_run.call_args
        assert args[0][0] == ["wl-copy"]


def test_copy_no_tool():
    platform = PlatformInfo(
        os=OS.LINUX,
        session=SessionType.X11,
        clipboard_cmd=None,
        paste_cmd=None,
        type_cmd=None,
    )
    result = copy_text("test", platform)
    assert result is False
