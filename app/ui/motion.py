from __future__ import annotations

import os

from PySide6.QtCore import (
    QAbstractAnimation,
    QEasingCurve,
    QPointF,
    QRectF,
    QSize,
    Qt,
    QTimer,
    QVariantAnimation,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QIcon,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from core.crash_guard import safe_open_path

PALETTE = {
    "bg": "#121110",
    "surface": "#1A1917",
    "surface_alt": "#201E1B",
    "surface_row": "#171614",
    "control": "#262320",
    "control_hover": "#312D28",
    "control_press": "#1E1C19",
    "border": "#322E29",
    "border_strong": "#49433B",
    "text": "#F2EFE9",
    "text_muted": "#9E988E",
    "text_dim": "#706B63",
    "accent": "#D95D39",
    "accent_hover": "#E86F4B",
    "accent_press": "#B84726",
    "accent_tint": "#2A1B16",
    "success": "#4CAF7A",
    "success_bg": "#15261D",
    "success_border": "#2C6B49",
    "warning": "#DDA143",
    "warning_bg": "#282014",
    "warning_border": "#7A5924",
    "danger": "#D9535F",
    "danger_hover": "#E66873",
    "danger_press": "#B03B46",
    "danger_bg": "#2A1618",
    "danger_border": "#7D3038",
}

MONO_FONT_FAMILY = "Consolas"


def monospace_font(point_size: int = 10, bold: bool = False) -> QFont:
    f = QFont(MONO_FONT_FAMILY, point_size)
    if bold:
        f.setWeight(QFont.Weight.DemiBold)
    return f


def _lerp_color(c1: QColor, c2: QColor, t: float) -> QColor:
    u = max(0.0, min(1.0, float(t)))
    return QColor(
        round(c1.red() + (c2.red() - c1.red()) * u),
        round(c1.green() + (c2.green() - c1.green()) * u),
        round(c1.blue() + (c2.blue() - c1.blue()) * u),
        round(c1.alpha() + (c2.alpha() - c1.alpha()) * u),
    )


def make_icon(name: str, color: str = "#EAE5DC", size: int = 16) -> QIcon:
    """Render a crisp geometric vector icon at 2x DPI via QPainter."""
    scale = 2
    px = size * scale
    pm = QPixmap(px, px)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing, True)
    p.scale(scale, scale)

    col = QColor(color)
    pen = QPen(col, 1.65, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.NoBrush)

    s = float(size)
    k = s / 16.0

    def pt(x: float, y: float) -> QPointF:
        return QPointF(x * k, y * k)

    if name == "play":
        path = QPainterPath()
        path.moveTo(pt(4.5, 3.0))
        path.lineTo(pt(13.0, 8.0))
        path.lineTo(pt(4.5, 13.0))
        path.closeSubpath()
        p.setBrush(col)
        p.setPen(Qt.NoPen)
        p.drawPath(path)
    elif name == "pause":
        p.setBrush(col)
        p.setPen(Qt.NoPen)
        p.drawRoundedRect(QRectF(4.0 * k, 3.2 * k, 2.8 * k, 9.6 * k), 0.9 * k, 0.9 * k)
        p.drawRoundedRect(QRectF(9.2 * k, 3.2 * k, 2.8 * k, 9.6 * k), 0.9 * k, 0.9 * k)
    elif name == "stop":
        p.setBrush(col)
        p.setPen(Qt.NoPen)
        p.drawRoundedRect(QRectF(3.8 * k, 3.8 * k, 8.4 * k, 8.4 * k), 1.4 * k, 1.4 * k)
    elif name in ("refresh", "retry"):
        p.drawArc(QRectF(2.6 * k, 2.6 * k, 10.8 * k, 10.8 * k), 35 * 16, 285 * 16)
        p.drawLine(pt(10.8, 2.6), pt(13.4, 3.0))
        p.drawLine(pt(13.4, 3.0), pt(12.6, 5.8))
    elif name == "undo":
        p.drawLine(pt(4.0, 6.2), pt(10.0, 6.2))
        p.drawArc(QRectF(6.5 * k, 6.2 * k, 6.2 * k, 6.2 * k), -90 * 16, 180 * 16)
        p.drawLine(pt(4.0, 6.2), pt(6.8, 3.6))
        p.drawLine(pt(4.0, 6.2), pt(6.8, 8.8))
    elif name in ("folder", "open"):
        path = QPainterPath()
        path.moveTo(pt(2.2, 4.2))
        path.lineTo(pt(6.2, 4.2))
        path.lineTo(pt(7.6, 5.6))
        path.lineTo(pt(13.8, 5.6))
        path.lineTo(pt(13.8, 12.6))
        path.lineTo(pt(2.2, 12.6))
        path.closeSubpath()
        p.drawPath(path)
    elif name == "save":
        p.drawRoundedRect(QRectF(2.5 * k, 2.5 * k, 11.0 * k, 11.0 * k), 1.2 * k, 1.2 * k)
        p.drawRect(QRectF(4.8 * k, 2.5 * k, 6.0 * k, 3.6 * k))
        p.drawRect(QRectF(4.6 * k, 8.6 * k, 6.8 * k, 4.9 * k))
    elif name == "extract":
        p.drawLine(pt(8.8, 2.2), pt(4.6, 8.6))
        p.drawLine(pt(4.6, 8.6), pt(8.4, 8.6))
        p.drawLine(pt(8.4, 8.6), pt(7.2, 13.8))
        p.drawLine(pt(7.2, 13.8), pt(11.6, 7.2))
        p.drawLine(pt(11.6, 7.2), pt(7.8, 7.2))
        p.drawLine(pt(7.8, 7.2), pt(8.8, 2.2))
    elif name == "import":
        p.drawLine(pt(8.0, 2.4), pt(8.0, 10.2))
        p.drawLine(pt(5.2, 7.6), pt(8.0, 10.4))
        p.drawLine(pt(10.8, 7.6), pt(8.0, 10.4))
        p.drawLine(pt(2.8, 12.8), pt(13.2, 12.8))
    elif name == "export":
        p.drawLine(pt(8.0, 10.4), pt(8.0, 2.6))
        p.drawLine(pt(5.2, 5.4), pt(8.0, 2.6))
        p.drawLine(pt(10.8, 5.4), pt(8.0, 2.6))
        p.drawLine(pt(2.8, 12.8), pt(13.2, 12.8))
    elif name == "fix":
        p.drawLine(pt(3.0, 13.0), pt(10.6, 5.4))
        p.drawLine(pt(11.8, 2.4), pt(11.8, 4.4))
        p.drawLine(pt(10.8, 3.4), pt(12.8, 3.4))
        p.drawLine(pt(13.2, 6.2), pt(13.2, 7.8))
        p.drawLine(pt(12.4, 7.0), pt(14.0, 7.0))
    elif name == "edit":
        p.drawLine(pt(3.2, 12.8), pt(4.4, 9.6))
        p.drawLine(pt(4.4, 9.6), pt(11.0, 3.0))
        p.drawLine(pt(11.0, 3.0), pt(13.0, 5.0))
        p.drawLine(pt(13.0, 5.0), pt(6.4, 11.6))
        p.drawLine(pt(6.4, 11.6), pt(3.2, 12.8))
    elif name == "check":
        p.drawLine(pt(3.2, 8.4), pt(6.6, 11.8))
        p.drawLine(pt(6.6, 11.8), pt(13.0, 4.4))
    elif name == "plus":
        p.drawLine(pt(8.0, 3.2), pt(8.0, 12.8))
        p.drawLine(pt(3.2, 8.0), pt(12.8, 8.0))
    elif name == "trash":
        p.drawLine(pt(3.2, 4.6), pt(12.8, 4.6))
        p.drawLine(pt(6.2, 2.8), pt(9.8, 2.8))
        p.drawRect(QRectF(4.4 * k, 4.6 * k, 7.2 * k, 8.4 * k))
        p.drawLine(pt(6.6, 6.8), pt(6.6, 11.0))
        p.drawLine(pt(9.4, 6.8), pt(9.4, 11.0))
    elif name == "arrow_right":
        p.drawLine(pt(3.0, 8.0), pt(12.6, 8.0))
        p.drawLine(pt(9.0, 4.4), pt(12.8, 8.0))
        p.drawLine(pt(9.0, 11.6), pt(12.8, 8.0))
    elif name == "arrow_left":
        p.drawLine(pt(13.0, 8.0), pt(3.4, 8.0))
        p.drawLine(pt(7.0, 4.4), pt(3.2, 8.0))
        p.drawLine(pt(7.0, 11.6), pt(3.2, 8.0))
    elif name == "link":
        p.drawRoundedRect(QRectF(2.4 * k, 5.6 * k, 5.6 * k, 4.8 * k), 2.2 * k, 2.2 * k)
        p.drawRoundedRect(QRectF(8.0 * k, 5.6 * k, 5.6 * k, 4.8 * k), 2.2 * k, 2.2 * k)
    elif name == "film":
        p.drawRoundedRect(QRectF(2.4 * k, 3.4 * k, 11.2 * k, 9.2 * k), 1.2 * k, 1.2 * k)
        p.drawLine(pt(5.2, 3.4), pt(5.2, 12.6))
        p.drawLine(pt(10.8, 3.4), pt(10.8, 12.6))
        p.drawLine(pt(2.4, 6.5), pt(5.2, 6.5))
        p.drawLine(pt(2.4, 9.5), pt(5.2, 9.5))
        p.drawLine(pt(10.8, 6.5), pt(13.6, 6.5))
        p.drawLine(pt(10.8, 9.5), pt(13.6, 9.5))
    elif name == "mic":
        p.drawRoundedRect(QRectF(5.8 * k, 2.4 * k, 4.4 * k, 7.2 * k), 2.2 * k, 2.2 * k)
        p.drawArc(QRectF(4.0 * k, 5.2 * k, 8.0 * k, 6.4 * k), 180 * 16, 180 * 16)
        p.drawLine(pt(8.0, 11.6), pt(8.0, 13.8))
        p.drawLine(pt(5.6, 13.8), pt(10.4, 13.8))
    elif name in ("file", "table"):
        p.drawRoundedRect(QRectF(3.0 * k, 2.4 * k, 10.0 * k, 11.2 * k), 1.2 * k, 1.2 * k)
        p.drawLine(pt(5.2, 6.0), pt(10.8, 6.0))
        p.drawLine(pt(5.2, 8.8), pt(10.8, 8.8))
        p.drawLine(pt(5.2, 11.4), pt(8.8, 11.4))
    elif name in ("volume", "speaker"):
        path = QPainterPath()
        path.moveTo(pt(2.6, 6.2))
        path.lineTo(pt(5.4, 6.2))
        path.lineTo(pt(8.8, 3.2))
        path.lineTo(pt(8.8, 12.8))
        path.lineTo(pt(5.4, 9.8))
        path.lineTo(pt(2.6, 9.8))
        path.closeSubpath()
        p.setBrush(col)
        p.drawPath(path)
        p.setBrush(Qt.NoBrush)
        p.drawArc(QRectF(9.0 * k, 5.0 * k, 3.4 * k, 6.0 * k), -60 * 16, 120 * 16)
        p.drawArc(QRectF(9.4 * k, 3.2 * k, 5.0 * k, 9.6 * k), -55 * 16, 110 * 16)

    p.end()
    icon = QIcon()
    icon.addPixmap(pm)
    return icon


