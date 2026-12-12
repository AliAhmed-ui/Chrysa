"""Desktop notifications in the system's own style, under Chrysa's name and icon."""

from __future__ import annotations

import shutil
import subprocess
import sys

from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QSystemTrayIcon, QWidget

from ..config import APP_NAME
from ..updater import APP_ROOT
from . import theme

ICON = APP_ROOT / "assets" / "chrysa.png"


def desktop(title: str, body: str = "", parent: QWidget | None = None) -> None:
    """Show *title* and *body* as a desktop notification. Silently does nothing where none can be shown."""
    if sys.platform.startswith("linux") and shutil.which("notify-send"):
        try:
            subprocess.Popen(
                ["notify-send", f"--app-name={APP_NAME}", f"--icon={ICON}", title, body],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
            )
            return
        except OSError:
            pass
    if QSystemTrayIcon.isSystemTrayAvailable():  # Windows and macOS: a short-lived tray icon carries the message
        tray = QSystemTrayIcon(theme.app_icon(), parent)
        tray.show()
        tray.showMessage(title, body, theme.app_icon(), 6000)
        QTimer.singleShot(8000, tray.deleteLater)
