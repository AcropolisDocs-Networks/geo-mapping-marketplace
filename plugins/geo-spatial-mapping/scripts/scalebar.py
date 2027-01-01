#!/usr/bin/env python3
"""scalebar-northarrow: map scale, scale bar and north arrow math for the display projection (spec 7.3, 10, 12.3 MAP-CRS-003).

    scalebar.py info --crs EPSG:5070 --bbox xmin ymin xmax ymax --frame-mm 250 [--units auto|mi|km|both] [--rotation 0]

A scale bar is true only where the projection's local scale factor is 1. This module measures the factor with PROJ at the
center and the corners of the extent, corrects the bar for it, and reports how much the scale varies across the map so the
cartographic lint can warn (or block) instead of drawing a bar that lies. Nothing here draws; layout renders the model.
"""
from __future__ import annotations

import argparse
import json
import math
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import gmap_common as gc  # noqa: E402
import geom as gk
import limits

M_PER_MI = 1609.344
M_PER_NMI = 1852.0                       # 5.5.0: nautical miles, for a sea chart
PER_UNIT = {"mi": M_PER_MI, "nmi": M_PER_NMI, "km": 1000.0, "m": 1.0}
NICE = (1, 2, 2.5, 5)
HIDE_BELOW_SCALE = 50_000_000            # smaller scales than 1:50M: no scale bar (spec 10)
OTHER_UNITS = limits.get("other_units_share_min")
WARN_VARIATION = limits.get("scale_bar_variation_warn")      # local scale varies by more than this across the frame
BLOCK_VARIATION = 0.25                   # more than 25%: a bar would mislead
NORTH_UPRIGHT_TOLERANCE = 0.5            # degrees of grid convergence ignored


POLE_LAT = 88.0                  # a bar drawn true this near a pole says "at the pole"


def _proj(crs):
    from pyproj import CRS, Proj
    c = CRS.from_user_input(crs)
    return c, Proj(c)


def _lonlat_of(crs, xs, ys):
    from pyproj import CRS
    t = gk.transformer(CRS.from_user_input(crs), "EPSG:4326")
    return t.transform(xs, ys)


def local_factors(crs, x: float, y: float) -> dict:
    """PROJ's scale factors at a point given in the CRS: meridional, parallel, areal, and meridian convergence (degrees)."""
    c, p = _proj(crs)
    if c.is_geographic:
        lat = y
        k = 1.0 / max(math.cos(math.radians(lat)), 1e-6)       # a degree grid drawn linearly: east-west stretch
        return {"h": 1.0, "k": k, "areal": k, "convergence": 0.0, "geographic": True}
    lon, lat = _lonlat_of(c, [x], [y])
    f = p.get_factors(lon[0], lat[0])
    return {"h": float(f.meridional_scale), "k": float(f.parallel_scale), "areal": float(f.areal_scale),
            "convergence": float(f.meridian_convergence), "geographic": False}


def to_meters_factor(crs) -> float:
    from pyproj import CRS
    c = CRS.from_user_input(crs)
    if c.is_geographic:
        return 111_320.0                                       # per degree at the equator; corrected by cos(lat) above
    try:
        return float(c.axis_info[0].unit_conversion_factor)
    except Exception:  # noqa: BLE001
        return 1.0


def true_at_latitude(value, bbox, crs) -> float | None:
    """5.5.0: `elements.scale_bar.true_at: <latitude> | centre`: the latitude where the bar is true. None when not asked."""
    if value is None or value is False or value == "":       # 5.18.0: 0 is the equator, not "not asked" (0 == False)
        return None
    if str(value).lower() in ("centre", "center", "auto", "true"):
        xmin, ymin, xmax, ymax = (float(v) for v in bbox)
        _lon, lat = _lonlat_of(crs, [(xmin + xmax) / 2], [(ymin + ymax) / 2])
        return round(float(lat[0]), 1)
    return gk.clamp_lat(value, 85.0)


