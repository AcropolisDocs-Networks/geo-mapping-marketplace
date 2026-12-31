"""The colour a reader sees at a place of the map under its pictures (a population grid, land cover): what a name's ink is chosen against."""
from __future__ import annotations

import colorlib
import geom as gk
import limits
import numpy as np

REACH_PX = int(limits.get("name_ground_reach_px"))


def colour(pictures: list, lon: float, lat: float, land: str) -> str | None:
    """The mean colour round a place of the topmost picture drawn there, over the map's land; None where no picture is."""
    for im in reversed(pictures):
        x, y = gk.transformer("EPSG:4326", im["crs"]).transform(lon, lat)
        if not (np.isfinite(x) and np.isfinite(y)):
            continue
        t = ~im["transform"]
        col, row = int(np.floor(t.a * x + t.b * y + t.c)), int(np.floor(t.d * x + t.e * y + t.f))
        px = im["rgba"]
        if not (0 <= row < px.shape[1] and 0 <= col < px.shape[2]):
            continue
        r = REACH_PX
        part = px[:, max(0, row - r):row + r + 1, max(0, col - r):col + r + 1].reshape(px.shape[0], -1).astype(float)
        seen = part[3] / 255.0 if len(part) > 3 else np.ones(part.shape[1])
        if seen.mean() < limits.get("name_ground_seen_min"):
            continue
        mean = (part[:3] * seen).sum(axis=1) / seen.sum()
        return colorlib.drawn_fill("#" + "".join(f"{int(round(v)):02X}" for v in mean), float(im.get("opacity", 1.0)) * float(seen.mean()), land)
    return None


def darker(pictures: list, lon: float, lat: float, own: str, land: str) -> str | None:
    """That colour where the ink `own` stands out less on it than on plain land; None where the name may keep its own."""
    seen = colour(pictures, lon, lat, land) if pictures else None
    return seen if seen and colorlib.contrast(own, seen) < colorlib.contrast(own, land) - 0.1 else None


def of(plan) -> list:
    """The pictures of the map's own data, in the order they are drawn."""
    return [l.raster["image"] for l in plan.layers if l.kind == "raster" and l.role not in ("context", "hillshade") and (l.raster or {}).get("image")
            and l.spec.get("visible", True) is not False]
