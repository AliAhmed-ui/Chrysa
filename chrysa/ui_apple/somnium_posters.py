"""Somnium ▸ Posters: choose a title (or a scene), generate a small gallery of artwork, preview and save it."""

from __future__ import annotations

import threading
from dataclasses import dataclass
from pathlib import Path

from PyQt6.QtCore import QRectF, QSize, Qt, QThread, pyqtSignal
from PyQt6.QtGui import QColor, QImage, QKeySequence, QPainter, QPen, QPixmap, QShortcut
from PyQt6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ..models import Media, format_clock, plural
from ..somnium import poster_art as pa
from ..somnium import poster_studio as ps
from . import icons, theme
from .pages import SeasonBox
from .signature import Rule, heading
from .toggle import SegmentedControl, ToggleSwitch
from .widgets import SmoothScrollArea


# ---------------------------------------------------------------------------------------------------------------
# background work
# ---------------------------------------------------------------------------------------------------------------


@dataclass(slots=True)
class Artwork:
    """One gallery result: the pick and its designed layouts."""

    pick: ps.Pick
    layout: pa.Layout          # the designed layout (kind "none" when the frame is best without type)
    forced: pa.Layout          # the safest typography for a text-free design, if any


class PosterJob(QThread):
    progressed = pyqtSignal(str, float)
    finishedJob = pyqtSignal(object, object, str)    # outcome, list[Artwork], error

    def __init__(self, request: ps.Request, hints: ps.Hints, credits: pa.Credits, playing, previous=None,
                 parent=None) -> None:
        super().__init__(parent)
        self.request, self.hints, self.credits = request, hints, credits
        self.previous = previous
        self.cancel = threading.Event()
        self._playing = playing

    def budget(self) -> int:
        # Leave the decoder and the disk to the film while Chrysa is playing.
        return 1 if self._playing() else 3

    def run(self) -> None:
        try:
            outcome = ps.generate(self.request, self.hints, self.cancel, self.progressed.emit, self.budget,
                                  self.previous)
            artworks = [design(pick, self.credits, self.request.fmt) for pick in outcome.picks]
            self.finishedJob.emit(outcome, artworks, "")
        except ps.Cancelled:
            self.finishedJob.emit(None, [], "cancelled")
        except Exception as error:  # report, never crash Chrysa
            self.finishedJob.emit(None, [], str(error) or error.__class__.__name__)


def design(pick: ps.Pick, credits: pa.Credits, fmt: str) -> Artwork:
    layout = pa.design(pick.image, pick, credits, fmt)
    forced = layout if layout.has_type else pa.design(pick.image, pick, credits, fmt, force=True)
    return Artwork(pick, layout, forced)


class ExportJob(QThread):
    finishedExport = pyqtSignal(bool, str)

    def __init__(self, source: ps.Source, artwork: Artwork, layout: pa.Layout | None, size, path: str,
                 parent=None) -> None:
        super().__init__(parent)
        self.args = (source, artwork.pick, layout, size, path)

    def run(self) -> None:
        try:
            ok = pa.export(*self.args)
        except Exception:
            ok = False
        self.finishedExport.emit(ok, self.args[4])


def credits_for(media: Media, library, with_year: bool) -> pa.Credits:
    if media.is_episode:
        show = library.show(media.show_id) if media.show_id is not None else None
        year = (show.year if show else None) or media.year
        secondary = "  ·  ".join(p for p in (media.episode_code, media.title) if p)
        return pa.Credits(media.show_title or (show.title if show else media.title), year if with_year else None,
                          secondary)
    return pa.Credits(media.title, media.year if with_year else None)


# ---------------------------------------------------------------------------------------------------------------
# gallery
# ---------------------------------------------------------------------------------------------------------------


