"""Keep Chrysa's Windows shortcuts showing the current icon.

On Windows the Start menu shortcut starts Chrysa directly (pythonw), not through run.sh, so an update that brings a
new icon would never reach the shortcut. At start-up Chrysa gives an existing shortcut that is older than
``assets/chrysa.ico`` the new icon. Linux needs nothing here: run.sh is the launcher there and installs the icon.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from .config import APP_NAME
from .updater import APP_ROOT

ICON = APP_ROOT / "assets" / "chrysa.ico"


def windows_shortcuts() -> list[Path]:
    """The Start menu and desktop shortcuts run.sh may have made."""
    found = []
    appdata = os.environ.get("APPDATA")
    if appdata:
        found.append(Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / f"{APP_NAME}.lnk")
    found.append(Path.home() / "Desktop" / f"{APP_NAME}.lnk")
    return found


def stale(shortcut: Path, icon: Path | None = None) -> bool:
    icon = icon or ICON
    try:
        return shortcut.is_file() and icon.is_file() and shortcut.stat().st_mtime < icon.stat().st_mtime
    except OSError:
        return False


def refresh_command(shortcut: Path, icon: Path | None = None) -> list[str]:
    icon = icon or ICON

    def quote(path: Path) -> str:
        return str(path).replace("'", "''")  # PowerShell single-quoted string

    script = (f"$s = (New-Object -ComObject WScript.Shell).CreateShortcut('{quote(shortcut)}'); "
              f"$s.IconLocation = '{quote(icon)},0'; $s.Save()")
    return ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script]


def refresh_icons(run=subprocess.run) -> int:
    """Give stale Windows shortcuts the current icon. Returns how many were updated; never raises."""
    if sys.platform != "win32":
        return 0
    updated = 0
    for shortcut in windows_shortcuts():
        if not stale(shortcut):
            continue
        try:
            run(refresh_command(shortcut), capture_output=True, timeout=30,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            updated += 1
        except (OSError, subprocess.SubprocessError):
            pass
    return updated
