"""Application entry point: argument handling, Qt bootstrap, single-instance guard."""

from __future__ import annotations

import os
import signal
import sys

from . import cli
from .config import APP_ID, APP_NAME, get_paths


def main(argv: list[str] | None = None) -> int:
    args = cli.build_parser().parse_args(argv)
    if cli.is_headless(args):
        return cli.run(args)
    return run_gui(args)


def run_gui(args) -> int:
    # libVLC draws into an X11 window, so the app must run on X11/XWayland even in
    # a Wayland session; a native Wayland window would leave the video detached.
    if sys.platform.startswith("linux"):
        os.environ.setdefault("QT_QPA_PLATFORM", "xcb")
    # Qt 6.8+ logs a harmless portal-registration warning for non-sandboxed apps.
    rules = os.environ.get("QT_LOGGING_RULES", "")
    os.environ["QT_LOGGING_RULES"] = ";".join(filter(None, [rules, "qt.qpa.services=false"]))

    from PyQt6.QtCore import QLockFile, QTimer
    from PyQt6.QtNetwork import QLocalServer, QLocalSocket
    from PyQt6.QtWidgets import QApplication

    from .library import Library
    from . import design

    theme = design.load("theme")
    MainWindow = design.load("main_window").MainWindow

    # argv[0] becomes the X11 instance name; with the application name it forms
    # WM_CLASS ("chrysa", "Chrysa"), which is how the dock matches chrysa.desktop.
    app = QApplication([APP_ID])
    app.setApplicationName(APP_NAME)
    app.setApplicationDisplayName(APP_NAME)
    app.setDesktopFileName(APP_ID)

    paths = get_paths().ensure()
    _log_to(paths.log_file)

    # One window per user: a second launch just raises the first.
    server_name = f"chrysa-{os.getuid()}"
    lock = QLockFile(str(paths.data_dir / "chrysa.lock"))
    lock.setStaleLockTime(0)  # a lock left by a crashed process is detected by its dead PID
    # A copy started by the updater waits for the old one to quit instead of handing over to it.
    restarted = os.environ.pop("CHRYSA_RESTARTED", "") == "1"
    if not lock.tryLock(30000 if restarted else 100):
        socket = QLocalSocket()
        socket.connectToServer(server_name)
        if socket.waitForConnected(1500):
            socket.write(b"raise\n")
            socket.waitForBytesWritten(1000)
            socket.disconnectFromServer()
            return 0
        # The lock holder is not answering; carry on rather than refuse to start.

    library = Library.open(paths)
    library.ensure_default_folder()
    for folder in args.add_folder:
        library.add_folder(folder)

    # The saved theme (settings key "ui.theme") must be adopted before anything is painted.
    theme.manager.bind_storage(
        load=lambda: library.setting(theme.SETTING_KEY),
        save=lambda key: library.set_setting(theme.SETTING_KEY, key),
    )
    try:
        library.sync_watch_log()  # silently pick up progress made on another system
    except Exception:
        pass
    theme.apply(app)
    app.setWindowIcon(theme.app_icon())
    window = MainWindow(library)

    QLocalServer.removeServer(server_name)
    server = QLocalServer(app)
    server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)

    from .bridge import Bridge, serve_connection
    bridge = Bridge(library, window=window)

    def on_connection() -> None:
        # A second launch writes "raise"; JARVIS writes one JSON request (bridge.py, contract v1).
        connection = server.nextPendingConnection()
        if connection is None:
            window.bring_to_front()
            return
        serve_connection(connection, bridge, window.bring_to_front)

    server.newConnection.connect(on_connection)
    server.listen(server_name)

    # Ctrl+C / SIGTERM close the window properly, so the playback position is saved.
    # Python only runs signal handlers between bytecodes, hence the idle timer.
    for number in (signal.SIGINT, signal.SIGTERM):
        signal.signal(number, lambda *_: QTimer.singleShot(0, window.close))
    heartbeat = QTimer()
    heartbeat.timeout.connect(lambda: None)
    heartbeat.start(300)

    window.show()
    if sys.platform == "win32":  # an update may have brought a new icon; the Start menu shortcut bypasses run.sh
        import threading

        from . import shortcuts
        threading.Thread(target=shortcuts.refresh_icons, name="chrysa-shortcuts", daemon=True).start()
    QTimer.singleShot(0, window.ask_log_location_if_needed)
    code = app.exec()
    server.close()
    lock.unlock()
    return code


def _log_to(path) -> None:
    """Browse's search, source-health, download and validation lines go to a small rotating log
    (``CHRYSA_DEBUG=1`` also prints them, with debug detail, on the terminal)."""
    import logging
    from logging.handlers import RotatingFileHandler

    logger = logging.getLogger("chrysa")
    debug = os.environ.get("CHRYSA_DEBUG") == "1"
    logger.setLevel(logging.DEBUG if debug else logging.INFO)
    try:
        handler = RotatingFileHandler(path, maxBytes=1 << 20, backupCount=2, encoding="utf-8")
    except OSError:
        return
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logger.addHandler(handler)
    if debug:
        logger.addHandler(logging.StreamHandler())


if __name__ == "__main__":
    raise SystemExit(main())
