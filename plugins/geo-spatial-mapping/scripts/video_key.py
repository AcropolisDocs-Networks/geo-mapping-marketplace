"""video_key: the key a video lays over its frames when the picture under it carries none (a page's flight).

    rows_of(blocks)                    the rows to draw, from the key a page hands over as data (webmap_key.export_legend)
    density_rows(title, ...)           the rows of a density surface that a video alone draws (heat_anim)
    panel(rows, tokens, height, ...)   the key as one picture, for a video that finds its place itself
    draw(img, rows, tokens, ...)       the key drawn bottom right on one frame

The entries, their order and their swatches are the page's (display.key, legend_draw.swatch); here they are laid out and, when a frame has no
room for them all, thinned: a layer with many classes keeps its first and its last, so every layer keeps a row. Videos made from the print
map (an atlas in time, a tour, events) carry the sheet's own key and need none of this.
"""
from __future__ import annotations

import io
import re

import limits
import svg_draw as sd
import video_text
from legend import IMAGE_MM_PER_PX
from display.key import reads_miles, smoothed_words  # noqa: F401 - reads_miles is the videos' too

TITLE, SWATCH, RAMP, GRID, PICTURE, NOTE, GAP = "title", "swatch", "ramp", "grid", "picture", "note", "gap"


def rows_of(blocks: list[dict]) -> list[dict]:
    """[{"as", "label", ...}]: a heading for a layer of several rows, then its rows. At most `video_key_rows` rows, headings apart."""
    most, groups = int(limits.get("video_key_rows")), []
    for b in blocks or []:
        if not isinstance(b, dict):
            continue
        title, items = str(b.get("title") or "").strip(), [it for it in b.get("items") or [] if isinstance(it, dict)]
        if b.get("stops"):
            ends = [str(it.get("label") or "") for it in items]
            rows = [{"as": RAMP, "label": "", "stops": list(b["stops"]), "low": ends[0] if ends else "low", "high": ends[-1] if ends else "high", "opacity": float(b.get("opacity") or 1.0)}]
        elif b.get("cells"):
            rows = [{"as": GRID, "label": "", "cells": b["cells"], "x": str(b.get("x_title") or ""), "y": str(b.get("y_title") or "")}]
        else:
            rows = [{"as": SWATCH, "label": str(it.get("label") or title), "svg": it["sw"]} for it in items if it.get("sw")]
            rows += [{"as": PICTURE, "label": str(it.get("label") or ""), "href": it["href"]} for it in items if it.get("href") and not it.get("sw")]
        if rows:
            groups.append((title if len(rows) > 1 or rows[0]["as"] in (RAMP, GRID) else "", rows))
    while sum(len(r) for _t, r in groups) > most:
        big = max(range(len(groups)), key=lambda i: len(groups[i][1]))
        title, rows = groups[big]
        if len(rows) <= 2:
            break
        groups[big] = title, [rows[0], rows[-1]]
    out: list[dict] = []
    left, headed = most, False
    for title, rows in groups:
        rows = [r for r in rows if r not in out][:left]
        if rows:
            heading = [{"as": TITLE, "label": title}] if title and title != rows[0]["label"] else []
            if headed and not heading:
                out.append({"as": GAP, "label": ""})         # a layer of one row under another's heading read as one of its classes
            out += heading + rows
            left, headed = left - len(rows), bool(heading)
    return out


WATER_LOOKS_LIKE = limits.get("key_water_like_max")       # delta E: a colour of the key a reader could take the page's water for


def with_water(rows: list[dict], tokens: dict, drawn: bool) -> list[dict]:
    """The key with a row for the page's lakes and sea, when they are drawn and one of the key's own colours is near theirs: a lake among glaciers was
    a pale blue patch like them, and nothing said which was which."""
    import colorlib as cl
    water = str(tokens.get("water") or "")
    inks = {c for r in rows if r["as"] == SWATCH for c in re.findall(r'data-color="(#[0-9a-fA-F]{6})"', str(r.get("svg") or ""))}
    if not drawn or not water.startswith("#") or not any(cl.delta_e(water, c) < WATER_LOOKS_LIKE for c in inks) or any("water" in r["label"].lower() for r in rows):
        return rows
    edge = tokens.get("legend_frame") or tokens.get("label")
    px = IMAGE_MM_PER_PX
    svg = sd.svg_doc(22 * px, 13 * px, f'<g transform="scale({px:.4f})"><rect x="0.5" y="0.5" width="21" height="12" fill="{water}" '
                                                       f'stroke="{edge}" data-color="{water}"/></g>')      # as large as the page's own swatches
    return [*rows, {"as": GAP, "label": ""}, {"as": SWATCH, "label": "Water", "svg": svg}]


