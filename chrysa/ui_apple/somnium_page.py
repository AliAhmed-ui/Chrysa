"""Somnium archive, scene and dialogue analysis views."""

from __future__ import annotations

import html
import math
import re
from dataclasses import dataclass
from pathlib import Path

from PyQt6.QtCore import QEvent, QEasingCurve, QPoint, QPointF, QRectF, QSize, Qt, QTimer, QVariantAnimation, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QFontMetricsF, QKeySequence, QLinearGradient, QPainter, QPainterPath, QPen, QShortcut
from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QToolButton,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from ..models import Media, format_clock, format_duration, plural
from ..somnium import dialogue, transcription
from . import icons, theme
from .pages import SeasonBox
from .signature import Rule, heading
from .somnium_posters import PosterView
from .widgets import PlayButton, SmoothScrollArea, paint_placeholder

KICKER_TRACKING = 1.6


def canvas() -> QColor:
    return QColor(theme.GRAPHITE)


def white(alpha: float) -> QColor:
    colour = QColor(theme.SILVER)
    colour.setAlphaF(alpha)
    return colour


def kicker_font(size: int = 11) -> QFont:
    font = theme.ui_font(size, QFont.Weight.Bold)
    font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, KICKER_TRACKING)
    return font


def describe(media: Media | None, fallback: str) -> tuple[str, str]:
    """(heading, detail) for an item: the show and its episode, or the film and its year."""
    if media is None:
        return fallback, ""
    if media.is_episode:
        return media.show_title or media.title, "  ·  ".join(p for p in (media.episode_code, media.title) if p)
    kind = "Movie" if media.kind == "movie" else "Video"
    return media.title, "  ·  ".join(p for p in (kind, str(media.year or "")) if p)


def _style() -> str:
    return f"""
#somniumPage QLabel {{ background: transparent; color: {theme.SILVER}; }}
#somniumPage QLabel#smTitle {{
    color: {theme.TEXT}; font-family: "{theme.DISPLAY_FAMILY}"; font-size: {theme.TYPE['largeTitle'][0]}px; font-weight: 500;
}}
#somniumPage QLabel#smSection {{
    color: {theme.TEXT}; font-family: "{theme.DISPLAY_FAMILY}"; font-size: {theme.TYPE['title'][0]}px; font-weight: 500;
}}
#somniumPage QLabel#smBody {{ color: {theme.SILVER}; font-size: {theme.TYPE['body'][0]}px; }}
#somniumPage QLabel#smMeta, #somniumPage QLabel#smKicker, #somniumPage QLabel#smStatus {{
    color: {theme.SILVER_DIM}; font-size: {theme.TYPE['footnote'][0]}px;
}}
#somniumPage QCheckBox {{ color: {theme.SILVER}; }}
#somniumPage QComboBox, #somniumPage QPushButton#smQuiet, #somniumPage QLineEdit#smSearch {{
    background: {theme.GRAPHITE_RAISED}; color: {theme.TEXT}; border: 1px solid {theme.GRAPHITE_SEAM};
    border-radius: {theme.RADIUS_S}px; min-height: 24px;
}}
#somniumPage QPushButton#smQuiet:hover, #somniumPage QComboBox:hover {{ background: {theme.mix(theme.GRAPHITE_RAISED, theme.SILVER, 0.09)}; }}
#somniumPage QComboBox:focus, #somniumPage QPushButton#smQuiet:focus, #somniumPage QLineEdit#smSearch:focus {{
    border-color: {theme.SILVER};
}}
#somniumPage QLineEdit#smSearch {{ min-height: 28px; padding: 5px 12px; }}
#somniumPage QPushButton#smLink, #somniumPage QToolButton#smBack {{
    background: transparent; border: 1px solid transparent; color: {theme.SILVER}; padding: 5px 8px;
    font-size: {theme.TYPE['callout'][0]}px;
}}
#somniumPage QPushButton#smLink:hover, #somniumPage QToolButton#smBack:hover {{ background: {theme.GRAPHITE_RAISED}; }}
#somniumPage QPushButton#smLink:focus, #somniumPage QToolButton#smBack:focus {{ border-color: {theme.SILVER}; }}
#somniumPage QLabel#smQuote {{
    color: {theme.TEXT}; font-family: "{theme.DISPLAY_FAMILY}"; font-size: 24px; font-weight: 500;
}}
#somniumPage #quietRule {{ background: {theme.GRAPHITE_SEAM}; }}
#somniumPage QScrollArea, #somniumPage QScrollArea > QWidget > QWidget {{ background: transparent; }}
"""


# ---------------------------------------------------------------------------
# contact sheet
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class SheetEntry:
    path: str | None
    title: str            # first caption line (titles) or hover caption (moments)
    detail: str           # second caption line, or the timecode
    payload: object       # handed back on click
    palette: list | None = None
    tooltip: str = ""