class _Tile(QWidget):
    activated = pyqtSignal(int)

    def __init__(self, index: int, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.index = index
        self.image = QImage()
        self.caption = ""
        self.aspect = 2 / 3
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)

    def set_image(self, image: QImage, caption: str, aspect: float, width: int) -> None:
        self.image, self.caption, self.aspect = image, caption, aspect
        self.setAccessibleName(caption)
        self.setFixedSize(width, int(width / aspect) + 30)
        self.update()

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.activated.emit(self.index)

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.activated.emit(self.index)
        else:
            super().keyPressEvent(event)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        art = QRectF(0, 0, self.width(), self.width() / self.aspect)
        if not self.image.isNull():
            painter.drawImage(art, self.image)
        if self.underMouse() or self.hasFocus():
            painter.setPen(QPen(QColor(theme.SILVER), 1.5))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(art.adjusted(0.75, 0.75, -0.75, -0.75))
        painter.setPen(QColor(theme.SILVER_DIM))
        painter.setFont(theme.ui_font(theme.TYPE["footnote"][0]))
        painter.drawText(QRectF(0, art.bottom() + 8, self.width(), 20),
                         Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, self.caption)
        painter.end()


class PosterGallery(QWidget):
    """Results at their own aspect, laid out in as many columns as fit."""

    activated = pyqtSignal(int)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.grid = QGridLayout(self)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setHorizontalSpacing(20)
        self.grid.setVerticalSpacing(22)
        self.tiles: list[_Tile] = []
        self._items: list[tuple[QImage, str]] = []
        self._aspect = 2 / 3

    def set_items(self, items: list[tuple[QImage, str]], aspect: float) -> None:
        self._items, self._aspect = items, aspect
        while len(self.tiles) < len(items):
            tile = _Tile(len(self.tiles), self)
            tile.activated.connect(self.activated)
            self.tiles.append(tile)
        for tile in self.tiles[len(items):]:
            tile.hide()
        self._relayout()

    def _relayout(self) -> None:
        width = max(320, self.width())
        columns = 3 if self._aspect < 1 else 2
        if self._aspect < 1 and width > 1250:
            columns = min(6, max(3, len(self._items)))
        elif self._aspect >= 1 and width > 1100:
            columns = 3
        tile_width = int((width - (columns - 1) * 20) / columns)
        if self._aspect < 1:
            tile_width = min(tile_width, 360)
        for index, ((image, caption), tile) in enumerate(zip(self._items, self.tiles)):
            tile.set_image(image, caption, self._aspect, tile_width)
            self.grid.addWidget(tile, index // columns, index % columns, Qt.AlignmentFlag.AlignLeft)
            tile.show()
        for column in range(7):
            self.grid.setColumnStretch(column, 0)
        self.grid.setColumnStretch(columns, 1)
        rows = (len(self._items) + columns - 1) // columns
        tile_height = int(tile_width / self._aspect) + 30
        self.setFixedHeight(rows * tile_height + max(0, rows - 1) * self.grid.verticalSpacing())

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if event.oldSize().width() != event.size().width() and self._items:
            self._relayout()


# ---------------------------------------------------------------------------------------------------------------
# full-size preview
# ---------------------------------------------------------------------------------------------------------------


class _Canvas(QWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.image = QImage()
        self.setMinimumSize(320, 320)

    def set_image(self, image: QImage) -> None:
        self.image = image
        self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(theme.GRAPHITE))
        if not self.image.isNull():
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            size = self.image.size().scaled(self.size(), Qt.AspectRatioMode.KeepAspectRatio)
            # Never enlarge beyond the native crop: a preview should not pretend to have more detail.
            if size.width() > self.image.width():
                size = self.image.size()
            x, y = (self.width() - size.width()) / 2, (self.height() - size.height()) / 2
            painter.drawImage(QRectF(x, y, size.width(), size.height()), self.image)
        painter.end()


class PosterPreview(QDialog):
    def __init__(self, view: PosterView, index: int) -> None:
        super().__init__(view)
        self.view = view
        self.index = index
        self.setProperty("atelier", True)
        self.setWindowTitle("Poster Preview")
        self.resize(1280, 860)
        self._job: ExportJob | None = None

        self.canvas = _Canvas()
        self.caption = QLabel()
        self.caption.setObjectName("smMeta")
        self.typography = ToggleSwitch()
        self.typography.setAccessibleName("Typography")
        self.typography.setChecked(view.typography)
        self.typography.toggled.connect(self._refresh)
        type_label = QLabel("Typography")
        self.size = SeasonBox(icon_colour=theme.SILVER)
        self.size.setAccessibleName("Export size")
        self.kind = SeasonBox(icon_colour=theme.SILVER)
        self.kind.setAccessibleName("File format")
        self.kind.addItem("PNG", "png")
        self.kind.addItem("JPEG", "jpg")
        self.kind.setFixedWidth(96)
        self.size.setMinimumWidth(240)
        self.size.setMaximumWidth(340)
        self.save = QPushButton("Save…")
        self.save.setObjectName("primary")
        self.save.setMinimumHeight(36)
        self.save.clicked.connect(self._save)
        play = QPushButton("Play from Here")
        play.setObjectName("smQuiet")
        play.clicked.connect(self._play)
        self.previous = QToolButton()
        self.previous.setIcon(icons.icon("chevron-left", theme.SILVER))
        self.previous.setAccessibleName("Previous artwork")
        self.previous.clicked.connect(lambda: self._step(-1))
        self.next = QToolButton()
        self.next.setIcon(icons.icon("chevron-right", theme.SILVER))
        self.next.setAccessibleName("Next artwork")
        self.next.clicked.connect(lambda: self._step(1))
        self.status = QLabel()
        self.status.setObjectName("smMeta")

        bar = QHBoxLayout()
        bar.setSpacing(12)
        bar.addWidget(self.previous)
        bar.addWidget(self.next)
        bar.addWidget(self.caption, 1)
        bar.addWidget(type_label)
        bar.addWidget(self.typography)
        bar.addSpacing(12)
        bar.addWidget(self.size)
        bar.addWidget(self.kind)
        bar.addWidget(play)
        bar.addWidget(self.save)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 18)
        layout.setSpacing(14)
        layout.addWidget(self.canvas, 1)
        layout.addLayout(bar)
        layout.addWidget(self.status)
        for key, step in ((Qt.Key.Key_Left, -1), (Qt.Key.Key_Right, 1)):
            QShortcut(QKeySequence(key), self).activated.connect(lambda s=step: self._step(s))
        QShortcut(QKeySequence("T"), self).activated.connect(self.typography.toggle)
        from .somnium_page import _style

        self.setStyleSheet(_style().replace("#somniumPage", "QDialog") + f"""
QDialog QPushButton#primary {{ background: {theme.ACCENT}; color: {theme.ON_ACCENT}; border: none;
    border-radius: {theme.RADIUS_S}px; padding: 7px 20px; font-weight: 600; }}
QDialog QPushButton#primary:hover {{ background: {theme.ACCENT_HOVER}; }}
QDialog QPushButton#primary:disabled {{ background: {theme.rgba(theme.TEXT, 0.10)}; color: {theme.TEXT_MUTED}; }}
""")
        self._load()

    @property
    def artwork(self) -> Artwork:
        return self.view.artworks[self.index]

    def _load(self) -> None:
        artwork = self.artwork
        source = self.view.outcome.source
        self.size.clear()
        sizes = ps.export_sizes(self.view.fmt, artwork.pick.crop)
        default = 0
        for n, (width, height, note) in enumerate(sizes):
            self.size.addItem(f"{width} × {height}  ·  {note}", (width, height))
            target = (1920, 1080) if self.view.fmt == ps.WALLPAPER else (1000, 1500)
            if (width, height) == target:
                default = n
        self.size.setCurrentIndex(default)
        self.previous.setEnabled(self.index > 0)
        self.next.setEnabled(self.index < len(self.view.artworks) - 1)
        _, _, w, h = artwork.pick.crop
        self.status.setText(f"Decoded from the original video ({source.width} × {source.height}). "
                            f"This crop uses {w} × {h} source pixels; larger sizes are resampled.")
        self._refresh()

    def _layout(self) -> pa.Layout | None:
        if not self.typography.isChecked():
            return None
        artwork = self.artwork
        return artwork.layout if artwork.layout.has_type else artwork.forced

    def _refresh(self) -> None:
        artwork = self.artwork
        layout = self._layout()
        self.canvas.set_image(pa.compose(artwork.pick.image, layout))
        note = artwork.layout.note
        if self.typography.isChecked() and not artwork.layout.has_type:
            note = (f"{note}; a restrained title is shown anyway" if artwork.forced.has_type
                    else "No clear space for type in this frame")
        elif not self.typography.isChecked():
            note = "Without typography"
        self.caption.setText(f"{format_clock(artwork.pick.time)}  ·  {note}")

    def _step(self, delta: int) -> None:
        index = self.index + delta
        if 0 <= index < len(self.view.artworks):
            self.index = index
            self._load()

    def _play(self) -> None:
        self.accept()
        self.view.host.play_at(self.view.media_id, self.artwork.pick.time)

    def _save(self) -> None:
        if self._job is not None:
            return
        extension = self.kind.currentData()
        size = self.size.currentData()
        media = self.view.host.library.media(self.view.media_id)
        title = ps.clean_title(credits_for(media, self.view.host.library, False).title) if media else "Somnium"
        label = "poster" if self.view.fmt == ps.POSTER else "wallpaper"
        name = f"{title} - {label} {format_clock(self.artwork.pick.time).replace(':', '.')}.{extension}"
        name = "".join(c for c in name if c not in '/\\?%*|"<>')
        start = str(Path(self.view.last_folder or Path.home() / "Pictures") / name)
        filters = "PNG image (*.png)" if extension == "png" else "JPEG image (*.jpg *.jpeg)"
        path, _ = QFileDialog.getSaveFileName(self, "Save Artwork", start, filters)
        if not path:
            return
        if not path.lower().endswith((".png", ".jpg", ".jpeg")):
            path += f".{extension}"
        self.view.last_folder = str(Path(path).parent)
        self.save.setEnabled(False)
        self.status.setText(f"Decoding {size[0]} × {size[1]} from the original video…")
        self._job = ExportJob(self.view.outcome.source, self.artwork, self._layout(), size, path, self)
        self._job.finishedExport.connect(self._saved)
        self._job.start()

    def _saved(self, ok: bool, path: str) -> None:
        self._job = None
        self.save.setEnabled(True)
        if ok:
            self.status.setText(f"Saved {Path(path).name} in {Path(path).parent}")
        else:
            self.status.setText("The artwork could not be saved.")
            QMessageBox.warning(self, "Could Not Save Artwork",
                                "The frame could not be decoded or the file could not be written.")

    def reject(self) -> None:
        if self._job is not None:
            self._job.wait()
        super().reject()


