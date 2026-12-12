"""Cinematic DNA and similar titles, opened from a movie or episode."""

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import QCheckBox, QDialog, QFrame, QGridLayout, QHBoxLayout, QLabel, QListWidget, QPushButton, QScrollArea, QVBoxLayout, QWidget

from ..somnium import cinema, curator
from .pages import SeasonBox
from .signature import Rule, heading


class CinemaDetails(QDialog):
    def __init__(self, host, media) -> None:
        super().__init__(host)
        self._host, self._media = host, media
        self.setWindowTitle("Cinematic DNA")
        self.setProperty("atelier", True)
        self.resize(640, 556)
        service = host.somnium
        profile = service.profile(media.id)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(24, 18, 24, 16)
        outer.addWidget(heading("Cinematic DNA", "hint"))
        title = heading(media.full_title, "dialogTitle")
        title.setWordWrap(True)
        outer.addWidget(title)
        outer.addWidget(Rule())
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        outer.addWidget(scroll, 1)
        content = QWidget()
        scroll.setWidget(content)
        layout = QVBoxLayout(content)
        layout.setContentsMargins(0, 10, 12, 6)
        layout.setSpacing(12)

        palette = QHBoxLayout()
        palette.setSpacing(4)
        for colour in profile.get("palette", []):
            swatch = QFrame()
            swatch.setFixedHeight(22)
            swatch.setStyleSheet(f"background: {QColor(colour).name()}; border-radius: 4px;")
            palette.addWidget(swatch, 1)
        if palette.count():
            layout.addLayout(palette)

        facts = []
        if "shot_average" in profile:
            facts.append((f'{profile["shot_average"]:.1f} s', f'Average duration across {profile["shots"]} shots'))
        if "brightness" in profile:
            facts.append((f'{profile["brightness"]:.2f}', "Frame luminance"))
        if "contrast" in profile:
            facts.append((f'{profile["contrast"]:.2f}', "Frame contrast"))
        if "dialogue_coverage" in profile:
            facts.append((f'{profile["dialogue_coverage"]:.0%}', "Indexed subtitle coverage"))
        if "silence" in profile:
            facts.append((f'{profile["silence"]:.0%}', "Audio windows below −50 dBFS"))
            facts.append((f'{profile["audio_range"]} dB', "Level spread"))
        if "integrated_lufs" in profile:
            facts.append((f'{profile["integrated_lufs"]:.1f} LUFS', "Integrated loudness"))
        if "visual_change" in profile:
            facts.append((f'{profile["visual_change"]:.2f}', "Visual change within shots"))
        if facts:
            metrics = QGridLayout()
            metrics.setHorizontalSpacing(24)
            metrics.setVerticalSpacing(14)
            for index, (value, caption) in enumerate(facts):
                cell = QVBoxLayout()
                cell.setSpacing(1)
                cell.addWidget(heading(value, "rowTitle"))
                note = heading(caption, "hint")
                note.setWordWrap(True)
                cell.addWidget(note)
                metrics.addLayout(cell, index // 3, index % 3)
            for column in range(3):
                metrics.setColumnStretch(column, 1)
            layout.addLayout(metrics)
        else:
            layout.addWidget(heading("Measurements appear after Somnium analyses this video.", "hint"))
        layout.addWidget(Rule())

        labels = set(service.atmosphere(media.id, profile))
        descriptors = QLabel("Atmosphere suggestions")
        descriptors.setObjectName("rowTitle")
        layout.addWidget(descriptors)
        self._tags = {}
        for offset in range(0, len(cinema.ATMOSPHERES), 3):
            row = QHBoxLayout()
            for tag in cinema.ATMOSPHERES[offset:offset + 3]:
                box = QCheckBox(tag)
                box.setChecked(tag in labels)
                row.addWidget(box)
                self._tags[tag] = box
            row.addStretch(1)
            layout.addLayout(row)
        save = QPushButton("Save Atmosphere")
        save.setObjectName("outline")
        save.clicked.connect(self._save)
        layout.addWidget(save, 0, Qt.AlignmentFlag.AlignLeft)

        if service.curator_enabled and service.store is not None:
            taste = SeasonBox()
            taste.setAccessibleName("Recommendation feedback")
            for label, vote in (("No recommendation feedback", 0), ("Liked", 1), ("Not for me", -1)):
                taste.addItem(label, vote)
            taste.setCurrentIndex(taste.findData(service.store.curator_feedback().get(media.id, 0)))
            taste.activated.connect(lambda: service.set_feedback(media.id, taste.currentData()))
            layout.addWidget(taste, 0, Qt.AlignmentFlag.AlignLeft)

        layout.addWidget(Rule())
        similar = QPushButton("Find Similar")
        similar.setObjectName("primary")
        similar.setEnabled(bool(profile))
        similar.clicked.connect(self._find_similar)
        layout.addWidget(similar, 0, Qt.AlignmentFlag.AlignLeft)
        self._matches = QVBoxLayout()
        layout.addLayout(self._matches)
        layout.addStretch(1)

    def _save(self) -> None:
        self._host.somnium.set_atmosphere(self._media.id, [tag for tag, box in self._tags.items() if box.isChecked()])

    def _find_similar(self) -> None:
        while self._matches.count():
            self._matches.takeAt(0).widget().deleteLater()
        similar = self._host.somnium.find_similar(self._media.id, limit=4)
        if not similar:
            self._matches.addWidget(QLabel("No similar titles have been indexed yet."))
            return
        for media, reasons in similar:
            button = QPushButton(media.full_title)
            button.setObjectName("outline")
            button.clicked.connect(lambda _=False, media_id=media.id: self._open(media_id))
            self._matches.addWidget(button, 0, Qt.AlignmentFlag.AlignLeft)
            evidence = heading(" / ".join(reasons), "hint")
            evidence.setWordWrap(True)
            self._matches.addWidget(evidence)

    def _open(self, media_id: int) -> None:
        self.accept()
        self._host.open_in_chrysa(media_id)


class PersonalCurator(QDialog):
    def __init__(self, host) -> None:
        super().__init__(host)
        self._host = host
        self.setWindowTitle("Personal Cinema Curator")
        self.setProperty("atelier", True)
        self.resize(570, 420)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 18)
        layout.addWidget(heading("Personal Cinema Curator", "dialogTitle"))
        layout.addWidget(Rule())
        self.collections = SeasonBox()
        self.collections.addItems(curator.COLLECTIONS)
        self.collections.activated.connect(self._fill)
        layout.addWidget(self.collections)
        self.titles = QListWidget()
        self.titles.itemActivated.connect(self._open)
        layout.addWidget(self.titles)
        open_title = QPushButton("Open Details")
        open_title.setObjectName("primary")
        open_title.clicked.connect(self._open)
        layout.addWidget(open_title, 0, Qt.AlignmentFlag.AlignRight)
        self._fill()

    def _fill(self) -> None:
        self.titles.clear()
        self.matches = self._host.somnium.curated(self.collections.currentText())
        for media, reason in self.matches:
            self.titles.addItem(f"{media.full_title}\n{reason}")
        if not self.matches:
            self.titles.addItem("This collection has no matching titles yet.")
        self.titles.setCurrentRow(0)

    def _open(self, *_args) -> None:
        index = self.titles.currentRow()
        if 0 <= index < len(self.matches):
            self.accept()
            self._host.open_in_chrysa(self.matches[index][0].id)
