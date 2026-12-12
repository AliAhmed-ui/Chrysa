"""Signature canvas for scroll viewports."""

from PyQt6.QtGui import QColor, QPalette

from . import theme


def install(area) -> None:
    viewport = area.viewport()
    palette = viewport.palette()
    palette.setColor(QPalette.ColorRole.Window, QColor(theme.BG))
    viewport.setPalette(palette)
    viewport.setAutoFillBackground(True)
