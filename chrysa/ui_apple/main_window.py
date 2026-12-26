"""The main window: editorial navigation, browsing pages and the player, wired together."""

from __future__ import annotations

import os
import time
from pathlib import Path

from PyQt6.QtCore import (
    QByteArray, QEvent, QEasingCurve, QPoint, QProcess, QRect, QSize, Qt, QTimer, QUrl, QVariantAnimation, pyqtSignal,
)
from PyQt6.QtGui import QAction, QDesktopServices, QKeySequence, QPainter, QPixmap, QShortcut
from PyQt6.QtWidgets import (
    QApplication,
    QDialog,
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from .. import __version__, posters
from ..config import APP_NAME, default_media_dir
from ..library import Library
from ..models import Media, ScanSummary, Show, format_clock
from ..updater import (
    APP_ROOT, AUTO_SETTING, AVAILABLE, BLOCKED, CURRENT, DISABLE_ENV, FAILED, LAST_CHECK_SETTING, REPO_URL, RESTARTED_ENV,
    UPDATED, UpdateResult, restart_command,
)
from . import icons, notify, theme
from .analytics import AnalyticsDashboardWidget
from .cinema_details import CinemaDetails, PersonalCurator
from .cinema_preview import CinemaPreview
from .dialogs import FoldersDialog
from ..downloads import DEFAULT_DIR as DEFAULT_DOWNLOAD_DIR
from .download_view import DownloadPage
from .favourite_moments import FavouriteMoments, SaveMoment
from .images import ImageLoader
from .pages import HomePage, MovieDetailPage, SearchPage, ShowPage
from .player import PlayerPage
from .services import (
    DetailsWorker, IntroService, PosterService, ScanWorker, SubtitleWorker, ThumbnailService, UpdateWorker,
    YtdlpUpdateWorker,
)
from .somnium_page import SomniumPage
from .somnium_service import SomniumService
from .somnium_settings import SomniumSettingsDialog
from .toggle import ModeSwitch
from .widgets import BrandLabel, CardModel, MediaCard


def _removable_media_root() -> str | None:
    """Where this system mounts SD cards and USB sticks, so the folder picker opens there."""
    user = os.environ.get("USER") or os.path.basename(os.path.expanduser("~"))
    for root in (f"/run/media/{user}", f"/media/{user}", "/media"):
        if os.path.isdir(root):
            return root
    return None


class ElidedLabel(QLabel):
    """A label that shortens its text to whatever width it is given."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

    def setText(self, text: str) -> None:
        super().setText(text)
        self.setToolTip(text)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setPen(self.palette().color(self.foregroundRole()))
        area = self.contentsRect()
        text = self.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideRight, area.width())
        painter.drawText(area, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, text)
        painter.end()


class Crossfade(QWidget):
    """A still of the destination being left, fading out over the one arriving.

    One grab when the destination changes, then only opacity: nothing is laid out or re-rendered while it
    runs, and a new switch simply replaces the still (so rapid switching never queues animations)."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.hide()
        self._still: QPixmap | None = None
        self._opacity = 0.0
        self._animation = QVariantAnimation(self)
        self._animation.setStartValue(1.0)
        self._animation.setEndValue(0.0)
        self._animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._animation.valueChanged.connect(self._step)
        self._animation.finished.connect(self._done)

    def start(self, still: QPixmap, area) -> None:
        if theme.reduced_motion() or still.isNull():
            return
        self._animation.stop()
        self._still = still
        self.setGeometry(area)
        self._opacity = 1.0
        self.raise_()
        self.show()
        self._animation.setDuration(theme.ms("slow"))
        self._animation.start()

    @property
    def running(self) -> bool:
        return self.isVisible()

    def _step(self, value) -> None:
        self._opacity = float(value)
        self.update()

    def _done(self) -> None:
        self.hide()
        self._still = None

    def paintEvent(self, _event) -> None:
        if self._still is None:
            return
        painter = QPainter(self)
        painter.setOpacity(self._opacity)
        painter.drawPixmap(0, 0, self._still)
        painter.end()


class ActivityLog(QPlainTextEdit):
    """A compact read-only mini-terminal for background work (subtitle search, scans)."""

    MAX_LINES = 500

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("activityLog")
        self.setReadOnly(True)
        self.setMinimumHeight(44)  # shrinks in a short window instead of covering the buttons below
        self.setMaximumHeight(140)
        self.setMaximumBlockCount(self.MAX_LINES)
        self.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setPlaceholderText("Activity log")

    def log(self, level: str, message: str) -> None:
        self.appendPlainText(f"{time.strftime('%H:%M:%S')} [{level}] {message}")
        bar = self.verticalScrollBar()
        bar.setValue(bar.maximum())


class Header(QWidget):
    """Shared navigation with contextual search and activity."""

    searchRequested = pyqtSignal()
    searchChanged = pyqtSignal(str)
    menuRequested = pyqtSignal(QPoint)
    libraryToolsRequested = pyqtSignal(QPoint)

    def __init__(self, mode_switch: ModeSwitch) -> None:
        super().__init__()
        self.setObjectName("modeBar")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)

        self.search = QLineEdit()
        self.search.setObjectName("searchBox")
        self.search.setAccessibleName("Search your library")
        self.search.setPlaceholderText("Search your library")
        self.search.setClearButtonEnabled(True)
        self.search.addAction(icons.icon("search", theme.TEXT_MUTED), QLineEdit.ActionPosition.LeadingPosition)
        self.search.setMinimumHeight(38)
        self.search.setMaximumWidth(620)
        self._debounce = QTimer(self, singleShot=True, interval=160)
        self._debounce.timeout.connect(lambda: self.searchChanged.emit(self.search.text()))
        self.search.textChanged.connect(lambda _text: self._debounce.start())

        self.library_tools_button = QToolButton()
        self.library_tools_button.setText("Library tools")
        self.library_tools_button.setObjectName("textTool")
        self.library_tools_button.setFixedHeight(38)
        self.library_tools_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.library_tools_button.clicked.connect(lambda: self.libraryToolsRequested.emit(
            self.library_tools_button.mapToGlobal(self.library_tools_button.rect().bottomRight())))

        self.search_button = self._tool("search", "Search (Ctrl+F)")
        self.search_button.clicked.connect(self.searchRequested)
        self.activity_button = self._tool("clock", "Activity")
        self.activity_button.clicked.connect(self._show_activity)
        self.settings_button = self._tool("settings", "Settings")
        self.settings_button.clicked.connect(lambda: self.menuRequested.emit(
            self.settings_button.mapToGlobal(self.settings_button.rect().bottomRight())))
        tools = QHBoxLayout()
        tools.setSpacing(6)
        for button in (self.library_tools_button, self.search_button, self.activity_button, self.settings_button):
            tools.addWidget(button)

        wordmark = BrandLabel("Chrysa")
        bar = QGridLayout()
        bar.setColumnStretch(0, 1)
        bar.setColumnStretch(2, 1)
        bar.setColumnMinimumWidth(0, 142)
        bar.setColumnMinimumWidth(2, 142)
        bar.addWidget(wordmark, 0, 0, Qt.AlignmentFlag.AlignLeft)
        bar.addWidget(mode_switch, 0, 1, Qt.AlignmentFlag.AlignCenter)
        bar.addLayout(tools, 0, 2, Qt.AlignmentFlag.AlignRight)

        self.search_tray = QWidget()
        tray = QHBoxLayout(self.search_tray)
        tray.setContentsMargins(0, 5, 0, 4)
        tray.addStretch(1)
        tray.addWidget(self.search, 3)
        self.close_search_button = self._tool("close", "Close library search")
        self.close_search_button.clicked.connect(self.close_search)
        tray.addWidget(self.close_search_button)
        tray.addStretch(1)
        self.search_tray.hide()

        self.status = ElidedLabel()
        self.status.setObjectName("statusLabel")
        self.status.hide()
        self.activity = ActivityLog()
        self.activity.setMaximumHeight(260)
        self.activity.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.activity_drawer = QDialog(self, Qt.WindowType.Popup)
        self.activity_drawer.setObjectName("activityDrawer")
        self.activity_drawer.setAccessibleName("Activity")
        self.activity_drawer.resize(460, 282)
        panel = QVBoxLayout(self.activity_drawer)
        panel.setContentsMargins(18, 12, 18, 16)
        title = QLabel("Activity")
        title.setObjectName("sectionTitle")
        panel.addWidget(title)
        panel.addWidget(self.activity, 1)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(theme.EDITORIAL_GUTTER, 12, theme.EDITORIAL_GUTTER, 11)
        layout.setSpacing(4)
        layout.addLayout(bar)
        layout.addWidget(self.search_tray)
        layout.addWidget(self.status, 0, Qt.AlignmentFlag.AlignRight)

    @staticmethod
    def _tool(icon_name: str, name: str) -> QToolButton:
        button = QToolButton()
        button.setIcon(icons.icon(icon_name, theme.TEXT_SOFT))
        button.setIconSize(QSize(19, 19))
        button.setFixedSize(40, 38)
        button.setAccessibleName(name)
        button.setToolTip(name)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        return button

    def set_status(self, text: str) -> None:
        self.status.setText(text)
        self.status.setVisible(bool(text))

    def _show_activity(self) -> None:
        if self.activity_drawer.isVisible():
            self.activity_drawer.close()
            return
        end = self.activity_button.mapToGlobal(self.activity_button.rect().bottomRight())
        self.activity_drawer.move(end - QPoint(self.activity_drawer.width(), -8))
        self.activity_drawer.show()

    def open_search(self) -> None:
        self.search_tray.show()
        self.search.setFocus()
        self.search.selectAll()

    def close_search(self) -> None:
        self.search.clear()
        self.search_tray.hide()
        self.search_button.setFocus()


