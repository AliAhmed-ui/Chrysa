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
    QScrollArea,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ..models import plural
from ..somnium import MODE_LABELS, MODES, clip, native, previews, transcription
from ..somnium.playback import DIALOGUE_REPLAY, RESUME_REWIND, seconds_setting
from ..somnium.store import STATES
from .signature import Rule, heading
from .somnium_service import RESOURCE_SETTINGS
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
        self.setProperty("atelier", True)
        self.resize(720, 640)

        title = heading("Analysis settings", "dialogTitle")
        intro = heading("Configure local analysis, playback preferences and model packs.", "hint")
        intro.setWordWrap(True)

        self.enabled = ToggleSwitch()
        self.enabled.setAccessibleName("Enable Somnium")
        self.enabled.setChecked(service.enabled)
        self.enabled.toggled.connect(self._toggle_enabled)
        self.mode = QComboBox()
        self.mode.setAccessibleName("Background analysis mode")
        for key in MODES:
            self.mode.addItem(MODE_LABELS[key], key)
        self.mode.setCurrentIndex(MODES.index(service.mode))
        self.mode.currentIndexChanged.connect(self._mode_changed)
        self.mode_help = QLabel()
        self.mode_help.setObjectName("hint")
        self.mode_help.setWordWrap(True)
        self.spoilers = ToggleSwitch()
        self.spoilers.setAccessibleName("Spoiler protection")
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
        for row, label, key, minimum, default in (
            (4, "Resume rewind", RESUME_REWIND, 0, 0),
            (5, "Dialogue replay", DIALOGUE_REPLAY, 2, 8),
            (6, "Preview duration", previews.DURATION, 6, 12),
        ):
            amount = QSpinBox()
            amount.setAccessibleName(label)
            amount.setRange(minimum, 30)
            amount.setSuffix(" s")
            if minimum == 0:
                amount.setSpecialValueText("Off")
            amount.setValue(seconds_setting(service.library, key, default, minimum))
            amount.valueChanged.connect(lambda value, name=key: service.library.set_setting(name, value))
            grid.addWidget(self._label(label), row, 0)
            grid.addWidget(amount, row, 1, Qt.AlignmentFlag.AlignLeft)
        preview_toggle = ToggleSwitch()
        preview_toggle.setAccessibleName("Local previews")
        preview_toggle.setChecked(service.library.flag(previews.ENABLED, True))
        preview_toggle.toggled.connect(lambda value: service.library.set_flag(previews.ENABLED, value))
        grid.addWidget(self._label("Local previews"), 7, 0)
        grid.addWidget(preview_toggle, 7, 1, Qt.AlignmentFlag.AlignLeft)
        preview_budget = QSpinBox()
        preview_budget.setRange(16, 1024)
        preview_budget.setSuffix(" MiB")
        try:
            preview_budget.setValue(int(service.library.setting(previews.BUDGET, "128")))
        except (TypeError, ValueError):
            preview_budget.setValue(128)
        preview_budget.valueChanged.connect(lambda value: service.library.set_setting(previews.BUDGET, value))
        grid.addWidget(self._label("Preview cache"), 8, 0)
        grid.addWidget(preview_budget, 8, 1, Qt.AlignmentFlag.AlignLeft)
        for row, label, key, suffix in (
            (9, "Analysis cache", "somnium.cache_mib", " MiB"),
            (10, "Idle threshold", "somnium.idle_minutes", " min"),
            (11, "CPU usage limit", "somnium.cpu_percent", " %"),
        ):
            minimum, maximum, _ = RESOURCE_SETTINGS[key]
            amount = QSpinBox()
            amount.setAccessibleName(label)
            amount.setRange(minimum, maximum)
            if minimum == 0:
                amount.setSpecialValueText("Mode default")
            amount.setSuffix(suffix)
            amount.setValue(service.resource_value(key))
            amount.valueChanged.connect(lambda value, name=key: service.set_resource(name, value))
            grid.addWidget(self._label(label), row, 0)
            grid.addWidget(amount, row, 1, Qt.AlignmentFlag.AlignLeft)
        governor = ToggleSwitch()
        governor.setAccessibleName("Cinema Curator")
        governor.setChecked(service.library.flag("somnium.curator_enabled", True))
        governor.toggled.connect(service.set_curator_enabled)
        clear_preferences = QPushButton("Reset Preferences…")
        clear_preferences.clicked.connect(self._clear_preferences)
        preference_row = QHBoxLayout()
        preference_row.addWidget(governor)
        preference_row.addWidget(clear_preferences)
        preference_row.addStretch(1)
        grid.addWidget(self._label("Cinema Curator"), 12, 0)
        grid.addLayout(preference_row, 12, 1)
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

        self.model = QLabel()
        self.model.setObjectName("hint")
        self.model.setWordWrap(True)
        self.model.setOpenExternalLinks(True)
        self.model.setTextFormat(Qt.TextFormat.RichText)
        self.model_status = QLabel()
        self.model_status.setObjectName("hint")
        self.model_status.setWordWrap(True)
        self.model_status.setTextFormat(Qt.TextFormat.PlainText)
        self.model_status.hide()
        self.model_button = QPushButton()
        self.model_button.clicked.connect(lambda: self._model_action("clip"))
        model_row = QHBoxLayout()
        model_row.addWidget(self.model, 1)
        model_row.addWidget(self.model_button, 0, Qt.AlignmentFlag.AlignTop)
        self.whisper_model = QLabel()
        self.whisper_model.setObjectName("hint")
        self.whisper_model.setWordWrap(True)
        self.whisper_model.setOpenExternalLinks(True)
        self.whisper_model.setTextFormat(Qt.TextFormat.RichText)
        self.whisper_button = QPushButton()
        self.whisper_button.clicked.connect(lambda: self._model_action("whisper"))
        whisper_row = QHBoxLayout()
        whisper_row.addWidget(self.whisper_model, 1)
        whisper_row.addWidget(self.whisper_button, 0, Qt.AlignmentFlag.AlignTop)
        self._show_model()

        done = QPushButton("Done")
        done.setObjectName("primary")
        done.setDefault(True)
        done.clicked.connect(self.accept)
        bottom = QHBoxLayout()
        bottom.addStretch(1)
        bottom.addWidget(done)

        tabs = QTabWidget()
        tabs.setObjectName("settingsTabs")
        preferences = self._settings_tab(tabs, "Preferences")
        preferences.addLayout(grid)
        preferences.addStretch(1)

        queue = self._settings_tab(tabs, "Queue and storage")
        queue.addWidget(self._group("Analysis queue"))
        queue.addWidget(self.status)
        queue.addWidget(self.queue, 1)
        queue.addLayout(queue_buttons)
        queue.addWidget(Rule())
        queue.addWidget(self._group("Storage"))
        queue.addLayout(storage_row)

        models = self._settings_tab(tabs, "Engine and models")
        models.addWidget(self._group("Analysis engine"))
        models.addLayout(engine_row)
        models.addWidget(Rule())
        models.addWidget(self._group("Local models"))
        models.addLayout(model_row)
        models.addLayout(whisper_row)
        models.addWidget(self.model_status)
        models.addStretch(1)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(28, 22, 28, 20)
        outer.setSpacing(12)
        outer.addWidget(title)
        outer.addWidget(intro)
        outer.addWidget(tabs, 1)
        outer.addWidget(Rule())
        outer.addLayout(bottom)

        service.statusChanged.connect(self._on_status)
        service.buildFinished.connect(self._on_built)
        service.modelChanged.connect(self._show_model)
        self._timer = QTimer(self)
        self._timer.setInterval(2000)
        self._timer.timeout.connect(self.refresh)
        self._timer.start()
        self._mode_changed()
        self.refresh()

    @staticmethod
    def _settings_tab(tabs: QTabWidget, name: str) -> QVBoxLayout:
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(2, 18, 14, 12)
        layout.setSpacing(12)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(content)
        tabs.addTab(scroll, name)
        return layout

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

    def _show_model(self, message: str = "") -> None:
        service = self._service
        for key, label, button, installed, description in (
            ("clip", self.model, self.model_button, service.clip_installed,
             f'<a href="{clip.SOURCE}">CLIP ViT-B/32</a> · Quantized ONNX · MIT · CPU<br>'
             "156 MB of weights plus the CPU runtime. Finds scenes from a written description."),
            ("whisper", self.whisper_model, self.whisper_button, service.whisper_installed,
             f'<a href="{transcription.SOURCE}">Whisper base Q5_1</a> · whisper.cpp {transcription.WHISPER_VERSION} · MIT · CPU<br>'
             "60 MB of weights and 10 MB of source. Generates subtitles for a title on request."),
        ):
            installing = service.installing_model == key
            state = "Installing" if installing else "Installed" if installed else "Available"
            label.setText(description.replace("<br>", f" · {state}<br>", 1))
            button.setText("Cancel Install" if installing else "Remove Model" if installed else "Install Model…")
            button.setEnabled(installing or service.installing_model is None)
        if message:
            self.model_status.setText(message)
            self.model_status.show()

    def _model_action(self, model: str) -> None:
        service = self._service
        installed = service.clip_installed if model == "clip" else service.whisper_installed
        if service.installing_model == model:
            service.cancel_model_install()
        elif installed:
            service.remove_model(model)
        else:
            if model == "clip":
                title = "Install the Scene Search model?"
                message = ("Download 156 MB of verified CLIP weights from Hugging Face and about 50 MB of "
                           "CPU runtime packages from PyPI. Scene Search then works offline.")
            else:
                title = "Install the transcription model?"
                message = ("Download 60 MB of verified Whisper weights and 10 MB of whisper.cpp source. "
                           "Chrysa will build a local CPU binary using your CMake and C++ compiler.")
            if QMessageBox.question(self, title, message) == QMessageBox.StandardButton.Yes:
                service.install_model(model)
        self._show_model()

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

        used = status.cache_bytes
        budget = service.engine.budget if service.engine is not None else 0
        self.storage.setText(f"Generated files use {_size(used)}" + (f" of the {_size(budget)} budget." if budget else "."))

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

    def _clear_preferences(self) -> None:
        answer = QMessageBox.question(self, "Reset cinema preferences?",
                                      "Clear stored viewing sessions and explicit recommendations feedback?")
        if answer == QMessageBox.StandardButton.Yes:
            self._service.clear_preferences()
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