def scale_info(crs, bbox, frame_mm: float, *, units: str = "auto", rotation: float = 0.0, segments: int | None = None, true_at=None, edge=None) -> dict:
    """Everything the layout needs to draw a true scale bar and a correct north arrow. `edge` (5.29.0): points on the drawn map's edge where that is
    not the frame's (a round polar map): the scale is compared there, not at corners nothing is drawn in. `true_at` (5.5.0): a latitude (or "centre") where the
    bar is true; the bar is then drawn for that latitude and labelled so, and a projection whose scale varies across the frame (Web
    Mercator on a sea chart) keeps its bar as a WARN instead of a BLOCK."""
    xmin, ymin, xmax, ymax = (float(v) for v in bbox)
    cx, cy = (xmin + xmax) / 2, (ymin + ymax) / 2
    m_per_unit = to_meters_factor(crs)
    width_m = (xmax - xmin) * m_per_unit
    pts = [(cx, cy), *(edge or [(xmin, ymin), (xmax, ymin), (xmin, ymax), (xmax, ymax)])]
    fac = [local_factors(crs, x, y) for x, y in pts]
    # a bar is read along the frame's horizontal, so the parallel factor is the one that matters
    ks = [f["k"] for f in fac]
    kc = ks[0]
    variation = (max(ks) - min(ks)) / kc if kc else 0.0
    if fac[0]["geographic"]:                                   # degrees: ground m per degree of longitude at the center latitude
        width_m = (xmax - xmin) * 111_320.0 * math.cos(math.radians(cy))
        kc, variation = 1.0, (max(ks) - min(ks)) / max(min(ks), 1e-9)
    unbounded = not math.isfinite(variation)
    if unbounded and true_at is None:
        # 5.20.0 (run day 1, item 3): a world map's corners lie off the globe (the factor there is inf or nan) and the default bar BLOCKed with
        # "varies by inf%"; at world scale the bar is drawn true at the centre and says so, or left off with a note below 1:50M
        true_at = "centre"
    lat_true = true_at_latitude(true_at, bbox, crs)
    if lat_true is not None and not fac[0]["geographic"]:
        lon_c = _lonlat_of(crs, [cx], [cy])[0][0]
        xt, yt = gk.transformer("EPSG:4326", crs).transform(lon_c, lat_true)
        kc = local_factors(crs, xt, yt)["k"] or kc
        out_lat = lat_true
    else:
        out_lat = None
    ground_m_per_mm = width_m / (frame_mm * kc) if frame_mm > 0 else 0.0     # true ground distance under 1 mm of paper at the center
    denom = ground_m_per_mm * 1000.0
    out: dict = {"scale_denominator": round(denom), "ratio": f"1:{round(denom, -int(max(0, math.floor(math.log10(max(denom, 1))) - 2))):,.0f}",
                 "variation": round(variation, 4) if not unbounded else None, "center_factor": round(kc, 5), "frame_mm": frame_mm}
    # ---- scale bar
    unit = units
    second = None
    if unit == "auto":
        unit, out["units_reason"], out["units_mixed"] = units_auto(crs, (xmin, ymin, xmax, ymax))
        if REGION_COUNTRIES.get() and out["units_mixed"]:          # 3.1.0 (G-10): a region of miles and km countries gets a bar in both
            second = "km" if unit == "mi" else "mi"
            out["units_reason"] += f"; a second bar in {'kilometres' if second == 'km' else 'miles'} for {', '.join(out['units_mixed'])}"
    elif unit == "both":                                               # 3.1.0: asked for, whatever the place
        unit, second = ("mi", "km")
    out["units"] = unit
    out["units_second"] = second
    sev = "ok"
    if denom >= HIDE_BELOW_SCALE:
        out["bar"] = None
        out["bar_hidden"] = f"1:{denom / 1e6:.0f}M is smaller than 1:50M; a scale bar would mislead"
    else:
        out["bar"] = bar_model(ground_m_per_mm, frame_mm, unit, segments)
        out["bar2"] = bar_model(ground_m_per_mm, frame_mm, second, segments) if second else None
        if out_lat is not None:
            hemi = "N" if out_lat >= 0 else "S"
            for b in (out["bar"], out["bar2"]):
                if b and b.get("ticks"):
                    b["ticks"][-1]["label"] += " at the pole" if abs(out_lat) > POLE_LAT else f" at {abs(out_lat):g}°{hemi}"      # 5.25.17: a reader met "at 89.4°S"
            out["true_at_lat"] = out_lat
        if out["bar2"] is not None and not out["bar2"].get("ticks"):
            out["bar2"] = None
        out["bar_hidden"] = None
        if not out["bar"].get("ticks"):                # 1.13.0: a frame too small for any round length (a fit candidate squeezed to nothing) has no bar
            out["bar"] = None
            out["bar_hidden"] = "the map frame is too small for a scale bar"
    if unbounded or variation > BLOCK_VARIATION:
        sev = "block"
    elif variation > WARN_VARIATION:
        sev = "warn"
    vary = "without bound (the frame reaches past the projection's edge)" if unbounded else f"by {variation:.0%}"
    msg = (f"scale varies {vary} across the extent; the bar is true only near the center" if sev != "ok" else f"scale is uniform to within {max(variation, 0.01):.0%}")
    if sev != "ok" and out["bar"] is None:
        # 5.20.0: no bar is drawn, so no bar misleads: said as a note, never a WARN or a BLOCK
        sev, msg = "info", f"scale varies {vary} across the extent; no scale bar is drawn ({out['bar_hidden']})"
    if sev == "block" and out_lat is not None:      # 5.5.0: the bar says where it is true, so it no longer misleads
        sev = "warn"
        msg = f"scale varies {vary} across the extent; the bar is drawn true at {abs(out_lat):g}°{'N' if out_lat >= 0 else 'S'} and says so"
    elif sev == "block":
        msg += "; elements.scale_bar.true_at: <latitude> (or centre) draws a bar true at one latitude and labelled so"
    out["distortion"] = {"severity": sev, "message": msg}
    out["north"] = north_arrow(crs, cx, cy, bbox, rotation)
    return out


