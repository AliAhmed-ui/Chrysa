"""Poster Studio: find frames that hold up as a poster or a desktop wallpaper, and frame them.

The work runs in four passes, each cheaper than the next is expensive:

1. *Scout.* Somnium's indexed timeline thumbnails and chosen frames are scored at their small size, so the whole
   title is looked at without decoding it. Where nothing is indexed (or for a chosen scene), shot midpoints or an
   even grid are used instead.
2. *Verify.* The most promising moments are decoded from the original video at analysis size and checked for
   sharpness and motion blur, transitions, burned-in text, crushed or clipped exposure and readable structure.
3. *Frame.* For each surviving frame every crop of the chosen format is scored for subject placement, clipping,
   balance, subject size and a quiet region where type could sit. The best crop's score is the frame's fit.
4. *Rank.* Image strength (light, colour, clarity, depth), crop fit and technical quality are combined. The top
   moments are refined to the sharpest instant within their shot, then picked greedily for variety.

Only pixels, Somnium's shot boundaries, Cinematic DNA and existing scene embeddings are used. Nothing here knows
what any object is. All decoding goes through ffmpeg at low priority; :func:`generate` is cancellable and asks a
``budget`` callback how many decoders it may run (one while Chrysa is playing).
"""

from __future__ import annotations

import json
import math
import os
import re
import subprocess
import sys
import threading
import time as clock
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

import numpy as np

from ..probe import find_tool

POSTER, WALLPAPER = "poster", "wallpaper"
ASPECTS = {POSTER: 2 / 3, WALLPAPER: 16 / 9}
LABELS = {POSTER: "Poster", WALLPAPER: "Desktop Wallpaper"}
DESKTOP_SIZES = ((1920, 1080), (2560, 1440), (3840, 2160))
POSTER_SIZES = ((1000, 1500), (1600, 2400), (2000, 3000))

ANALYSIS_WIDTH = 512        # decode width for verification
MAP_HEIGHT = 120            # saliency and crop maps are computed this tall
PRESCOUT_LIMIT = 480        # indexed pictures scored per title
TONE_MAP = ("zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,tonemap=tonemap=hable:desat=0,"
            "zscale=t=bt709:m=bt709:r=tv,format=yuv420p,")  # the worker's chain (frames.hpp kToneMap)


class Cancelled(Exception):
    pass


# ---------------------------------------------------------------------------------------------------------------
# source and decoding
# ---------------------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Source:
    path: str
    width: int           # display width (sample aspect applied)
    height: int
    duration: float
    hdr: bool = False
    matrix: str = "bt709"
    full_range: bool = False

    @property
    def aspect(self) -> float:
        return self.width / self.height if self.height else 16 / 9


def probe(path: str) -> Source | None:
    ffprobe = find_tool("ffprobe")
    if not ffprobe:
        return None
    try:
        out = subprocess.run(
            [ffprobe, "-v", "error", "-select_streams", "v:0", "-print_format", "json", "-show_entries",
             "stream=width,height,sample_aspect_ratio,color_transfer,color_space,color_range:format=duration", path],
            capture_output=True, timeout=30, stdin=subprocess.DEVNULL, check=False,
        ).stdout
        data = json.loads(out or b"{}")
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return None
    streams = data.get("streams") or []
    if not streams or not streams[0].get("width"):
        return None
    stream = streams[0]
    width, height = int(stream["width"]), int(stream["height"])
    sar = stream.get("sample_aspect_ratio") or "1:1"
    try:
        num, den = (int(v) for v in sar.split(":"))
        if num > 0 and den > 0 and num != den:
            width = int(round(width * num / den / 2)) * 2
    except ValueError:
        pass
    try:
        duration = float((data.get("format") or {}).get("duration") or 0)
    except ValueError:
        duration = 0.0
    transfer = stream.get("color_transfer") or ""
    space = stream.get("color_space") or ""
    matrix = ("bt2020" if space.startswith("bt2020") else "bt709" if space == "bt709" or (not space and height >= 720)
              else "bt601")
    return Source(path, width, height, duration, transfer in ("smpte2084", "arib-std-b67"), matrix,
                  stream.get("color_range") == "pc")


def _matrix_option(source: Source) -> str:
    return {"bt2020": "bt2020", "bt709": "bt709"}.get(source.matrix, "bt601")


