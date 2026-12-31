#!/usr/bin/env python3
"""video_text: the words of a video, a chart panel or a tour, set the same way everywhere: `pen(image)` in place of Pillow's own Draw.

Two things a picture library does not do by itself:

- A letter the face does not hold is drawn from the next face that holds it: the rest of the bundled Inter (Latin with every accent, Greek, Cyrillic), then
  the script's own Noto face where it was fetched. The map in the frame wrote the names of its places and the caption over it empty boxes. What no face
  here holds is kept in `missing()`, and the builder says so.
- Letters stand where the face puts them, to a quarter of a pixel. At caption size whole-pixel steps close the spaces between some words ("per100 sqmi").
"""
from __future__ import annotations

import functools
import math
import re
from pathlib import Path

import gmap_common as gc
from PIL import Image, ImageDraw, ImageFont
import limits  # noqa: E402

FINE = 4                      # a word is laid out and drawn at this many times its size, then reduced
SMALL = int(limits.get("video_text_whole_px_min"))   # px: above this a whole-pixel step is no longer seen, and a word is drawn as it is
_MISSING: set = set()


def missing() -> list[str]:
    """The letters asked for that no face here holds, since the last `forget`."""
    return sorted(_MISSING)


def forget() -> None:
    _MISSING.clear()


def findings() -> list[dict]:
    """The one finding of a video whose words have letters no face here holds; the letters are then forgotten."""
    if not _MISSING:
        return []
    import script_text
    scripts = sorted(script_text.scripts_in("".join(_MISSING)))
    keys = sorted({k for k in map(script_text.key_for, scripts) if k})
    lost = " ".join(missing()[:12])
    forget()
    return [{"id": "MAP-LOC-003", "severity": "WARN", "message": f"the words written over the video have letters no typeface here holds, and they are left out: {lost}",
             "fix": (f"doctor.py --fonts {','.join(keys)} fetches the typeface; then make the video again" if keys else "write the names in letters the brand's typeface has"),
             "detail": {"scripts": scripts, "letters": lost}}]


@functools.lru_cache(maxsize=256)
def _face(path: str, size: float):
    return ImageFont.truetype(path, size)


@functools.lru_cache(maxsize=64)
def _holds(path: str) -> frozenset:
    from fontTools.ttLib import TTFont
    with TTFont(path, lazy=True) as f:
        return frozenset(f.getBestCmap() or ())


@functools.lru_cache(maxsize=1)
def _inter_parts() -> tuple:
    """(file, letters) of each part of Inter the plugin bundles, the plain Latin first."""
    files = sorted((gc.plugin_root() / "assets" / "fonts" / "inter").glob("inter-*-wght-normal.woff2"), key=lambda p: ("-latin-wght" not in p.name, p.name))
    return tuple((str(p), _holds(str(p))) for p in files)


@functools.lru_cache(maxsize=64)
def inter_part(source: str, weight: int) -> str:
    """One part of the bundled Inter at a weight, as a file Pillow can read, kept in the work folder."""
    from fontTools.ttLib import TTFont
    from fontTools.varLib import instancer
    out = gc.workdir(create=True) / "fonts" / f"{Path(source).name.split('-wght')[0]}-{weight}.ttf"
    if not out.is_file():
        f = instancer.instantiateVariableFont(TTFont(source), {"wght": weight})
        f.flavor = None
        out.parent.mkdir(parents=True, exist_ok=True)
        f.save(str(out))
    return str(out)


def _weight(path: str) -> int:
    m = re.search(r"-(\d{3})\.ttf$", path)
    return int(m[1]) if m else 400


@functools.lru_cache(maxsize=4096)
def _file_for(ch: str, path: str) -> str | None:
    """The face that draws a letter: the one asked for, a part of Inter, the script's own; None when there is none here."""
    if ord(ch) in _holds(path) or not ch.isprintable() or ch.isspace():
        return path
    for p, held in _inter_parts():
        if ord(ch) in held:
            return inter_part(p, _weight(path))
    import script_text
    for sc in script_text.scripts_in(ch):
        key = script_text.key_for(sc)
        got = script_text.font_path(key) if key else None
        if got and ord(ch) in _holds(str(got)):
            return str(got)
    return None