import contextvars as _cv
REGION_COUNTRIES: "_cv.ContextVar[list | None]" = _cv.ContextVar("gmap_region_countries", default=None)
WORDS_UNITS: "_cv.ContextVar[str | None]" = _cv.ContextVar("gmap_words_units", default=None)
_KM = re.compile(r"(?<!per )\b\d[\d.,]*[\s-]*(?:km|kilomet(?:er|re)s?)\b(?!\s*[²2]|\s*/|\s+(?:per|an)\b)", re.I)      # a speed is no distance: a note on walking at 4.5 km/h turned a map of Seattle to kilometres
_MI = re.compile(r"(?<!per )\b\d[\d.,]*[\s-]*(?:mi|miles?)\b(?!\s*[²2]|\s*/|\s+(?:per|an)\b)", re.I)


def words_units(spec: dict) -> str | None:
    """The distance unit the map's own words count in ("4 to 17 km away"), when they use one and only one: its scale bar measures in the same,
    whatever the country's roads do. None: the words name no distance, or both."""
    el = spec.get("elements") or {}
    said = [(el.get("title") or {}).get("text"), (el.get("title") or {}).get("subtitle"), (el.get("legend") or {}).get("title")]
    for l in spec.get("layers") or []:
        g, c = l.get("legend") or {}, l.get("classification") or {}
        said += [g.get("title"), g.get("note"), l.get("title"), *(c.get("order") or []), *(c.get("labels") or [] if isinstance(c.get("labels"), list) else [])]
    words = " \n ".join(str(s) for s in said if s)
    km, mi = bool(_KM.search(words)), bool(_MI.search(words))
    return ("km" if km else "mi") if km != mi else None


def units_auto(crs, bbox) -> tuple[str, str, list]:
    """units: auto (1.5.0, R3-UNITS): the distance units of the country under the centre (data/countries.yaml), with the reason, and the
    countries in the window whose units differ (MAP-LOC-002). Replaces the old US box, which gave Canada and Mexico miles (U2)."""
    import geo_locale as gl
    said = WORDS_UNITS.get()
    if said:
        return said, f"the map's own words count in {'miles' if said == 'mi' else 'kilometres'}", []
    reg = REGION_COUNTRIES.get()
    if reg:                                   # 3.0.0 (G-10): the units of the region's own countries, not of whatever the window reaches
        units = {c: (gl.country(c) or {}).get("units", "km") for c in reg}
        if len(set(units.values())) == 1:
            u = next(iter(units.values()))
            names = ", ".join((gl.country(c) or {}).get("name") or c for c in reg[:3])
            return u, f"the region is in {names}, which use{'s' if len(reg) == 1 else ''} {'miles' if u == 'mi' else 'kilometres'}", []
        u = "mi" if "US" in reg else "km"
        return u, "the region spans countries with different units; " + ("miles, as the region includes the United States" if u == "mi" else "kilometres"), \
            [c for c, v in units.items() if v != u]
    xmin, ymin, xmax, ymax = bbox
    try:
        xs = [(xmin + xmax) / 2, xmin, xmax, xmin, xmax, (xmin + xmax) / 2, (xmin + xmax) / 2, xmin, xmax]
        ys = [(ymin + ymax) / 2, ymin, ymin, ymax, ymax, ymin, ymax, (ymin + ymax) / 2, (ymin + ymax) / 2]
        lon, lat = _lonlat_of(crs, xs, ys)
    except Exception:  # noqa: BLE001
        return "km", "the centre could not be placed; kilometres", []
    iso = gl.country_at(float(lon[0]), float(lat[0]))
    row = gl.country(iso)
    unit = (row or {}).get("units", "km")
    there = [gl.country_at(float(lo), float(la)) for lo, la in zip(lon[1:], lat[1:], strict=True)]
    there = [o for o in there if o and o != iso and (gl.country(o) or {}).get("units", "km") != unit]
    # a corner of Canada on a map of the United States is not a map of both
    others = list(dict.fromkeys(there)) if len(there) >= OTHER_UNITS * (len(lon) - 1) else []
    why = (f"the centre is in {row['name']} ({iso}), which uses {'miles' if unit == 'mi' else 'kilometres'}" if row
           else "the centre is not in a country (at sea); kilometres")
    return unit, why, others