# ---------------------------------------------------------------------------------------------------------------
# the view
# ---------------------------------------------------------------------------------------------------------------


class PosterView(SmoothScrollArea):
    """Somnium ▸ Posters."""

    def __init__(self, host, page) -> None:
        super().__init__(page)
        self.host, self._page = host, page
        self.media_id: int | None = None
        self.scene: tuple[float, float] | None = None
        self.outcome: ps.Outcome | None = None
        self.artworks: list[Artwork] = []
        self.typography = True
        self.last_folder: str | None = None
        self._job: PosterJob | None = None
        self._depth = 0
        self.viewport().setAutoFillBackground(False)

        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(theme.SIDE_MARGIN + 16, 18, theme.SIDE_MARGIN + 16, 64)
        layout.setSpacing(14)
        self.back = QToolButton()
        self.back.setObjectName("smBack")
        self.back.setText("Back")
        self.back.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.back.setIcon(icons.icon("chevron-left", "#ffffff"))
        self.back.setIconSize(QSize(14, 14))
        self.back.setToolTip("Back (Esc)")
        self.back.clicked.connect(page.back)
        layout.addWidget(self.back, 0, Qt.AlignmentFlag.AlignLeft)
        kicker = QLabel("POSTER STUDIO")
        kicker.setObjectName("smKicker")
        layout.addWidget(kicker)
        layout.addWidget(heading("Posters", "smTitle"))
        intro = QLabel("Somnium looks through a title for frames that hold up on their own, frames them for the "
                       "format, and designs the type around each one. Everything happens on this computer.")
        intro.setObjectName("smBody")
        intro.setWordWrap(True)
        intro.setMaximumWidth(720)
        layout.addWidget(intro)

        controls = QHBoxLayout()
        controls.setSpacing(12)
        self.title_box = SeasonBox(icon_colour=theme.SILVER)
        self.title_box.setAccessibleName("Movie or show")
        self.title_box.setMinimumWidth(260)
        self.title_box.activated.connect(self._title_chosen)
        self.episode_box = SeasonBox(icon_colour=theme.SILVER)
        self.episode_box.setAccessibleName("Episode")
        self.episode_box.setMinimumWidth(240)
        self.episode_box.activated.connect(self._episode_chosen)
        self.format = SegmentedControl("Poster", "Desktop Wallpaper")
        self.format.setAccessibleName("Format")
        self.format.toggled.connect(self._format_changed)
        self.generate_button = QPushButton("Generate Posters")
        self.generate_button.setObjectName("primary")
        self.generate_button.setMinimumHeight(36)
        self.generate_button.clicked.connect(lambda: self.generate())
        controls.addWidget(self.title_box)
        controls.addWidget(self.episode_box)
        controls.addWidget(self.format)
        controls.addWidget(self.generate_button)
        controls.addStretch(1)
        layout.addLayout(controls)

        scene_row = QHBoxLayout()
        scene_row.setSpacing(8)
        self.scene_label = QLabel()
        self.scene_label.setObjectName("smMeta")
        self.whole = QPushButton("Use the Whole Title")
        self.whole.setObjectName("smLink")
        self.whole.clicked.connect(self._clear_scene)
        scene_row.addWidget(self.scene_label)
        scene_row.addWidget(self.whole)
        scene_row.addStretch(1)
        options = QHBoxLayout()
        options.setSpacing(10)
        type_label = QLabel("Typography")
        self.type_switch = ToggleSwitch()
        self.type_switch.setAccessibleName("Typography")
        self.type_switch.setChecked(True)
        self.type_switch.toggled.connect(self._typography_changed)
        self.year = QCheckBox("Year")
        self.year.setChecked(True)
        self.year.toggled.connect(self._redesign)
        options.addWidget(type_label)
        options.addWidget(self.type_switch)
        options.addSpacing(8)
        options.addWidget(self.year)
        scene_row.addLayout(options)
        layout.addLayout(scene_row)
        layout.addWidget(Rule())

        self.status = QLabel()
        self.status.setObjectName("smBody")
        self.status.setWordWrap(True)
        from .somnium_page import _ProgressLine

        self.progress = _ProgressLine()
        self.cancel_button = QPushButton("Cancel")
        self.cancel_button.setObjectName("smQuiet")
        self.cancel_button.clicked.connect(self.cancel)
        progress_row = QHBoxLayout()
        progress_row.setSpacing(14)
        progress_row.addWidget(self.progress, 0, Qt.AlignmentFlag.AlignVCenter)
        progress_row.addWidget(self.cancel_button)
        progress_row.addStretch(1)
        layout.addWidget(self.status)
        layout.addLayout(progress_row)

        self.gallery = PosterGallery()
        self.gallery.activated.connect(self.open_preview)
        layout.addWidget(self.gallery)

        actions = QHBoxLayout()
        actions.setSpacing(12)
        self.another = QPushButton("Generate Another Selection")
        self.another.setObjectName("smQuiet")
        self.another.clicked.connect(lambda: self.generate(another=True))
        self.scan_more = QPushButton("Scan More of the Title")
        self.scan_more.setObjectName("smQuiet")
        self.scan_more.clicked.connect(lambda: self.generate(depth=self._depth + 1))
        self.choose_scene = QPushButton("Choose a Scene…")
        self.choose_scene.setObjectName("smQuiet")
        self.choose_scene.clicked.connect(lambda: self.media_id is not None and page.open_scenes(self.media_id))
        for button in (self.another, self.scan_more, self.choose_scene):
            actions.addWidget(button)
        actions.addStretch(1)
        layout.addLayout(actions)
        layout.addStretch(1)
        self.setWidget(content)
        self._set_busy(False)
        self._show_actions(False)

    # ---- choosing what to work from
    def _fill_titles(self) -> None:
        library = self.host.library
        self.title_box.clear()
        for movie in sorted(library.movies(), key=lambda m: m.title.lower()):
            self.title_box.addItem("  ·  ".join(p for p in (ps.clean_title(movie.title), str(movie.year or "")) if p),
                                   ("movie", movie.id))
        for show in sorted(library.shows(), key=lambda s: s.title.lower()):
            self.title_box.addItem(f"{show.title}  ·  Series", ("show", show.id))

    def open(self, media_id: int | None = None, scene: tuple[float, float] | None = None) -> None:
        self._fill_titles()
        media = self.host.library.media(media_id) if media_id is not None else None
        if media is None and self.media_id is not None:
            media = self.host.library.media(self.media_id)
        if media is None:
            data = self.title_box.itemData(0)
            if data:
                media = self._first_media(data)
        if media is not None:
            self._select(media)
        changed = media is None or media.id != self.media_id or scene != self.scene
        self.media_id = media.id if media else None
        self.scene = scene
        self._update_scene_label()
        if changed:
            self._clear_results()
            if scene is not None:
                self.generate()  # from Scene Explorer: the viewer has already chosen; start at once
        self.verticalScrollBar().setValue(0)

    def _first_media(self, data) -> Media | None:
        kind, ident = data
        if kind == "movie":
            return self.host.library.media(ident)
        episodes = self.host.library.episodes(ident)
        return episodes[0] if episodes else None

    def _select(self, media: Media) -> None:
        key = ("show", media.show_id) if media.is_episode else ("movie", media.id)
        index = next((i for i in range(self.title_box.count()) if self.title_box.itemData(i) == key), -1)
        if index < 0 and not media.is_episode:  # an "other" video: offer it under its own name
            self.title_box.addItem(media.title, key)
            index = self.title_box.count() - 1
        self.title_box.setCurrentIndex(max(0, index))
        self._fill_episodes(media)

    def _fill_episodes(self, media: Media | None) -> None:
        self.episode_box.clear()
        show = media.show_id if media is not None and media.is_episode else None
        self.episode_box.setVisible(show is not None)
        if show is None:
            return
        for episode in self.host.library.episodes(show):
            self.episode_box.addItem("  ·  ".join(p for p in (episode.episode_code, episode.title) if p), episode.id)
        index = self.episode_box.findData(media.id)
        self.episode_box.setCurrentIndex(max(0, index))

    def _title_chosen(self) -> None:
        media = self._first_media(self.title_box.currentData())
        self._fill_episodes(media)
        self._set_media(media)

    def _episode_chosen(self) -> None:
        self._set_media(self.host.library.media(self.episode_box.currentData()))

    def _set_media(self, media: Media | None) -> None:
        new = media.id if media else None
        if new != self.media_id:
            self.cancel()
            self.media_id, self.scene = new, None
            self._update_scene_label()
            self._clear_results()

    def _update_scene_label(self) -> None:
        if self.scene is not None:
            self.scene_label.setText(f"Working from the scene at {format_clock(self.scene[0])} – "
                                     f"{format_clock(self.scene[1])}")
        self.scene_label.setVisible(self.scene is not None)
        self.whole.setVisible(self.scene is not None)

    def _clear_scene(self) -> None:
        self.scene = None
        self._update_scene_label()
        self._clear_results()

    @property
    def fmt(self) -> str:
        return ps.WALLPAPER if self.format.isChecked() else ps.POSTER

    def _format_changed(self) -> None:
        self.cancel()
        self._clear_results()
        self.generate_button.setText("Generate Wallpapers" if self.fmt == ps.WALLPAPER else "Generate Posters")

    # ---- generating
    def generate(self, *, depth: int = 0, another: bool = False) -> None:
        media = self.host.library.media(self.media_id) if self.media_id is not None else None
        if media is None:
            self.status.setText("Choose a movie or an episode first.")
            return
        self.cancel()
        service = self.host.somnium
        limit = None if self.scene is not None else service.visible_until(media)
        request = ps.Request(media.id, media.path, self.fmt, self.scene, limit, depth)
        previous = self.outcome if (another or depth) and self.outcome is not None else None
        self._depth = depth
        credits = credits_for(media, self.host.library, self.year.isChecked())
        self._job = PosterJob(request, service.poster_hints(media.id), credits, lambda: service.playing, previous, self)
        self._job.progressed.connect(self._progressed)
        self._job.finishedJob.connect(self._finished)
        self._set_busy(True)
        self.status.setText("Starting…")
        self.progress.set_value(0.0)
        if not another:
            self.gallery.set_items([], 2 / 3)
            self._show_actions(False)
        self._job.start()

    def cancel(self) -> None:
        if self._job is not None:
            job, self._job = self._job, None
            job.cancel.set()
            job.progressed.disconnect()
            job.finishedJob.disconnect()
            job.finished.connect(job.deleteLater)
            self._set_busy(False)
            self.status.setText("Stopped.")

    def _progressed(self, text: str, share: float) -> None:
        self.status.setText(f"{text}…" if share < 1 else text)
        self.progress.set_value(share)

    def _finished(self, outcome, artworks, error: str) -> None:
        self._job = None
        self._set_busy(False)
        if error:
            self.status.setText("Stopped." if error == "cancelled" else f"Posters could not be made: {error}")
            return
        if outcome.source is None or not outcome.picks:
            self.status.setText(outcome.message or "No frame in this part of the video holds up on its own.")
            self.outcome = outcome if outcome.source is not None else None
            self._show_actions(outcome.source is not None)
            return
        self.outcome, self.artworks = outcome, artworks
        self._show_gallery()
        lines = [f"{plural(len(artworks), 'composition')} chosen from {plural(outcome.examined, 'frame')} examined."]
        rejected = sorted(outcome.rejected.items(), key=lambda kv: -kv[1])[:3]
        if rejected:
            lines[0] += " Set aside: " + ", ".join(f"{n} {reason}" for reason, n in rejected) + "."
        media = self.host.library.media(self.media_id)
        if self.scene is None and media is not None and self.host.somnium.visible_until(media) is not None:
            lines.append("Frames come from the part you have watched (spoiler protection).")
        if outcome.message:
            lines.append(outcome.message)
        self.status.setText("\n".join(lines))
        self._show_actions(True)

    def _set_busy(self, busy: bool) -> None:
        self.progress.setVisible(busy)
        self.cancel_button.setVisible(busy)
        self.generate_button.setEnabled(not busy)

    def _show_actions(self, shown: bool) -> None:
        scarce = bool(self.outcome and self.outcome.scarce)
        self.another.setVisible(shown and bool(self.artworks))
        self.scan_more.setVisible(shown)
        self.scan_more.setText("Scan This Scene More Closely" if self.scene else "Scan More of the Title")
        self.choose_scene.setVisible(shown and (scarce or not self.artworks) and self.scene is None)

    def _clear_results(self) -> None:
        self.outcome, self.artworks = None, []
        self.gallery.set_items([], 2 / 3)
        self.status.setText("Choose a title and a format, then generate.")
        self._show_actions(False)

    # ---- presenting
    def _show_gallery(self) -> None:
        items = []
        for artwork in self.artworks:
            layout = artwork.layout if self.typography and artwork.layout.has_type else None
            image = pa.compose(artwork.pick.image, layout)
            note = artwork.layout.note if self.typography else "Without typography"
            items.append((image, f"{format_clock(artwork.pick.time)}  ·  {note}"))
        aspect = ps.ASPECTS[self.fmt] if not self.artworks else (
            self.artworks[0].pick.crop[2] / self.artworks[0].pick.crop[3])
        self.gallery.set_items(items, aspect)

    def _typography_changed(self, on: bool) -> None:
        self.typography = on
        if self.artworks:
            self._show_gallery()

    def _redesign(self) -> None:
        media = self.host.library.media(self.media_id) if self.media_id is not None else None
        if media is None or not self.artworks:
            return
        credits = credits_for(media, self.host.library, self.year.isChecked())
        self.artworks = [design(artwork.pick, credits, self.fmt) for artwork in self.artworks]
        self._show_gallery()

    def open_preview(self, index: int) -> None:
        if 0 <= index < len(self.artworks):
            PosterPreview(self, index).exec()

    def hideEvent(self, event) -> None:
        super().hideEvent(event)

    def shutdown(self) -> None:
        if self._job is not None:
            job = self._job
            self.cancel()
            job.wait(5000)
