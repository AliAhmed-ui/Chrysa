"""Save and revisit personal time markers without copying video."""

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QPixmap
from PyQt6.QtWidgets import (
    QDialog, QDialogButtonBox, QDoubleSpinBox, QHBoxLayout, QLabel, QLineEdit, QListWidget, QMessageBox,
    QPlainTextEdit, QPushButton, QVBoxLayout,
)

from ..models import format_clock
from .signature import Rule, heading


class SaveMoment(QDialog):
    def __init__(self, host, media, time: float) -> None:
        super().__init__(host)
        self._store, self._media, self._time = host.somnium.store, media, time
        self.setWindowTitle("Save Favourite Moment")
        self.setProperty("atelier", True)
        self.resize(480, 320)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 16)
        layout.addWidget(heading("Save favourite moment", "dialogTitle"))
        caption = heading(f"{media.full_title} · {format_clock(time)}", "hint")
        caption.setWordWrap(True)
        layout.addWidget(caption)
        layout.addWidget(Rule())
        self.title = QLineEdit()
        self.title.setPlaceholderText("Title (optional)")
        self.title.setMaxLength(120)
        layout.addWidget(self.title)
        self.note = QPlainTextEdit()
        self.note.setPlaceholderText("Personal note (optional)")
        self.note.setMaximumHeight(90)
        layout.addWidget(self.note)
        self.end = QDoubleSpinBox()
        self.end.setRange(time, max(time, media.total_duration))
        self.end.setSuffix(" s")
        self.end.setSpecialValueText("No end time")
        self.end.setValue(time)
        self.end.setAccessibleName("End time")
        layout.addWidget(self.end)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Save).setObjectName("primary")
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _save(self) -> None:
        end = self.end.value()
        self._store.save_moment(self._media.id, self._media.path, self._time, end if end > self._time + 0.01 else None,
                                self.title.text().strip(), self.note.toPlainText().strip()[:4000])
        self.accept()


class FavouriteMoments(QDialog):
    def __init__(self, host) -> None:
        super().__init__(host)
        self._host, self._store = host, host.somnium.store
        self.setWindowTitle("Favourite Moments")
        self.resize(640, 520)
        self.setProperty("atelier", True)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 16)
        layout.addWidget(heading("Favourite moments", "dialogTitle"))
        layout.addWidget(Rule())
        self._list = QListWidget()
        self._list.currentRowChanged.connect(self._select)
        self._list.itemActivated.connect(self._open)
        layout.addWidget(self._list)
        self._image = QLabel()
        self._image.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self._image)
        self._note = QLabel()
        self._note.setWordWrap(True)
        self._note.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self._note)
        self._play = QPushButton("Play from Moment")
        self._play.setObjectName("primary")
        self._play.clicked.connect(self._open)
        self._remove = QPushButton("Remove Moment…")
        self._remove.clicked.connect(self._delete)
        footer = QHBoxLayout()
        footer.addWidget(self._remove)
        footer.addStretch(1)
        footer.addWidget(self._play)
        layout.addLayout(footer)
        self._refresh()

    def _refresh(self) -> None:
        self._moments = self._store.favourite_moments()
        self._list.clear()
        for moment in self._moments:
            media = self._host.library.media(moment.media_id)
            when = format_clock(moment.time)
            if moment.end_time is not None:
                when += f" – {format_clock(moment.end_time)}"
            self._list.addItem(f"{moment.title or (media.full_title if media else 'Unavailable title')} · {when}")
        self._list.setCurrentRow(0)
        self._select(self._list.currentRow())

    def _select(self, index: int) -> None:
        moment = self._moments[index] if 0 <= index < len(self._moments) else None
        media = self._host.library.media(moment.media_id) if moment else None
        self._play.setEnabled(bool(media and media.exists))
        self._remove.setEnabled(moment is not None)
        self._note.setText(moment.note if moment else "Save a moment from playback with Ctrl+M.")
        self._image.clear()
        self._image.hide()
        if media and moment:
            frames = self._host.somnium.timeline_for(media.id)
            sample = min(frames, key=lambda frame: abs(moment.time - frame.time), default=None)
            if sample and abs(moment.time - sample.time) <= 6:
                pixmap = QPixmap(sample.path)
                self._image.show()
                self._image.setPixmap(pixmap.scaled(214, 120, Qt.AspectRatioMode.KeepAspectRatio,
                                                   Qt.TransformationMode.SmoothTransformation))

    def _open(self, *_args) -> None:
        if self._play.isEnabled():
            moment = self._moments[self._list.currentRow()]
            self.accept()
            self._host.play_at(moment.media_id, moment.time)

    def _delete(self) -> None:
        row = self._list.currentRow()
        if row >= 0 and QMessageBox.question(self, "Remove favourite moment?", "Remove this time marker and its note?"
                                              ) == QMessageBox.StandardButton.Yes:
            self._store.remove_moment(self._moments[row].id)
            self._refresh()
