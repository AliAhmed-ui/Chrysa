"""Poster Studio art direction: where type goes on a chosen crop, how it is set, and the final render.

A layout is designed for each image rather than stamped on it:

* **Headline** — the title set large in the crop's open region (sky, a plain wall, a dark floor), when the region
  is calm enough to carry it.
* **Billing** — a small tracked title along the quieter edge, when there is room for a line but not for a
  headline.
* **Text-free** — when the subject fills the frame (a close-up) or no region is clear. Typography can still be
  forced, but only into a strip that is verified to stay off the subject.

Every placement is checked against the crop's own saliency and detail maps, and the colour is chosen from the
image (light or dark, tinted by the frame's palette) with its contrast against the real background verified. All
geometry is in fractions of the crop, so the preview and an export at any size match; type is rasterised at the
export resolution, never scaled up from a preview.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import QColor, QFont, QFontMetricsF, QImage, QPainter

from . import poster_studio as ps

SERIF = "Cormorant Garamond"
SANS = "Inter"
REFERENCE = 2000.0                  # text is measured at this crop height, then scaled
IVORY = (240, 235, 225)
INK = (20, 17, 14)


@dataclass(slots=True)
class Line:
    text: str
    family: str
    size: float                     # pixel size as a fraction of the crop height
    weight: int                     # QFont.Weight value
    tracking: float = 0.0           # letter spacing as a fraction of the size
    caps: bool = False


@dataclass(slots=True)
class Layout:
    kind: str                       # headline | billing | none
    lines: list[Line] = field(default_factory=list)
    box: tuple[float, float, float, float] = (0, 0, 0, 0)   # x, y, w, h fractions of the crop
    align: str = "center"           # left | center | right
    colour: tuple[int, int, int] = IVORY
    gaps: list[float] = field(default_factory=list)          # space above each line after the first (fraction of H)
    note: str = ""                  # why this layout (shown as the result's caption)

    @property
    def has_type(self) -> bool:
        return bool(self.lines)


@dataclass(slots=True)
class Credits:
    title: str
    year: int | None = None
    secondary: str = ""             # an episode's code and title


def _font(line: Line, height: float) -> QFont:
    font = QFont(line.family)
    font.setPixelSize(max(1, int(round(line.size * height))))
    font.setWeight(QFont.Weight(line.weight))
    font.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
    font.setKerning(True)
    if line.tracking:
        font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, line.tracking * line.size * height)
    if line.caps:
        font.setCapitalization(QFont.Capitalization.AllUppercase)
    return font


def _width(line: Line, height: float = REFERENCE) -> float:
    """Advance width as a fraction of the crop height."""
    metrics = QFontMetricsF(_font(line, height))
    advance = metrics.horizontalAdvance(line.text)
    if line.tracking:  # Qt adds spacing after the last glyph too; it is not part of the visible width
        advance -= line.tracking * line.size * height
    return advance / height


def _line_height(line: Line, height: float = REFERENCE) -> float:
    metrics = QFontMetricsF(_font(line, height))
    return (metrics.ascent() + metrics.descent()) / height


def _split(title: str) -> list[str]:
    """Two balanced lines for a long title, broken at the word nearest the middle."""
    words = title.split()
    if len(words) < 2:
        return [title]
    best, best_diff = 1, 1e9
    for i in range(1, len(words)):
        diff = abs(len(" ".join(words[:i])) - len(" ".join(words[i:])))
        if diff < best_diff:
            best, best_diff = i, diff
    return [" ".join(words[:best]), " ".join(words[best:])]


def _luminance(rgb) -> float:
    def channel(c: float) -> float:
        c = c / 255.0
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = rgb
    return 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b)


def contrast(a, b) -> float:
    la, lb = _luminance(a), _luminance(b)
    return (max(la, lb) + 0.05) / (min(la, lb) + 0.05)


class _Maps:
    """The crop's own measurements, for checking a placement before using it."""

    def __init__(self, image: np.ndarray) -> None:
        self.image = image
        look = ps.measure(image, full=False)
        self.saliency = look.saliency / max(1e-9, look.saliency.max())
        self.busy = look.busy
        self.h, self.w = self.saliency.shape
        self.total = float(self.saliency.sum())

    def region(self, box) -> tuple[slice, slice]:
        x, y, w, h = box
        return (slice(max(0, int(y * self.h)), max(1, int(np.ceil((y + h) * self.h)))),
                slice(max(0, int(x * self.w)), max(1, int(np.ceil((x + w) * self.w)))))

    def overlap(self, box) -> float:
        """Share of the frame's peak interest under ``box`` (0 = the subject is untouched)."""
        rows, cols = self.region(self.padded(box))
        area = self.saliency[rows, cols]
        return float(area.max()) if area.size else 1.0

    @staticmethod
    def padded(box, margin: float = 0.025):
        """Type needs air: a subject just outside the letters still collides with them visually."""
        x, y, w, h = box
        return (x - margin, y - margin, w + 2 * margin, h + 2 * margin)

    def calm(self, box) -> float:
        rows, cols = self.region(self.padded(box))
        area = self.busy[rows, cols]
        return 1.0 - float(np.percentile(area, 90)) if area.size else 0.0

    def background(self, box) -> tuple[tuple[int, int, int], float]:
        """Mean colour and luma spread of the pixels behind ``box``."""
        h, w = self.image.shape[:2]
        x, y, bw, bh = box
        patch = self.image[max(0, int(y * h)):max(1, int((y + bh) * h)), max(0, int(x * w)):max(1, int((x + bw) * w))]
        if patch.size == 0:
            return (0, 0, 0), 1.0
        pixels = patch.reshape(-1, 3).astype(np.float32)
        luma = pixels @ np.array([0.2126, 0.7152, 0.0722], np.float32) / 255.0
        mean = tuple(int(v) for v in pixels.mean(0))
        return mean, float(luma.std())


