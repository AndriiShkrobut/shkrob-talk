import logging
import os
import subprocess
import sys
import time

from shkrob_talk.platform import PlatformInfo, SessionType

log = logging.getLogger(__name__)

DIRECT_TYPE_MAX_LENGTH = 300


def copy_text_qt(text: str) -> bool:
    """Copy text via Qt clipboard (no focus loss, requires QApplication running)."""
    try:
        from PySide6.QtWidgets import QApplication
        app = QApplication.instance()
        if app:
            app.clipboard().setText(text)
            log.debug("Copied %d chars via Qt clipboard", len(text))
            return True
    except Exception as e:
        log.debug("Qt clipboard failed: %s", e)
    return False


def copy_text_external(text: str, platform: PlatformInfo) -> bool:
    """Copy text via external tool (wl-copy/xclip/pbcopy)."""
    cmd = platform.clipboard_cmd
    if not cmd:
        log.error("No clipboard tool found")
        return False

    try:
        cmd_name = os.path.basename(cmd)
        if cmd_name == "xclip":
            subprocess.run([cmd, "-selection", "clipboard"], input=text.encode(), check=True, timeout=5)
        else:
            subprocess.run([cmd], input=text.encode(), check=True, timeout=5)
        log.debug("Copied %d chars via %s", len(text), cmd_name)
        return True
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, FileNotFoundError) as e:
        log.error("Clipboard copy failed: %s", e)
        return False


def type_text(text: str, platform: PlatformInfo) -> bool:
    """Inject text directly via ydotool type (no focus loss)."""
    if not platform.type_cmd:
        return False

    timeout = max(10, len(text) * 0.05 + 5)
    try:
        subprocess.run(
            [platform.type_cmd, "type", "--key-delay=0", "--", text],
            check=True, timeout=timeout,
        )
        log.debug("Typed %d chars via %s", len(text), platform.type_cmd)
        return True
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, FileNotFoundError) as e:
        log.error("ydotool type failed: %s", e)
        return False


def paste(platform: PlatformInfo) -> bool:
    """Simulate Ctrl+V / Cmd+V to paste from clipboard."""
    cmd = platform.paste_cmd
    if not cmd:
        log.warning("No paste tool found, text is in clipboard only")
        return False

    try:
        time.sleep(0.05)
        subprocess.run(cmd, check=True, timeout=5)
        log.debug("Paste simulated via %s", cmd[0])
        return True
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, FileNotFoundError) as e:
        log.error("Paste simulation failed: %s", e)
        return False


def copy_and_paste(text: str, platform: PlatformInfo, auto_paste: bool = True) -> bool:
    """Deliver text to the focused app and copy to clipboard."""
    if not auto_paste:
        # No auto-paste: try Qt clipboard first (no focus loss), fall back to external
        return copy_text_qt(text) or copy_text_external(text, platform)

    # Short text: ydotool type (no focus loss, character by character)
    # Long text: Qt clipboard + paste (instant, brief focus flicker)
    if platform.type_cmd and len(text) <= DIRECT_TYPE_MAX_LENGTH:
        result = type_text(text, platform)
        copy_text_qt(text) or copy_text_external(text, platform)
        return result

    if platform.type_cmd and len(text) > DIRECT_TYPE_MAX_LENGTH:
        if copy_text_qt(text) or copy_text_external(text, platform):
            return paste(platform)
        return False

    # Fallback: external clipboard + paste simulation
    if not copy_text_external(text, platform):
        return False
    return paste(platform)
