"""The SOMNIUM destination: the Library as Somnium has come to see it.

A screening room rather than a dashboard: a dark canvas in every theme, real frames chosen by the worker,
editorial type, and as little chrome as possible. Everything shown is something Somnium actually measured
or extracted; when it has nothing yet, it says so and shows nothing in its place.

Layout: a full-bleed hero (the most appealing frames across the Library, one title at a time), then
*Recently studied* (titles) and *Moments* (single frames) as contact sheets. A title opens its own sheet of
frames in order. Clicking a frame plays the film from that moment in Chrysa's player; nothing is played or
managed here.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from PyQt6.QtCore import QEasingCurve, QPoint, QPointF, QRectF, QSize, Qt, QTimer, QVariantAnimation, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QFontMetricsF, QKeySequence, QLinearGradient, QPainter, QPainterPath, QPen, QShortcut
from PyQt6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ..models import Media, format_clock, format_duration, plural
from . import icons, theme
from .widgets import PlayButton, SmoothScrollArea, paint_placeholder

KICKER_TRACKING = 1.6


def canvas() -> QColor:
    """The screening-room background: the theme's own dark, deepened; a neutral near-black in light themes."""
    if theme.SCHEME == "dark":
        return QColor(theme.mix(theme.BG, "#000000", 0.55))
    return QColor("#101012")


