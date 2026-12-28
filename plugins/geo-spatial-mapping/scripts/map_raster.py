#!/usr/bin/env python3
"""map_raster: raster and terrain on the map (M12 integration). The plan-time half of `role: raster`, `role: hillshade`, `role: contour`, the
`terrain:` block (terrain as context) and a WMS or ArcGIS picture drawn as a print layer.

Everything here runs in map_plan.prepare after the extent and the display CRS are known, so the window read is the map's own (the frame
plus a margin, in the display CRS, at the export's pixel size, at most 4096 px a side). It is the only place a build reads the network, and
only for three things, each cached so a second build is offline: a DEM (terrain_fetch.dem_for), a service picture (GetMap or a MapServer
export, tiled into 1,024 px requests for WMS and 2,048 px for ArcGIS), and a population raster named by library id (raster_fetch). With
GMAP_OFFLINE=1 nothing is fetched: a context layer is left out with a note, an explicit layer that is not cached stops the build.

Colours come from the brand: a raster is coloured on the brand's sequential, diverging or categorical tokens; relief is drawn in two brand
neutrals (the darkest and the lightest of the neutral ramp and the page) whose strength follows the slope's departure from flat ground, so
flat land keeps the land colour; contours are thin neutral lines with heavier index lines. Nothing here writes a hex literal.

    import map_raster as mr_
    mr_.normalize(layer_spec)                         # raster.path / raster.ref -> source
    gdf, entry, info = mr_.load_layer(layer_spec, base)   # the footprint (a box in the raster's CRS; empty for a fetched or service raster)
    mr_.prepare(plan)                                 # after the extent: read, colour, place; hillshade to the basemap; contours to line layers
    mr_.web_overlay(rgba, transform, crs)             # the same picture warped to Web Mercator for a Leaflet imageOverlay
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import math
import os
import sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
import fetch_record  # noqa: E402
import gmap_common as gc  # noqa: E402
import geom as gk  # noqa: E402
from display import decisions  # noqa: E402
from display import frame as framing  # noqa: E402
import limits  # noqa: E402

RASTER_ROLES = ("raster", "hillshade", "contour")
IMAGE_KIND = "raster"                     # LayerPlan.kind of a layer drawn as a picture
PRINT_MAX_PX = 4096                       # the longer side of a print raster window
LARGE_SHEET_IN, LARGE_SHEET_DPI, LARGE_SHEET_MAX_PX = 20.0, 150, 8192      # 5.25.15: sheet_cap
RELIEF_MAX_PX = 2048                      # relief is soft by nature: 2,048 px over a letter frame is about 200 dpi
CONTOUR_MAX_PX = 1024                     # contours are traced on a coarser grid so they are smooth on the sheet
WEB_MAX_PX = 2048                         # the page carries at most this many pixels a side per overlay
RELIEF_OPACITY = 0.35                     # 30 to 40 percent: relief under data must not compete with it
FLAT_SHADE = math.sin(math.radians(45.0)) # a flat cell's multidirectional hillshade at altitude 45
SERVICE_TILE_PX = {"wms": 1024, "arcgis": 2048}
SERVICE_MAX_TILES = 36
CONTEXT_TIERS = ("regional", "metro", "local")
EXAGGERATION = {"local": 1.5, "metro": 2.0, "regional": 3.0, "continental": 5.0, "world": 8.0}
MIN_DEM_M = 10.0                          # never ask for a DEM finer than 3DEP's 1/3 arc-second
CONTOUR_STEPS = (1, 2, 5, 10, 20, 25, 50, 100, 200, 250, 500, 1000, 2000)


class RasterLayerError(Exception):
    """A usage or data problem with a raster layer; map_plan turns it into a PlanError."""

    def __init__(self, message: str, code: int = gc.EXIT_USAGE):
        super().__init__(message)
        self.code = code


def offline() -> bool:
    return os.environ.get("GMAP_OFFLINE") == "1"


def _rio():
    import raster_io as rio
    return rio


def finding(fid: str, sev: str, message: str, detail=None, layer: str | None = None) -> dict:
    d = {"id": fid, "severity": sev, "message": message, "detail": detail}
    if layer:
        d["layer"] = layer
    return d


# --------------------------------------------------------------------------------------------------------------- spec
def is_raster_role(role) -> bool:
    return role in RASTER_ROLES


def normalize(ly: dict) -> None:
    """`raster: {path: x.tif}` or `raster: {ref: <library id>}` (the M12 shorthand) becomes the layer's `source`; a `dem:` key on a hillshade or
    contour layer the same. The spec in memory is changed; the file never is."""
    src = ly.get("source") or {}
    if src.get("cds"):                                 # 1.3.0 (R1-CDS): a fetched CDS job's variable and time, as its GeoTIFF and band
        import cds_retrieve as cdr
        c = src["cds"]
        try:
            tif, band = cdr.source_path(str(c.get("job")), str(c.get("variable")), str(c["time"]) if c.get("time") is not None else None)
        except cdr.CDSError as ex:
            raise RasterLayerError(f"layer '{ly.get('id')}': {ex.rule}: {ex}") from None
        ly["source"] = {"type": "file", "path": tif}
        if band:
            ly["raster"] = {**(ly.get("raster") or {}), "band": band}
        rec = next((json.loads(p_.read_text(encoding="utf-8")) for p_ in Path(tif).parent.glob(f"cds-{c.get('job')}.json")), None)
        if rec and not ly.get("provenance"):
            pv = rec.get("provenance") or {}
            ly["provenance"] = {"source": pv.get("source"), "license": "attribution", "attribution": pv.get("attribution"), "retrieved_at": rec.get("retrieved_at"),
                                "library_ref": pv.get("library_ref")}
        return
    if ly.get("source"):
        return
    r = ly.get("raster") or {}
    if r.get("path"):
        ly["source"] = {"type": "file", "path": r["path"]}
    elif r.get("ref"):
        ly["source"] = {"type": "ref", "id": r["ref"]}
    elif ly.get("dem"):
        ly["source"] = {"type": "file", "path": ly["dem"]}
    else:
        raise RasterLayerError(f"layer '{ly.get('id')}': a {ly.get('role')} layer needs a source (source: {{type: file, path: grid.tif}}, raster: {{path: ...}} or a library ref)")


MUTE_DESAT = 0.6           # 5.12.0 (A4, DEC-2): imagery under data loses this share of its colour...
MUTE_LIFT = 0.25           # ...and is lifted this far toward the page colour, so the data reads over it (the parks against the trees)


def picture_treatment(plan, l, given: dict) -> str:
    """5.12.0 (A4): raster.treatment auto (the default): imagery that is the ground under data layers is muted; imagery that is the subject
    (no data layer drawn over it), the classic look and treatment: natural keep the picture's own colours."""
    want = str((given or {}).get("treatment") or "auto").lower()
    if want in ("natural", "muted"):
        return want
    if getattr(plan, "look", "auto") == "classic":
        return "natural"
    lays = [x for x in ((getattr(plan, "spec", None) or {}).get("layers") or []) if isinstance(x, dict)]
    over = [x for x in lays if x.get("id") != l.id and str(x.get("role") or "") not in ("raster", "hillshade", "context", "labels", "contours")
            and x.get("draw", True) is not False]
    return "muted" if over else "natural"


def mute_picture(px, background: str):
    """The picture (3 x h x w, 0 to 255) desaturated by MUTE_DESAT and mixed MUTE_LIFT toward the page colour."""
    import colorlib as cl
    px = px.astype(float)
    grey = 0.2126 * px[0] + 0.7152 * px[1] + 0.0722 * px[2]
    out = px * (1 - MUTE_DESAT) + grey[None] * MUTE_DESAT
    bg = np.array([v * 255 for v in cl.hex_to_rgb(background)], dtype=float)[:, None, None]
    return np.clip(out * (1 - MUTE_LIFT) + bg * MUTE_LIFT, 0, 255)


def _asked_classes(ly: dict, r: dict) -> dict:
    """The layer's `classification` in the raster's own words, where its `raster:` block says nothing of them: a drought grid of ten deciles with
    breaks of its own was drawn as a smooth ramp, and nothing said that the classes were not read."""
    c = ly.get("classification") if isinstance(ly.get("classification"), dict) else {}
    method = str(c.get("method") or "").lower()
    if not c or r.get("classes") or r.get("ramp") in ("categorical", "hypsometric") or r.get("rgb"):
        return {}
    got = {"reverse": True} if c.get("reverse") and "reverse" not in r else {}
    if method in ("categorical", "discrete", "unique", "categories"):
        return got | {"ramp": "categorical"}
    if c.get("breaks"):
        got |= {"classes": [float(b) for b in c["breaks"]]}
    elif c.get("classes") and method not in ("", "auto", "manual"):
        got |= {"cut": (method, int(c["classes"]))}
    if got.get("classes") and c.get("labels") and not r.get("labels"):
        got["labels"] = c["labels"]
    return got