def nice_length(max_ground: float) -> float:
    """The largest 1, 2, 2.5 or 5 x 10^n that does not exceed max_ground."""
    if max_ground <= 0:
        return 0.0
    e = math.floor(math.log10(max_ground))
    best = 0.0
    for p in (e - 1, e):
        for n in NICE:
            v = n * 10 ** p
            if v <= max_ground + 1e-12 and v > best:
                best = v
    return best


def bar_model(ground_m_per_mm: float, frame_mm: float, unit: str, segments: int | None = None, max_frac: float = 0.28,
              total: float | None = None) -> dict:
    """`total` (5.25.6): a ground length to keep (a tour's bar between two stops), else the largest round length within max_frac."""
    per_unit = PER_UNIT.get(unit, 1.0)
    max_ground = ground_m_per_mm * frame_mm * max_frac / per_unit
    total = float(total) if total else nice_length(max_ground)
    if total <= 0:
        return {"total": 0, "length_mm": 0, "unit": unit, "segments": []}
    n = segments or _segments(total)
    step = total / n
    length_mm = total * per_unit / ground_m_per_mm
    decimals = 0 if float(step).is_integer() else (1 if round(step * 10) == step * 10 else 2)
    segs = [{"from": round(i * step, 6), "to": round((i + 1) * step, 6), "start_mm": round(length_mm * i / n, 4), "end_mm": round(length_mm * (i + 1) / n, 4)}
            for i in range(n)]
    ticks = [{"at_mm": round(length_mm * i / n, 4), "label": f"{i * step:.{decimals}f}".rstrip("0").rstrip(".") if decimals else f"{i * step:.0f}"} for i in range(n + 1)]
    ticks[-1]["label"] = f"{total:g} {unit}"
    return {"total": total, "unit": unit, "length_mm": round(length_mm, 4), "segments": segs, "ticks": ticks, "decimals": decimals}


TICK_LABEL_GAP_MM = 1.0


LABEL_HALO_MM = 0.45         # 5.22.0: the halo drawn round each tick label (map_render.draw_scale_bar)
WIDTH_MARGIN = 1.08          # 5.22.0: measured widths are a font's metrics; the drawn face can run wider