class ContactSheet(QWidget):
    """A justified grid of frames, painted (only the exposed cells), loaded lazily through ImageLoader.

    ``style``: ``"titles"`` (large, caption under), ``"moments"`` (tight, caption on hover) or ``"frames"``
    (timecode and palette under each frame).
    """

    activated = pyqtSignal(object)
    menuRequested = pyqtSignal(object, QPoint)

    STYLES = {  # target tile width, gap, caption height under the picture
        "titles": (292, 18, 50),
        "moments": (264, 6, 0),
        "frames": (240, 12, 34),
        "scenes": (255, 14, 52),
    }

    def __init__(self, images, style: str = "moments", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._images = images
        self._style = style
        self._entries: list[SheetEntry] = []
        self._cells: list[QRectF] = []
        self._columns, self._row_height, self._column_width = 1, 1, 1
        self._hover = -1
        self._hover_level = 0.0
        self._pressed = -1
        self._active = 0
        self.setAccessibleName({"titles": "Analysed titles", "moments": "Moments", "frames": "Film frames", "scenes": "Scene timeline"}[style])
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._fade = QVariantAnimation(self)
        self._fade.setDuration(theme.ms(140))
        self._fade.setStartValue(0.0)
        self._fade.setEndValue(1.0)
        self._fade.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._fade.valueChanged.connect(self._set_hover_level)

    def set_entries(self, entries: list[SheetEntry]) -> None:
        self._entries = list(entries)
        self._active = min(self._active, max(0, len(entries) - 1))
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus if entries else Qt.FocusPolicy.NoFocus)
        self._describe_active()
        self._hover = -1
        self._layout()
        self.update()

    def entries(self) -> list[SheetEntry]:
        return list(self._entries)

    def _set_hover_level(self, value) -> None:
        self._hover_level = float(value)
        if 0 <= self._hover < len(self._cells):
            self.update(self._cells[self._hover].adjusted(-2, -2, 2, 2).toAlignedRect())

    def _layout(self) -> None:
        target, gap, caption = self.STYLES[self._style]
        width = max(1, self.width())
        columns = max(2, int((width + gap) // (target + gap)))
        cell_w = (width - gap * (columns - 1)) / columns
        pic_h = round(cell_w * 9 / 16)
        self._columns = columns
        self._row_height = max(1, pic_h + caption + gap)
        self._column_width = max(1, cell_w + gap)
        self._cells = []
        for index in range(len(self._entries)):
            row, column = divmod(index, columns)
            self._cells.append(QRectF(column * (cell_w + gap), row * (pic_h + caption + gap), cell_w, pic_h))
        rows = math.ceil(len(self._entries) / columns) if self._entries else 0
        self.setFixedHeight(max(0, rows * (pic_h + caption + gap) - gap))

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if event.oldSize().width() != event.size().width():
            self._layout()

    def _index_at(self, pos: QPointF) -> int:
        caption = self.STYLES[self._style][2]
        row = math.floor(pos.y() / self._row_height)
        column = math.floor(pos.x() / self._column_width)
        index = row * self._columns + column
        if row >= 0 and 0 <= column < self._columns and index < len(self._cells):
            if self._cells[index].adjusted(0, 0, 0, caption).contains(pos):
                return index
        return -1

    def event(self, event) -> bool:
        if event.type() == QEvent.Type.ToolTip:
            index = self._index_at(QPointF(event.pos()))
            if index >= 0 and self._entries[index].tooltip:
                QToolTip.showText(event.globalPos(), self._entries[index].tooltip, self)
                return True
        return super().event(event)

    def _set_hover(self, index: int) -> None:
        if index != self._hover:
            caption = self.STYLES[self._style][2]
            old, self._hover = self._hover, index
            for i in (old, index):
                if 0 <= i < len(self._cells):
                    self.update(self._cells[i].adjusted(-2, -2, 2, 2 + caption).toAlignedRect())
            self._fade.stop()
            self._hover_level = 0.0
            if index >= 0:
                if theme.reduced_motion():
                    self._set_hover_level(1)
                else:
                    self._fade.start()
        self.setCursor(Qt.CursorShape.PointingHandCursor if index >= 0 else Qt.CursorShape.ArrowCursor)

    def mouseMoveEvent(self, event) -> None:
        self._set_hover(self._index_at(event.position()))

    def leaveEvent(self, event) -> None:
        self._set_hover(-1)
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:
        self._pressed = self._index_at(event.position()) if event.button() == Qt.MouseButton.LeftButton else -1

    def mouseReleaseEvent(self, event) -> None:
        index = self._index_at(event.position())
        if event.button() == Qt.MouseButton.LeftButton and index >= 0 and index == self._pressed:
            self.activated.emit(self._entries[index].payload)
        self._pressed = -1

    def contextMenuEvent(self, event) -> None:
        index = self._index_at(QPointF(event.pos()))
        if index >= 0:
            self.menuRequested.emit(self._entries[index].payload, event.globalPos())

    def _describe_active(self) -> None:
        if not self._entries:
            self.setAccessibleDescription("")
            return
        entry = self._entries[self._active]
        self.setAccessibleDescription(" / ".join(value for value in (entry.title, entry.detail) if value))

    def keyPressEvent(self, event) -> None:
        if not self._entries:
            super().keyPressEvent(event)
            return
        key = event.key()
        offset = {Qt.Key.Key_Left: -1, Qt.Key.Key_Right: 1,
                  Qt.Key.Key_Up: -self._columns, Qt.Key.Key_Down: self._columns}.get(key)
        if offset is not None:
            self._active = max(0, min(len(self._entries) - 1, self._active + offset))
            self._describe_active()
            cell = self._cells[self._active]
            ancestor = self.parentWidget()
            while ancestor is not None and not isinstance(ancestor, QScrollArea):
                ancestor = ancestor.parentWidget()
            if ancestor is not None:
                point = self.mapTo(ancestor.widget(), cell.center().toPoint())
                ancestor.ensureVisible(point.x(), point.y(), 8, math.ceil(cell.height() / 2))
            self.update()
        elif key in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.activated.emit(self._entries[self._active].payload)
        elif key == Qt.Key.Key_Menu or (key == Qt.Key.Key_F10 and event.modifiers() & Qt.KeyboardModifier.ShiftModifier):
            self.menuRequested.emit(self._entries[self._active].payload,
                                    self.mapToGlobal(self._cells[self._active].center().toPoint()))
        else:
            super().keyPressEvent(event)

    def focusInEvent(self, event) -> None:
        super().focusInEvent(event)
        self.update()

    def focusOutEvent(self, event) -> None:
        super().focusOutEvent(event)
        self.update()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform
                               | QPainter.RenderHint.TextAntialiasing)
        exposed = QRectF(event.rect())
        caption = self.STYLES[self._style][2]
        radius = float(theme.RADIUS_S if self._style != "titles" else theme.RADIUS_M)
        dpr = self.devicePixelRatioF()
        first = max(0, math.floor(exposed.top() / self._row_height) * self._columns)
        last = min(len(self._cells), (math.floor(exposed.bottom() / self._row_height) + 1) * self._columns)
        for index in range(first, last):
            entry, cell = self._entries[index], self._cells[index]
            if not cell.adjusted(0, 0, 0, caption).intersects(exposed):
                continue
            focused = self.hasFocus() and index == self._active
            hovered = index == self._hover
            clip = QPainterPath()
            clip.addRoundedRect(cell, radius, radius)
            painter.save()
            painter.setClipPath(clip)
            step = 40  # coarse request sizes, so a window resize reuses decoded images
            request = QSize(math.ceil(cell.width() / step) * step, math.ceil(cell.height() / step) * step)
            pixmap = self._images.get(entry.path, request, dpr, self)
            if pixmap is not None:
                source = QRectF(0, 0, cell.width() * dpr, cell.height() * dpr)
                source.moveCenter(QPointF(pixmap.width() / 2, pixmap.height() / 2))
                painter.drawPixmap(cell, pixmap, source)
            else:
                painter.fillRect(cell, white(0.05))
            if hovered and self._hover_level > 0:
                painter.fillRect(cell, white(0.06 * self._hover_level))
            if self._style == "moments" and hovered:
                self._paint_overlay(painter, cell, entry)
            painter.restore()
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor(theme.SILVER) if focused else white(0.17 + (0.22 * self._hover_level if hovered else 0.0)), 2 if focused else 1))
            painter.drawRoundedRect(cell.adjusted(0.5, 0.5, -0.5, -0.5), radius, radius)
            if caption:
                self._paint_caption(painter, cell, entry)
        painter.end()

    def _paint_overlay(self, painter: QPainter, cell: QRectF, entry: SheetEntry) -> None:
        level = self._hover_level
        shade = QLinearGradient(0, cell.top() + cell.height() * 0.45, 0, cell.bottom())
        shade.setColorAt(0.0, QColor(0, 0, 0, 0))
        shade.setColorAt(1.0, QColor(0, 0, 0, round(190 * level)))
        painter.fillRect(cell, shade)
        font = theme.ui_font(13, QFont.Weight.DemiBold)
        metrics = QFontMetricsF(font)
        painter.setFont(font)
        painter.setPen(white(0.95 * level))
        x, width = cell.left() + 12, cell.width() - 24
        painter.drawText(QPointF(x, cell.bottom() - 28), metrics.elidedText(entry.title, Qt.TextElideMode.ElideRight, width))
        small = theme.ui_font(11, QFont.Weight.Medium)
        painter.setFont(small)
        painter.setPen(white(0.65 * level))
        painter.drawText(QPointF(x, cell.bottom() - 11),
                         QFontMetricsF(small).elidedText(entry.detail, Qt.TextElideMode.ElideRight, width))

    def _paint_caption(self, painter: QPainter, cell: QRectF, entry: SheetEntry) -> None:
        if self._style in ("titles", "scenes"):
            font = theme.ui_font(14, QFont.Weight.DemiBold)
            painter.setFont(font)
            painter.setPen(white(0.92))
            painter.drawText(QPointF(cell.left() + 2, cell.bottom() + 22),
                             QFontMetricsF(font).elidedText(entry.title, Qt.TextElideMode.ElideRight, cell.width() - 4))
            small = theme.ui_font(12)
            painter.setFont(small)
            painter.setPen(white(0.50))
            painter.drawText(QPointF(cell.left() + 2, cell.bottom() + 41),
                             QFontMetricsF(small).elidedText(entry.detail, Qt.TextElideMode.ElideRight, cell.width() - 4))
            return
        # frames: the palette as a hairline under the picture, the timecode beneath it
        x = cell.left()
        palette = entry.palette or []
        total = sum(float(c.get("share", 0)) for c in palette) or 1.0
        painter.setPen(Qt.PenStyle.NoPen)
        for colour in palette:
            width = cell.width() * float(colour.get("share", 0)) / total
            painter.setBrush(QColor(colour.get("rgb", "#000000")))
            painter.drawRect(QRectF(x, cell.bottom() + 6, width, 3))
            x += width
        font = theme.ui_font(12, QFont.Weight.Medium)
        try:
            font.setFeature(QFont.Tag("tnum"), 1)  # timecodes in even-width digits (Qt 6.7+)
        except (AttributeError, TypeError):
            pass
        painter.setFont(font)
        painter.setPen(white(0.62))
        painter.drawText(QPointF(cell.left() + 1, cell.bottom() + 25), entry.detail)


# ---------------------------------------------------------------------------
# hero
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class HeroSlide:
    media_id: int
    path: str
    time: float
    heading: str
    detail: str