class AnimatedButton(QPushButton):
    """Tactile studio button with smooth hover interpolation, press depression, and click ripple."""

    _VARIANTS = {
        "primary": {
            "bg": PALETTE["accent"],
            "hover_bg": PALETTE["accent_hover"],
            "press_bg": PALETTE["accent_press"],
            "border": "#E36B46",
            "hover_border": "#F28B6B",
            "text": "#FFFFFF",
            "ripple": "#FFFFFF",
        },
        "secondary": {
            "bg": PALETTE["control"],
            "hover_bg": PALETTE["control_hover"],
            "press_bg": PALETTE["control_press"],
            "border": PALETTE["border_strong"],
            "hover_border": "#665E53",
            "text": PALETTE["text"],
            "ripple": "#EAE5DC",
        },
        "ghost": {
            "bg": PALETTE["surface"],
            "hover_bg": PALETTE["surface_alt"],
            "press_bg": PALETTE["bg"],
            "border": PALETTE["border"],
            "hover_border": PALETTE["border_strong"],
            "text": "#D6D0C6",
            "ripple": "#EAE5DC",
        },
        "danger": {
            "bg": PALETTE["danger_bg"],
            "hover_bg": "#3A1C20",
            "press_bg": "#211113",
            "border": PALETTE["danger_border"],
            "hover_border": PALETTE["danger"],
            "text": "#F5BCC1",
            "ripple": "#F5BCC1",
        },
        "success": {
            "bg": PALETTE["success_bg"],
            "hover_bg": "#1B3427",
            "press_bg": "#111E17",
            "border": PALETTE["success_border"],
            "hover_border": PALETTE["success"],
            "text": "#B7E7CD",
            "ripple": "#B7E7CD",
        },
    }

    def __init__(
        self,
        text: str = "",
        icon_name: str | None = None,
        variant: str = "secondary",
        compact: bool = False,
        parent=None,
    ):
        super().__init__(text, parent)
        self._variant = variant if variant in self._VARIANTS else "secondary"
        self._compact = bool(compact)
        self._icon_name = icon_name
        self._hover_t = 0.0
        self._press_t = 0.0
        self._ripple_t = 0.0
        self._ripple_pos = QPointF(0.0, 0.0)
        self._ripple_active = False

        if icon_name:
            ico_col = self._VARIANTS[self._variant]["text"]
            sz = 13 if compact else 15
            self.setIcon(make_icon(icon_name, color=ico_col, size=sz))
            self.setIconSize(QSize(sz, sz))

        self.setCursor(Qt.PointingHandCursor if self.isEnabled() else Qt.ArrowCursor)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setAttribute(Qt.WA_Hover, True)
        if compact:
            self.setMinimumHeight(26)
        else:
            self.setMinimumHeight(33)

        self._hover_anim = QVariantAnimation(self)
        self._hover_anim.setDuration(150)
        self._hover_anim.setEasingCurve(QEasingCurve.OutCubic)
        self._hover_anim.valueChanged.connect(self._on_hover_val)

        self._press_anim = QVariantAnimation(self)
        self._press_anim.setEasingCurve(QEasingCurve.OutCubic)
        self._press_anim.valueChanged.connect(self._on_press_val)

        self._ripple_anim = QVariantAnimation(self)
        self._ripple_anim.setDuration(340)
        self._ripple_anim.setStartValue(0.0)
        self._ripple_anim.setEndValue(1.0)
        self._ripple_anim.setEasingCurve(QEasingCurve.OutCubic)
        self._ripple_anim.valueChanged.connect(self._on_ripple_val)
        self._ripple_anim.finished.connect(self._on_ripple_done)

    def _on_hover_val(self, val):
        self._hover_t = float(val)
        self.update()

    def _on_press_val(self, val):
        self._press_t = float(val)
        self.update()

    def _on_ripple_val(self, val):
        self._ripple_t = float(val)
        self.update()

    def _on_ripple_done(self):
        self._ripple_active = False
        self._ripple_t = 0.0
        self.update()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == event.Type.EnabledChange:
            self.setCursor(Qt.PointingHandCursor if self.isEnabled() else Qt.ArrowCursor)
            if not self.isEnabled():
                self._hover_anim.stop()
                self._press_anim.stop()
                self._hover_t = 0.0
                self._press_t = 0.0
            self.update()

    def enterEvent(self, event):
        if self.isEnabled():
            self._hover_anim.stop()
            self._hover_anim.setStartValue(self._hover_t)
            self._hover_anim.setEndValue(1.0)
            self._hover_anim.start()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hover_anim.stop()
        self._hover_anim.setStartValue(self._hover_t)
        self._hover_anim.setEndValue(0.0)
        self._hover_anim.start()
        super().leaveEvent(event)

    def _start_press(self, pos: QPointF | None = None):
        self._press_anim.stop()
        self._press_anim.setDuration(85)
        self._press_anim.setEasingCurve(QEasingCurve.OutQuad)
        self._press_anim.setStartValue(self._press_t)
        self._press_anim.setEndValue(1.0)
        self._press_anim.start()

        self._ripple_pos = pos if pos is not None else QPointF(self.width() * 0.5, self.height() * 0.5)
        self._ripple_active = True
        self._ripple_anim.stop()
        self._ripple_anim.start()

    def _end_press(self):
        self._press_anim.stop()
        self._press_anim.setDuration(180)
        self._press_anim.setEasingCurve(QEasingCurve.OutBack)
        self._press_anim.setStartValue(self._press_t)
        self._press_anim.setEndValue(0.0)
        self._press_anim.start()

    def mousePressEvent(self, event):
        if self.isEnabled() and event.button() == Qt.LeftButton:
            self._start_press(event.position())
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        self._end_press()
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event):
        if self.isEnabled() and event.key() in (Qt.Key_Space, Qt.Key_Return, Qt.Key_Enter):
            self._start_press(None)
        super().keyPressEvent(event)

    def keyReleaseEvent(self, event):
        if event.key() in (Qt.Key_Space, Qt.Key_Return, Qt.Key_Enter):
            self._end_press()
        super().keyReleaseEvent(event)

    def sizeHint(self) -> QSize:
        fm = QFontMetrics(self.font())
        txt = self.text().replace("&", "")
        text_w = fm.horizontalAdvance(txt) if txt else 0
        icon_w = (self.iconSize().width() + (6 if txt else 0)) if not self.icon().isNull() else 0
        pad_x = 16 if self._compact else 24
        h = 28 if self._compact else 34
        return QSize(max(28 if self._compact else 44, text_w + icon_w + pad_x), h)

    def minimumSizeHint(self) -> QSize:
        return self.sizeHint()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)

        spec = self._VARIANTS[self._variant]
        enabled = self.isEnabled()

        inset = 0.5 + self._press_t * 1.4
        rect = QRectF(self.rect()).adjusted(inset, inset, -inset, -inset)
        radius = 6.0 if self._compact else 7.0

        if not enabled:
            bg = QColor("#181715")
            border = QColor("#282521")
            text_col = QColor(PALETTE["text_dim"])
        else:
            base_bg = QColor(spec["bg"])
            hov_bg = QColor(spec["hover_bg"])
            prs_bg = QColor(spec["press_bg"])
            bg = _lerp_color(_lerp_color(base_bg, hov_bg, self._hover_t), prs_bg, self._press_t * 0.75)

            base_bd = QColor(spec["border"])
            hov_bd = QColor(spec["hover_border"])
            border = _lerp_color(base_bd, hov_bd, self._hover_t)
            text_col = QColor(spec["text"])

        path = QPainterPath()
        path.addRoundedRect(rect, radius, radius)

        p.fillPath(path, bg)

        # Crisp top hairline specular edge on hover for primary/secondary buttons
        if enabled and self._hover_t > 0.02 and self._variant != "ghost":
            edge_alpha = int(45 * self._hover_t * (1.0 - self._press_t * 0.6))
            p.setPen(QPen(QColor(255, 255, 255, edge_alpha), 1.0))
            p.drawLine(
                QPointF(rect.left() + radius, rect.top() + 0.8),
                QPointF(rect.right() - radius, rect.top() + 0.8),
            )

        # Clipped click ripple
        if enabled and self._ripple_active:
            p.save()
            p.setClipPath(path)
            max_r = max(rect.width(), rect.height()) * 1.15
            r = max_r * self._ripple_t
            alpha = int(58 * (1.0 - self._ripple_t))
            rip_col = QColor(spec["ripple"])
            rip_col.setAlpha(max(0, alpha))
            p.setPen(Qt.NoPen)
            p.setBrush(rip_col)
            p.drawEllipse(self._ripple_pos, r, r)
            p.restore()

        # Border
        p.setPen(QPen(border, 1.0))
        p.setBrush(Qt.NoBrush)
        p.drawPath(path)

        # Accessible keyboard focus indicator (R-32)
        if self.hasFocus():
            focus_pen = QPen(QColor(PALETTE["accent_hover"]), 1.8)
            p.setPen(focus_pen)
            p.drawRoundedRect(rect.adjusted(-1.0, -1.0, 1.0, 1.0), radius + 1.0, radius + 1.0)

        # Content: centered icon + label
        txt = self.text()
        has_icon = not self.icon().isNull()
        fm = QFontMetrics(self.font())
        text_w = fm.horizontalAdvance(txt) if txt else 0
        ico_sz = self.iconSize().width() if has_icon else 0
        gap = 6 if (has_icon and txt) else 0
        total_w = ico_sz + gap + text_w

        cx = rect.center().x() - total_w * 0.5
        if has_icon:
            iy = rect.center().y() - ico_sz * 0.5
            mode = QIcon.Mode.Normal if enabled else QIcon.Mode.Disabled
            self.icon().paint(p, QRectF(cx, iy, ico_sz, ico_sz).toRect(), Qt.AlignCenter, mode)
            cx += ico_sz + gap

        if txt:
            f = QFont(self.font())
            if self._variant == "primary":
                f.setWeight(QFont.Weight.DemiBold)
            p.setFont(f)
            p.setPen(text_col)
            text_rect = QRectF(cx, rect.top(), text_w + 4, rect.height())
            p.drawText(text_rect, Qt.AlignVCenter | Qt.AlignLeft, txt)

        p.end()


