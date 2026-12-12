"""Browsing pages: Library home (hero + rows), poster grids, search results and the show detail view."""

from __future__ import annotations

import math
import os
from dataclasses import dataclass, replace

from PyQt6.QtCore import QEasingCurve, QPoint, QPointF, QRectF, QSize, Qt, QTimer, QVariantAnimation, pyqtSignal
from PyQt6.QtGui import (
    QColor,
    QFont,
    QFontMetricsF,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
)
from PyQt6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QListView,
    QPushButton,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from .. import posters
from ..models import Details, Media, NextUp, Show, format_duration, plural
from ..somnium import curator
from . import icons, theme
from . import backdrop
from .images import ImageLoader
from .signature import Rule
from .theme import EDITORIAL_GUTTER
from .widgets import (
    CARD_INSET,
    CardGrid,
    CardModel,
    CardRow,
    PlayButton,
    SmoothScrollArea,
    continue_card,
    discard,
    episode_card,
    movie_card,
    paint_pill,
    paint_placeholder,
    show_card,
)


@dataclass(slots=True)
class HeroItem:
    """One slide of the featured carousel."""

    payload: Media | Show
    title: str
    meta: str
    image: str | None
    label: str  # playback action
    next_up: NextUp | None = None  # what a show's button plays
    thumb_media_id: int | None = None
    synopsis: str = ""
    ambient: str | None = None


def recently_added(library, shows: list[Show], loose: list[Media], limit: int = 20) -> list[Media | Show]:
    """Movies, other videos and shows, newest file first (a show counts by its newest episode)."""
    entries: list[tuple[float, Media | Show]] = [(m.mtime, m) for m in loose]
    for show in shows:
        entries.append((max((e.mtime for e in library.episodes(show.id)), default=0.0), show))
    entries.sort(key=lambda entry: entry[0], reverse=True)
    return [payload for _mtime, payload in entries[:limit]]