def density_rows(title: str, stops: list[str], ends: tuple[str, str] | None, metres: float, miles: bool = False) -> list[dict]:
    """The key of a density surface: its colours as the frames show them, what the two ends are, and how far a point's weight is spread."""
    low, high = ends or ("Fewer", "More")
    return [{"as": TITLE, "label": f"{title}: density"}, {"as": RAMP, "label": "", "stops": list(stops), "low": low, "high": high, "opacity": 1.0},
            {"as": NOTE, "label": smoothed_words(metres, miles)}]


_PICTURES: dict = {}


def _picture(row: dict, k: float):
    """A swatch as an image `k` frame pixels to the page's pixel, kept for the frames after this one."""
    import map_export
    from PIL import Image
    kept = row["svg"], round(k, 3)
    if kept not in _PICTURES:
        def mm(m):                                           # the page's swatches are sized in CSS pixels
            return f'width="{float(m[1]) * 25.4 / 96:.4f}mm" height="{float(m[2]) * 25.4 / 96:.4f}mm"'
        svg = re.sub(r'width="([\d.]+)" height="([\d.]+)"', mm, row["svg"], count=1)
        dpi = max(96 * k, map_export.MIN_DPI)                # a draft's frames are half the size, below what the rasterizer draws
        pic = Image.open(io.BytesIO(map_export.rasterize(map_export.to_pdf_bytes(svg), dpi, svg, alpha=True))).convert("RGBA")
        _PICTURES[kept] = pic if dpi <= 96 * k else pic.resize((max(1, round(pic.width * 96 * k / dpi)), max(1, round(pic.height * 96 * k / dpi))), Image.LANCZOS)
    return _PICTURES[kept]


def _rgb(color, a: int = 255) -> tuple:
    h = str(color).lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4)) + (a,)