class AnimatedStageBar(QWidget):
    """Unified 4-stage pipeline bar with sliding vermilion underline, hover tint, and status metadata."""

    stage_clicked = Signal(int)

    def __init__(self, stages: list[tuple[str, str]], parent=None):
        super().__init__(parent)
        self._stages = list(stages)  # [(num_prefix, title), ...]
        self._subtitles = ["" for _ in stages]
        self._dot_colors = [PALETTE["text_dim"] for _ in stages]
        self._current_idx = 0
        self._hover_idx = -1
        self._hover_levels = [0.0 for _ in stages]
        self._indicator_x = 0.0
        self._indicator_w = 0.0
        self._slide_start = (0.0, 0.0)
        self._slide_end = (0.0, 0.0)
        self._ripple_idx = -1
        self._ripple_t = 0.0
        self._ripple_pos = QPointF()

        self.setMouseTracking(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setFixedHeight(54)

        self._slide_anim = QVariantAnimation(self)
        self._slide_anim.setDuration(220)
        self._slide_anim.setEasingCurve(QEasingCurve.OutCubic)
        self._slide_anim.valueChanged.connect(self._on_slide_val)

        self._hover_timer = QTimer(self)
        self._hover_timer.setInterval(16)
        self._hover_timer.timeout.connect(self._tick_hover)

        self._ripple_anim = QVariantAnimation(self)
        self._ripple_anim.setDuration(320)
        self._ripple_anim.setStartValue(0.0)
        self._ripple_anim.setEndValue(1.0)
        self._ripple_anim.setEasingCurve(QEasingCurve.OutCubic)
        self._ripple_anim.valueChanged.connect(self._on_ripple_val)
        self._ripple_anim.finished.connect(self._on_ripple_done)

    def _slot_rect(self, idx: int) -> QRectF:
        n = max(1, len(self._stages))
        gap = 8.0
        w = max(40.0, (self.width() - gap * (n - 1)) / n)
        return QRectF(idx * (w + gap), 0.0, w, float(self.height()))

    def current_index(self) -> int:
        return self._current_idx

    def set_current_index(self, idx: int, animate: bool = True):
        idx = max(0, min(len(self._stages) - 1, int(idx)))
        if idx == self._current_idx and self._indicator_w > 0:
            return
        self._current_idx = idx
        target = self._slot_rect(idx)
        if animate and self.width() > 0 and self._indicator_w > 0:
            self._slide_anim.stop()
            self._slide_start = (self._indicator_x, self._indicator_w)
            self._slide_end = (target.left(), target.width())
            self._slide_anim.setStartValue(0.0)
            self._slide_anim.setEndValue(1.0)
            self._slide_anim.start()
        else:
            self._indicator_x = target.left()
            self._indicator_w = target.width()
            self.update()

    def set_stage_meta(self, idx: int, subtitle: str, status_color: str | None = None):
        if not (0 <= idx < len(self._stages)):
            return
        self._subtitles[idx] = subtitle
        if status_color:
            self._dot_colors[idx] = status_color
        self.update()

    def _on_slide_val(self, val):
        t = float(val)
        sx, sw = self._slide_start
        ex, ew = self._slide_end
        self._indicator_x = sx + (ex - sx) * t
        self._indicator_w = sw + (ew - sw) * t
        self.update()

    def _tick_hover(self):
        changed = False
        active_any = False
        for i in range(len(self._hover_levels)):
            target = 1.0 if i == self._hover_idx else 0.0
            cur = self._hover_levels[i]
            diff = target - cur
            if abs(diff) > 0.01:
                self._hover_levels[i] = cur + diff * 0.25
                changed = True
                active_any = True
            elif cur != target:
                self._hover_levels[i] = target
                changed = True
        if changed:
            self.update()
        if not active_any:
            self._hover_timer.stop()

    def _on_ripple_val(self, val):
        self._ripple_t = float(val)
        self.update()

    def _on_ripple_done(self):
        self._ripple_idx = -1
        self._ripple_t = 0.0
        self.update()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        target = self._slot_rect(self._current_idx)
        self._indicator_x = target.left()
        self._indicator_w = target.width()

    def mouseMoveEvent(self, event):
        pos = event.position()
        hit = -1
        for i in range(len(self._stages)):
            if self._slot_rect(i).contains(pos):
                hit = i
                break
        if hit != self._hover_idx:
            self._hover_idx = hit
            if not self._hover_timer.isActive():
                self._hover_timer.start()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event):
        if self._hover_idx != -1:
            self._hover_idx = -1
            if not self._hover_timer.isActive():
                self._hover_timer.start()
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            pos = event.position()
            for i in range(len(self._stages)):
                if self._slot_rect(i).contains(pos):
                    self._ripple_idx = i
                    self._ripple_pos = pos
                    self._ripple_anim.stop()
                    self._ripple_anim.start()
                    self.set_current_index(i, animate=True)
                    self.stage_clicked.emit(i)
                    break
        super().mousePressEvent(event)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Right:
            nxt = (self._current_idx + 1) % len(self._stages)
            self.set_current_index(nxt, animate=True)
            self.stage_clicked.emit(nxt)
            return
        if event.key() == Qt.Key_Left:
            prv = (self._current_idx - 1) % len(self._stages)
            self.set_current_index(prv, animate=True)
            self.stage_clicked.emit(prv)
            return
        super().keyPressEvent(event)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)

        for i, (num, title) in enumerate(self._stages):
            r = self._slot_rect(i).adjusted(0.5, 1.0, -0.5, -1.0)
            active = i == self._current_idx
            ht = self._hover_levels[i]

            base_bg = QColor("#211E1B" if active else PALETTE["surface"])
            hov_bg = QColor("#2A2622")
            bg = _lerp_color(base_bg, hov_bg, ht)
            border = QColor("#4C4339" if active else PALETTE["border"])
            if ht > 0.05 and not active:
                border = _lerp_color(border, QColor(PALETTE["border_strong"]), ht)

            path = QPainterPath()
            path.addRoundedRect(r, 8.0, 8.0)
            p.fillPath(path, bg)

            if self._ripple_idx == i:
                p.save()
                p.setClipPath(path)
                rad = r.width() * 0.9 * self._ripple_t
                rc = QColor(PALETTE["accent_hover"])
                rc.setAlpha(int(48 * (1.0 - self._ripple_t)))
                p.setPen(Qt.NoPen)
                p.setBrush(rc)
                p.drawEllipse(self._ripple_pos, rad, rad)
                p.restore()

            p.setPen(QPen(border, 1.0))
            p.setBrush(Qt.NoBrush)
            p.drawPath(path)

            # Stage number badge + title
            f_num = monospace_font(9, bold=True)
            p.setFont(f_num)
            p.setPen(QColor(PALETTE["accent_hover"] if active else PALETTE["text_dim"]))
            p.drawText(QRectF(r.left() + 12, r.top() + 7, 26, 18), Qt.AlignVCenter | Qt.AlignLeft, num)

            f_title = QFont(self.font())
            f_title.setPointSize(10)
            f_title.setWeight(QFont.Weight.DemiBold if active else QFont.Weight.Medium)
            p.setFont(f_title)
            p.setPen(QColor(PALETTE["text"] if active else "#CBC5BC"))
            p.drawText(QRectF(r.left() + 36, r.top() + 6, r.width() - 48, 20), Qt.AlignVCenter | Qt.AlignLeft, title)

            # Status dot + secondary meta
            dot_col = QColor(self._dot_colors[i])
            p.setPen(Qt.NoPen)
            p.setBrush(dot_col)
            p.drawEllipse(QPointF(r.left() + 17, r.top() + 36), 3.2, 3.2)

            f_sub = QFont(self.font())
            f_sub.setPointSize(9)
            p.setFont(f_sub)
            p.setPen(QColor(PALETTE["text_muted"] if active else PALETTE["text_dim"]))
            sub_txt = self._subtitles[i] or "Siap"
            p.drawText(QRectF(r.left() + 26, r.top() + 26, r.width() - 36, 20), Qt.AlignVCenter | Qt.AlignLeft, sub_txt)

        # Sliding active bottom accent bar
        if self._indicator_w > 24:
            ind_rect = QRectF(self._indicator_x + 12, self.height() - 4.0, self._indicator_w - 24, 3.0)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(PALETTE["accent"]))
            p.drawRoundedRect(ind_rect, 1.5, 1.5)

        if self.hasFocus():
            focus_r = self._slot_rect(self._current_idx).adjusted(1.5, 2.0, -1.5, -2.0)
            p.setPen(QPen(QColor(PALETTE["accent_hover"]), 1.5))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(focus_r, 8.0, 8.0)

        p.end()