DOWNLOAD_DIR_SETTING = "download.dir"


class MainWindow(QMainWindow):
    def __init__(self, library: Library) -> None:
        super().__init__()
        self.library = library
        self.images = ImageLoader(self)
        self.thumbs = ThumbnailService(library, self)
        self.intros = IntroService(library, self)
        self.somnium = SomniumService(library, self)
        self.posters = PosterService(library, self)
        self._poster_waiting: list[str] = []  # admitted downloads the next scan will bring into the Library
        self._poster_scanning: list[str] = []  # ... and those the running scan is bringing in
        self._scan: ScanWorker | None = None
        self._subtitle_fetch: SubtitleWorker | None = None
        self._details_fetch: DetailsWorker | None = None
        self._update_check: UpdateWorker | None = None
        self._ytdlp_update: YtdlpUpdateWorker | None = None
        self._pending_offer: UpdateResult | None = None
        self._update_manual = False
        self._closing = False
        self._scan_was_manual = False
        self._rescan_queued = False
        self._return_to: QWidget | None = None
        self._before_search: QWidget | None = None
        self._play_origin: QWidget | None = None  # the destination playback was started from

        self.setWindowTitle(APP_NAME)
        self.setMinimumSize(960, 640)
        self.mode_switch = ModeSwitch()
        self.top_bar = Header(self.mode_switch)
        self.home = HomePage(self)
        self.search_page = SearchPage(self)
        self.show_page = ShowPage(self)
        self.movie_page = MovieDetailPage(self)
        self.pages = QStackedWidget()
        for page in (self.home, self.search_page, self.show_page, self.movie_page):
            self.pages.addWidget(page)

        self.browser = QWidget()
        self.browser.setObjectName("browser")
        row = QHBoxLayout(self.browser)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        row.addWidget(self.pages, 1)

        self.player = PlayerPage(library, images=self.images, timeline=self.somnium.timeline_for,
                                 generated_subtitle=self.somnium.generated_subtitle, chapters=self.somnium.chapters,
                                 audio_gain=self.somnium.audio_gain, skip_ranges=self.somnium.skip_ranges)
        self.player.closed.connect(self._player_closed)
        self.player.saveMomentRequested.connect(self.save_favourite_moment)
        self.player.viewingFinished.connect(self.somnium.record_viewing)
        self.intros.introFound.connect(self.player.refresh_intro)
        self.intros.logLine.connect(self.top_bar.activity.log)
        self.root = QStackedWidget()
        self.root.addWidget(self.browser)
        self.root.addWidget(self.player)
        self.download_page = DownloadPage(state_file=library.paths.data_dir / "downloads.json", db=library.db,
                                         settings=library)
        saved_dir = self.library.setting(DOWNLOAD_DIR_SETTING)
        if saved_dir:
            self.download_page.set_download_dir(saved_dir)
        self.download_page.changeFolderRequested.connect(self.change_download_dir)
        self.download_page.mediaAdmitted.connect(self._media_admitted)
        self.download_page.releaseStarted.connect(self._download_started)
        self.posters.logLine.connect(self.top_bar.activity.log)
        self.posters.postersAttached.connect(lambda _count: self.reload())
        self.root.addWidget(self.download_page)
        self.somnium_page = SomniumPage(self)
        self.root.addWidget(self.somnium_page)
        self.destinations = {"somnium": self.somnium_page, "veil": self.download_page, "chrysa": self.browser}
        central = QWidget()
        column = QVBoxLayout(central)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)
        column.addWidget(self.top_bar)
        column.addWidget(self.root, 1)
        self.setCentralWidget(central)
        self._crossfade = Crossfade(central)

        self.mode_switch.destinationChanged.connect(self.show_destination)
        self.somnium.logLine.connect(self.top_bar.activity.log)
        self.top_bar.searchRequested.connect(self._focus_search)
        self.top_bar.searchChanged.connect(self._search)
        self.top_bar.menuRequested.connect(self._show_more_menu)
        self.top_bar.libraryToolsRequested.connect(self._show_library_tools_menu)
        self.thumbs.backdropReady.connect(self.show_page.on_backdrop)
        self.thumbs.thumbnailReady.connect(self.movie_page.on_thumbnail)

        self._status_timer = QTimer(self)
        self._status_timer.setSingleShot(True)
        self._status_timer.timeout.connect(lambda: self.top_bar.set_status(""))
        self._install_shortcuts()
        self._restore_geometry()
        # Every launch, a few seconds after start-up so the window is already usable: Chrysa (asks before
        # installing) and Veil's yt-dlp (updated silently, then announced).
        self._update_timer = QTimer(self)
        self._update_timer.setSingleShot(True)
        self._update_timer.timeout.connect(self._launch_checks)
        if not os.environ.get(DISABLE_ENV) and self.library.flag(AUTO_SETTING, True):
            self._update_timer.start(5000)

        self.reload()
        self.show_tab("home")
        # Somnium starts after the window is up and never on the way to it; it may take its time.
        QTimer.singleShot(1500, self.somnium.start)
        # Nothing is scanned at start-up, but episodes already in the library may still wait for their intro:
        # an analysis cut short by closing Chrysa, or results dropped because the detection improved.
        QTimer.singleShot(1500, self.intros.queue_missing)

    # ---------------------------------------------------------- navigation

    def _install_shortcuts(self) -> None:
        self._library_shortcuts: list[QShortcut] = []
        for sequence, handler in (
            ("F5", lambda: self.rescan(manual=True)),
            ("Ctrl+R", lambda: self.rescan(manual=True)),
            ("Escape", self._escape),
            ("Alt+Left", self.go_back),
            ("F11", lambda: self.showNormal() if self.isFullScreen() else self.showFullScreen()),
            ("Ctrl+Q", self.close),
            ("Ctrl+D", lambda: self.set_library_mode(False)),
        ):
            shortcut = QShortcut(QKeySequence(sequence), self)
            shortcut.activated.connect(handler)
            self._library_shortcuts.append(shortcut)
        self._veil_shortcut = QShortcut(QKeySequence("Ctrl+D"), self)
        self._veil_shortcut.activated.connect(lambda: self.set_library_mode(True))
        self._header_search_shortcut = QShortcut(QKeySequence("Ctrl+F"), self)
        self._header_search_shortcut.activated.connect(self._focus_search)

        slash = QShortcut(QKeySequence("/"), self.browser)
        slash.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        slash.activated.connect(self._focus_search)
        self.top_bar.search.installEventFilter(self)
        self.root.currentChanged.connect(self._sync_header)
        self._sync_header(self.root.currentIndex())
        for number, key in enumerate(ModeSwitch.keys(), start=1):
            shortcut = QShortcut(QKeySequence(f"Ctrl+{number}"), self)
            shortcut.activated.connect(lambda key=key: self.root.currentWidget() is not self.player
                                       and self.show_destination(key))

    def destination(self) -> str:
        """The destination showing (or the one playback returns to): somnium | veil | chrysa."""
        current = self.root.currentWidget()
        if current is self.player:
            current = self._play_origin or self.browser
        return next((key for key, page in self.destinations.items() if page is current), "chrysa")

    def show_destination(self, key: str) -> None:
        """SOMNIUM, Veil or Chrysa. Pages are kept, never rebuilt: scroll positions, searches, the open
        detail page and running downloads are exactly as they were left."""
        self.mode_switch.set_destination(key)
        target = self.destinations[key]
        current = self.root.currentWidget()
        if current is not target:
            if current is not self.player and current.isVisible() and not theme.reduced_motion():
                self._crossfade.start(current.grab(), self.root.geometry())
            self.root.setCurrentWidget(target)
        if key == "veil":
            self.ask_download_dir_if_needed()
            self.download_page.focus_search()

    def set_library_mode(self, library: bool) -> None:
        """Chrysa (True) or Veil (False): the two destinations that existed as Library and Browse."""
        self.show_destination("chrysa" if library else "veil")

    def ask_download_dir_if_needed(self) -> None:
        """First time in Browse: ask where downloads should go (cancelling keeps ~/Downloads)."""
        if self.library.setting(DOWNLOAD_DIR_SETTING):
            return
        if not self._pick_download_dir(str(DEFAULT_DOWNLOAD_DIR)):
            self._store_download_dir(DEFAULT_DOWNLOAD_DIR)

    def _media_admitted(self, paths: list) -> None:
        """A Browse download passed validation and now sits in the download folder: show it in the Library."""
        roots = [Path(folder.path) for folder in self.library.folders()]
        if any(Path(p).resolve().is_relative_to(root.resolve()) for p in paths for root in roots):
            self._poster_waiting.extend(paths)
            self.rescan()
        elif paths:
            self._set_status(f"Verified and saved to {Path(paths[0]).parent}; add that folder to the library to "
                             "see it here.", 10000)

    def _download_started(self, release) -> None:
        """A Veil download started or resumed: fetch its show's or movie's poster unless it is already here."""
        wanted = posters.subject(release)
        if wanted is not None and not self._closing:
            self.posters.prefetch(*wanted)

    def change_download_dir(self) -> None:
        self._pick_download_dir(str(self.download_page.client.directory))

    def _pick_download_dir(self, start: str) -> bool:
        chosen = QFileDialog.getExistingDirectory(self, "Choose where downloads are saved", start)
        if chosen:
            self._store_download_dir(chosen)
            self._set_status(f"Downloads will be saved to {chosen}", 6000)
        return bool(chosen)

    def _store_download_dir(self, directory) -> None:
        self.library.set_setting(DOWNLOAD_DIR_SETTING, str(directory))
        self.download_page.set_download_dir(directory)

    def _sync_header(self, _index: int) -> None:
        current = self.root.currentWidget()
        for shortcut in self._library_shortcuts:
            shortcut.setEnabled(current is self.browser)
        self._veil_shortcut.setEnabled(current is self.download_page)
        self._header_search_shortcut.setEnabled(current is not self.player)
        self.top_bar.setVisible(current is not self.player)
        self.top_bar.search_tray.setVisible(current is self.browser and bool(self.top_bar.search.text()))
        self.top_bar.library_tools_button.setVisible(current is self.browser)
        self.top_bar.activity_drawer.close()

    def _focus_search(self) -> None:
        destination = self.destination()
        if destination == "veil":
            self.download_page.mode.setChecked(False)
            self.download_page.focus_search()
        elif destination == "somnium":
            self.somnium_page.focus_search()
        else:
            self.top_bar.open_search()

    def eventFilter(self, obj, event) -> bool:
        if obj is self.top_bar.search and event.type() == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Escape:
            self.top_bar.close_search()
            return True
        return super().eventFilter(obj, event)

    def _escape(self) -> None:
        if self.top_bar.search_tray.isVisible():
            self.top_bar.close_search()
        elif self.pages.currentWidget() in self._detail_pages:
            self.go_back()
        elif self.isFullScreen():
            self.showNormal()

    def show_tab(self, key: str) -> None:
        self._before_search = None
        self.pages.setCurrentWidget(self.home)
        if key == "home":
            self.home.verticalScrollBar().setValue(0)
        else:
            self.home.scroll_to_collection(key)
        self.top_bar.search.clear()
        self.top_bar.search_tray.hide()

    @property
    def _detail_pages(self) -> tuple[QWidget, QWidget]:
        return self.show_page, self.movie_page

    def open_show(self, show: Show) -> None:
        self._open_detail(self.show_page, self.show_page.open(show.id))

    def open_details(self, payload) -> None:
        """The Details button of a card: a show (or the show of a Continue Watching episode) or a movie."""
        if isinstance(payload, Show):
            self.open_show(payload)
        elif isinstance(payload, Media):
            show = self.library.show(payload.show_id) if payload.show_id is not None else None
            if show is not None:
                self.open_show(show)
            else:
                self._open_detail(self.movie_page, self.movie_page.open(payload.id))

    def _open_detail(self, page: QWidget, opened: bool) -> None:
        current = self.pages.currentWidget()
        if current not in self._detail_pages:
            self._return_to = current
        if opened:
            self._transition_detail(page)

    def go_back(self) -> None:
        """Leave a detail page for wherever the viewer came from."""
        if self.pages.currentWidget() not in self._detail_pages:
            return
        target = self._return_to or self.home
        if target is self.search_page and not self.top_bar.search.text().strip():
            target = self._before_search or self.home  # the search was cleared meanwhile
        if target in self._detail_pages:
            target = self.home
        if target is self.search_page:
            self.search_page.reload()  # progress may have changed while away
        self._transition_detail(target)

    def _transition_detail(self, target: QWidget) -> None:
        current = self.pages.currentWidget()
        if current is not target and current.isVisible() and not theme.reduced_motion():
            parent = self._crossfade.parentWidget()
            self._crossfade.start(current.grab(), QRect(self.pages.mapTo(parent, QPoint()), self.pages.size()))
        self.pages.setCurrentWidget(target)

    def _search(self, text: str) -> None:
        text = text.strip()
        current = self.pages.currentWidget()
        if text:
            if current is not self.search_page:
                self._before_search = current
            self.search_page.search(text)
            self.pages.setCurrentWidget(self.search_page)
        elif current is self.search_page:
            self.pages.setCurrentWidget(self._before_search or self.home)

    # --------------------------------------------------------------- cards

    def make_card(self, model: CardModel) -> MediaCard:
        """Build a card and connect it to playback, menus and thumbnail updates."""
        card = MediaCard(model, self.images)
        card.activated.connect(self.activate)
        card.menuRequested.connect(self.show_menu)
        card.detailsRequested.connect(self.open_details)
        if model.thumb_media_id is not None and not model.image:
            self.thumbs.thumbnailReady.connect(card.on_thumbnail)
        return card

    def activate(self, payload) -> None:
        if isinstance(payload, Show):
            self.open_show(payload)
        elif isinstance(payload, Media):
            self.play(payload)

    def show_menu(self, payload, position: QPoint) -> None:
        menu = QMenu(self)
        folder = None
        if isinstance(payload, Show):
            menu.addAction("Open").triggered.connect(lambda: self.open_show(payload))
            upcoming = self.library.next_up(payload.id)
            if upcoming is not None:
                menu.addAction(upcoming.label).triggered.connect(
                    lambda: self.play(upcoming.episode, upcoming.action != "resume")
                )
            folder = payload.path
        else:
            media = self.library.media(payload.id) or payload
            if media.in_progress:
                menu.addAction(f"Resume from {format_clock(media.position)}").triggered.connect(lambda: self.play(media))
                menu.addAction("Start Over").triggered.connect(lambda: self.play(media, True))
            else:
                menu.addAction("Play").triggered.connect(lambda: self.play(media, True))
            if media.is_episode and media.show_id is not None:
                show = self.library.show(media.show_id)
                if show is not None:
                    menu.addAction("Go to Show").triggered.connect(lambda: self.open_show(show))
            menu.addSeparator()
            if not media.is_finished:
                menu.addAction("Mark as Watched").triggered.connect(lambda: self._set_watched(media, True))
            if media.position > 0:
                menu.addAction("Mark as Unwatched").triggered.connect(lambda: self._set_watched(media, False))
            folder = os.path.dirname(media.path)
        if folder and os.path.isdir(folder):
            menu.addSeparator()
            menu.addAction("Open Containing Folder").triggered.connect(
                lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(folder))
            )
        menu.exec(position)

    def _set_watched(self, media: Media, watched: bool) -> None:
        if watched:
            self.library.mark_watched(media.id)
        else:
            self.library.clear_progress(media.id)
        self.reload()

    # ------------------------------------------------------------ playback

    def play(self, media: Media, from_start: bool = False, start_at: float | None = None) -> None:
        fresh = self.library.media(media.id) or media  # the saved position may have moved on
        if not os.path.isfile(fresh.path):
            self.player.play(fresh, from_start)  # explains that the file is unavailable
            return
        origin = self.root.currentWidget()
        if origin is not self.player:
            self._play_origin = origin
        self._crossfade.hide()  # the video surface is a native window: nothing may fade over it
        self.root.setCurrentWidget(self.player)
        if self.player.play(fresh, from_start, start_at):
            self.thumbs.pause()  # keep ffmpeg from competing with playback
            self.somnium.set_playing(True)
        else:
            self.root.setCurrentWidget(self._play_origin or self.browser)

    def play_at(self, media_id: int, seconds: float) -> None:
        """Play a Library item from a moment (Somnium's frames); the existing player, the existing resume."""
        media = self.library.media(media_id)
        if media is None:
            self._set_status("That title is no longer in your library.", 6000)
            return
        self.play(media, start_at=max(0.0, seconds))

    def open_in_chrysa(self, media_id: int) -> None:
        """Show a Library item's own page in Chrysa (Somnium never duplicates it)."""
        media = self.library.media(media_id)
        if media is None:
            return
        self.show_destination("chrysa")
        self.open_details(media)

    def explore_scenes(self, media_id: int) -> None:
        if self.somnium.enabled:
            self.show_destination("somnium")
            self.somnium_page.open_scenes(media_id, from_library=True)

    def show_cinematic_dna(self, media_id: int) -> None:
        media = self.library.media(media_id)
        if media is not None and self.somnium.enabled:
            CinemaDetails(self, media).exec()

    def preview_title(self, media_id: int) -> None:
        media = self.library.media(media_id)
        if media is not None and self.somnium.previews_enabled:
            args = self.somnium.preview_args(media)
            if args is None or not args[2]:
                QMessageBox.information(self, "Local Preview", "Somnium has not indexed suitable moments yet.")
            else:
                CinemaPreview(self, media, args).exec()

    def save_favourite_moment(self, media_id: int, when: float) -> None:
        media = self.library.media(media_id)
        if self.somnium.store is not None and media is not None:
            SaveMoment(self, media, when).exec()

    def show_favourite_moments(self) -> None:
        if self.somnium.store is not None:
            FavouriteMoments(self).exec()

    def show_somnium_settings(self) -> None:
        SomniumSettingsDialog(self.somnium, self).exec()

    def _player_closed(self) -> None:
        origin, self._play_origin = self._play_origin, None
        self.root.setCurrentWidget(origin if origin in self.destinations.values() else self.browser)
        self.thumbs.resume()
        self.somnium.set_playing(False)
        self.reload(after_playback=True)

    # ------------------------------------------------------------- library

    def reload(self, after_playback: bool = False) -> None:
        """Re-read the library into every page."""
        self.home.reload()
        if self.pages.currentWidget() is self.search_page:
            self.search_page.reload()
        if self.show_page.show_id is not None and not self.show_page.reload(follow_next=after_playback):
            if self.pages.currentWidget() is self.show_page:  # the show was removed from disk
                self.pages.setCurrentWidget(self.home)
        if self.movie_page.media_id is not None and not self.movie_page.reload():
            if self.pages.currentWidget() is self.movie_page:  # the movie was removed from disk
                self.pages.setCurrentWidget(self.home)

    def rescan(self, manual: bool = False) -> None:
        if self._closing:
            return
        if self._scan is not None:
            self._rescan_queued = True  # whatever asked may have arrived after this scan passed its folder
            return
        self._scan = ScanWorker(self.library, retry_failed=manual, parent=self)
        self._poster_scanning, self._poster_waiting = self._poster_waiting, []
        self._scan_was_manual = manual
        self._scan.progress.connect(self._set_status)
        self._scan.finishedScan.connect(self._scan_finished)
        self._scan.failed.connect(lambda message: self._scan_finished(None, message))
        self._scan.finished.connect(self._scan_thread_done)
        self.top_bar.activity.log("INFO", "Scanning library...")
        self._scan.start()
        self.home.refresh_empty_state()

    @property
    def is_scanning(self) -> bool:
        return self._scan is not None

    def _set_status(self, text: str, linger_ms: int = 0) -> None:
        self._status_timer.stop()
        self.top_bar.set_status(text)
        if linger_ms:
            self._status_timer.start(linger_ms)

    def _scan_finished(self, summary: ScanSummary | None, error: str = "") -> None:
        if summary is None:
            self._set_status(f"Scan failed: {error}", 12000)
            self.top_bar.activity.log("WARN", f"Scan failed: {error}")
            return
        if summary.cancelled:
            return
        self.top_bar.activity.log(
            "DONE", f"Scan complete: {summary.added} new, {summary.removed} removed, {summary.moved} moved."
        )
        if summary.changed:
            self.reload()
        if self._poster_scanning:
            self.posters.attach(self._poster_scanning)
            self._poster_scanning = []
        queued = self.thumbs.queue_missing()
        self.intros.queue_missing()
        self.somnium.sync()  # new arrivals (a scan, a Veil download) join Somnium's queue
        changes = []
        if summary.added:
            changes.append(f"{summary.added} new")
        if summary.removed:
            changes.append(f"{summary.removed} removed")
        if summary.moved:
            changes.append(f"{summary.moved} moved")
        text = ", ".join(changes) if changes else "Library up to date"
        if queued:
            text += f"  ·  creating {queued} thumbnails"
        if summary.missing_roots:
            text += f"  ·  {len(summary.missing_roots)} folder(s) unavailable"
        quiet = not (self._scan_was_manual or summary.changed or queued or summary.missing_roots)
        self._set_status("" if quiet else text, 9000)  # the start-up check says nothing if all is as it was

    def _scan_thread_done(self) -> None:
        worker, self._scan = self._scan, None
        if worker is not None:
            worker.deleteLater()
        self.home.refresh_empty_state()
        if self._rescan_queued:
            self._rescan_queued = False
            self.rescan(manual=True)

    def fetch_subtitles(self) -> None:
        """Search online for the English subtitles the library is missing (background thread)."""
        if self._closing or self._subtitle_fetch is not None:
            return
        worker = self._subtitle_fetch = SubtitleWorker(self.library, parent=self)
        worker.logLine.connect(self.top_bar.activity.log)
        worker.finished.connect(self._subtitle_fetch_done)
        worker.start()

    def _subtitle_fetch_done(self) -> None:
        worker, self._subtitle_fetch = self._subtitle_fetch, None
        if worker is not None:
            worker.deleteLater()

    def fetch_details(self) -> None:
        """Download plots and artwork for titles that lack them (background thread; needs internet)."""
        if self._closing or self._details_fetch is not None:
            return
        worker = self._details_fetch = DetailsWorker(self.library, parent=self)
        worker.logLine.connect(self.top_bar.activity.log)
        worker.finishedFetch.connect(self._details_fetched)
        worker.finished.connect(self._details_fetch_done)
        self._set_status("Fetching details…")
        worker.start()

    def _details_fetched(self, summary) -> None:
        if summary is None:
            self._set_status("Fetching details failed. See Activity for the reason.", 12000)
            return
        if summary.offline:
            self._set_status("No internet connection. Details were not fetched.", 9000)
        elif summary.cancelled:
            self._set_status("")
        else:
            self._set_status(
                f"Details saved: {summary.shows} shows, {summary.episodes} episodes, {summary.movies} movies"
                if summary.fetched else "Every title already has its details", 9000,
            )
        if summary.fetched:
            for page in self._detail_pages:
                page.reload()

    def _details_fetch_done(self) -> None:
        worker, self._details_fetch = self._details_fetch, None
        if worker is not None:
            worker.deleteLater()

    def ask_log_location_if_needed(self) -> None:
        """First launch after installing: ask where the watch log should live."""
        current = self.library.watch_log_dir()
        if current is not None:
            if not os.path.isdir(current):  # e.g. the SD card is not in this machine
                message = f"Watch log folder not available: {current}. Progress is kept here until it returns."
                self.top_bar.activity.log("WARN", message)
                self._set_status(message, 12000)
            return
        default = str(self.library.paths.data_dir)
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle("Where should Chrysa keep your watch log?")
        box.setText("<b>Where should Chrysa keep your watch log?</b>")
        box.setInformativeText(
            "The log records which movie you stopped in and which episode of which season you "
            "left off at, for Continue Watching.\n\n"
            "Pick a folder both systems can read (for example a shared data partition) and "
            "Chrysa will keep your progress in sync between them automatically.\n\n"
            f"If you skip this, the log is kept in {default}. You can change it any time with "
            "Change log location."
        )
        choose = box.addButton("Choose Folder…", QMessageBox.ButtonRole.AcceptRole)
        box.addButton("Use Default", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(choose)
        box.exec()
        if box.clickedButton() is choose and self._pick_log_location(_removable_media_root() or default):
            return
        ok, message = self.library.set_watch_log_dir(default)
        self._after_log_change(ok, message)

    def show_analytics(self) -> None:
        if not self.library.flag("analytics_enabled", True):
            self._set_status("Watch Analytics is off. Switch it on to see your stats.", 5000)
            return
        AnalyticsDashboardWidget(self.library, self).exec()

    def change_log_location(self) -> None:
        self._pick_log_location(self.library.watch_log_dir() or str(self.library.paths.data_dir))

    def _pick_log_location(self, start: str) -> bool:
        """Let the user choose the log folder; True if one was chosen and accepted."""
        chosen = QFileDialog.getExistingDirectory(self, "Choose the folder for the Chrysa watch log", start)
        if not chosen:
            return False
        ok, message = self.library.set_watch_log_dir(chosen)
        self._after_log_change(ok, message)
        return ok

    def _after_log_change(self, ok: bool, message: str) -> None:
        if not ok:
            QMessageBox.warning(self, "Watch log", message)
            return
        self.top_bar.activity.log("info", f"Watch log: {message}")
        self._set_status("Watch log location updated", 6000)
        self.reload()  # progress from the log may have changed what is in Continue Watching

    def add_folder(self) -> None:
        """Pick a folder (e.g. on a USB drive), add it to the library and scan it."""
        folders = self.library.folders()
        start = os.path.dirname(folders[-1].path) if folders else str(default_media_dir().parent)
        chosen = QFileDialog.getExistingDirectory(self, "Add a folder to your library", start)
        if not chosen:
            return
        folder, message = self.library.add_folder(chosen)
        if folder is None:
            QMessageBox.information(self, "Add Folders", message)
            return
        self.reload()
        self.rescan(manual=True)

    def manage_folders(self) -> None:
        dialog = FoldersDialog(self.library, self)
        dialog.exec()
        if dialog.changed:
            self.reload()
            self.rescan(manual=True)

    def _library_menu(self, parent: QWidget) -> QMenu:
        menu = QMenu("Library management", parent)
        menu.setToolTipsVisible(True)
        menu.addAction("Add Folders…").triggered.connect(self.add_folder)
        menu.addAction("Manage Folders…").triggered.connect(self.manage_folders)
        rescan = menu.addAction("Rescan Library" if self._scan is None else "Scanning…")
        rescan.setEnabled(self._scan is None)
        rescan.triggered.connect(lambda: self.rescan(manual=True))
        menu.addSeparator()
        for label, worker, callback in (
            ("Fetch Subtitles", self._subtitle_fetch, self.fetch_subtitles),
            ("Fetch Details", self._details_fetch, self.fetch_details),
        ):
            action = menu.addAction(label if worker is None else f"{label} in progress…")
            action.setToolTip("Uses internet access")
            action.setEnabled(worker is None)
            action.triggered.connect(callback)
        return menu

    def _add_analytics_menu(self, menu: QMenu) -> None:
        analytics = menu.addMenu("Watch Analytics")
        analytics.addAction("View Watch Analytics…").triggered.connect(self.show_analytics)
        enabled = analytics.addAction("Enable Watch Analytics")
        enabled.setCheckable(True)
        enabled.setChecked(self.library.flag("analytics_enabled", True))
        enabled.toggled.connect(lambda on: self.library.set_flag("analytics_enabled", on))

    def _settings_menu(self) -> QMenu:
        menu = QMenu(self)
        menu.addMenu(self._library_menu(menu))
        self._add_analytics_menu(menu)
        menu.addSeparator()
        menu.addAction("Watch Log Location…").triggered.connect(self.change_log_location)
        menu.addAction("Check for Updates Now").triggered.connect(lambda: self.check_for_updates(manual=True))
        auto = QAction("Check for Updates at Launch", menu, checkable=True)
        auto.setChecked(self.library.flag(AUTO_SETTING, True))
        auto.setToolTip("Look for a new Chrysa each time it opens (you are asked before it installs), "
                        "and keep Veil's download engine current")
        auto.toggled.connect(lambda on: self.library.set_flag(AUTO_SETTING, on))
        menu.addAction(auto)
        menu.addSeparator()
        hardware = QAction("Hardware Video Decoding", menu, checkable=True)
        hardware.setChecked(self.library.flag("hardware_decoding", True))
        hardware.setToolTip("Turn off if video shows green or garbled frames")
        hardware.toggled.connect(lambda on: self.library.set_flag("hardware_decoding", on))
        menu.addAction(hardware)
        menu.setToolTipsVisible(True)
        menu.addSeparator()
        if self.somnium.store is not None:
            menu.addAction("Favourite Moments…").triggered.connect(self.show_favourite_moments)
        if self.somnium.curator_enabled:
            menu.addAction("Personal Cinema Curator…").triggered.connect(lambda: PersonalCurator(self).exec())
        menu.addAction("Somnium Settings…").triggered.connect(self.show_somnium_settings)
        menu.addSeparator()
        menu.addAction(f"About {APP_NAME}").triggered.connect(self._about)
        return menu

    def _show_library_tools_menu(self, position: QPoint) -> None:
        menu = self._library_menu(self)
        menu.addSeparator()
        self._add_analytics_menu(menu)
        self._display_header_menu(menu, position)

    def _show_more_menu(self, position: QPoint) -> None:
        self._display_header_menu(self._settings_menu(), position)

    @staticmethod
    def _display_header_menu(menu: QMenu, position: QPoint) -> None:
        menu.exec(position - QPoint(menu.sizeHint().width(), 0))
        menu.deleteLater()

    # ------------------------------------------------------------- updates

    def check_for_updates(self, manual: bool = False) -> None:
        """Look for a newer Chrysa on GitHub (background thread). Nothing is installed without asking."""
        if self._closing or self._update_check is not None:
            return
        self._update_manual = manual
        worker = self._update_check = UpdateWorker(apply=False, parent=self)
        worker.finishedCheck.connect(self._update_checked)
        worker.finished.connect(self._update_check_done)
        if manual:
            self._set_status("Checking for updates…")
        worker.start()

    def _update_checked(self, result: UpdateResult) -> None:
        if result.reached_github:
            self.library.set_setting(LAST_CHECK_SETTING, time.time())
        if result.status == AVAILABLE:
            self.top_bar.activity.log("INFO", result.message)
            self._pending_offer = result  # asked once this check's thread is done, so Update can start another
            return
        if result.status in (UPDATED, BLOCKED):
            self.top_bar.activity.log("DONE" if result.status == UPDATED else "WARN", result.message)
            self._set_status(result.message, 20000)
        if not self._update_manual:
            return  # the launch check is silent unless there is something to install
        if result.status == CURRENT:
            self._set_status("Chrysa is up to date", 6000)
        box = QMessageBox.information if result.status in (CURRENT, UPDATED) else QMessageBox.warning
        box(self, "Chrysa updates", f"{result.message}\n\nYou are running version {result.old_version}.")

    def _offer_update(self, result: UpdateResult) -> None:
        """Ask whether to install the update found at launch (or by Check for Updates Now)."""
        label = f"Chrysa {result.new_version}" if result.new_version else "A new version of Chrysa"
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Information)
        box.setWindowTitle("Update Chrysa")
        box.setText(f"<b>{label} is available.</b>")
        if result.installable:
            box.setInformativeText(f"You are running {result.old_version}. Chrysa will install the update and "
                                   "restart. Your library, progress and settings are kept.")
            accept = box.addButton("Update and Restart", QMessageBox.ButtonRole.AcceptRole)
        else:
            box.setInformativeText(result.message)
            accept = box.addButton("Open Download Page", QMessageBox.ButtonRole.AcceptRole)
        box.addButton("Later", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(accept)
        box.exec()
        if box.clickedButton() is not accept:
            return
        if not result.installable:
            QDesktopServices.openUrl(QUrl(REPO_URL))
            return
        self._install_update()

    def _install_update(self) -> None:
        if self._closing or self._update_check is not None:
            return
        self._set_status("Installing the update…")
        worker = self._update_check = UpdateWorker(apply=True, parent=self)
        worker.finishedCheck.connect(self._update_installed)
        worker.finished.connect(self._update_check_done)
        worker.start()

    def _update_installed(self, result: UpdateResult) -> None:
        self.top_bar.activity.log("DONE" if result.status == UPDATED else "WARN", result.message)
        if result.status != UPDATED:
            self._set_status(result.message, 20000)
            QMessageBox.warning(self, "Chrysa updates", result.message)
            return
        self.restart()

    def restart(self) -> None:
        """Start a fresh Chrysa (it waits for this one to let go of the single-instance lock) and quit."""
        command = restart_command()
        os.environ[RESTARTED_ENV] = "1"
        started = QProcess.startDetached(command[0], command[1:], str(APP_ROOT))
        os.environ.pop(RESTARTED_ENV, None)
        if not (started[0] if isinstance(started, tuple) else started):
            QMessageBox.information(self, "Chrysa updates", "The update is installed. Start Chrysa again to use it.")
        self.close()
        QApplication.quit()

    def _update_check_done(self) -> None:
        worker, self._update_check = self._update_check, None
        if worker is not None:
            worker.deleteLater()
        offer, self._pending_offer = self._pending_offer, None
        if offer is not None and not self._closing:
            self._offer_update(offer)

    def update_veil(self) -> None:
        """Bring Veil's yt-dlp up to its newest release in the background, and say so when it changed."""
        if self._closing or self._ytdlp_update is not None:
            return
        worker = self._ytdlp_update = YtdlpUpdateWorker(self)
        worker.finishedUpdate.connect(self._veil_updated)
        worker.finished.connect(self._veil_update_done)
        worker.start()

    def _veil_updated(self, result: UpdateResult) -> None:
        if result.status == UPDATED:
            self.top_bar.activity.log("DONE", result.message)
            self._set_status("Veil is Updated", 9000)
            notify.desktop("Veil is Updated", result.message, self)
        elif result.status in (BLOCKED, FAILED):
            self.top_bar.activity.log("WARN", result.message)

    def _veil_update_done(self) -> None:
        worker, self._ytdlp_update = self._ytdlp_update, None
        if worker is not None:
            worker.deleteLater()

    def _launch_checks(self) -> None:
        self.check_for_updates()
        self.update_veil()

    def _about(self) -> None:
        counts = self.library.counts()
        QMessageBox.about(
            self, f"About {APP_NAME}",
            f"<h3>{APP_NAME} {__version__}</h3>"
            "<p>An offline media center for your own movies and TV shows.</p>"
            f"<p>{counts.get('movie', 0)} movies · {counts.get('show', 0)} shows · "
            f"{counts.get('episode', 0)} episodes · {counts.get('other', 0)} other videos</p>"
            f"<p>Library data: <code>{self.library.paths.data_dir}</code></p>"
            "<p>Built with PyQt6, libVLC, FFmpeg and guessit.</p>",
        )

    # -------------------------------------------------------------- window

    def bring_to_front(self) -> None:
        if self.isMinimized():
            self.showNormal()
        self.show()
        self.raise_()
        self.activateWindow()

    def _restore_geometry(self) -> None:
        saved = self.library.setting("window_geometry")
        if saved and self.restoreGeometry(QByteArray.fromBase64(saved.encode())):
            return
        screen = self.screen().availableGeometry()
        self.resize(min(1360, round(screen.width() * 0.9)), min(860, round(screen.height() * 0.9)))

    def closeEvent(self, event) -> None:
        self._closing = True  # no new background work from here on
        if self.player.is_active:
            self.player.close_player()  # saves the position and leaves fullscreen
        self.player.shutdown()
        self.download_page.shutdown()
        self.posters.shutdown()
        self.somnium_page.poster_view.shutdown()
        self.library.set_setting("window_geometry", bytes(self.saveGeometry().toBase64()).decode())
        if self._scan is not None:
            self._scan.requestInterruption()
            self._scan.wait(5000)
        self._update_timer.stop()
        for worker in (self._update_check, self._ytdlp_update):
            if worker is not None:
                worker.requestInterruption()
                worker.wait(5000)
        if self._details_fetch is not None:
            self._details_fetch.requestInterruption()
            self._details_fetch.wait(5000)
        if self._subtitle_fetch is not None:
            self._subtitle_fetch.requestInterruption()
            self._subtitle_fetch.wait(5000)
        self.thumbs.stop()
        self.intros.stop()
        self.somnium.shutdown()
        self.images.shutdown()
        super().closeEvent(event)
