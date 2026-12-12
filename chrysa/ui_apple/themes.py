"""The Signature material palette. Pure data: no Qt, so it can be imported anywhere."""

from __future__ import annotations

from typing import TypedDict


class Palette(TypedDict):
    """One theme. Every theme defines every key, so lookups never miss."""

    key: str
    display_name: str
    bg_base: str  # window and page background
    bg_surface: str  # sidebar, cards, panels, menus
    border: str  # dividers and panel outlines
    accent: str  # playhead, primary and active-playback buttons
    accent_alt: str  # hover, active list items, secondary meters
    text_primary: str  # titles and labels
    text_muted: str  # metadata: durations, counts, hints
    scheme: str  # "dark" | "light": which way tints and shadows are mixed
    flat: bool  # True = plain page background, no painted backdrop scene


DEFAULT_THEME = "signature"

THEMES: dict[str, Palette] = {
    DEFAULT_THEME: {
        "key": DEFAULT_THEME,
        "display_name": "Signature",
        "bg_base": "#0C0B0A",
        "bg_surface": "#191715",
        "border": "#302C26",
        "accent": "#D4C0A0",
        "accent_alt": "#82796C",
        "text_primary": "#F0EBE1",
        "text_muted": "#A39A8E",
        "scheme": "dark",
        "flat": True,
    },
}

GRAPHITE = "#111214"
GRAPHITE_RAISED = "#1C1E21"
GRAPHITE_SEAM = "#35373B"
SILVER = "#CED1D5"
SILVER_DIM = "#A2A7AE"
SCREEN_BLACK = "#090909"