def cut_as_asked(asked: tuple[str, int] | None, a) -> list[float] | None:
    """The breaks of a method and a number of classes over the values the map shows."""
    if not asked:
        return None
    import classify as cf
    data = np.ma.masked_invalid(np.ma.asarray(a, dtype=float)).compressed()
    edges = cf.classify(data[::max(1, len(data) // CUT_CELLS)], method=asked[0], classes=asked[1]).edges
    return [float(e) for e in edges[1:-1]] or None


def whole_steps(rio, path, part, crs, cfg: dict) -> bool:
    """Whether a raster holds a few whole numbers only (ranks, deciles, codes): a value between two of them stands for nothing, so its cells are read
    as they are and not smoothed into each other."""
    try:
        g = rio.read_window(path, part, crs, out_shape=(STEP_LOOK, STEP_LOOK), band=cfg["band"], resampling="nearest", nodata=cfg["nodata"])
    except Exception:  # noqa: BLE001 - the read that draws it says what is wrong
        return False
    v = np.unique(np.ma.masked_invalid(np.ma.asarray(g.array, dtype=float)).compressed())
    return 1 < len(v) <= STEP_VALUES and bool((v == np.round(v)).all())


def blank_land(plan, a, transform) -> float:
    """The share of the land in the picture on which a raster holds no value: land with no colour says "none" and "not known" alike."""
    import map_plan as mp
    from rasterio import features
    mask = np.ma.getmaskarray(a)
    if not mask.any() or mask.ndim != 2 or mask.all():
        return 0.0
    k = max(1, int(max(mask.shape) // BLANK_LOOK))
    few = mask[::k, ::k]
    at = transform * type(transform).scale(k)
    h, w = few.shape
    land = gk.land_of(getattr(plan, "basemap", None), plan.crs)
    if land is None:
        x0, y1 = at * (0, 0)
        x1, y0 = at * (w, h)
        land = mp.land_shape(plan, (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)), plan.crs)
    if land is None or land.is_empty:
        return 0.0
    on = features.geometry_mask([land], out_shape=(h, w), transform=at, invert=True)
    rows, cols = np.nonzero(~few)
    if len(rows) < 3:
        return 0.0
    import shapely
    ground = shapely.convex_hull(shapely.multipoints(np.column_stack(at * (cols + 0.5, rows + 0.5))))
    if shapely.get_dimensions(ground) != 2:
        return 0.0
    on &= features.geometry_mask([ground], out_shape=(h, w), transform=at, invert=True)      # beyond the grid's own ground there is no value to miss
    return float((few & on).sum()) / max(int(on.sum()), 1)


def say_blank(plan, l, a, transform) -> None:
    """A row of the key for the land a raster holds no value on, in the land's own colour (a line under a ramp)."""
    b = l.legend_block
    if not b or getattr(plan, "look", "classic") == "classic" or (l.spec.get("_over") or "") == "sea":
        return
    asked = (l.spec.get("legend") or {}).get("blank")
    if asked is None and (b.get("kind") not in ("classes", "categories") or str((l.spec.get("raster") or {}).get("ramp") or "").lower() == "hypsometric"):
        return                                             # Ireland beside Britain's heights is plainly another country, and nobody lives where a ramp of people ends
    share = blank_land(plan, a, transform)
    words = str(asked or BLANK_WORDS)
    if share < BLANK_SHARE or asked is False or "blank" in str(b.get("note") or "").lower():
        return
    if b.get("kind") in ("classes", "categories"):
        b["items"] = [*b["items"], {"label": words, "fill": plan.tokens["land"], "stroke": plan.tokens["legend_frame"], "opacity": 1.0, "nodata": True}]
    else:
        b["note"] = (f"{str(b['note']).rstrip('.')}. " if b.get("note") else "") + f"Blank land: {words[:1].lower()}{words[1:]}"
    l.raster["blank_land"] = round(share, 3)


CUT_CELLS = int(limits.get("raster_class_cells_max"))
STEP_LOOK = int(limits.get("raster_steps_look_px"))
STEP_VALUES = int(limits.get("raster_steps_values_max"))
BLANK_LOOK = int(limits.get("raster_blank_look_px"))
BLANK_SHARE = limits.get("raster_blank_land_share")
BLANK_WORDS = "No value in the data"


def raster_cfg(ly: dict) -> dict:
    r = dict(ly.get("raster") or {})
    r |= _asked_classes(ly, r)
    ramp = str(r.get("ramp") or "sequential").lower()
    if ramp not in RAMPS:
        raise RasterLayerError(f"layer '{ly['id']}': raster.ramp is sequential, diverging, hypsometric or categorical (the brand's ramps), not '{ramp}'")
    op_raw = r.get("opacity", "auto")
    op = 1.0 if op_raw in (None, "auto") else float(op_raw)
    return {"band": int(r.get("band", 1)), "ramp": ramp, "vmin": r.get("vmin"), "vmax": r.get("vmax"), "classes": r.get("classes"),
            "labels": r.get("labels"), "opacity": max(0.0, min(1.0, op)), "resampling": str(r.get("resampling") or ("nearest" if ramp == "categorical" else "bilinear")),
            "nodata": r.get("nodata"), "midpoint": r.get("midpoint"), "reverse": bool(r.get("reverse")), "unit": r.get("unit"),
            "sea": r.get("sea", True) is not False, "ice": r.get("ice"),
            "from_land": r.get("from_land", True) is not False, "opacity_auto": op_raw in (None, "auto"),
            "classes_fixed": bool(r.get("classes_fixed")), "groups": r.get("groups"), "stretch": str(r.get("stretch") or "auto").lower(),
            "ramp_asked": "ramp" in r, "cut": r.get("cut"), "edge": _edge_of(ly, r)}


EDGES = ("auto", "fade", "hard")
EDGE_FADE_FRAC = 0.025             # 5.25.11: a raster's data edge inside the frame (print) or the picture's own edge (page) fades over this share


def _edge_of(ly: dict, r: dict) -> str:
    e = str(r.get("edge") or "auto").lower()
    if e not in EDGES:
        raise RasterLayerError(f"layer '{ly['id']}': raster.edge is auto, fade or hard, not '{e}'")
    return e


def limits_mask(shape, transform, lim: tuple | None) -> np.ndarray:
    """True inside a raster's footprint box `lim` (x0, y0, x1, y1 in the picture's CRS, None for a side that runs past the picture)."""
    rows, cols = int(shape[0]), int(shape[1])
    v = np.ones((rows, cols), bool)
    if not lim:
        return v
    a, c, e, f = float(transform.a), float(transform.c), float(transform.e), float(transform.f)
    if lim[0] is not None:
        v[:, :max(0, min(cols, int(np.floor((lim[0] - c) / a))))] = False
    if lim[2] is not None:
        v[:, max(0, min(cols, int(np.ceil((lim[2] - c) / a)))):] = False
    if lim[3] is not None and e:
        v[:max(0, min(rows, int(np.floor((lim[3] - f) / e)))), :] = False
    if lim[1] is not None and e:
        v[max(0, min(rows, int(np.ceil((lim[1] - f) / e)))):, :] = False
    return v


def soften_edge(plan, l, cfg: dict, rgba: np.ndarray, valid: np.ndarray, transform, lim: tuple | None) -> np.ndarray:
    """5.25.11 (run 18, item 54 issue 6): a raster whose data ends inside the frame stopped in a hard rectangle with the bare relief beyond it.
    raster.edge auto fades the picture over EDGE_FADE_FRAC where its footprint ends inside the frame; fade does so at every data edge (holes
    included); hard keeps the cut."""
    if cfg.get("edge") == "hard":
        return rgba
    if cfg.get("edge") == "fade":
        mask = limits_mask(rgba.shape[1:], transform, lim) & np.asarray(valid, bool) if lim else np.asarray(valid, bool)
    else:
        if not lim:
            return rgba
        try:
            vis = first_visible(plan)
        except Exception:  # noqa: BLE001 - a plan with no template frame keeps the cut
            return rgba
        inside = [i for i, x in enumerate(lim) if x is not None and (vis[0] < x < vis[2] if i in (0, 2) else vis[1] < x < vis[3])]
        if not inside:
            return rgba
        # 5.25.12 (run 19, 57-13): the footprint box is the inner axis-aligned box of the file's bounds as projected; a wide lat/lon grid
        # in a conic projection is a fan whose inner box is far smaller (RDPS over Canada drew as a band between 49 and 61 N), so the fade
        # follows the data itself where it is a curved footprint, and the box only where the footprint is a box
        box_mask = limits_mask(rgba.shape[1:], transform, tuple(x if i in inside else None for i, x in enumerate(lim)))
        v = np.asarray(valid, bool)
        if v.any() and (v & ~box_mask).sum() > 0.02 * v.sum():
            # 5.25.12 (run 19, issues 57-22, 57-31, 57-50): faded along a model domain's own curved edge, the picture's pale rim read as
            # cold data and the subtitle's 'colour ends where the model domain ends' was false; a curved footprint keeps its own edge
            l.transformations.append("the picture keeps its own edge where its data ends (a model domain); raster.edge fade softens it")
            return rgba
        mask = box_mask
    out, px = feather_edge(rgba, mask, EDGE_FADE_FRAC)
    if px:
        l.transformations.append(f"the picture fades over {px} px where its data ends inside the frame (raster.edge {cfg.get('edge')}; hard keeps the cut)")
    return out


RAMPS = ("sequential", "diverging", "hypsometric", "categorical")

TEMPERATURE_WORDS = ("temperature", "temp", "anomaly", "warming", "heat", "t2m", "tas", "°c", "degc", "deg c", "kelvin", "°f")


def _midpoint_of(cfg: dict, a) -> float:
    data = np.ma.compressed(a) if np.ma.isMaskedArray(a) else np.asarray(a).ravel()
    data = data[np.isfinite(data)]
    if cfg.get("midpoint") is not None:
        return float(cfg["midpoint"])
    if data.size and data.min() < 0 < data.max():
        return 0.0
    return float(np.median(data)) if data.size else 0.0


def centred_diverging(t: dict, breaks, mid: float, reverse: bool = False) -> list[str]:
    """5.25.11 (run 17, issue j): the colours of len(breaks) + 1 classes on the brand's diverging ramp, centred on `mid`: the classes wholly
    below it take the low arm, those above the high arm, and a class that holds the midpoint inside it takes the neutral. Each arm is cut
    from a ramp as long as the longer side, so an uneven split (four classes under zero, two over) keeps its zero at the neutral."""
    import classify as cf
    b = [float(x) for x in breaks]
    n = len(b) + 1
    below = sum(1 for x in b if x <= mid)          # classes wholly at or under the midpoint
    straddle = 0 if any(abs(x - mid) < 1e-12 for x in b) else 1
    above = n - below - straddle
    k = max(below, above)
    total = 2 * k + straddle
    try:
        full = cf.palette(t, "diverging", total, False)["colors"]
        if reverse:
            # 5.25.12 (run 19, 57-19): the ramp is turned before it is cut, so the midpoint stays at the neutral; turning the cut colours
            # afterwards put the hue change of an uneven split (five classes under 0 C, three over) at -10 C
            full = full[::-1]
        cols = full[k - below:k] + (full[k:k + 1] if straddle else []) + full[k + straddle:k + straddle + above]
        return cols
    except Exception:  # noqa: BLE001 - more classes than a declared (classic) ramp holds: each arm picked on its own
        ramp = list(t["diverging_ramp"])[::-1] if reverse else list(t["diverging_ramp"])
        m = len(ramp) // 2
        lo_arm, hi_arm, neutral = ramp[:m], ramp[m + 1:], ramp[m]

        def side(arm, cnt, inner_first):
            if cnt == 0:
                return []
            if cnt <= len(arm):
                got = cf.ramp_pick(arm[::-1] if inner_first else arm, cnt)
                return got[::-1] if inner_first else got
            if cnt == len(arm) + 1:                       # the neutral joins the longer side, next to the midpoint
                return (arm + [neutral]) if not inner_first else ([neutral] + arm)
            raise ValueError
        try:
            cols = side(lo_arm, below, False) + ([neutral] if straddle else []) + side(hi_arm, above, True)
        except ValueError:
            return cf.palette(t, "diverging", n, reverse)["colors"]
    return cols


def piecewise_mid(a, lo: float, mid: float, hi: float):
    """Values to -1 .. 1 with `mid` at 0: below it on (mid - lo), above on (hi - mid)."""
    x = np.ma.asarray(a, dtype="float64")
    return np.ma.where(x < mid, (x - mid) / max(mid - lo, 1e-12), (x - mid) / max(hi - mid, 1e-12))


def unpiece(v: float, lo: float, mid: float, hi: float) -> float:
    return mid + v * (mid - lo) if v < 0 else mid + v * (hi - mid)


def warm_high_reversed(plan, l, cfg: dict, t: dict) -> bool:
    """5.25.11 (run 17, issue j): a temperature or its anomaly reads warm-high. When the layer is a temperature (its unit, id, title or legend
    title) and the brand's diverging ramp runs cool to warm the other way (its low end the warmer hue), the ramp is turned so the warm hue
    carries the high values, and a note says so. raster.reverse as given, or raster.warm_high: false, is left alone."""
    if cfg.get("reverse") or (l.spec.get("raster") or {}).get("warm_high") is False:
        return False
    words = " ".join(str(x or "") for x in (cfg.get("unit"), l.id, l.spec.get("title"), l.spec.get("name"), (l.spec.get("legend") or {}).get("title"))).lower()
    if not any(w in words for w in TEMPERATURE_WORDS):
        return False
    ramp = list(t.get("diverging_ramp") or [])
    if len(ramp) < 2:
        return False
    import map_look
    def warmth(hx):
        _L, C, H = map_look._oklch(hx)
        return C * math.cos(H - math.radians(60))             # red-orange-yellow warm, blue-violet cool
    if warmth(ramp[0]) > warmth(ramp[-1]):
        if not getattr(l, "_warm_noted", False):
            plan.notes.append(f"layer '{l.id}': a temperature reads warm-high, so the diverging ramp is turned to put its warmer hue on the high "
                              "values (raster.warm_high: false keeps the brand's order)")
            l._warm_noted = True
        return True
    return False


def temperature_ramp(plan, l, cfg: dict, t: dict) -> dict | None:
    """The tokens of a temperature's cool-to-warm ramp (map_look.temperature_tokens), or None: not a temperature, raster.warm_high: false, a
    palette named for the layer, or the classic look."""
    rs = l.spec.get("raster") or {}
    if rs.get("warm_high") is False or l.spec.get("palette"):
        return None
    words = " ".join(str(x or "") for x in (cfg.get("unit"), l.id, l.spec.get("title"), l.spec.get("name"), (l.spec.get("legend") or {}).get("title"))).lower()
    if not any(w in words for w in TEMPERATURE_WORDS) or "anomaly" in words:
        return None
    import map_look
    tt = map_look.temperature_tokens(t)
    if tt is not None and not getattr(l, "_temp_noted", False):
        plan.notes.append(f"layer '{l.id}': a temperature is drawn cool to warm, from the ramp's cool end to the brand's warm colour "
                          "(raster.warm_high: false keeps the brand's diverging ramp)")
        l._temp_noted = True
    return tt


def fixed_or_edges(cfg: dict, a) -> tuple[list[float], tuple[bool, bool]]:
    """The class breaks: as given when raster.classes_fixed (5.15.0: a video's renders keep the print map's classes over any window), else
    class_edges, which drops a first or last value at the data's own ends."""
    if cfg.get("classes_fixed"):
        return sorted(float(x) for x in cfg["classes"]), (False, False)
    return class_edges(cfg["classes"], a)
RELIEF_UNDER_OPACITY = 0.8      # 5.15.0 (R8): a data raster over relief, so the shading still reads through it


FIELD_SMOOTH_CELLS = 0.5      # 5.25.12 (run 19, issue 57-23): a continuous field's values are smoothed this much before classing


def px_per_cell(shp, win, info, crs) -> float:
    """Pixels of the read picture per source cell, roughly (the read is at most CLASS_EDGE_FACTOR finer than the source)."""
    try:
        nat = native_limited(shp, win, info, crs, factor=1.0)
        return max(1.0, float(shp[1]) / max(1.0, float(nat[1])))
    except Exception:  # noqa: BLE001
        return CLASS_EDGE_FACTOR


def smooth_field(a, sigma_px: float):
    """5.25.12 (57-23): a masked array smoothed by a Gaussian of sigma_px pixels over its valid cells only (normalised convolution), the mask kept."""
    from scipy import ndimage
    m = np.ma.getmaskarray(a)
    x = np.ma.filled(np.ma.asarray(a, dtype="float64"), 0.0)
    w = (~m).astype("float64")
    if x.ndim == 3:
        x, w, m3 = x[0], w[0], m
    else:
        m3 = m
    num = ndimage.gaussian_filter(x * w, sigma_px)
    den = ndimage.gaussian_filter(w, sigma_px)
    out = np.where(den > 1e-6, num / np.maximum(den, 1e-6), 0.0)
    if np.ma.asarray(a).ndim == 3:
        out = out[None, ...]
    return np.ma.array(out.astype("float32"), mask=m3)


CLASS_EDGE_FACTOR = 6.0        # 5.25.11 (54-10): a continuous classed raster is read at up to this many pixels per source cell


def _told_apart(plan, l, cfg: dict, colors: list[str], fades: list[float] | None) -> list[float] | None:
    """The fades of a classed surface's classes; its strength in `cfg` is set with them (class_colours.surface_strength)."""
    from display import class_colours
    t = plan.tokens
    fades, cfg["opacity"], said = class_colours.surface_strength(colors, fades, float(cfg["opacity"]), t.get("land") or t["background"], bool(cfg.get("opacity_auto")))
    if said:
        plan.notes.append(f"layer '{l.id}': {said}")
    return fades


def auto_opacity(plan, l, cfg: dict, picture: bool) -> float:
    """5.15.0 (R8): raster.opacity auto: RELIEF_UNDER_OPACITY when the map draws relief under this layer (terrain on, or a hillshade layer)
    and the layer is coloured data, not a picture; else 1. The relief sits under every layer, so an opaque classed raster hid it whole."""
    if not cfg.get("opacity_auto") or picture:
        return cfg["opacity"]
    spec = plan.spec or {}
    relief = terrain_wanted(spec)[0] or any(str(x.get("role")) == "hillshade" for x in spec.get("layers") or [])
    import page_frame
    if page_frame.on() and not relief:
        # 5.22.0 (run day 7, item 19): on a page a data raster is drawn over the page's basemap, not under a print map's own ground; opaque, it
        # hid the streets and names the reader pans by (Lagos Island)
        plan.notes.append(f"layer '{l.id}': drawn at {page_frame.PAGE_RASTER_OPACITY:.0%} on the page so the basemap under it reads through "
                          "(raster.opacity: 1 keeps it opaque)")
        return page_frame.PAGE_RASTER_OPACITY
    if not relief:
        return cfg["opacity"]
    plan.notes.append(f"layer '{l.id}': drawn at {RELIEF_UNDER_OPACITY:.0%} so the relief under it reads through (raster.opacity: 1 keeps it opaque)")
    return RELIEF_UNDER_OPACITY


def is_topographic(spec: dict) -> bool:
    """5.23.0: a topographic map: the topographic style pack (style.pack) or map_type topographic."""
    spec = spec or {}
    st = spec.get("style")
    pack = st.get("pack") if isinstance(st, dict) else None
    return str(pack or "") == "topographic" or str(spec.get("map_type") or "") == "topographic"


def terrain_config(spec: dict) -> dict:
    """The `terrain` block with its defaults; `elements.terrain.on` is the same toggle (every element is individually toggleable)."""
    t = dict(spec.get("terrain") or {})
    el = ((spec.get("elements") or {}).get("terrain") or {})
    on = t.get("on")
    if "on" in el:
        on = el["on"]
    c = dict(t.get("contours") or {})
    if is_topographic(spec) and "on" not in c:              # 5.23.0 (cold read of the golden topographic map): relief and contours, as one
        c["on"] = True                                      # survey sheet draws them, unless terrain.contours.on says otherwise
    op = t.get("opacity", "auto")
    return {"on": on, "source": str(t.get("source") or "auto"), "terms_acknowledged": bool(t.get("terms_acknowledged")),
            "opacity": (RELIEF_OPACITY if op in (None, "auto") else float(op)), "opacity_auto": op in (None, "auto"),
            "exaggeration": t.get("exaggeration", "auto"), "resolution_m": t.get("resolution_m"),
            # 2.5.0 (T-07): the sun keys of role: hillshade, here too
            "sun": {k: t[k] for k in ("azimuth", "altitude", "cast_shadows", "multidirectional", "max_px") if k in t},
            "bathymetry": bathy_mode(t.get("bathymetry", False)), "crs": t.get("crs"),
            "contours": {"on": bool(c.get("on", False)), "interval": c.get("interval", "auto"), "index_every": c.get("index_every"),
                         "labels": c.get("labels", True) is not False}}


RELIEF_UNDER_GRID_OPACITY = 0.6           # 2.5.0 (T-07): relief under a cells grid or an outline-only layer reads through it at 55 to 65 percent


def relief_opacity_auto(plan) -> float:
    """`terrain.opacity: auto` (the default): 0.35 under sparse data; 0.6 under a cells grid (hexbin, grid, an h3 source) or an outline-only
    polygon layer, where the relief is the ground the reader sees through the cells."""
    for l in getattr(plan, "layers", []) or []:
        spec = getattr(l, "spec", None) or {}
        sym = spec.get("symbol") or {}
        if (getattr(l, "role", None) in ("hexbin", "grid") or (spec.get("source") or {}).get("type") == "h3" or spec.get("empty") == "outline"
                or str(sym.get("fill", "")).lower() == "none"):
            return RELIEF_UNDER_GRID_OPACITY
    return RELIEF_OPACITY


def terrain_wanted(spec: dict, tier: str | None = None) -> tuple[bool, str, bool]:
    """(drawn, why, explicit). Terrain is off by default. `terrain: {on: true}` turns it on (explicit: a failed fetch is a WARN);
    `context: {preset: full}` (or preset terrain, or context.terrain: true) turns it on for regional, metro and local sheets (a failed fetch is a
    note). `terrain: {on: false}`, `elements.terrain: {on: false}` or `context: {terrain: false}` keep it off whatever the preset says."""
    import map_plan as mp
    cfg = terrain_config(spec)
    ctx = mp.context_config(spec)
    if cfg["on"] is False or ctx.get("terrain") is False:
        return False, "terrain is off", False
    if cfg["on"] is True:
        return True, "terrain: {on: true}", True
    if cfg["on"] is None and is_topographic(spec):         # 5.23.0: a topographic map is drawn on its relief unless terrain says off
        return True, "a topographic map", True
    if not ctx["on"]:
        return False, "context is off", False
    asked = ctx["preset"] in ("full", "terrain") or ctx.get("terrain") is True
    if not asked:
        return False, "terrain is off by default", False
    if tier is not None and tier not in CONTEXT_TIERS:
        return False, f"terrain context is drawn on regional, metro and local sheets; this map is at the {tier} tier", False
    return True, f"context preset '{ctx['preset']}'" if ctx.get("terrain") is not True else "context.terrain: true", False


def needs_ground(spec: dict) -> bool:
    """A map with relief needs the land under it (basemap provider none would leave the page bare)."""
    if any((ly or {}).get("role") in ("hillshade", "contour") for ly in spec.get("layers") or []):
        return True
    return terrain_wanted(spec)[0]


def export_dpi(plan) -> float:
    import map_plan as _mp
    return _mp.output_dpi(plan.spec, plan.tpl)


# --------------------------------------------------------------------------------------------------------------- loading (before the extent)
def _box_gdf(bounds, crs, lid: str):
    import geopandas as gpd
    from shapely.geometry import box
    return gpd.GeoDataFrame({"layer": [lid]}, geometry=[box(*bounds)], crs=crs)


def _empty_gdf(lid: str):
    import geopandas as gpd
    return gpd.GeoDataFrame({"layer": []}, geometry=[], crs="EPSG:4326")


def is_dem_entry(entry_id: str) -> bool:
    """Whether a library entry is an elevation surface: 5.15.0 (R1) asks the terrain registry (terrain_fetch.source_for_entry), not a list."""
    import terrain_fetch as tf
    return tf.source_for_entry(entry_id) is not None


def load_layer(ly: dict, base: Path):
    """(footprint GeoDataFrame, library entry or None, info) for a raster, hillshade or contour layer, before the extent is known.
    info: {src: file | dem | pop | service, path?, open_info?, entry_id?}. A file raster's footprint is its bounds; a fetched DEM, a population
    raster and a service picture have none (they are read for the map's window)."""
    import map_plan as mp
    lid, role = ly["id"], ly["role"]
    src = ly.get("source") or {}
    t = src.get("type")
    if ly.get("ops"):
        raise RasterLayerError(f"layer '{lid}': a {role} layer takes no ops (raster_zonal reads a raster from a polygon layer's ops)")
    if t == "file":
        p = Path(src["path"])
        p = p if p.is_absolute() else base / p
        if not p.is_file():
            raise RasterLayerError(f"layer '{lid}': file not found: {src['path']}")
        import lidar
        if lidar.is_lidar(p):                       # 3.1.0: a LAS or LAZ point cloud is gridded once (lidar.py) and drawn as its GeoTIFF
            try:
                p = lidar.as_raster(p, cell=src.get("cell_m"), surface=src.get("surface", "dtm"), crs=src.get("crs"))
            except lidar.LidarError as ex:
                raise RasterLayerError(f"layer '{lid}': {ex}", ex.code)
            src["path"] = str(p)
        rio = _rio()
        try:
            info = rio.open_info(p)
        except rio.RasterError as ex:
            raise RasterLayerError(f"layer '{lid}': {ex}", gc.EXIT_RUNTIME)
        if not info.get("crs"):
            raise RasterLayerError(f"layer '{lid}': {p.name} has no CRS; say which it uses first (gdal_edit -a_srs)", gc.EXIT_LINT)
        return _box_gdf(info["bounds"], info["crs"], lid), None, {"src": "file", "path": str(p), "open_info": info}
    if t == "ref":
        eid = src.get("id")
        e = mp.library_entry(eid)
        if e.get("status") in ("blocked", "retired", "draft"):
            raise RasterLayerError(f"MAP-REF-002: library entry '{eid}' is {e.get('status')}", gc.EXIT_REFUSED)
        if is_dem_entry(eid):
            return _empty_gdf(lid), e, {"src": "dem", "entry_id": eid}
        import raster_fetch as rf
        if rf.known(eid):
            return _empty_gdf(lid), e, {"src": "pop", "entry_id": eid}
        d = e.get("delivery") or {}
        path = None
        if d.get("mode") == "bundled":
            path = (gc.plugin_root() / d["path"]) if e["_scope"] == "shipped" else (gc.workdir() / d["path"])
        elif d.get("mode") == "fetch":
            import ref_fetch
            path = ref_fetch.cached_path(e, src.get("variant"))
        if path is None or not Path(path).is_file():
            raise RasterLayerError(f"layer '{lid}': library entry '{eid}' has no raster on this machine; fetch it first (ref_fetch.py fetch {eid})", gc.EXIT_REFUSED)
        rio = _rio()
        info = rio.open_info(path)
        return _box_gdf(info["bounds"], info["crs"], lid), e, {"src": "file", "path": str(path), "open_info": info}
    if t == "service":
        if role != "raster":
            raise RasterLayerError(f"layer '{lid}': a service picture is drawn with role raster (source: {{type: service, mode: image, ...}})")
        if src.get("mode") == "live":
            raise RasterLayerError(f"layer '{lid}': a live service layer is drawn only in a web page (map_web.py, webmap-create), by the viewer's browser; "
                                   "a printed map draws a picture fetched for its window (MAP-SVC-014): use source mode: image")
        if src.get("mode") != "image":
            raise RasterLayerError(f"layer '{lid}': a raster layer from a service needs source mode: image (a GetMap or MapServer export picture)")
        if not (src.get("url") or src.get("profile")):
            raise RasterLayerError(f"layer '{lid}': a service picture needs source.url (the WMS or MapServer address) or a saved profile")
        if not src.get("layers") and _protocol(src) == "wms":
            raise RasterLayerError(f"layer '{lid}': a WMS picture needs source.layers (the layer names to draw)")
        return _empty_gdf(lid), None, {"src": "service", "protocol": _protocol(src)}
    raise RasterLayerError(f"layer '{lid}': a {role} layer reads a file, a library raster or a service picture, not source type '{t}'")


def _protocol(src: dict) -> str:
    p = str(src.get("protocol") or "").lower()
    if p in ("wms", "arcgis"):
        return p
    u = str(src.get("url") or "").lower()
    return "arcgis" if ("/mapserver" in u or "/imageserver" in u) else "wms"


# --------------------------------------------------------------------------------------------------------------- the window
def window(plan) -> tuple:
    """The display-CRS window every raster of the map is read for: the frame the map will show, plus a tenth on each side."""
    import map_plan as mp
    win = tuple(float(v) for v in mp.plan_visible_pad(plan))
    cap = getattr(plan, "polar_cap", None)
    if cap:
        # 5.25.17 (run 24, item 71): nothing is drawn past the cap's parallel, so nothing is read there. The page's wider view of a polar map
        # reached 80 N, and the elevation read asked for every tile of a grid without end and ran out of memory
        (cx, cy), r = cap["centre"], cap["radius_m"] * 1.02
        return (max(win[0], cx - r), max(win[1], cy - r), min(win[2], cx + r), min(win[3], cy + r))
    import page_frame
    if page_frame.on():                  # 5.22.0 (run day 7, item 19): a page's rasters are read for the page's view, wider than the print frame
        wide = page_frame.widen_window(win, plan.crs)
        if wide != win and hasattr(plan, "notes"):
            plan.notes.append("page: rasters and relief are read for the page's view (the map's box at 16:9), not only the print frame")
        win = wide
    return win


def file_window(plan, info: dict, win, shape) -> tuple:
    """(window, shape) of a page's raster kept to what its file holds: the page's view is far wider than the map, and pixels spent on ground the file has
    nothing of are pixels its data is drawn without. As given for a print, and where the file fills the view."""
    import page_frame
    if not page_frame.on() or not info.get("crs"):
        return win, shape
    try:
        ground = gk.Bounds.from_window(info["bounds"], info["crs"])
        x0, y0, x1, y1 = gk.sheet_box(ground.clamp_lat(89.9), plan.crs)
    except Exception:  # noqa: BLE001 - a file whose place cannot be told: the page's whole view
        return win, shape
    got = (max(win[0], x0), max(win[1], y0), min(win[2], x1), min(win[3], y1))
    if got[0] >= got[2] or got[1] >= got[3] or (got[2] - got[0]) * (got[3] - got[1]) > FILE_WINDOW_SHARE * (win[2] - win[0]) * (win[3] - win[1]):
        return win, shape
    return got, window_shape(plan, got)


def sheet_cap(plan, base: int) -> int:
    """5.25.15 (run 22, item 64): the pixels a raster or a relief may have along a large sheet. `base` holds up to LARGE_SHEET_IN of map; past
    it the picture keeps LARGE_SHEET_DPI (a 36 in sheet's relief was 57 dpi, its elevation 940 m a cell from a 50 m grid), never over MAX."""
    import layout as lo
    try:
        r = lo.rect_of(plan.tpl["map"])
        long_in = max(r.w, r.h) / 25.4
    except Exception:  # noqa: BLE001 - a plan without a map region (a tool's own window)
        return base
    if getattr(plan, "mode", "print") == "screen" and long_in <= LARGE_SHEET_IN:
        return base
    return base if long_in <= LARGE_SHEET_IN else max(base, min(LARGE_SHEET_MAX_PX, int(round(long_in * LARGE_SHEET_DPI))))


def window_shape(plan, win, max_px: int | None = None) -> tuple[int, int]:
    """(rows, cols) of the window at the export's dots per inch, the longer side capped at max_px (PRINT_MAX_PX, more on a large sheet)."""
    import layout as lo
    if max_px is None:
        max_px = sheet_cap(plan, PRINT_MAX_PX)
    rect = lo.rect_of(plan.tpl["map"])
    fr = lo.Frame.fit(rect, plan.extent, framing.padding(plan.spec))
    dpi = export_dpi(plan)
    w_mm, h_mm = (win[2] - win[0]) * fr.scale, (win[3] - win[1]) * fr.scale
    W, H = max(8, int(round(w_mm / 25.4 * dpi))), max(8, int(round(h_mm / 25.4 * dpi)))
    k = max(W, H) / float(max_px)
    if k > 1:
        W, H = max(8, int(round(W / k))), max(8, int(round(H / k)))
    return H, W


def window_wgs84(plan, win) -> tuple:
    """The lon/lat box of a window of the sheet, as one plain box (a reader of rasters takes no window over 180 degrees), short of the poles."""
    w = gk.Bounds.from_window(win, plan.crs)
    if w is None:
        raise gk.GeomError("the window of the sheet shows no part of the Earth")
    return gk.held(w.plain(), 89.9)


def read_window_wgs84(plan, win, entry_id: str | None = None) -> tuple:
    """5.24.1 (run day 11, item 33): the window a library raster is read for. A page's default view (a whole zoom level) can be far wider
    than the brief's box; imagery refuses a window past its span (12 degrees), so when the drawn window is wider than that span the read
    keeps to the MapSpec's own box (extent.bbox), the box the brief framed. Other rasters read the drawn window as before."""
    w = window_wgs84(plan, win)
    try:
        import raster_fetch as rf
        block = rf.stac_block(entry_id) if entry_id else None
    except Exception:  # noqa: BLE001 - no imagery block: the drawn window
        block = None
    if not block:
        return w
    span = float(block.get("max_span_deg") or 12.0)
    if max(w[2] - w[0], w[3] - w[1]) <= span:
        return w
    ext = (getattr(plan, "spec", None) or {}).get("extent") or {}
    bb = ext.get("bbox") if isinstance(ext, dict) else None
    if not (isinstance(bb, (list, tuple)) and len(bb) == 4):
        return w
    b = [float(v) for v in bb]
    pad_x = pad_y = 0.0
    return (max(w[0], b[0] - pad_x), max(w[1], b[1] - pad_y), min(w[2], b[2] + pad_x), min(w[3], b[3] + pad_y))


def ground_m_per_px(plan, win, shape) -> float:
    """Metres of ground per output pixel at the window's centre (a projected display CRS in metres; Web Mercator scaled by latitude)."""
    wgs = window_wgs84(plan, win)
    lat = (wgs[1] + wgs[3]) / 2
    w_m = (wgs[2] - wgs[0]) * 111_320.0 * math.cos(math.radians(lat))
    return max(w_m / max(shape[1], 1), 0.5)


def native_limited(shape, win, info: dict | None, crs: str, factor: float = 2.0) -> tuple[int, int]:
    """No finer than `factor` times the source's own cells: a 1 km grid is not read at 30 m, which only blurs it and bloats the file."""
    if not info:
        return shape
    try:
        rio = _rio()
        from rasterio.transform import Affine
        t = Affine(*info["transform"])
        lat = rio.centre_lat(t, (info["size"][1], info["size"][0]), info["crs"])
        dx, _ = rio.cell_size_m(t, info["crs"], lat)
        from pyproj import CRS
        c = CRS.from_user_input(crs)
        unit_m = 1.0
        if c.is_geographic:
            unit_m = 111_320.0 * math.cos(math.radians(lat or 0.0))
        win_w_m = (win[2] - win[0]) * unit_m
        native_cols = max(8, int(win_w_m / max(dx, 1e-9) * factor))
    except Exception:  # noqa: BLE001 - a CRS without metres keeps the export shape
        return shape
    if native_cols >= shape[1]:
        return shape
    k = native_cols / shape[1]
    return max(8, int(round(shape[0] * k))), native_cols


# --------------------------------------------------------------------------------------------------------------- pictures
def png_bytes(rgba: np.ndarray) -> bytes:
    """bands x rows x cols uint8 RGBA -> PNG bytes."""
    from PIL import Image
    a = np.ascontiguousarray(np.moveaxis(np.asarray(rgba, dtype=np.uint8), 0, -1))
    buf = io.BytesIO()
    Image.fromarray(a, "RGBA").save(buf, format="PNG", compress_level=6)      # 5.8.0: not optimize (0.3% smaller, three times the time)
    return buf.getvalue()


def png_rgba(data: bytes) -> np.ndarray:
    from PIL import Image
    im = Image.open(io.BytesIO(data)).convert("RGBA")
    return np.moveaxis(np.asarray(im, dtype=np.uint8), -1, 0).copy()


def data_uri(png: bytes) -> str:
    return "data:image/png;base64," + base64.b64encode(png).decode("ascii")


def _hex_rgb(h: str) -> tuple[int, int, int]:
    s = str(h).lstrip("#")
    return int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16)


def _lum(h: str) -> float:
    r, g, b = _hex_rgb(h)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def relief_colors(tokens: dict) -> tuple[str, str]:
    """(shadow, light): the darkest and the lightest of the brand's neutrals (the neutral ramp, the page and the text colour). In the light theme
    that is the text's near-black and the page white; in the dark theme the page's near-black and the ramp's lightest grey."""
    cands = list(tokens.get("neutral_ramp") or []) + [tokens["background"], tokens["label"]]
    return min(cands, key=_lum), max(cands, key=_lum)


RELIEF_STRETCH_MIN = 0.10      # the shade departure that reaches full strength is the window's 98th percentile, never less than this


def relief_rgba(hs: np.ndarray, tokens: dict, soft: bool = False) -> np.ndarray:
    """Hillshade (0..1, nan = nodata) to RGBA in two brand neutrals: shadow where the slope faces away from the light, light where it faces it,
    transparent on flat ground (so the land colour shows unchanged) and on nodata. Strength grows with the departure from a flat cell's shade,
    stretched to the window (the 98th percentile is full strength) so gentle and steep country both read; the image's own opacity (30 to 40
    percent) keeps the strongest shadow well under the data. `soft`: the steepest slopes keep their form (first pass 4-51): past SHOULDER of full
    strength the shade eases to it at the window's steepest place, instead of every slope past the 98th percentile being one flat grey."""
    shadow, light = relief_colors(tokens)
    sr, sg, sb = _hex_rgb(shadow)
    lr, lg_, lb = _hex_rgb(light)
    h = np.asarray(hs, dtype=float)
    ok = np.isfinite(h)
    d = np.where(ok, h, FLAT_SHADE) - FLAT_SHADE
    s = max(float(np.nanpercentile(np.abs(d[ok]), 98)) if ok.any() else 0.0, RELIEF_STRETCH_MIN)
    ease = _shoulder if soft else (lambda x: np.clip(x, 0.0, 1.0))
    a_dark = ease(-d / s) ** 0.8
    a_light = ease(d / s) ** 0.8 * 0.6             # highlights are softer than shadows: light from the north-west reads as relief
    dark = d < 0
    out = np.zeros((4,) + h.shape, np.uint8)
    out[0] = np.where(dark, sr, lr)
    out[1] = np.where(dark, sg, lg_)
    out[2] = np.where(dark, sb, lb)
    out[3] = np.where(ok, np.round(255 * np.where(dark, a_dark, a_light)), 0).astype(np.uint8)
    return out


SHOULDER = limits.get("relief_shade_shoulder")   # up to this share of full strength a slope's shade is what it is; past it the rest of the way is shared by all steeper ones


def _shoulder(x: np.ndarray) -> np.ndarray:
    x = np.clip(x, 0.0, None)
    top = float(np.nanmax(x)) if np.isfinite(x).any() else 1.0
    return x if top <= 1.0 else np.where(x <= SHOULDER, x, SHOULDER + (1.0 - SHOULDER) * np.clip((x - SHOULDER) / (top - SHOULDER), 0.0, 1.0) ** 0.7)


def _scale_alpha(png: bytes, factor) -> bytes:
    """The picture with its alpha multiplied by `factor` (an array the picture's shape, nan = keep), for value by alpha (0.20.0)."""
    if factor is None:
        return png
    rgba = png_rgba(png)
    f = np.asarray(factor, dtype=float)
    if f.shape != rgba.shape[1:]:
        return png
    f = np.where(np.isfinite(f), np.clip(f, 0.0, 1.0), 1.0)
    rgba = rgba.copy()
    rgba[3] = np.round(rgba[3].astype(float) * f).astype(np.uint8)
    return png_bytes(rgba)


def tinted_relief(shade: np.ndarray, dem, tokens: dict) -> np.ndarray:
    """0.20.0 soft relief: an elevation tint (the brand's neutral ramp from its lightest step on low ground to its third on the highest, its
    strength growing with height, map_look.RELIEF_TINT_ALPHA at the top) with the hillshade laid over it a little stronger
    (map_look.RELIEF_SHADE_GAIN). One RGBA picture, alpha-composited here: the PDF route has no blend modes."""
    import map_look
    nr = list(tokens.get("neutral_ramp") or [])
    if len(nr) < 3:
        return shade
    lo_c, hi_c = np.array(_hex_rgb(nr[0]), float), np.array(_hex_rgb(nr[2]), float)
    z = np.ma.filled(np.ma.asarray(dem, dtype=float), np.nan)
    ok = np.isfinite(z)
    if not ok.any() or z.shape != shade.shape[1:]:
        return shade
    p2, p98 = np.nanpercentile(z[ok], 2), np.nanpercentile(z[ok], 98)
    tz = np.where(ok, np.clip((z - p2) / ((p98 - p2) or 1.0), 0.0, 1.0), 0.0)        # nodata: no tint (and no nan in the sums)
    tint_rgb = lo_c[:, None, None] * (1 - tz) + hi_c[:, None, None] * tz
    tint_a = np.where(ok, map_look.RELIEF_TINT_ALPHA * tz, 0.0)
    sa = 1.0 - (1.0 - shade[3].astype(float) / 255.0) ** map_look.RELIEF_SHADE_GAIN            # stronger, and still two shades where there were two
    out_a = sa + tint_a * (1 - sa)
    rgb = (shade[:3].astype(float) * sa + tint_rgb * tint_a * (1 - sa)) / np.where(out_a > 0, out_a, 1.0)
    out = np.zeros_like(shade)
    out[:3] = np.clip(np.round(rgb), 0, 255).astype(np.uint8)
    out[3] = np.clip(np.round(out_a * 255), 0, 255).astype(np.uint8)
    return out


RELIEF_WEB_COLORS = 160         # 1.19.0: a relief picture on a page as a palette PNG; 48 colours left three or four greys on one valley floor, seen as steps at a close zoom


def png_palette_bytes(rgba: np.ndarray, colors: int) -> bytes:
    """bands x rows x cols uint8 RGBA -> a palette PNG of at most `colors` colours, alpha kept (PIL's fast octree, no dithering, so the soft
    relief shows no noise). A picture that already has fewer colours is written as it is."""
    from PIL import Image
    a = np.ascontiguousarray(np.moveaxis(np.asarray(rgba, dtype=np.uint8), 0, -1))
    im = Image.fromarray(a, "RGBA")
    q = im.quantize(colors=max(2, min(256, int(colors))), method=Image.Quantize.FASTOCTREE, dither=Image.Dither.NONE)
    buf = io.BytesIO()
    q.save(buf, format="PNG", optimize=True)
    out = buf.getvalue()
    full = png_bytes(rgba)
    return out if len(out) < len(full) else full


MERC_EDGE = 20037508.342789244   # Web Mercator's square, in metres
FILE_WINDOW_SHARE = 0.8          # a file that fills more of a page's view than this is read for the whole view
SMALL_SIDE = 0.01                # a picture with less than this share of its data past 180 degrees ends there


def picture_ground(rgba: np.ndarray, transform, crs) -> gk.Bounds | None:
    """The ground that what a picture shows covers, by its pixels that are not clear; None when they are all clear or their place cannot be told. A sheet's
    rectangle reaches far past data that ends at a meridian, and over 180 degrees."""
    ok = np.asarray(rgba[3]) > 0
    H, W = ok.shape
    dr, dc = max(1, H // 256), max(1, W // 256)
    r, c = np.nonzero(np.maximum.reduceat(np.maximum.reduceat(ok, np.arange(0, H, dr), axis=0), np.arange(0, W, dc), axis=1))
    if not len(r):
        return None
    rr, cc = np.concatenate([np.minimum(r * dr + a, H) for a in (0, 0, dr, dr)]), np.concatenate([np.minimum(c * dc + b, W) for b in (0, dc, 0, dc)])
    lon, lat = gk.transformer(crs, "EPSG:4326").transform(transform.c + cc * transform.a + rr * transform.b, transform.f + cc * transform.d + rr * transform.e)
    good = np.isfinite(lon) & np.isfinite(lat)
    if not good.any():
        return None
    lon, lat = np.asarray(lon)[good], np.asarray(lat)[good]
    got = gk.Bounds.from_points(lon, lat)
    if got.crosses_180:
        west = lon < 0
        if min(west.mean(), 1 - west.mean()) < SMALL_SIDE:
            keep = west if west.mean() > 0.5 else ~west
            got = gk.Bounds.from_points(lon[keep], lat[keep])
            got = gk.Bounds(-180.0, got.south, got.east, got.north) if west.mean() > 0.5 else gk.Bounds(got.west, got.south, 180.0, got.north)
    return got


def web_overlay(rgba: np.ndarray, transform, crs, max_px: int = WEB_MAX_PX, colors: int | None = None, fade_border: float = 0.0) -> dict:
    """The picture warped to Web Mercator for a Leaflet imageOverlay: {url (data URI), bounds [[south, west], [north, east]], width, height,
    downsampled}. The colours are the print picture's own; only the grid changes. `fade_border` (5.25.11, run 17 issue q: a phone's taller
    view showed the picture's straight cut) eases the alpha to 0 over that share of the picture's longer side at its outer edge."""
    from rasterio.warp import calculate_default_transform, reproject, Resampling
    from rasterio.transform import array_bounds
    from rasterio.transform import from_bounds
    bands, H, W = rgba.shape
    left, bottom, right, top = array_bounds(H, W, transform)
    dst_t, dw, dh = calculate_default_transform(crs, "EPSG:3857", W, H, left, bottom, right, top)
    ground = picture_ground(rgba, transform, crs)
    if ground is not None:
        # the picture lies where its data lies: the box of a sheet's rectangle in degrees is the whole Earth as soon as one corner is over 180 degrees
        gx0, gy0, gx1, gy1 = gk.sheet_box(gk.Bounds(*ground.clamp_lat(gk.MERCATOR_LAT).plain()), "EPSG:3857")
        res = min(abs(dst_t.a), (gx1 - gx0) / W, (gy1 - gy0) / H) if gx1 > gx0 and gy1 > gy0 else 0
        if res > 0:
            dw, dh = max(8, math.ceil((gx1 - gx0) / res)), max(8, math.ceil((gy1 - gy0) / res))
            dst_t = from_bounds(gx0, gy0, gx1, gy1, dw, dh)
    # 5.25.12 (run 19, 57-28): a print window round a pole warps past Web Mercator's edge (85.05 degrees); the page placed the picture's top at
    # 89.6 N, which Leaflet and MapLibre clamp, so the data was drawn squeezed and out of place. Keep the picture inside Mercator's square.
    b0 = array_bounds(dh, dw, dst_t)
    ys0, ys1 = max(b0[1], -MERC_EDGE), min(b0[3], MERC_EDGE)
    xs0, xs1 = max(b0[0], -MERC_EDGE), min(b0[2], MERC_EDGE)
    if (ys0, ys1, xs0, xs1) != (b0[1], b0[3], b0[0], b0[2]) and ys1 > ys0 and xs1 > xs0:
        res = abs(dst_t.a)
        dw, dh = max(8, int(round((xs1 - xs0) / res))), max(8, int(round((ys1 - ys0) / abs(dst_t.e))))
        dst_t = from_bounds(xs0, ys0, xs1, ys1, dw, dh)
    down = False
    k = max(dw, dh) / float(max_px)
    if k > 1:
        down = True
        b = array_bounds(dh, dw, dst_t)
        dw, dh = max(8, int(round(dw / k))), max(8, int(round(dh / k)))
        dst_t = from_bounds(b[0], b[1], b[2], b[3], dw, dh)
    dst = np.zeros((4, dh, dw), np.uint8)
    for i in range(4):
        reproject(rgba[i], dst[i], src_transform=transform, src_crs=crs, dst_transform=dst_t, dst_crs="EPSG:3857",
                  resampling=Resampling.bilinear if i < 3 else Resampling.nearest)
    if fade_border and fade_border > 0:
        inner = np.zeros((dh, dw), bool)
        # 5.25.16 (run 23, item 69): the edge of what the picture shows, not of its canvas: data that began a little inside the canvas was
        # faded in the empty margin only and stopped in a straight cut on three sides
        ys_, xs_ = np.flatnonzero((dst[3] > 0).any(axis=1)), np.flatnonzero((dst[3] > 0).any(axis=0))
        if len(ys_) and len(xs_):
            inner[max(1, ys_[0]):min(dh - 1, ys_[-1] + 1), max(1, xs_[0]):min(dw - 1, xs_[-1] + 1)] = True
        dst, _px = feather_edge(dst, inner, float(fade_border))
    mb = array_bounds(dh, dw, dst_t)
    tr = gk.transformer("EPSG:3857", "EPSG:4326")
    w_, s_ = tr.transform(mb[0], mb[1])
    e_, n_ = tr.transform(mb[2], mb[3])
    data = png_palette_bytes(dst, colors) if colors else png_bytes(dst)
    return {"url": data_uri(data), "bounds": [[round(s_, 6), round(w_, 6)], [round(n_, 6), round(e_, 6)]], "width": int(dw), "height": int(dh), "downsampled": down,
            "bytes": len(data), **({"colors": int(colors)} if colors else {})}


POLE_CAP_DEG = 5.0                 # Web Mercator ends at 85.05 degrees; past here a globe page lays this disc over the sphere (engine-maplibre.js CAP_DEG)
POLE_CAP_PX = 512


def pole_cap(rgba: np.ndarray, transform, crs) -> str | None:
    """5.25.17 (run 24, item 71): the part of a picture round a pole that Web Mercator cannot hold, as a square PNG (a data URI) whose middle is the
    pole and whose distance from it is the degrees of latitude; x is the sine of the longitude and y (down) its cosine, the same for both poles.
    On the globe an elevation of Antarctica had a white disc 1,100 km across at the pole. None away from a pole or where the picture is empty there."""
    pole = gk.polar(crs)
    if not pole:
        return None
    k = (np.arange(POLE_CAP_PX) + 0.5) / POLE_CAP_PX * 2 - 1
    u, v = np.meshgrid(k, k)
    lon, lat = np.degrees(np.arctan2(u, v)), pole * (90.0 - np.hypot(u, v) * POLE_CAP_DEG)
    x, y = gk.transformer("EPSG:4326", crs).transform(lon, lat)
    inv = ~transform
    col, row = np.floor(inv.a * x + inv.b * y + inv.c).astype(int), np.floor(inv.d * x + inv.e * y + inv.f).astype(int)
    ok = (row >= 0) & (row < rgba.shape[1]) & (col >= 0) & (col < rgba.shape[2])
    out = np.zeros((4, POLE_CAP_PX, POLE_CAP_PX), np.uint8)
    out[:, ok] = np.asarray(rgba)[:, row[ok], col[ok]]
    return data_uri(png_bytes(out)) if (out[3] > 0).any() else None


def cap_mask(plan, rgba: np.ndarray, transform) -> np.ndarray:
    """5.25.17: a round polar map's picture is clear outside its parallel (the sheet covers it with a mat; a page has none)."""
    cap = getattr(plan, "polar_cap", None)
    if not cap:
        return rgba
    h, w = rgba.shape[1:]
    yy, xx = np.mgrid[0:h, 0:w]
    x, y = transform.a * (xx + 0.5) + transform.c, transform.e * (yy + 0.5) + transform.f
    out = np.hypot(x - cap["centre"][0], y - cap["centre"][1]) > cap["radius_m"]
    rgba = rgba.copy()
    rgba[3][out] = 0
    return rgba


def grid_transform(win, shape):
    from rasterio.transform import from_bounds
    return from_bounds(win[0], win[1], win[2], win[3], shape[1], shape[0])


# --------------------------------------------------------------------------------------------------------------- the plan step
# --------------------------------------------------------------------------------------------------------------- coverage (1.21.0)
# a test map: the DEM the person fetched ended about 5 mm inside the frame's right edge, so the relief and the raster made from it stopped short and
# a pale strip of bare land ran down the map under the legend and the locator (it read as overlays hanging off the map). The fit now keeps the
# frame on the data of every raster that fills it (move first, then zoom in a little), the relief is not faded on a side the frame will not
# reach, and MAP-CART-040 says when a raster still stops inside the frame.
CLAMP_SLACK = 0.12                 # a data edge at most this share of the first frame inside it is one the fit may clear by moving or zooming
FILL_SHARE = 0.9                   # a raster layer fills the map when its footprint holds this share of the extent


def file_limits(path, display_crs: str, win) -> tuple | None:
    """Where a raster file's footprint ends, in the display CRS: (x0, y0, x1, y1), the inner axis-aligned box of its bounds as projected,
    with None on a side that reaches past the read window `win` (open: more could be read). None when the file cannot be read."""
    try:
        info = rio.open_info(path) if (rio := _rio()) else None
    except Exception:  # noqa: BLE001 - coverage is advice; the map draws without it
        return None
    if not info or not info.get("crs"):
        return None
    try:
        bx0, by0, bx1, by1 = info["bounds"]
        t = gk.transformer(info["crs"], display_crs)
        n = 25
        xs, ys = np.linspace(bx0, bx1, n), np.linspace(by0, by1, n)
        lx, ly = t.transform(np.full(n, bx0), ys)
        rx, ry = t.transform(np.full(n, bx1), ys)
        bxx, byy = t.transform(xs, np.full(n, by0))
        txx, tyy = t.transform(xs, np.full(n, by1))
        box = (float(np.nanmax(lx)), float(np.nanmax(byy)), float(np.nanmin(rx)), float(np.nanmin(tyy)))
    except Exception:  # noqa: BLE001
        return None
    if not all(np.isfinite(box)):
        return None
    w0, w1, w2, w3 = (float(v) for v in win)
    eps = 1e-6 * max(w2 - w0, w3 - w1)
    return (box[0] if box[0] > w0 + eps else None, box[1] if box[1] > w1 + eps else None,
            box[2] if box[2] < w2 - eps else None, box[3] if box[3] < w3 - eps else None)


def drop_empty_sides(lim: tuple | None, valid: np.ndarray, transform, band: int = 3, min_share: float = 0.1) -> tuple | None:
    """A file's end shows only where its data reaches it: a side whose last few cells inside the end are (almost) all nodata (a population
    disc, a DEM masked to a coast) is opened, so the frame is not held to an edge no one can see."""
    if not lim:
        return lim
    v = np.asarray(valid, bool)
    rows, cols = v.shape
    a, c, e, f = float(transform.a), float(transform.c), float(transform.e), float(transform.f)
    out = list(lim)
    for i, x in enumerate(lim):
        if x is None:
            continue
        if i in (0, 2):
            k = int(round((x - c) / a))
            sl = v[:, max(0, k):min(cols, k + band)] if i == 0 else v[:, max(0, k - band):min(cols, k)]
        else:
            k = int(round((x - f) / e)) if e else 0
            sl = v[max(0, k - band):min(rows, k), :] if i == 1 else v[max(0, k):min(rows, k + band), :]
        if not sl.size or sl.mean() < min_share:
            out[i] = None
    return tuple(out) if any(x is not None for x in out) else None


def merge_limits(a: tuple | None, b: tuple | None) -> tuple | None:
    """The tighter of two limit boxes, side by side (None is open)."""
    if a is None:
        return b
    if b is None:
        return a
    pick = (max, max, min, min)
    return tuple(None if x is None and y is None else (x if y is None else y if x is None else f(x, y)) for f, x, y in zip(pick, a, b))


def first_visible(plan) -> tuple:
    """The frame the map is fitted to before the overlays move it (no padding beyond the template's own)."""
    import layout as lo
    return lo.Frame.fit(lo.rect_of(plan.tpl["map"]), plan.extent, framing.padding(plan.spec)).visible


def clearable(lim: tuple | None, vis) -> tuple | None:
    """The sides of `lim` the fit can clear: those outside the first frame, or inside it by at most CLAMP_SLACK of its size. A side deeper in
    is the raster's own shape (it covers part of the map), not a short read; it is left to MAP-CART-040."""
    if not lim:
        return None
    x0, y0, x1, y1 = (float(v) for v in vis)
    sx, sy = CLAMP_SLACK * (x1 - x0), CLAMP_SLACK * (y1 - y0)
    out = (lim[0] if lim[0] is not None and lim[0] <= x0 + sx else None, lim[1] if lim[1] is not None and lim[1] <= y0 + sy else None,
           lim[2] if lim[2] is not None and lim[2] >= x1 - sx else None, lim[3] if lim[3] is not None and lim[3] >= y1 - sy else None)
    return out if any(v is not None for v in out) else None


def open_sides_mask(valid: np.ndarray, transform, lim: tuple | None) -> np.ndarray:
    """`valid` with the cells past each clearable data edge marked valid, so feather_edge does not fade the relief toward an edge the frame
    will stay inside of (the fade showed as a pale band along the frame)."""
    if not lim:
        return valid
    v = np.asarray(valid, bool).copy()
    a, c, e, f = float(transform.a), float(transform.c), float(transform.e), float(transform.f)
    rows, cols = v.shape
    if lim[0] is not None:
        v[:, :max(0, min(cols, int(np.ceil((lim[0] - c) / a)) + 1))] = True
    if lim[2] is not None:
        v[:, max(0, min(cols, int(np.floor((lim[2] - c) / a)) - 1)):] = True
    if lim[3] is not None and e:
        v[:max(0, min(rows, int(np.ceil((lim[3] - f) / e)) + 1)), :] = True
    if lim[1] is not None and e:
        v[max(0, min(rows, int(np.floor((lim[1] - f) / e)) - 1)):, :] = True
    return v


def fills_extent(plan, lim_box) -> bool:
    """Whether a raster whose footprint is `lim_box` (None sides open) holds FILL_SHARE of the map's extent."""
    ext = plan.extent
    x0 = max(float(ext[0]), lim_box[0] if lim_box[0] is not None else -np.inf)
    y0 = max(float(ext[1]), lim_box[1] if lim_box[1] is not None else -np.inf)
    x1 = min(float(ext[2]), lim_box[2] if lim_box[2] is not None else np.inf)
    y1 = min(float(ext[3]), lim_box[3] if lim_box[3] is not None else np.inf)
    ea = max(float(ext[2] - ext[0]), 1e-12) * max(float(ext[3] - ext[1]), 1e-12)
    return max(0.0, x1 - x0) * max(0.0, y1 - y0) >= FILL_SHARE * ea


def record_coverage(plan, win) -> None:
    """After the rasters are read: plan.raster_window, and plan.raster_limits from every relief picture and every raster layer that fills the
    extent (render keeps the frame inside them); each picture keeps its own limits for MAP-CART-040."""
    plan.raster_window = tuple(float(v) for v in win)
    lims = None
    for b in plan.basemap:
        if b.get("kind") == "hillshade" and (b.get("image") or {}).get("limits") is not None:
            lims = merge_limits(lims, b["image"]["limits"])
    ext = (plan.spec.get("extent") or {}) if isinstance(plan.spec.get("extent"), dict) else {}
    own_box = str(ext.get("mode") or "") == "bbox" and bool(ext.get("bbox"))
    for l in plan.layers:
        im = (l.raster or {}).get("image") if l.kind == "raster" else None
        if im and im.get("limits") is not None and own_box and (l.raster or {}).get("src") == "file" and fetched_for_box(plan, l, ext):
            # 5.22.0 (run day 3, item 9): a raster fetched for the map's own lon/lat box is that box, and in a projected map the box is a
            # tilted shape inside the frame (Black Marble round the Suez Canal: bare corners, MAP-CART-040). The frame is fitted inside the
            # data, and the note gives the lon/lat envelope of the frame to fetch for to keep the whole box
            lims = merge_limits(lims, im["limits"])
            env = window_wgs84(plan, first_visible(plan))
            plan.notes.append(f"raster '{l.id}': it was fetched for the map's box, which is a tilted shape in {plan.crs}; the frame is fitted inside "
                              f"its data. To keep the whole box, fetch it for the frame's envelope {', '.join(f'{v:.4f}' for v in env)}")
            continue
        if im and im.get("limits") is not None and own_box and (l.raster or {}).get("src") == "file":
            # 5.10.0: a picture from a file under a MapSpec that names its box does not move the frame: the box is the
            # person's, and a series of files with edges a little apart kept moving the frame from year to year. Where the picture stops
            # short of the frame it shows, and MAP-CART-040 says so.
            plan.notes.append(f"raster '{l.id}': the frame stays on the extent's box (a picture from a file does not move it)")
            continue
        if im and im.get("limits") is not None:
            if fills_extent(plan, im["limits"]):
                lims = merge_limits(lims, im["limits"])
            else:
                im["partial"] = True                  # a raster that covers part of the map ends inside it by design
    # style.look classic draws what 0.16 drew, frame included (tests/golden/classic is never regenerated); MAP-CART-040 still says so
    plan.raster_limits = None if getattr(plan, "look", "classic") == "classic" else clearable(lims, first_visible(plan))


BOX_MATCH = 0.02                   # 5.22.0: a file's lon/lat bounds within this share of the box's size of the MapSpec's box were fetched for it


def fetched_for_box(plan, l, ext: dict) -> bool:
    """5.22.0 (run day 3, item 9): whether a raster file's lon/lat bounds are the MapSpec's extent box (it was fetched for that box), in a map
    whose CRS is not lon/lat (where the box is a rectangle and nothing is tilted)."""
    try:
        if str(plan.crs).upper() in ("EPSG:4326", "OGC:CRS84"):
            return False
        b = [float(v) for v in ext.get("bbox")]
        info = _rio().open_info(l.raster["path"])
        bx0, by0, bx1, by1 = info["bounds"]
        t = gk.transformer(info["crs"], "EPSG:4326")
        xs, ys = t.transform([bx0, bx1, bx0, bx1], [by0, by0, by1, by1])
        fb = (min(xs), min(ys), max(xs), max(ys))
        tol_x, tol_y = BOX_MATCH * max(b[2] - b[0], 1e-9), BOX_MATCH * max(b[3] - b[1], 1e-9)
        return all(abs(p_ - q_) <= (tol_x if k % 2 == 0 else tol_y) for k, (p_, q_) in enumerate(zip(fb, b)))
    except Exception:  # noqa: BLE001 - not known: the 5.10 rule (the frame stays on the box)
        return False


def prepare(plan) -> None:
    """After the extent: every raster, hillshade and contour layer is read for the window, coloured and placed; then terrain as context."""
    import map_plan as mp
    todo = [l for l in plan.layers if l.role in RASTER_ROLES]
    tier = mp.scale_tier(mp.scale_denominator(plan))["tier"]
    want, why, explicit = terrain_wanted(plan.spec, tier)
    if not todo and not want:
        why_off = terrain_wanted(plan.spec, tier)[1]
        if "tier" in why_off:
            plan.notes.append(f"terrain: not drawn ({why_off})")
        flat_topographic(plan, why_off)
        return
    win = window(plan)
    shape = window_shape(plan, win)
    for l in todo:
        if l.role == "raster":
            raster_layer(plan, l, win, shape)
        elif l.role == "hillshade":
            hillshade_layer(plan, l, win, shape)
        else:
            contour_layer(plan, l, win, shape)
    if want:
        terrain_context(plan, win, shape, why, explicit, tier)
    elif "tier" in why:
        plan.notes.append(f"terrain: not drawn ({why})")
    flat_topographic(plan, why if not want else "no DEM could be read for the window")
    record_coverage(plan, win)


def flat_topographic(plan, why: str) -> None:
    """5.23.0 (cold read of the golden topographic map): a topographic map that ends with neither relief nor contours is a flat map whose
    title may promise high ground the reader cannot see; it is said (MAP-TER-010 WARN, offline too), never shipped quietly."""
    if not is_topographic(plan.spec):
        return
    has_relief = any(b.get("kind") == "hillshade" for b in plan.basemap or [])
    has_contours = any(getattr(l, "role", None) in ("contour", "contours") or str(getattr(l, "id", "")).endswith("contours") for l in plan.layers)
    if has_relief or has_contours or any(f.get("id") == "MAP-TER-010" for f in plan.findings):
        return
    import re as _re
    plan.findings.append(finding("MAP-TER-010", "WARN", "a topographic map with no relief and no contours: it is drawn flat ("
                                 + _re.sub(r"\s+", " ", str(why)).strip()[:200] + "), so the lie of the land it is for cannot be seen. Give it "
                                 "a DEM (terrain.source: a GeoTIFF, or build where one can be fetched), or say with the map that the ground is not shown"))


_PROBE: dict | None = None


class WindowProbe(Exception):
    """5.9.0: raised in place of a library raster's read when probe_window asks only where the read would be."""


def probe_window(spec_path, layer: str | None = None, *, template: str | None = None, brand: str | None = None, values: dict | None = None) -> dict:
    """5.9.0: the window (WGS 84) a build of this MapSpec reads its library raster layer for, found by planning the map up to that read and
    stopping there: nothing is fetched. A series read for these bounds and a layer's dates fills the very cache entries the build then reads.
    -> {layer, bounds, entry, source}."""
    global _PROBE
    import map_plan as mp
    _PROBE = {"want": layer}

    def edit(spec):                                       # a MapSpec written for an atlas by time is planned as its first period
        if values:
            filled = gc.fill_text(spec, values)
            spec.clear()
            spec.update(filled)
    try:
        mp.prepare(spec_path, template=template, brand=brand, spec_edit=edit)
    except WindowProbe:
        got = {k: _PROBE[k] for k in ("layer", "bounds", "entry", "source")}
        return got
    except mp.PlanError as ex:
        raise RasterLayerError(f"the MapSpec cannot be planned to find its window: {str(ex).splitlines()[0]}", gc.EXIT_USAGE) from None
    finally:
        _PROBE = None
    raise RasterLayerError(f"the MapSpec has no library raster layer{f' {layer!r}' if layer else ''} read for its window", gc.EXIT_USAGE)


def _source_path(plan, l, win, shape=(512, 512)) -> tuple[str, dict | None, list]:
    """(local path, fetch record or None, findings) for a raster-role layer: its file, the population raster fetched for the window, or the DEM."""
    info = l.raster or {}
    src = info.get("src")
    if src == "file":
        return info["path"], None, []
    if src == "pop":
        import raster_fetch as rf
        if _PROBE is not None and _PROBE.get("want") in (None, l.id):
            _PROBE.update({"layer": l.id, "bounds": read_window_wgs84(plan, win, info["entry_id"]), "entry": info["entry_id"], "source": dict(l.spec.get("source") or {})})
            raise WindowProbe(l.id)
        try:
            r = rf.raster_for(info["entry_id"], read_window_wgs84(plan, win, info["entry_id"]), variant=(l.spec.get("source") or {}).get("variant"),
                              params=l.spec.get("source") or {})
        except Exception as ex:  # noqa: BLE001 - RasterFetchError, or a service failure under it
            raise RasterLayerError(f"layer '{l.id}': {ex}", gc.EXIT_RUNTIME)
        return r["path"], r["record"], r["findings"]
    if src == "dem":
        import terrain_fetch as tf
        if _PROBE is not None and _PROBE.get("want") in (None, l.id):        # 5.15.0 (R1): an elevation layer's window, for raster_fetch --spec
            _PROBE.update({"layer": l.id, "bounds": read_window_wgs84(plan, win, info["entry_id"]), "entry": info["entry_id"], "source": dict(l.spec.get("source") or {})})
            raise WindowProbe(l.id)
        cfg = terrain_config(plan.spec)
        source = tf.source_for_entry(info["entry_id"]) or "terrarium"          # 5.15.0 (R1): GEBCO is GEBCO, not Terrarium
        r = fetch_dem(plan, win, shape, source, cfg["terms_acknowledged"] or bool((l.spec.get("source") or {}).get("terms_acknowledged")), cfg.get("resolution_m"),
                      max_px=sheet_cap(plan, PRINT_MAX_PX // 2), only=tf.is_national(source))
        if not r["ok"]:
            raise RasterLayerError(f"layer '{l.id}': {gc.why_refused(r['findings'])}", gc.EXIT_REFUSED)
        return r["path"], r["record"], r["findings"]
    raise RasterLayerError(f"layer '{l.id}': no raster source")


def is_colour_picture(info: dict | None) -> bool:
    """5.24.4 (run 11, item 33.13): a file whose first three bands say red, green and blue (photometric RGB, as imagery.py writes a true- or
    false-colour composite) is a picture. A time-lapse of such files drew each frame as one band on the brand's ramp, with a 17-255 legend."""
    ci = [str(c).lower() for c in (info or {}).get("colorinterp") or []]
    return int((info or {}).get("bands") or 0) >= 3 and ci[:3] == ["red", "green", "blue"]


def rgb_asked(given: dict, edef: dict) -> bool:
    return bool(given.get("rgb", edef.get("rgb")))


def raster_layer(plan, l, win, shape) -> None:
    """`role: raster`: the window read at the export's pixel size, coloured on the brand's ramp, placed by its box; legend from the entries."""
    if (l.raster or {}).get("src") == "service":
        return service_layer(plan, l, win, shape)
    import classify as cf
    import legend as lg
    import map_plan as mp
    rio = _rio()
    t = plan.tokens
    est = ((getattr(l, "entry", None) or {}).get("style") or {})
    variant = str((l.spec.get("source") or {}).get("variant") or "")
    if not variant and ((getattr(l, "entry", None) or {}).get("delivery") or {}).get("stac"):
        variant = str((l.spec.get("source") or {}).get("product") or "")       # 5.10.0: imagery's product picks its drawing (ndvi, ndwi, mndwi)
    cogb = ((getattr(l, "entry", None) or {}).get("delivery") or {}).get("cog") or {}
    if not variant and cogb.get("variants"):
        variant = str(cogb.get("default_variant") or cogb["variants"][0])
    edef = est.get("raster") or {}                                       # 5.2.0: the entry's own drawing defaults (nodata, unit, ends), under the layer's
    edef = {**{k: v for k, v in edef.items() if k != "variants"}, **((edef.get("variants") or {}).get(variant) or {})}
    cfg = raster_cfg({**l.spec, "raster": {**edef, **(l.spec.get("raster") or {})}})
    if (getattr(plan, "mode", "print") == "screen" and cfg["ramp"] == "sequential" and "reverse" not in (l.spec.get("raster") or {})
            and "reverse" not in edef):
        # 5.20.1 (run day 3, item 9): on the dark theme a magnitude brightens, not darkens: night lights drawn on the light ramp read inverted
        # (the brightest towns darkest). raster.reverse: false keeps the light theme's direction.
        cfg["reverse"] = True
        plan.notes.append(f"layer '{l.id}': dark theme: the sequential ramp runs dark to light, so the highest values are the brightest")
    if cfg["ramp"] == "hypsometric" and "sea" not in (l.spec.get("raster") or {}) and "sea" not in edef and not any(float(b) < 0 for b in cfg["classes"] or []):
        import themes
        eid = (getattr(l, "entry", None) or {}).get("id") or (l.spec.get("provenance") or {}).get("library_entry")
        if themes.holds_sea_floor(eid) is False:         # its ground under sea level is ground, and its sea is no depth
            cfg["sea"] = False
            plan.notes.append(f"layer '{l.id}': {eid} is a model of the land, so nothing of it is drawn as sea (raster.sea: true draws it)")
    own = entry_classes(getattr(l, "entry", None)) if not variant or variant in (est.get("classes_for") or [variant]) else {}
    given = l.spec.get("raster") or {}
    if own and not given.get("ramp") and not given.get("classes"):       # 5.2.0: a classed library raster is drawn as its classes unless told otherwise
        cfg["ramp"] = "categorical"
        cfg["resampling"] = str(given.get("resampling") or "nearest")
    path, fetch_rec, fs = _source_path(plan, l, win, shape)
    decisions.read_from(l, fetch_rec)
    plan.findings += [{**f, "layer": l.id} for f in fs]
    info = rio.open_info(path)
    # 5.25.11 (run 18, issue 54-10): classes of a continuous surface (slope from a 30 m DEM) read at twice the source's cells stood in stair
    # steps at print size; its values are read finer (bilinear), so the class edges follow the surface smoothly
    if not given.get("resampling") and cfg["resampling"] == "bilinear" and not rgb_asked(given, edef) and whole_steps(rio, path, win, plan.crs, cfg):
        cfg["resampling"] = "nearest"
        plan.notes.append(f"layer '{l.id}': it holds a few whole numbers only, so each cell is drawn at its own value (raster.resampling: bilinear smooths them)")
    smooth_ = bool(given.get("classes") or cfg["cut"] or cfg["classes"] and not edef.get("classes")) and cfg["ramp"] != "categorical" and cfg["resampling"] == "bilinear"
    part, shape = file_window(plan, info, win, shape)
    shp = native_limited(shape, part, info, plan.crs, factor=CLASS_EDGE_FACTOR if smooth_ else 2.0)
    # 5.3.0: a colour picture (satellite or aerial imagery, a tinted relief) is drawn as it is: three bands as red, green and blue, no ramp and
    # no legend. Asked with raster: {rgb: true} (or [3, 2, 1]); taken for granted for imagery this build fetched and for an entry that says so.
    rgb = given.get("rgb", edef.get("rgb"))
    if rgb is None:
        rgb = bool(fetch_rec and fetch_rec.get("product") in ("true-color", "false-color")) or is_colour_picture(info)
    picture = bool(rgb) and int(info.get("bands") or 0) >= 3
    if rgb and not picture:
        raise RasterLayerError(f"layer '{l.id}': raster.rgb needs a file with three bands; {Path(path).name} has {info.get('bands')}")
    try:
        g = rio.read_window(path, part, plan.crs, out_shape=shp, band=([int(b) for b in rgb] if isinstance(rgb, (list, tuple)) else [1, 2, 3]) if picture else cfg["band"],
                            resampling=str(given.get("resampling") or "bilinear") if picture else cfg["resampling"], nodata=cfg["nodata"])
    except rio.RasterError as ex:
        raise RasterLayerError(f"layer '{l.id}': {ex}", gc.EXIT_RUNTIME)
    if smooth_ and not picture:
        sm = given.get("smooth")
        if sm is None and str((plan.spec or {}).get("intent") or "") == "field":
            sm = FIELD_SMOOTH_CELLS
        sm = FIELD_SMOOTH_CELLS if sm is True else (float(sm) if isinstance(sm, (int, float)) and not isinstance(sm, bool) else 0.0)
        if sm > 0:
            g.array = smooth_field(g.array, sm * px_per_cell(shp, part, info, plan.crs))
            l.transformations.append(f"the values are smoothed over {sm:g} source cell(s) before classing (raster.smooth), so class edges "
                                     "follow the field and do not stair-step")
    pic = None
    if picture:
        pm = np.ma.asarray(g.array)
        seen = ~np.ma.getmaskarray(pm).any(axis=0)
        px = np.ma.filled(pm, 0)
        if info.get("nodata") is None and cfg["nodata"] is None:
            # 5.24.2 (run 11, items 32.9 and 32.13): a mosaic with no nodata value (NAIP, 35 percent covered) filled its gaps with 0 in every
            # band, and they were drawn as blank rectangles; a cell 0 in all three bands is a gap, transparent, and the share drawn is said
            seen &= ~(px == 0).all(axis=0)
        cover = float(seen.mean()) * (part[2] - part[0]) * (part[3] - part[1]) / ((win[2] - win[0]) * (win[3] - win[1])) if seen.size else 0.0
        l.raster["coverage"] = round(cover, 3)
        if 0 < cover < 0.9:
            plan.findings.append({"id": "MAP-CART-040", "severity": "INFO", "layer": l.id,
                                  "message": f"layer '{l.id}': the picture covers {cover:.0%} of the map window; the rest is left clear (no scene was "
                                             "taken there), and the legend says so"})
            l.spec.setdefault("legend", {}).setdefault("note", f"Imagery covers {cover:.0%} of the map")
        if str(info.get("dtype")) != "uint8":                 # a picture kept in another type is scaled to its own 2nd to 98th percentile
            v = px[:, seen] if seen.any() else px.reshape(3, -1)
            lo_, hi_ = (np.percentile(v, 2), np.percentile(v, 98)) if v.size else (0.0, 1.0)
            px = np.clip((px.astype(float) - lo_) / max(float(hi_ - lo_), 1e-9), 0, 1) * 255
        px = np.clip(px, 0, 255)
        tr_ = picture_treatment(plan, l, given)
        if tr_ == "muted":
            px = mute_picture(px, t["background"])
            plan.notes.append(f"layer '{l.id}': the picture is the ground under the data, so it is drawn muted ({MUTE_DESAT:.0%} less colour, lifted "
                              f"{MUTE_LIFT:.0%} toward the page); raster.treatment: natural keeps its own colours")
        l.raster["treatment"] = tr_
        if seen.any():
            l.raster["median_rgb"] = [int(np.median(px[i][seen])) for i in range(3)]
        pic = np.concatenate([px.astype("uint8"), np.where(seen, 255, 0).astype("uint8")[None]])
        g = type("G", (), {"array": np.ma.masked_array(px[0].astype(float), mask=~seen), "bounds": g.bounds, "transform": g.transform})()
    cfg["opacity"] = auto_opacity(plan, l, cfg, picture)
    a = np.ma.masked_invalid(np.ma.asarray(g.array, dtype=float))
    if cfg["nodata"] is not None:
        a = np.ma.masked_where(np.ma.filled(a, np.nan) == float(cfg["nodata"]), a)
    if a.count() == 0:
        raise RasterLayerError(f"layer '{l.id}': the raster holds no value inside the map window (it lies elsewhere, or it is all nodata)")
    if cfg["cut"] and pic is None:
        cfg["classes"] = cut_as_asked(cfg["cut"], a)
    alpha = 255
    etitle = ((est.get("titles") or {}).get(variant) if variant else None) or est.get("title")
    title = lg._layer_title(l.spec if (l.spec.get("title") or (l.spec.get("legend") or {}).get("title") or not etitle) else {**l.spec, "title": str(etitle)})
    unit = cfg["unit"]
    # 5.21.3 (run day 7, item 20): "People per km², 2020 (people per km²)": the unit is looked for in the title whatever its case
    legend_title = title + (f" ({unit})" if unit and str(unit).lower() not in title.lower() else "")
    lspec = l.spec | {"title": legend_title, "legend": {**(l.spec.get("legend") or {}), "title": legend_title}}
    if pic is not None:
        png = png_bytes(pic)
        l.legend_block = None
        l.spec["_picture"] = True                         # the legend check passes a picture by (MAP-CART-005)
        l.colors, l.palette_kind = [], None
        if fetch_rec and fetch_rec.get("scene_dates"):
            d0, d1 = fetch_rec["scene_dates"]
            plan.notes.append(f"layer '{l.id}': a picture taken {d0 if d0 == d1 else f'between {d0} and {d1}'} ({len(fetch_rec.get('scenes') or [])} scene(s), "
                              f"{fetch_rec.get('collection')}); say the date on the map where it matters")
        what = {"true-color": "true colour (red, green, blue)", "false-color": "false colour (near infrared, red, green)"}.get(str((fetch_rec or {}).get("product")), "three bands as red, green and blue")
        how = f"as a picture in {what}, as its publisher's values give it; nothing is coloured by the map"
    elif cfg["ramp"] == "hypsometric":                 # 5.15.0 (R7): land and sea, each arm stretched over its own classes
        breaks, labels, colors, how = hypsometric_classes(l, cfg, a, t, plan, None if cfg["sea"] is False else window_extremes(path, win, plan.crs, cfg["band"], cfg["nodata"]))
        _told_apart(plan, l, cfg, colors, None)
        png, entries = rio.to_png(a, colors, classes=breaks, class_labels=labels, alpha=alpha, fmt=_fmt)
        items = [{"label": e["label"], "fill": col, "stroke": t["legend_frame"], "opacity": cfg["opacity"]} for e, col in zip(entries, colors)]
        l.legend_block = {"layer": l.id, "title": legend_title, "kind": "classes", "items": items, "note": (l.spec.get("legend") or {}).get("note"),
                          "breaks": [float(b) for b in breaks]}
        l.colors, l.palette_kind = colors, "diverging"
    elif cfg["ramp"] == "categorical":
        if cfg.get("groups"):                             # 5.22.0 (run day 7, item 19): classes merged into the groups asked for, in the brand's colours
            import raster_groups as rgp
            try:
                whole = a
                a, glabels, gnotes = rgp.apply(a, cfg["groups"], own, cfg["labels"] if isinstance(cfg["labels"], dict) else None)
            except rgp.RasterGroupsError as ex:
                raise RasterLayerError(f"layer '{l.id}': {ex}") from None
            plan.notes += [f"layer '{l.id}': {n_}" for n_ in gnotes]
            own, cfg["labels"] = rgp.own_of(whole, a, glabels, cfg["groups"], own, t), glabels
        vals = np.unique(a.compressed())
        import map_look
        publisher = bool(own) and str(given.get("colors") or "publisher").lower() != "brand" and all(own.get(float(v), {}).get("color") for v in vals)
        if publisher:                                     # 5.2.0: the publisher's class colours (the entry's style.classes), as a service picture keeps its own
            colors = [own[float(v)]["color"] for v in vals]
        else:
            if len(vals) > len(t["categorical"]):
                # 5.21.3 (run day 7, item 19): classes are names, not amounts, so a sequential ramp (the old advice) would rank them. ESA
                # WorldCover around Lagos has 9 classes and the brand 8 colours: the publisher's own class colours are drawn when the entry
                # carries them, and the message says how to keep the brand's (fewer classes: raster.labels names them, raster.groups is TODO)
                if own and all(own.get(float(v), {}).get("color") for v in vals):
                    publisher = True
                    colors = [own[float(v)]["color"] for v in vals]
                    plan.notes.append(f"layer '{l.id}': {len(vals)} classes are more than the brand's {len(t['categorical'])} categorical colours, so "
                                      "the publisher's own class colours are drawn (the library entry's legend); a window with fewer classes takes the brand's")
                else:
                    raise RasterLayerError(f"layer '{l.id}': {len(vals)} classes are more than the brand's {len(t['categorical'])} categorical colours, and "
                                           "the library entry has no class colours of its own; merge them with raster.groups ([{label: Trees, classes: [10, 95]}, "
                                           "...], at most as many groups as the brand has colours), make the window smaller, or bring the raster with fewer "
                                           "classes (a sequential ramp would rank names that have no order)")
            else:
                colors = map_look.categorical_pick(t, len(vals))
                colors = [own[float(v)]["color"] if own.get(float(v), {}).get("asked") else c for v, c in zip(vals, colors, strict=True)]
        breaks = [float(x + y) / 2 for x, y in zip(vals, vals[1:])]
        labels_map = {str(_num(k)): v["label"] for k, v in own.items()}
        labels_map.update({str(k): str(v) for k, v in (cfg["labels"] or {}).items()} if isinstance(cfg["labels"], dict) else {})
        labels = [labels_map.get(str(_num(v)), str(_num(v))) for v in vals]
        if len(vals) == 1:
            png, entries = rio.to_png(a, [colors[0], colors[0]], vmin=float(vals[0]), vmax=float(vals[0]) + 1, alpha=alpha)
        else:
            png, entries = rio.to_png(a, colors, classes=breaks, class_labels=labels, alpha=alpha)
        items = [{"label": lab, "fill": col, "stroke": t["legend_frame"], "opacity": cfg["opacity"]} for lab, col in zip(labels, colors)]
        l.legend_block = {"layer": l.id, "title": legend_title, "kind": "categories", "items": items, "note": (l.spec.get("legend") or {}).get("note")}
        l.colors, l.palette_kind = colors, "categorical"
        how = (f"{len(vals)} groups, each in the colour it asks for or in its largest class's own" if publisher and cfg.get("groups")
               else f"{len(vals)} classes in the publisher's own colours (the library entry's legend)" if publisher
               else f"{len(vals)} categories in the brand's categorical colours")
    elif cfg["classes"]:
        breaks, ends = fixed_or_edges(cfg, a)
        pk = "diverging" if cfg["ramp"] == "diverging" else "sequential"
        if pk == "diverging":
            # 5.25.11 (run 17, issue j): the classes turn on the midpoint (raster.midpoint, else 0 when the values run both sides of it):
            # each arm has as many colours as it has classes, so the neutral sits at zero and not at the middle class of the list
            tt = temperature_ramp(plan, l, cfg, t)
            if tt is not None:                                   # 5.25.12 (run 19, 57-17): cool to the brand's warm colour, low values cool
                colors = centred_diverging(tt, breaks, _midpoint_of(cfg, a), bool(cfg["reverse"]))
            else:
                rev_ = cfg["reverse"] or warm_high_reversed(plan, l, cfg, t)
                colors = centred_diverging(t, breaks, _midpoint_of(cfg, a), rev_)
        else:
            import raster_groups as rgp
            other = rgp.other_hue_ramp(t) if not cfg.get("ramp_asked") and rgp.shares_ramp_with_choropleth(plan, l) else None      # as for a ramp: apart from the areas over it
            colors = cf.ramp_pick(other, len(breaks) + 1, cfg["reverse"], even_lightness=True) if other else cf.palette(t, pk, len(breaks) + 1, cfg["reverse"])["colors"]
        # 5.25.11 (suite): only where water lies beside the grid (map_plan.water_near_box), as for area classes
        import map_plan as _mpw
        import map_look as _ml
        field_ = pk == "diverging" and temperature_ramp(plan, l, cfg, t) is not None
        colors, moved_ = (_ml.water_apart(colors, t.get("water"), t.get("label"), _ml.FIELD_WATER_MIN_DE if field_ else _ml.WATER_MIN_DE)
                          if _mpw.water_near_box(plan, g.bounds, plan.crs) else (colors, []))
        if moved_:
            plan.notes.append(f"layer '{l.id}': the class{'es' if len(moved_) > 1 else ''} {', '.join(moved_)} came out in the water's colour, so "
                              f"{'they are' if len(moved_) > 1 else 'it is'} drawn a step darker on {'their' if len(moved_) > 1 else 'its'} own hue")
        labels = list(cfg["labels"]) if isinstance(cfg["labels"], list) and len(cfg["labels"]) == len(breaks) + 1 else None
        if labels is None and isinstance(cfg["labels"], list):
            raise RasterLayerError(f"layer '{l.id}': raster.labels has {len(cfg['labels'])} entries but raster.classes makes {len(breaks) + 1} classes"
                                   + (" (the first and last values given are the data's own ends, so they are class edges)" if any(ends) else ""))
        if labels is None and any(ends):                  # 1.2.0: edges given at the data's ends label the end classes as ranges
            given = sorted(float(x) for x in cfg["classes"])
            lo_e, hi_e = (given[0] if ends[0] else None), (given[-1] if ends[1] else None)
            labels = _edge_labels(breaks, lo_e, hi_e, _fmt)
        png, entries = rio.to_png(a, colors, classes=breaks, class_labels=labels, alpha=alpha, fmt=_fmt)
        cal = None
        if getattr(plan, "look", "classic") != "classic" and pk == "sequential":        # 0.20.0: value by alpha, class by class
            import map_look
            cal = map_look.class_alphas(len(breaks) + 1)
            cal = _told_apart(plan, l, cfg, colors, cal)
            png = _scale_alpha(png, np.asarray(cal)[np.digitize(np.ma.filled(a, np.nan), breaks)] if cal else None)
        items = [{"label": e["label"], "fill": col, "stroke": t["legend_frame"], "opacity": cfg["opacity"] * (cal[i] if cal else 1.0)}
                 for i, (e, col) in enumerate(zip(entries, colors))]   # the token, not the LUT's rounding
        l.legend_block = {"layer": l.id, "title": legend_title, "kind": "classes", "items": items, "note": (l.spec.get("legend") or {}).get("note"),
                          "breaks": [float(b) for b in breaks]}
        l.colors, l.palette_kind = colors, pk
        how = f"{len(breaks) + 1} classes at {', '.join(_fmt(b) for b in breaks)} on the brand's {pk} ramp"
    else:
        pk = cfg["ramp"]
        ramp = list(t["diverging_ramp" if pk == "diverging" else "sequential_ramp"])
        import raster_groups as rgp
        if pk == "sequential" and not cfg.get("ramp_asked") and rgp.shares_ramp_with_choropleth(plan, l):
            # a raster and classed areas on the one sequential ramp read as one layer (people beside wards or buildings); the raster takes
            # the brand's other hue (the far arm of its diverging ramp), on every output
            other = rgp.other_hue_ramp(t)
            if other:
                ramp = other
                plan.notes.append(f"layer '{l.id}': drawn on the brand's other hue (its diverging ramp's far arm), so it does not read as the "
                                  "classed areas on the sequential ramp beside it (raster.ramp: sequential keeps the sequential ramp)")
        holes = pk == "sequential" and rgp.speckled(a)
        if holes:                                         # an empty cell shows the land, so the lowest value is a colour seen on the land
            ramp = rgp.off_the_land(ramp, t["land"])
            plan.notes.append(f"layer '{l.id}': its cells lie among empty ones, so the ramp starts at a colour that shows on the land and does not fade")
        elif pk == "sequential" and cfg["from_land"]:
            ramp = [t["land"]] + ramp                     # a continuous surface starts at the land colour, so its low values fade into the ground
        if cfg["reverse"] or (pk == "diverging" and warm_high_reversed(plan, l, cfg, t)):
            ramp = ramp[::-1]
        vmin, vmax = cfg["vmin"], cfg["vmax"]
        data = a.compressed()
        stretch = rgp.stretch_for(cfg, data, pk, getattr(plan, "look", "classic"))
        fmt_ = _fmt
        if stretch == "log":                              # 5.22.0 (run day 7, item 19): a skewed count stretched on its logarithm
            a, data, fmt_ = rgp.log_values(a), rgp.log_values(data), rgp.log_fmt(_fmt)
            vmin = None if vmin is None else float(np.log10(1.0 + max(float(vmin), 0.0)))
            vmax = None if vmax is None else float(np.log10(1.0 + max(float(vmax), 0.0)))
            plan.notes.append(f"layer '{l.id}': the values are strongly skewed, so the ramp runs on their logarithm (raster.stretch: linear keeps it even)")
        lo = float(vmin) if vmin is not None else float(np.percentile(data, 2))
        hi = float(vmax) if vmax is not None else float(np.percentile(data, 98))
        if pk == "diverging":
            mid = float(cfg["midpoint"]) if cfg["midpoint"] is not None else (0.0 if data.min() < 0 < data.max() else float(np.median(data)))
            r = max(abs(lo - mid), abs(hi - mid), 1e-9)
            if cfg["vmin"] is None and cfg["vmax"] is None:
                r = nice_round(r, "up")
                lo, hi = mid - r, mid + r
        else:
            nice = (lambda v, how: rgp.on_values(v, nice_round, how)) if stretch == "log" else nice_round
            if cfg["vmin"] is None:
                # 5.24.2 (run 10, item 30.13): ground a hair below zero (a DEM's -0.77 m at the shore) starts the ramp at 0, not at "-0.77"
                lo = 0.0 if abs(lo) < 0.02 * max(hi - lo, 1e-9) and (lo >= 0 or data.min() > -0.05 * max(hi, 1e-9)) else nice(lo, "down")
            if cfg["vmax"] is None:
                hi = nice(hi, "nearest")
            if hi <= lo:
                hi = lo + 1.0
        mid_ = mid if pk == "diverging" else None
        if mid_ is not None and lo < mid_ < hi and abs((lo + hi) / 2 - mid_) > 1e-9 * (hi - lo):
            # 5.25.11 (run 17, issue q): vmin and vmax set apart from the midpoint put the ramp's neutral at their middle, not at the
            # midpoint, and the key's middle stop named a value the neutral is not drawn at. Each side is stretched on its own
            a2 = piecewise_mid(a, lo, mid_, hi)
            png, entries = rio.to_png(a2, ramp, vmin=-1.0, vmax=1.0, alpha=alpha, fmt=fmt_)
            for e in entries:
                e["_pos"] = (float(e["value"]) + 1.0) / 2.0          # where on the ramp, which is no longer even in value
                e["value"] = unpiece(float(e["value"]), lo, mid_, hi)
                e["label"] = fmt_(e["value"])
        else:
            png, entries = rio.to_png(a, ramp, vmin=lo, vmax=hi, alpha=alpha, fmt=fmt_)
            if stretch == "log" and len(entries) == 5:
                at = rgp.on_values((lo + hi) / 2, lambda v, _how: float(f"{v:.1g}"), "nearest")      # the middle label where a round number falls
                if lo < at < hi:
                    entries[2].update(value=at, label=fmt_(at), _pos=(at - lo) / (hi - lo))
        vba = getattr(plan, "look", "classic") != "classic" and pk == "sequential" and not cfg["reverse"] and not holes
        if vba:                                       # 0.20.0: value by alpha: the low end lets the ground show, the high values stand out
            import map_look
            png = _scale_alpha(png, map_look.surface_alpha((np.ma.filled(a, np.nan) - lo) / ((hi - lo) or 1.0)))
        lo_v, hi_v = float(entries[0]["value"]), float(entries[-1]["value"])
        entries[0]["label"] = fmt_(lo_v) + (" or less" if float(data.min()) < lo_v - 1e-9 else "")
        entries[-1]["label"] = fmt_(hi_v) + (" or more" if float(data.max()) > hi_v + 1e-9 else "")
        stops = [{"label": e["label"], "value": rgp.unlog(float(e["value"])) if stretch == "log" else float(e["value"]),
                  "pos": e["_pos"] if "_pos" in e else (float(e["value"]) - lo_v) / ((hi_v - lo_v) or 1.0)} for e in entries]
        if len(stops) == 5:                               # a bar reads best with its two ends and its middle labelled
            stops = [stops[0], stops[2], stops[4]]
        l.legend_block = lg.ramp_block(lspec, stops, ramp, t, opacity=cfg["opacity"], note=(l.spec.get("legend") or {}).get("note"))
        if vba:
            import map_look
            l.legend_block["alpha_full_at"] = map_look.SURFACE_FULL_AT
        l.colors, l.palette_kind = ramp, pk
        how = f"continuous on the brand's {pk} ramp from {fmt_(lo_v)} to {fmt_(hi_v)}" + (" (vmin and vmax as given)" if cfg["vmin"] is not None or cfg["vmax"] is not None else " (the 2nd to 98th percentile of the window)") \
            + (", on a logarithmic stretch" if stretch == "log" else "")
    if (l.spec.get("legend") or {}).get("include") is False:
        l.legend_block = None
    say_blank(plan, l, a, g.transform)
    rgba = png_rgba(png)
    lim_ = drop_empty_sides(file_limits(path, plan.crs, win), ~np.ma.getmaskarray(a), g.transform) if (l.raster or {}).get("src") == "file" else None
    soft = soften_edge(plan, l, cfg, rgba, ~np.ma.getmaskarray(a), g.transform, lim_)
    if soft is not rgba:
        rgba, png = soft, png_bytes(soft)
    over = str((l.spec or {}).get("_over") or "")
    own_land = drawn_land(plan) if not over and cfg["sea"] is False else None
    if own_land is not None:                               # 5.25.15 (run 22, item 64): a land model's tide flats and square tile ends lay over the sea
        over = "land"
    if over in ("sea", "land"):
        # 5.25.11 (run 17, item 50 issue bf): a sea field's coarse cells (NSIDC's 25 km ice) shaded the coasts; the land's pixels are clear
        import map_plan as _mp
        from rasterio import features as _feat
        land = own_land if own_land is not None else _mp.land_shape(plan, tuple(float(v) for v in g.bounds), plan.crs)
        if land is not None and not land.is_empty:
            on_land = _feat.geometry_mask([land], out_shape=(int(rgba.shape[1]), int(rgba.shape[2])), transform=g.transform, invert=True)
            drop = on_land if over == "sea" else ~on_land
            if drop.any():
                rgba = rgba.copy()
                rgba[3][drop] = 0
                png = png_bytes(rgba)
    l.raster.update({"image": {"png": png, "rgba": rgba, "bbox": list(g.bounds), "transform": g.transform, "crs": plan.crs, "opacity": cfg["opacity"],
                               "shape": [int(rgba.shape[1]), int(rgba.shape[2])], "limits": lim_, "edge": cfg["edge"]},
                     "path": path, "band": cfg["band"], "resampling": cfg["resampling"]})
    src_res = info["res"]
    l.transformations.append(f"band {cfg['band']} of {Path(path).name} ({info['crs']}, cells of {src_res[0]:g} x {src_res[1]:g} units) read through a warped window in "
                             f"{plan.crs} at {rgba.shape[2]} x {rgba.shape[1]} px ({cfg['resampling']}); coloured {how}; nodata transparent")
    fetch_record.mark(l, [Path(path)])
    l.crs_original = mp.crs_label(info["crs"]) or "unknown"                 # the grid that was read, not the frame it was asked for in
    thin = {"every": int(fetch_rec.get("factor") or 1)} if fetch_rec else fetch_record.thinned(path)
    if thin and thin["every"] > 1:
        import terrain
        said = (f"the source's cells were thinned when it was read: one in {thin['every']} each way is kept, so a cell here is about "
                f"{terrain.dem_resolution_m(path):,.0f} m, not the source's own size; a smaller window reads finer")
        l.transformations.append(said)
        plan.notes.append(f"layer '{l.id}': {said}")
    rec = {"path": Path(path).name, "sha256": l.src_sha256, "band": cfg["band"], "resampling": cfg["resampling"], "window": [round(v, 3) for v in g.bounds],
           "window_crs": plan.crs, "pixels": [int(rgba.shape[2]), int(rgba.shape[1])], "source_crs": info["crs"], "source_res": src_res, "nodata": info.get("nodata"),
           "colouring": how, "opacity": cfg["opacity"]}
    if fetch_rec:
        rec["fetch"] = {k: v for k, v in fetch_rec.items() if k not in ("files",)} | {"files": [{k: v for k, v in f.items()} for f in fetch_rec.get("files", [])]}
        l.transformations.append(_fetch_step(fetch_rec))
    _finish(plan, l, rec)


def is_picture_spec(ly: dict, entry: dict | None = None) -> bool:
    """5.3.0: whether a layer will be drawn as a colour picture (imagery in true or false colour, or three bands asked as red, green, blue),
    known from its MapSpec and its library entry before anything is read."""
    if not isinstance(ly, dict) or ly.get("role") != "raster":
        return False
    r = ly.get("raster") or {}
    if r.get("rgb") is not None:
        return bool(r["rgb"])
    src = ly.get("source") or {}
    d = (entry or {}).get("delivery") or {}
    if d.get("stac"):
        prod = str(src.get("product") or src.get("variant") or d["stac"].get("default_product") or "true-color").lower().strip().replace("colour", "color").replace("_", "-").replace(" ", "-")
        return prod in ("true-color", "false-color")
    return bool((((entry or {}).get("style") or {}).get("raster") or {}).get("rgb"))


def entry_classes(entry) -> dict:
    """{value: {label, color}} from a library entry's `style.classes` (5.2.0): the publisher's own legend for a classed raster (land cover).
    The MapSpec still names no colour: the entry carries the publisher's, the way a service picture carries its own."""
    out = {}
    for k, v in ((((entry or {}).get("style") or {}).get("classes")) or {}).items():
        if isinstance(v, dict) and v.get("label"):
            try:
                out[float(k)] = {"label": str(v["label"]), "color": str(v.get("color") or "")}
            except (TypeError, ValueError):
                continue
    return out


def _fetch_step(rec: dict) -> str:
    if rec.get("scenes"):                                  # 5.3.0: imagery names its scenes, so the picture can be found again
        ids = [str(x.get("id")) for x in rec["scenes"]]
        when = rec.get("scene_dates") or [None, None]
        span = when[0] if when[0] == when[1] else f"{when[0]} to {when[1]}"
        what = (f"{rec.get('product')} from {len(ids)} scene(s) of {rec.get('collection')} on {rec.get('route')} ({span}; {rec.get('pick')}): " + ", ".join(ids[:6])
                + (f" and {len(ids) - 6} more" if len(ids) > 6 else ""))
    elif rec.get("tiles"):
        # a raster door lists its tiles; an elevation door counts them and names them, or not, in `tile_names`
        names = rec["tiles"] if isinstance(rec["tiles"], (list, tuple)) else rec.get("tile_names") or []
        said = f"tile(s) {', '.join(str(n) for n in names)}" if names else f"{rec['tiles']} tile(s)"
        what = f"GHSL {said}" if "ghsl" in str(rec.get("entry")) else (f"{said} of {rec.get('entry')}"
                                                                      + (f", every {rec['factor']}th cell" if int(rec.get("factor") or 1) > 1 else ""))
    elif rec.get("country"):
        what = f"the WorldPop file for {rec['country']}"
    else:
        what = "the raster"
    how = "read from the cache" if rec.get("cached") else f"fetched {rec.get('retrieved_at')} ({rec.get('request_count', 0)} request(s), {rec.get('request_bytes', 0) / 1e6:.1f} MB)"
    return f"{what} {how}; sha256 {str(rec.get('sha256'))[:16]}"


def _finish(plan, l, rec: dict) -> None:
    import map_plan as mp
    l.bbox = [round(v, 5) for v in window_wgs84(plan, rec.get("window") or window(plan))]
    l.provenance = mp.layer_provenance(l)
    l.provenance["raster"] = rec
    l.raster["record"] = rec


def _num(v):
    f = float(v)
    return int(f) if f.is_integer() else f


def nice_round(v: float, how: str = "nearest") -> float:
    """v rounded to two significant figures (up, down or to the nearest): a ramp's ends read 2,500 and 0, not 2,501 and 0.00294."""
    if v == 0 or not math.isfinite(v):
        return 0.0
    e = math.floor(math.log10(abs(v))) - 1
    q = 10.0 ** e
    f = {"up": math.ceil, "down": math.floor}.get(how, round)
    return float(f(v / q) * q)


def _fmt(v: float) -> str:
    v = float(v)
    if abs(v) >= 100:
        return f"{v:,.0f}"
    if abs(v) >= 10:
        return f"{v:,.1f}".rstrip("0").rstrip(".")
    return f"{v:,.3g}"


def _sha(path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# --------------------------------------------------------------------------------------------------------------- DEM and relief
def fetch_dem(plan, win, shape, source: str, terms: bool, resolution_m=None, max_px: int | None = None, only: bool | str = False) -> dict:
    """terrain_fetch.dem_for for the map's window at the ground size of a relief pixel (the print shape capped at max_px; never finer than 10 m).
    Terrarium without the terms acknowledged falls back to 3DEP inside the United States. -> dem_for's result."""
    import terrain_fetch as tf
    wgs = window_wgs84(plan, win)
    max_px = max_px or sheet_cap(plan, RELIEF_MAX_PX)
    res = float(resolution_m) if resolution_m else max(MIN_DEM_M, ground_m_per_px(plan, win, _cap(shape, max_px)))
    max_px = int(max_px * 1.25)                       # the lon/lat box is a little wider than the window: room for it, so the cap is not hit
    fs: list[dict] = []
    src = source                                     # 0.23.0: Terrarium needs no acknowledgment; its credit is printed with the map
    # 5.25.17 (run 24, item 71): on a round polar map the polar source holds all the land there is; the world grids filled in only the sea, were
    # credited in five more lines, and left the video's footer no room
    # ("polar": REMA alone, but for the disc round the pole it has no data for, which Copernicus fills and is credited for)
    only = only or ("polar" if getattr(plan, "polar_cap", None) and str(src).lower() in tf.POLAR_SOURCES else False)
    if offline():
        cache = _dem_cached(wgs, res, src, only)
        if cache:
            return cache
        whole = tf.source_info(src).get("whole_grid")     # a grid kept whole on disk is cut with no request, so offline is no reason to go without
        if only and whole and (tf.cache_root(gc.workdir()) / src / whole).is_file():
            return tf.dem_for(wgs, res, src, gc.workdir(create=True), max_px=max_px, purpose="relief", only=only)
        return {"ok": False, "findings": fs + [finding("MAP-TER-004", "INFO", "offline (GMAP_OFFLINE=1): no DEM is fetched and none is cached for this window")], "offline": True}
    r = tf.dem_for(wgs, res, src, gc.workdir(create=True), terms_acknowledged=terms, max_px=max_px, purpose="relief", only=only)   # 2.5.0: the relief chain, a mosaic where needed
    r["findings"] = fs + list(r.get("findings") or [])
    return r


def _dem_cached(wgs, res, src, only: bool | str = False):
    import terrain_fetch as tf
    plan_ = [(src, 1.0)] if only else tf.coarse_plan(tf.plan_sources(wgs, src, "relief"), src, res)                # 2.5.0: the same chain the fetch would use, a mosaic included
    cands = ([("mosaic", tf.mosaic_key([s for s, _ in plan_], wgs, res))] if len(plan_) > 1 or only == "polar" else []) + \
            [(s, tf.cache_key(s, wgs, res)) for s, _ in plan_]
    for s, key in cands:
        out = tf.kept_grid(tf.cache_root(gc.workdir()), s, key)
        if out:
            rec = json.loads(out.with_suffix(".json").read_text(encoding="utf-8"))
            rec["cached"], rec["requests"] = True, []
            return tf.said_as_served({"ok": True, "findings": [], "path": str(out), "record": rec}, src)
    # a file read for the same window, or a wider one, from the same sources at nearly this resolution or up to twice as fine serves too: a sheet a
    # millimetre narrower asked for an elevation model of its own, and an offline build stopped
    want, near = gk.Bounds.parse(wgs), []
    for folder, names in ([("mosaic", [s for s, _ in plan_])] if len(cands) > len(plan_) else []) + [(s, [s]) for s, _ in plan_]:
        for j in sorted((tf.cache_root(gc.workdir()) / folder).glob("*.json")):
            rec = json.loads(j.read_text(encoding="utf-8"))
            req = rec.get("request") or {}
            if (req.get("sources") or [req.get("source")]) == names and req.get("bbox_wgs84") and 0.5 <= float(req.get("res_m") or 0) / res <= 1.1 \
                    and gk.Bounds.parse(req["bbox_wgs84"]).covers(want) and j.with_suffix(".tif").is_file():
                near.append((abs(float(req["res_m"]) / res - 1), str(j.with_suffix(".tif")), rec))
    if near:
        _off, path, rec = min(near, key=lambda n: n[:2])
        return tf.said_as_served({"ok": True, "findings": [], "path": path, "record": {**rec, "cached": True, "requests": []}}, src)
    kept = tf.kept_wider([s for s, _ in plan_], wgs, "offline")
    return kept and tf.said_as_served(kept, src)


def dem_from_config(plan, win, shape, cfg: dict, explicit: bool) -> tuple[dict | None, list[dict]]:
    """The DEM the terrain block names: a path (nothing fetched) or a source to fetch. -> (result or None, findings). Never raises: terrain is context."""
    import terrain_fetch as tf
    src = cfg["source"]
    sev = "WARN" if explicit else "INFO"
    pre: list[dict] = []
    import terrain_surface as tsf
    if tsf.asked(plan.spec) != "dtm":                   # 5.22.0: terrain.surface dsm or ground+buildings, from lidar points
        r_s, fs_s, handled = tsf.dem(plan, win, shape, cfg, explicit)
        if handled:
            return r_s, fs_s
        pre = fs_s
    if src not in tf.SOURCE_NAMES:
        p = Path(src)
        p = p if p.is_absolute() else plan.spec_path.parent / p
        if not p.is_file():
            return None, [finding("MAP-TER-004", sev, f"terrain.source {src} is not a file; the map was built without relief")]
        try:
            return tf.dem_for(None, dem_path=str(p), lidar_crs=cfg.get("crs")), pre
        except Exception as ex:  # noqa: BLE001
            return None, pre + [finding("MAP-TER-004", sev, f"terrain.source {p.name} could not be read ({ex}); the map was built without relief")]
    try:
        r = fetch_dem(plan, win, shape, src, cfg["terms_acknowledged"], cfg.get("resolution_m"))
    except Exception as ex:  # noqa: BLE001 - never block a map on a context layer
        import ogc_http as oh
        msg = oh.untrusted(ex, 200)
        return None, [finding("MAP-TER-004", sev, f"the DEM could not be fetched ({msg}); the map was built without relief")]
    if not r.get("ok"):
        fs = []
        for f in r.get("findings") or []:
            if f["severity"] == "BLOCK":                                  # a refusal (terms, 3DEP outside the US) becomes a WARN or a note: the map still builds
                fs.append({**f, "severity": sev, "message": f["message"] + "; the map was built without relief"})
            else:
                fs.append(f)
        return None, pre + fs
    rec = r["record"]
    if not rec.get("entry") and not rec.get("sources"):    # 5.29.0: the national grid read whole from the disk was credited as "DEM supplied by the person (....tif)"
        named = str(rec.get("source") or "") if str(rec.get("source") or "") in tf.SOURCE_NAMES else src
        rec["entry"] = tf.source_info(named).get("entry") or None
    return r, pre + list(r.get("findings") or [])


def exaggeration(cfg_value, tier: str) -> float:
    if cfg_value in (None, "auto"):
        return EXAGGERATION.get(tier, 1.0)
    return max(0.1, float(cfg_value))


def job_provenance(r: dict) -> dict | None:
    """5.15.0 (R2): for a DEM file the person named (record source user), the provenance its map job recorded when a step, an op or a fetch
    wrote it (gmap_common.job_item_for), so it is credited to GEBCO and not to the person. None for a fetched DEM or an unknown file."""
    rec = (r or {}).get("record") or {}
    if rec.get("source") not in ("user", None) or not r.get("path"):
        return None
    item = gc.job_item_for(r["path"])
    pv = dict((item or {}).get("provenance") or {})
    return {k: v for k, v in pv.items() if k in ("source", "license", "attribution", "publisher", "product") and v} or None


def apply_dem_provenance(item: dict, prov: dict) -> None:
    """A person's DEM credited as they say: `provenance: {source | product, publisher, license, attribution}` on a hillshade layer or on the
    terrain block (1.2.0 for the terrain block). The record, the methods note and the consolidated source line read it."""
    prov = dict(prov or {})
    pub = prov.get("publisher")
    pub_name = pub.get("name") if isinstance(pub, dict) else pub
    product = (pub.get("product") if isinstance(pub, dict) else None) or prov.get("product") or prov.get("source")
    item["record"].update({k: v for k, v in {"source_name": prov.get("source") or product, "license": prov.get("license"),
                                              "attribution_text": prov.get("attribution")}.items() if v})
    if prov.get("source") or product:                      # 5.15.0 (R2): the method line names the source too, not "supplied by the person"
        nm = prov.get("source") or product
        item["record"]["transformations"] = [str(t).replace("a DEM supplied by the person", f"a DEM from {nm}").replace("DEM supplied by the person", nm)
                                             for t in item["record"].get("transformations") or []]
    ent = dict(item.get("entry") or {})
    if prov.get("attribution"):
        ent["license"] = dict(ent.get("license") or {}, attribution_text=prov["attribution"])
    if pub_name or product:
        ent["source"] = dict(ent.get("source") or {}, **({"publisher": pub_name} if pub_name else {}), **({"product": product} if product else {}))
        if pub_name:
            ent["title"] = pub_name
    item["entry"] = ent


DEM_FETCHED = ("canada-mrdem", "gsi-japan", "ga-lidar-5m", "ign-rge-alti", "arcticdem", "rema", "gebco")    # 3.1.0: the plugin fetched these too
RELIEF_MAX_PX_LIMIT = 4096                # 1.19.0: hillshade.max_px may raise the relief picture to this
CAST_SHADOW_DEPTH = 0.75                  # 1.19.0: a cast shadow takes this share of the light off the cells it falls on


def sun_config(hs: dict | None) -> dict:
    """1.19.0: the sun of a `role: hillshade` layer. With neither azimuth nor altitude given: the multidirectional default
    (225, 270, 315 and 360 degrees at 45). An azimuth or altitude gives one sun (multidirectional: false unless asked), with cast shadows when
    `cast_shadows: true`; `max_px` (up to 4,096) raises the relief picture's longer side."""
    hs = dict(hs or {})
    one = "azimuth" in hs or "altitude" in hs
    multi = bool(hs.get("multidirectional", not one))
    return {"azimuth": float(hs.get("azimuth", 315.0)), "altitude": float(hs.get("altitude", 45.0)), "multidirectional": multi,
            "cast_shadows": bool(hs.get("cast_shadows", False)) and not multi, "bathymetry": bathy_mode(hs.get("bathymetry", False)),
            "max_px": int(min(RELIEF_MAX_PX_LIMIT, max(256, int(hs.get("max_px", RELIEF_MAX_PX))))), "custom": one or "multidirectional" in hs,
            **({"max_px_given": True} if "max_px" in hs else {})}


def bathy_mode(v):
    """terrain.bathymetry: false (water masked), true (the DEM's own sea floor, Terrarium's) or "gebco" (3.1.0: the GEBCO grid under the water)."""
    if isinstance(v, str) and v.strip().lower() == "gebco":
        return "gebco"
    return bool(v)


def gebco_floor(plan, dem, g, rec: dict):
    """3.1.0 (T-08): the sea floor from GEBCO under the water cells of the relief grid (the map's ocean and lakes, and flat sea level). Returns
    (dem, gebco record or None). Land keeps the DEM it was fetched from."""
    import terrain_fetch as tf
    from rasterio.transform import array_bounds
    from rasterio.warp import transform_bounds, reproject, Resampling
    import rasterio
    wm = water_mask(plan, dem, g)
    if wm is None or not wm.any():
        return dem, None
    h, w = np.ma.asarray(dem).shape
    b = transform_bounds(g.crs, "EPSG:4326", *array_bounds(h, w, g.transform))
    r = tf.dem_for(b, 450.0, "gebco", gc.workdir(create=True), purpose="relief")
    if not r.get("ok") or (r.get("record") or {}).get("source") != "gebco":
        return dem, None
    with rasterio.open(r["path"]) as ds:
        floor = np.full((h, w), np.nan)
        reproject(rasterio.band(ds, 1), floor, src_transform=ds.transform, src_crs=ds.crs, dst_transform=g.transform, dst_crs=g.crs,
                  src_nodata=ds.nodata, dst_nodata=np.nan, resampling=Resampling.bilinear)
    put = wm & np.isfinite(floor)
    arr = np.ma.filled(np.ma.asarray(dem, dtype=float), np.nan)
    arr[put] = np.minimum(floor[put], 0.0)
    if hasattr(plan, "notes"):
        plan.notes.append(f"relief: the sea floor of {put.mean():.0%} of the window from the GEBCO grid (terrain.bathymetry: gebco)")
    return np.ma.masked_invalid(arr), r["record"]


CONTINENT_DENOMINATOR = 15_000_000   # from this scale out, Natural Earth's 1:50m coast cuts a land raster cleanly


def drawn_land(plan):
    """The land the map itself draws, in its CRS, when it is finer than the bundled 1:50m ground or the map is of a continent; None otherwise."""
    import map_plan as mp
    if ((getattr(plan, "crs_info", None) or {}).get("ground_resolution") or {}).get("land") in (None, mp.NE50, mp.NE110):
        # 5.25.17 (run 24, item 71): on a map of a continent the bundled ground is fine enough, and without it the sea floor round Antarctica
        # was keyed "Under 1,000 m"
        try:
            if mp.scale_denominator(plan) < CONTINENT_DENOMINATOR:
                return None
        except Exception:  # noqa: BLE001 - no scale: the ground stays as it was
            return None
    land = gk.land_of(getattr(plan, "basemap", None), plan.crs)
    if land is None:
        return None
    import page_frame
    if page_frame.on():                                    # a page shows more than the sheet's box: past it the land is the bundled one
        import shapely
        box = tuple(float(v) for v in mp.plan_visible_pad(plan))
        rest = mp.land_shape(plan, page_frame.widen_window(box, plan.crs), plan.crs)
        land = land if rest is None else shapely.union_all([land, shapely.difference(rest, shapely.box(*box))])
    return land


def water_mask(plan, dem, g):
    """Cells of the relief grid that are water: inside the map's own ocean and lake layers, or flat at sea level (a DSM's sea is 0 m, a
    bathymetric DEM's sea is below it and flat at the surface). None when nothing can be said."""
    try:
        arr = np.ma.filled(np.ma.asarray(dem, dtype=float), np.nan)
        mask = np.zeros(arr.shape, dtype=bool)
        polys = [b["gdf"] for b in getattr(plan, "basemap", []) or [] if b.get("kind") in ("ocean", "lake", "lakes", "water") and b.get("gdf") is not None]
        if polys:
            from rasterio.features import geometry_mask
            geoms = [geom for gd in polys for geom in gk.project(gd, plan.crs).geometry if geom is not None and not geom.is_empty]
            if geoms:
                mask |= ~geometry_mask(geoms, out_shape=arr.shape, transform=g.transform)
        base = getattr(plan, "basemap", []) or []
        land = [b["gdf"] for b in base if b.get("kind") == "land" and b.get("gdf") is not None and len(b["gdf"])]
        if land and not any(b.get("kind") == "ocean" for b in base):
            # 5.25.15 (run 22, item 64): a ground drawn as land on a sea-coloured sheet (the OSM land polygons) has no ocean layer, so the sea
            # floor of the DEM was shaded all round Great Britain; outside the land is water there
            from rasterio.features import geometry_mask
            geoms = [geom for gd in land for geom in gk.project(gd, plan.crs).geometry if geom is not None and not geom.is_empty]
            if geoms:
                mask |= geometry_mask(geoms, out_shape=arr.shape, transform=g.transform)
        flat = np.zeros(arr.shape, dtype=bool)
        if arr.shape[0] > 2 and arr.shape[1] > 2:
            pad = np.pad(arr, 1, mode="edge")
            win = np.stack([pad[i:i + arr.shape[0], j:j + arr.shape[1]] for i in range(3) for j in range(3)])
            hi, lo_ = np.where(np.isnan(win), -np.inf, win).max(axis=0), np.where(np.isnan(win), np.inf, win).min(axis=0)
            flat = np.isfinite(hi) & (hi - lo_ < 0.5)                          # a cell with no reading round it is not flat (5.25.17: nanmax warned at every one)
        mask |= flat & (arr <= 0.5)
        return mask
    except Exception:  # noqa: BLE001 - a mask that cannot be made leaves the relief as it was
        return None


def relief_item(plan, dem_path: str, rec: dict, win, shape, *, opacity: float, z: float, layer_id: str, entry: dict | None, title: str, sun: dict | None = None) -> dict:
    """A plan.basemap item {kind: hillshade}: the DEM read for the window (at most 2,048 px unless `sun.max_px`), multidirectional hillshade or
    one low sun with cast shadows (`sun`, 1.19.0), drawn in brand neutrals."""
    import terrain_fetch as tf
    rio = _rio()
    sun = sun or sun_config(None)
    max_px = sun["max_px"] if sun.get("max_px_given") else sheet_cap(plan, sun["max_px"])
    info = rio.open_info(dem_path)
    part, shape = file_window(plan, info, win, shape)
    target = window_shape(plan, part, max_px) if shape is None else _cap(shape, max_px)
    native = native_limited(target, part, info, plan.crs, factor=1.0)
    g = rio.read_window(dem_path, part, plan.crs, out_shape=native, resampling="bilinear")      # shaded on the DEM's own cells: no interpolation facets
    dem = np.ma.masked_invalid(np.ma.asarray(g.array, dtype=float))
    dem = np.ma.masked_where(np.ma.filled(dem, np.nan) <= tf.NODATA + 1, dem)
    if dem.count() == 0:
        raise RasterLayerError("the DEM holds no elevation inside the map window")
    bathy_rec = None
    if sun.get("bathymetry") == "gebco":
        try:
            dem, bathy_rec = gebco_floor(plan, dem, g, rec)
        except Exception as ex:  # noqa: BLE001 - no sea floor is not a failed map: the water stays masked
            if hasattr(plan, "notes"):
                plan.notes.append(f"relief: the GEBCO sea floor could not be read ({str(ex)[:120]}); the water is drawn without relief")
    if sun["multidirectional"]:
        hs = rio.hillshade(dem, g.transform, z_factor=z, multidirectional=True, crs=g.crs)
    else:
        # one sun: shading relative to flat ground at that sun, so a low sun darkens every face turned from it rather than the whole map
        hs = rio.hillshade(dem, g.transform, azimuth=sun["azimuth"], altitude=sun["altitude"], z_factor=z, crs=g.crs)
        flat = math.sin(math.radians(max(0.5, sun["altitude"])))
        hs = np.clip(hs / flat * FLAT_SHADE, 0.0, 1.0)
        if sun["cast_shadows"]:
            cs = rio.cast_shadows(dem, g.transform, sun["azimuth"], sun["altitude"], z_factor=z, crs=g.crs)
            hs = np.where(np.isfinite(cs), hs * (1.0 - CAST_SHADOW_DEPTH * np.nan_to_num(cs)), hs)
    hs[_grow(np.ma.getmaskarray(dem))] = np.nan       # a cell beside nodata has no true slope: no line along the DEM's edge
    if not sun.get("bathymetry"):                     # 2.5.0 (T-10): water is not land relief: no shaded sea surface along Puget Sound
        wm = water_mask(plan, dem, g)
        if wm is not None and wm.any():
            hs[wm] = np.nan
    rgba = relief_rgba(hs, plan.tokens, soft=getattr(plan, "look", "classic") != "classic")
    if getattr(plan, "look", "classic") != "classic":
        rgba = tinted_relief(rgba, dem, plan.tokens)      # 0.20.0: an elevation tint in the brand's neutrals under a slightly stronger shading
    valid = ~np.ma.getmaskarray(dem)
    # a DEM the plugin fetched for the window can be fetched again for a wider one (the build's second pass): only a file the person
    # supplied has an end the frame must respect
    limits = None if rec.get("source") in ("3dep", "terrarium", "copernicus", "mosaic") + DEM_FETCHED else drop_empty_sides(file_limits(dem_path, plan.crs, win),
                                                                                                    ~np.ma.getmaskarray(dem), g.transform)
    if not valid.all() and valid.any():               # 0.26.0 (TODO M16): a DEM that ends inside the map fades out instead of stopping in a straight edge
        # 1.21.0: not toward an edge the fit will keep the frame inside of; there the fade only drew a pale band along the frame
        # (style.look classic keeps 0.16's picture, fade included: its baselines are never redrawn)
        keep = None if getattr(plan, "look", "classic") == "classic" else clearable(limits, first_visible(plan))
        rgba, faded = feather_edge(rgba, open_sides_mask(valid, g.transform, keep))
        if faded and hasattr(plan, "notes"):
            plan.notes.append(f"relief: the DEM ends inside the map window ({1 - valid.mean():.0%} of it has no elevation); the shading fades out over "
                              f"{faded} px at its edge rather than stopping in a straight line")
    pic_t = g.transform
    if native[1] < target[1] * 0.8:                   # then the shading (not the DEM) is enlarged smoothly to the print size
        rgba = _resize_rgba(rgba, target)
        # 5.25.11 (run 18, issues 53-7 and 54-17): the enlarged picture kept the DEM grid's transform, so a page (which places the picture by
        # its transform) stretched Singapore's relief over 60 km of sea, and on Whistler's 3D page (590 x 1051 px enlarged to 1150 x 2048)
        # the relief lay nearly twice its size beside the slope classes: the drape's seam of two pictures at different offsets. The
        # picture's own grid covers the same bounds at its new size
        pic_t = grid_transform(g.bounds, (rgba.shape[1], rgba.shape[2]))
    png = png_bytes(rgba)
    attribution = rec.get("attribution")
    src_name = {"3dep": "USGS 3D Elevation Program (3DEP) bare-earth DEM", "terrarium": "Terrain Tiles on AWS (Mapzen Terrarium)",
                "copernicus": "Copernicus DEM GLO-30 (surface model)", **{k: tf.source_info(k).get("title") or k for k in DEM_FETCHED}}.get(
                    rec.get("source"), (entry or {}).get("title") or f"DEM supplied by the person ({Path(dem_path).name})")
    if rec.get("source") == "mosaic":                                  # 2.5.0 (T-03): every source the window used, by its share
        nm = {"3dep": "USGS 3DEP", "copernicus": "Copernicus DEM GLO-30", "terrarium": "Terrain Tiles on AWS", **{k: tf.source_info(k).get("credit") or k for k in DEM_FETCHED}}
        src_name = "DEM mosaic of " + " and ".join(f"{nm.get(x['source'], x['source'])} ({'under 1%' if x['share'] < 0.005 else format(x['share'], '.0%')})" for x in rec.get("sources") or [])
    how = ("multidirectional hillshade (225, 270, 315 and 360 degrees, Horn method)" if sun["multidirectional"] else
           f"hillshade with one sun at azimuth {sun['azimuth']:g} and {sun['altitude']:g} degrees above the horizon (Horn method, relative to flat ground)"
           + (", with cast shadows marched toward the sun" if sun["cast_shadows"] else ""))
    step = (f"{how} of the {src_name} read for the map window at "
            f"{rgba.shape[2]} x {rgba.shape[1]} px in {plan.crs}, vertical exaggeration {z:g}; drawn in two brand neutrals at {opacity:.0%} opacity above the land "
            f"and under everything else; never in the legend or the extent")
    pub = tf.public_record(rec)
    entry_rec = entry or {"id": f"user.terrain.{layer_id}", "title": src_name, "rev": None, "source": {}, "license": {"class": rec.get("license") or "user-supplied"}}
    if attribution:                                        # a mosaic's entry is its first source with that source's own words; the others are extra_entries
        parts = (rec.get("sources") or []) if rec.get("source") == "mosaic" else []
        own = parts[0].get("attribution") if parts and all(s.get("entry") for s in parts) else None
        entry_rec = dict(entry_rec, license=dict(entry_rec.get("license") or {}, attribution_text=own or attribution))
    record = {"layer_id": f"relief:{layer_id}", "source_name": src_name, "source_url": (entry_rec.get("source") or {}).get("url"),
              "retrieved_at": str(rec.get("retrieved_at") or "unknown"), "license": str((entry_rec.get("license") or {}).get("class") or rec.get("license") or "unknown"),
              "attribution_text": attribution, "crs_original": str(rec.get("crs") or "unknown"), "crs_used": plan.crs,
              "transformations": [step] + ([f"DEM fetched {rec.get('retrieved_at')}: {pub.get('request_count', 0)} request(s), {pub.get('request_bytes', 0) / 1e6:.1f} MB"
                                            + (" (from the cache)" if rec.get("cached") else "")] if rec.get("source") in ("3dep", "terrarium", "copernicus", "mosaic") + DEM_FETCHED else
                                           [f"a DEM read from {Path(dem_path).name}, fetched earlier from library entry {entry.get('id')}" if entry else
                                            f"a DEM supplied by the person ({Path(dem_path).name}); nothing was fetched"]),
              "row_count": 0, "library_ref": entry_rec.get("id") if entry else None, "library_rev": entry_rec.get("rev") if entry else None,
              "sha256": rec.get("sha256") or _sha(dem_path), "terrain": pub}
    extra = []
    if bathy_rec is not None:                              # 3.1.0: GEBCO under the water is credited beside the land's DEM
        import map_plan as mp
        try:
            ge = mp.library_entry(bathy_rec.get("entry"))
            extra.append(dict(ge, license=dict(ge.get("license") or {}, attribution_text=bathy_rec.get("attribution"))))
        except Exception:  # noqa: BLE001
            pass
    if rec.get("source") == "mosaic":                      # 2.5.0: the other sources of a mosaic, credited beside the first
        import map_plan as mp
        for s in (rec.get("sources") or [])[1:]:
            try:
                ee = mp.library_entry(s["entry"]) if s.get("entry") else None
            except Exception:  # noqa: BLE001
                ee = None
            if ee is not None:
                if s.get("attribution"):
                    ee = dict(ee, license=dict(ee.get("license") or {}, attribution_text=s["attribution"]))
                extra.append(ee)
    return {"kind": "hillshade", "gdf": None, "entry": entry_rec, "layer_id": layer_id, "title": title, "extra_entries": extra,
            "image": {"png": png, "rgba": rgba, "bbox": list(g.bounds), "transform": pic_t, "crs": plan.crs, "opacity": opacity, "shape": [int(rgba.shape[1]), int(rgba.shape[2])], "cells": [int(native[0]), int(native[1])],
                      "limits": limits, **_kept_mask(valid, g.transform)},
            "record": record, "dem_path": dem_path, "z": z, "sun": sun}


def _kept_mask(valid, transform) -> dict:
    """5.22.0 (run day 8, item 24): a small copy of the DEM's valid cells beside the relief picture, so MAP-CART-040 can see a tile missing from a
    mosaic (an L-shaped edge) in the print frame and in a page's view (dem_coverage)."""
    try:
        import dem_coverage as dcv
        m, tr = dcv.small_mask(valid, transform)
        return {"valid": m, "valid_transform": tr}
    except Exception:  # noqa: BLE001 - coverage is advice; the relief draws without it
        return {}


RELIEF_FEATHER_FRAC = 0.035        # 0.26.0: the fade at a DEM's edge inside the map, as a share of the picture's longer side


def feather_edge(rgba: np.ndarray, valid: np.ndarray, frac: float = RELIEF_FEATHER_FRAC) -> tuple[np.ndarray, int]:
    """The relief picture (4 x rows x cols) with its alpha eased to 0 over the last `frac` of the picture's longer side inside the DEM's valid
    cells, so the shading ends softly where the DEM ends. Returns (picture, fade width in px; 0 when nothing was faded)."""
    v = np.asarray(valid, bool)
    px = max(2, int(round(frac * max(v.shape))))
    try:
        from scipy.ndimage import distance_transform_edt
        dist = distance_transform_edt(v)
    except ImportError:                               # without scipy: city-block steps, at most 24 of them
        px = min(px, 24)
        dist = np.zeros(v.shape, float)
        m = ~v
        for k in range(1, px + 1):
            m = _grow(m)
            dist[(~m) & (dist == 0)] = k
        dist[(~m)] = px
    f = np.clip(dist / px, 0.0, 1.0)
    f = f * f * (3 - 2 * f)                           # smoothstep: no visible ring where the fade begins
    out = rgba.copy()
    out[3] = np.round(out[3].astype(float) * f).astype(np.uint8)
    return out, px


def _grow(mask: np.ndarray, n: int = 1) -> np.ndarray:
    """The mask grown by n cells in the 8 directions."""
    m = np.asarray(mask, bool).copy()
    for _ in range(n):
        p = np.pad(m, 1, mode="edge")
        m = (p[:-2, :-2] | p[:-2, 1:-1] | p[:-2, 2:] | p[1:-1, :-2] | p[1:-1, 1:-1] | p[1:-1, 2:] | p[2:, :-2] | p[2:, 1:-1] | p[2:, 2:])
    return m


def _resize_rgba(rgba: np.ndarray, shape) -> np.ndarray:
    """bands x rows x cols RGBA resized to (rows, cols) with a bicubic filter on premultiplied colour (so transparent edges do not darken)."""
    from PIL import Image
    a = np.moveaxis(rgba, 0, -1).astype(np.float32)
    al = a[..., 3:4] / 255.0
    pm = np.concatenate([a[..., :3] * al, a[..., 3:4]], axis=-1)
    chans = [np.asarray(Image.fromarray(pm[..., i]).resize((shape[1], shape[0]), Image.BICUBIC)) for i in range(4)]
    out = np.stack(chans, axis=-1)
    alpha = np.clip(out[..., 3], 0, 255)
    col = np.where(alpha[..., None] > 0, out[..., :3] / np.maximum(alpha[..., None] / 255.0, 1e-6), 0)
    res = np.concatenate([np.clip(col, 0, 255), alpha[..., None]], axis=-1).round().astype(np.uint8)
    return np.moveaxis(res, -1, 0)


def _cap(shape, mx):
    h, w = shape
    k = max(h, w) / float(mx)
    if k <= 1:
        return shape
    return max(8, int(round(h / k))), max(8, int(round(w / k)))


def insert_relief(plan, item: dict) -> None:
    """Above the land, the countries and the states; under the lakes (water is flat) and under every layer."""
    i = next((k for k, b in enumerate(plan.basemap) if b.get("kind") in ("lake", "ocean")), len(plan.basemap))
    plan.basemap.insert(i, item)


def relief_missing(plan, reason: str, layer: str | None = None) -> None:
    """2.4.0 (T-06): relief the spec asked for and the map does not draw is loud: one line in the build's summary (plan.decisions), the trace's
    `degraded` status, and MAP-TER-008 WARN, ordered first among the warnings."""
    short = gc.cut(reason, 240)
    if decisions.missing(plan, "relief", short, layer=layer):
        f = finding("MAP-TER-008", "INFO" if offline() else "WARN", "relief was asked for and is not on this map: " + short
                    + ". The build exits 0; say so with the map, or fix the source and build again", layer=layer)
        f["degraded"] = True
        plan.findings.append(f)


def hillshade_layer(plan, l, win, shape) -> None:
    """`role: hillshade`: relief from the layer's DEM (a file: no network; a 3DEP or Terrarium library ref: fetched for the window). The layer moves
    to the basemap: drawn above the land and under everything else, never in the legend or the extent."""
    import map_plan as mp
    import terrain_fetch as tf
    cfg = terrain_config(plan.spec)
    hs = dict(l.spec.get("hillshade") or {})
    opacity = float(hs.get("opacity", (l.spec.get("symbol") or {}).get("opacity", cfg["opacity"])))
    tier = mp.scale_tier(mp.scale_denominator(plan))["tier"]
    z = exaggeration(hs.get("exaggeration", cfg["exaggeration"]), tier)
    plan.layers.remove(l)
    info = l.raster or {}
    try:
        if info.get("src") == "file":
            r = tf.dem_for(None, dem_path=info["path"])
        else:
            source = tf.source_for_entry(info.get("entry_id")) or "terrarium"     # 5.19.1 (run day 2, item 4): RGE ALTI was read from Terrarium
            terms = cfg["terms_acknowledged"] or bool((l.spec.get("source") or {}).get("terms_acknowledged"))
            r = fetch_dem(plan, win, shape, source, terms, cfg.get("resolution_m"))
            if not r.get("ok"):
                fs = [{**f, "severity": "WARN" if f["severity"] == "BLOCK" else f["severity"], "layer": l.id,
                       "message": f["message"] + ("; the map was built without this hillshade" if f["severity"] == "BLOCK" else "")} for f in r.get("findings") or []]
                plan.findings += fs
                why = "; ".join(f["message"] for f in fs if f["id"] in ("MAP-WEB-011", "MAP-TER-001", "MAP-TER-004"))[:300]
                plan.notes.append(f"layer '{l.id}': hillshade not drawn ({why})")
                relief_missing(plan, why or "the DEM could not be fetched", l.id)
                return
            plan.findings += [{**f, "layer": l.id} for f in r.get("findings") or []]
        decisions.read_from(l, r["record"])
        item = relief_item(plan, r["path"], r["record"], win, None, opacity=opacity, z=z, layer_id=l.id, entry=l.entry, title=l.title, sun=sun_config(hs))
    except Exception as ex:  # noqa: BLE001 - a relief never blocks a map
        import ogc_http as oh
        plan.findings.append(finding("MAP-TER-004", "WARN", f"layer '{l.id}': the hillshade could not be made ({oh.untrusted(ex, 200)}); the map was built without it", layer=l.id))
        plan.notes.append(f"layer '{l.id}': hillshade not drawn ({oh.untrusted(ex, 160)})")
        relief_missing(plan, f"the hillshade could not be made ({oh.untrusted(ex, 160)})", l.id)
        return
    lprov = l.spec.get("provenance") or (job_provenance(r) if l.entry is None else None)
    if lprov:
        apply_dem_provenance(item, lprov)
    insert_relief(plan, item)
    sc = sun_config(hs)
    sun_txt = "" if sc["multidirectional"] else f", sun at {sc['azimuth']:g}/{sc['altitude']:g} degrees" + (" with cast shadows" if sc["cast_shadows"] else "")
    plan.notes.append(f"layer '{l.id}': hillshade from {Path(r['path']).name}, exaggeration {z:g}, {opacity:.0%} opacity{sun_txt}, under every layer")


def terrain_context(plan, win, shape, why: str, explicit: bool, tier: str) -> None:
    """Terrain as context (`terrain: {on: true}` or `context: {preset: full}` on a regional, metro or local sheet): the DEM is fetched for the window
    (or read from terrain.source), drawn as relief under everything, with contours when terrain.contours.on. A failure leaves the map without it
    and says so; it never blocks."""
    if any(b.get("kind") == "hillshade" for b in plan.basemap):
        plan.notes.append("terrain: a hillshade layer is already drawn; the terrain context adds no second one")
        return
    cfg = terrain_config(plan.spec)
    r, fs = dem_from_config(plan, win, shape, cfg, explicit)
    plan.findings += fs
    if r is None:
        why_not = "; ".join(f["message"] for f in fs) or "no DEM"
        plan.notes.append(f"terrain ({why}): not drawn: {gc.cut(why_not, 300)}")
        if explicit:
            relief_missing(plan, why_not)
        return
    z = exaggeration(cfg["exaggeration"], tier)
    try:
        entry = decisions.served_entry(r["record"])
        tent = (plan.spec.get("terrain") or {}).get("entry")
        if entry is None and tent:                        # 5.5.0: a file the job fetched from the library is credited to that entry
            entry = decisions.served_entry({"entry": str(tent) if str(tent).startswith("ref.") else f"ref.{tent}"})
        op = relief_opacity_auto(plan) if cfg.get("opacity_auto") else cfg["opacity"]
        cfg = {**cfg, "opacity": op}
        item = relief_item(plan, r["path"], r["record"], win, None, opacity=op, z=z, layer_id="terrain", entry=entry, title="Relief",
                           sun={**sun_config(cfg.get("sun")), "bathymetry": cfg.get("bathymetry", False)})
        tprov = (plan.spec.get("terrain") or {}).get("provenance") or (job_provenance(r) if entry is None else None)
        if tprov and not r["record"].get("fallback_from"):      # the person's own file is credited from the words the map gives it, or the step that wrote it
            apply_dem_provenance(item, tprov)
    except Exception as ex:  # noqa: BLE001
        import ogc_http as oh
        plan.findings.append(finding("MAP-TER-004", "WARN" if explicit else "INFO", f"the relief could not be drawn ({oh.untrusted(ex, 200)}); the map was built without it"))
        plan.notes.append(f"terrain ({why}): not drawn ({oh.untrusted(ex, 160)})")
        if explicit:
            relief_missing(plan, f"the relief could not be drawn ({oh.untrusted(ex, 160)})")
        return
    insert_relief(plan, item)
    rec = r["record"]
    plan.notes.append(f"terrain ({why}): relief from {item['record']['source_name']}" + (f" at about {rec['res_m']:.0f} m" if rec.get("res_m") else "")
                      + f", exaggeration {z:g}, {cfg['opacity']:.0%} opacity" + (" (DEM from the cache)" if rec.get("cached") else ""))
    if cfg["contours"]["on"]:
        try:
            cl = make_contours(plan, "terrain-contours", r["path"], rec, win, shape, cfg["contours"], entry, "Contours")
        except Exception as ex:  # noqa: BLE001
            import ogc_http as oh
            plan.notes.append(f"terrain: contours not drawn ({oh.untrusted(ex, 160)})")
            return
        if cl is not None:
            plan.layers.append(cl)


# --------------------------------------------------------------------------------------------------------------- contours
def auto_interval(lo: float, hi: float, want: int = 12) -> float:
    span = max(hi - lo, 1.0)
    return float(min(CONTOUR_STEPS, key=lambda s: abs(span / s - want)))


def contour_layer(plan, l, win, shape) -> None:
    """`role: contour`: contour lines through the layer's DEM for the window, as a line layer drawn in neutrals (index lines heavier and labelled)."""
    import terrain_fetch as tf
    info = l.raster or {}
    cfg_t = terrain_config(plan.spec)
    c = dict(l.spec.get("contours") or {})
    ccfg = {"interval": c.get("interval", "auto"), "index_every": c.get("index_every"), "labels": c.get("labels", True) is not False}
    idx = plan.layers.index(l)
    try:
        if info.get("src") == "file":
            r = tf.dem_for(None, dem_path=info["path"])
        else:
            source = tf.source_for_entry(info.get("entry_id")) or "terrarium"     # 5.19.1 (run day 2, item 4): RGE ALTI was read from Terrarium
            r = fetch_dem(plan, win, shape, source, cfg_t["terms_acknowledged"], cfg_t.get("resolution_m"))
            if not r.get("ok"):
                raise RasterLayerError("; ".join(f["message"] for f in r.get("findings") or []))
            plan.findings += [{**f, "layer": l.id} for f in r.get("findings") or []]
        new = make_contours(plan, l.id, r["path"], r["record"], win, shape, ccfg, l.entry, l.title, spec=l.spec)
    except RasterLayerError:
        raise
    except Exception as ex:  # noqa: BLE001
        raise RasterLayerError(f"layer '{l.id}': contours could not be made: {ex}", gc.EXIT_RUNTIME)
    plan.layers.remove(l)
    if new is not None:
        plan.layers.insert(idx, new)


def make_contours(plan, lid: str, dem_path: str, rec: dict, win, shape, ccfg: dict, entry, title: str, spec: dict | None = None):
    """A LayerPlan (kind line, role contour) of contour lines in the display CRS, or None when the window holds no level."""
    import map_plan as mp
    import terrain_fetch as tf
    rio = _rio()
    cshape = _cap(shape, CONTOUR_MAX_PX)
    g = rio.read_window(dem_path, win, plan.crs, out_shape=cshape, resampling="bilinear")
    dem = np.ma.masked_invalid(np.ma.asarray(g.array, dtype=float))
    dem = np.ma.masked_where(np.ma.filled(dem, np.nan) <= tf.NODATA + 1, dem)
    if dem.count() == 0:
        raise RasterLayerError("the DEM holds no elevation inside the map window")
    lo, hi = float(dem.min()), float(dem.max())
    interval = auto_interval(lo, hi) if ccfg.get("interval") in (None, "auto") else float(ccfg["interval"])
    every = max(1, int(ccfg.get("index_every") or 5))
    if interval in (25, 250, 2.5) and ccfg.get("index_every") is None:
        every = 4                                      # 25 m lines: index every 100 m, not every 125 m
    if (hi - lo) / interval > 400:
        raise RasterLayerError(f"an interval of {interval:g} m over {hi - lo:,.0f} m of relief makes more than 400 levels; use a larger interval")
    lines = rio.contours(dem, g.transform, plan.crs, interval=interval, index_every=every, min_points=4)
    if len(lines):                                     # a closed ring smaller than a few millimetres on the sheet is noise, not a hill
        closed = lines.geometry.apply(lambda q: q.is_ring if q.geom_type == "LineString" else False)
        lines = lines[~(closed & (lines["length"] < 0.025 * (win[2] - win[0])))].reset_index(drop=True)
    if not len(lines):
        plan.notes.append(f"contours: no {interval:g} m level crosses the map window ({lo:,.0f} to {hi:,.0f} m)")
        return None
    sp = dict(spec or {"id": lid, "role": "contour", "source": {"type": "ref", "id": (entry or {}).get("id", "terrain")}})
    sp.setdefault("legend", {})
    sp["legend"] = {**sp["legend"], "include": False}
    l = mp.LayerPlan(id=lid, spec=sp, role="contour", gdf=lines, kind="line", title=title, entry=entry)
    t = plan.tokens
    nr = list(t.get("neutral_ramp") or [t["frame"]])
    l.stroke = t.get("contour_ink") or nr[min(3, len(nr) - 1)]         # 5.23.0: a pack's own contour ink (topographic: survey brown)
    import map_look
    cmm = map_look.params(getattr(plan, "look", "classic"))["contour_mm"] or (0.1, 0.22)     # 0.22.0 terrain look: 0.15 and 0.3 mm
    l.stroke_w_mm = cmm[0]
    l.stroke_opacity = 0.9
    l.symbol = {"index_stroke": t.get("contour_index_ink") or nr[-1], "index_w_mm": cmm[1], "labels": bool(ccfg.get("labels", True)), "interval": interval, "index_every": every}
    l.crs_original = str(rec.get("crs") or "unknown")
    l.rows_loaded = int(len(lines))
    fetch_record.mark(l, [Path(dem_path)])
    l.bbox = [round(v, 5) for v in window_wgs84(plan, win)]
    l.transformations.append(f"contours every {interval:g} m (index every {every * interval:g} m) traced with contourpy through the DEM read for the map window at "
                             f"{cshape[1]} x {cshape[0]} px in {plan.crs}; {len(lines)} line(s) from {lo:,.0f} to {hi:,.0f} m; never in the legend or the extent")
    decisions.read_from(l, rec)
    l.provenance = mp.layer_provenance(l)
    if not entry:
        l.provenance.setdefault("source", rec.get("source") == "user" and f"DEM supplied ({Path(dem_path).name})" or "DEM")
        l.provenance["source_declared"] = True
        l.provenance.setdefault("license", rec.get("license") or "user-supplied")
        l.provenance.setdefault("retrieved_at", rec.get("retrieved_at"))
    if rec.get("attribution"):
        l.provenance.setdefault("attribution", rec["attribution"])
    l.provenance["contours"] = {"interval_m": interval, "index_every": every, "lines": int(len(lines)), "min_m": lo, "max_m": hi}
    l.raster = {**(l.raster or {}), "src": "contour", "interval": interval}
    plan.notes.append(f"contours every {interval:g} m (index lines every {every * interval:g} m), {len(lines)} line(s)")
    return l


# --------------------------------------------------------------------------------------------------------------- service pictures
def service_http():
    import ogc_http as oh
    return oh.SafeHTTP(limits={"timeout_s": 60, "max_bytes": 50_000_000})


def _service_src(l) -> dict:
    src = dict(l.spec.get("source") or {})
    if src.get("profile") and not src.get("url"):
        import service_registry as sr
        try:
            prof = sr.load(src["profile"])
        except Exception as ex:  # noqa: BLE001
            raise RasterLayerError(f"layer '{l.id}': service profile '{src['profile']}' cannot be read ({ex})")
        eps = prof.get("endpoints") or {}
        src["url"] = eps.get("wms") or eps.get("arcgis") or prof.get("base_url")
    return src


def service_cache_dir() -> Path:
    return gc.workdir(create=True) / "cache" / "service-images"


def service_layer(plan, l, win, shape) -> None:
    """A WMS GetMap or ArcGIS MapServer export picture as a print layer: requested in Web Mercator (any server draws it) in tiles of at most
    1,024 px (WMS) or 2,048 px (ArcGIS), each placed on the box it was drawn for, warped into the map's own grid; cached by request, so a second
    build reads nothing. The service's legend (GetLegendGraphic, or the MapServer's legend swatches with Inter labels) goes in the map legend."""
    import ogc_http as oh
    src = _service_src(l)
    proto = _protocol(src)
    url = src["url"]
    req_crs = str(src.get("crs") or "EPSG:3857")
    layers = src.get("layers")
    if isinstance(layers, (int, str)):
        layers = [layers]
    layers = [str(x) for x in (layers or [])]
    op_ = (l.spec.get("raster") or {}).get("opacity", src.get("opacity", 1.0))
    op = 1.0 if op_ in (None, "auto") else float(op_)          # 5.15.0: auto is a data raster's rule; a service picture keeps 1
    key_d = {"url": oh.redact_url(url), "proto": proto, "layers": layers, "styles": src.get("styles"), "crs": req_crs, "display": plan.crs,
             "win": [round(v, 2) for v in win], "shape": list(shape), "fmt": src.get("format"), "version": src.get("version")}
    key = hashlib.sha1(json.dumps(key_d, sort_keys=True).encode()).hexdigest()[:16]
    cdir = service_cache_dir()
    pp, rp = cdir / f"{key}.png", cdir / f"{key}.json"
    cached = False
    if pp.is_file() and rp.is_file():
        rec = json.loads(rp.read_text(encoding="utf-8"))
        if rec.get("sha256") == hashlib.sha256(pp.read_bytes()).hexdigest():
            rgba = png_rgba(pp.read_bytes())
            cached = True
    if not cached:
        if offline():
            raise RasterLayerError(f"layer '{l.id}': the service picture is not cached and GMAP_OFFLINE=1 forbids fetching it", gc.EXIT_REFUSED)
        rgba, rec = fetch_service_picture(plan, l, src, proto, url, layers, req_crs, win, shape)
        png = png_bytes(rgba)
        cdir.mkdir(parents=True, exist_ok=True)
        pp.write_bytes(png)
        rec["sha256"] = hashlib.sha256(png).hexdigest()
        rec["retrieved_at"] = _today()
        rp.write_text(json.dumps(rec, indent=2, default=str), encoding="utf-8")
    rec["cached"] = cached
    if int(rgba[3].max()) == 0:
        plan.findings.append(finding("MAP-SVC-013", "WARN", f"layer '{l.id}': the service drew nothing in the map window (every pixel is transparent); check the layer names and the extent", layer=l.id))
    png = png_bytes(rgba)
    l.raster.update({"image": {"png": png, "rgba": rgba, "bbox": list(win), "transform": grid_transform(win, rgba.shape[1:]), "crs": plan.crs, "opacity": max(0.0, min(1.0, op)),
                               "shape": [int(rgba.shape[1]), int(rgba.shape[2])]}})
    host = Path(oh.redact_url(url).split("://", 1)[-1]).parts[0] if "://" in url else url
    title = src.get("title") or rec.get("title") or l.title
    l.transformations.append(f"{'WMS GetMap' if proto == 'wms' else 'ArcGIS MapServer export'} of {', '.join(layers) or 'the default layers'} from {host}, "
                             f"requested in {req_crs} as {rec.get('tiles', 1)} tile(s) of at most {SERVICE_TILE_PX[proto]} px, each placed on the box the server drew, "
                             f"warped into {plan.crs} at {rgba.shape[2]} x {rgba.shape[1]} px" + ("; read from the cache" if cached else f"; fetched {rec.get('retrieved_at')}"))
    leg = None
    if (l.spec.get("legend") or {}).get("include", True) is not False and src.get("legend", True) is not False:
        leg = service_legend(plan, l, src, proto, url, layers, key, cached)
    l.legend_block = leg
    l.src_file, l.src_sha256 = f"{key}.png", rec.get("sha256")
    prov_src = dict(l.spec.get("provenance") or {})
    p = {"source": prov_src.get("source") or f"{title} ({host})", "retrieved_at": prov_src.get("retrieved_at") or rec.get("retrieved_at"),
         "vintage": prov_src.get("vintage"), "license": prov_src.get("license"), "attribution": prov_src.get("attribution") or rec.get("copyright"),
         "url": oh.redact_url(url), "source_declared": True, "declared": bool(prov_src)}
    l.spec = dict(l.spec, provenance={k: v for k, v in p.items() if v is not None and k not in ("source_declared", "declared")})
    import map_plan as mp
    l.provenance = mp.layer_provenance(l)
    l.provenance["source_declared"] = True
    srec = {"protocol": proto, "url": oh.redact_url(url), "layers": layers, "request_crs": req_crs, "tiles": rec.get("tiles"), "requests": rec.get("request_count"),
            "bytes": rec.get("request_bytes"), "cache_key": key, "cached": cached, "window": [round(v, 3) for v in win], "window_crs": plan.crs,
            "pixels": [int(rgba.shape[2]), int(rgba.shape[1])], "sha256": rec.get("sha256"), "opacity": op}
    l.provenance["raster"] = srec
    l.raster["record"] = srec
    l.bbox = [round(v, 5) for v in window_wgs84(plan, win)]
    if not l.provenance.get("license"):
        plan.notes.append(f"layer '{l.id}': say the service's licence in provenance.license (the source note credits it)")


def _today() -> str:
    import datetime as dt
    return os.environ.get("GMAP_FIXED_DATE") or dt.date.today().isoformat()


def fetch_service_picture(plan, l, src, proto, url, layers, req_crs, win, shape):
    """The tiles requested, placed and warped into the display grid. -> (RGBA bands x rows x cols, record)."""
    from rasterio.warp import reproject, Resampling
    rio = _rio()
    tr = gk.transformer(plan.crs, req_crs)
    xs = np.linspace(win[0], win[2], 21)
    ys = np.linspace(win[1], win[3], 21)
    X, Y = np.meshgrid(xs, ys)
    px, py = tr.transform(X.ravel(), Y.ravel())
    ok = np.isfinite(px) & np.isfinite(py)
    bx0, by0, bx1, by1 = float(px[ok].min()), float(py[ok].min()), float(px[ok].max()), float(py[ok].max())
    H, W = shape
    aspect = (by1 - by0) / max(bx1 - bx0, 1e-9)
    RW = max(W, 16)
    RH = max(16, int(round(RW * aspect)))
    tile = SERVICE_TILE_PX[proto]
    nx, ny = math.ceil(RW / tile), math.ceil(RH / tile)
    if nx * ny > SERVICE_MAX_TILES:
        k = math.sqrt(nx * ny / SERVICE_MAX_TILES)
        RW, RH = int(RW / k), int(RH / k)
        nx, ny = math.ceil(RW / tile), math.ceil(RH / tile)
    dst = np.zeros((4, H, W), np.uint8)
    dst_t = grid_transform(win, (H, W))
    h = service_http()
    tw, th = math.ceil(RW / nx), math.ceil(RH / ny)
    cw, ch = (bx1 - bx0) / (nx * tw), (by1 - by0) / (ny * th)
    count, nbytes, title, copyright_ = 0, 0, None, None
    for j in range(ny):
        for i in range(nx):
            tb = (bx0 + i * tw * cw, by1 - (j + 1) * th * ch, bx0 + (i + 1) * tw * cw, by1 - j * th * ch)
            try:
                if proto == "wms":
                    g = rio.read_wms_image(url, layers, tb, req_crs, (tw, th), http=h, version=src.get("version"), fmt=src.get("format") or "image/png",
                                           styles=src.get("styles"), transparent=src.get("transparent", True) is not False, time=src.get("time"))
                else:
                    lay = src.get("layers")
                    lay_s = None if not lay else (str(lay) if isinstance(lay, str) else "show:" + ",".join(str(x) for x in (lay if isinstance(lay, list) else [lay])))
                    sr = int(str(req_crs).split(":")[-1])
                    g = rio.read_arcgis_export(url, tb, sr, size=(tw, th), layers=lay_s, http=h, transparent=src.get("transparent", True) is not False)
            except Exception as ex:  # noqa: BLE001
                import ogc_http as oh
                raise RasterLayerError(f"layer '{l.id}': the service picture could not be fetched (tile {j * nx + i + 1} of {nx * ny}): {oh.untrusted(ex, 200)}", gc.EXIT_RUNTIME)
            a = np.ma.filled(np.ma.asarray(g.array), 0).astype(np.uint8)
            if a.shape[0] == 3:
                a = np.concatenate([a, np.full((1,) + a.shape[1:], 255, np.uint8)])
            tile_dst = np.zeros_like(dst)
            for b in range(4):
                reproject(a[b], tile_dst[b], src_transform=g.transform, src_crs=g.crs, dst_transform=dst_t, dst_crs=plan.crs,
                          resampling=Resampling.bilinear if b < 3 else Resampling.nearest, src_nodata=None, dst_nodata=0)
            put = tile_dst[3] > 0
            dst[:, put] = tile_dst[:, put]
            count += 1
            nbytes += int((g.source or {}).get("bytes") or 0)
            title = title or (g.source or {}).get("title")
    calls = list(getattr(getattr(h, "audit", None), "calls", []) or [])     # every HTTP request (a MapServer tile is two: f=json, then the picture)
    if calls:
        count, nbytes = len(calls), int(sum(int(c.get("bytes", 0)) for c in calls))
    rec = {"protocol": proto, "tiles": nx * ny, "grid": [nx, ny], "tile_px": [tw, th], "request_crs": req_crs, "request_bbox": [bx0, by0, bx1, by1],
           "request_count": count, "request_bytes": nbytes, "title": title, "copyright": copyright_}
    return dst, rec


def fetch_service_legend(src: dict, proto: str, url: str, layers: list, http) -> dict:
    """The service's own legend: {kind: image, png} from WMS GetLegendGraphic, or {kind: swatches, entries: [(png, label)]} from a MapServer."""
    import ogc_http as oh
    if proto == "wms":
        import ogc_client as oc
        prof = {"base_url": url, "endpoints": {"wms": url}, "protocols": {"wms": src.get("version")} if src.get("version") else {}}
        ver = src.get("version") or "1.3.0"
        r = http.get(oc.endpoint(prof, "wms"), {"service": "WMS", "version": ver, "request": "GetLegendGraphic", "layer": layers[0] if layers else "", "format": "image/png"},
                     expect="image")
        return {"kind": "image", "png": r.content}
    r = http.get(url.rstrip("/") + "/legend", {"f": "json"}, expect="json")
    d = json.loads(r.content)
    want = {str(x) for x in (src.get("layers") or [])} if isinstance(src.get("layers"), list) else None
    entries = []
    for lay in d.get("layers", []):
        if want and str(lay.get("layerId")) not in want:
            continue
        for lg_ in lay.get("legend", [])[:24]:
            if lg_.get("imageData") and (lg_.get("contentType") or "image/png") == "image/png":
                entries.append((base64.b64decode(lg_["imageData"]), oh.untrusted(lg_.get("label"), 60)))
    return {"kind": "swatches", "entries": entries}


def service_legend(plan, l, src, proto, url, layers, key, cached: bool) -> dict | None:
    """The legend block for a service picture, cached beside it; None (with a note) when the service gives none."""
    import legend as lg
    import ogc_http as oh
    cdir = service_cache_dir()
    lp = cdir / f"{key}.legend.json"
    data = None
    if lp.is_file():
        try:
            raw = json.loads(lp.read_text(encoding="utf-8"))
            data = {"kind": raw["kind"], "png": base64.b64decode(raw["png"]) if raw.get("png") else None,
                    "entries": [(base64.b64decode(p), lab) for p, lab in raw.get("entries", [])]}
        except (ValueError, KeyError):
            data = None
    if data is None:
        if offline():
            plan.notes.append(f"layer '{l.id}': the service legend is not cached (offline); the map legend names the layer only")
            return label_only_block(plan, l)
        try:
            data = fetch_service_legend(src, proto, url, layers, service_http())
        except Exception as ex:  # noqa: BLE001 - a legend is a courtesy; the picture is drawn without it
            plan.notes.append(f"layer '{l.id}': the service legend could not be read ({oh.untrusted(ex, 120)}); the map legend names the layer only")
            return label_only_block(plan, l)
        cdir.mkdir(parents=True, exist_ok=True)
        lp.write_text(json.dumps({"kind": data["kind"], "png": base64.b64encode(data["png"]).decode() if data.get("png") else None,
                                  "entries": [(base64.b64encode(p).decode(), lab) for p, lab in data.get("entries", [])]}), encoding="utf-8")
    title = (l.spec.get("legend") or {}).get("title") or l.title
    if data["kind"] == "swatches" and data.get("entries"):
        return lg.swatches_block(l.spec | {"title": title}, [(data_uri(p), lab) for p, lab in data["entries"]], plan.tokens, opacity=l.raster["image"]["opacity"],
                                 note=(l.spec.get("legend") or {}).get("note") or "symbols from the service")
    if data.get("png"):
        return lg.image_block(l.spec | {"title": title}, data_uri(data["png"]), plan.tokens, px=_png_size(data["png"]), note=(l.spec.get("legend") or {}).get("note") or "legend from the service")
    plan.notes.append(f"layer '{l.id}': the service gives no legend; the map legend names the layer only")
    return label_only_block(plan, l)


def label_only_block(plan, l) -> dict:
    """1.19.0: a service picture with no legend of its own is keyed by its name alone (legend.label, else legend.title, else
    the layer title: "Night lights, 2016"), not by "legend not available from the service" printed on the map. A legend.note still prints."""
    import legend as lg
    lgd = l.spec.get("legend") or {}
    return lg.image_block(l.spec | {"title": lgd.get("label") or lgd.get("title") or l.title}, None, plan.tokens, note=lgd.get("note"))


def _png_size(png: bytes) -> tuple[int, int]:
    import struct
    if png[:8] == b"\x89PNG\r\n\x1a\n" and png[12:16] == b"IHDR":
        return struct.unpack(">II", png[16:24])
    try:
        from PIL import Image
        return Image.open(io.BytesIO(png)).size
    except Exception:  # noqa: BLE001
        return (100, 100)


HYPSO_SEA_CLASSES, HYPSO_LAND_CLASSES = 4, 4      # 5.15.0 (R7): the classes each arm gets when none are given


def _nice_steps(lo: float, hi: float, n: int) -> list[float]:
    """n - 1 interior breaks between lo and hi (both > 0), each rounded to two significant figures, strictly increasing."""
    out: list[float] = []
    for i in range(1, n):
        v = nice_round(lo + (hi - lo) * i / n, "nearest")
        if lo < v < hi and (not out or v > out[-1]):
            out.append(v)
    return out


EXTREMES_MAX_CELLS = 60_000_000      # 5.25.16: a window of more source cells than this keeps the picture's own extremes


def window_extremes(path, win, crs, band=1, nodata=None) -> tuple[float, float] | None:
    """(lowest, highest) of the source's own cells inside the map window, None when they cannot be read or are too many."""
    import rasterio
    from rasterio.warp import transform_bounds
    from rasterio.windows import Window, from_bounds
    try:
        with rasterio.open(str(path)) as src:
            b = transform_bounds(crs, src.crs, *[float(v) for v in win], densify_pts=41)
            if b[0] > b[2]:                               # a window over 180 degrees
                return None
            w = from_bounds(*b, transform=src.transform).round_offsets().round_lengths().intersection(Window(0, 0, src.width, src.height))
            if w.width < 1 or w.height < 1 or w.width * w.height > EXTREMES_MAX_CELLS:
                return None
            a = np.ma.masked_invalid(src.read(int(band or 1), window=w, masked=True).astype("float32"))
            if nodata is not None:
                a = np.ma.masked_equal(a, float(nodata))
            tr = gk.transformer(src.crs, crs)
            tf = src.window_transform(w)
        out = []
        for low in (True, False):                         # the box read is wider than a turned window: the extreme must lie in the window itself
            v = np.ma.filled(a, np.inf if low else -np.inf)
            order = np.argsort(v if low else -v, axis=None)[:2000] if v.size <= 4_000_000 else np.argpartition(v if low else -v, 2000, axis=None)[:2000]
            r, c = np.unravel_index(order, v.shape)
            x, y = tr.transform(tf.c + (c + 0.5) * tf.a, tf.f + (r + 0.5) * tf.e)
            inside = (x >= win[0]) & (x <= win[2]) & (y >= win[1]) & (y <= win[3]) & np.isfinite(v[r, c])
            if not inside.any():
                return None
            got = v[r, c][inside]
            out.append(float(got.min() if low else got.max()))
        return out[0], out[1]
    except Exception:  # noqa: BLE001 - the picture's own extremes are close, and the map is drawn
        return None


LAND_AS_GROUND = 0.1                 # 5.25.16: land in one class that covers more than this share of the drawn cells is ground, not a mark


def hypsometric_classes(l, cfg: dict, a, t: dict, plan, ends: tuple | None = None) -> tuple[list[float], list[str], list[str], str]:
    """5.15.0 (R7): (breaks, labels, colours, how) for raster.ramp: hypsometric. The midpoint (default 0, sea level) splits the classes into
    the sea's and the land's; each arm takes the brand's anchor (map_look.hypsometric) over its own classes. Given classes must have the
    midpoint as an edge. With none, HYPSO_SEA_CLASSES and HYPSO_LAND_CLASSES are cut at nice values, the shelf's 200 m kept as the first
    sea break; an end class is closed at the data's own extreme only where that reads beside the breaks (`_data_ends`)."""
    import map_look
    mid = float(cfg["midpoint"]) if cfg["midpoint"] is not None else 0.0
    data = np.ma.compressed(a)
    lo, hi = float(data.min()), float(data.max())
    if ends:                                              # 5.25.16 (run 23, item 69): the source's own cells in the window, not the picture's:
        lo, hi = min(lo, ends[0]), max(hi, ends[1])       # drawn at 1,400 px, a trench 10,798 m deep was keyed "9,000 to 10,575 m deep"
    l.raster["sea_share"] = round(float((data < mid).mean()), 3) if data.size and cfg.get("sea") is not False else 0.0
    dry = cfg.get("sea") is False                          # 5.25.15 (run 22, item 64): a land elevation model: ground under sea level (the Fens)
    if dry:                                                # was drawn in the sea's blue and keyed "0 to 200 m deep"
        lo = max(lo, mid)
    if cfg["classes"]:
        breaks, ends = fixed_or_edges(cfg, a)
        if dry:
            breaks = [b for b in breaks if b > mid + 1e-9]
        elif not any(abs(b - mid) < 1e-9 for b in breaks) and lo < mid < hi:
            raise RasterLayerError(f"layer '{l.id}': raster.ramp hypsometric splits the classes at {_fmt(mid)} (raster.midpoint); "
                                   f"give {_fmt(mid)} as one of raster.classes")
        lab = list(cfg["labels"]) if isinstance(cfg["labels"], list) and len(cfg["labels"]) == len(breaks) + 1 else None
        if lab is None:
            lab = [_depth_words(x, mid, str(cfg.get("unit") or "m")) for x in _edge_labels(breaks, *_data_ends(breaks, lo, hi), _fmt)]
            if dry and breaks:
                lab = _dry_ends(lab, breaks, str(cfg.get("unit") or "m"))
    else:
        sea, land = [], []
        if lo < mid:
            depth = mid - lo
            shelf = 200.0 if depth > 400 else nice_round(depth / 2, "nearest")
            sea = [mid - v for v in reversed([shelf] + [x for x in _nice_steps(shelf, depth, HYPSO_SEA_CLASSES - 1) if x > shelf])]
        if hi > mid:
            land = [mid + v for v in _nice_steps(0.0, hi - mid, HYPSO_LAND_CLASSES)]
        breaks = sorted(set(sea + ([mid] if lo < mid < hi else []) + land))
        lab = _edge_labels(breaks, *_data_ends(breaks, lo, hi), _fmt)
        unit = str(cfg.get("unit") or "m")
        lab = [_depth_words(x, mid, unit) for x in lab]
        if dry and breaks:
            lab = _dry_ends(lab, breaks, unit)
    n_sea = sum(1 for b in breaks if b <= mid + 1e-9) if lo < mid else 0
    n_land = len(breaks) + 1 - n_sea
    sa, la = map_look.hypsometric_parts(t)
    colors = map_look.hypsometric(sa, la, n_sea, n_land, map_look.ground_kind(t))
    ice = n_land > 1 and getattr(plan, "look", "classic") != "classic" and (cfg.get("ice") if cfg.get("ice") is not None else far_south(plan))
    if ice:
        colors = colors[:n_sea] + map_look.ice(sa, n_land, map_look.ground_kind(t))
    if n_land == 1 and n_sea >= 3 and l.raster["sea_share"] < 1 - LAND_AS_GROUND:
        # 5.25.16 (run 23, item 69): a map of the sea floor with its land in one class drew all of Australia in the ramp's strongest land
        # colour, louder than the trenches; land that is only the ground takes the ramp's palest tint (small islands keep the strong one)
        arm = map_look.hypsometric(sa, la, n_sea, 4, map_look.ground_kind(t))
        colors = arm[:n_sea] + [arm[n_sea]]
    if n_land == 1 and n_sea and not isinstance(cfg.get("labels"), list):
        lab[-1] = f"Land, {lab[-1]}" if _re_range(lab[-1]) else "Land"                       # 5.25.16: "0 to 793 m" under six classes of depth did not say it was land
    if cfg["reverse"]:
        colors = colors[::-1]
    how = (f"{len(breaks) + 1} land-and-sea classes split at {_fmt(mid)} ({n_sea} sea, {n_land} land), each arm stretched over its own "
           f"classes from " + ("the brand's water hue, the ice lightest on its highest ground" if ice else "the brand's diverging ends"))
    return breaks, lab, colors, how


ICE_LAT = limits.get("ice_sheet_south_of")   # south of it all land is the ice sheet's, or its islands'


def far_south(plan) -> bool:
    """Whether everything the map shows lies in the Antarctic."""
    ext = getattr(plan, "extent", None)
    if ext is None:
        return False
    import geom as gk
    x0, y0, x1, y1 = ext
    xs, ys = [x0, x1, (x0 + x1) / 2, x0, x1], [(y0 + y1) / 2, (y0 + y1) / 2, y0, (y0 + y1) / 2, (y0 + y1) / 2]
    _lon, lat = gk.transformer(plan.crs, "EPSG:4326").transform(xs + [(x0 + x1) / 2], ys + [y1])
    return bool(max(lat) <= ICE_LAT + 5.0)


def _dry_ends(lab: list[str], breaks: list[float], unit: str) -> list[str]:
    """The end classes of a land elevation model, open: the window's grid averages the summits (Ben Nevis, 1,345 m, read 1,250 m on a sheet of
    all Great Britain), so its own highest cell is not the highest ground."""
    return [f"Under {_fmt(breaks[0])} {unit}", *lab[1:-1], f"{_fmt(breaks[-1])} {unit} and higher"]


def _re_range(label: str) -> bool:
    import re as _re
    return bool(_re.match(r"^-?[\d,.]+ to -?[\d,.]+", str(label)))


def _depth_words(label: str, mid: float, unit: str) -> str:
    """'-5,132 to -3,000' reads '3,000 to 5,132 m deep'; '0 to 500' reads '0 to 500 m' (a label the build wrote, not one the person gave)."""
    import re as _re
    m = _re.match(r"^(-?[\d,.]+) to (-?[\d,.]+)$", label)
    end = _re.match(r"^(?:below (-?[\d,.]+)|(-?[\d,.]+) and above)$", label)
    if end:
        v = float((end[1] or end[2]).replace(",", ""))
        depth = f"{_fmt(abs(v - mid))} {unit} deep"
        if end[1]:
            return f"{depth} and more" if v < mid else f"Below {_fmt(v)} {unit}"
        return f"Under {depth}" if v < mid else f"{_fmt(v)} {unit} and higher"
    if not m:
        return label
    a_, b_ = (float(x.replace(",", "")) for x in m.groups())
    if b_ <= mid:
        return f"{_fmt(abs(b_ - mid))} to {_fmt(abs(a_ - mid))} {unit} deep"
    return f"{_fmt(a_)} to {_fmt(b_)} {unit}"


def class_edges(classes, a) -> tuple[list[float], tuple[bool, bool]]:
    """1.2.0: raster.classes given with the data's own ends ([1, 5, 10, 20, 100] over values 1 to 100) are class edges, not
    breaks: a first value at or below the data's minimum and a last at or above its maximum are dropped from the breaks, so there is no
    empty "below 1" or "100 and above" class. Returns (the interior breaks, (first dropped, last dropped))."""
    b = sorted(float(x) for x in classes)
    data = np.ma.compressed(np.ma.masked_invalid(np.ma.asarray(a, dtype="float64")))
    if not len(data) or len(b) < 2:
        return b, (False, False)
    lo, hi = float(np.min(data)), float(np.max(data))
    lead, trail = b[0] <= lo, b[-1] >= hi
    inner = b[(1 if lead else 0):(len(b) - 1 if trail else len(b))]
    if not inner:                                         # every value given is an end: keep them as breaks
        return b, (False, False)
    return inner, (lead, trail)


def _data_ends(breaks: list[float], lo: float, hi: float) -> tuple:
    """The data's own extremes as class ends; None for one that reads as a stray figure beside the breaks (classify.ragged_end): it is the
    drawn window's, and another box or grid has another."""
    import classify as cf
    return tuple(None if cf.ragged_end(float(_fmt(v).replace(",", "")), breaks, 4) else v for v in (lo, hi))


def _edge_labels(breaks: list[float], lo, hi, fmt) -> list[str]:
    """Class labels for interior breaks with known end edges: "1 to 5", "5 to 10", ..., "20 to 100"; an open end keeps the usual words."""
    edges = ([lo] if lo is not None else [None]) + list(breaks) + ([hi] if hi is not None else [None])
    out = []
    n = len(breaks) + 1
    for i in range(n):
        f_, t_ = edges[i], edges[i + 1]
        if f_ is None:
            out.append(f"below {fmt(t_)}")
        elif t_ is None:
            out.append(f"{fmt(f_)} and above")
        else:
            out.append(f"{fmt(f_)} to {fmt(t_)}")
    return out
