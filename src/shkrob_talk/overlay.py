import logging
import math
import os
import sys
import threading
from enum import Enum

log = logging.getLogger(__name__)

NUM_BARS = 12
ANIMATION_FPS = 30
PILL_HEIGHT_NORMAL = 30
PILL_HEIGHT_SMALL = 24
BAR_MIN_HEIGHT = 3
PILL_PADDING = 3
DOT_RADIUS_NORMAL = 3
DOT_RADIUS_SMALL = 2
DOT_GAP_NORMAL = DOT_RADIUS_NORMAL * 2
DOT_GAP_SMALL = DOT_RADIUS_SMALL * 2


class OverlayState(Enum):
    HIDDEN = "hidden"
    RECORDING = "recording"
    TRANSCRIBING = "transcribing"


def setup_wayland_env():
    """Force XWayland on GNOME Wayland for reliable always-on-top."""
    session = os.environ.get("XDG_SESSION_TYPE", "").lower()
    if session == "wayland" and "QT_QPA_PLATFORM" not in os.environ:
        os.environ["QT_QPA_PLATFORM"] = "xcb"
        log.info("Wayland detected, forcing XWayland (QT_QPA_PLATFORM=xcb)")


def _parse_hex_color(hex_str: str) -> tuple[int, int, int]:
    hex_str = hex_str.lstrip("#")
    if len(hex_str) == 6:
        return int(hex_str[0:2], 16), int(hex_str[2:4], 16), int(hex_str[4:6], 16)
    return 28, 28, 33


def _compute_layout(config):
    """Compute all visual parameters from config."""
    is_small = config.overlay.size == "small"
    pill_h = PILL_HEIGHT_SMALL if is_small else PILL_HEIGHT_NORMAL
    bar_w = 2
    bar_gap = 2
    total_bars_w = NUM_BARS * bar_w + (NUM_BARS - 1) * bar_gap
    pill_w = total_bars_w + pill_h

    return {
        "is_small": is_small,
        "pill_w": pill_w,
        "pill_h": pill_h,
        "bar_w": bar_w,
        "bar_gap": bar_gap,
        "margin_edge": pill_h * 1.5,
        "dot_r": DOT_RADIUS_SMALL if is_small else DOT_RADIUS_NORMAL,
        "dot_gap": DOT_GAP_SMALL if is_small else DOT_GAP_NORMAL,
        "bg_color": _parse_hex_color(config.overlay.background_color),
        "bar_color": _parse_hex_color(config.overlay.bar_color),
        "opacity": config.overlay.opacity,
        "position": config.overlay.position,
    }


