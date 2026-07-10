import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from enum import Enum


class OS(Enum):
    LINUX = "linux"
    MACOS = "macos"


class SessionType(Enum):
    X11 = "x11"
    WAYLAND = "wayland"
    MACOS = "macos"


@dataclass(frozen=True)
class PlatformInfo:
    os: OS
    session: SessionType
    clipboard_cmd: str | None
    paste_cmd: list[str] | None
    type_cmd: str | None

    @property
    def needs_xwayland_fallback(self) -> bool:
        return self.session == SessionType.WAYLAND


def _find_clipboard_cmd(session: SessionType) -> str | None:
    if session == SessionType.MACOS:
        return "pbcopy"
    if session == SessionType.WAYLAND:
        return shutil.which("wl-copy") or shutil.which("xclip") or shutil.which("xsel")
    return shutil.which("xclip") or shutil.which("xsel")


def _wtype_works() -> bool:
    """Check if wtype can talk to the compositor."""
    wtype = shutil.which("wtype")
    if not wtype:
        return False
    try:
        result = subprocess.run(
            [wtype, ""], capture_output=True, timeout=2,
        )
        # wtype exits 1 with "Compositor does not support" on GNOME
        return b"does not support" not in result.stderr
    except Exception:
        return False


def _ydotool_ctrl_v(ydotool_path: str) -> list[str]:
    """Return the right Ctrl+V args for the installed ydotool version."""
    try:
        result = subprocess.run(
            [ydotool_path, "key", "--help"],
            capture_output=True, timeout=2,
        )
        output = result.stdout + result.stderr
        if b"raw keycodes" in output or b"KEYCODES" in output:
            # v1.x: raw scancodes with :1 (press) and :0 (release)
            return ["29:1", "47:1", "47:0", "29:0"]
    except Exception:
        pass
    # v0.1.x: modifier+key syntax
    return ["ctrl+v"]


def _find_paste_cmd(session: SessionType) -> list[str] | None:
    if session == SessionType.MACOS:
        return [
            "osascript", "-e",
            'tell application "System Events" to keystroke "v" using command down',
        ]
    if session == SessionType.WAYLAND:
        if _wtype_works():
            return [shutil.which("wtype"), "-M", "ctrl", "-P", "v", "-p", "v", "-m", "ctrl"]
        ydotool = shutil.which("ydotool")
        if ydotool:
            return [ydotool, "key"] + _ydotool_ctrl_v(ydotool)
        xdotool = shutil.which("xdotool")
        if xdotool:
            return [xdotool, "key", "ctrl+v"]
        return None
    xdotool = shutil.which("xdotool")
    if xdotool:
        return [xdotool, "key", "ctrl+v"]
    return None


def detect_session_type() -> SessionType:
    if sys.platform == "darwin":
        return SessionType.MACOS
    xdg = os.environ.get("XDG_SESSION_TYPE", "").lower()
    if xdg == "wayland":
        return SessionType.WAYLAND
    return SessionType.X11


def _find_type_cmd() -> str | None:
    """Find ydotool for direct text injection (Linux only)."""
    if sys.platform == "darwin":
        return None
    return shutil.which("ydotool")


def detect_platform() -> PlatformInfo:
    if sys.platform == "darwin":
        os_type = OS.MACOS
    else:
        os_type = OS.LINUX
    session = detect_session_type()
    return PlatformInfo(
        os=os_type,
        session=session,
        clipboard_cmd=_find_clipboard_cmd(session),
        paste_cmd=_find_paste_cmd(session),
        type_cmd=_find_type_cmd(),
    )


def check_dependencies() -> dict[str, bool]:
    """Check which system dependencies are available."""
    session = detect_session_type()
    deps: dict[str, bool] = {}

    if session == SessionType.MACOS:
        deps["pbcopy"] = shutil.which("pbcopy") is not None
    elif session == SessionType.WAYLAND:
        deps["wl-copy"] = shutil.which("wl-copy") is not None
        has_paste = _wtype_works() or shutil.which("ydotool") is not None
        deps["paste tool (ydotool)"] = has_paste
    else:
        deps["xclip"] = shutil.which("xclip") is not None
        deps["xdotool"] = shutil.which("xdotool") is not None

    return deps