class AnimatedProgressBar(QProgressBar):
    """Smoothly interpolated progress bar with subtle active sweep shimmer."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._disp_val = 0.0
        self._shimmer_t = 0.0
        self.setRange(0, 100)
        self.setFixedHeight(16)
        self.setTextVisible(True)

        self._val_anim = QVariantAnimation(self)
        self._val_anim.setDuration(220)
        self._val_anim.setEasingCurve(QEasingCurve.OutCubic)
        self._val_anim.valueChanged.connect(self._on_val_anim)

        self._shimmer_timer = QTimer(self)
        self._shimmer_timer.setInterval(33)
        self._shimmer_timer.timeout.connect(self._tick_shimmer)

        self.setValue(0)

    def _on_val_anim(self, val):
        self._disp_val = float(val)
        self.update()

    def _tick_shimmer(self):
        if not self.isVisible() or self.value() <= 0 or self.value() >= 100:
            self._shimmer_timer.stop()
            return
        self._shimmer_t = (self._shimmer_t + 0.035) % 1.4
        self.update()

    def setValue(self, value: int):
        v = max(self.minimum(), min(self.maximum(), int(value)))
        prev = self.value()
        super().setValue(v)
        if abs(float(v) - self._disp_val) > 0.2:
            self._val_anim.stop()
            self._val_anim.setStartValue(self._disp_val)
            self._val_anim.setEndValue(float(v))
            self._val_anim.start()
        else:
            self._disp_val = float(v)
        if 0 < v < 100:
            if not self._shimmer_timer.isActive():
                self._shimmer_timer.start()
        else:
            self._shimmer_timer.stop()
        if prev != v:
            self.update()

    def hideEvent(self, event):
        self._shimmer_timer.stop()
        super().hideEvent(event)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)

        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        r = 6.0

        track_path = QPainterPath()
        track_path.addRoundedRect(rect, r, r)
        p.fillPath(track_path, QColor("#0F0E0D"))
        p.setPen(QPen(QColor(PALETTE["border"]), 1.0))
        p.drawPath(track_path)

        span = max(1, self.maximum() - self.minimum())
        ratio = max(0.0, min(1.0, (self._disp_val - self.minimum()) / span))
        if ratio > 0.0:
            fill_w = max(8.0, rect.width() * ratio)
            fill_rect = QRectF(rect.left(), rect.top(), min(rect.width(), fill_w), rect.height())
            fill_col = QColor(PALETTE["success"] if ratio >= 0.999 else PALETTE["accent"])

            p.save()
            p.setClipPath(track_path)
            fill_path = QPainterPath()
            fill_path.addRoundedRect(fill_rect, r, r)
            p.fillPath(fill_path, fill_col)

            if 0.0 < ratio < 0.999:
                sx = rect.left() + fill_rect.width() * (self._shimmer_t - 0.25)
                sw = 56.0
                grad = QLinearGradient(sx, 0, sx + sw, 0)
                grad.setColorAt(0.0, QColor(255, 255, 255, 0))
                grad.setColorAt(0.5, QColor(255, 255, 255, 52))
                grad.setColorAt(1.0, QColor(255, 255, 255, 0))
                p.setClipPath(fill_path)
                p.fillRect(fill_rect, grad)
            p.restore()

        if self.isTextVisible():
            f = monospace_font(9, bold=True)
            p.setFont(f)
            p.setPen(QColor(PALETTE["text"]))
            p.drawText(rect, Qt.AlignCenter, f"{self.value()}%")

        p.end()


def fade_in_widget(widget: QWidget, duration_ms: int = 140):
    """Smooth opacity entrance for view transitions, removing QGraphicsEffect afterward to avoid scroll glitches."""
    if widget is None:
        return
    effect = QGraphicsOpacityEffect(widget)
    widget.setGraphicsEffect(effect)
    anim = QVariantAnimation(widget)
    anim.setDuration(duration_ms)
    anim.setStartValue(0.35)
    anim.setEndValue(1.0)
    anim.setEasingCurve(QEasingCurve.OutCubic)
    anim.valueChanged.connect(lambda v, eff=effect: eff.setOpacity(float(v)))

    def _cleanup():
        if widget.graphicsEffect() is effect:
            widget.setGraphicsEffect(None)

    anim.finished.connect(_cleanup)
    widget._jimat_fade_anim = anim
    anim.start(QAbstractAnimation.DeleteWhenStopped)


class ErrorDetailDialog(QDialog):
    """Readable detail viewer for failed jobs or full file logs with 1-click clipboard copy."""

    def __init__(self, title_text: str, detail_text: str, file_path: str = "", parent=None):
        super().__init__(parent)
        self.file_path = file_path
        self.setWindowTitle(f"Detail Log | {title_text}")
        self.resize(700, 380)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(10)

        hdr = QLabel(title_text)
        hdr.setStyleSheet(f"font-size:14px; font-weight:700; color:{PALETTE['text']};")
        layout.addWidget(hdr)

        self.viewer = QTextEdit()
        self.viewer.setReadOnly(True)
        self.viewer.setFont(monospace_font(10))
        self.viewer.setPlainText(detail_text or "-")
        layout.addWidget(self.viewer, 1)

        btns = QHBoxLayout()
        btns.setSpacing(8)
        self.copy_btn = AnimatedButton("Salin Pesan", icon_name="export", variant="secondary")
        self.copy_btn.clicked.connect(self._copy_text)
        btns.addWidget(self.copy_btn)

        if file_path and os.path.exists(file_path):
            open_btn = AnimatedButton("Buka File", icon_name="open", variant="ghost")
            open_btn.clicked.connect(lambda: safe_open_path(file_path, self))
            btns.addWidget(open_btn)

        btns.addStretch()
        close_btn = AnimatedButton("Tutup", variant="primary")
        close_btn.clicked.connect(self.accept)
        btns.addWidget(close_btn)
        layout.addLayout(btns)

    def _copy_text(self):
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(self.viewer.toPlainText())
        self.copy_btn.setText("Tersalin!")
        QTimer.singleShot(1400, lambda: self.copy_btn.setText("Salin Pesan"))


def build_app_stylesheet() -> str:
    return f"""
        QMainWindow {{
            background: {PALETTE['bg']};
        }}
        QWidget {{
            color: {PALETTE['text']};
            font-family: 'Segoe UI Variable Text', 'Segoe UI', sans-serif;
            font-size: 13px;
        }}
        QAbstractScrollArea, QScrollArea {{
            background: transparent;
            border: none;
        }}
        QWidget#PartScroll, QWidget#PartCards {{
            background: {PALETTE['bg']};
        }}
        QFrame#Panel, QFrame#PartCard {{
            background: rgba(26, 25, 23, 240);
            border: 1px solid {PALETTE['border']};
            border-radius: 9px;
        }}
        QFrame#Panel:focus-within {{
            border-color: {PALETTE['border_strong']};
        }}
        QFrame#PartCard:hover {{
            border-color: {PALETTE['border_strong']};
        }}
        QLabel#AppTitle {{
            font-size: 20px;
            font-weight: 800;
            letter-spacing: 0.4px;
            color: {PALETTE['text']};
        }}
        QLabel#Subtitle {{
            color: {PALETTE['text_muted']};
            font-size: 12px;
        }}
        QLabel#PartTitle {{
            font-size: 15px;
            font-weight: 700;
            color: {PALETTE['text']};
        }}
        QLabel#Timestamp, QLabel#FileLabel {{
            color: {PALETTE['text_muted']};
            font-family: '{MONO_FONT_FAMILY}', monospace;
            font-size: 12px;
        }}
        QLabel#Preview {{
            color: #D9D4CB;
            line-height: 1.35;
        }}
        QLabel#Status {{
            font-weight: 700;
        }}
        QLabel#Overview {{
            font-size: 15px;
            font-weight: 700;
        }}
        QTabWidget::pane {{
            border: 1px solid {PALETTE['border']};
            border-radius: 9px;
            background: rgba(18, 17, 16, 230);
        }}
        QTableWidget {{
            background: #141312;
            alternate-background-color: #181715;
            border: 1px solid {PALETTE['border']};
            gridline-color: #25221E;
            border-radius: 6px;
            selection-background-color: #36251F;
            selection-color: {PALETTE['text']};
        }}
        QTableWidget::item {{
            padding: 4px 6px;
        }}
        QHeaderView::section {{
            background: #1F1D1A;
            color: #D2CCC2;
            border: none;
            border-right: 1px solid {PALETTE['border']};
            border-bottom: 1px solid {PALETTE['border']};
            padding: 7px 8px;
            font-weight: 700;
        }}
        QTextEdit, QLineEdit, QSpinBox, QComboBox {{
            background: #141312;
            border: 1px solid {PALETTE['border']};
            border-radius: 7px;
            padding: 5px 8px;
            color: {PALETTE['text']};
        }}
        QTextEdit:focus, QLineEdit:focus, QSpinBox:focus, QComboBox:focus {{
            border-color: {PALETTE['accent']};
        }}
        QComboBox QAbstractItemView {{
            background: {PALETTE['surface']};
            border: 1px solid {PALETTE['border_strong']};
            selection-background-color: {PALETTE['accent_tint']};
            selection-color: {PALETTE['text']};
        }}
        QCheckBox {{
            spacing: 7px;
            color: #DFDAD0;
        }}
        QCheckBox::indicator {{
            width: 15px;
            height: 15px;
            border-radius: 4px;
            border: 1px solid {PALETTE['border_strong']};
            background: #141312;
        }}
        QCheckBox::indicator:checked {{
            background: {PALETTE['accent']};
            border-color: {PALETTE['accent_hover']};
        }}
        QListWidget {{
            background: #141312;
            border: 1px solid {PALETTE['border']};
            border-radius: 6px;
        }}
        QSlider::groove:horizontal {{
            background: #141312;
            border: 1px solid {PALETTE['border']};
            height: 6px;
            border-radius: 3px;
        }}
        QSlider::sub-page:horizontal {{
            background: {PALETTE['accent']};
            border-radius: 3px;
        }}
        QSlider::handle:horizontal {{
            background: {PALETTE['text']};
            border: 1px solid {PALETTE['accent']};
            width: 13px;
            height: 13px;
            margin: -5px 0;
            border-radius: 6px;
        }}
        QSplitter::handle:vertical {{
            background: {PALETTE['border']};
            height: 4px;
            margin: 2px 12px;
            border-radius: 2px;
        }}
        QScrollBar:vertical {{
            background: transparent;
            width: 9px;
            margin: 2px;
        }}
        QScrollBar::handle:vertical {{
            background: #38332E;
            border-radius: 4px;
            min-height: 28px;
        }}
        QScrollBar::handle:vertical:hover {{
            background: #4F4841;
        }}
        QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
        QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
            background: transparent;
            height: 0px;
        }}
    """