@functools.lru_cache(maxsize=4096)
def runs(text: str, path: str) -> tuple:
    """((words, face file), ...) in reading order: neighbouring letters of one face together, a space with the words before it. A letter no face holds is left
    out and remembered."""
    out: list = []
    for ch in text:
        f = _file_for(ch, path)
        if f is None:
            _MISSING.add(ch)
            continue
        if out and (out[-1][1] == f or ch.isspace()):
            out[-1][0] += ch
        else:
            out.append([ch, f])
    return tuple((t, f) for t, f in out)


@functools.lru_cache(maxsize=4096)
def _width(text: str, path: str, size: float) -> float:
    return sum(_face(f, size * FINE).getlength(t) for t, f in runs(text, path)) / FINE


@functools.lru_cache(maxsize=2048)
def _picture(text: str, path: str, size: float, part: int, stroke: float):
    """(mask, left, up): the words as a mask reduced from FINE times their size, and how far its corner lies left of the start and above the baseline.
    `part` is the quarter pixel the words start at."""
    k = FINE
    fonts = [(t, _face(f, size * k)) for t, f in runs(text, path)]
    up = max([math.ceil(f.getmetrics()[0] / k) for _, f in fonts] or [1]) + 2 + math.ceil(stroke)
    down = max([math.ceil(f.getmetrics()[1] / k) for _, f in fonts] or [1]) + 2 + math.ceil(stroke)
    left = 2 + math.ceil(stroke) + math.ceil(size / 4)
    wide = math.ceil(sum(f.getlength(t) for t, f in fonts) / k) + 2 * left + 1
    big = Image.new("L", (wide * k, (up + down) * k), 0)
    d, x = ImageDraw.Draw(big), left * k + part * k / 4
    for t, f in fonts:
        d.text((x, up * k), t, font=f, fill=255, anchor="ls", stroke_width=round(stroke * k), stroke_fill=255)
        x += f.getlength(t)
    return big.reduce(k), left, up


class Pen(ImageDraw.ImageDraw):
    """Pillow's Draw with its words set as this module says."""

    def _own(self, text, font) -> bool:
        return isinstance(text, str) and "\n" not in text and bool(text) and isinstance(getattr(font, "path", None), str) and self.mode in ("RGB", "RGBA", "L")

    def textlength(self, text, font=None, **kw):
        return _width(text, font.path, font.size) if self._own(text, font) else super().textlength(text, font=font, **kw)

    def text(self, xy, text, fill=None, font=None, anchor=None, stroke_width=0, stroke_fill=None, **kw):
        whole = self._own(text, font) and len(runs(text, font.path)) == 1 and runs(text, font.path)[0] == (text, font.path)
        if not self._own(text, font) or (whole and font.size >= SMALL):
            return super().text(xy, text, fill=fill, font=font, anchor=anchor, stroke_width=stroke_width, stroke_fill=stroke_fill, **kw)
        across, down = (anchor or "la")
        x = xy[0] - {"l": 0.0, "m": 0.5, "r": 1.0}.get(across, 0.0) * _width(text, font.path, font.size)
        asc, desc = font.getmetrics()
        y = xy[1] + {"a": asc, "t": asc, "m": (asc - desc) / 2, "s": 0, "b": -desc, "d": -desc}.get(down, asc)
        q = round(x * 4)
        at, y = (q // 4, q % 4), round(y)
        for width, ink in ([(stroke_width, stroke_fill if stroke_fill is not None else fill)] if stroke_width else []) + [(0, fill)]:
            mask, left, up = _picture(text, font.path, float(font.size), at[1], float(width))
            self.bitmap((at[0] - left, y - up), mask, fill=ink)
        return None


def pen(image) -> Pen:
    """Pillow's Draw on this image, with its words set as a reader expects them."""
    return Pen(image)


def told_line(subtitle, mode: str, shown: bool, tl: dict | None) -> str | None:
    """The page's subtitle under a circling flight's title: that video has no story line of its own, and what the map tells was on no frame of it."""
    words = " ".join(str(subtitle or "").split())
    return words if words and shown and mode == "orbit" and not (tl or {}).get("story") else None