class SomniumHero(QWidget):
    """Full-bleed frames from across the Library, one title at a time, cross-fading every few seconds."""

    INTERVAL_MS = 13000
    playRequested = pyqtSignal(int, float)
    openRequested = pyqtSignal(int)

    def __init__(self, images, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._images = images
        self._slides: list[HeroSlide] = []
        self._index = 0
        self._previous = -1
        self._fade = 1.0
        self._dots: list[QRectF] = []

        self.status = QLabel(self)
        self.status.setObjectName("smStatus")
        self.setMinimumWidth(352)
        self.play = PlayButton("Play from here", self, height=44)
        self.play.clicked.connect(self._play)
        self.open = QPushButton("Open in Chrysa", self)
        self.open.setObjectName("smQuiet")
        self.open.setCursor(Qt.CursorShape.PointingHandCursor)
        self.open.setFixedHeight(44)
        self.open.clicked.connect(lambda: self._slides and self.openRequested.emit(self._slides[self._index].media_id))

        self._animation = QVariantAnimation(self)
        self._animation.setDuration(theme.ms("cinematic"))
        self._animation.setStartValue(0.0)
        self._animation.setEndValue(1.0)
        self._animation.setEasingCurve(QEasingCurve.Type.InOutSine)
        self._animation.valueChanged.connect(self._set_fade)
        self._timer = QTimer(self)
        self._timer.setInterval(self.INTERVAL_MS)
        self._timer.timeout.connect(lambda: self.show_index((self._index + 1) % max(1, len(self._slides))))

    def slides(self) -> list[HeroSlide]:
        return list(self._slides)

    def set_slides(self, slides: list[HeroSlide]) -> None:
        current = self._slides[self._index].media_id if self._slides else None
        self._slides = slides
        self._previous = -1
        self._index = next((i for i, s in enumerate(slides) if s.media_id == current), 0)
        self._fade = 1.0
        self._sync()
        self._restart_timer()
        self.update()

    def show_index(self, index: int) -> None:
        if not self._slides or index == self._index:
            return
        self._previous, self._index = self._index, index % len(self._slides)
        self._animation.stop()
        if theme.reduced_motion():
            self._fade = 1.0
        else:
            self._animation.start()
        self._sync()
        self._restart_timer()
        self.update()

    def _restart_timer(self) -> None:
        if len(self._slides) > 1 and self.isVisible() and not theme.reduced_motion():
            self._timer.start()
        else:
            self._timer.stop()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._restart_timer()

    def hideEvent(self, event) -> None:  # no repaints while another destination is showing
        self._timer.stop()
        super().hideEvent(event)

    def _set_fade(self, value) -> None:
        self._fade = float(value)
        self.update()

    def _sync(self) -> None:
        slide = self._slides[self._index] if self._slides else None
        self.play.setText(f"Play from {format_clock(slide.time)}" if slide else "Play")
        self.play.setVisible(slide is not None)
        self.open.setVisible(slide is not None)
        self._place()

    def _play(self) -> None:
        if self._slides:
            slide = self._slides[self._index]
            self.playRequested.emit(slide.media_id, slide.time)

    def _left(self) -> float:
        return 16.0

    def _place(self) -> None:
        left = round(self._left())
        self.status.adjustSize()
        self.status.move(left, 12)
        self.status.setMaximumWidth(max(80, self.width() - 2 * left))
        bottom = self.height() - 24
        self.play.adjustSize()
        self.play.resize(self.play.sizeHint())
        self.play.move(left, bottom - self.play.height())
        self.open.adjustSize()
        self.open.move(left + self.play.width() + 12, bottom - self.open.height())

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._place()

    def set_status(self, text: str) -> None:
        self.status.setText(text)
        self._place()

    def mouseReleaseEvent(self, event) -> None:
        for index, dot in enumerate(self._dots):
            if dot.adjusted(-6, -6, 6, 6).contains(event.position()):
                self.show_index(index)
                return
        super().mouseReleaseEvent(event)

    def _paint_frame(self, painter: QPainter, slide: HeroSlide, rect: QRectF) -> None:
        step = 240
        request = QSize(math.ceil(rect.width() / step) * step, round(rect.height()))
        dpr = self.devicePixelRatioF()
        pixmap = self._images.get(slide.path, request, dpr, self)
        if pixmap is None:
            paint_placeholder(painter, rect, "", dark=True)
            return
        source = QRectF(0, 0, rect.width() * dpr, rect.height() * dpr)
        source.moveCenter(QPointF(pixmap.width() / 2, pixmap.height() / 2))
        painter.drawPixmap(rect, pixmap, source)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform
                               | QPainter.RenderHint.TextAntialiasing)
        rect = QRectF(self.rect())
        base = canvas()
        painter.fillRect(rect, base)
        if not self._slides:
            painter.end()
            return
        if 0 <= self._previous < len(self._slides) and self._fade < 1.0:
            self._paint_frame(painter, self._slides[self._previous], rect)
        painter.setOpacity(self._fade if self._previous >= 0 else 1.0)
        self._paint_frame(painter, self._slides[self._index], rect)
        painter.setOpacity(1.0)

        ink = (base.red(), base.green(), base.blue())
        side = QLinearGradient(rect.left(), 0, rect.right(), 0)  # shade under the type, picture open to the right
        for stop, alpha in ((0.0, 235), (0.22, 200), (0.42, 120), (0.62, 40), (0.8, 0)):
            side.setColorAt(stop, QColor(*ink, alpha))
        painter.fillRect(rect, side)
        top = QLinearGradient(0, 0, 0, rect.height() * 0.22)
        top.setColorAt(0.0, QColor(*ink, 150))
        top.setColorAt(1.0, QColor(*ink, 0))
        painter.fillRect(rect, top)
        floor = QLinearGradient(0, rect.height() * 0.55, 0, rect.bottom())  # dissolve into the page below
        floor.setColorAt(0.0, QColor(*ink, 0))
        floor.setColorAt(0.7, QColor(*ink, 170))
        floor.setColorAt(1.0, QColor(*ink, 255))
        painter.fillRect(rect, floor)

        slide = self._slides[self._index]
        left = self._left()
        available = rect.width() - 2 * left
        baseline = float(self.play.y()) - 26
        font = theme.ui_font(14)
        painter.setFont(font)
        painter.setPen(white(0.70))
        painter.drawText(QPointF(left, baseline), QFontMetricsF(font).elidedText(
            "  ·  ".join(p for p in (slide.detail, format_clock(slide.time)) if p), Qt.TextElideMode.ElideRight, available))
        baseline -= QFontMetricsF(font).height() + 8
        title = theme.display_font(max(34, min(48, int(rect.width() * 0.084))))
        title.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, -0.8)
        metrics = QFontMetricsF(title)
        while metrics.horizontalAdvance(slide.heading) > available and title.pixelSize() > 24:
            title.setPixelSize(title.pixelSize() - 2)
            metrics = QFontMetricsF(title)
        painter.setFont(title)
        origin = QPointF(left, baseline - metrics.descent())
        painter.setPen(QColor(0, 0, 0, 90))
        painter.drawText(origin + QPointF(0, 2), metrics.elidedText(slide.heading, Qt.TextElideMode.ElideRight, available))
        painter.setPen(QColor("#ffffff"))
        painter.drawText(origin, metrics.elidedText(slide.heading, Qt.TextElideMode.ElideRight, available))

        self._dots = []
        if len(self._slides) > 1:
            x = rect.right() - self._left() - 14 * (len(self._slides) - 1)
            painter.setPen(Qt.PenStyle.NoPen)
            for index in range(len(self._slides)):
                dot = QRectF(x + 14 * index - 4, rect.bottom() - 10, 10, 2)
                self._dots.append(dot)
                painter.setBrush(white(0.92 if index == self._index else 0.28))
                painter.drawRect(dot)
        painter.end()


# ---------------------------------------------------------------------------
# views
# ---------------------------------------------------------------------------


