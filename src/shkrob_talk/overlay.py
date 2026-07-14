import logging
import math
import os
import sys
import threading
from enum import Enum

from shkrob_talk.audio import RMS_HISTORY as NUM_BARS

log = logging.getLogger(__name__)

# Bar layout
ANIMATION_FPS = 60
BAR_WIDTH = 2
BAR_GAP = 2
BAR_MIN_HEIGHT = 3
IDLE_WAVE_AMPLITUDE = 0.8
PILL_PADDING = 3

# Pill sizes
PILL_HEIGHT_NORMAL = 30
PILL_HEIGHT_SMALL = 24

# Transcribing dots
DOT_RADIUS_NORMAL = 3
DOT_RADIUS_SMALL = 2
DOT_GAP_NORMAL = DOT_RADIUS_NORMAL * 2
DOT_GAP_SMALL = DOT_RADIUS_SMALL * 2

# Cancel button
CANCEL_CROSS_SCALE = 0.35
CANCEL_HOVER_SCALE = 1.15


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
    """Derive all visual dimensions from config. Single source of truth for layout."""
    is_small = config.overlay.size == "small"
    pill_h = PILL_HEIGHT_SMALL if is_small else PILL_HEIGHT_NORMAL

    total_bars_w = NUM_BARS * BAR_WIDTH + (NUM_BARS - 1) * BAR_GAP
    bars_section_w = total_bars_w + pill_h

    cancel_btn_r = pill_h * 0.3
    cancel_btn_padding = (pill_h - cancel_btn_r * 2) / 2
    pill_w = int(bars_section_w + cancel_btn_r * 2 + cancel_btn_padding)

    return {
        "is_small": is_small,
        "pill_w": pill_w,
        "pill_h": pill_h,
        "bars_section_w": bars_section_w,
        "bar_w": BAR_WIDTH,
        "bar_gap": BAR_GAP,
        "margin_edge": pill_h * 1.5,
        "dot_r": DOT_RADIUS_SMALL if is_small else DOT_RADIUS_NORMAL,
        "dot_gap": DOT_GAP_SMALL if is_small else DOT_GAP_NORMAL,
        "bg_color": _parse_hex_color(config.overlay.background_color),
        "color": _parse_hex_color(config.overlay.color),
        "opacity": config.overlay.opacity,
        "position": config.overlay.position,
        "cancel_btn_cx": pill_w - cancel_btn_padding - cancel_btn_r,
        "cancel_btn_cy": pill_h / 2.0,
        "cancel_btn_r": cancel_btn_r,
    }