def create_overlay(config_file_path):
    """Create and return an OverlayWidget. Must be called after QApplication exists."""
    from PySide6.QtCore import QTimer, Qt
    from PySide6.QtGui import QColor, QPainter, QPainterPath
    from PySide6.QtWidgets import QApplication, QWidget

    from shkrob_talk.config import load_config

    class OverlayWidget(QWidget):
        def __init__(self):
            super().__init__()
            self._desired_state = OverlayState.HIDDEN
            self._current_state = OverlayState.HIDDEN
            self._rms_levels = [0.0] * NUM_BARS
            self._lock = threading.Lock()
            self._phase = 0.0
            self._pulse_phase = 0.0
            self._layout = {}

            self.setWindowFlags(
                Qt.WindowType.ToolTip
                | Qt.WindowType.FramelessWindowHint
                | Qt.WindowType.WindowStaysOnTopHint
                | Qt.WindowType.WindowDoesNotAcceptFocus
            )
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
            self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)

            self._reload_config()

            self._timer = QTimer(self)
            self._timer.timeout.connect(self._tick)
            self._timer.start(1000 // ANIMATION_FPS)

        def _reload_config(self):
            """Re-read config and recompute visual parameters."""
            config = load_config(config_file_path)
            self._layout = _compute_layout(config)
            self.setFixedSize(self._layout["pill_w"], self._layout["pill_h"])

        def _position_on_screen(self):
            screen = QApplication.primaryScreen()
            if not screen:
                return
            geo = screen.availableGeometry()
            L = self._layout

            x = geo.x() + (geo.width() - L["pill_w"]) // 2

            if L["position"] == "top":
                y = geo.y() + L["margin_edge"]
            else:
                y = geo.y() + geo.height() - L["pill_h"] - L["margin_edge"]

            self.move(x, y)

        def set_state(self, state: OverlayState):
            """Thread-safe: can be called from any thread."""
            with self._lock:
                self._desired_state = state

        def update_rms(self, levels: list[float]):
            """Thread-safe: can be called from any thread."""
            with self._lock:
                self._rms_levels = levels[:NUM_BARS]
                while len(self._rms_levels) < NUM_BARS:
                    self._rms_levels.append(0.0)

        def _tick(self):
            """Runs on the Qt main thread at 30fps."""
            with self._lock:
                desired = self._desired_state

            if desired != self._current_state:
                self._current_state = desired
                if desired == OverlayState.HIDDEN:
                    self.hide()
                else:
                    self._reload_config()
                    self._phase = 0.0
                    self._pulse_phase = 0.0
                    self._position_on_screen()
                    self.show()
                    self.raise_()

            if self._current_state != OverlayState.HIDDEN:
                self._phase += 0.35
                self._pulse_phase += 0.20
                self.update()

        def paintEvent(self, event):
            L = self._layout
            if not L:
                return

            painter = QPainter(self)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)

            bg_r, bg_g, bg_b = L["bg_color"]
            bg = QColor(bg_r, bg_g, bg_b, int(255 * L["opacity"]))
            path = QPainterPath()
            radius = L["pill_h"] / 2.0
            path.addRoundedRect(0, 0, L["pill_w"], L["pill_h"], radius, radius)
            painter.fillPath(path, bg)

            border = QColor(255, 255, 255, 25)
            painter.setPen(border)
            painter.drawPath(path)

            if self._current_state == OverlayState.RECORDING:
                self._draw_bars(painter)
            elif self._current_state == OverlayState.TRANSCRIBING:
                self._draw_pulse(painter)

            painter.end()

        def _draw_bars(self, painter: QPainter):
            L = self._layout
            bar_r, bar_g, bar_b = L["bar_color"]
            max_bar_h = L["pill_h"] * 0.65
            total_bars_w = NUM_BARS * L["bar_w"] + (NUM_BARS - 1) * L["bar_gap"]
            start_x = (L["pill_w"] - total_bars_w) / 2
            center_y = L["pill_h"] / 2

            accent = QColor(bar_r, bar_g, bar_b, 240)

            with self._lock:
                levels = list(self._rms_levels)

            for i in range(NUM_BARS):
                rms = levels[i] if i < len(levels) else 0.0

                wave = math.sin(self._phase + i * 0.9)
                wave_abs = abs(wave)

                idle_h = BAR_MIN_HEIGHT + 4.0 * (0.3 + 0.7 * wave_abs)
                speech_h = rms * max_bar_h * (0.5 + 0.5 * wave_abs)
                height = min(max(idle_h, idle_h + speech_h), max_bar_h)

                x = start_x + i * (L["bar_w"] + L["bar_gap"])
                y = center_y - height / 2

                bar_path = QPainterPath()
                bar_radius = L["bar_w"] / 2
                bar_path.addRoundedRect(x, y, L["bar_w"], height, bar_radius, bar_radius)
                painter.fillPath(bar_path, accent)

        def _draw_pulse(self, painter: QPainter):
            L = self._layout
            bar_r, bar_g, bar_b = L["bar_color"]

            pulse = 0.4 + 0.6 * abs(math.sin(self._pulse_phase))
            accent = QColor(bar_r, bar_g, bar_b, int(240 * pulse))

            dot_r = L["dot_r"]
            gap = L["dot_gap"]
            total_w = 3 * (dot_r * 2) + 2 * gap
            start_x = (L["pill_w"] - total_w) / 2
            center_y = L["pill_h"] / 2

            for i in range(3):
                offset = math.sin(self._pulse_phase + i * 1.2) * 0.3
                x = start_x + i * (dot_r * 2 + gap) + dot_r
                y = center_y + offset * 8

                dot = QPainterPath()
                dot.addEllipse(x - dot_r, y - dot_r, dot_r * 2, dot_r * 2)
                alpha = max(80, int(240 * (0.5 + 0.5 * math.sin(self._pulse_phase + i * 0.8))))
                color = QColor(bar_r, bar_g, bar_b, alpha)
                painter.fillPath(dot, color)

    widget = OverlayWidget()
    return widget