class _StateView(QWidget):
    """Everything that is not (yet) about frames: off, unavailable, an empty Library, the first analysis."""

    def __init__(self, host, page: SomniumPage) -> None:
        super().__init__(page)
        self._host, self._page = host, page
        self.kind = ""
        self.title = QLabel()
        self.title.setObjectName("smTitle")
        self.title.setAlignment(Qt.AlignmentFlag.AlignLeft)
        self.body = QLabel()
        self.body.setObjectName("smBody")
        self.body.setAlignment(Qt.AlignmentFlag.AlignLeft)
        self.body.setWordWrap(True)
        self.body.setFixedWidth(560)  # a fixed measure: wrapped text then gets the height it needs
        self.progress = _ProgressLine()
        self.detail = QLabel()
        self.detail.setObjectName("smMeta")
        self.detail.setAlignment(Qt.AlignmentFlag.AlignLeft)
        self.primary = QPushButton()
        self.primary.setObjectName("primary")
        self.primary.setCursor(Qt.CursorShape.PointingHandCursor)
        self.primary.setMinimumHeight(38)
        self.secondary = QPushButton()
        self.secondary.setObjectName("smQuiet")
        self.secondary.setCursor(Qt.CursorShape.PointingHandCursor)
        self.primary.clicked.connect(lambda: self._act(self.primary))
        self.secondary.clicked.connect(lambda: self._act(self.secondary))
        buttons = QHBoxLayout()
        buttons.setSpacing(12)
        buttons.addWidget(self.primary)
        buttons.addWidget(self.secondary)
        buttons.addStretch(1)

        column = QVBoxLayout(self)
        column.setContentsMargins(theme.SIDE_MARGIN + 16, 24, theme.SIDE_MARGIN + 16, 24)
        column.addStretch(5)
        column.addWidget(self.title)
        column.addSpacing(10)
        column.addWidget(self.body, 0, Qt.AlignmentFlag.AlignLeft)
        column.addSpacing(24)
        column.addWidget(self.progress, 0, Qt.AlignmentFlag.AlignLeft)
        column.addSpacing(10)
        column.addWidget(self.detail)
        column.addSpacing(22)
        column.addLayout(buttons)
        column.addStretch(6)
        self._actions: dict[QPushButton, object] = {}

    def _act(self, button: QPushButton) -> None:
        action = self._actions.get(button)
        if callable(action):
            action()

    def show_state(self, kind: str, title: str, body: str, progress: float | None = None, detail: str = "",
                   primary: tuple[str, object] | None = None, secondary: tuple[str, object] | None = None) -> None:
        self.kind = kind
        self.title.setText(title)
        self.body.setText(body)
        self.body.setMinimumHeight(self.body.heightForWidth(self.body.width()))  # layouts ignore wrapped height
        self.progress.setVisible(progress is not None)
        self.progress.set_value(progress or 0.0)
        self.detail.setText(detail)
        self.detail.setVisible(bool(detail))
        for button, spec in ((self.primary, primary), (self.secondary, secondary)):
            button.setVisible(spec is not None)
            if spec is not None:
                button.setText(spec[0])
                self._actions[button] = spec[1]