def create_overlay(config_file_path):
    """Create and return an OverlayWidget. Must be called after QApplication exists."""
    from PySide6.QtCore import QPointF, QTimer, Qt
    from PySide6.QtGui import QColor, QCursor, QPainter, QPainterPath, QPen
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
            self._cancel_callback = None
            self._cancel_hovered = False
            self._cancel_scale = 1.0

            # macOS: Tool + WA_MacAlwaysShowToolWindow keeps overlay visible
            # when the app is inactive. ToolTip hides on macOS app deactivation.
            # Linux: ToolTip prevents focus stealing on GNOME.
            if sys.platform == "darwin":
                self.setWindowFlags(
                    Qt.WindowType.Tool
                    | Qt.WindowType.FramelessWindowHint
                    | Qt.WindowType.WindowStaysOnTopHint
                    | Qt.WindowType.WindowDoesNotAcceptFocus
                )
                self.setAttribute(Qt.WidgetAttribute.WA_MacAlwaysShowToolWindow)
            else:
                self.setWindowFlags(
                    Qt.WindowType.ToolTip
                    | Qt.WindowType.FramelessWindowHint
                    | Qt.WindowType.WindowStaysOnTopHint
                    | Qt.WindowType.WindowDoesNotAcceptFocus
                )
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
            self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
            self.setMouseTracking(True)

            self._reload_config()

            self._timer = QTimer(self)
            self._timer.timeout.connect(self._tick)
            self._timer.start(1000 // ANIMATION_FPS)

        def set_cancel_callback(self, fn):
            self._cancel_callback = fn

        def _reload_config(self):
            """Re-read config file and recompute visual parameters."""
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

        def _is_over_cancel(self, pos) -> bool:
            """Check if a position is within the cancel button circle."""
            L = self._layout
            if not L:
                return False
            dx = pos.x() - L["cancel_btn_cx"]
            dy = pos.y() - L["cancel_btn_cy"]
            return dx * dx + dy * dy <= L["cancel_btn_r"] ** 2

        # -- Thread-safe setters (called from IPC/audio threads) --

        def set_state(self, state: OverlayState):
            with self._lock:
                self._desired_state = state

        def update_rms(self, levels: list[float]):
            with self._lock:
                padded = levels[:NUM_BARS] + [0.0] * max(0, NUM_BARS - len(levels))
                self._rms_levels = padded

        # -- Mouse events --

        def mousePressEvent(self, event):
            if self._current_state == OverlayState.HIDDEN:
                return
            if self._is_over_cancel(event.position()) and self._cancel_callback:
                self._cancel_callback()

        def _update_cancel_hover(self):
            """Check cursor position for cancel button hover (works on all platforms)."""
            if self._current_state == OverlayState.HIDDEN or not self.isVisible():
                return
            global_pos = QCursor.pos()
            local_pos = self.mapFromGlobal(global_pos)
            hovered = self._is_over_cancel(local_pos) and self.rect().contains(local_pos)
            if hovered != self._cancel_hovered:
                self._cancel_hovered = hovered
                cursor = Qt.CursorShape.PointingHandCursor if hovered else Qt.CursorShape.ArrowCursor
                self.setCursor(QCursor(cursor))

        # -- Main loop --

        def _tick(self):
            """Runs on the Qt main thread every frame."""
            with self._lock:
                desired = self._desired_state

            if desired != self._current_state:
                self._current_state = desired
                if desired == OverlayState.HIDDEN:
                    self._cancel_hovered = False
                    self.hide()
                else:
                    self._reload_config()
                    self._phase = 0.0
                    self._pulse_phase = 0.0
                    self._position_on_screen()
                    self.show()
                    if sys.platform != "darwin":
                        self.raise_()

            if self._current_state != OverlayState.HIDDEN:
                self._phase += 0.175
                self._pulse_phase += 0.10
                self._update_cancel_hover()
                target = CANCEL_HOVER_SCALE if self._cancel_hovered else 1.0
                self._cancel_scale += (target - self._cancel_scale) * 0.15
                self.update()

        # -- Painting --

        def paintEvent(self, event):
            L = self._layout
            if not L:
                return

            painter = QPainter(self)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)

            self._draw_pill_background(painter, L)

            if self._current_state == OverlayState.RECORDING:
                self._draw_bars(painter, L)
            elif self._current_state == OverlayState.TRANSCRIBING:
                self._draw_pulse(painter, L)

            if self._current_state != OverlayState.HIDDEN:
                self._draw_cancel_btn(painter, L)

            painter.end()

        def _draw_pill_background(self, painter: QPainter, L: dict):
            bg_r, bg_g, bg_b = L["bg_color"]
            bg = QColor(bg_r, bg_g, bg_b, int(255 * L["opacity"]))

            path = QPainterPath()
            radius = L["pill_h"] / 2.0
            path.addRoundedRect(0, 0, L["pill_w"], L["pill_h"], radius, radius)
            painter.fillPath(path, bg)

            painter.setPen(QColor(255, 255, 255, 25))
            painter.drawPath(path)

        def _draw_bars(self, painter: QPainter, L: dict):
            cr, cg, cb = L["color"]
            max_bar_h = L["pill_h"] * 0.65
            total_bars_w = NUM_BARS * L["bar_w"] + (NUM_BARS - 1) * L["bar_gap"]
            start_x = (L["bars_section_w"] - total_bars_w) / 2
            center_y = L["pill_h"] / 2
            accent = QColor(cr, cg, cb, 240)

            with self._lock:
                levels = list(self._rms_levels)

            for i in range(NUM_BARS):
                rms = levels[i] if i < len(levels) else 0.0
                idle_wave = IDLE_WAVE_AMPLITUDE * abs(math.sin(self._phase + i * 0.9))
                height = min(BAR_MIN_HEIGHT + idle_wave + rms * max_bar_h, max_bar_h)

                x = start_x + i * (L["bar_w"] + L["bar_gap"])
                y = center_y - height / 2

                path = QPainterPath()
                path.addRoundedRect(x, y, L["bar_w"], height, L["bar_w"] / 2, L["bar_w"] / 2)
                painter.fillPath(path, accent)

        def _draw_pulse(self, painter: QPainter, L: dict):
            cr, cg, cb = L["color"]
            pulse = 0.4 + 0.6 * abs(math.sin(self._pulse_phase))
            dot_r = L["dot_r"]
            gap = L["dot_gap"]
            total_w = 3 * (dot_r * 2) + 2 * gap
            start_x = (L["bars_section_w"] - total_w) / 2
            center_y = L["pill_h"] / 2

            for i in range(3):
                offset = math.sin(self._pulse_phase + i * 1.2) * 0.3
                x = start_x + i * (dot_r * 2 + gap) + dot_r
                y = center_y + offset * 8

                path = QPainterPath()
                path.addEllipse(x - dot_r, y - dot_r, dot_r * 2, dot_r * 2)
                alpha = max(80, int(240 * (0.5 + 0.5 * math.sin(self._pulse_phase + i * 0.8))))
                painter.fillPath(path, QColor(cr, cg, cb, int(alpha * pulse)))

        def _draw_cancel_btn(self, painter: QPainter, L: dict):
            cx = L["cancel_btn_cx"]
            cy = L["cancel_btn_cy"]
            base_r = L["cancel_btn_r"]
            cr, cg, cb = L["color"]
            bg_r, bg_g, bg_b = L["bg_color"]

            r = base_r * self._cancel_scale

            # Circle
            circle = QPainterPath()
            circle.addEllipse(cx - r, cy - r, r * 2, r * 2)
            painter.fillPath(circle, QColor(cr, cg, cb, 200))

            # Cross
            cross_size = r * CANCEL_CROSS_SCALE
            pen = QPen(QColor(bg_r, bg_g, bg_b, 240))
            pen.setWidthF(max(1.5, r * 0.2))
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            painter.setPen(pen)
            painter.drawLine(
                QPointF(cx - cross_size, cy - cross_size),
                QPointF(cx + cross_size, cy + cross_size),
            )
            painter.drawLine(
                QPointF(cx + cross_size, cy - cross_size),
                QPointF(cx - cross_size, cy + cross_size),
            )

    return OverlayWidget()
