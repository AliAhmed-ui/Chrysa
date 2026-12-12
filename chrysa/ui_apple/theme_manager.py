"""Adopt Signature for the active UI and migrate the stored appearance key."""

from __future__ import annotations

import logging
from collections.abc import Callable

from .themes import DEFAULT_THEME, THEMES, Palette

log = logging.getLogger(__name__)


class ThemeManager:
    current_theme_key = DEFAULT_THEME

    def get_current_theme(self) -> Palette:
        return THEMES[self.current_theme_key]

    def bind_storage(self, load: Callable[[], str | None], save: Callable[[str], None]) -> None:
        saved = load()
        if saved is not None and saved != self.current_theme_key:
            try:
                save(self.current_theme_key)
            except Exception:
                log.exception("Could not migrate the stored appearance to Signature")