def decode(source: Source, at: float, width: int | None = None, *, crop: tuple[int, int, int, int] | None = None,
           size: tuple[int, int] | None = None, threads: int = 2, timeout: float = 60.0) -> np.ndarray | None:
    """One frame as an RGB uint8 array, decoded exactly at ``at`` seconds.

    By default the whole picture at ``width`` (display aspect). With ``crop`` (x, y, w, h in display pixels at
    full resolution) and ``size`` the crop is cut from the full-resolution picture and resampled with Lanczos.
    """
    ffmpeg = find_tool("ffmpeg")
    if not ffmpeg:
        return None
    matrix = _matrix_option(source)
    colour = f"in_color_matrix={matrix}:in_range={'pc' if source.full_range else 'tv'}"
    chain = TONE_MAP if source.hdr else ""
    if crop is None:
        width = width or source.width
        height = max(2, int(round(width / source.aspect / 2)) * 2)
        out_w, out_h = width, height
        chain += f"scale={width}:{height}:flags=lanczos+accurate_rnd+full_chroma_int:{colour},setsar=1"
    else:
        x, y, w, h = crop
        out_w, out_h = size or (w, h)
        chain += (f"scale={source.width}:{source.height}:flags=lanczos+accurate_rnd+full_chroma_int:{colour},"
                  f"setsar=1,crop={w}:{h}:{x}:{y}")
        if (out_w, out_h) != (w, h):
            chain += f",scale={out_w}:{out_h}:flags=lanczos+accurate_rnd+full_chroma_int"
    chain += ",format=rgb24"
    command = [ffmpeg, "-nostdin", "-hide_banner", "-v", "error", "-threads", str(max(1, threads)),
               "-ss", f"{max(0.0, at):.3f}", "-i", source.path, "-map", "0:v:0", "-frames:v", "1",
               "-an", "-sn", "-dn", "-vf", chain, "-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
    command = _low_priority(command)
    try:
        raw = subprocess.run(command, capture_output=True, timeout=timeout, stdin=subprocess.DEVNULL,
                             check=False, **_creation_flags()).stdout
    except (OSError, subprocess.TimeoutExpired):
        return None
    if len(raw) != out_w * out_h * 3:
        return None
    return np.frombuffer(raw, np.uint8).reshape(out_h, out_w, 3)


def _low_priority(command: list[str]) -> list[str]:
    if sys.platform == "win32":
        return command
    nice = find_tool("nice")
    if nice:
        command = [nice, "-n", "10", *command]
        ionice = find_tool("ionice")
        if ionice:
            command = [ionice, "-c", "3", *command]  # idle disk priority: never starve playback on the same drive
    return command


def _creation_flags() -> dict:
    return {"creationflags": 0x00004000 | 0x08000000} if sys.platform == "win32" else {}


def read_jpeg(path: str) -> np.ndarray | None:
    from PyQt6.QtGui import QImage

    image = QImage(path)
    if image.isNull():
        return None
    image = image.convertToFormat(QImage.Format.Format_RGB888)
    bits = image.constBits()
    bits.setsize(image.sizeInBytes())
    stride = image.bytesPerLine()
    rows = np.frombuffer(bits, np.uint8).reshape(image.height(), stride)
    return rows[:, :image.width() * 3].reshape(image.height(), image.width(), 3).copy()


# ---------------------------------------------------------------------------------------------------------------
# image measurements
# ---------------------------------------------------------------------------------------------------------------


def _box(a: np.ndarray, r: int) -> np.ndarray:
    """Mean over a (2r+1)² window with edge replication."""
    if r < 1:
        return a
    padded = np.pad(a, ((r + 1, r), (r + 1, r)), mode="edge")
    c = padded.cumsum(0).cumsum(1)
    k = 2 * r + 1
    return (c[k:, k:] - c[:-k, k:] - c[k:, :-k] + c[:-k, :-k]) / (k * k)


def _blur(a: np.ndarray, radius: float) -> np.ndarray:
    r = max(1, int(round(radius / 1.7)))
    return _box(_box(_box(a, r), r), r)


def _resize(a: np.ndarray, height: int, width: int) -> np.ndarray:
    """Area-average down (or nearest up) without dependencies; exact enough for maps."""
    h, w = a.shape[:2]
    if (h, w) == (height, width):
        return a
    ys = np.linspace(0, h, height + 1).astype(int)
    xs = np.linspace(0, w, width + 1).astype(int)
    if h >= height and w >= width:
        c = np.pad(a, ((1, 0), (1, 0)) + ((0, 0),) * (a.ndim - 2)).cumsum(0).cumsum(1)
        total = c[ys[1:]][:, xs[1:]] - c[ys[:-1]][:, xs[1:]] - c[ys[1:]][:, xs[:-1]] + c[ys[:-1]][:, xs[:-1]]
        area = np.outer(np.maximum(1, ys[1:] - ys[:-1]), np.maximum(1, xs[1:] - xs[:-1]))
        return total / (area if a.ndim == 2 else area[..., None])
    yi = np.minimum(h - 1, ((np.arange(height) + 0.5) * h / height).astype(int))
    xi = np.minimum(w - 1, ((np.arange(width) + 0.5) * w / width).astype(int))
    return a[yi][:, xi]


def _luma(rgb: np.ndarray) -> np.ndarray:
    return rgb[..., 0] * 0.2126 + rgb[..., 1] * 0.7152 + rgb[..., 2] * 0.0722


def picture_bounds(rgbs: list[np.ndarray]) -> tuple[float, float, float, float]:
    """Letterbox and pillarbox shared by the title, as fractions (left, top, right, bottom) of the frame.

    Per frame a bar is a nearly black, nearly uniform edge row or column. A dark scene looks like a bar from edge
    to edge, so the title's bars are the smallest found among frames that have some brightness.
    """
    tops, bottoms, lefts, rights = [], [], [], []
    for rgb in rgbs:
        luma = _luma(rgb.astype(np.float32) / 255.0)
        if luma.mean() < 0.06:
            continue
        rows = (luma.mean(1) < 0.045) & (luma.max(1) < 0.16)
        cols = (luma.mean(0) < 0.045) & (luma.max(0) < 0.16)
        h, w = luma.shape
        top = int(np.argmin(rows)) if not rows.all() else 0
        bottom = int(np.argmin(rows[::-1])) if not rows.all() else 0
        left = int(np.argmin(cols)) if not cols.all() else 0
        right = int(np.argmin(cols[::-1])) if not cols.all() else 0
        tops.append(min(top / h, 0.3))
        bottoms.append(min(bottom / h, 0.3))
        lefts.append(min(left / w, 0.3))
        rights.append(min(right / w, 0.3))
    if len(tops) < 3:
        return 0.0, 0.0, 1.0, 1.0
    pick = lambda values: float(np.percentile(values, 15))  # noqa: E731 - robust to a few dark-edged shots
    return pick(lefts), pick(tops), 1.0 - pick(rights), 1.0 - pick(bottoms)


@dataclass(slots=True)
class Look:
    """Measurements of one frame's picture area."""

    luma: np.ndarray          # map-size luma 0..1
    saliency: np.ndarray      # map-size, sums to 1
    busy: np.ndarray          # map-size local detail 0..~1
    stats: dict = field(default_factory=dict)


def _hue_coherence(rgb: np.ndarray) -> tuple[float, float]:
    """(colourfulness, coherence). Coherence is 1 for a single dominant hue, 0 for hues spread evenly."""
    r, g, b = rgb[..., 0], rgb[..., 1], rgb[..., 2]
    rg, yb = r - g, 0.5 * (r + g) - b
    colourful = float(np.sqrt(rg.var() + yb.var()) + 0.3 * np.sqrt(rg.mean() ** 2 + yb.mean() ** 2))
    chroma = np.hypot(rg, yb)
    hue = np.arctan2(yb, rg)
    weights = chroma.ravel()
    if weights.sum() < 1e-3 * weights.size:
        return colourful, 1.0
    histogram, _ = np.histogram(hue.ravel(), bins=12, range=(-math.pi, math.pi), weights=weights)
    p = histogram / histogram.sum()
    entropy = -float(np.sum(p[p > 0] * np.log(p[p > 0])))
    return colourful, 1.0 - entropy / math.log(12)


def _blur_score(luma: np.ndarray) -> float:
    """Crété et al.'s re-blur measure on strong edges: ~0.2 crisp, above ~0.5 visibly soft (either axis)."""
    scores = []
    for axis in (0, 1):
        moved = np.moveaxis(luma, axis, 0)
        padded = np.pad(moved, ((5, 4), (0, 0)), mode="edge").cumsum(0)
        blurred = (padded[9:] - padded[:-9]) / 9  # 9-tap mean along the axis
        d_img = np.abs(np.diff(moved, axis=0))
        d_blur = np.abs(np.diff(blurred, axis=0))
        edges = d_img > max(0.02, float(np.percentile(d_img, 92)))
        if edges.sum() < 50:
            scores.append(1.0)
            continue
        total = d_img[edges].sum()
        kept = np.maximum(0, d_img - d_blur)[edges].sum()
        scores.append(float((total - kept) / total))
    return max(scores)


def _text_band(luma: np.ndarray) -> float:
    """Height share of the frame covered by a band that looks like burned-in text (subtitles, credits, titles).

    Text is a narrow horizontal band crowded with sharp bright-to-dark strokes while the rows around it are
    not; the strokes must reach bright values (lettering) and alternate rapidly along the row.
    """
    h, w = luma.shape
    dx = np.abs(np.diff(luma, axis=1))
    bright = np.maximum(luma[:, 1:], luma[:, :-1]) > 0.72
    strokes = (dx > 0.28) & bright
    margin = w // 10
    profile = strokes[:, margin:w - margin].mean(1)
    if profile.max() < 0.035:
        return 0.0
    base = float(np.median(profile)) + 1e-3
    hot = profile > max(0.035, 6 * base)
    best = 0
    run = 0
    for value in hot:
        run = run + 1 if value else 0
        best = max(best, run)
    share = best / h
    if share < 0.012 or share > 0.14:
        return 0.0
    # Lettering also crowds the band horizontally: strokes recur in many separate columns.
    rows = np.flatnonzero(hot)
    columns = strokes[rows][:, margin:w - margin].any(0)
    return share if columns.mean() > 0.12 else 0.0


def _dominance(mask: np.ndarray) -> float:
    """Share of the salient area held by its largest connected region: 1 for one subject, low for scattered
    points of interest competing for the eye."""
    h, w = mask.shape
    seen = np.zeros_like(mask, dtype=bool)
    sizes = []
    for y, x in zip(*np.nonzero(mask)):
        if seen[y, x]:
            continue
        seen[y, x] = True
        stack, size = [(y, x)], 0
        while stack:
            a, b = stack.pop()
            size += 1
            for u, v in ((a + 1, b), (a - 1, b), (a, b + 1), (a, b - 1)):
                if 0 <= u < h and 0 <= v < w and mask[u, v] and not seen[u, v]:
                    seen[u, v] = True
                    stack.append((u, v))
        sizes.append(size)
    return max(sizes) / sum(sizes) if sizes else 0.0


def _spectral_residual(luma: np.ndarray) -> np.ndarray:
    small = _resize(luma, 48, max(16, int(round(48 * luma.shape[1] / luma.shape[0]))))
    spectrum = np.fft.fft2(small)
    amplitude = np.log(np.abs(spectrum) + 1e-6)
    residual = amplitude - _box(amplitude, 1)
    saliency = np.abs(np.fft.ifft2(np.exp(residual + 1j * np.angle(spectrum)))) ** 2
    saliency = _blur(saliency, 2.5)
    return _resize(saliency, *luma.shape)


def _normalise(a: np.ndarray) -> np.ndarray:
    lo, hi = np.percentile(a, 2), np.percentile(a, 99.5)
    return np.clip((a - lo) / (hi - lo + 1e-9), 0, 1)


def _kmeans(points: np.ndarray, k: int, rounds: int = 6) -> np.ndarray:
    """Deterministic k-means (seeded along the brightness order), enough to summarise an edge strip."""
    if len(points) > 600:
        points = points[:: len(points) // 600]
    order = points[np.argsort(points[:, 0])]
    centres = order[np.linspace(0, len(order) - 1, k).astype(int)].copy()
    for _ in range(rounds):
        owner = np.argmin(((points[:, None, :] - centres[None]) ** 2).sum(-1), axis=1)
        for i in range(k):
            members = points[owner == i]
            if len(members):
                centres[i] = members.mean(0)
    return centres


def _saliency(small: np.ndarray, luma_full: np.ndarray, shape: tuple[int, int]) -> np.ndarray:
    """Where the eye goes, without knowing what anything is.

    Background prior: in a composed frame the setting runs off the edges of the picture while the subject sits
    inside it, so an area unlike what is found along the frame's edges stands out. Each side is summarised
    separately and an area counts as background only if it resembles at least two sides, so a subject that
    touches one edge (a figure cut by the bottom of the frame) still stands out. This is weighted by fine
    detail (what is in focus) and a gentle centre prior.
    """
    mh, mw = shape
    r, g, b = small[..., 0], small[..., 1], small[..., 2]
    lum = _luma(small)
    features = np.stack([np.sqrt(np.clip(lum, 0, 1)), 0.9 * (r - g), 0.9 * (0.5 * (r + g) - b)], axis=-1)
    features = np.stack([_blur(features[..., i], 1.2) for i in range(3)], axis=-1)
    edge = max(2, int(round(0.06 * min(mh, mw))))
    flat = features.reshape(-1, 3)
    distances = []
    for strip in (features[:edge], features[-edge:], features[:, :edge], features[:, -edge:]):
        centres = _kmeans(strip.reshape(-1, 3), 4)
        distances.append(np.sqrt(((flat[:, None, :] - centres[None]) ** 2).sum(-1)).min(1))
    contrast = np.sort(np.stack(distances), axis=0)[1].reshape(mh, mw)
    # Areas, not outlines: a thin bright line (a rim of light, a door frame) diffuses away at a coarser
    # scale while a lit face or a shape keeps its weight.
    contrast = _normalise(np.sqrt(_blur(contrast, max(1.0, mh * 0.02)) * _blur(contrast, max(1.0, mh * 0.07))))

    # Fine detail at analysis resolution: defocused backgrounds lack it even where they have large edges.
    fine = np.abs(luma_full - _blur(luma_full, 1.0))
    fine = _resize(fine, mh, mw)
    fine = _normalise(_blur(fine, max(1.0, mh * 0.025)))
    ys = (np.arange(mh) + 0.5) / mh - 0.5
    xs = (np.arange(mw) + 0.5) / mw - 0.5
    centre = np.exp(-(ys[:, None] / 0.42) ** 2 - (xs[None, :] / 0.38) ** 2)
    # Light sources (lamps, windows burnt to white, the sun) pull the eye in the frame but are rarely what it is
    # about; their flat, near-white cores count for little.
    emitter = _blur(((lum > 0.95) & (fine < 0.2)).astype(np.float32), max(1.0, mh * 0.02))
    saliency = contrast * (0.35 + 0.65 * fine) * (0.55 + 0.45 * centre) * (1.0 - 0.75 * np.clip(emitter * 1.5, 0, 1))
    return np.clip(saliency - np.percentile(saliency, 50), 0, None) ** 1.5


def measure(rgb8: np.ndarray, bounds: tuple[float, float, float, float] = (0, 0, 1, 1), *,
            full: bool = True, map_height: int = MAP_HEIGHT) -> Look:
    """Measure the picture area of one frame. ``full`` adds the costly checks (blur, text)."""
    h, w = rgb8.shape[:2]
    left, top, right, bottom = bounds
    picture = rgb8[int(round(top * h)):int(round(bottom * h)) or h, int(round(left * w)):int(round(right * w)) or w]
    rgb = picture.astype(np.float32) / 255.0
    luma_full = _luma(rgb)
    ph, pw = luma_full.shape
    mh = min(map_height, ph)
    mw = max(8, int(round(mh * pw / ph)))
    small = _resize(rgb, mh, mw)
    luma = _luma(small)

    # Detail: band-pass energy (texture and edges) at map scale, used for "busy" areas where type cannot go.
    band = np.abs(luma - _blur(luma, 1.5))
    focus = _blur(band, mh * 0.03)
    busy = _normalise(focus) if focus.max() > 0 else focus
    saliency = _saliency(small, luma_full, (mh, mw))
    total = float(saliency.sum())
    saliency = saliency / total if total > 0 else np.full_like(saliency, 1.0 / saliency.size)

    stats: dict = {}
    stats["mean"] = float(luma_full.mean())
    stats["contrast"] = float(luma_full.std())
    p2, p50, p98 = np.percentile(luma_full, (2, 50, 98))
    stats["range"] = float(p98 - p2)
    stats["median"] = float(p50)
    stats["crushed"] = float((luma_full < 0.025).mean())
    stats["clipped"] = float((luma_full > 0.975).mean())
    # Readable structure: share of the picture near a visible edge after lifting the shadows, so a deliberately
    # dark frame with shapes in it passes and a muddy one does not.
    lifted = np.sqrt(np.clip(luma, 0, 1))
    gy, gx = np.gradient(lifted)
    edge = np.hypot(gx, gy) > 0.035
    stats["structure"] = float(_box(edge.astype(np.float32), 2).__gt__(0.05).mean())
    colourful, coherence = _hue_coherence(small)
    stats["colourful"], stats["coherence"] = colourful, coherence
    flat = saliency.ravel()
    order = np.sort(flat)[::-1]
    stats["concentration"] = float(order[:max(1, flat.size // 10)].sum())
    weights = saliency / saliency.sum()
    inverse = (1 - _normalise(saliency))
    inverse = inverse / inverse.sum()
    subject_l = float((weights * luma).sum())
    ground_l = float((inverse * luma).sum())
    stats["separation"] = abs(subject_l - ground_l)
    stats["subject_luma"], stats["ground_luma"] = subject_l, ground_l
    stats["depth"] = float((weights * focus).sum() / ((inverse * focus).sum() + 1e-6))
    peak = saliency / saliency.max() if saliency.max() > 0 else saliency
    background = peak < 0.1
    stats["clutter"] = float(busy[background].mean()) if background.any() else 1.0
    stats["dominance"] = _dominance(peak > 0.35)
    hist, _ = np.histogramdd((small.reshape(-1, 3) * 3.999).astype(int), bins=(4, 4, 4), range=((0, 4),) * 3)
    stats["hist"] = (hist.ravel() / hist.sum()).astype(np.float32)
    stats["layout"] = _resize(luma, 8, 8).astype(np.float32).ravel()
    stats["width"], stats["height"] = pw, ph
    if full:
        stats["blur"] = _blur_score(luma_full)
        stats["text"] = _text_band(luma_full)
    return Look(luma, saliency, busy, stats)


# ---------------------------------------------------------------------------------------------------------------
# crop search
# ---------------------------------------------------------------------------------------------------------------


@dataclass(slots=True)
class Zone:
    name: str                       # top | bottom | left | right | lower-left | lower-right
    rect: tuple[float, float, float, float]  # x, y, w, h as fractions of the crop
    score: float
    luma: float                     # mean brightness under the zone
    spread: float                   # brightness spread under the zone


@dataclass(slots=True)
class Crop:
    rect: tuple[float, float, float, float]   # x, y, w, h as fractions of the picture area
    score: float
    parts: dict
    zone: Zone | None


ZONES = {
    POSTER: (("top", (0.08, 0.04, 0.84, 0.26)), ("bottom", (0.08, 0.70, 0.84, 0.26))),
    WALLPAPER: (("left", (0.05, 0.22, 0.36, 0.56)), ("right", (0.59, 0.22, 0.36, 0.56)),
                ("lower-left", (0.05, 0.64, 0.46, 0.30)), ("lower-right", (0.49, 0.64, 0.46, 0.30))),
}


class _Integral:
    def __init__(self, a: np.ndarray) -> None:
        self.c = np.pad(a.astype(np.float64), ((1, 0), (1, 0))).cumsum(0).cumsum(1)

    def sum(self, x0, y0, x1, y1):
        c = self.c
        return c[y1, x1] - c[y0, x1] - c[y1, x0] + c[y0, x0]


def best_crop(look: Look, fmt: str, min_scale: float = 0.72) -> Crop | None:
    """Score every window of the format's aspect over the picture (vectorised) and return the best."""
    sal, luma, busy = look.saliency, look.luma, look.busy
    h, w = sal.shape
    aspect = ASPECTS[fmt]
    ys, xs = np.mgrid[0:h, 0:w].astype(np.float64)
    S, SX, SY = _Integral(sal), _Integral(sal * xs), _Integral(sal * ys)
    SXX, SYY = _Integral(sal * xs * xs), _Integral(sal * ys * ys)
    L, LL, B = _Integral(luma), _Integral(luma * luma), _Integral(busy)
    busy_ref = float(np.percentile(busy, 60)) + 0.05

    if w / h >= aspect:
        full_h, full_w = h, h * aspect
    else:
        full_w, full_h = w, w / aspect
    best: Crop | None = None
    for scale in sorted({1.0, 0.86, min_scale}, reverse=True):
        cw, ch = int(round(full_w * scale)), int(round(full_h * scale))
        if cw < 8 or ch < 8:
            continue
        step_x = max(1, (w - cw) // 24) if w > cw else 1
        step_y = max(1, (h - ch) // 5) if h > ch else 1
        gy, gx = np.meshgrid(np.arange(0, h - ch + 1, step_y), np.arange(0, w - cw + 1, step_x), indexing="ij")
        x0, y0 = gx.ravel(), gy.ravel()
        p = _score_windows(x0, y0, cw, ch, w, h, fmt, S, SX, SY, SXX, SYY, L, LL, B, busy_ref)
        valid = p["kept"] > 1e-6
        if not valid.any():
            continue
        # Keeping the frame's point of interest comes first: a window that drops what the eye goes to
        # is not a crop of this picture, however tidy it looks.
        p["retained"] = (p["kept"] / p["kept"][valid].max()) ** 2
        cut_penalty = np.clip((p["cut"] - 0.85) / 1.1, 0.0, 1.0)
        resolution = 0.0 if scale >= 0.99 else 0.04 if scale > 0.8 else 0.08
        score = (0.26 * p["retained"] + 0.12 * np.sqrt(np.maximum(p["kept"], 0.0)) + 0.22 * p["placement"]
                 + 0.14 * p["size"] + 0.14 * p["zone"] + 0.12 * p["balance"] - 0.8 * cut_penalty - resolution)
        score = np.where(valid, score, -9.0)
        i = int(np.argmax(score))
        if best is None or score[i] > best.score:
            name, (zx, zy, zw, zh) = ZONES[fmt][int(p["zone_index"][i])]
            zone = Zone(name, (zx, zy, zw, zh), float(p["zone"][i]), float(p["zone_luma"][i]),
                        float(p["zone_spread"][i]))
            parts = {key: float(value[i]) for key, value in p.items() if not key.startswith("zone_")}
            parts["scale"] = scale
            best = Crop((x0[i] / w, y0[i] / h, cw / w, ch / h), float(score[i]), parts, zone)
    return best


def _score_windows(x0, y0, cw, ch, w, h, fmt, S, SX, SY, SXX, SYY, L, LL, B, busy_ref) -> dict:
    """Composition measurements for many windows of one size at once (arrays indexed like ``x0``)."""
    x1, y1 = x0 + cw, y0 + ch
    mass = S.sum(x0, y0, x1, y1)
    safe = np.maximum(mass, 1e-9)
    cx = (SX.sum(x0, y0, x1, y1) / safe - x0) / cw
    cy = (SY.sum(x0, y0, x1, y1) / safe - y0) / ch
    sx = np.sqrt(np.maximum(0.0, SXX.sum(x0, y0, x1, y1) / safe - (cx * cw + x0) ** 2)) / cw
    sy = np.sqrt(np.maximum(0.0, SYY.sum(x0, y0, x1, y1) / safe - (cy * ch + y0) ** 2)) / ch
    density = safe / (cw * ch)

    # Clipping: saliency piling up against an edge of the crop means something is cut. The picture's own edges
    # count a little less (the film framed it that way), but a subject cut by them still looks cut on a poster.
    e = max(1, int(round(0.05 * min(cw, ch))))
    cut = np.zeros_like(mass)
    for strip, own in (((x0, y0, x0 + e, y1), x0 == 0), ((x1 - e, y0, x1, y1), x1 == w),
                       ((x0, y0, x1, y0 + e), y0 == 0), ((x0, y1 - e, x1, y1), y1 == h)):
        area = (strip[2] - strip[0]) * (strip[3] - strip[1])
        ratio = S.sum(*strip) / area / density
        cut = np.maximum(cut, ratio * np.where(own, 0.8, 1.0))

    placement_x = np.maximum.reduce([np.exp(-((cx - 0.5) / 0.09) ** 2), 0.92 * np.exp(-((cx - 1 / 3) / 0.07) ** 2),
                                     0.92 * np.exp(-((cx - 2 / 3) / 0.07) ** 2)])
    target_y = 0.44 if fmt == POSTER else 0.47
    placement_y = np.exp(-(np.maximum(0.0, np.abs(cy - target_y) - 0.12) / 0.10) ** 2)
    extent = np.maximum(1e-4, (2 * sx) * (2 * sy))
    lo, hi = (0.05, 0.42) if fmt == POSTER else (0.03, 0.36)
    size_fit = np.where((extent >= lo) & (extent <= hi), 1.0,
                        np.exp(-(np.log(extent / np.where(extent < lo, lo, hi)) / 0.6) ** 2))

    zone_scores, zone_lumas, zone_spreads = [], [], []
    for _name, (zx, zy, zw, zh) in ZONES[fmt]:
        ax0, ay0 = x0 + int(zx * cw), y0 + int(zy * ch)
        ax1, ay1 = np.maximum(ax0 + 1, x0 + int((zx + zw) * cw)), np.maximum(ay0 + 1, y0 + int((zy + zh) * ch))
        area = (ax1 - ax0) * (ay1 - ay0)
        share = S.sum(ax0, ay0, ax1, ay1) / safe
        busy = B.sum(ax0, ay0, ax1, ay1) / area
        mean = L.sum(ax0, ay0, ax1, ay1) / area
        spread = np.sqrt(np.maximum(0.0, LL.sum(ax0, ay0, ax1, ay1) / area - mean * mean))
        zone_scores.append(np.exp(-share / 0.10) * np.exp(-busy / (2 * busy_ref)) * np.exp(-spread / 0.18))
        zone_lumas.append(mean)
        zone_spreads.append(spread)
    zone_scores = np.stack(zone_scores)
    zone_index = np.argmax(zone_scores, axis=0)
    pick = lambda rows: np.take_along_axis(np.stack(rows), zone_index[None], 0)[0]  # noqa: E731

    # Balance: an off-centre subject is fine when the far side is quiet (deliberate negative space).
    half = cw // 2
    far_left = S.sum(x0, y0, x0 + half, y1)
    far_right = S.sum(x0 + half, y0, x1, y1)
    far_share = np.where(cx > 0.5, far_left, far_right) / safe
    balance = np.where(np.abs(cx - 0.5) > 0.1, np.exp(-far_share / 0.18), 1.0)
    return {"placement": placement_x * placement_y, "size": size_fit, "zone": pick(list(zone_scores)),
            "balance": balance, "kept": mass, "cut": cut, "cx": cx, "cy": cy, "extent": extent,
            "zone_index": zone_index, "zone_luma": pick(zone_lumas), "zone_spread": pick(zone_spreads)}


# ---------------------------------------------------------------------------------------------------------------
# judging and ranking
# ---------------------------------------------------------------------------------------------------------------


@dataclass(slots=True)
class Candidate:
    time: float
    look: Look | None = None
    crop: Crop | None = None
    image_score: float = 0.0
    tech_score: float = 0.0
    score: float = 0.0
    reject: str = ""
    shot: int = -1
    source: str = "video"           # video | index
    prescore: float = 0.0
    embedding: np.ndarray | None = None
    character: str = ""
    picture: np.ndarray | None = None    # the analysis-size decode, kept while the candidate is in the running
    semantic: float = 0.0                # the semantic judge's opinion relative to the title's other frames


def judge(look: Look, title_luma: float, title_sharp: float | None = None) -> tuple[str, float]:
    """A rejection reason (empty if usable) and a 0..1 technical score."""
    s = look.stats
    dark_floor = max(0.035, min(0.10, 0.30 * title_luma))
    if s["mean"] < dark_floor and s["structure"] < 0.18:
        return "too dark to read", 0.0
    if s["structure"] < 0.05:
        return "no readable structure", 0.0
    if s["crushed"] > 0.70 and s["structure"] < 0.25:
        return "crushed shadows", 0.0
    if s["clipped"] > 0.30 or (s["mean"] > 0.88 and s["contrast"] < 0.10):
        return "blown out", 0.0
    if s["range"] < 0.12:
        return "flat", 0.0
    text = s.get("text", 0.0)
    if text:
        return "burned-in text", 0.0
    blur = s.get("blur")
    if blur is not None:
        limit = 0.58 if title_sharp is None else min(0.62, max(0.50, title_sharp + 0.12))
        if blur > limit:
            return "soft or motion blurred", 0.0
        sharp = max(0.0, min(1.0, (limit - blur) / 0.30))
    else:
        sharp = 0.5
    exposure = 1.0 - min(1.0, max(0.0, s["clipped"] - 0.05) * 4) - min(0.5, max(0.0, s["crushed"] - 0.45))
    return "", max(0.0, 0.7 * sharp + 0.3 * exposure)


def image_strength(look: Look, typical: dict | None = None) -> tuple[float, dict]:
    """How much the picture says on its own: light, colour, clarity and depth (0..1 each)."""
    s = look.stats
    light = 0.40 * min(1.0, s["range"] / 0.80) + 0.60 * min(1.0, s["separation"] / 0.30)
    # A restrained or monochrome grade is a choice, not a fault: colour adds to a frame, its absence costs little.
    colour = 0.5 + 0.25 * s["coherence"] + 0.25 * min(1.0, s["colourful"] / 0.30)
    clarity = min(1.0, max(0.0, (s["concentration"] - 0.45) / 0.40))
    clean = min(1.0, max(0.0, 1.0 - (s["clutter"] - 0.06) / 0.20))
    depth = min(1.0, max(0.0, (s["depth"] - 1.0) / 3.0))
    distinct = 0.0
    if typical:
        distinct = min(1.0, abs(s["mean"] - typical["mean"]) / 0.25 * 0.5
                       + abs(s["colourful"] - typical["colourful"]) / 0.20 * 0.5)
    parts = {"light": light, "colour": colour, "clarity": clarity, "clean": clean, "dominance": s["dominance"],
             "depth": depth, "distinct": distinct}
    score = (0.22 * light + 0.12 * colour + 0.16 * clarity + 0.18 * clean + 0.14 * s["dominance"]
             + 0.10 * depth + 0.08 * distinct)
    return score, parts


def character(look: Look, crop: Crop | None) -> str:
    """A plain description of the composition, used for variety (not shown as a claim about content)."""
    s = look.stats
    extent = crop.parts["extent"] if crop else 0.2
    if s["subject_luma"] < 0.2 and s["subject_luma"] + 0.2 < s["ground_luma"]:
        return "silhouette"
    if s["concentration"] < 0.22 and s["colourful"] > 0.12:
        return "abstract"
    if extent > 0.30:
        return "close"
    if extent < 0.09:
        return "wide"
    return "medium"


def similarity(a: Candidate, b: Candidate) -> float:
    if a.shot >= 0 and a.shot == b.shot:
        return 1.0
    dt = abs(a.time - b.time)
    if dt < 2.0:
        return 1.0
    time_sim = 0.65 * math.exp(-dt / 25.0)
    sa, sb = a.look.stats, b.look.stats
    hist = 0.5 * float(np.abs(sa["hist"] - sb["hist"]).sum())
    layout = float(np.abs(sa["layout"] - sb["layout"]).mean())
    look_sim = 1.0 - (0.5 * hist + 0.5 * min(1.0, layout * 4.0))
    semantic = 0.0
    if a.embedding is not None and b.embedding is not None:
        semantic = max(0.0, min(1.0, (float(a.embedding @ b.embedding) - 0.70) / 0.25))
    kind = 0.08 if a.character == b.character else 0.0
    return min(1.0, max(time_sim, look_sim * 0.95, semantic) + kind)


def diversify(candidates: list[Candidate], count: int, floor: float, exclude: list[Candidate] = ()) -> list[Candidate]:
    """Greedy selection trading score against similarity to what is already chosen (and already shown)."""
    pool = sorted((c for c in candidates if not c.reject and c.score >= floor), key=lambda c: -c.score)
    chosen: list[Candidate] = []
    while pool and len(chosen) < count:
        best, best_value = None, -1e9
        for candidate in pool:
            nearest = max((similarity(candidate, other) for other in (*chosen, *exclude)), default=0.0)
            if nearest >= 0.88:
                continue
            value = candidate.score - 0.55 * nearest * (candidate.score - floor + 0.15)
            if value > best_value:
                best, best_value = candidate, value
        if best is None:
            break
        chosen.append(best)
        pool.remove(best)
    return chosen


# ---------------------------------------------------------------------------------------------------------------
# the pipeline
# ---------------------------------------------------------------------------------------------------------------


@dataclass(slots=True)
class Hints:
    """What Somnium already knows about the title. Every field may be empty."""

    shots: list = field(default_factory=list)          # store.Shot
    timeline: list = field(default_factory=list)       # store.TimelineFrame (small indexed pictures)
    frames: list = field(default_factory=list)         # store.Frame (Somnium's chosen frames)
    embeddings: list = field(default_factory=list)     # (time, unit vector)
    profile: dict = field(default_factory=dict)        # Cinematic DNA
    judge: object | None = None                        # SemanticJudge when the local CLIP model is installed


@dataclass(slots=True)
class Request:
    media_id: int
    path: str
    fmt: str = POSTER
    scene: tuple[float, float] | None = None
    limit: float | None = None      # spoiler protection: nothing after this time
    depth: int = 0                  # 0 standard scan, 1+ scan more of the title
    count: int = 6


@dataclass(slots=True)
class Pick:
    time: float
    crop: tuple[int, int, int, int]           # x, y, w, h in display pixels at full resolution
    score: float
    zone: Zone | None
    character: str
    stats: dict
    parts: dict
    image: np.ndarray | None = None           # the crop at native resolution


@dataclass(slots=True)
class Outcome:
    source: Source | None
    picks: list[Pick]
    examined: int = 0
    rejected: dict = field(default_factory=dict)
    scarce: bool = False
    message: str = ""
    pool: list[Candidate] = field(default_factory=list)   # judged candidates, for another selection
    bounds: tuple[float, float, float, float] = (0, 0, 1, 1)
    shown: list[Candidate] = field(default_factory=list)


FLOOR = 0.62          # below this a frame is not offered unless nothing better exists
STRONG = 0.76         # results at or above this are good enough that three of them are a full gallery


class _Runner:
    def __init__(self, request: Request, hints: Hints, cancel: threading.Event,
                 progress: Callable[[str, float], None], budget: Callable[[], int]) -> None:
        self.request, self.hints, self.cancel = request, hints, cancel
        self.progress, self.budget = progress, budget
        self.source: Source | None = None
        self.shot_starts = np.array([s.start for s in hints.shots], dtype=np.float64)
        self.title_luma = float(hints.profile.get("brightness") or 0.3)

    # ---- helpers
    def check(self) -> None:
        if self.cancel.is_set():
            raise Cancelled

    def shot_of(self, t: float) -> int:
        if not len(self.shot_starts):
            return -1
        return int(np.searchsorted(self.shot_starts, t, side="right") - 1)

    def near_transition(self, t: float) -> bool:
        index = self.shot_of(t)
        if index < 0:
            return False
        shot = self.hints.shots[index]
        if t - shot.start < 0.35 or shot.end - t < 0.35:
            return True
        return shot.kind in ("fade", "dissolve") and t - shot.start < 1.2

    def span(self) -> tuple[float, float]:
        duration = self.source.duration
        if self.request.scene:
            start, end = self.request.scene
            lo, hi = max(0.0, start - 12.0), min(duration, end + 12.0)
        else:
            # Leave out studio logos and the end crawl. The crawl is usually the last few minutes.
            lo = min(duration * 0.03, 150.0)
            hi = duration - max(min(duration * 0.07, 480.0), 60.0 if duration > 1200 else duration * 0.05)
        if self.request.limit is not None:
            hi = min(hi, self.request.limit)
        return lo, max(lo + 1.0, hi)

    def decode_many(self, times: list[float], width: int) -> list[tuple[float, np.ndarray | None]]:
        results: list[tuple[float, np.ndarray | None]] = []
        index = 0
        while index < len(times):
            self.check()
            workers = max(1, self.budget())
            batch = times[index:index + workers * 2]
            threads = 1 if workers == 1 else 2
            with ThreadPoolExecutor(workers) as pool:
                results.extend(zip(batch, pool.map(lambda t: decode(self.source, t, width, threads=threads), batch)))
            index += len(batch)
            if workers == 1:
                clock.sleep(0.05)  # playing: leave the decoder and the disk to the film
            yield_ = len(results) / max(1, len(times))
            self.on_decoded(yield_)
        return results

    def on_decoded(self, share: float) -> None:
        pass

    # ---- passes
    def scout(self) -> list[Candidate]:
        lo, hi = self.span()
        depth = self.request.depth
        if self.request.scene:
            times = set()
            for shot in self.hints.shots:
                if shot.end > lo and shot.start < hi and shot.end - shot.start > 0.8:
                    times.add(round((shot.start + shot.end) / 2, 2))
            grid = 0.75 if depth == 0 else 0.4
            times.update(round(t, 2) for t in np.arange(lo + 0.3, hi, grid))
            # Favour the moment the viewer chose: keep every sample near it, thin out the rest.
            centre = (self.request.scene[0] + self.request.scene[1]) / 2
            ordered = sorted(times, key=lambda t: abs(t - centre))[: 48 if depth == 0 else 96]
            return [Candidate(t, shot=self.shot_of(t)) for t in sorted(ordered) if not self.near_transition(t)]

        indexed = [f for f in (*self.hints.timeline, *self.hints.frames) if lo <= f.time <= hi]
        budget = 64 if depth == 0 else 140
        if len(indexed) >= 40:
            return self.scout_index(indexed, lo, hi, budget)
        count = budget
        if self.hints.shots:
            shots = [s for s in self.hints.shots if s.start >= lo and s.end <= hi and s.end - s.start >= 1.0]
            bins = np.linspace(lo, hi, count + 1)
            picks = []
            for a, b in zip(bins[:-1], bins[1:]):
                inside = [s for s in shots if a <= (s.start + s.end) / 2 < b]
                if inside:
                    # Longer shots are more often composed moments than cutaways.
                    shot = max(inside, key=lambda s: s.end - s.start)
                    picks.append((shot.start + shot.end) / 2 + depth * 0.37 * (shot.end - shot.start) * 0.5)
            times = picks
        else:
            offset = 0.5 if depth == 0 else 0.25 + 0.5 * (depth % 2)
            times = list(lo + (np.arange(count) + offset) * (hi - lo) / count)
        return [Candidate(t, shot=self.shot_of(t)) for t in times if not self.near_transition(t)]

    def scout_index(self, indexed, lo: float, hi: float, budget: int) -> list[Candidate]:
        """Score Somnium's small indexed pictures and keep the most promising, spread over the title."""
        sample = [f for f in indexed if not self.near_transition(f.time)]
        if len(sample) > PRESCOUT_LIMIT:
            # A dense index: keep the indexed picture Somnium rated best in each stretch of the title.
            slots: dict[int, object] = {}
            for frame in sample:
                slot = int((frame.time - lo) / max(1e-6, hi - lo) * PRESCOUT_LIMIT)
                if slot not in slots or getattr(frame, "appeal", 0.0) > getattr(slots[slot], "appeal", 0.0):
                    slots[slot] = frame
            sample = sorted(slots.values(), key=lambda f: f.time)
        pictures = []
        for n, frame in enumerate(sample):
            if n % 40 == 0:
                self.check()
                self.progress("Looking through Somnium's index", 0.25 * n / max(1, len(sample)))
            rgb = read_jpeg(frame.path)
            if rgb is not None:
                pictures.append((frame, rgb))
        if not pictures:
            return []
        bounds = picture_bounds([rgb for _, rgb in pictures[:: max(1, len(pictures) // 60)]])
        scored: list[Candidate] = []
        for n, (frame, rgb) in enumerate(pictures):
            if n % 60 == 0:
                self.check()
            look = measure(rgb, bounds, full=False, map_height=64)
            reason, _ = judge(look, self.title_luma)
            if reason:
                continue
            strength, _ = image_strength(look)
            crop = best_crop(look, self.request.fmt)
            if crop is None:
                continue
            candidate = Candidate(frame.time, shot=self.shot_of(frame.time), source="index")
            candidate.prescore = 0.5 * strength + 0.5 * crop.score + 0.15 * float(getattr(frame, "appeal", 0.0))
            scored.append(candidate)
        # Keep the best of each stretch of the title so a strong last act does not crowd out the rest,
        # then fill up with the best of the remainder.
        scored.sort(key=lambda c: -c.prescore)
        bins = max(8, budget // 3)
        kept, seen_bins, seen_shots = [], set(), set()
        for candidate in scored:
            slot = int((candidate.time - lo) / max(1e-6, hi - lo) * bins)
            if slot in seen_bins or candidate.shot in seen_shots and candidate.shot >= 0:
                continue
            seen_bins.add(slot)
            seen_shots.add(candidate.shot)
            kept.append(candidate)
        for candidate in scored:
            if len(kept) >= budget:
                break
            if candidate not in kept and not (candidate.shot >= 0 and candidate.shot in seen_shots):
                kept.append(candidate)
                seen_shots.add(candidate.shot)
        if self.request.depth:
            # Scanning more: also look between the indexed pictures, at shot midpoints never sampled.
            extra = [s for s in self.hints.shots if lo <= s.start and s.end <= hi and s.end - s.start > 1.5
                     and s.index not in seen_shots]
            step = max(1, len(extra) // 60)
            kept.extend(Candidate((s.start + s.end) / 2, shot=s.index) for s in extra[::step])
        return sorted(kept[: budget + 60], key=lambda c: c.time)

    def verify(self, candidates: list[Candidate], start: float, share: float) -> tuple[list[Candidate], tuple]:
        def report(fraction: float) -> None:
            self.progress("Examining frames from the original video", start + share * fraction)

        self.on_decoded = report
        decoded = self.decode_many([c.time for c in candidates], ANALYSIS_WIDTH)
        pictures = {t: rgb for t, rgb in decoded if rgb is not None}
        bounds = picture_bounds(list(pictures.values())[:: max(1, len(pictures) // 50)])
        looks = []
        for candidate in candidates:
            self.check()
            rgb = pictures.get(candidate.time)
            if rgb is None:
                candidate.reject = "could not be decoded"
                continue
            candidate.look = measure(rgb, bounds)
            candidate.picture = rgb
            looks.append(candidate.look)
        blurs = [look.stats["blur"] for look in looks]
        title_sharp = float(np.median(blurs)) if blurs else None
        means = [look.stats["mean"] for look in looks]
        if means and not self.hints.profile.get("brightness"):
            self.title_luma = float(np.median(means))
        typical = {"mean": float(np.median(means)) if means else 0.3,
                   "colourful": float(np.median([lk.stats["colourful"] for lk in looks])) if looks else 0.15}
        for candidate in candidates:
            if candidate.look is None:
                continue
            self.evaluate(candidate, title_sharp, typical)
        return candidates, (bounds, title_sharp, typical)

    def evaluate(self, candidate: Candidate, title_sharp, typical) -> None:
        reason, tech = judge(candidate.look, self.title_luma, title_sharp)
        candidate.tech_score = tech
        if reason:
            candidate.reject = reason
            return
        crop = best_crop(candidate.look, self.request.fmt, self.min_scale())
        if crop is None or crop.parts["cut"] > 2.2:
            candidate.reject = "no clean crop for this format"
            return
        candidate.crop = crop
        candidate.image_score, _ = image_strength(candidate.look, typical)
        candidate.character = character(candidate.look, crop)
        candidate.reject = ""
        candidate.score = 0.42 * candidate.image_score + 0.43 * crop.score + 0.15 * tech + 0.05 * candidate.semantic
        if crop.score < 0.18:
            candidate.reject = "weak framing for this format"

    def min_scale(self) -> float:
        """How far the crop may zoom in before the source runs out of real pixels."""
        source = self.source
        if self.request.fmt == POSTER:
            full_h = source.height if source.aspect >= 2 / 3 else source.width * 1.5
            return max(0.72, min(1.0, 640 / max(1, full_h)))
        full_w = source.width if source.aspect <= 16 / 9 else source.height * 16 / 9
        return max(0.72, min(1.0, 1280 / max(1, full_w)))

    def refine(self, chosen: list[Candidate], context) -> list[Candidate]:
        """Try instants around each pick within its shot and keep the strongest (sharpest, best framed)."""
        bounds, title_sharp, typical = context
        jobs = []
        for candidate in chosen:
            index = candidate.shot
            lo, hi = candidate.time - 0.9, candidate.time + 0.9
            if 0 <= index < len(self.hints.shots):
                shot = self.hints.shots[index]
                lo, hi = max(lo, shot.start + 0.35), min(hi, shot.end - 0.35)
            for offset in (-0.6, -0.3, 0.3, 0.6):
                t = candidate.time + offset
                if lo <= t <= hi:
                    jobs.append((candidate, round(t, 3)))
        decoded = dict(self.decode_many([t for _, t in jobs], ANALYSIS_WIDTH))
        improved = []
        for candidate in chosen:
            best = candidate
            for owner, t in jobs:
                if owner is not candidate or decoded.get(t) is None:
                    continue
                trial = Candidate(t, measure(decoded[t], bounds), shot=candidate.shot, embedding=candidate.embedding,
                                  picture=decoded[t], semantic=candidate.semantic)
                self.evaluate(trial, title_sharp, typical)
                if not trial.reject and trial.score > best.score + 0.01:
                    best = trial
            improved.append(best)
        return improved

    def attach_embeddings(self, candidates: list[Candidate]) -> None:
        if not self.hints.embeddings:
            return
        times = np.array([t for t, _ in self.hints.embeddings])
        for candidate in candidates:
            index = int(np.argmin(np.abs(times - candidate.time)))
            if abs(times[index] - candidate.time) <= 4.0:
                candidate.embedding = self.hints.embeddings[index][1]

    def consult(self, pool: list[Candidate], bounds) -> None:
        """Ask the semantic judge about the strongest frames, cropped as they would be used.

        Its opinion is relative (a z-score within this title) and only nudges the ranking; its embeddings of the
        crops replace the nearest indexed embeddings for judging variety.
        """
        shortlist = sorted((c for c in pool if not c.reject and c.picture is not None), key=lambda c: -c.score)[:28]
        if len(shortlist) < 4:
            return
        crops = [crop_picture(c.picture, bounds, c.crop.rect) for c in shortlist]
        try:
            vectors = self.hints.judge.embed(crops, self.cancel)
            appeal = self.hints.judge.appeal(vectors)
        except Cancelled:
            raise
        except Exception:  # the optional model failing must never stop a poster
            return
        spread = float(appeal.std()) or 1.0
        for candidate, vector, value in zip(shortlist, vectors, appeal, strict=True):
            candidate.embedding = vector
            candidate.semantic = float(np.clip((value - appeal.mean()) / spread, -2.0, 2.0))
            candidate.score += 0.05 * candidate.semantic

    def pick(self, candidate: Candidate, bounds) -> Pick:
        source = self.source
        left, top, right, bottom = bounds
        pw, ph = (right - left) * source.width, (bottom - top) * source.height
        x, y, w, h = candidate.crop.rect
        aspect = ASPECTS[self.request.fmt]
        cw = int(round(w * pw / 2)) * 2
        ch = int(round(cw / aspect / 2)) * 2
        if ch > ph:
            ch = int(ph) // 2 * 2
            cw = int(round(ch * aspect / 2)) * 2
        cx = int(round(left * source.width + x * pw))
        cy = int(round(top * source.height + y * ph))
        cx = max(0, min(source.width - cw, cx))
        cy = max(0, min(source.height - ch, cy))
        return Pick(candidate.time, (cx, cy, cw, ch), candidate.score, candidate.crop.zone, candidate.character,
                    candidate.look.stats, {**candidate.crop.parts, "image": candidate.image_score,
                                           "tech": candidate.tech_score})


def crop_picture(rgb: np.ndarray, bounds, rect) -> np.ndarray:
    """Cut a crop (fractions of the picture area) out of a whole decoded frame."""
    h, w = rgb.shape[:2]
    left, top, right, bottom = bounds
    x0 = left * w + rect[0] * (right - left) * w
    y0 = top * h + rect[1] * (bottom - top) * h
    x1 = x0 + rect[2] * (right - left) * w
    y1 = y0 + rect[3] * (bottom - top) * h
    return np.ascontiguousarray(rgb[int(round(y0)):int(round(y1)), int(round(x0)):int(round(x1))])


class SemanticJudge:
    """Somnium's local CLIP model (when installed) as a second opinion on what a frame communicates.

    Appeal is the image's similarity to descriptions of strong photography minus its similarity to descriptions
    of weak snapshots. The text side never changes, so it is computed once and kept beside the model.
    """

    POSITIVE = ("a striking, beautifully composed cinematic film still",
                "an award-winning photograph with dramatic lighting",
                "an iconic image from a classic movie")
    NEGATIVE = ("a dull, badly framed screenshot",
                "a blurry snapshot of an ordinary room",
                "a cluttered frame from a television show")
    CACHE = "poster-prompts-v1.npy"

    def __init__(self, directory, scratch) -> None:
        from pathlib import Path

        self.directory, self.scratch = Path(directory), Path(scratch)
        self._prompts: np.ndarray | None = None

    def embed(self, images: list[np.ndarray], cancel: threading.Event) -> np.ndarray:
        from PyQt6.QtGui import QImage

        from . import clip

        self.scratch.mkdir(parents=True, exist_ok=True)
        paths = []
        for n, image in enumerate(images):
            image = np.ascontiguousarray(image)
            path = self.scratch / f"crop-{n}.jpg"
            QImage(image.data, image.shape[1], image.shape[0], image.shape[1] * 3,
                   QImage.Format.Format_RGB888).save(str(path), "JPEG", 92)
            paths.append(str(path))
        try:
            data = clip.encode(self.directory, "image", paths, cancel, 2)
        except Exception:
            if cancel.is_set():
                raise Cancelled from None
            raise
        finally:
            for path in paths:
                try:
                    os.unlink(path)
                except OSError:
                    pass
        return np.frombuffer(data, "<f2").astype(np.float32).reshape(len(images), clip.DIMENSIONS)

    def prompts(self, cancel: threading.Event) -> np.ndarray:
        if self._prompts is None:
            from . import clip

            cache = self.directory / self.CACHE
            try:
                self._prompts = np.load(cache)
            except (OSError, ValueError):
                vectors = [np.frombuffer(clip.encode(self.directory, "text", text, cancel), "<f2").astype(np.float32)
                           for text in (*self.POSITIVE, *self.NEGATIVE)]
                self._prompts = np.stack(vectors)
                try:
                    np.save(cache, self._prompts)
                except OSError:
                    pass
        return self._prompts

    def appeal(self, vectors: np.ndarray, cancel: threading.Event | None = None) -> np.ndarray:
        prompts = self.prompts(cancel or threading.Event())
        split = len(self.POSITIVE)
        return (vectors @ prompts[:split].T).mean(1) - (vectors @ prompts[split:].T).mean(1)


def generate(request: Request, hints: Hints, cancel: threading.Event | None = None,
             progress: Callable[[str, float], None] | None = None, budget: Callable[[], int] | None = None,
             previous: Outcome | None = None) -> Outcome:
    """Find, judge, frame and choose poster artwork for ``request``.

    With ``previous`` (an earlier outcome for the same title and format) another selection is drawn from the
    frames already judged, avoiding everything shown so far; the title is scanned again only if too little is left.
    """
    cancel = cancel or threading.Event()
    progress = progress or (lambda _text, _share: None)
    runner = _Runner(request, hints, cancel, progress, budget or (lambda: 3))
    source = previous.source if previous else probe(request.path)
    if source is None or source.duration <= 0:
        return Outcome(None, [], message="This video could not be read.")
    runner.source = source

    if previous is not None and request.depth == 0:
        pool, bounds, shown = previous.pool, previous.bounds, list(previous.shown)
        examined, rejected = previous.examined, dict(previous.rejected)
        context = None
    else:
        progress("Scouting the title", 0.0)
        candidates = runner.scout()
        runner.check()
        if not candidates:
            return Outcome(source, [], message="There is nothing to examine in this part of the video.")
        candidates, context = runner.verify(candidates, 0.25 if candidates[0].source == "index" else 0.05, 0.55)
        bounds = context[0]
        pool = [c for c in candidates if c.look is not None]
        shown = list(previous.shown) if previous else []
        if previous:
            pool += [c for c in previous.pool if all(abs(c.time - p.time) > 0.5 for p in pool)]
        examined = len(candidates) + (previous.examined if previous else 0)
        rejected = {}
        for c in candidates:
            if c.reject:
                rejected[c.reject] = rejected.get(c.reject, 0) + 1

    runner.attach_embeddings(pool)
    if context is not None and hints.judge is not None:
        progress("Comparing what the frames show", 0.80)
        runner.consult(pool, bounds)
    progress("Choosing distinct compositions", 0.82)
    available = [c for c in pool if not c.reject and all(abs(c.time - s.time) > 3.0 and
                                                         (c.shot < 0 or c.shot != s.shot) for s in shown)]
    count = request.count
    chosen = diversify(available, count, FLOOR, shown)
    if context is not None and chosen:
        progress("Finding the sharpest instant", 0.86)
        chosen = runner.refine(chosen, context)
    strong = [c for c in chosen if c.score >= STRONG]
    # Be selective: when there are enough strong results, drop the weak ones rather than pad the gallery.
    if len(strong) >= 3:
        chosen = [c for c in chosen if c.score >= max(STRONG, chosen[0].score - 0.16)] or strong
    scarce = len(chosen) < 3
    if scarce:
        # Show the best of what exists, clearly marked, rather than nothing.
        fallback = diversify(available, 3, 0.25, shown)
        chosen = chosen + [c for c in fallback if c not in chosen][: 3 - len(chosen)]
    chosen.sort(key=lambda c: -c.score)

    picks = []
    for n, candidate in enumerate(chosen):
        runner.check()
        progress("Decoding the chosen frames at full resolution", 0.9 + 0.1 * n / max(1, len(chosen)))
        pick = runner.pick(candidate, bounds)
        pick.image = decode(source, pick.time, crop=pick.crop, threads=2 if runner.budget() > 1 else 1)
        if pick.image is not None:
            picks.append(pick)
    progress("Done", 1.0)
    message = ""
    undecodable = rejected.get("could not be decoded", 0)
    if not picks and undecodable and undecodable >= examined * 0.8:
        message = ("This part of the video could not be decoded; the file looks damaged here. "
                   "Try another scene or the whole title.")
    elif scarce:
        message = ("Few frames here hold up on their own. Scan more of the title, or start from a scene you choose "
                   "in Scene Explorer.") if not request.scene else (
                   "This scene has few frames that hold up on their own. Scan it more closely or try a nearby scene.")
    return Outcome(source, picks, examined, rejected, scarce, message, pool, bounds, shown + chosen)


# ---------------------------------------------------------------------------------------------------------------
# metadata and sizes
# ---------------------------------------------------------------------------------------------------------------


_NOISE = re.compile(r"\s*\b(?:480|576|720|1080|2160)p?\b\s*$|\s*\b(?:4k|uhd)\b\s*$", re.IGNORECASE)


def clean_title(title: str) -> str:
    """The title as it should be set: release-name leftovers such as a trailing "1080" removed."""
    cleaned = title.strip()
    while True:
        shorter = _NOISE.sub("", cleaned).strip()
        if shorter == cleaned or not shorter:
            return cleaned
        cleaned = shorter


def export_sizes(fmt: str, crop: tuple[int, int, int, int]) -> list[tuple[int, int, str]]:
    """Sizes offered for a crop, each with an honest note on how far the source is stretched."""
    _, _, w, h = crop
    options = [(w, h, "Native resolution")]
    for width, height in (POSTER_SIZES if fmt == POSTER else DESKTOP_SIZES):
        factor = width / w
        if factor <= 1.02:
            note = "Downscaled from the source" if factor < 0.98 else "Native resolution"
        elif factor <= 3.2:
            note = f"Upscaled {factor:.1f}× from {w} × {h}"
        else:
            continue
        options.append((width, height, note))
    unique, seen = [], set()
    for width, height, note in options:
        if (width, height) not in seen:
            seen.add((width, height))
            unique.append((width, height, note))
    return unique