class _ProgressLine(QWidget):
    """A hairline that fills as titles are studied. Real counts only; it never animates on its own."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._value = 0.0
        self.setFixedSize(320, 3)

    def set_value(self, value: float) -> None:
        self._value = max(0.0, min(1.0, value))
        self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        rect = QRectF(self.rect())
        painter.setBrush(white(0.10))
        painter.drawRoundedRect(rect, 1.5, 1.5)
        if self._value > 0:
            painter.setBrush(white(0.80))
            painter.drawRoundedRect(QRectF(0, 0, max(3.0, rect.width() * self._value), rect.height()), 1.5, 1.5)
        painter.end()


class _Overview(SmoothScrollArea):
    def __init__(self, host, page: SomniumPage) -> None:
        super().__init__(page)
        self._host, self._page = host, page
        self.viewport().setAutoFillBackground(False)
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(theme.EDITORIAL_GUTTER, 24, theme.EDITORIAL_GUTTER, 64)
        layout.setSpacing(24)
        self.hero = SomniumHero(host.images)
        self.hero.playRequested.connect(host.play_at)
        self.hero.openRequested.connect(host.open_in_chrysa)

        self.titles_label = QLabel("Recently studied")
        self.titles_label.setObjectName("smSection")
        self.titles = ContactSheet(host.images, "titles")
        self.titles.activated.connect(page.open_title)
        self.titles.menuRequested.connect(page.title_menu)
        archive = QVBoxLayout()
        archive.setSpacing(14)
        archive.addWidget(self.titles_label)
        archive.addWidget(Rule())
        archive.addWidget(self.titles)
        archive.addStretch(1)

        self.reference = QWidget()
        monitor = QVBoxLayout(self.reference)
        monitor.setContentsMargins(0, 0, 0, 0)
        monitor.setSpacing(14)
        monitor.addWidget(heading("Reference monitor", "smSection"))
        monitor.addWidget(Rule())
        monitor.addWidget(self.hero)
        monitor.addStretch(1)

        desk = QHBoxLayout()
        desk.setSpacing(32)
        desk.addLayout(archive, 3)
        desk.addWidget(self.reference, 2)
        layout.addLayout(desk)

        self.moments_label = QLabel("Moments")
        self.moments_label.setObjectName("smSection")
        self.moments_hint = QLabel("Frames Somnium chose across your library. Click one to play from that moment.")
        self.moments_hint.setObjectName("smMeta")
        self.moments = ContactSheet(host.images, "moments")
        self.moments.activated.connect(lambda payload: host.play_at(*payload))
        self.moments.menuRequested.connect(page.moment_menu)
        layout.addWidget(self.moments_label)
        layout.addWidget(self.moments_hint)
        layout.addWidget(self.moments)
        layout.addStretch(1)
        self.setWidget(content)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.hero.setFixedHeight(max(225, min(355, round(self.viewport().width() * 0.19))))


class _HitRow(QWidget):
    """One line of dialogue: the quote, where it is from and when. (Not a QPushButton: a button ignores
    the height its own layout needs, which squashed wrapped quotes.)"""

    clicked = pyqtSignal()

    def __init__(self, quote_html: str, heading: str, detail: str, clock: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        row = QVBoxLayout(self)
        row.setContentsMargins(16, 14, 16, 14)
        row.setSpacing(7)
        quote = QLabel(quote_html)
        quote.setObjectName("smQuote")
        quote.setTextFormat(Qt.TextFormat.RichText)
        quote.setWordWrap(True)
        meta = QLabel("  ·  ".join(p for p in (heading, detail, clock) if p))
        meta.setObjectName("smMeta")
        for label in (quote, meta):
            label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            row.addWidget(label)

    def click(self) -> None:
        self.clicked.emit()

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.click()

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.click()
        else:
            super().keyPressEvent(event)

    def paintEvent(self, _event) -> None:
        if self.underMouse() or self.hasFocus():
            painter = QPainter(self)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(QPen(QColor(theme.SILVER), 1) if self.hasFocus() else Qt.PenStyle.NoPen)
            painter.setBrush(QColor(theme.GRAPHITE_RAISED))
            painter.drawRoundedRect(QRectF(self.rect()), theme.RADIUS_M, theme.RADIUS_M)


def highlight(text: str, query: str) -> str:
    """The quote as HTML with the searched words in bold (case-insensitive; the last one as a prefix)."""
    words = re.findall(r"\w+", query)
    safe = html.escape(text, quote=False)
    if not words:
        return safe
    ending = query.endswith((" ", '"'))
    parts = [rf"\b{re.escape(html.escape(w, quote=False))}" + (r"\w*" if i == len(words) - 1 and not ending else "")
             for i, w in enumerate(words)]
    return re.sub("(" + "|".join(parts) + ")", r"<b>\1</b>", safe, flags=re.IGNORECASE)


class _DialogueView(SmoothScrollArea):
    """Results of a dialogue search, best first. Click a line to play from just before it."""

    def __init__(self, host, page: SomniumPage) -> None:
        super().__init__(page)
        self._host = host
        self.viewport().setAutoFillBackground(False)
        content = QWidget()
        self.rows = QVBoxLayout(content)
        self.rows.setContentsMargins(theme.SIDE_MARGIN + 16, 18, theme.SIDE_MARGIN + 16, 64)
        self.rows.setSpacing(8)
        self.note = QLabel()
        self.note.setObjectName("smMeta")
        self.note.setWordWrap(True)
        self.rows.addWidget(heading("Dialogue", "smTitle"))
        self.rows.addWidget(self.note)
        self.rows.addWidget(Rule())
        self._hits = QVBoxLayout()
        self._hits.setSpacing(0)
        self.rows.addLayout(self._hits)
        self.rows.addStretch(1)
        self.setWidget(content)
        self.first: _HitRow | None = None

    def show_results(self, query: str, results) -> None:
        while self._hits.count():
            item = self._hits.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
        self.first = None
        for hit, media in results.hits:
            heading, detail = describe(media, hit.title)
            if hit.generated:
                detail = f"{detail} · Generated subtitles"
            row = _HitRow(highlight(hit.text, query), heading, detail, format_clock(hit.start))
            row.clicked.connect(lambda _=False, m=hit.media_id, t=hit.start: self._host.play_at(
                m, max(0.0, t - self._host.somnium.dialogue_lead_in)))
            self.first = self.first or row
            self._hits.addWidget(row)
            self._hits.addWidget(Rule())
        notes = []
        if not results.hits:
            notes.append("No lines match." if results.indexed else
                         "Dialogue is still being read from your library's subtitles. Try again in a little while.")
        if results.broad:
            notes.append("That matches a great many lines. Add another word to narrow it down.")
        if results.hidden:
            notes.append(f"{plural(results.hidden, 'line')} from later in unfinished titles "
                         "hidden by spoiler protection.")
        self.note.setText("\n".join(notes))
        self.note.setVisible(bool(notes))
        self.verticalScrollBar().setValue(0)

    def play_first(self) -> None:
        if self.first is not None:
            self.first.click()


class _TitleView(SmoothScrollArea):
    """One title's frames, in order: a contact sheet of the film."""

    def __init__(self, host, page: SomniumPage) -> None:
        super().__init__(page)
        self._host, self._page = host, page
        self.media_id: int | None = None
        self._show_all = False
        self.viewport().setAutoFillBackground(False)
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(theme.SIDE_MARGIN + 16, 18, theme.SIDE_MARGIN + 16, 64)
        layout.setSpacing(0)

        self.back = QToolButton()
        self.back.setObjectName("smBack")
        self.back.setText("SOMNIUM")
        self.back.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.back.setIcon(icons.icon("chevron-left", "#ffffff"))
        self.back.setIconSize(QSize(14, 14))
        self.back.setCursor(Qt.CursorShape.PointingHandCursor)
        self.back.setToolTip("Back (Esc)")
        self.back.clicked.connect(page.back)
        self.kicker = QLabel()
        self.kicker.setObjectName("smKicker")
        self.kicker.setFont(kicker_font())
        self.title = QLabel()
        self.title.setObjectName("smTitle")
        self.title.setWordWrap(True)
        self.subtitle = QLabel()
        self.subtitle.setObjectName("smBody")
        self.subtitle.setWordWrap(True)
        self.play = PlayButton("Play", height=40)
        self.play.clicked.connect(self._play)
        self.open = QPushButton("Open in Chrysa")
        self.open.setObjectName("smQuiet")
        self.open.setCursor(Qt.CursorShape.PointingHandCursor)
        self.open.clicked.connect(lambda: self.media_id is not None and host.open_in_chrysa(self.media_id))
        explorer = QPushButton("Scene Explorer")
        explorer.setObjectName("smQuiet")
        explorer.setCursor(Qt.CursorShape.PointingHandCursor)
        explorer.clicked.connect(lambda: self.media_id is not None and page.open_scenes(self.media_id))
        subtitles = QPushButton("Subtitles…")
        subtitles.setObjectName("smQuiet")
        subtitles.setCursor(Qt.CursorShape.PointingHandCursor)
        subtitles.clicked.connect(lambda: self.media_id is not None and page.subtitle_menu(
            self.media_id, subtitles.mapToGlobal(QPoint(0, subtitles.height()))))
        actions = QHBoxLayout()
        actions.setSpacing(12)
        actions.addWidget(self.play)
        actions.addWidget(self.open)
        posters = QPushButton("Posters")
        posters.setObjectName("smQuiet")
        posters.setCursor(Qt.CursorShape.PointingHandCursor)
        posters.clicked.connect(lambda: self.media_id is not None and page.open_posters(self.media_id))
        actions.addWidget(explorer)
        actions.addWidget(posters)
        actions.addWidget(subtitles)
        actions.addStretch(1)
        self.spoiler = QLabel()
        self.spoiler.setObjectName("smMeta")
        self.reveal = QPushButton("Show All Frames")
        self.reveal.setObjectName("smLink")
        self.reveal.setCursor(Qt.CursorShape.PointingHandCursor)
        self.reveal.clicked.connect(self._reveal)
        spoiler_row = QHBoxLayout()
        spoiler_row.setSpacing(8)
        spoiler_row.addWidget(self.spoiler)
        spoiler_row.addWidget(self.reveal)
        spoiler_row.addStretch(1)
        self.sheet = ContactSheet(host.images, "frames")
        self.sheet.activated.connect(lambda payload: host.play_at(*payload))
        self.sheet.menuRequested.connect(page.moment_menu)

        layout.addWidget(self.back, 0, Qt.AlignmentFlag.AlignLeft)
        layout.addSpacing(26)
        layout.addWidget(self.kicker)
        layout.addSpacing(8)
        layout.addWidget(self.title)
        layout.addSpacing(8)
        layout.addWidget(self.subtitle)
        layout.addSpacing(20)
        layout.addLayout(actions)
        layout.addSpacing(30)
        layout.addLayout(spoiler_row)
        layout.addSpacing(12)
        layout.addWidget(Rule())
        layout.addSpacing(12)
        layout.addWidget(self.sheet)
        layout.addStretch(1)
        self.setWidget(content)

    def open_title(self, media_id: int) -> bool:
        if media_id != self.media_id:
            self._show_all = False
            self.verticalScrollBar().setValue(0)
        self.media_id = media_id
        return self.reload()

    def _reveal(self) -> None:
        self._show_all = True
        self.reload()

    def _play(self) -> None:
        media = self._host.library.media(self.media_id) if self.media_id is not None else None
        if media is not None:
            self._host.play_at(media.id, media.resume_position)

    def reload(self) -> bool:
        library, service = self._host.library, self._host.somnium
        media = library.media(self.media_id) if self.media_id is not None else None
        frames = service.frames_for(self.media_id) if media is not None else []
        if media is None or not frames:
            return False
        heading, detail = describe(media, frames[0].title)
        runtime = format_duration(media.total_duration)
        self.kicker.setText("  ·  ".join(p for p in (detail, runtime) if p).upper())
        self.title.setText(heading)
        summary = service.summary(media.id)
        sampled = summary.get("candidates")
        span = "the episode" if media.is_episode else "the film" if media.kind == "movie" else "the video"
        self.subtitle.setText(
            f"{plural(len(frames), 'frame')} chosen from {sampled} moments sampled across {span}." if sampled
            else f"{plural(len(frames), 'frame')} from across {span}."
        )
        self.play.setText("Resume" if media.in_progress else "Play")
        limit = None if self._show_all else service.visible_until(media)
        shown = [f for f in frames if limit is None or f.time <= limit]
        hidden = len(frames) - len(shown)
        self.spoiler.setText(
            f"{plural(hidden, 'later frame')} hidden until you have watched further." if hidden else ""
        )
        self.spoiler.setVisible(hidden > 0)
        self.reveal.setVisible(hidden > 0)
        self.sheet.set_entries([
            SheetEntry(f.path, heading, format_clock(f.time), (media.id, f.time), f.palette) for f in shown
        ])
        return True