class HeroCarousel(QWidget):
    """An editorial title block set into a landscape artwork stage."""

    INTERVAL_MS = 12000

    def __init__(self, host, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._host = host
        self._items: list[HeroItem] = []
        self._index = 0
        self._previous = -1
        self._fade = 1.0
        self._dots: list[QRectF] = []
        self._button_top = 0
        self._on_stage = True
        self.setFixedHeight(350)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        self._play = PlayButton(parent=self, height=42)
        self._play.clicked.connect(self._activate)
        self._info = QPushButton("Details", self)
        self._info.setObjectName("heroDetails")
        self._info.setCursor(Qt.CursorShape.PointingHandCursor)
        self._info.setFixedHeight(42)
        self._info.clicked.connect(self._more_info)
        self._options = QToolButton(self)
        self._options.setObjectName("heroOptions")
        self._options.setFixedSize(42, 42)
        self._options.setIcon(icons.icon("more", theme.ICON_IDLE))
        self._options.setToolTip("Title actions")
        self._options.setAccessibleName("Title actions")
        self._options.setCursor(Qt.CursorShape.PointingHandCursor)
        self._options.clicked.connect(self._open_options)

        self._animation = QVariantAnimation(self)
        self._animation.setDuration(theme.ms("cinematic"))
        self._animation.setStartValue(0.0)
        self._animation.setEndValue(1.0)
        self._animation.valueChanged.connect(self._set_fade)
        self._timer = QTimer(self)
        self._timer.setInterval(self.INTERVAL_MS)
        self._timer.timeout.connect(lambda: self.show_index((self._index + 1) % len(self._items)))
        host.thumbs.thumbnailReady.connect(self.on_thumbnail)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setAccessibleName("Featured titles")

    # ------------------------------------------------------------- content

    @property
    def items(self) -> list[HeroItem]:
        return self._items

    def set_items(self, items: list[HeroItem]) -> None:
        selected = self._items[self._index].payload if self._items else None
        self._animation.stop()
        self._items = items
        self._index = next((index for index, item in enumerate(items)
                            if type(item.payload) is type(selected) and selected.id == item.payload.id), 0)
        self._previous, self._fade = -1, 1.0
        self.setVisible(bool(items))
        self._timer.setInterval(self.INTERVAL_MS)
        self._restart_timer()
        self._sync_buttons()
        self.update()

    def show_index(self, index: int) -> None:
        if not self._items or index == self._index:
            return
        self._previous, self._index = self._index, index
        self._sync_buttons()
        self._restart_timer()
        self._animation.stop()
        if theme.reduced_motion():
            self._set_fade(1.0)
        else:
            self._animation.start()

    def on_thumbnail(self, media_id: int, path: str) -> None:
        for item in self._items:
            if path and item.thumb_media_id == media_id and not item.image:
                item.image = path
                self.update()

    def _set_fade(self, value) -> None:
        self._fade = float(value)
        if self._fade >= 1.0:
            self._previous = -1
        self.update()

    def _sync_buttons(self) -> None:
        if not self._items:
            return
        self._play.setText(self._items[self._index].label)
        self._play.adjustSize()
        self._info.adjustSize()
        self._layout_buttons()

    def _restart_timer(self) -> None:
        if self._on_stage and len(self._items) > 1 and self.isVisible() and not theme.reduced_motion():
            self._timer.start()
        else:
            self._timer.stop()

    def set_on_stage(self, shown: bool) -> None:
        if shown != self._on_stage:
            self._on_stage = shown
            self._restart_timer()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._restart_timer()

    def hideEvent(self, event) -> None:
        self._timer.stop()
        self._animation.stop()
        self._set_fade(1.0)
        super().hideEvent(event)

    def _card(self) -> QRectF:
        return QRectF(0, 0, self.width(), self.height())

    def _layout_buttons(self) -> None:
        card = self._card()
        self._button_top = round(card.bottom() - 72 - self._play.height())
        left = EDITORIAL_GUTTER
        self._play.move(left, self._button_top)
        self._info.move(left + self._play.width() + 10, self._button_top)
        self._options.move(self._info.x() + self._info.width() + 6, self._button_top)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.setFixedHeight(max(350, min(516, round(self.width() * 0.275))))
        self._layout_buttons()

    def keyPressEvent(self, event) -> None:
        if self._items and event.key() in (Qt.Key.Key_Left, Qt.Key.Key_Right):
            step = -1 if event.key() == Qt.Key.Key_Left else 1
            self.show_index((self._index + step) % len(self._items))
        else:
            super().keyPressEvent(event)

    # ------------------------------------------------------------- actions

    def _activate(self) -> None:
        if not self._items:
            return
        item = self._items[self._index]
        if isinstance(item.payload, Show):
            if item.next_up is not None:
                self._host.play(item.next_up.episode, item.next_up.action != "resume")
            else:
                self._host.open_show(item.payload)
        else:
            self._host.play(item.payload)

    def _more_info(self) -> None:
        if self._items:
            self._host.open_details(self._items[self._index].payload)

    def _open_options(self) -> None:
        if self._items:
            position = self._options.mapToGlobal(QPoint(0, self._options.height()))
            self._host.show_menu(self._items[self._index].payload, position)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            return
        point = event.position()
        for index, dot in enumerate(self._dots):
            if dot.adjusted(-6, -8, 6, 8).contains(point):
                self.show_index(index)
                return
        if self._card().contains(point):
            self._activate()

    # ------------------------------------------------------------ painting

    def _paint_cover(self, painter: QPainter, item: HeroItem, rect: QRectF) -> bool:
        if not item.image:
            return False
        # Bucket image requests so dragging the window does not decode once per pixel.
        request = QSize(math.ceil(rect.width() / 160) * 160, math.ceil(rect.height() / 32) * 32)
        dpr = self.devicePixelRatioF()
        pixmap = self._host.images.get(item.image, request, dpr, self)
        if pixmap is not None:
            excess_x = (request.width() - rect.width()) * dpr
            excess_y = (request.height() - rect.height()) * dpr
            source = QRectF(excess_x / 2, excess_y / 2, rect.width() * dpr, rect.height() * dpr)
            painter.drawPixmap(rect, pixmap, source)
        return pixmap is not None

    def paintEvent(self, _event) -> None:
        if not self._items:
            return
        painter = QPainter(self)
        painter.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        card = self._card()
        item = self._items[self._index]
        previous = self._items[self._previous] if 0 <= self._previous < len(self._items) else None
        base = previous.ambient if previous else item.ambient
        ambient = theme.mix(base or theme.BG, item.ambient or theme.BG, self._fade)
        painter.fillRect(card, QColor(ambient))

        art = card
        if previous:
            self._paint_cover(painter, previous, art)
        painter.setOpacity(self._fade)
        if not self._paint_cover(painter, item, art):
            painter.fillRect(art, QColor(ambient))
        painter.setOpacity(1.0)

        shade = QLinearGradient(art.left(), 0, art.right(), 0)
        for stop, alpha in ((0.0, 255), (0.13, 246), (0.35, 194), (0.52, 98), (0.70, 0)):
            colour = QColor(ambient)
            colour.setAlpha(alpha)
            shade.setColorAt(stop, colour)
        painter.fillRect(art, shade)
        floor = QLinearGradient(0, card.height() * 0.48, 0, card.bottom())
        for stop, alpha in ((0.0, 0), (0.46, 74), (0.76, 204), (1, 255)):
            colour = QColor(theme.BG)
            colour.setAlpha(alpha)
            floor.setColorAt(stop, colour)
        painter.fillRect(card, floor)

        left = EDITORIAL_GUTTER
        width = min(820, card.width() * 0.60 - left)
        meta_font = theme.ui_font(13, QFont.Weight.Medium)
        body_font = theme.ui_font(15)
        synopsis = wrap_two_lines(item.synopsis, QFontMetricsF(body_font), min(480, width))
        baseline = self._button_top - 18
        if synopsis:
            painter.setFont(body_font)
            painter.setPen(QColor(theme.TEXT_SOFT))
            for line in reversed(synopsis):
                painter.drawText(QPointF(left, baseline), line)
                baseline -= 22
            baseline -= 6
        painter.setFont(meta_font)
        painter.setPen(QColor(theme.ACCENT))
        metrics = QFontMetricsF(meta_font)
        painter.drawText(QPointF(left, baseline), metrics.elidedText(item.meta, Qt.TextElideMode.ElideRight, width))

        title_font = theme.display_font(max(54, min(112, round(card.width() * 0.060))))
        painter.setFont(title_font)
        painter.setPen(QColor(theme.TEXT))
        lines = wrap_two_lines(item.title, QFontMetricsF(title_font), width)
        leading = title_font.pixelSize() * 0.81
        title_baseline = baseline - 26 - leading * max(0, len(lines) - 1)
        for index, line in enumerate(lines):
            painter.drawText(QPointF(left, title_baseline + leading * index), line)

        if self.hasFocus():
            painter.setPen(QPen(QColor(theme.ACCENT), 2))
            painter.drawLine(QPointF(left, self._button_top - 8), QPointF(left + 28, self._button_top - 8))

        self._dots = []
        painter.setPen(Qt.PenStyle.NoPen)
        for index in range(len(self._items)) if len(self._items) > 1 else ():
            dot = QRectF(card.right() - EDITORIAL_GUTTER - 26 * (len(self._items) - index - 1) - 16, self._button_top + 22, 16, 2)
            self._dots.append(dot)
            painter.fillRect(dot, QColor(theme.ACCENT if index == self._index else theme.BORDER))
        painter.end()


class HomePage(SmoothScrollArea):
    """Theatre foyer with a featured title, a resume shelf and one collection."""

    HERO_SLIDES = 5

    def __init__(self, host, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._host = host
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(0, 0, 0, 64)
        layout.setSpacing(0)

        self.hero = HeroCarousel(host)
        self.hero.hide()
        self.continue_row = CardRow("Continue Watching", poster=True, editorial=True)
        self.atmosphere_row = CardRow("Atmosphere", poster=True)
        self.atmosphere_row.hide()
        host.somnium.profilesChanged.connect(self.reload_atmosphere)
        self.curated_row = CardRow(curator.COLLECTIONS[0], poster=True)
        self.curated_row.hide()
        host.somnium.profilesChanged.connect(self.reload_curator)
        self.collection = QWidget()
        collection = QVBoxLayout(self.collection)
        collection.setContentsMargins(EDITORIAL_GUTTER - CARD_INSET, 0, EDITORIAL_GUTTER - CARD_INSET, 0)
        collection.setSpacing(24)
        heading = QLabel("The Collection")
        heading.setObjectName("pageTitle")
        heading.setContentsMargins(CARD_INSET, 0, 0, 0)
        collection.addWidget(heading)
        collection.addWidget(Rule())
        self.collection_grids: dict[str, CardGrid] = {}
        for key, title in (("shows", "Shows"), ("movies", "Movies"), ("others", "Others")):
            section = QWidget()
            section_layout = QVBoxLayout(section)
            section_layout.setContentsMargins(0, 0, 0, 0)
            section_layout.setSpacing(10)
            label = QLabel(title)
            label.setObjectName("sectionTitle")
            label.setContentsMargins(CARD_INSET, 0, 0, 0)
            grid = CardGrid(poster=True, editorial=True)
            self.collection_grids[key] = grid
            section_layout.addWidget(label)
            section_layout.addWidget(grid)
            collection.addWidget(section)

        layout.addWidget(self.hero)
        layout.addWidget(self.continue_row)
        layout.addSpacing(38)
        layout.addWidget(self.collection)
        for row in (self.curated_row, self.atmosphere_row):
            layout.addSpacing(28)
            layout.addWidget(row)

        self._empty = _EmptyState(host)
        layout.addWidget(self._empty, 1)
        layout.addStretch(1)
        self.setWidget(content)
        backdrop.install(self)
        self.verticalScrollBar().valueChanged.connect(
            lambda value: self.hero.set_on_stage(value < self.hero.height()))

    def reload(self) -> None:
        library, card = self._host.library, self._host.make_card
        shows, movies, others = library.shows(), library.movies(), library.others()
        resume = library.continue_watching()
        recent = recently_added(library, shows, movies + others)
        self.continue_row.set_cards([card(self._resume_poster(m)) for m in resume])
        films = [self._poster(movie_card(m, poster=True, details=True), library.media_details(m.id)) for m in movies]
        series = [self._poster(show_card(show, poster=True, details=True), library.show_details(show.id)) for show in shows]
        loose = [self._poster(movie_card(m, poster=True, details=True), None) for m in others]
        for key, models in (("shows", series), ("movies", films), ("others", loose)):
            grid = self.collection_grids[key]
            grid.set_cards([card(model) for model in sorted(models, key=lambda model: model.title.casefold())])
            grid.parentWidget().setVisible(bool(models))
        self.collection.setVisible(bool(shows or movies or others))
        self.hero.set_items(self._hero_items(resume, recent))
        self._empty.setVisible(not (shows or movies or others))
        self._empty.refresh()
        self.reload_atmosphere(movies=movies)
        self.reload_curator(movies=movies)

    def _resume_poster(self, media: Media) -> CardModel:
        """A Continue Watching card with the poster of the movie, or of the episode's show."""
        library = self._host.library
        if media.show_id is not None:
            show = library.show(media.show_id)
            image = posters.poster_of_show(library, show) if show else None
        else:
            image = posters.poster_of_movie(library, media)
        return replace(continue_card(media), image=image or media.image, poster=True, poster_art=bool(image),
                       quiet=True, badge="")

    @staticmethod
    def _poster(model: CardModel, details: Details | None) -> CardModel:
        native_cover = _existing(model.payload.cover_path)
        image = native_cover or _existing(details.image_path if details else None)
        return replace(model, image=image or model.image, poster_art=bool(image), quiet=True,
                       subtitle=str(model.payload.year or ""))

    def scroll_to_collection(self, key: str) -> None:
        section = self.collection_grids[key].parentWidget()
        if section.isVisibleTo(self.widget()):
            self.verticalScrollBar().setValue(section.mapTo(self.widget(), QPoint()).y())

    def reload_atmosphere(self, *, movies: list[Media] | None = None) -> None:
        if movies is None:
            movies = self._host.library.movies()
        title, titles = self._host.somnium.atmosphere_shelf(movies)
        self.atmosphere_row.set_title(title)
        self.atmosphere_row.set_cards([self._host.make_card(replace(movie_card(m, poster=True, details=True), quiet=True)) for m in titles])

    def reload_curator(self, *, movies: list[Media] | None = None) -> None:
        matches = self._host.somnium.curated(curator.COLLECTIONS[0], movies)
        self.curated_row.set_cards([
            self._host.make_card(replace(movie_card(media, poster=True, details=True), subtitle=reason, quiet=True))
            for media, reason in matches
        ])

    def _hero_items(self, resume: list[Media], recent: list[Media | Show]) -> list[HeroItem]:
        items: list[HeroItem] = []
        seen: set[tuple[str, int]] = set()
        library = self._host.library
        for payload in [*resume[:3], *recent]:
            if len(items) >= self.HERO_SLIDES:
                break
            show = payload if isinstance(payload, Show) else library.show(payload.show_id) if payload.show_id else None
            key = ("show", show.id) if show else ("media", payload.id)
            if key in seen:
                continue
            seen.add(key)
            if isinstance(payload, Show):
                upcoming = library.next_up(payload.id)
                details = library.show_details(payload.id)
                media_id = upcoming.episode.id if upcoming else payload.first_media_id
                title = payload.title
                meta = "   ·   ".join(part for part in (str(payload.year or ""), payload.summary) if part)
                action = upcoming.label if upcoming else "View series"
            else:
                upcoming = None
                details = library.media_details(payload.id)
                media_id = payload.id
                title = payload.heading
                length = f"{format_duration(payload.remaining)} left" if payload.in_progress else format_duration(payload.total_duration)
                meta = "   ·   ".join(part for part in (payload.episode_code, str(payload.year or ""), length) if part)
                action = "Resume" if payload.in_progress else "Play"

            spoiler_media = payload if isinstance(payload, Media) else upcoming.episode if upcoming else None
            limit = self._host.somnium.visible_until(spoiler_media) if spoiler_media else 0
            frames = self._host.somnium.frames_for(media_id) if media_id is not None else []
            frame = max((entry for entry in frames if (limit is None or entry.time <= limit)
                         and _existing(entry.path)), key=lambda entry: entry.appeal, default=None)
            wide_frame = None
            ambient = None
            if frame:
                safe_wide = frame.hero_time is not None and (limit is None or frame.hero_time <= limit)
                wide_frame = (_existing(frame.hero_path) if safe_wide else None) or frame.path
                colour = next((swatch.get("rgb") for swatch in frame.palette if swatch.get("rgb")), None)
                if colour and QColor(colour).isValid():
                    ambient = theme.mix(theme.BG, colour, 0.15)
            local_still = payload.thumb_path if isinstance(payload, Media) else payload.backdrop_path or payload.episode_image
            cover = (_existing(details.backdrop_path if details else None)
                     or wide_frame or _existing(local_still) or _existing(payload.image))
            show_details = library.show_details(show.id) if show and isinstance(payload, Media) else None
            synopsis = (details.plot if details else None) or (show_details.plot if show_details else None) or ""
            items.append(HeroItem(payload, title, meta, cover, action, upcoming, media_id, synopsis, ambient))
        return items

    def refresh_empty_state(self) -> None:
        """A scan started or ended: the 'library is empty' text depends on that."""
        self._empty.refresh()


class _EmptyState(QWidget):
    """Shown on Home when the library has no videos at all."""

    def __init__(self, host, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._host = host
        title = QLabel("Your library is empty")
        title.setObjectName("emptyTitle")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._hint = QLabel()
        self._hint.setObjectName("hint")
        self._hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._hint.setWordWrap(True)
        add = QPushButton("Add a Folder…")
        add.setObjectName("primary")
        add.setCursor(Qt.CursorShape.PointingHandCursor)
        add.clicked.connect(host.manage_folders)
        rescan = QPushButton("Rescan Library")
        rescan.setCursor(Qt.CursorShape.PointingHandCursor)
        rescan.clicked.connect(lambda: host.rescan(manual=True))
        self._title = title
        self._actions = (add, rescan)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        buttons.addWidget(add)
        buttons.addWidget(rescan)
        buttons.addStretch(1)
        buttons.setSpacing(12)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(theme.SIDE_MARGIN, 90, theme.SIDE_MARGIN, 40)
        layout.setSpacing(14)
        layout.addWidget(title)
        layout.addWidget(self._hint)
        layout.addSpacing(10)
        layout.addLayout(buttons)

    def refresh(self) -> None:
        folders = self._host.library.folders()
        listed = ", ".join(f.path for f in folders)
        scanning = self._host.is_scanning and bool(folders)
        if scanning:
            title, text = "Looking for videos…", f"Scanning {listed}. This takes a moment the first time."
        elif not folders:
            title, text = "Your library is empty", "Add a folder that holds your movies and TV shows to get started."
        else:
            title, text = "Your library is empty", f"No videos were found in {listed}."
        self._title.setText(title)
        self._hint.setText(text)
        for button in self._actions:
            button.setVisible(not scanning)


class SearchPage(SmoothScrollArea):
    """Results of the search box, grouped by kind."""

    def __init__(self, host) -> None:
        super().__init__()
        self._host = host
        self._query = ""
        content = QWidget()
        self._title = QLabel()
        self._title.setObjectName("pageTitle")
        self._title.setContentsMargins(CARD_INSET, 0, CARD_INSET, 0)
        self._nothing = QLabel("Nothing in your library matches. Try fewer or different words.")
        self._nothing.setObjectName("hint")
        self._nothing.setContentsMargins(CARD_INSET, 0, CARD_INSET, 0)

        layout = QVBoxLayout(content)
        layout.setContentsMargins(theme.SIDE_MARGIN - CARD_INSET, 28, theme.SIDE_MARGIN - CARD_INSET, 48)
        layout.setSpacing(16)
        layout.addWidget(self._title)
        layout.addWidget(self._nothing)
        self._sections: dict[str, tuple[QLabel, CardGrid]] = {}
        for key, heading in (("shows", "TV Shows"), ("movies", "Movies"), ("others", "Other Videos"), ("episodes", "Episodes")):
            label = QLabel(heading)
            label.setObjectName("rowTitle")
            label.setContentsMargins(CARD_INSET, 14, CARD_INSET, 0)
            grid = CardGrid(poster=key in ("shows", "movies"))
            layout.addWidget(label)
            layout.addWidget(grid)
            self._sections[key] = (label, grid)
        layout.addStretch(1)
        self.setWidget(content)
        backdrop.install(self)

    def search(self, query: str) -> None:
        self._query = query.strip()
        self.reload()
        self.verticalScrollBar().setValue(0)

    def reload(self) -> None:
        results = self._host.library.search(self._query)
        builders = {
            "shows": lambda show: show_card(show, poster=True),
            "movies": lambda media: movie_card(media, poster=True),
            "others": movie_card,
            "episodes": episode_card,
        }
        total = 0
        for key, (label, grid) in self._sections.items():
            items = results[key]
            total += len(items)
            grid.set_cards([self._host.make_card(builders[key](item)) for item in items])
            label.setVisible(bool(items))
            grid.setVisible(bool(items))
        self._title.setText(f"Results for “{self._query}”")
        self._nothing.setVisible(total == 0)


# ---------------------------------------------------------------------------
# show detail
# ---------------------------------------------------------------------------


def _rating_part(rating: float | None) -> list[str]:
    return [f"★ {rating:.1f}"] if rating else []


def wrap_two_lines(text: str, metrics: QFontMetricsF, width: float) -> list[str]:
    """Fit *text* into at most two lines of *width*, the second ending in an ellipsis if it overflows."""
    words, first = text.split(), ""
    while words and metrics.horizontalAdvance(f"{first} {words[0]}".strip()) <= width:
        first = f"{first} {words.pop(0)}".strip()
    if not first and words:  # one word wider than the line
        return [metrics.elidedText(words[0], Qt.TextElideMode.ElideRight, width)]
    lines = [first] if first else []
    if words:
        lines.append(metrics.elidedText(" ".join(words), Qt.TextElideMode.ElideRight, width))
    return lines


class ShowBanner(QWidget):
    """The picture header of a show; clicking it plays what is next."""

    playRequested = pyqtSignal()
    backRequested = pyqtSignal()
    HEIGHT = 330

    def __init__(self, images: ImageLoader, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._images = images
        self._title = ""
        self._meta = ""  # "1994 · 10 Seasons · 234 Episodes"
        self._line = ""  # what the big button does: "S6:E21 · The One … · 17m left"
        self._playable = False
        self._image: str | None = None
        self.setFixedHeight(self.HEIGHT)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        self._back = QToolButton(self)
        self._back.setIcon(icons.icon("back"))
        self._back.setIconSize(QSize(24, 24))
        self._back.setToolTip("Back (Esc)")
        self._back.setCursor(Qt.CursorShape.PointingHandCursor)
        self._back.setFixedSize(38, 38)
        self._back.setObjectName("backRound")
        self._back.move(theme.SIDE_MARGIN, 24)
        self._back.clicked.connect(self.backRequested)

        self._play = PlayButton(parent=self)
        self._play.clicked.connect(self.playRequested)

    def apply_theme(self) -> None:
        self._back.setIcon(icons.icon("back"))

    def set_show(self, show: Show, next_up: NextUp | None, image: str | None = None, rating: float | None = None) -> None:
        """Banner for a show; *image* overrides the generated frame (a fetched backdrop)."""
        meta = [str(show.year)] if show.year else []
        meta.append(show.summary)
        self.set_content(
            show.title, "  ·  ".join(meta + _rating_part(rating)), self._next_line(next_up),
            next_up.label if next_up else "Play", next_up is not None,
            image or (show.backdrop_path if self.has_backdrop(show) else show.image),
        )

    def set_content(self, title: str, meta: str, line: str, label: str, playable: bool, image: str | None) -> None:
        self._title, self._meta, self._line, self._playable = title, meta, line, playable
        self._play.setText(label)
        self._play.setEnabled(playable)
        self._play.adjustSize()
        self._place_play()
        self._image = None
        self.set_image(image)
        self.update()

    def _place_play(self) -> None:
        self._play.move(theme.SIDE_MARGIN, self.height() - 28 - self._play.height())

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.setFixedHeight(max(302, min(420, round(self.width() * 0.30))))
        self._place_play()

    @staticmethod
    def has_backdrop(show: Show) -> bool:
        """Whether the show's wide banner frame exists (the cache may have been cleared)."""
        return bool(show.backdrop_path) and os.path.isfile(show.backdrop_path)

    def set_image(self, path: str | None) -> None:
        if path and path != self._image:
            self._image = path
            self.update()

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._playable:
            self.playRequested.emit()

    @staticmethod
    def _next_line(next_up: NextUp | None) -> str:
        if next_up is None:
            return ""
        episode = next_up.episode
        parts = [episode.episode_code, episode.title]
        if next_up.action == "resume":
            parts.append(f"{format_duration(episode.remaining)} left")
        elif episode.total_duration:
            parts.append(format_duration(episode.total_duration))
        return "  ·  ".join(p for p in parts if p)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHints(
            QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform
            | QPainter.RenderHint.TextAntialiasing
        )
        rect = QRectF(self.rect())
        painter.fillRect(rect, QColor(theme.BG))
        # Ask for the picture in coarse width steps so resizing the window does not
        # trigger a fresh decode for every pixel, then crop the excess.
        step = 240
        request = QSize(math.ceil(self.width() / step) * step, self.height())
        dpr = self.devicePixelRatioF()
        pixmap = self._images.get(self._image, request, dpr, self)
        if pixmap is not None:
            excess = (request.width() - self.width()) * dpr
            source = QRectF(excess / 2, 0, self.width() * dpr, self.height() * dpr)
            painter.drawPixmap(rect, pixmap, source)
        elif self._title:
            paint_placeholder(painter, rect, self._title)

        side = QLinearGradient(0, 0, rect.width(), 0)
        base = QColor(theme.BG)  # the banner melts into the page, so its type follows the theme
        ink = (base.red(), base.green(), base.blue())
        side.setColorAt(0.0, QColor(*ink, 235))
        side.setColorAt(0.35, QColor(*ink, 150))
        side.setColorAt(0.75, QColor(*ink, 0))
        painter.fillRect(rect, side)
        fade = QLinearGradient(0, rect.height() * 0.45, 0, rect.height())
        fade.setColorAt(0.0, QColor(*ink, 0))
        fade.setColorAt(1.0, QColor(*ink, 255))
        painter.fillRect(rect, fade)

        if not self._title:
            painter.end()
            return
        left = float(theme.SIDE_MARGIN)
        available = rect.width() * 0.62
        baseline = float(self._play.y()) - 22

        line = self._line
        if line:
            font = theme.ui_font(15, QFont.Weight.Medium)
            painter.setFont(font)
            painter.setPen(QColor(theme.TEXT_SOFT))
            metrics = QFontMetricsF(font)
            painter.drawText(QPointF(left, baseline), metrics.elidedText(line, Qt.TextElideMode.ElideRight, available))
            baseline -= metrics.height() + 6

        font = theme.ui_font(15)
        painter.setFont(font)
        painter.setPen(QColor(theme.TEXT_DIM))
        painter.drawText(QPointF(left, baseline), QFontMetricsF(font).elidedText(self._meta, Qt.TextElideMode.ElideRight, available))
        baseline -= QFontMetricsF(font).height() + 8

        font = theme.display_font(max(46, min(78, round(rect.width() * 0.057))))
        metrics = QFontMetricsF(font)
        while metrics.horizontalAdvance(self._title) > available and font.pixelSize() > 26:
            font.setPixelSize(font.pixelSize() - 2)
            metrics = QFontMetricsF(font)
        painter.setFont(font)
        painter.setPen(QColor(theme.TEXT))
        painter.drawText(
            QPointF(left, baseline - metrics.descent() + 4),
            metrics.elidedText(self._title, Qt.TextElideMode.ElideRight, available),
        )
        painter.end()


class EpisodeRow(QWidget):
    """One line of the episode list: number, frame, title, running time, play button."""

    playRequested = pyqtSignal(object, bool)  # media, from the beginning
    scenesRequested = pyqtSignal(int)
    HEIGHT = 124
    _THUMB = QSize(176, 99)

    def __init__(
        self, media: Media, label: str, images: ImageLoader, details: Details | None = None,
        parent: QWidget | None = None, *, explore: bool = False,
    ) -> None:
        super().__init__(parent)
        self.media = media
        self._label = label
        self._images = images
        self._plot = details.plot if details and details.plot else ""
        fetched = details.image_path if details and details.image_path and os.path.isfile(details.image_path) else None
        self._image = media.image or fetched  # the real frame wins; the downloaded still fills in until it exists
        self.setFixedHeight(self.HEIGHT)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)

        if media.in_progress:
            text, primary = "Resume", True
        elif media.is_finished:
            text, primary = "Play Again", False
        else:
            text, primary = "Play", False
        if primary:
            self._button = PlayButton(text, self)
        else:
            self._button = QPushButton(text, self)
            self._button.setObjectName("outline")
            self._button.setIcon(icons.icon("play", theme.TEXT_SOFT))
            self._button.setIconSize(QSize(14, 14))
            self._button.setCursor(Qt.CursorShape.PointingHandCursor)
        self._button.setFixedSize(128, 38)
        self._button.clicked.connect(lambda: self.playRequested.emit(self.media, False))

        self._restart = QToolButton(self)
        self._restart.setIcon(icons.icon("restart", theme.TEXT_DIM))
        self._restart.setIconSize(QSize(20, 20))
        self._restart.setToolTip("Start over from the beginning")
        self._restart.setCursor(Qt.CursorShape.PointingHandCursor)
        self._restart.setFixedSize(38, 38)
        self._restart.setVisible(media.in_progress)
        self._restart.clicked.connect(lambda: self.playRequested.emit(self.media, True))

        self._explore = QToolButton(self)
        self._explore.setIcon(icons.icon("film", theme.TEXT_DIM))
        self._explore.setIconSize(QSize(20, 20))
        self._explore.setAccessibleName("Scene Explorer")
        self._explore.setToolTip("Scene Explorer")
        self._explore.setCursor(Qt.CursorShape.PointingHandCursor)
        self._explore.setFixedSize(38, 38)
        self._explore.setVisible(explore)
        self._explore.clicked.connect(lambda: self.scenesRequested.emit(self.media.id))

    def apply_theme(self) -> None:
        if self._button.objectName() == "outline":
            self._button.setIcon(icons.icon("play", theme.TEXT_SOFT))
        self._restart.setIcon(icons.icon("restart", theme.TEXT_DIM))
        self._explore.setIcon(icons.icon("film", theme.TEXT_DIM))

    def on_thumbnail(self, media_id: int, path: str) -> None:
        if path and media_id == self.media.id and not self._image:
            self._image = path
            self.update()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        y = (self.height() - self._button.height()) // 2
        self._button.move(self.width() - 20 - self._button.width(), y)
        self._restart.move(self._button.x() - 8 - self._restart.width(), y)
        anchor = self._restart if self.media.in_progress else self._button
        self._explore.move(anchor.x() - 8 - self._explore.width(), y)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.playRequested.emit(self.media, False)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHints(
            QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform
            | QPainter.RenderHint.TextAntialiasing
        )
        rect = QRectF(self.rect())
        if self.underMouse():
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(255, 255, 255, 15))
            painter.drawRoundedRect(rect.adjusted(0, 2, 0, -2), 12, 12)
        else:
            painter.setPen(QColor(theme.BORDER))
            painter.drawLine(QPointF(12, rect.bottom() - 0.5), QPointF(rect.right() - 12, rect.bottom() - 0.5))

        media = self.media
        font = theme.ui_font(22, QFont.Weight.Medium)
        painter.setFont(font)
        painter.setPen(QColor(theme.TEXT_DIM))
        painter.drawText(QRectF(0, 0, 64, rect.height()), Qt.AlignmentFlag.AlignCenter, self._label)

        thumb = QRectF(70, (rect.height() - self._THUMB.height()) / 2, self._THUMB.width(), self._THUMB.height())
        clip = QPainterPath()
        clip.addRoundedRect(thumb, 10, 10)
        painter.save()
        painter.setClipPath(clip)
        pixmap = self._images.get(self._image, self._THUMB, self.devicePixelRatioF(), self)
        if pixmap is not None:
            painter.drawPixmap(thumb.toAlignedRect(), pixmap)
        else:
            paint_placeholder(painter, thumb, media.title)
        if media.is_finished:
            painter.fillRect(thumb, QColor(0, 0, 0, 120))
        if media.in_progress or media.is_finished:
            track = QRectF(thumb.left(), thumb.bottom() - 4, thumb.width(), 4)
            painter.fillRect(track, QColor(255, 255, 255, 90))
            painter.fillRect(QRectF(track.left(), track.top(), track.width() * media.fraction, 4), QColor(theme.ACCENT))
        painter.restore()
        if media.is_finished:
            badge = QRectF(thumb.center().x() - 13, thumb.center().y() - 13, 26, 26)
            icons.paint(painter, "check", badge, "#ffffff")

        left = thumb.right() + 22
        leftmost = self._explore if self._explore.isVisible() else self._restart if self.media.in_progress else self._button
        right_limit = leftmost.x() - 18
        width = max(60.0, right_limit - left)
        font = theme.ui_font(16, QFont.Weight.DemiBold)
        metrics = QFontMetricsF(font)
        painter.setFont(font)
        painter.setPen(QColor(theme.TEXT))
        middle = rect.height() / 2
        title_y = middle - 4 if not self._plot else 36.0
        painter.drawText(QPointF(left, title_y), metrics.elidedText(media.title, Qt.TextElideMode.ElideRight, width))

        details = []
        if media.total_duration:
            details.append(format_duration(media.total_duration))
        if media.in_progress:
            details.append(f"{format_duration(media.remaining)} left")
        elif media.is_finished:
            details.append("Watched")
        font = theme.ui_font(13)
        painter.setFont(font)
        painter.setPen(QColor(theme.TEXT_DIM))
        painter.drawText(QPointF(left, middle + 20 if not self._plot else 57.0), "  ·  ".join(details))
        if self._plot:
            metrics = QFontMetricsF(font)
            painter.setPen(QColor(theme.TEXT_MUTED))
            for number, text in enumerate(wrap_two_lines(self._plot, metrics, width)):
                painter.drawText(QPointF(left, 78.0 + number * (metrics.height() + 1)), text)
        painter.end()

    def enterEvent(self, event) -> None:
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self.update()
        super().leaveEvent(event)


class SeasonBox(QComboBox):
    """The season drop-down, with a chevron painted where the style sheet leaves a gap."""

    def __init__(self, parent: QWidget | None = None, *, icon_colour: str | None = None) -> None:
        super().__init__(parent)
        self._icon_colour = icon_colour
        self.setView(QListView())  # a plain list view honours the style sheet's item padding
        self.setMaxVisibleItems(12)

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        side = 16.0
        icons.paint(painter, "chevron-down", QRectF(self.width() - side - 12, (self.height() - side) / 2, side, side),
                    self._icon_colour)
        painter.end()


def season_name(number: int) -> str:
    if number > 0:
        return f"Season {number}"
    return "Specials" if number == 0 else "Other Episodes"


class ShowPage(SmoothScrollArea):
    """Detail view of one show: banner, season selector, ordered episode list."""

    def __init__(self, host) -> None:
        super().__init__()
        self._host = host
        self._show: Show | None = None
        self._next: NextUp | None = None
        self._season: int | None = None
        self._rows: list[EpisodeRow] = []
        self._details: Details | None = None

        content = QWidget()
        self.banner = ShowBanner(host.images)
        self.banner.playRequested.connect(self._play_next)
        self.banner.backRequested.connect(host.go_back)
        self._plot = _plot_label()

        heading = QLabel("Episodes")
        heading.setObjectName("sectionTitle")
        self._count = QLabel()
        self._count.setObjectName("hint")
        self._seasons = SeasonBox()
        self._seasons.setCursor(Qt.CursorShape.PointingHandCursor)
        self._seasons.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._seasons.currentIndexChanged.connect(self._season_chosen)
        bar = QHBoxLayout()
        bar.setContentsMargins(theme.SIDE_MARGIN, 14, theme.SIDE_MARGIN, 12)
        bar.setSpacing(14)
        bar.addWidget(heading)
        bar.addWidget(self._count, 0, Qt.AlignmentFlag.AlignBottom)
        bar.addStretch(1)
        bar.addWidget(self._seasons)

        self._list = QVBoxLayout()
        self._list.setContentsMargins(theme.SIDE_MARGIN - 12, 0, theme.SIDE_MARGIN - 12, 0)
        self._list.setSpacing(0)

        layout = QVBoxLayout(content)
        layout.setContentsMargins(0, 0, 0, 56)
        layout.setSpacing(0)
        layout.addWidget(self.banner)
        layout.addWidget(self._plot)
        layout.addLayout(bar)
        layout.addLayout(self._list)
        layout.addStretch(1)
        self.setWidget(content)
        backdrop.install(self)

    @property
    def show_id(self) -> int | None:
        return self._show.id if self._show else None

    def open(self, show_id: int) -> bool:
        """Display *show_id* from the top, on the season that is up next."""
        self._season = None
        if not self._load(show_id):
            return False
        self.verticalScrollBar().setValue(0)
        return True

    def reload(self, follow_next: bool = False) -> bool:
        """Refresh after playback or a rescan. False if the show no longer exists.

        With ``follow_next`` the list jumps to the season of the episode that is
        up next (used after playback); otherwise the chosen season stays put.
        """
        if self._show is None:
            return False
        return self._load(self._show.id, None if follow_next else self._season)

    def _load(self, show_id: int, keep_season: int | None = None) -> bool:
        library = self._host.library
        show = library.show(show_id)
        if show is None:
            self._show = None
            return False
        self._show = show
        self._next = library.next_up(show_id)
        self._details = library.show_details(show_id)
        fetched = _existing(self._details.backdrop_path if self._details else None)
        self.banner.set_show(show, self._next, fetched, self._details.rating if self._details else None)
        self._plot.setText(self._details.plot if self._details and self._details.plot else "")
        self._plot.setVisible(bool(self._plot.text()))
        if not fetched and not self.banner.has_backdrop(show):
            self._host.thumbs.request_backdrop(show)

        seasons = library.seasons(show_id)
        wanted = keep_season
        if wanted not in seasons:
            upcoming = self._next.episode.season if self._next else None
            wanted = upcoming if upcoming in seasons else (-1 if upcoming is None and -1 in seasons else seasons[0])
        self._seasons.blockSignals(True)
        self._seasons.clear()
        for number in seasons:
            self._seasons.addItem(season_name(number), number)
        self._seasons.setCurrentIndex(seasons.index(wanted))
        self._seasons.blockSignals(False)
        self._seasons.setVisible(len(seasons) > 1)
        self._show_season(wanted)
        return True

    def on_backdrop(self, show_id: int, path: str) -> None:
        if path and self._show is not None and show_id == self._show.id and not (
            self._details and _existing(self._details.backdrop_path)
        ):
            self.banner.set_image(path)

    def _season_chosen(self, index: int) -> None:
        if index >= 0 and self._show is not None:
            self._show_season(self._seasons.itemData(index))

    def _show_season(self, season: int) -> None:
        self._season = season
        for row in self._rows:
            self._list.removeWidget(row)
            discard(row)
        self._rows = []
        episodes = self._host.library.episodes(self._show.id, season)
        fetched = self._host.library.episode_details(self._show.id)
        explore = self._host.somnium.enabled
        for index, episode in enumerate(episodes, start=1):
            label = str(episode.episode) if episode.episode is not None else str(index)
            row = EpisodeRow(episode, label, self._host.images, fetched.get(episode.id), explore=explore)
            row.playRequested.connect(self._host.play)
            row.scenesRequested.connect(self._host.explore_scenes)
            self._host.thumbs.thumbnailReady.connect(row.on_thumbnail)
            self._list.addWidget(row)
            self._rows.append(row)
        runtime = sum(e.total_duration for e in episodes)
        text = plural(len(episodes), "episode")
        if runtime:
            text += f"  ·  {format_duration(runtime)}"
        self._count.setText(text if self._seasons.count() <= 1 else f"{season_name(season)}  ·  {text}")
        self._host.thumbs.prioritise(e for e in episodes if not e.image)

    def _play_next(self) -> None:
        if self._next is not None:
            self._host.play(self._next.episode, self._next.action != "resume")


def _existing(path: str | None) -> str | None:
    """*path* if the file is still there (the metadata folder may have been cleared)."""
    return path if path and os.path.isfile(path) else None


def _plot_label() -> QLabel:
    label = QLabel()
    label.setObjectName("plot")
    label.setWordWrap(True)
    label.setMaximumWidth(760)
    label.setContentsMargins(theme.SIDE_MARGIN, 12, theme.SIDE_MARGIN, 12)
    label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    label.hide()
    return label


class MovieDetailPage(SmoothScrollArea):
    """Detail view of one movie: banner with the Play/Resume button, rating, runtime and plot."""

    def __init__(self, host) -> None:
        super().__init__()
        self._host = host
        self._media: Media | None = None

        content = QWidget()
        self.banner = ShowBanner(host.images)
        self.banner.playRequested.connect(self._play)
        self.banner.backRequested.connect(host.go_back)
        self._plot = _plot_label()
        self._facts = QLabel()
        self._facts.setObjectName("hint")
        self._facts.setContentsMargins(theme.SIDE_MARGIN, 0, theme.SIDE_MARGIN, 0)
        self.explore = QPushButton("Scene Explorer")
        self.explore.setObjectName("outline")
        self.explore.setCursor(Qt.CursorShape.PointingHandCursor)
        self.explore.clicked.connect(lambda: self._media is not None and host.explore_scenes(self._media.id))
        actions = QHBoxLayout()
        actions.setContentsMargins(theme.SIDE_MARGIN, 12, theme.SIDE_MARGIN, 0)
        actions.addWidget(self.explore)
        self.cinematic = QPushButton("Cinematic DNA…")
        self.cinematic.setObjectName("outline")
        self.cinematic.clicked.connect(lambda: self._media is not None and host.show_cinematic_dna(self._media.id))
        actions.addWidget(self.cinematic)
        self.preview = QPushButton("Preview…")
        self.preview.setObjectName("outline")
        self.preview.clicked.connect(lambda: self._media is not None and host.preview_title(self._media.id))
        actions.addWidget(self.preview)
        actions.addStretch(1)

        layout = QVBoxLayout(content)
        layout.setContentsMargins(0, 0, 0, 56)
        layout.setSpacing(0)
        layout.addWidget(self.banner)
        layout.addWidget(self._plot)
        layout.addWidget(self._facts)
        layout.addLayout(actions)
        layout.addStretch(1)
        self.setWidget(content)
        backdrop.install(self)

    @property
    def media_id(self) -> int | None:
        return self._media.id if self._media else None

    def open(self, media_id: int) -> bool:
        if not self._load(media_id):
            return False
        self.verticalScrollBar().setValue(0)
        return True

    def reload(self) -> bool:
        """Refresh after playback or a rescan. False if the movie no longer exists."""
        return self._media is not None and self._load(self._media.id)

    def _load(self, media_id: int) -> bool:
        media = self._host.library.media(media_id)
        if media is None:
            self._media = None
            return False
        self._media = media
        details = self._host.library.media_details(media_id)
        title = media.title
        meta = ["Movie"]
        if media.year:
            meta.append(str(media.year))
        if media.total_duration:
            meta.append(format_duration(media.total_duration))
        meta += _rating_part(details.rating if details else None)
        if media.in_progress:
            line, label = f"{format_duration(media.remaining)} left", "Resume"
        else:
            line, label = ("Watched", "Watch Again") if media.is_finished else ("", "Play")
        image = (
            _existing(details.backdrop_path if details else None)
            or _existing(media.image)
            or _existing(details.image_path if details else None)
        )
        self.banner.set_content(title, "  ·  ".join(meta), line, label, True, image)
        plot = details.plot if details and details.plot else ""
        self._plot.setText(plot)
        self._plot.setVisible(bool(plot))
        facts = []
        if details and details.air_date:
            facts.append(f"Released {details.air_date}")
        self._facts.setText("  ·  ".join(facts))
        self._facts.setVisible(bool(facts))
        self.explore.setVisible(self._host.somnium.enabled)
        self.cinematic.setVisible(self._host.somnium.enabled)
        self.preview.setVisible(self._host.somnium.previews_enabled)
        if not media.image:
            self._host.thumbs.prioritise([media])
        return True

    def on_thumbnail(self, media_id: int, path: str) -> None:
        if path and self._media is not None and media_id == self._media.id and not self._media.image:
            self._media.thumb_path = path
            self.banner.set_image(path)

    def _play(self) -> None:
        if self._media is not None:
            self._host.play(self._media, not self._media.in_progress)
