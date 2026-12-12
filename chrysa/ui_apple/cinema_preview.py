"""An explicit, silent library preview with a single cancellable player."""

import sys
from threading import Event

from PyQt6.QtCore import QThread, Qt, pyqtSignal
from PyQt6.QtWidgets import QDialog, QLabel, QVBoxLayout, QWidget

from ..somnium import previews
from ..somnium.model_runtime import Cancelled
from . import theme
from .signature import heading


class _PreviewMaker(QThread):
    result = pyqtSignal(str, str)

    def __init__(self, args, parent) -> None:
        super().__init__(parent)
        self._args = args
        self.cancel = Event()

    def run(self) -> None:
        try:
            path = previews.generate(*self._args, self.cancel)
            if not self.cancel.is_set():
                self.result.emit(str(path), "")
        except Cancelled:
            pass
        except Exception as exc:
            self.result.emit("", str(exc))


class CinemaPreview(QDialog):
    def __init__(self, host, media, args) -> None:
        super().__init__(host)
        self._player = self._instance = None
        self.setWindowTitle(f"Preview · {media.full_title}")
        self.resize(720, 470)
        self.setProperty("atelier", True)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 12, 18, 14)
        title = heading(media.full_title, "dialogTitle")
        title.setWordWrap(True)
        layout.addWidget(title)
        self._surface = QWidget()
        self._surface.setAttribute(Qt.WidgetAttribute.WA_NativeWindow)
        self._surface.setStyleSheet(f"background: {theme.SCREEN_BLACK};")
        layout.addWidget(self._surface, 1)
        self._status = QLabel("Preparing a silent preview…")
        self._status.setObjectName("hint")
        self._status.setWordWrap(True)
        self._status.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self._status)
        self._maker = _PreviewMaker(args, self)
        self._maker.result.connect(self._play)
        self._maker.start()

    def _play(self, path: str, error: str) -> None:
        if not self.isVisible():
            return
        if error:
            self._status.setText(error)
            return
        try:
            import vlc

            self._instance = vlc.Instance("--no-audio", "--no-video-title-show", "--no-video-deco")
            self._player = self._instance.media_player_new()
            self._player.set_media(self._instance.media_new_path(path))
            if sys.platform == "win32":
                self._player.set_hwnd(int(self._surface.winId()))
            else:
                self._player.set_xwindow(int(self._surface.winId()))
            self._player.video_set_mouse_input(False)
            self._player.video_set_key_input(False)
            self._surface.setUpdatesEnabled(False)
            if self._player.play() != 0:
                raise RuntimeError("VLC could not play the local preview")
            self._status.setText("Silent preview")
        except Exception as exc:
            self._status.setText(str(exc))
            self._stop_playback()

    def _stop_playback(self) -> None:
        if self._player is not None:
            self._player.stop()
            self._player.release()
            self._player = None
        if self._instance is not None:
            self._instance.release()
            self._instance = None

    def done(self, result: int) -> None:
        self._maker.cancel.set()
        self._maker.wait(1500)
        self._stop_playback()
        super().done(result)
