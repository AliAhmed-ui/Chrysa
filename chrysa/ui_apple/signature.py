"""Small native widgets shared by the Signature destinations."""

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import QFrame, QLabel, QPushButton, QVBoxLayout, QWidget

from . import icons, theme


class Rule(QFrame):
    """A material seam between adjacent sections."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("quietRule")
        self.setFixedHeight(1)


class Disclosure(QWidget):
    """Keyboard-operable disclosure around an existing technical view."""

    expanded = pyqtSignal(bool)

    def __init__(self, title: str, content: QWidget, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._content = content
        self.button = QPushButton(title)
        self.button.setObjectName("disclosureButton")
        self.button.setCheckable(True)
        self.button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.button.toggled.connect(self._show)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(theme.SPACE["s"])
        layout.addWidget(self.button, 0, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        layout.addWidget(content, 1)
        self._show(False)

    def _show(self, expanded: bool) -> None:
        self.button.setIcon(icons.icon("chevron-down" if expanded else "chevron-right", theme.ICON_IDLE))
        self._content.setVisible(expanded)
        self.expanded.emit(expanded)


def heading(text: str, role: str = "pageTitle") -> QLabel:
    label = QLabel(text)
    label.setObjectName(role)
    label.setTextFormat(Qt.TextFormat.PlainText)
    return label