def panel(rows: list[dict], tokens: dict, height: int, *, face: str, face_bold: str, room_px: tuple[int, int] | None = None):
    """The key as one RGBA picture for frames `height` pixels tall; `room_px` is the frame it must fit in."""
    import base64

    import colorlib as cl
    from PIL import Image, ImageFont
    H = int(height)
    W = int((room_px or (H * 16 / 9, H))[0])
    k = H / 720.0
    size = max(10, int(15 * k))
    f, fb = ImageFont.truetype(face, size), ImageFont.truetype(face_bold, size)
    d = video_text.pen(Image.new("RGBA", (1, 1)))
    ink, ground = _rgb(tokens["label"]), _rgb(tokens.get("legend_bg") or tokens["background"], 215)
    lh, gap, bar, cell = int(size * 1.45), int(8 * k), int(120 * k), int(14 * k)
    laid, icon = [], 0
    for r in rows:
        pic = None
        if r["as"] == SWATCH:
            pic = _picture(r, 1.15 * k)
        elif r["as"] == PICTURE and str(r["href"]).startswith("data:image/"):
            pic = Image.open(io.BytesIO(base64.b64decode(r["href"].split(",", 1)[1]))).convert("RGBA")
            pic.thumbnail((int(W * 0.25), int(H * 0.4)))
        laid.append((r, pic))
        icon = max(icon, pic.width if pic is not None and r["as"] == SWATCH else 0)

    def room(r, pic) -> tuple[int, int]:
        if r["as"] == GAP:
            return 0, int(lh * 0.4)
        words = d.textlength(r["label"], font=fb if r["as"] == TITLE else f)
        if r["as"] == RAMP:
            return max(bar, int(d.textlength(r["low"], font=f) + d.textlength(r["high"], font=f)) + gap), lh * 2
        if r["as"] == GRID:
            return max(cell * len(r["cells"]), int(max(d.textlength(f"\u2191 {r['y']}", font=f), d.textlength(f"{r['x']} \u2192", font=f)))), cell * len(r["cells"]) + 2 * lh
        if r["as"] == PICTURE:
            return (pic.width, pic.height) if pic is not None else (int(words), lh)
        return int(words) + (0 if r["as"] in (TITLE, NOTE) else icon + gap), max(lh, pic.height + int(4 * k) if pic is not None else 0)
    rooms = [room(r, p) for r, p in laid]
    pw, ph = max(w for w, _h in rooms) + int(24 * k), sum(h for _w, h in rooms) + int(14 * k)
    over = Image.new("RGBA", (int(pw), int(ph)), (0, 0, 0, 0))
    d = video_text.pen(over)
    x0, y = int(12 * k), int(7 * k)
    d.rounded_rectangle([0, 0, int(pw) - 1, int(ph) - 1], radius=int(6 * k), fill=ground)
    for (r, pic), (_w, h) in zip(laid, rooms, strict=True):
        if r["as"] == RAMP:
            n = len(r["stops"]) - 1
            wide = int(pw) - 2 * x0
            for i in range(wide):
                at = i / max(wide - 1, 1) * n
                j = min(int(at), n - 1) if n else 0
                c = cl.mix(r["stops"][j], r["stops"][min(j + 1, n)], at - j)
                d.line([x0 + i, y + int(4 * k), x0 + i, y + lh - int(4 * k)], fill=_rgb(c, int(255 * r["opacity"])))
            d.text((x0, y + lh), r["low"], font=f, fill=ink)
            d.text((x0 + wide, y + lh), r["high"], font=f, fill=ink, anchor="ra")
        elif r["as"] == GRID:
            d.text((x0, y), f"\u2191 {r['y']}", font=f, fill=ink)
            for j, line in enumerate(reversed(r["cells"])):
                for i, c in enumerate(line):
                    d.rectangle([x0 + i * cell, y + lh + j * cell, x0 + (i + 1) * cell - 1, y + lh + (j + 1) * cell - 1], fill=_rgb(c))
            d.text((x0, y + lh + cell * len(r["cells"])), f"{r['x']} \u2192", font=f, fill=ink)
        elif r["as"] == PICTURE and pic is not None:
            over.alpha_composite(pic, (x0, y))
        else:
            left = 0
            if pic is not None:
                over.alpha_composite(pic, (x0 + (icon - pic.width) // 2, y + (h - pic.height) // 2))
                left = icon + gap
            d.text((x0 + left, y + h // 2), r["label"], font=fb if r["as"] == TITLE else f, fill=ink, anchor="lm")
        y += h
    return over


def lay(img, pic, at: tuple[int, int]):
    """A frame with a key's picture on it."""
    from PIL import Image
    over = Image.new("RGBA", img.size, (0, 0, 0, 0))
    over.paste(pic, (int(at[0]), int(at[1])))
    return Image.alpha_composite(img.convert("RGBA"), over).convert(img.mode)


def draw(img, rows: list[dict], tokens: dict, *, face: str, face_bold: str, bottom_px: int = 0):
    """The key bottom right, above the credits band, in the overlay's faces."""
    if not rows:
        return img
    W, H = img.size
    pic = panel(rows, tokens, H, face=face, face_bold=face_bold, room_px=(W, H))
    return lay(img, pic, _corner(img.size, pic.size, bottom_px))


def _corner(size: tuple[int, int], pic: tuple[int, int], bottom_px: int) -> tuple[int, int]:
    W, H = size
    return W - int(18 * H / 720) - pic[0], H - int(bottom_px) - int(12 * H / 720) - pic[1]


def room(size: tuple[int, int], keys: list[list[dict]], tokens: dict, *, face: str, face_bold: str, bottom_px: int = 0) -> list[int] | None:
    """The room (px) the keys of a whole video take in their corner, the largest of them: the story line keeps clear of it in every frame, so it neither
    covers the last classes of a key nor moves when the key changes (5.29.0)."""
    pics = [panel(rows, tokens, size[1], face=face, face_bold=face_bold, room_px=size).size for rows in keys if rows]
    if not pics:
        return None
    x, y = _corner(size, (max(p[0] for p in pics), max(p[1] for p in pics)), bottom_px)
    return [x, y, size[0], size[1]]
