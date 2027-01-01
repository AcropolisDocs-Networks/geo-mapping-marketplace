"""display.said_areas: the data's own areas a caption names (5.32.0).

A stop of a tour said "58% in Wildwood-The Villages, 41% in Punta Gorda": both are metropolitan areas of the data, neither was named on the map or marked, and
nothing said so, because only the names the map draws were looked for in the line.

    find(plan, crs, line)     [Area] the areas of the data the line names, each with the words it is named by, in the display CRS
    names(areas, font, ...)   those areas' names as pictures a video places with the map's own
    outline(pic, areas, ...)  a line round each on one frame
"""
from __future__ import annotations

import re
from dataclasses import dataclass

import geom as gk
import limits

NAME_COLUMN = re.compile(r"^(name|namelsad|title|label|metro|county|town|city|district|municipality|region|state|area|country|admin|nom|nombre|navn|namn|nimi)", re.I)
WHERE_COLUMN = re.compile(r"^(county|region|state|country|admin|province|district|metro)", re.I)      # what an area lies in, more often than what it is called
CLOSE_PX = limits.get("said_area_close_px")
EDGE_PX = limits.get("said_area_edge_px")             # at 1920 px across
TEXT_PX = limits.get("said_area_text_px")


@dataclass(frozen=True)
class Area:
    said: str
    shape: object


def _parts(value: str) -> list[str]:
    """What an area may be called: its name without what follows a comma, then each place it joins ("Phoenix-Mesa-Chandler, AZ")."""
    whole = str(value).split(",")[0].strip()
    return [whole, *[p.strip() for p in re.split(r"\s*[-\u2013/]\s*", whole) if p.strip() and p.strip() != whole]]


def _name_columns(g) -> list[str]:
    """The columns that may hold what the areas are called: those that say so, and any other of words that tell every area from the next. Where they lie
    comes last: "Florida: Fakahatchee Strand" is said of the park, and the park was labelled Florida."""
    def tells(c):
        v = g[c].dropna()
        return len(v) == len(g) and all(isinstance(x, str) for x in v) and v.nunique() == len(g)
    cols = [c for c in g.columns if c != g.geometry.name and (NAME_COLUMN.match(str(c)) or tells(c))]
    return sorted(cols, key=lambda c: bool(WHERE_COLUMN.match(str(c))))


def find(plan, crs, line: str) -> list[Area]:
    import views_anim as va
    out: list[Area] = []
    for l in getattr(plan, "layers", []) or []:
        g = getattr(l, "gdf", None)
        if getattr(l, "kind", None) != "polygon" or getattr(l, "role", None) == "context" or g is None or not 0 < len(g) <= limits.get("said_areas_features_max"):
            continue
        for col in _name_columns(g):
            hit: dict = {}
            for i, v in enumerate(g[col]):
                if not isinstance(v, str) or not v.strip():
                    continue
                parts = _parts(v)
                k = next((k for k, p in enumerate(parts) if len(p) > 2 and va._says(line, p)), None)
                if k is not None and (parts[k] not in hit or k < hit[parts[k]][0]):          # the area called so, before one that only holds the place
                    hit[parts[k]] = (k, i)
            whole = [p for p in hit if not any(p != q and re.search(rf"(?<!\w){re.escape(p)}(?!\w)", q) for q in hit)]      # "Wildwood" is said within "Wildwood-The Villages"
            if whole:
                got = gk.project(g.iloc[[hit[p][1] for p in whole]], crs)
                out += [Area(p, s) for p, s in zip(whole, got.geometry, strict=True) if s is not None and not s.is_empty]
                break
    kept, seen = [], set()
    for a in out:
        if a.said.casefold() not in seen:
            seen.add(a.said.casefold())
            kept.append(a)
    return kept[: int(limits.get("said_areas_max"))]


