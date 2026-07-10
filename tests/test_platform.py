import os
from unittest.mock import patch

from shkrob_talk.platform import SessionType, detect_session_type, detect_platform


def test_detect_x11():
    with patch.dict(os.environ, {"XDG_SESSION_TYPE": "x11"}):
        assert detect_session_type() == SessionType.X11


def test_detect_wayland():
    with patch.dict(os.environ, {"XDG_SESSION_TYPE": "wayland"}):
        assert detect_session_type() == SessionType.WAYLAND


def test_detect_platform_returns_info():
    info = detect_platform()
    assert info.os is not None
    assert info.session is not None


def test_wayland_needs_xwayland():
    with patch.dict(os.environ, {"XDG_SESSION_TYPE": "wayland"}):
        info = detect_platform()
        assert info.needs_xwayland_fallback is True

    with patch.dict(os.environ, {"XDG_SESSION_TYPE": "x11"}):
        info = detect_platform()
        assert info.needs_xwayland_fallback is False