def thin_ticks(ticks: list[dict], width_of, gap_mm: float = TICK_LABEL_GAP_MM, halo_mm: float = 0.0) -> list[dict]:
    """The tick labels that can be drawn without touching (TODO from the sample-map showcase: 150, 200, 250 mi crowded at the right end). The
    first (0) and the last (the total with its unit, the widest) always stay; between them every label, else every second, third... is kept,
    and an interior label that would still touch the last one is dropped. `width_of(label)` is the label's width in mm (labels are centred).
    5.22.0 (run days 4 and 5, items 13 and 14): "100 mi" sat on its "50": each label is measured with its halo on both sides and a margin
    for the drawn face, so labels kept apart are apart on the sheet."""
    if len(ticks) <= 2:
        return list(ticks)
    raw_width = width_of

    def width_of(label):                                # noqa: F811 - the measured width, with the halo and the margin
        return raw_width(label) * (WIDTH_MARGIN if halo_mm else 1.0) + 2 * halo_mm

    # 3.4.0 (Antakya #11): "2 2.5 km" read as one number: the label before the end label keeps a wider gap (two digit widths), so the last
    # two never run together
    end_gap = max(2 * gap_mm, 2 * width_of("0"))
    # 4.2.0: "0.1 0.2 0.3" at about 1:24,000 on a square sheet stood a third of a digit apart and read as one string. Labels
    # with a decimal point keep a digit and a half between them; whole numbers keep the gap they had
    wide = 1.5 * width_of("0") if any("." in str(t_["label"]) for t_ in ticks) else 0.0
    gap_mm = max(gap_mm, wide)

    def fits(sel):
        return all(a["at_mm"] + width_of(a["label"]) / 2 + (end_gap if b is ticks[-1] else gap_mm) <= b["at_mm"] - width_of(b["label"]) / 2
                   for a, b in zip(sel, sel[1:]))
    n = len(ticks) - 1
    # 5.17.0 (the pen-and-paper re-grade, ORIENT-2): labels at a step that divides the bar evenly come first, so the labels are evenly
    # spaced; "0 0.05 0.1 0.15 0.25 mi" read as a jump. Only when no even step keeps an interior label does the old rule (every label,
    # else every second..., the one before the end dropped when it would touch) decide
    for step in range(1, n):
        if n % step == 0:
            sel = [ticks[i] for i in range(0, n + 1, step)]
            if len(sel) > 2 and fits(sel):
                return sel
    if n > 1 and all(n % s_ for s_ in range(2, n)):                # a prime count of segments has no even interior step: the ends only
        return [ticks[0], ticks[-1]]
    for step in range(1, n + 1):
        keep = [ticks[i] for i in range(0, n, step)]
        while len(keep) > 1 and not fits(keep[-1:] + [ticks[-1]]):
            keep.pop()                                     # an interior label too close to the end label goes
        sel = keep + [ticks[-1]]
        if fits(sel):
            return sel
    return [ticks[0], ticks[-1]]


def _segments(total: float) -> int:
    m = total / 10 ** math.floor(math.log10(total))             # mantissa 1, 2, 2.5 or 5
    return {1.0: 2, 2.0: 4, 2.5: 5, 5.0: 5}.get(round(m, 3), 4) if m != 1.0 else 2


def north_arrow(crs, cx, cy, bbox, rotation: float = 0.0) -> dict:
    """Rotation to draw (clockwise degrees; 0 = up) or a reason to hide it.

    True north differs from the grid's 'up' by the meridian convergence. It is not one direction on world-scale or polar maps,
    so there the arrow is hidden with a reason instead of pointing somewhere wrong.
    """
    from pyproj import CRS
    c = CRS.from_user_input(crs)
    try:
        lon, lat = _lonlat_of(c, [bbox[0], bbox[2], (bbox[0] + bbox[2]) / 2], [bbox[1], bbox[3], (bbox[1] + bbox[3]) / 2])
        span = max(lon) - min(lon)
        polar = max(abs(v) for v in lat) > 80
    except Exception:  # noqa: BLE001
        span, polar = 0.0, False
    method = c.coordinate_operation.method_name.lower() if c.coordinate_operation else ""
    polar_crs = "polar" in c.name.lower() or "polar" in method
    polar_msg = {"show": False, "rotation": 0.0, "reason": "polar map: north points a different way across the frame"}
    if polar_crs:
        return polar_msg
    if span > 90:
        return {"show": False, "rotation": 0.0, "reason": "world-scale map: north is not one direction across the frame"}
    if polar:
        return polar_msg
    f = local_factors(c, cx, cy)
    conv = f["convergence"]
    # PROJ: meridian_convergence is the angle from grid north to true north; the arrow turns the other way to point at true north
    rot = (-conv + rotation) % 360
    if rot > 180:
        rot -= 360
    if abs(rot) < NORTH_UPRIGHT_TOLERANCE:
        rot = 0.0
    return {"show": True, "rotation": round(rot, 2), "reason": None, "convergence": round(conv, 3)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    i = sub.add_parser("info")
    i.add_argument("--crs", required=True)
    i.add_argument("--bbox", nargs=4, type=float, required=True)
    i.add_argument("--frame-mm", type=float, required=True)
    i.add_argument("--units", default="auto", choices=["auto", "mi", "km", "m", "nmi", "both"])
    i.add_argument("--rotation", type=float, default=0.0)
    a = ap.parse_args(argv)
    print(json.dumps(scale_info(a.crs, a.bbox, a.frame_mm, units=a.units, rotation=a.rotation), indent=2))
    return gc.EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