def white(alpha: float) -> QColor:
    colour = QColor(255, 255, 255)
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
    px = {role: spec[0] for role, spec in theme.TYPE.items()}
    return f"""
#somniumPage QLabel {{ background: transparent; color: rgba(255, 255, 255, 0.92); }}
#somniumPage QLabel#smTitle {{ color: #ffffff; font-size: {px['largeTitle'] + 4}px; font-weight: 700; }}
#somniumPage QLabel#smBody {{ color: rgba(255, 255, 255, 0.62); font-size: {px['body'] + 1}px; }}
#somniumPage QLabel#smSection {{ color: rgba(255, 255, 255, 0.94); font-size: {px['headline'] + 2}px; font-weight: 600; }}
#somniumPage QLabel#smMeta {{ color: rgba(255, 255, 255, 0.50); font-size: {px['footnote']}px; }}
#somniumPage QLabel#smKicker {{ color: rgba(255, 255, 255, 0.50); }}
#somniumPage QLabel#smStatus {{ color: rgba(255, 255, 255, 0.78); font-size: {px['footnote']}px; font-weight: 500; }}
#somniumPage QPushButton#smQuiet {{
    background: rgba(255, 255, 255, 0.08); color: rgba(255, 255, 255, 0.92); border: 1px solid rgba(255, 255, 255, 0.10);
    border-radius: {theme.RADIUS_M}px; padding: 0 18px; font-size: {px['body']}px; font-weight: 600; min-height: 38px;
}}
#somniumPage QPushButton#smQuiet:hover {{ background: rgba(255, 255, 255, 0.14); }}
#somniumPage QPushButton#smQuiet:pressed {{ background: rgba(255, 255, 255, 0.20); }}
#somniumPage QPushButton#smQuiet:focus {{ border: 2px solid {theme.FOCUS_RING}; }}
#somniumPage QPushButton#smLink {{
    background: transparent; border: none; color: rgba(255, 255, 255, 0.70); padding: 4px 6px;
    font-size: {px['footnote']}px; font-weight: 600;
}}
#somniumPage QPushButton#smLink:hover {{ color: #ffffff; }}
#somniumPage QToolButton#smBack {{
    background: transparent; border: none; color: rgba(255, 255, 255, 0.70); font-size: {px['callout']}px;
    font-weight: 600; padding: 6px 10px 6px 4px;
}}
#somniumPage QToolButton#smBack:hover {{ color: #ffffff; background: rgba(255, 255, 255, 0.06); }}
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


class ContactSheet(QWidget):
    """A justified grid of frames, painted (only the exposed cells), loaded lazily through ImageLoader.

    ``style``: ``"titles"`` (large, caption under), ``"moments"`` (tight, caption on hover) or ``"frames"``
    (timecode and palette under each frame).
    """

    activated = pyqtSignal(object)
    menuRequested = pyqtSignal(object, QPoint)

    STYLES = {  # target tile width, gap, caption height under the picture
        "titles": (360, 18, 50),
        "moments": (264, 6, 0),
        "frames": (300, 14, 30),
    }

    def __init__(self, images, style: str = "moments", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._images = images
        self._style = style
        self._entries: list[SheetEntry] = []
        self._cells: list[QRectF] = []
        self._hover = -1
        self._hover_level = 0.0
        self._pressed = -1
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
        for index, cell in enumerate(self._cells):
            if cell.adjusted(0, 0, 0, caption).contains(pos):
                return index
        return -1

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

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform
                               | QPainter.RenderHint.TextAntialiasing)
        exposed = QRectF(event.rect())
        caption = self.STYLES[self._style][2]
        radius = float(theme.RADIUS_S if self._style != "titles" else theme.RADIUS_M)
        dpr = self.devicePixelRatioF()
        for index, (entry, cell) in enumerate(zip(self._entries, self._cells)):
            if not cell.adjusted(0, 0, 0, caption).intersects(exposed):
                continue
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
            painter.setPen(QPen(white(0.10 + (0.22 * self._hover_level if hovered else 0.0)), 1))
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
        if self._style == "titles":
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

    INTERVAL_MS = 9000
    playRequested = pyqtSignal(int, float)
    openRequested = pyqtSignal(int)
    settingsRequested = pyqtSignal()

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
        self.settings = QPushButton("Analysis Settings", self)
        self.settings.setObjectName("smLink")
        self.settings.setCursor(Qt.CursorShape.PointingHandCursor)
        self.settings.clicked.connect(self.settingsRequested)
        self.play = PlayButton("Play from here", self, height=44)
        self.play.clicked.connect(self._play)
        self.open = QPushButton("Open in Chrysa", self)
        self.open.setObjectName("ghost")
        self.open.setCursor(Qt.CursorShape.PointingHandCursor)
        self.open.setFixedHeight(44)
        self.open.clicked.connect(lambda: self._slides and self.openRequested.emit(self._slides[self._index].media_id))

        self._animation = QVariantAnimation(self)
        self._animation.setDuration(theme.ms(700))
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
        if len(self._slides) > 1 and self.isVisible():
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
        return max(theme.SIDE_MARGIN + 16, self.width() * 0.05)

    def _place(self) -> None:
        left = round(self._left())
        self.status.adjustSize()
        self.settings.adjustSize()
        self.status.move(left, 22)
        self.settings.move(self.width() - self.settings.width() - left + 6, 16)
        self.status.setMaximumWidth(max(80, self.width() - self.settings.width() - 3 * left))
        bottom = self.height() - 64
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
        available = rect.width() * 0.5
        baseline = float(self.play.y()) - 26
        font = theme.ui_font(14)
        painter.setFont(font)
        painter.setPen(white(0.70))
        painter.drawText(QPointF(left, baseline), QFontMetricsF(font).elidedText(
            "  ·  ".join(p for p in (slide.detail, format_clock(slide.time)) if p), Qt.TextElideMode.ElideRight, available))
        baseline -= QFontMetricsF(font).height() + 8
        title = theme.ui_font(44, QFont.Weight.Bold)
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
        baseline = origin.y() - metrics.ascent() - 12
        painter.setFont(kicker_font())
        painter.setPen(white(0.62))
        painter.drawText(QPointF(left, baseline), "FROM YOUR ARCHIVE")

        self._dots = []
        if len(self._slides) > 1:
            x = rect.right() - self._left() - 14 * (len(self._slides) - 1)
            painter.setPen(Qt.PenStyle.NoPen)
            for index in range(len(self._slides)):
                dot = QRectF(x + 14 * index - 3, rect.bottom() - 70, 6, 6)
                self._dots.append(dot)
                painter.setBrush(white(0.92 if index == self._index else 0.28))
                painter.drawEllipse(dot)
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
        kicker = QLabel("SOMNIUM")
        kicker.setObjectName("smKicker")
        kicker.setFont(kicker_font(12))
        kicker.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.title = QLabel()
        self.title.setObjectName("smTitle")
        self.title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.body = QLabel()
        self.body.setObjectName("smBody")
        self.body.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.body.setWordWrap(True)
        self.body.setFixedWidth(560)  # a fixed measure: wrapped text then gets the height it needs
        self.progress = _ProgressLine()
        self.detail = QLabel()
        self.detail.setObjectName("smMeta")
        self.detail.setAlignment(Qt.AlignmentFlag.AlignCenter)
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
        buttons.addStretch(1)
        buttons.addWidget(self.primary)
        buttons.addWidget(self.secondary)
        buttons.addStretch(1)

        column = QVBoxLayout(self)
        column.setContentsMargins(theme.SIDE_MARGIN, 0, theme.SIDE_MARGIN, 0)
        column.addStretch(5)
        column.addWidget(kicker)
        column.addSpacing(14)
        column.addWidget(self.title)
        column.addSpacing(10)
        column.addWidget(self.body, 0, Qt.AlignmentFlag.AlignHCenter)
        column.addSpacing(24)
        column.addWidget(self.progress, 0, Qt.AlignmentFlag.AlignHCenter)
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
        layout.setContentsMargins(0, 0, 0, 64)
        layout.setSpacing(0)
        self.hero = SomniumHero(host.images)
        self.hero.playRequested.connect(host.play_at)
        self.hero.openRequested.connect(host.open_in_chrysa)
        self.hero.settingsRequested.connect(host.show_somnium_settings)
        layout.addWidget(self.hero)

        body = QVBoxLayout()
        body.setContentsMargins(theme.SIDE_MARGIN + 16, 8, theme.SIDE_MARGIN + 16, 0)
        body.setSpacing(16)
        self.titles_label = QLabel("Recently studied")
        self.titles_label.setObjectName("smSection")
        self.titles = ContactSheet(host.images, "titles")
        self.titles.activated.connect(page.open_title)
        self.titles.menuRequested.connect(page.title_menu)
        self.moments_label = QLabel("Moments")
        self.moments_label.setObjectName("smSection")
        self.moments_hint = QLabel("Frames Somnium chose across your library. Click one to play from that moment.")
        self.moments_hint.setObjectName("smMeta")
        self.moments = ContactSheet(host.images, "moments")
        self.moments.activated.connect(lambda payload: host.play_at(*payload))
        self.moments.menuRequested.connect(page.moment_menu)
        body.addWidget(self.titles_label)
        body.addWidget(self.titles)
        body.addSpacing(30)
        body.addWidget(self.moments_label)
        body.addWidget(self.moments_hint)
        body.addSpacing(2)
        body.addWidget(self.moments)
        layout.addLayout(body)
        layout.addStretch(1)
        self.setWidget(content)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.hero.setFixedHeight(max(380, min(640, round(self.viewport().height() * 0.62))))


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
        actions = QHBoxLayout()
        actions.setSpacing(12)
        actions.addWidget(self.play)
        actions.addWidget(self.open)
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
        self.views = QStackedWidget()
        self.state = _StateView(host, self)
        self.overview = _Overview(host, self)
        self.title_view = _TitleView(host, self)
        for view in (self.state, self.overview, self.title_view):
            self.views.addWidget(view)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.views)
        self._reload_timer = QTimer(self)
        self._reload_timer.setSingleShot(True)
        self._reload_timer.setInterval(500)  # new frames arrive in bursts; refresh at most twice a second
        self._reload_timer.timeout.connect(self._reload_if_shown)
        host.somnium.statusChanged.connect(self._on_status)
        host.somnium.framesChanged.connect(lambda _media_id: self.mark_dirty())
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
            if self.views.currentWidget() is not self.title_view:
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
        self.overview.hero.setVisible(bool(slides))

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

    # ---- navigation inside Somnium
    def open_title(self, media_id: int) -> None:
        if self.title_view.open_title(media_id):
            self.views.setCurrentWidget(self.title_view)

    def back(self) -> None:
        if self.views.currentWidget() is self.title_view:
            self.views.setCurrentWidget(self.overview)
            self.reload()

    def title_menu(self, media_id: int, position: QPoint) -> None:
        menu = QMenu(self)
        menu.addAction("Show Frames").triggered.connect(lambda: self.open_title(media_id))
        menu.addAction("Open in Chrysa").triggered.connect(lambda: self._host.open_in_chrysa(media_id))
        menu.addSeparator()
        menu.addAction("Analyse Again").triggered.connect(lambda: self._host.somnium.reanalyse(media_id))
        menu.exec(position)

    def moment_menu(self, payload, position: QPoint) -> None:
        media_id, seconds = payload
        menu = QMenu(self)
        menu.addAction(f"Play from {format_clock(seconds)}").triggered.connect(lambda: self._host.play_at(media_id, seconds))
        menu.addAction("Show All Frames of This Title").triggered.connect(lambda: self.open_title(media_id))
        menu.addAction("Open in Chrysa").triggered.connect(lambda: self._host.open_in_chrysa(media_id))
        menu.exec(position)