def _tint(base, toward, amount: float) -> tuple[int, int, int]:
    return tuple(int(round(b + (t - b) * amount)) for b, t in zip(base, toward))


def _colour_for(background, spread: float, palette_rgb) -> tuple[tuple[int, int, int], float]:
    """Light or dark type for a background, lightly tinted by the frame's palette, with its contrast."""
    light = _tint(IVORY, palette_rgb, 0.10) if palette_rgb else IVORY
    dark = _tint(INK, palette_rgb, 0.12) if palette_rgb else INK
    options = [(contrast(light, background), light), (contrast(dark, background), dark)]
    ratio, colour = max(options)
    return colour, ratio / (1.0 + 6.0 * spread)  # a busy background reads as lower contrast


def _palette_hint(image: np.ndarray) -> tuple[int, int, int] | None:
    """The frame's most saturated common colour, for tinting type so it belongs to the image."""
    small = image[:: max(1, image.shape[0] // 60), :: max(1, image.shape[1] // 60)].reshape(-1, 3).astype(np.float32)
    chroma = small.max(1) - small.min(1)
    if chroma.mean() < 12:
        return None
    pick = small[chroma >= np.percentile(chroma, 80)]
    return tuple(int(v) for v in pick.mean(0))


def design(image: np.ndarray, pick: ps.Pick, credits: Credits, fmt: str, *, force: bool = False) -> Layout:
    """The layout for one chosen crop. With ``force``, a text-free design still gets the safest billing line."""
    maps = _Maps(image)
    aspect = image.shape[1] / image.shape[0]
    title = ps.clean_title(credits.title) or credits.title
    palette = _palette_hint(image)
    zone = pick.zone
    character = pick.character
    # Typeface by temperament: bold, cool or hard-lit frames take tracked capitals; softer ones the serif.
    stats = pick.stats
    hard = stats.get("contrast", 0) > 0.23 and stats.get("colourful", 0) < 0.16
    serif = not hard

    attempts: list[Layout] = []
    if zone is not None and zone.score >= 0.35 and character != "close":
        attempts.append(_headline(title, credits, fmt, aspect, zone.name, serif))
    if zone is not None and zone.score >= 0.12:
        attempts.append(_billing(title, credits, fmt, aspect, zone.name, serif))
    if force or not attempts:
        for edge in (("bottom", "top") if fmt == ps.POSTER else ("lower-left", "lower-right", "bottom")):
            attempts.append(_billing(title, credits, fmt, aspect, edge, serif))

    for layout in attempts:
        if not layout.lines:
            continue
        box = layout.box
        overlap, calm = maps.overlap(box), maps.calm(box)
        background, spread = maps.background(box)
        colour, readability = _colour_for(background, spread, palette)
        large = layout.kind == "headline"
        if overlap > (0.30 if large else 0.38) or readability < (2.6 if large else 3.4) or calm < 0.30:
            continue
        layout.colour = colour
        layout.note = {"headline": "Title in the open space", "billing": "Restrained billing"}[layout.kind]
        return layout
    return Layout("none", note="Best without type" if not force else "No clear space for type")


def _year_line(credits: Credits, size: float) -> Line | None:
    if not credits.year:
        return None
    return Line(str(credits.year), SANS, size, int(QFont.Weight.Medium), 0.32)


def _headline(title: str, credits: Credits, fmt: str, aspect: float, zone: str, serif: bool) -> Layout:
    if fmt == ps.POSTER:
        max_w, max_size = 0.80 * aspect, 0.105      # widths are fractions of the crop height
        region = {"top": (0.06, 0.05, 0.88, 0.24), "bottom": (0.06, 0.71, 0.88, 0.24)}.get(zone)
        align = "center"
    else:
        max_w, max_size = 0.36 * aspect, 0.095
        region = {"left": (0.06, 0.30, 0.38, 0.40), "right": (0.56, 0.30, 0.38, 0.40),
                  "lower-left": (0.06, 0.66, 0.44, 0.26), "lower-right": (0.50, 0.66, 0.44, 0.26)}.get(zone)
        align = "right" if "right" in zone else "left"
    if region is None:
        return Layout("headline")
    if serif:
        base = Line(title, SERIF, max_size, int(QFont.Weight.Medium), -0.01)
    else:
        base = Line(title, SANS, max_size * 0.62, int(QFont.Weight.SemiBold), 0.18, caps=True)
    lines = _fit([base], max_w, region[3] * 0.62, aspect)
    if lines is None:
        lines = _fit([Line(part, base.family, base.size, base.weight, base.tracking, base.caps)
                      for part in _split(title)], max_w, region[3] * 0.70, aspect)
    if lines is None:
        return Layout("headline")
    gaps = [lines[0].size * 0.02] * (len(lines) - 1)
    extras = []
    if credits.secondary:
        extras.append(Line(credits.secondary, SANS, max(0.014, lines[0].size * 0.20), int(QFont.Weight.Medium), 0.20,
                           caps=True))
    year = _year_line(credits, max(0.014, lines[0].size * (0.20 if serif else 0.34)))
    if year is not None:
        extras.append(year)
    for line in extras:
        gaps.append(lines[0].size * 0.32)
        lines.append(line)
    return _place(Layout("headline", lines, align=align, gaps=gaps), region, aspect)


def _billing(title: str, credits: Credits, fmt: str, aspect: float, zone: str, serif: bool) -> Layout:
    size = 0.024 if fmt == ps.POSTER else 0.026
    text = title
    if credits.year:
        text = f"{title}   {credits.year}"
    line = Line(text, SANS if not serif else SERIF, size if not serif else size * 1.55,
                int(QFont.Weight.Medium), 0.28 if not serif else 0.06, caps=not serif)
    lines = [line]
    if credits.secondary:
        lines.append(Line(credits.secondary, SANS, size * 0.62, int(QFont.Weight.Medium), 0.24, caps=True))
    max_w = (0.84 if fmt == ps.POSTER else 0.40) * aspect
    while _width(lines[0]) > max_w and lines[0].size > 0.012:
        lines[0].size *= 0.92
    if fmt == ps.POSTER:
        regions = {"top": (0.08, 0.045, 0.84, 0.09), "bottom": (0.08, 0.865, 0.84, 0.09)}
        region, align = regions.get(zone, regions["bottom"]), "center"
    else:
        regions = {"left": (0.05, 0.84, 0.44, 0.10), "lower-left": (0.05, 0.84, 0.44, 0.10),
                   "right": (0.51, 0.84, 0.44, 0.10), "lower-right": (0.51, 0.84, 0.44, 0.10),
                   "bottom": (0.25, 0.86, 0.50, 0.09)}
        region = regions.get(zone, regions["lower-left"])
        align = "right" if "right" in zone else "center" if zone == "bottom" else "left"
    gaps = [line.size * 0.45] * (len(lines) - 1)
    return _place(Layout("billing", lines, align=align, gaps=gaps), region, aspect)


def _fit(lines: list[Line], max_w: float, max_h: float, aspect: float) -> list[Line] | None:
    """Scale lines down until they fit; None if they would become too small to be a headline."""
    for _ in range(40):
        width = max(_width(line) for line in lines)
        height = sum(_line_height(line) for line in lines)
        if width <= max_w and height <= max_h:
            return lines
        factor = min(max_w / width, max_h / height, 0.97)
        for line in lines:
            line.size *= max(0.5, factor)
        if lines[0].size < (0.038 if lines[0].family == SERIF else 0.026):
            return None
    return None


def _place(layout: Layout, region, aspect: float) -> Layout:
    """Position the text block inside ``region`` (aligned to its outer edge) and record its tight box."""
    rx, ry, rw, rh = region
    heights = [_line_height(line) for line in layout.lines]
    block_h = sum(heights) + sum(layout.gaps)
    block_w = max(_width(line) for line in layout.lines) / aspect   # back to a fraction of the crop width
    if ry > 0.5:   # lower regions hang from their bottom edge, upper ones from the top
        y = ry + rh - block_h
    elif ry < 0.2:
        y = ry
    else:
        y = ry + (rh - block_h) / 2
    if layout.align == "left":
        x = rx
    elif layout.align == "right":
        x = rx + rw - block_w
    else:
        x = rx + (rw - block_w) / 2
    layout.box = (x, y, block_w, block_h)
    return layout


def paint(image: QImage, layout: Layout) -> None:
    """Set the layout's type onto ``image`` at its own resolution."""
    if not layout.has_type:
        return
    height, width = float(image.height()), float(image.width())
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
    painter.setPen(QColor(*layout.colour))
    x, y, w, _h = layout.box
    cursor = y * height
    for index, line in enumerate(layout.lines):
        if index:
            cursor += layout.gaps[index - 1] * height
        font = _font(line, height)
        painter.setFont(font)
        metrics = QFontMetricsF(font)
        visible = metrics.horizontalAdvance(line.text) - (line.tracking * line.size * height if line.tracking else 0)
        if layout.align == "left":
            left = x * width
        elif layout.align == "right":
            left = (x + w) * width - visible
        else:
            left = (x + w / 2) * width - visible / 2
        painter.drawText(QPointF(left, cursor + metrics.ascent()), line.text)
        cursor += metrics.ascent() + metrics.descent()
    painter.end()


def to_qimage(array: np.ndarray) -> QImage:
    array = np.ascontiguousarray(array)
    return QImage(array.data, array.shape[1], array.shape[0], array.shape[1] * 3,
                  QImage.Format.Format_RGB888).copy()


def compose(array: np.ndarray, layout: Layout | None, size: tuple[int, int] | None = None) -> QImage:
    """The finished artwork: the picture at ``size`` with type set at that size."""
    image = to_qimage(array)
    if size is not None and (image.width(), image.height()) != size:
        image = image.scaled(size[0], size[1], Qt.AspectRatioMode.IgnoreAspectRatio,
                             Qt.TransformationMode.SmoothTransformation)
    image = image.convertToFormat(QImage.Format.Format_RGB32)
    if layout is not None:
        paint(image, layout)
    return image


def export(source: ps.Source, pick: ps.Pick, layout: Layout | None, size: tuple[int, int], path: str,
           quality: int = 95) -> bool:
    """Decode the pick from the original video at ``size`` (Lanczos from the full-resolution crop), set the type
    at that size, and save as PNG or JPEG by the file's extension."""
    picture = ps.decode(source, pick.time, crop=pick.crop, size=size, threads=2, timeout=120)
    if picture is None:
        return False
    image = compose(picture, layout)
    fmt = "JPEG" if path.lower().endswith((".jpg", ".jpeg")) else "PNG"
    return image.save(path, fmt, quality if fmt == "JPEG" else -1)


def preview_rect(layout: Layout, width: int, height: int) -> QRectF:
    x, y, w, h = layout.box
    return QRectF(x * width, y * height, w * width, h * height)
