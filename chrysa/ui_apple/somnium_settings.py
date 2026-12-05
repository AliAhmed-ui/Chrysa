"""Settings ▸ Somnium: everything technical about Somnium lives here, not on its destination."""

from __future__ import annotations

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtWidgets import (
    QComboBox,
    QDialog,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ..models import plural
from ..somnium import MODE_LABELS, MODES, native
from ..somnium.store import STATES
from .toggle import ToggleSwitch

MODE_HELP = {
    "automatic": "Works quietly while you use the computer and a little faster while you are away. Stops while "
                 "you watch, when memory runs low, when the computer is busy or hot, and on battery unless you "
                 "are away and the battery is above half.",
    "idle": "Works only after five minutes without keyboard or mouse input, and only on mains power.",
    "balanced": "Works at a steady, gentle pace whenever the computer is not busy, also on battery above 40 %.",
    "performance": "Works as fast as is sensible whenever Chrysa is not playing, until the battery or memory "
                   "is nearly exhausted.",
    "paused": "Nothing is analysed. What Somnium already knows stays available.",
}

STATE_LABELS = {
    "pending": "Waiting", "scheduled": "Starting", "analyzing": "Analysing", "partial": "Partly analysed",
    "paused": "On hold", "completed": "Done", "failed": "Could not be read", "stale": "To analyse again",
}


def _size(n: int) -> str:
    for unit in ("bytes", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "bytes" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"


class SomniumSettingsDialog(QDialog):
    def __init__(self, service, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._service = service
        self.setWindowTitle("Somnium Settings")
        self.setModal(True)
        self.resize(720, 640)

        title = QLabel("Somnium")
        title.setObjectName("dialogTitle")
        intro = QLabel("Somnium studies the videos in your library on this computer: frames, and over time much "
                       "more. Nothing is uploaded, and turning it off never affects Chrysa or Veil.")
        intro.setObjectName("hint")
        intro.setWordWrap(True)

        self.enabled = ToggleSwitch()
        self.enabled.setChecked(service.enabled)
        self.enabled.toggled.connect(self._toggle_enabled)
        self.mode = QComboBox()
        for key in MODES:
            self.mode.addItem(MODE_LABELS[key], key)
        self.mode.setCurrentIndex(MODES.index(service.mode))
        self.mode.currentIndexChanged.connect(self._mode_changed)
        self.mode_help = QLabel()
        self.mode_help.setObjectName("hint")
        self.mode_help.setWordWrap(True)
        self.spoilers = ToggleSwitch()
        self.spoilers.setChecked(service.spoiler_protection)
        self.spoilers.toggled.connect(service.set_spoiler_protection)

        grid = QGridLayout()
        grid.setHorizontalSpacing(18)
        grid.setVerticalSpacing(12)
        grid.addWidget(self._label("Somnium"), 0, 0)
        grid.addWidget(self.enabled, 0, 1, Qt.AlignmentFlag.AlignLeft)
        grid.addWidget(self._label("Background analysis"), 1, 0)
        grid.addWidget(self.mode, 1, 1, Qt.AlignmentFlag.AlignLeft)
        grid.addWidget(self.mode_help, 2, 1)
        grid.addWidget(self._label("Spoiler protection"), 3, 0)
        spoiler_row = QHBoxLayout()
        spoiler_row.addWidget(self.spoilers)
        spoiler_hint = QLabel("Show frames only from early on, or from before where you stopped, until you finish a title.")
        spoiler_hint.setObjectName("hint")
        spoiler_hint.setWordWrap(True)
        spoiler_row.addWidget(spoiler_hint, 1)
        grid.addLayout(spoiler_row, 3, 1)
        grid.setColumnStretch(1, 1)

        self.status = QLabel()
        self.status.setWordWrap(True)
        self.queue = QListWidget()
        self.queue.setMinimumHeight(170)
        self.queue.itemSelectionChanged.connect(self._update_buttons)
        self.again = QPushButton("Analyse Again")
        self.again.clicked.connect(self._reanalyse_selected)
        everything = QPushButton("Analyse Everything Again")
        everything.clicked.connect(self._reanalyse_all)
        queue_buttons = QHBoxLayout()
        queue_buttons.addWidget(self.again)
        queue_buttons.addWidget(everything)
        queue_buttons.addStretch(1)

        self.storage = QLabel()
        self.storage.setObjectName("hint")
        clear = QPushButton("Clear Somnium Cache…")
        clear.clicked.connect(self._clear_cache)
        storage_row = QHBoxLayout()
        storage_row.addWidget(self.storage, 1)
        storage_row.addWidget(clear)

        self.engine = QLabel()
        self.engine.setObjectName("hint")
        self.engine.setWordWrap(True)
        self.engine.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.build = QPushButton("Build Analysis Engine")
        self.build.clicked.connect(self._build)
        engine_row = QHBoxLayout()
        engine_row.addWidget(self.engine, 1)
        engine_row.addWidget(self.build, 0, Qt.AlignmentFlag.AlignTop)

        done = QPushButton("Done")
        done.setObjectName("primary")
        done.setDefault(True)
        done.clicked.connect(self.accept)
        bottom = QHBoxLayout()
        bottom.addStretch(1)
        bottom.addWidget(done)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 22, 24, 20)
        layout.setSpacing(10)
        layout.addWidget(title)
        layout.addWidget(intro)
        layout.addSpacing(8)
        layout.addLayout(grid)
        layout.addSpacing(10)
        layout.addWidget(self._group("Analysis Queue"))
        layout.addWidget(self.status)
        layout.addWidget(self.queue, 1)
        layout.addLayout(queue_buttons)
        layout.addSpacing(8)
        layout.addWidget(self._group("Storage"))
        layout.addLayout(storage_row)
        layout.addSpacing(8)
        layout.addWidget(self._group("Analysis Engine"))
        layout.addLayout(engine_row)
        layout.addSpacing(6)
        layout.addLayout(bottom)

        service.statusChanged.connect(self._on_status)
        service.buildFinished.connect(self._on_built)
        self._timer = QTimer(self)
        self._timer.setInterval(2000)
        self._timer.timeout.connect(self.refresh)
        self._timer.start()
        self._mode_changed()
        self.refresh()

    @staticmethod
    def _label(text: str) -> QLabel:
        label = QLabel(text)
        label.setStyleSheet("font-weight: 600;")
        return label

    @staticmethod
    def _group(text: str) -> QLabel:
        label = QLabel(text)
        label.setObjectName("rowTitle")
        return label

    def _toggle_enabled(self, on: bool) -> None:
        self._service.set_enabled(on)
        self.refresh()

    def _mode_changed(self, *_args) -> None:
        key = self.mode.currentData()
        self.mode_help.setText(MODE_HELP.get(key, ""))
        if key != self._service.mode:
            self._service.set_mode(key)

    def _on_status(self, status) -> None:
        if self.isVisible():  # live: the status line; the queue list follows on the 2 s timer
            self._show_status(status)

    def _on_built(self, _ok: bool, _message: str) -> None:
        if self.isVisible():
            self.refresh()

    def _show_status(self, status) -> None:
        counts = status.counts or {}
        parts = [f"{counts.get(state, 0)} {STATE_LABELS[state].lower()}" for state in STATES if counts.get(state)]
        line = {"working": f"Analysing {status.current_title or ''}", "holding": status.reason, "idle": "Up to date"
                if counts.get("total") and counts.get("completed", 0) + counts.get("failed", 0) >= counts.get("total", 0)
                else "Waiting", "off": "Somnium is off", "unavailable": status.reason}.get(status.state, status.reason)
        self.status.setText(f"<b>{line}</b>" + (f" — {', '.join(parts)}" if parts else ""))

    def refresh(self) -> None:
        service = self._service
        status = service.status()
        self._show_status(status)

        selected = self._selected()
        scrolled = self.queue.verticalScrollBar().value()
        self.queue.clear()
        for item in (service.store.items(limit=400) if service.store is not None else []):
            text = f"{item.title}    ·    {STATE_LABELS.get(item.state, item.state)}"
            if item.state == "failed" and item.error:
                text += f" — {item.error.splitlines()[0][:120]}"
            row = QListWidgetItem(text)
            row.setData(Qt.ItemDataRole.UserRole, item.media_id)
            self.queue.addItem(row)
            if item.media_id == selected:
                row.setSelected(True)
        self.queue.verticalScrollBar().setValue(scrolled)
        self._update_buttons()

        used = status.cache_bytes or (service.store.cache_bytes() if service.store is not None else 0)
        budget = service.engine.budget if service.engine is not None else 0
        self.storage.setText(f"Frames use {_size(used)}" + (f" of the {_size(budget)} budget." if budget else ".")
                             + " These can always be made again; clearing them only means analysing again.")

        path = native.worker_path()
        worker = status.worker or {}
        if path is None:
            can, why = native.can_build()
            text = "Not installed. " + ("Chrysa can build it from the source it came with (CMake and a C++ "
                                        "compiler, no download)." if can else why)
        else:
            text = f"Installed: {path}"
            if worker:
                text += f"\nRunning: somnium-worker {worker.get('version')} (pid {worker.get('pid')})"
                text += ", HDR tone mapping available" if worker.get("tonemap") else ""
            else:
                text += "\nNot running right now (it starts only when there is something to analyse)."
        if service.store is not None:
            text += f"\nDatabase: {service.store.path}"
        self.engine.setText(text)
        self.build.setVisible(path is None or native.needs_build())
        self.build.setEnabled(not service.building and native.can_build()[0])
        self.build.setText("Building…" if service.building else "Build Analysis Engine")

    def _selected(self) -> int | None:
        items = self.queue.selectedItems()
        return items[0].data(Qt.ItemDataRole.UserRole) if items else None

    def _update_buttons(self) -> None:
        self.again.setEnabled(self._selected() is not None)

    def _reanalyse_selected(self) -> None:
        media_id = self._selected()
        if media_id is not None:
            self._service.reanalyse(media_id)
            QTimer.singleShot(300, self.refresh)

    def _reanalyse_all(self) -> None:
        answer = QMessageBox.question(self, "Analyse everything again?",
                                      "Somnium will study every title again from the start, in the background.")
        if answer == QMessageBox.StandardButton.Yes:
            self._service.reanalyse(None)
            QTimer.singleShot(300, self.refresh)

    def _clear_cache(self) -> None:
        answer = QMessageBox.question(
            self, "Clear Somnium's cache?",
            "All frames and analysis results are deleted and the library is analysed again over time. "
            "Your library, watch history and settings are not affected.",
        )
        if answer == QMessageBox.StandardButton.Yes:
            self._service.clear_cache()
            QTimer.singleShot(500, self.refresh)

    def _build(self) -> None:
        if self._service.build_worker():
            self.refresh()

    def done(self, result: int) -> None:
        self._timer.stop()
        for signal, slot in ((self._service.statusChanged, self._on_status), (self._service.buildFinished, self._on_built)):
            try:
                signal.disconnect(slot)
            except TypeError:
                pass
        super().done(result)