def beside(a: Area, w: float, h: float, win: tuple, scale: float, taken: list[tuple]) -> tuple[float, float]:
    """Where a name of w x h px goes from its area's place at a stop: on the area where it fits there, else beside it, on the side with the fewest names
    under it. A name over an area smaller than itself hid the area it marks. `scale`: px a map unit; `taken`: the names there, in px."""
    import shapely
    at = shapely.point_on_surface(max(shapely.get_parts(a.shape), key=lambda q: q.area))
    x0, y0, x1, y1 = a.shape.bounds
    px, py = (at.x - win[0]) * scale, (win[3] - at.y) * scale
    left, right, top, foot = (x0 - at.x) * scale, (x1 - at.x) * scale, (at.y - y1) * scale, (at.y - y0) * scale
    if right - left >= w and foot - top >= h:
        return -w / 2, -h / 2
    gap = 0.3 * h
    spots = [(right + gap, -h / 2), (left - gap - w, -h / 2), (-w / 2, foot + gap / 2), (-w / 2, top - gap / 2 - h)]
    frame = ((win[2] - win[0]) * scale, (win[3] - win[1]) * scale)

    def cost(s):
        bx, by = px + s[0], py + s[1]
        off = bx < 0 or by < 0 or bx + w > frame[0] or by + h > frame[1]
        return off, sum(max(0.0, min(bx + w, t[2]) - max(bx, t[0])) * max(0.0, min(by + h, t[3]) - max(by, t[1])) for t in taken), spots.index(s)
    return min(spots, key=cost)


def names(areas: list[Area], font, tokens: dict, width: int, win: tuple | None = None, others: list[dict] | tuple = (), across: float = 0.0) -> list[dict]:
    """Each area's name as views_anim.name_sprites gives the map's own: a picture, its size, where it goes from its place. `win`: the stop's window, and
    `others` its other names, for a name that is larger than its area; `across`: the map's width in px."""
    import shapely
    import video_text
    from PIL import Image
    s = width / 1920
    f = font(max(12, int(TEXT_PX * s)))
    pad = max(2, int(round(3 * s)))
    out = []
    for a in areas:
        probe = video_text.pen(Image.new("RGBA", (4, 4)))
        w, h = int(probe.textlength(a.said, font=f)) + 2 * pad, int(float(f.size) * 1.3) + 2 * pad
        im = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        video_text.pen(im).text((w / 2, h / 2), a.said, font=f, fill=tokens["label"], anchor="mm", stroke_width=max(1, pad - 1), stroke_fill=tokens["background"])
        p = shapely.point_on_surface(max(shapely.get_parts(a.shape), key=lambda q: q.area))
        ox, oy = -w / 2, -h / 2
        if win is not None:
            scale = (across or width) / (win[2] - win[0])
            boxes = [((n["x"] - win[0]) * scale + n["ox"], (win[3] - n["y"]) * scale + n["oy"], (n["x"] - win[0]) * scale + n["ox"] + n["w"],
                      (win[3] - n["y"]) * scale + n["oy"] + n["h"]) for n in [*others, *out]]
            ox, oy = beside(a, w, h, win, scale, boxes)
        out.append({"text": a.said, "rgb": im.convert("RGB"), "a": im.getchannel("A"), "w": w, "h": h, "ox": ox, "oy": oy, "x": p.x, "y": p.y})
    return out


def edge(shape, win: tuple, scale: tuple, line: float, close: float):
    """The line's own course in px: round the outside of the area, so a small one keeps its colour inside it, with the notches and holes closed that
    are too fine for the line (a park of square-mile lots was a thicket of black)."""
    import shapely
    from shapely.affinity import affine_transform
    s = affine_transform(shapely.make_valid(shape), [scale[0], 0, 0, -scale[1], -win[0] * scale[0], win[3] * scale[1]])
    return shapely.simplify(shapely.buffer(shapely.buffer(s, close, quad_segs=3), line / 2 + 1 - close, quad_segs=3), 0.5)


def outline(pic, areas: list[Area], win: tuple, tokens: dict, width: int):
    """The frame with a line round each of the areas."""
    import shapely
    import video_text
    out = pic.convert("RGB")
    d = video_text.pen(out)
    w, h = out.size
    sx, sy = w / (win[2] - win[0]), h / (win[3] - win[1])
    lw = max(2, int(round(EDGE_PX * width / 1920)))
    edges = {id(a): edge(a.shape, win, (sx, sy), lw, CLOSE_PX * width / 1920) for a in areas}
    for ink, k in ((tokens["background"], lw + 2), (tokens["label"], lw)):
        for a in areas:
            for p in shapely.get_parts(edges[id(a)]):
                if p.geom_type == "Polygon":
                    d.line(list(p.exterior.coords), fill=ink, width=k, joint="curve")
    return out