class _SceneView(SmoothScrollArea):
    def __init__(self, host, page: SomniumPage) -> None:
        super().__init__(page)
        self._host = host
        self.media_id: int | None = None
        self.revealed = False
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(theme.SIDE_MARGIN + 16, 18, theme.SIDE_MARGIN + 16, 64)
        layout.setSpacing(14)

        self.back_button = QToolButton()
        self.back_button.setObjectName("smBack")
        self.back_button.setText("Back")
        self.back_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.back_button.setIcon(icons.icon("chevron-left", "#ffffff"))
        self.back_button.clicked.connect(page.back)
        layout.addWidget(self.back_button, 0, Qt.AlignmentFlag.AlignLeft)

        self.title = QLabel()
        self.title.setObjectName("smKicker")
        self.title.setTextFormat(Qt.TextFormat.PlainText)
        self.title.setFont(kicker_font())
        layout.addWidget(self.title)
        heading = QLabel("Scene Explorer")
        heading.setObjectName("smTitle")
        layout.addWidget(heading)

        controls = QHBoxLayout()
        self.shots = QCheckBox("Individual shots")
        self.shots.toggled.connect(self._change_grouping)
        controls.addWidget(self.shots)
        self.note = QLabel()
        self.note.setObjectName("smMeta")
        self.note.setWordWrap(True)
        controls.addWidget(self.note, 1)
        self.reveal_button = QPushButton("Show Later Moments")
        self.reveal_button.setObjectName("smQuiet")
        self.reveal_button.clicked.connect(self._reveal)
        controls.addWidget(self.reveal_button)
        profile = QPushButton("Cinematic DNA…")
        profile.setObjectName("smQuiet")
        profile.clicked.connect(lambda: self.media_id is not None and host.show_cinematic_dna(self.media_id))
        controls.addWidget(profile)
        layout.addLayout(controls)
        layout.addWidget(Rule())
        self.sheet = ContactSheet(host.images, "scenes")
        self.sheet.activated.connect(lambda payload: host.play_at(*payload))
        self.sheet.menuRequested.connect(page.scene_menu)
        self.ends: dict[float, float] = {}
        layout.addWidget(self.sheet)
        layout.addStretch(1)
        self.setWidget(content)

    def open(self, media_id: int, from_library: bool) -> bool:
        self.media_id = media_id
        self.revealed = False
        self.back_button.setText("Back to Chrysa" if from_library else "Back")
        self.verticalScrollBar().setValue(0)
        return self.reload()

    def _change_grouping(self) -> None:
        self.verticalScrollBar().setValue(0)
        self.reload()

    def _reveal(self) -> None:
        self.revealed = True
        self.reload()

    def reload(self) -> bool:
        media = self._host.library.media(self.media_id) if self.media_id is not None else None
        if media is None:
            return False
        self.title.setText(media.full_title)
        individual = self.shots.isChecked()
        groups, hidden = self._host.somnium.scenes_for(media, self.revealed, individual)
        note = plural(len(groups), "shot" if individual else "visual sequence")
        if hidden:
            note += f" · {hidden} hidden by spoiler protection"
        elif not groups:
            note = "Shot boundaries will appear here once Somnium has analysed this video."
        if groups:
            note += " · Right-click a scene to create a poster from it"
        self.ends = {group.start: group.end for group in groups}
        self.note.setText(note)
        self.reveal_button.setVisible(bool(hidden))
        self.shots.setEnabled(bool(groups or hidden))
        self.sheet.set_entries([
            SheetEntry(
                group.frame.path if group.frame else None,
                f"{format_clock(group.start)} – {format_clock(group.end)} · {group.end - group.start:.1f} s",
                group.quote or (plural(group.shots, "shot") if not individual else ""),
                (media.id, group.start),
                tooltip=f"<p>{html.escape(group.quote)}</p>" if group.quote else "",
            )
            for group in groups
        ])
        return True


class _VisualSearch(SmoothScrollArea):
    def __init__(self, host, page: SomniumPage) -> None:
        super().__init__(page)
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(theme.SIDE_MARGIN + 16, 8, theme.SIDE_MARGIN + 16, 64)
        layout.setSpacing(14)
        row = QHBoxLayout()
        self.kind = SeasonBox(icon_colour=theme.SILVER)
        self.kind.setAccessibleName("Media type")
        for label, value in (("All media", ""), ("Movies", "movie"), ("Episodes", "episode"), ("Other videos", "other")):
            self.kind.addItem(label, value)
        self.watched = SeasonBox(icon_colour=theme.SILVER)
        self.watched.setAccessibleName("Watch status")
        for label, value in (("Any watch status", None), ("Watched", True), ("Unwatched", False)):
            self.watched.addItem(label, value)
        self.title_filter = QLineEdit()
        self.title_filter.setObjectName("smSearch")
        self.title_filter.setAccessibleName("Filter by title, series, season or year")
        self.title_filter.setPlaceholderText("Title, series, season 2, year 2020…")
        self.title_filter.setMaximumWidth(360)
        self.title_filter.returnPressed.connect(page.submit_search)
        for control in (self.kind, self.watched):
            control.activated.connect(page.submit_search)
            row.addWidget(control)
        row.addWidget(self.title_filter, 1)
        row.addStretch(1)
        layout.addLayout(row)
        layout.insertWidget(0, heading("Visual scene search", "smTitle"))
        layout.addWidget(Rule())
        self.note = QLabel()
        self.note.setObjectName("smBody")
        self.note.setTextFormat(Qt.TextFormat.PlainText)
        self.note.setWordWrap(True)
        self.settings = QPushButton("Somnium Settings")
        self.settings.setObjectName("smQuiet")
        self.settings.clicked.connect(host.show_somnium_settings)
        layout.addWidget(self.note)
        layout.addWidget(self.settings, 0, Qt.AlignmentFlag.AlignLeft)
        self.sheet = ContactSheet(host.images, "titles")
        self.sheet.activated.connect(lambda payload: host.play_at(*payload))
        self.sheet.menuRequested.connect(page.moment_menu)
        layout.addWidget(self.sheet)
        layout.addStretch(1)
        self.setWidget(content)

    def show_results(self, matches, note: str, model_installed: bool) -> None:
        self.settings.setVisible(not model_installed)
        self.note.setText(note)
        self.sheet.set_entries([
            SheetEntry(hit.path, describe(media, media.title)[0],
                       f"{describe(media, media.title)[1]} · {format_clock(hit.time)}",
                       (media.id, hit.time))
            for hit, media in matches
        ])
        self.verticalScrollBar().setValue(0)


