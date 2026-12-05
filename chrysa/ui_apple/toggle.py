"""A mobile-style toggle switch, the two-way segmented control and the SOMNIUM / Veil / Chrysa destination switch."""

from __future__ import annotations

from PyQt6.QtCore import QEasingCurve, QPropertyAnimation, QRectF, QSize, Qt, pyqtProperty, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen
from PyQt6.QtWidgets import QAbstractButton, QHBoxLayout, QSizePolicy, QWidget

from . import theme



class ToggleSwitch(QAbstractButton):
    """Checked = thumb on the right. ``toggled(bool)`` fires on every change."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setFixedSize(QSize(76, 40))
        self._position = 0.0  # 0 = left, 1 = right
        self._animation = QPropertyAnimation(self, b"position", self)
        self._animation.setDuration(theme.ms("quick"))
        self._animation.setEasingCurve(QEasingCurve.Type.InOutQuad)
        self.toggled.connect(self._animate)

    def sizeHint(self) -> QSize:
        return QSize(76, 40)

    def _animate(self, checked: bool) -> None:
        self._animation.stop()
        self._animation.setStartValue(self._position)
        self._animation.setEndValue(1.0 if checked else 0.0)
        self._animation.start()

    def set_checked_silently(self, checked: bool) -> None:
        """Move the switch without emitting ``toggled`` (for syncing two switches)."""
        if checked == self.isChecked():
            return
        blocked = self.blockSignals(True)
        self.setChecked(checked)
        self.blockSignals(blocked)
        self._animate(checked)

    def _get_position(self) -> float:
        return self._position

    def _set_position(self, value: float) -> None:
        self._position = value
        self.update()

    position = pyqtProperty(float, fget=_get_position, fset=_set_position)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        radius = rect.height() / 2
        painter.setPen(QPen(QColor(theme.ACCENT if self.hasFocus() else theme.BORDER), 1.6))
        painter.setBrush(QColor(theme.SURFACE))
        painter.drawRoundedRect(rect, radius, radius)
        diameter = rect.height() - 8
        x = rect.left() + 4 + (rect.width() - diameter - 8) * self._position
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(theme.ACCENT if self.isEnabled() else theme.BORDER))
        painter.drawEllipse(QRectF(x, rect.top() + 4, diameter, diameter))


class SegmentedControl(QAbstractButton):
    """Two labelled segments with a sliding thumb. Checked = the right segment.

    Behaves like the toggle it replaces (``toggled(bool)``, ``set_checked_silently``) and also
    answers to Left/Right and Space when focused, so it works without a mouse.
    """

    def __init__(self, left: str, right: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._labels = (left, right)
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setFixedHeight(32)
        self._position = 0.0
        self._ring = False  # draw the focus ring only for keyboard focus
        self._animation = QPropertyAnimation(self, b"position", self)
        self._animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.toggled.connect(self._animate)

    def sizeHint(self) -> QSize:
        metrics = QFontMetrics(theme.type_font("bodyEmphasis"))
        width = max(metrics.horizontalAdvance(text) for text in self._labels) + 36
        return QSize(width * 2 + 6, 32)

    def minimumSizeHint(self) -> QSize:
        return self.sizeHint()

    def _animate(self, checked: bool) -> None:
        self._animation.stop()
        self._animation.setDuration(theme.ms("quick"))
        self._animation.setStartValue(self._position)  # from where the thumb is now: interruptible
        self._animation.setEndValue(1.0 if checked else 0.0)
        self._animation.start()

    def set_checked_silently(self, checked: bool) -> None:
        """Move the control without emitting ``toggled`` (for syncing from code)."""
        if checked == self.isChecked():
            return
        blocked = self.blockSignals(True)
        self.setChecked(checked)
        self.blockSignals(blocked)
        self._animate(checked)

    def focusInEvent(self, event) -> None:
        self._ring = event.reason() in (
            Qt.FocusReason.TabFocusReason, Qt.FocusReason.BacktabFocusReason, Qt.FocusReason.ShortcutFocusReason
        )
        super().focusInEvent(event)

    def mousePressEvent(self, event) -> None:  # respond on press, not release
        self.setChecked(event.position().x() >= self.width() / 2)
        event.accept()

    def mouseReleaseEvent(self, event) -> None:
        event.accept()

    def keyPressEvent(self, event) -> None:
        key = event.key()
        if key == Qt.Key.Key_Left:
            self.setChecked(False)
        elif key == Qt.Key.Key_Right:
            self.setChecked(True)
        elif key in (Qt.Key.Key_Space, Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.setChecked(not self.isChecked())
        else:
            super().keyPressEvent(event)

    def _get_position(self) -> float:
        return self._position

    def _set_position(self, value: float) -> None:
        self._position = value
        self.update()

    position = pyqtProperty(float, fget=_get_position, fset=_set_position)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        track = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        radius = theme.RADIUS_S + 2
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(_tint(0.09))
        painter.drawRoundedRect(track, radius, radius)
        half = track.width() / 2
        thumb = QRectF(track.left() + 2 + (half - 2) * self._position, track.top() + 2, half - 2, track.height() - 4)
        painter.setBrush(QColor("#636366") if theme.SCHEME == "dark" else QColor("#ffffff"))
        painter.drawRoundedRect(thumb, radius - 2, radius - 2)
        if self.hasFocus() and self._ring:
            painter.setBrush(Qt.BrushStyle.NoBrush)
            ring = QColor(theme.ACCENT)
            ring.setAlphaF(0.85)
            painter.setPen(QPen(ring, 2))
            painter.drawRoundedRect(track.adjusted(-0.5, -0.5, 0.5, 0.5), radius, radius)
        painter.setFont(theme.type_font("bodyEmphasis"))
        for index, text in enumerate(self._labels):
            cell = QRectF(track.left() + half * index, track.top(), half, track.height())
            active = self.isChecked() == bool(index)
            painter.setPen(QColor(theme.TEXT if active else theme.TEXT_MUTED))
            painter.drawText(cell, Qt.AlignmentFlag.AlignCenter, text)
        painter.end()


def _tint(alpha: float) -> QColor:
    colour = QColor(theme.TEXT)
    colour.setAlphaF(alpha)
    return colour


class DestinationControl(QWidget):
    """Any number of equal-width labelled segments with one sliding thumb (the top-level destinations).

    The same track, thumb, radii and type as :class:`SegmentedControl`. The thumb glides from wherever it is
    (so a click mid-slide simply turns it around) and each label brightens as the thumb arrives under it.
    Left/Right, Home/End and Space work when it has keyboard focus.
    """

    currentChanged = pyqtSignal(int)
    PAD = 18  # horizontal room either side of the widest label

    def __init__(self, labels: list[str] | tuple[str, ...], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._labels = tuple(labels)
        self._index = 0
        self._position = 0.0  # in segments: 0 = first, 1 = second...
        self._hover = -1
        self._pressed = -1
        self._ring = False
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setMouseTracking(True)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        self.setFixedHeight(32)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self._animation = QPropertyAnimation(self, b"position", self)
        self._animation.setEasingCurve(QEasingCurve.Type.OutCubic)

    # ---- geometry
    def _font(self, text: str) -> QFont:
        font = theme.type_font("bodyEmphasis")
        if text.isupper() and len(text) > 1:  # all capitals read better with a little air between them
            font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 0.6)
        return font

    def _segment_width(self) -> int:
        return max(QFontMetrics(self._font(text)).horizontalAdvance(text) for text in self._labels) + 2 * self.PAD

    def sizeHint(self) -> QSize:
        return QSize(self._segment_width() * len(self._labels) + 6, 32)

    def minimumSizeHint(self) -> QSize:
        return self.sizeHint()

    def _track(self) -> QRectF:
        return QRectF(self.rect()).adjusted(1, 1, -1, -1)

    def _cell(self, index: float) -> QRectF:
        track = self._track()
        width = (track.width() - 4) / len(self._labels)
        return QRectF(track.left() + 2 + width * index, track.top() + 2, width, track.height() - 4)

    def _index_at(self, x: float) -> int:
        track = self._track()
        width = (track.width() - 4) / len(self._labels)
        return max(0, min(len(self._labels) - 1, int((x - track.left() - 2) // width)))

    # ---- state
    def index(self) -> int:
        return self._index

    def label(self, index: int) -> str:
        return self._labels[index]

    def set_index(self, index: int, emit: bool = True, animate: bool = True) -> None:
        index = max(0, min(len(self._labels) - 1, index))
        changed = index != self._index
        if not changed and (self._animation.state() == QPropertyAnimation.State.Running
                            or abs(self._position - index) < 0.001):
            return  # already there, or on its way
        self._index = index
        self.setAccessibleDescription(self._labels[index])
        self._animation.stop()
        distance = abs(index - self._position)
        if animate and distance > 0.001 and self.isVisible():
            # Longer trips take a little longer, so the speed (not just the time) feels the same.
            self._animation.setDuration(theme.ms(min(300, 170 + int(70 * distance))))
            self._animation.setStartValue(self._position)
            self._animation.setEndValue(float(index))
            self._animation.start()
        else:
            self._set_position(float(index))
        if changed and emit:
            self.currentChanged.emit(index)

    def _get_position(self) -> float:
        return self._position

    def _set_position(self, value: float) -> None:
        self._position = value
        self.update()

    position = pyqtProperty(float, fget=_get_position, fset=_set_position)

    # ---- input
    def focusInEvent(self, event) -> None:
        self._ring = event.reason() in (
            Qt.FocusReason.TabFocusReason, Qt.FocusReason.BacktabFocusReason, Qt.FocusReason.ShortcutFocusReason
        )
        super().focusInEvent(event)

    def mouseMoveEvent(self, event) -> None:
        hover = self._index_at(event.position().x())
        if hover != self._hover:
            self._hover = hover
            self.update()

    def leaveEvent(self, event) -> None:
        self._hover = self._pressed = -1
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:  # respond on press, not release, like the two-way control
        if event.button() != Qt.MouseButton.LeftButton:
            return
        self._pressed = self._index_at(event.position().x())
        self.set_index(self._pressed)
        event.accept()

    def mouseReleaseEvent(self, event) -> None:
        self._pressed = -1
        self.update()
        event.accept()

    def keyPressEvent(self, event) -> None:
        key = event.key()
        last = len(self._labels) - 1
        if key == Qt.Key.Key_Left:
            self.set_index(self._index - 1)
        elif key == Qt.Key.Key_Right:
            self.set_index(self._index + 1)
        elif key == Qt.Key.Key_Home:
            self.set_index(0)
        elif key == Qt.Key.Key_End:
            self.set_index(last)
        elif key in (Qt.Key.Key_Space, Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.set_index((self._index + 1) % len(self._labels))
        else:
            super().keyPressEvent(event)

    # ---- painting
    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        track = self._track()
        radius = theme.RADIUS_S + 2
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(_tint(0.09))
        painter.drawRoundedRect(track, radius, radius)
        for cell_index in {self._hover, self._pressed} - {-1}:
            if abs(cell_index - self._position) > 0.5:  # feedback on segments the thumb is not covering
                painter.setBrush(_tint(0.09 if cell_index == self._pressed else 0.05))
                painter.drawRoundedRect(self._cell(cell_index), radius - 2, radius - 2)
        thumb = self._cell(self._position)
        if self._pressed >= 0 and abs(self._pressed - self._position) < 0.5:
            thumb = thumb.adjusted(1, 1, -1, -1)  # a pressed thumb sinks a touch
        painter.setBrush(QColor("#636366") if theme.SCHEME == "dark" else QColor("#ffffff"))
        painter.drawRoundedRect(thumb, radius - 2, radius - 2)
        if self.hasFocus() and self._ring:
            painter.setBrush(Qt.BrushStyle.NoBrush)
            ring = QColor(theme.ACCENT)
            ring.setAlphaF(0.85)
            painter.setPen(QPen(ring, 2))
            painter.drawRoundedRect(track.adjusted(-0.5, -0.5, 0.5, 0.5), radius, radius)
        muted, strong = QColor(theme.TEXT_MUTED), QColor(theme.TEXT)
        for index, text in enumerate(self._labels):
            near = max(0.0, 1.0 - abs(index - self._position))  # 1 under the thumb, 0 a segment away
            if index == self._hover and near < 0.5:
                near = max(near, 0.35)
            colour = QColor(
                round(muted.red() + (strong.red() - muted.red()) * near),
                round(muted.green() + (strong.green() - muted.green()) * near),
                round(muted.blue() + (strong.blue() - muted.blue()) * near),
            )
            painter.setPen(colour)
            painter.setFont(self._font(text))
            painter.drawText(self._cell(index), Qt.AlignmentFlag.AlignCenter, text)
        painter.end()


class ModeSwitch(QWidget):
    """``SOMNIUM | Veil | Chrysa``: cinematic intelligence, discovery and acquisition, the Library."""

    DESTINATIONS = (("somnium", "SOMNIUM"), ("veil", "Veil"), ("chrysa", "Chrysa"))
    destinationChanged = pyqtSignal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.toggle = DestinationControl([label for _key, label in self.DESTINATIONS])
        self.toggle.set_index(self.keys().index("chrysa"), emit=False, animate=False)
        self.toggle.setToolTip("SOMNIUM (Ctrl+1) · Veil: search & download (Ctrl+2) · Chrysa: your library (Ctrl+3)")
        self.toggle.setAccessibleName("Destination")
        self.toggle.currentChanged.connect(lambda index: self.destinationChanged.emit(self.keys()[index]))
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.toggle)

    @classmethod
    def keys(cls) -> list[str]:
        return [key for key, _label in cls.DESTINATIONS]

    def destination(self) -> str:
        return self.keys()[self.toggle.index()]

    def set_destination(self, key: str, emit: bool = False) -> None:
        self.toggle.set_index(self.keys().index(key), emit=emit)

    def apply_theme(self) -> None:
        self.toggle.update()