class SomniumPage(QWidget):
    """The destination: a stack of the state view, the overview and a title's sheet."""

    def __init__(self, host, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._host = host
        self.setObjectName("somniumPage")
        # Focus rests on the page itself when it is shown, so no button lights up a keyboard ring
        # after a mouse click on the destination control (and Esc reaches the page's shortcut).
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self._dirty = True
        self._scene_return: QWidget | None = None
        self._scenes_from_library = False
        self._visual_request: object | None = None
        self.views = QStackedWidget()
        self.state = _StateView(host, self)
        self.overview = _Overview(host, self)
        self.title_view = _TitleView(host, self)
        self.dialogue_view = _DialogueView(host, self)
        self.scene_view = _SceneView(host, self)
        self.visual_view = _VisualSearch(host, self)
        self.poster_view = PosterView(host, self)
        self._poster_return: QWidget | None = None
        for view in (self.state, self.overview, self.title_view, self.dialogue_view, self.scene_view, self.visual_view,
                     self.poster_view):
            self.views.addWidget(view)
        self.scope = SeasonBox(icon_colour=theme.SILVER)
        self.scope.setMaximumWidth(145)
        self.scope.setAccessibleName("Somnium search scope")
        self.scope.addItems(["Dialogue", "Scenes"])
        self.scope.activated.connect(self._scope_changed)
        self.search = QLineEdit()
        self.search.setObjectName("smSearch")
        self.search.setPlaceholderText("Search dialogue")
        self.search.setClearButtonEnabled(True)
        self.search.setMaximumWidth(460)
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(140)
        self._search_timer.timeout.connect(self._run_search)
        self.search.textChanged.connect(self._query_changed)
        self.search.returnPressed.connect(self.submit_search)
        bar = QHBoxLayout()
        bar.setContentsMargins(theme.EDITORIAL_GUTTER, 20, theme.EDITORIAL_GUTTER, 15)
        bar.setSpacing(16)
        bar.addWidget(heading("Cinematic Atelier", "smTitle"), 1, Qt.AlignmentFlag.AlignLeft)
        bar.addWidget(self.scope)
        bar.addWidget(self.search, 1)
        posters = QPushButton("Posters")
        posters.setObjectName("smQuiet")
        posters.setCursor(Qt.CursorShape.PointingHandCursor)
        posters.setToolTip("Poster Studio: posters and wallpapers from your library")
        posters.clicked.connect(lambda: self.open_posters())
        bar.addWidget(posters)
        analysis = QToolButton()
        analysis.setIcon(icons.icon("settings", theme.SILVER))
        analysis.setIconSize(QSize(19, 19))
        analysis.setToolTip("Analysis settings")
        analysis.setAccessibleName("Analysis settings")
        analysis.clicked.connect(host.show_somnium_settings)
        bar.addWidget(analysis)
        self.bar = QWidget()
        self.bar.setLayout(bar)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self.bar)
        layout.addWidget(Rule())
        layout.addWidget(self.views)
        self.views.currentChanged.connect(self._sync_bar)
        self._sync_bar()
        self._reload_timer = QTimer(self)
        self._reload_timer.setSingleShot(True)
        self._reload_timer.setInterval(500)  # new frames arrive in bursts; refresh at most twice a second
        self._reload_timer.timeout.connect(self._reload_if_shown)
        host.somnium.statusChanged.connect(self._on_status)
        host.somnium.framesChanged.connect(self._analysis_changed)
        host.somnium.sceneSearchFinished.connect(self._visual_finished)
        for sequence in ("Escape", "Alt+Left"):
            shortcut = QShortcut(QKeySequence(sequence), self)
            shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            shortcut.activated.connect(self.back)
        self.apply_theme()

    def apply_theme(self) -> None:
        self.setStyleSheet(_style())
        self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.fillRect(self.rect(), canvas())
        painter.end()

    # ---- refreshing
    def mark_dirty(self) -> None:
        self._dirty = True
        # A throttle, not a debounce: status arrives several times a second while Somnium works, and
        # restarting the timer each time would postpone the reload for as long as the work goes on.
        if self.isVisible() and not self._reload_timer.isActive():
            self._reload_timer.start()

    def _analysis_changed(self, media_id: int) -> None:
        if media_id == -1 and self.views.currentWidget() is self.visual_view:
            self._cancel_visual()
            self.visual_view.show_results([], "Press Enter to refresh the results.", self._host.somnium.clip_installed)
        self.mark_dirty()

    def _reload_if_shown(self) -> None:
        if self.isVisible():
            self.reload()  # otherwise it stays dirty and reloads when shown

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self._dirty:
            self.reload()
        focused = QApplication.focusWidget()
        if focused is None or not self.isAncestorOf(focused) or not focused.isVisible():
            self.setFocus(Qt.FocusReason.OtherFocusReason)

    def hideEvent(self, event) -> None:
        self._reload_timer.stop()
        if self._visual_request is not None:
            self._cancel_visual()
            self.visual_view.show_results([], "Press Enter to search again.", self._host.somnium.clip_installed)
        super().hideEvent(event)

    def _on_status(self, status) -> None:
        self._apply_status(status)
        if self.views.currentWidget() is self.state or status.state in ("off", "unavailable"):
            self.mark_dirty()

    def reload(self) -> None:
        self._dirty = False
        service, library = self._host.somnium, self._host.library
        status = service.status()
        counts = library.counts()
        has_media = any(counts.get(k, 0) for k in ("movie", "episode", "other"))
        studied = service.studied(12) if status.state != "off" else []
        if self.views.currentWidget() is self.scene_view and status.state != "off" and self.scene_view.reload():
            return
        if self.views.currentWidget() is self.poster_view and status.state != "off":
            self._apply_status(status)
            return
        if self.views.currentWidget() is self.title_view and studied and self.title_view.reload():
            pass  # stay where the viewer is
        elif status.state == "off":
            self.state.show_state(
                "off", "Somnium is off",
                "Chrysa and Veil work exactly as before. Turn Somnium on and it studies your library on this "
                "computer, in the background, without sending anything anywhere.",
                primary=("Turn On Somnium", lambda: service.set_enabled(True)),
            )
            self.views.setCurrentWidget(self.state)
        elif not has_media:
            self.state.show_state(
                "empty", "Nothing to study yet",
                "Somnium learns from the movies and shows in your library. Add a folder in Chrysa, or find "
                "something in Veil, and it will start on its own.",
                primary=("Go to Chrysa", lambda: self._host.show_destination("chrysa")),
                secondary=("Go to Veil", lambda: self._host.show_destination("veil")),
            )
            self.views.setCurrentWidget(self.state)
        elif not studied:
            self._show_learning(status)
            self.views.setCurrentWidget(self.state)
        else:
            self._fill_overview(studied)
            if self.views.currentWidget() not in (self.title_view, self.dialogue_view, self.visual_view):
                self.views.setCurrentWidget(self.overview)
        self._apply_status(status)

    def _show_learning(self, status) -> None:
        counts = status.counts or {}
        total, done = counts.get("total", 0), counts.get("completed", 0)
        service = self._host.somnium
        if status.state == "unavailable":
            from ..somnium import native

            can, why = native.can_build()
            if service.building:
                action = None
                body = "Building Somnium's analysis engine. This takes a minute the first time."
            elif can:
                action = ("Build Analysis Engine", self._build)
                body = (f"{status.reason}. Somnium needs its native analysis engine, built from the source that "
                        "came with Chrysa. Nothing is downloaded.")
            else:
                action = None
                body = f"{status.reason}. {why}"
            self.state.show_state("unavailable", "Somnium cannot start yet", body, primary=action,
                                  secondary=("Analysis Settings", self._host.show_somnium_settings))
            return
        if status.state == "holding":
            body = f"{status.reason}. The first frames appear as soon as Somnium can continue."
        else:
            body = ("Somnium is looking through your library for the frames that say the most about each title. "
                    "The first ones appear here as soon as a title is finished.")
        detail = f"{done} of {plural(total, 'title')} studied" if total else ""
        failed = counts.get("failed", 0)
        if failed:
            detail += f"  ·  {failed} could not be read"
        self.state.show_state("learning", "Somnium is studying your library", body,
                              progress=done / total if total else None, detail=detail,
                              secondary=("Analysis Settings", self._host.show_somnium_settings))

    def _build(self) -> None:
        if self._host.somnium.build_worker():
            self.mark_dirty()
            self.reload()

    def _apply_status(self, status) -> None:
        counts = status.counts or {}
        total, done = counts.get("total", 0), counts.get("completed", 0)
        if status.state == "working" and status.current_title:
            text = f"Studying {status.current_title}"
        elif status.state == "holding":
            text = status.reason
        elif status.state == "unavailable":
            text = "Analysis engine unavailable"
        else:
            text = ""
        if total and done + counts.get("failed", 0) < total:  # only while work remains
            text = "  ·  ".join(p for p in (text, f"{done} of {total} studied") if p)
        self.overview.hero.set_status(text)
        if self.views.currentWidget() is self.state and self.state.kind == "learning":
            self._show_learning(status)

    def _fill_overview(self, studied) -> None:
        library, service = self._host.library, self._host.somnium
        cache: dict[int, Media | None] = {}

        def media_of(media_id: int) -> Media | None:
            if media_id not in cache:
                cache[media_id] = library.media(media_id)
            return cache[media_id]

        slides: list[HeroSlide] = []
        moments: list[SheetEntry] = []
        per_title: dict[int, int] = {}
        per_show: dict[int, int] = {}
        hero_shows: set[int] = set()
        for frame in service.best_frames(400):
            media = media_of(frame.media_id)
            if media is None:
                continue
            limit = service.visible_until(media)
            visible = limit is None or frame.time <= limit
            heading, detail = describe(media, frame.title)
            group = media.show_id if media.is_episode and media.show_id is not None else -media.id
            if len(slides) < 5 and frame.media_id not in {s.media_id for s in slides} and group not in hero_shows:
                if frame.hero_path and frame.hero_time is not None and (limit is None or frame.hero_time <= limit):
                    slides.append(HeroSlide(media.id, frame.hero_path, frame.hero_time, heading, detail))
                    hero_shows.add(group)
                elif visible:
                    slides.append(HeroSlide(media.id, frame.path, frame.time, heading, detail))
                    hero_shows.add(group)
            if visible and len(moments) < 30 and per_title.get(media.id, 0) < 2 and per_show.get(group, 0) < 3:
                per_title[media.id] = per_title.get(media.id, 0) + 1
                per_show[group] = per_show.get(group, 0) + 1
                moments.append(SheetEntry(frame.path, heading, "  ·  ".join(p for p in (detail, format_clock(frame.time)) if p),
                                          (media.id, frame.time), frame.palette))
        self.overview.hero.set_slides(slides)
        self.overview.reference.setVisible(bool(slides))

        titles: list[SheetEntry] = []
        for entry in studied[:8]:
            media = media_of(entry.media_id)
            if media is None:
                continue
            limit = service.visible_until(media)
            frames = [f for f in service.frames_for(media.id) if limit is None or f.time <= limit]
            if not frames:
                continue
            best = max(frames, key=lambda f: f.appeal)
            heading, detail = describe(media, entry.title)
            titles.append(SheetEntry(best.path, heading, "  ·  ".join(p for p in (detail, plural(entry.frame_count, "frame")) if p),
                                     media.id))
        self.overview.titles.set_entries(titles)
        self.overview.titles_label.setVisible(bool(titles))
        self.overview.titles.setVisible(bool(titles))
        self.overview.moments.set_entries(moments)
        for widget in (self.overview.moments_label, self.overview.moments_hint, self.overview.moments):
            widget.setVisible(bool(moments))

    # ---- local search
    def focus_search(self) -> None:
        if not self.search.isVisible() and self.views.currentWidget() is not self.state:
            self.views.setCurrentWidget(self.overview)
        if self.search.isVisible():
            self.search.setFocus()
            self.search.selectAll()

    def _sync_bar(self, _index: int = 0) -> None:
        shown = self.views.currentWidget() in (self.overview, self.dialogue_view, self.visual_view)
        self.scope.setVisible(shown)
        self.search.setVisible(shown)

    def _scope_changed(self) -> None:
        self._search_timer.stop()
        self._cancel_visual()
        self.search.clear()
        if self.scope.currentIndex():
            self.search.setPlaceholderText("Describe a scene")
            self.visual_view.show_results([], "Describe a scene, then press Enter.",
                                          self._host.somnium.clip_installed)
            self.views.setCurrentWidget(self.visual_view)
        else:
            self.search.setPlaceholderText("Search dialogue")
            self.views.setCurrentWidget(self.overview)
        self.search.setFocus()

    def _query_changed(self) -> None:
        if self.scope.currentIndex():
            if self._visual_request is not None:
                self._cancel_visual()
                self.visual_view.show_results([], "Press Enter to search.", self._host.somnium.clip_installed)
        else:
            self._search_timer.start()

    def submit_search(self) -> None:
        if not self.scope.currentIndex():
            self.dialogue_view.play_first()
            return
        text = self.search.text().strip()
        if not text:
            self._scope_changed()
            return
        service = self._host.somnium
        self._cancel_visual()
        ready = service.clip_installed
        message = "Searching indexed frames…" if ready else "Install the local CLIP model to search scenes."
        self.visual_view.show_results([], message, ready)
        self.views.setCurrentWidget(self.visual_view)
        if ready:
            view = self.visual_view
            self._visual_request = service.search_scenes(text, view.kind.currentData(), view.watched.currentData(),
                                                         view.title_filter.text())

    def _cancel_visual(self) -> None:
        self._visual_request = None
        self._host.somnium.cancel_scene_search()

    def _visual_finished(self, request, matches, error: str) -> None:
        if request is not self._visual_request:
            return
        self._visual_request = None
        note = error or (plural(len(matches), "matching moment") if matches else "No matching indexed frames.")
        self.visual_view.show_results(matches, note, self._host.somnium.clip_installed)

    def _run_search(self) -> None:
        text = self.search.text().strip()
        if not text:
            if self.views.currentWidget() is self.dialogue_view:
                self.views.setCurrentWidget(self.overview)
                self.reload()
            return
        self.dialogue_view.show_results(self.search.text(), self._host.somnium.search_dialogue(text))
        self.views.setCurrentWidget(self.dialogue_view)

    # ---- navigation inside Somnium
    def open_title(self, media_id: int) -> None:
        if self.title_view.open_title(media_id):
            self.views.setCurrentWidget(self.title_view)

    def open_scenes(self, media_id: int, from_library: bool = False) -> None:
        if self.scene_view.open(media_id, from_library):
            if self.views.currentWidget() is not self.scene_view:
                self._scene_return = self.views.currentWidget()
            self._scenes_from_library = from_library
            self.views.setCurrentWidget(self.scene_view)

    def open_posters(self, media_id: int | None = None, scene: tuple[float, float] | None = None) -> None:
        if self.views.currentWidget() is not self.poster_view:
            self._poster_return = self.views.currentWidget()
        self.poster_view.open(media_id, scene)
        self.views.setCurrentWidget(self.poster_view)

    def back(self) -> None:
        if self.views.currentWidget() is self.poster_view:
            target = self._poster_return if self._poster_return not in (None, self.state) else self.overview
            self.views.setCurrentWidget(target)
            if target is self.scene_view:
                self.scene_view.reload()
            else:
                self.reload()
            return
        if self.views.currentWidget() is self.scene_view:
            self.views.setCurrentWidget(self._scene_return or self.overview)
            if self._scenes_from_library:
                self._host.show_destination("chrysa")
            else:
                self.reload()
        elif self.views.currentWidget() in (self.dialogue_view, self.visual_view):
            self._cancel_visual()
            self.search.clear()
            self.views.setCurrentWidget(self.overview)
            self.reload()
        elif self.views.currentWidget() is self.title_view:
            self.views.setCurrentWidget(self.overview)
            self.reload()

    def title_menu(self, media_id: int, position: QPoint) -> None:
        menu = QMenu(self)
        menu.addAction("Show Frames").triggered.connect(lambda: self.open_title(media_id))
        menu.addAction("Scene Explorer").triggered.connect(lambda: self.open_scenes(media_id))
        menu.addAction("Cinematic DNA…").triggered.connect(lambda: self._host.show_cinematic_dna(media_id))
        menu.addAction("Create Posters…").triggered.connect(lambda: self.open_posters(media_id))
        if self._host.somnium.previews_enabled:
            menu.addAction("Preview…").triggered.connect(lambda: self._host.preview_title(media_id))
        menu.addAction("Subtitles…").triggered.connect(lambda: self.subtitle_menu(media_id, position))
        menu.addAction("Open in Chrysa").triggered.connect(lambda: self._host.open_in_chrysa(media_id))
        menu.addSeparator()
        menu.addAction("Analyse Again").triggered.connect(lambda: self._host.somnium.reanalyse(media_id))
        menu.exec(position)

    def subtitle_menu(self, media_id: int, position: QPoint) -> None:
        service = self._host.somnium
        state, details = service.store.transcription_status(media_id) if service.store is not None else ("", {})
        menu = QMenu(self)
        if generated := service.generated_subtitle(media_id):
            menu.addAction("Export Generated Subtitles…").triggered.connect(lambda: self._export_subtitles(generated.path))
        elif state in ("queued", "running"):
            status = service.status()
            text = ("Transcribing…" if status.current_media_id == media_id and status.progress is None else
                    f"Transcribing · {status.progress:.0%}" if status.current_media_id == media_id else "Transcription queued")
            menu.addAction(text).setEnabled(False)
            menu.addAction("Cancel Transcription").triggered.connect(lambda: service.cancel_transcription(media_id))
        else:
            if state == "done":
                menu.addAction("No generated speech was saved").setEnabled(False)
            elif details.get("error"):
                menu.addAction("The previous transcription could not finish").setEnabled(False)
            if service.whisper_installed:
                menu.addAction("Generate Subtitles Locally").triggered.connect(lambda: QMessageBox.information(
                    self, "Local Transcription", service.request_transcription(media_id)))
            else:
                menu.addAction("Install Whisper in Somnium Settings…").triggered.connect(self._host.show_somnium_settings)
        menu.exec(position)

    def _export_subtitles(self, source: str) -> None:
        destination, selected = QFileDialog.getSaveFileName(
            self, "Export Generated Subtitles", "somnium-generated.srt", "SubRip (*.srt);;WebVTT (*.vtt)",
        )
        if not destination:
            return
        try:
            target = Path(destination)
            if not target.suffix:
                target = target.with_suffix(".vtt" if selected.startswith("WebVTT") else ".srt")
            cues = dialogue.parse(Path(source).read_bytes())
            target.write_text(transcription.subtitle_text(cues, target.suffix.lower() == ".vtt"), encoding="utf-8")
        except OSError as exc:
            QMessageBox.warning(self, "Could Not Export Subtitles", str(exc))

    def scene_menu(self, payload, position: QPoint) -> None:
        media_id, start = payload
        end = self.scene_view.ends.get(start, start + 4.0)
        menu = QMenu(self)
        menu.addAction("Create Poster from This Scene").triggered.connect(
            lambda: self.open_posters(media_id, (start, end)))
        menu.addSeparator()
        menu.addAction(f"Play from {format_clock(start)}").triggered.connect(lambda: self._host.play_at(media_id, start))
        menu.addAction("Save Favourite Moment…").triggered.connect(
            lambda: self._host.save_favourite_moment(media_id, start))
        menu.addAction("Open in Chrysa").triggered.connect(lambda: self._host.open_in_chrysa(media_id))
        menu.exec(position)

    def moment_menu(self, payload, position: QPoint) -> None:
        media_id, seconds = payload
        menu = QMenu(self)
        menu.addAction(f"Play from {format_clock(seconds)}").triggered.connect(lambda: self._host.play_at(media_id, seconds))
        menu.addAction("Save Favourite Moment…").triggered.connect(
            lambda: self._host.save_favourite_moment(media_id, seconds))
        menu.addAction("Show All Frames of This Title").triggered.connect(lambda: self.open_title(media_id))
        menu.addAction("Open in Chrysa").triggered.connect(lambda: self._host.open_in_chrysa(media_id))
        menu.exec(position)
