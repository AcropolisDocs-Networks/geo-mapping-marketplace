#!/usr/bin/env python3
"""section: a terrain cross-section drawn into a print map (1.20.0).

    elements:
      section:
        on: true
        line: [[-112.25, 36.12], [-112.10, 36.10]]     # A and A' in lon/lat (5.5.0: or more points, a route), or {layer: cut} (the whole line)
        dem: dem.tif                                    # optional: else the DEM of the map's hillshade
        sun: auto                                       # auto: the hillshade's one sun; {azimuth, altitude}; off
        exaggeration: auto                              # auto: true scale when the box is tall enough, else the least of 2, 3, 5, 10
        labels: [{text: Isis Temple, at: [-112.17, 36.11]}]   # names set at their place along the cut (within 1 km of it)
        low_point: true                                 # the lowest elevation on the cut, named in metres
        ends: [A, "A′"]
        title: "Section A–A′ along the sun's path"
        position: lower-left                            # as elements.figures; w_mm (default 120)
        vertex_names: [Santiago, Los Andes, Uspallata, Mendoza]   # 5.22.0: one name per point of `line`, set under its tick on the distance axis
        high_point: true                                # 5.22.0: the highest elevation on the cut, named in metres (high_name: a summit's name)
        rect_mm: [x, y, w, h]                           # the box's place, measured from the MAP FRAME's top-left corner (not the page's;
                                                        # from: page measures it from the page), as elements.figures

5.22.0 (run a test map, item 24): the box keeps off the cut. With no rect_mm, a corner where the box would cover the cut on the map, or the place
at either end of it (where the start's name sits, Santiago), is passed over for one where it covers neither; the notes say which corner it
took. rect_mm is the person's own place and is kept as given.

The cut is sampled along the WGS84 geodesic at the DEM's own spacing (bilinear). With a sun, the shadow line is the highest sun ray reaching each
point, worked in the plane of the cut from a run-in past its sunward end (so ridges beyond A still throw their shadow in): exact when the cut
runs along the sun's bearing, and drawn only when the cut is within 45 degrees of it (the notes say how far off it is). Every colour is a brand
token; the box is a figure (map_extras.place_figures), so labels keep clear of it and every rebuild draws it again. The cut itself is drawn
on the map as a dashed line with its end letters.
"""
from __future__ import annotations

import math
import sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import svg_draw as sd  # noqa: E402
import textmeasure as tm  # noqa: E402
import geom as gk  # noqa: E402

WGS84 = "EPSG:4326"
RUN_IN_MAX_M = 20000.0
MAX_SAMPLES = 2000
MAX_SUN_OFF_DEG = 45.0
MIN_PLOT_H_MM = 14.0
MIN_LINK_PLOT_H_MM = 24.0        # 5.25.8 (item 44 reader points): a link's section shows its clearance, which needs height to read
MAX_PLOT_H_MM = 70.0
NICE_VE = (2, 3, 5, 10, 20)
NICE_VE_FINE = (2, 3, 4, 5, 6, 8, 10, 12, 15, 20, 25, 30, 40, 50)     # 5.25.8: a box given its height (or a link's) fills it
PT = 0.3528


LAST_SHEET: dict = {}                    # 5.22.0: the cut as drawn on the sheet (mm), for the box's placement
END_CLEAR_MM = 9.0                        # the box keeps this far from either end of the cut, where the end's place name sits
LINE_CLEAR_MM = 2.0


class SectionError(Exception):
    pass


def beside_tick(tick: float, half: float, right: float) -> float:
    """The middle of a label `half` wide a side that stands beside a tick: on its right, or on its left where the plot ends."""
    return tick + half if tick + 2 * half <= right else tick - half


def keep_off(line=None):
    """5.22.0 (run day 8, item 24): the sheet shape a section box must not cover: the cut grown LINE_CLEAR_MM, and a disc of END_CLEAR_MM
    round each end (the start's place name sits there). None when no cut was drawn."""
    ln = line if line is not None else LAST_SHEET.get("line")
    if ln is None or ln.is_empty:
        return None
    import shapely
    c = list(ln.coords)
    return shapely.union_all([ln.buffer(LINE_CLEAR_MM), shapely.Point(c[0]).buffer(END_CLEAR_MM), shapely.Point(c[-1]).buffer(END_CLEAR_MM)])


def along_boxes() -> list:
    """The cut on the sheet as small boxes in a row, for the names to keep off."""
    ln = LAST_SHEET.get("line")
    if ln is None or ln.is_empty:
        return []
    import layout as lo
    pts = [ln.interpolate(i * LINE_CLEAR_MM) for i in range(int(ln.length // LINE_CLEAR_MM) + 1)]
    return [lo.Rect(p.x - LINE_CLEAR_MM / 2, p.y - LINE_CLEAR_MM / 2, p.x + LINE_CLEAR_MM / 2, p.y + LINE_CLEAR_MM / 2) for p in pts]


def bearing(a, b) -> float:
    from pyproj import Geod
    fwd, _back, _d = Geod(ellps="WGS84").inv(a[0], a[1], b[0], b[1])
    return fwd % 360.0


def cut_points(a, b, spacing_m: float, before_m: float = 0.0, after_m: float = 0.0):
    """Points every `spacing_m` along the geodesic from `before_m` before A to `after_m` past B, and their distance from A (negative before A)."""
    from pyproj import Geod
    g = Geod(ellps="WGS84")
    az, back, D = g.inv(a[0], a[1], b[0], b[1])
    start = g.fwd(a[0], a[1], back, before_m)[:2] if before_m > 0 else a
    total = before_m + D + after_m
    n = max(2, int(math.ceil(total / max(spacing_m, 1.0))) + 1)
    d = np.linspace(-before_m, D + after_m, n)
    lon, lat, _ = g.fwd(np.full(n, start[0]), np.full(n, start[1]), np.full(n, az), d + before_m)
    return np.column_stack([lon, lat]), d, float(D)


def poly_points(verts, spacing_m: float):
    """5.5.0: points every `spacing_m` along a polyline of lon/lat vertices, each leg on its geodesic, and their distance from the
    first vertex. -> (points n x 2, distances, total length, the distance of each vertex)."""
    from pyproj import Geod
    g = Geod(ellps="WGS84")
    pts, ds, at, total = [], [], [0.0], 0.0
    for (a, b) in zip(verts[:-1], verts[1:]):
        az, _back, L = g.inv(a[0], a[1], b[0], b[1])
        n = max(2, int(math.ceil(L / max(spacing_m, 1.0))) + 1)
        d = np.linspace(0.0, L, n)
        lon, lat, _ = g.fwd(np.full(n, a[0]), np.full(n, a[1]), np.full(n, az), d)
        first = 0 if not pts else 1                       # each leg after the first starts where the last one ended
        pts.append(np.column_stack([lon, lat])[first:])
        ds.append(d[first:] + total)
        total += float(L)
        at.append(total)
    return np.vstack(pts), np.concatenate(ds), total, at


def shadow_line(d: np.ndarray, z: np.ndarray, tan_alt: float, sun_ahead: bool) -> np.ndarray:
    """The height of the highest sun ray over each sample: walking from the sunward end, H = max(z, H_prev - step x tan(altitude))."""
    zz = np.where(np.isfinite(z), z, -1e9)
    order = range(len(d) - 1, -1, -1) if sun_ahead else range(len(d))
    h = np.full(len(d), -1e9)
    prev, prev_d = -1e9, None
    for i in order:
        cur = zz[i] if prev_d is None else max(zz[i], prev - abs(d[i] - prev_d) * tan_alt)
        h[i], prev, prev_d = cur, cur, d[i]
    return h


def compute(dem_path, a, b, sun: dict | None, verts=None) -> dict:
    """The cut's profile and, with a sun, its shadow line. -> {d, z, shadow (or None), length_m, sun_off_deg, notes}. 5.5.0: `verts`
    (three or more lon/lat points) profiles the whole polyline, leg by leg on the geodesic, at most 2,000 samples; a sun's shadow is for a
    straight cut only."""
    import raster_io as rio
    import terrain as tr
    spacing = max(5.0, tr.dem_resolution_m(dem_path))
    notes: list[str] = []
    if verts is not None and len(verts) > 2:
        from pyproj import Geod
        total = sum(Geod(ellps="WGS84").inv(p[0], p[1], q[0], q[1])[2] for p, q in zip(verts[:-1], verts[1:]))
        pts0, d0, D, at = poly_points(verts, max(spacing, total / (MAX_SAMPLES - 1)))
        z0 = rio.sample(dem_path, pts0, WGS84)
        if not np.isfinite(z0).any():
            raise SectionError("the DEM holds no elevation along the cut")
        if sun:
            notes.append("section: the cut bends, so no shadow line is drawn (a shadow is worked along one straight cut)")
        notes.append(f"section: along the whole line, {len(verts)} points and {len(verts) - 1} legs, sampled every {d0[1] - d0[0]:,.0f} m on the geodesic")
        return {"d": d0, "z": z0, "shadow": None, "length_m": D, "spacing_m": float(d0[1] - d0[0]), "bearing": bearing(verts[0], verts[-1]), "sun_off_deg": None,
                "sun": None, "run_in_m": 0.0, "notes": notes, "vertex_at": at}
    brg = bearing(a, b)
    run_in, sun_ahead, off, tan_eff = 0.0, True, None, None
    if sun:
        off = ((sun["azimuth"] - brg + 180.0) % 360.0) - 180.0       # the sun's bearing from the cut's direction A to B
        sun_ahead = abs(off) < 90.0
        along = abs(off) if sun_ahead else 180.0 - abs(off)
        if along > MAX_SUN_OFF_DEG:
            notes.append(f"section: the cut runs {along:.0f} degrees off the sun's bearing, so no shadow line is drawn (it is exact along the sun's path)")
            sun = None
        else:
            tan_eff = math.tan(math.radians(max(0.5, sun["altitude"]))) / max(math.cos(math.radians(along)), 1e-6)
            if along > 5:
                notes.append(f"section: the cut runs {along:.0f} degrees off the sun's bearing; the shadow line is worked in the plane of the cut")
    pts0, d0, D = cut_points(a, b, spacing)
    z0 = rio.sample(dem_path, pts0, WGS84)
    if not np.isfinite(z0).any():
        raise SectionError("the DEM holds no elevation along the cut")
    shadow = None
    if sun:
        relief = float(np.nanmax(z0) - np.nanmin(z0))
        run_in = min(RUN_IN_MAX_M, relief / tan_eff * 1.5 + spacing) if tan_eff else 0.0
        pts, d, _D = cut_points(a, b, spacing, before_m=0.0 if sun_ahead else run_in, after_m=run_in if sun_ahead else 0.0)
        z = rio.sample(dem_path, pts, WGS84)
        h = shadow_line(d, z, tan_eff, sun_ahead)
        inside = (d >= -1e-6) & (d <= D + 1e-6)
        shadow = np.interp(d0, d[inside], h[inside])
    return {"d": d0, "z": z0, "shadow": shadow, "length_m": D, "spacing_m": spacing, "bearing": brg, "sun_off_deg": off, "sun": sun,
            "run_in_m": run_in, "notes": notes}


def along_cut(a, b, lonlat) -> tuple[float, float]:
    """(distance along the cut from A, distance off it), in metres, of a point (a flat-earth projection at the cut's latitude)."""
    lat0 = math.radians((a[1] + b[1]) / 2)
    kx, ky = 111320.0 * math.cos(lat0), 110540.0
    ax, ay = 0.0, 0.0
    bx, by = (b[0] - a[0]) * kx, (b[1] - a[1]) * ky
    px, py = (lonlat[0] - a[0]) * kx, (lonlat[1] - a[1]) * ky
    L = math.hypot(bx, by) or 1.0
    ux, uy = bx / L, by / L
    return (px - ax) * ux + (py - ay) * uy, abs(-(px - ax) * uy + (py - ay) * ux)


def along_poly(verts, lonlat) -> tuple[float, float]:
    """5.5.0: (distance along a polyline from its first point, distance off it), in metres, of a point: the nearest place on it, in an
    equidistant projection centred on the line."""
    import shapely
    lon0 = float(np.mean([v[0] for v in verts]))
    lat0 = float(np.mean([v[1] for v in verts]))
    tr = gk.transformer(WGS84, f"+proj=aeqd +lat_0={lat0} +lon_0={lon0} +units=m")
    xs, ys = tr.transform([v[0] for v in verts], [v[1] for v in verts])
    ln = shapely.LineString(list(zip(xs, ys)))
    px, py = tr.transform(lonlat[0], lonlat[1])
    p = shapely.Point(px, py)
    return float(ln.project(p)), float(ln.distance(p))


def _nice_step(span: float, target: int = 5) -> float:
    raw = span / max(target, 1)
    mag = 10 ** math.floor(math.log10(raw)) if raw > 0 else 1
    for m in (1, 2, 2.5, 5, 10):
        if raw <= m * mag:
            return m * mag
    return 10 * mag


def compass(az: float) -> str:
    names = ["northern", "north-eastern", "eastern", "south-eastern", "southern", "south-western", "western", "north-western"]
    return names[int(((az % 360) + 22.5) // 45) % 8]


def svg(prof: dict, cfg: dict, t: dict, w_mm: float = 120.0, label_pt: float = 7.0, h_mm: float | None = None) -> tuple[str, list[float], list[str]]:
    """The section box as SVG markup in millimetres (its own viewBox): title, subtitle, ground, sunlit and shaded edges, the air in shadow,
    the sun and its grazing rays, names, the low point, the end letters, distance and height ticks. -> (inner markup, viewBox, notes)."""
    d, z, sh = np.asarray(prof["d"], float), np.asarray(prof["z"], float), prof.get("shadow")
    ok = np.isfinite(z)
    D = prof["length_m"]
    notes: list[str] = []
    small_pt = max(label_pt - 2, 6.0)      # 5.25.2 (run 15, i044.12): the axis and height figures printed at 5 pt, under the 6 pt floor of a print map
    pad, title_h, sub_h, axis_h = 3.0, label_pt * 1.25 * PT + 1.6, (label_pt - 1) * 1.25 * PT + 1.2, 6.0
    vnames = vertex_names(cfg, prof)
    if vnames:
        axis_h += (label_pt - 1) * PT * 1.25 + 1.0          # 5.22.0 (run day 8, item 24): a row of the route's place names under the ticks
    plot_w = w_mm - 2 * pad - 9.0                      # 9 mm at the left for the height ticks
    k = plot_w / D                                     # mm per metre, both ways at true scale
    zmin, zmax = float(np.nanmin(z)), float(np.nanmax(z))
    los = prof.get("los")
    ray_z = f1 = None
    if los and ok[0] and ok[-1]:
        import terrain as te_
        za, zb = z[0] + los["h_a_m"], z[-1] + los["h_b_m"]
        # the ray drawn over the ground as drawn: the earth's bulge is taken off the ray, so the gap between them is the clearance
        ray_z = za + (zb - za) * d / D - te_.curvature_drop_m(d, D, los["k"])
        if los.get("freq_ghz"):
            f1 = np.array([te_.fresnel_radius_m(x, D - x, float(los["freq_ghz"])) for x in d])
        zmax = max(zmax, float(np.nanmax(ray_z + (f1 if f1 is not None else 0))))
    if sh is not None:
        zmax = max(zmax, float(np.nanmax(np.where(ok, np.minimum(sh, zmax + (zmax - zmin)), np.nan))))
    step_z = _nice_step(max(zmax - zmin, 1.0), 3)
    base = math.floor(zmin / step_z) * step_z
    top = math.ceil(zmax / step_z) * step_z
    ve = cfg.get("exaggeration", "auto")
    true_h = (top - base) * k
    if ve in (None, "auto"):
        ve = 1
        # 5.25.8 (item 44 reader points): a section placed in a box of its own (rect_mm) filled 14 mm of a 60 mm box, the profile small
        # and the Fresnel zone one line; the plot now takes the box's height, and a link's section at least MIN_LINK_PLOT_H_MM
        want = MIN_LINK_PLOT_H_MM if ray_z is not None else MIN_PLOT_H_MM
        if h_mm:
            room = float(h_mm) - (pad + title_h + sub_h + 2.0) - axis_h - pad
            want = max(want, min(MAX_PLOT_H_MM, room))
        if true_h < want and (h_mm or ray_z is not None):
            fits = [v for v in NICE_VE_FINE if true_h * v <= want + 1e-6]
            ve = fits[-1] if fits and true_h * fits[-1] >= MIN_PLOT_H_MM else next((v for v in NICE_VE_FINE if true_h * v >= MIN_PLOT_H_MM), NICE_VE_FINE[-1])
        elif true_h < MIN_PLOT_H_MM:
            ve = next((v for v in NICE_VE if true_h * v >= MIN_PLOT_H_MM), NICE_VE[-1])
    ve = float(ve)
    plot_h = min(MAX_PLOT_H_MM, true_h * ve)
    if true_h * ve > MAX_PLOT_H_MM:
        notes.append(f"section: the box is held to {MAX_PLOT_H_MM:g} mm high; a shorter cut or a wider box (w_mm) shows it at true scale")
    min_gap = (small_pt) * PT * 1.6                  # 5.5.0: height labels never overprint ("2,000 -2,000 -4,000")
    while plot_h / max(1.0, (top - base) / step_z) < min_gap and step_z < (top - base):
        step_z *= 2
        base = math.floor(zmin / step_z) * step_z
        top = math.ceil(zmax / step_z) * step_z
    kz = plot_h / (top - base)
    x0, y_top = pad + 9.0, pad + title_h + sub_h + 2.0
    y_base = y_top + plot_h
    H = y_base + axis_h + pad

    def X(dd):
        return x0 + dd * k

    def Y(zz):
        return y_base - (zz - base) * kz

    neutral = list(t.get("neutral_ramp") or [t["land"]])
    seq = list(t.get("sequential_ramp") or [t["emphasis"]])
    cat = list(t.get("categorical") or [t["emphasis"]])
    ray_c = cat[4] if len(cat) > 4 else t["emphasis"]
    ink, bg = t["label"], t.get("legend_bg") or t["background"]
    out = [sd.rect(0, 0, w_mm, H, bg, t.get("legend_frame") or t["frame"], 0.2)]
    title = str(cfg.get("title") or "Section " + "–".join(cfg.get("ends") or ["A", "A′"]))
    out.append(sd.text(pad, pad + label_pt * PT, title, label_pt, ink, weight=600))
    sun = prof.get("sun")
    scale_txt = "True scale" if ve == 1 and plot_h >= true_h - 1e-6 else f"Vertical × {ve:g}"
    sub = cfg.get("subtitle") or (scale_txt + (f" · sun {sun['altitude']:g}° above the {compass(sun['azimuth'])} horizon" if sun else ""))
    out.append(sd.text(pad, pad + title_h + (label_pt - 1) * PT, str(sub), label_pt - 1, ink))
    xs, ys = X(d), Y(np.where(ok, z, base))
    ground = "M" + " L".join(f"{sd.num(a_)} {sd.num(b_)}" for a_, b_ in zip(xs, ys)) + f" L{sd.num(xs[-1])} {sd.num(y_base)} L{sd.num(xs[0])} {sd.num(y_base)} Z"
    if sh is not None:
        shd = np.asarray(sh, float)
        in_sh = ok & (shd > z + 0.5)
        # the air in shadow: between the ground and the highest ray, where the ray is above the ground
        segs, i = [], 0
        while i < len(d):
            if in_sh[i]:
                j = i
                while j + 1 < len(d) and in_sh[j + 1]:
                    j += 1
                segs.append((i, j))
                i = j + 1
            else:
                i += 1
        for i, j in segs:
            lo, hi = max(0, i - 1), min(len(d) - 1, j + 1)
            top_line = " L".join(f"{sd.num(X(d[q]))} {sd.num(Y(min(shd[q], top)))}" for q in range(lo, hi + 1))
            bot_line = " L".join(f"{sd.num(X(d[q]))} {sd.num(Y(z[q]))}" for q in range(hi, lo - 1, -1))
            out.append(f'<path d="M{top_line} L{bot_line} Z" fill="{seq[0]}" fill-opacity="0.6" stroke="none"/>')
        out.append(f'<path d="{ground}" fill="{neutral[min(2, len(neutral) - 1)]}" stroke="none"/>')
        # the surface: sunlit edge in the page colour, shaded edge in the ramp's darkest step
        for lit, col, wid in ((True, t["background"], 0.5), (False, seq[-1], 0.5)):
            run = []
            for q in range(len(d)):
                if ok[q] and (not in_sh[q]) == lit:
                    run.append(f"{sd.num(xs[q])} {sd.num(ys[q])}")
                elif run:
                    if len(run) > 1:
                        out.append(f'<path d="M{" L".join(run)}" fill="none" stroke="{col}" stroke-width="{wid}" stroke-linejoin="round"/>')
                    run = []
            if len(run) > 1:
                out.append(f'<path d="M{" L".join(run)}" fill="none" stroke="{col}" stroke-width="{wid}" stroke-linejoin="round"/>')
        # the two longest shadows' grazing rays, from above the ridge that throws them, and the sun
        lens = sorted(segs, key=lambda s: -(d[s[1]] - d[s[0]]))[:2]
        sun_ahead = abs(((sun["azimuth"] - prof["bearing"] + 180) % 360) - 180) < 90
        for i, j in lens:
            far, near = (j, i) if sun_ahead else (i, j)
            src = min(len(d) - 1, far + 1) if sun_ahead else max(0, far - 1)
            out.append(f'<path d="M{sd.num(X(d[src]))} {sd.num(Y(min(shd[src], top)))} L{sd.num(X(d[near]))} {sd.num(Y(z[near]))}" '
                       f'stroke="{ray_c}" stroke-width="0.3" fill="none"/>')
        sx = X(D) - 9.0 if sun_ahead else X(0) + 9.0             # beside the end letter, on the sun's side
        sy = y_top + 2.0
        out.append(f'<circle cx="{sd.num(sx)}" cy="{sd.num(sy)}" r="1.4" fill="{ray_c}" stroke="none"/>')
        for a_ in range(0, 360, 45):
            r_ = math.radians(a_)
            out.append(f'<path d="M{sd.num(sx + 2.0 * math.cos(r_))} {sd.num(sy + 2.0 * math.sin(r_))} L{sd.num(sx + 2.9 * math.cos(r_))} '
                       f'{sd.num(sy + 2.9 * math.sin(r_))}" stroke="{ray_c}" stroke-width="0.25"/>')
        share = float(in_sh[ok].mean()) if ok.any() else 0.0
        notes.append(f"section: {share:.0%} of the cut lies in cast shadow at this sun")
        prof["shadow_share"] = share
    else:
        out.append(f'<path d="{ground}" fill="{neutral[min(2, len(neutral) - 1)]}" stroke="{seq[-1]}" stroke-width="0.4" stroke-linejoin="round"/>')
    if ray_z is not None:
        if f1 is not None:
            up = " L".join(f"{sd.num(X(d[q]))} {sd.num(Y(ray_z[q] + f1[q]))}" for q in range(len(d)))
            dn = " L".join(f"{sd.num(X(d[q]))} {sd.num(Y(ray_z[q] - f1[q]))}" for q in range(len(d) - 1, -1, -1))
            out.append(f'<path d="M{up} L{dn} Z" fill="{seq[0]}" fill-opacity="0.35" stroke="{seq[2] if len(seq) > 2 else ray_c}" stroke-width="0.2" '
                       f'stroke-dasharray="1.0 0.6" data-role="fresnel"/>')
        out.append(f'<path d="M{" L".join(f"{sd.num(X(d[q]))} {sd.num(Y(ray_z[q]))}" for q in range(len(d)))}" fill="none" stroke="{ray_c}" '
                   f'stroke-width="0.45" data-role="ray"/>')
        for q, hh in ((0, los["h_a_m"]), (len(d) - 1, los["h_b_m"])):
            out.append(f'<path d="M{sd.num(X(d[q]))} {sd.num(Y(z[q]))} L{sd.num(X(d[q]))} {sd.num(Y(z[q] + hh))}" stroke="{ink}" stroke-width="0.5" data-role="mast"/>')
        # 5.25.8 (item 44 reader points): the least clearance between the ray and the ground, marked where it falls, so the verdict is
        # read off the section even where the Fresnel zone is thinner than the line that draws it
        clr = np.where(ok, ray_z - z, np.inf)
        qc = int(np.argmin(clr[1:-1])) + 1 if len(d) > 2 else 0      # as the line_of_sight op reads it: the ends (the masts' feet) left out
        if np.isfinite(clr[qc]) and 0 < qc < len(d) - 1:
            xc, yg, yr = X(d[qc]), Y(z[qc]), Y(ray_z[qc])
            out.append(f'<path d="M{sd.num(xc)} {sd.num(yg)} L{sd.num(xc)} {sd.num(yr)}" stroke="{ink}" stroke-width="0.2" stroke-dasharray="0.5 0.4" data-role="least-clearance"/>')
            ctxt = f"least clearance {clr[qc]:,.0f} m at {d[qc] / 1000:.1f} km"
            half_c = tm.width_mm(ctxt, small_pt, 400) / 2 + 0.5
            out.append(sd.text(min(max(xc, x0 + half_c), X(D) - half_c), max(yr - 1.0, y_top + 2 * small_pt * PT + 1.2), ctxt, small_pt, ink, anchor="middle",
                               halo=bg, halo_w=0.6, extra=' data-role="least-clearance-label"'))
            prof["least_clearance_m"] = float(clr[qc])
            prof["least_clearance_at_m"] = float(d[qc])
        thin = f1 is not None and float(np.nanmax(f1)) * 2 * kz < 1.0
        key = "Ray" + (f" and first Fresnel zone at {float(los['freq_ghz']):g} GHz" + (f" (at most {2 * float(np.nanmax(f1)):.0f} m across, too thin to show at this scale)" if thin else "")
                       if f1 is not None else "") + f", masts {los['h_a_m']:g} m and {los['h_b_m']:g} m"
        out.append(sd.text(X(D) - 1.0, y_top + small_pt * PT + 0.6, key, small_pt, ink, anchor="end", halo=bg, halo_w=0.6, extra=' data-role="los-key"'))
        notes.append(f"section: the link's ray and {'first Fresnel zone' if f1 is not None else 'masts'} drawn over the ground (k = {los['k']:.3g})")
    # height ticks at the left, distance ticks under the ground
    zt = base
    while zt <= top + 1e-6:
        y = Y(zt)
        out.append(f'<path d="M{sd.num(x0 - 1.0)} {sd.num(y)}h1" stroke="{ink}" stroke-width="0.15"/>')
        out.append(sd.text(x0 - 1.6, y + (small_pt) * PT * 0.35, f"{zt:,.0f}", small_pt, ink, anchor="end", num_cls=True))
        zt += step_z
    out.append(sd.text(x0 - 1.6, y_top - 1.0, "m", small_pt, ink, anchor="end"))
    step_d = _nice_step(D / 1000.0, 4) * 1000.0
    dd = 0.0
    while dd <= D + 1e-6:
        x = X(dd)
        out.append(f'<path d="M{sd.num(x)} {sd.num(y_base)}v1" stroke="{ink}" stroke-width="0.15"/>')
        out.append(sd.text(x, y_base + 1.2 + (small_pt) * PT, f"{dd / 1000:g}" + (" km" if dd + step_d > D else ""), small_pt, ink, anchor="middle", num_cls=True))
        dd += step_d
    for va in (prof.get("vertex_at") or [])[1:-1]:      # 5.5.0: where the line bends, a tick on the ground's base
        out.append(f'<path d="M{sd.num(X(va))} {sd.num(y_base)}v-1.6" stroke="{ink}" stroke-width="0.25" stroke-dasharray="0.4 0.3"/>')
    if vnames:                                          # 5.22.0 (run day 8, item 24): the bends and ends named under the distance axis
        row_y = y_base + 1.2 + (small_pt) * PT + 1.0 + (label_pt - 1) * PT
        svg_v, vnotes = vertex_row(vnames, X, x0, X(D), row_y, label_pt - 1, ink, bg)
        out.append(svg_v)
        notes += vnotes
    ends = list(cfg.get("ends") or ["A", "A′"])
    out.append(sd.text(X(0), y_top - 1.0, str(ends[0]), label_pt, ink, weight=700, anchor="start"))
    out.append(sd.text(X(D), y_top - 1.0, str(ends[-1]), label_pt, ink, weight=700, anchor="end"))
    # names along the cut, and the low point
    a, b = prof["a"], prof["b"]
    verts = prof.get("verts")
    for lab in cfg.get("labels") or []:
        try:
            at, off = along_poly(verts, lab["at"]) if verts and len(verts) > 2 else along_cut(a, b, lab["at"])
        except (KeyError, TypeError, IndexError):
            continue
        if off > 1000.0 or not (0 <= at <= D):
            notes.append(f"section: '{lab.get('text')}' is {off / 1000:.1f} km off the cut or past its ends; not named")
            continue
        zz = float(np.interp(at, d[ok], z[ok]))
        x, y = X(at), Y(zz)
        out.append(f'<path d="M{sd.num(x)} {sd.num(y - 0.6)}v-3" stroke="{ink}" stroke-width="0.15"/>')
        half = tm.width_mm(str(lab.get("text", "")), label_pt - 1, 400) / 2 + 0.5
        out.append(sd.text(min(max(x, x0 + half), X(D) - half), y - 4.2, str(lab.get("text", "")), label_pt - 1, ink, anchor="middle", halo=bg, halo_w=0.6))
    if cfg.get("low_point", True) and ok.any():
        q = int(np.nanargmin(np.where(ok, z, np.inf)))
        name = cfg.get("low_name")
        txt = (f"{name} " if name else "") + f"{z[q]:,.0f} m"
        half = tm.width_mm(txt, label_pt - 1, 400) / 2 + 0.5
        lx = min(max(X(d[q]), x0 + half), X(D) - half)          # kept inside the plot, clear of the height ticks
        for lab in cfg.get("labels") or []:                     # a name at the low point (the river) has its tick there: the height stands beside it
            try:
                at_, off_ = along_poly(verts, lab["at"]) if verts and len(verts) > 2 else along_cut(a, b, lab["at"])
            except (KeyError, TypeError, IndexError):
                continue
            if off_ <= 1000.0 and abs(X(at_) - lx) < half:
                lx = beside_tick(X(at_), half, X(D))
                break
        out.append(sd.text(lx, Y(z[q]) - 1.4, txt, label_pt - 1, ink, anchor="middle", halo=bg, halo_w=0.6))
    if cfg.get("high_point", True) and ok.any():       # 5.22.0 (run day 8, item 24): the top of the cut named too, not only its low point
        q = int(np.nanargmax(np.where(ok, z, -np.inf)))
        name = cfg.get("high_name")
        txt = (f"{name} " if name else "") + f"{z[q]:,.0f} m"
        half = tm.width_mm(txt, label_pt - 1, 400) / 2 + 0.5
        end_w = max(tm.width_mm(str(e_), label_pt, 700) for e_ in ends) + 1.0      # clear of the end letters over the plot's corners
        lx = min(max(X(d[q]), x0 + half + end_w), X(D) - half - end_w)
        ly = max(Y(z[q]) - 1.0, y_top - 1.0 + (label_pt - 1) * PT * 0.2)
        named_near = [lab for lab in (cfg.get("labels") or []) if isinstance(lab, dict) and lab.get("at") is not None]
        clash = False
        for lab in named_near:                          # a name set at the summit already says where the top is
            try:
                at_, off_ = along_poly(verts, lab["at"]) if verts and len(verts) > 2 else along_cut(a, b, lab["at"])
            except (KeyError, TypeError, IndexError):
                continue
            if off_ <= 1000.0 and abs(X(at_) - lx) < half + tm.width_mm(str(lab.get("text", "")), label_pt - 1, 400) / 2:
                clash = True
        if clash:
            notes.append("section: the top height is not printed; a name set along the cut stands where it would go")
        else:
            out.append(sd.text(lx, ly, txt, label_pt - 1, ink, anchor="middle", halo=bg, halo_w=0.6, extra=' data-section="high"'))
            prof["high_m"] = float(z[q])
    notes.append(f"section: {D / 1000:.1f} km from {ends[0]} to {ends[-1]}, {zmin:,.0f} to {float(np.nanmax(z)):,.0f} m, "
                 + ("true scale" if ve == 1 else f"vertical × {ve:g}") + f", {k * 1000:.2f} mm per km")
    return "".join(out), [0.0, 0.0, round(w_mm, 3), round(H, 3)], notes


def vertex_names(cfg: dict, prof: dict) -> list[tuple[float, str]]:
    """5.22.0 (run day 8, item 24): [(distance along the cut, name)] for elements.section.vertex_names, one name per point of the line (an empty
    name leaves that point unnamed). A list of another length is matched to the nearest points: {text, at: [lon, lat]} items are set where they
    fall on the cut (within 1 km of it)."""
    names = cfg.get("vertex_names")
    if not names:
        return []
    at = list(prof.get("vertex_at") or [0.0, float(prof["length_m"])])
    out: list[tuple[float, str]] = []
    if all(isinstance(n, dict) for n in names):
        verts = prof.get("verts")
        for n in names:
            try:
                d_, off = along_poly(verts, n["at"]) if verts and len(verts) > 2 else along_cut(prof["a"], prof["b"], n["at"])
            except (KeyError, TypeError, IndexError):
                continue
            if off <= 1000.0 and -1.0 <= d_ <= float(prof["length_m"]) + 1.0:
                out.append((max(0.0, min(float(prof["length_m"]), d_)), str(n.get("text") or "")))
    elif len(names) == len(at):
        out = [(float(d_), str(n)) for d_, n in zip(at, names) if n not in (None, "")]
    else:
        prof.setdefault("notes", []).append(f"section: vertex_names has {len(names)} names for a line of {len(at)} points; give one per point "
                                            "(an empty string leaves one unnamed) or {text, at: [lon, lat]} items")
        return []
    return sorted([o for o in out if o[1]], key=lambda o: o[0])


def vertex_row(names: list[tuple[float, str]], X, x_min: float, x_max: float, y: float, size_pt: float, ink: str, bg: str) -> tuple[str, list[str]]:
    """5.22.0: the route's names in one row under the distance axis, each centred under its point (the first set from the plot's left edge,
    the last to its right edge), a name that would touch the one before it left out and said."""
    out, notes, right = [], [], -1e9
    for k, (d_, txt) in enumerate(names):
        w = tm.width_mm(txt, size_pt, 500)
        x = X(d_)
        x0_ = min(max(x - w / 2, x_min - 2.0), x_max - w)
        if k == 0 and d_ <= 1e-6:
            x0_ = x - 0.5 if x - 0.5 + w <= x_max else x_max - w
        if k == len(names) - 1 and abs(X(d_) - x_max) < 1e-6:
            x0_ = x_max - w
        if x0_ < right + 1.2:
            notes.append(f"section: the point name '{txt}' is not printed under its tick; it would touch the name before it")
            continue
        out.append(f'<path d="M{sd.num(x)} {sd.num(y - size_pt * PT - 1.4)}v0.9" stroke="{ink}" stroke-width="0.2"/>')
        out.append(sd.text(x0_, y, txt, size_pt, ink, weight=500, anchor="start", halo=bg, halo_w=0.5, extra=' data-section="vertex"'))
        right = x0_ + w
    return "".join(out), notes


def cut_vertices(cfg: dict, plan) -> list[tuple]:
    """5.5.0: the cut as lon/lat vertices: the whole line of a line layer (its parts joined in order), or the points given."""
    line = cfg.get("line")
    if isinstance(line, dict) and line.get("layer"):
        lyr = next((l for l in plan.layers if l.id == line["layer"]), None)
        if lyr is None or lyr.kind != "line" or not len(lyr.gdf):
            raise SectionError(f"elements.section.line.layer '{line['layer']}' is not a line layer of this map")
        import shapely
        gs = [g for g in gk.measure(lyr.gdf, WGS84).geometry if g is not None and not g.is_empty]
        if line.get("straight"):                        # the 1.20 cut: the first line's two ends only
            g = gs[0]
            g = max(g.geoms, key=lambda q: q.length) if g.geom_type == "MultiLineString" else g
            c = list(g.coords)
            return [(c[0][0], c[0][1]), (c[-1][0], c[-1][1])]
        merged = shapely.line_merge(shapely.union_all(gs)) if len(gs) > 1 or gs[0].geom_type == "MultiLineString" else gs[0]
        g = max(merged.geoms, key=lambda q: q.length) if merged.geom_type == "MultiLineString" else merged
        return [(float(x), float(y)) for x, y, *_ in g.coords]
    try:
        pts = [(float(p[0]), float(p[1])) for p in line]
    except (TypeError, ValueError, IndexError):
        raise SectionError("elements.section.line is two or more lon/lat points [[lon, lat], ...] or {layer: <a line layer>}") from None
    if len(pts) < 2:
        raise SectionError("elements.section.line needs at least two points")
    return pts


def endpoints(cfg: dict, plan) -> tuple[tuple, tuple]:
    v = cut_vertices(cfg, plan)
    return v[0], v[-1]


def los_of(plan, cfg: dict) -> dict | None:
    """5.25.2 (run 15, i044.14): a cut along a link the line_of_sight op made carries the link's ray: {h_a_m, h_b_m, freq_ghz, k}, from
    elements.section.los (a block, or false) or else from the link's own fields. A cold read of a hop map said the section showed the ground
    but neither the ray nor the Fresnel zone the title claimed clear."""
    v = cfg.get("los", "auto")
    if v is False or v == "off":
        return None
    if isinstance(v, dict):
        return {"h_a_m": float(v.get("h_a_m", 30)), "h_b_m": float(v.get("h_b_m", 30)), "freq_ghz": v.get("freq_ghz"), "k": float(v.get("k", 4 / 3))}
    line = cfg.get("line")
    if not (isinstance(line, dict) and line.get("layer")):
        return None
    lyr = next((l for l in plan.layers if l.id == line["layer"]), None)
    if lyr is None or lyr.gdf is None or len(lyr.gdf) != 1 or not {"h_a_m", "h_b_m"} <= set(lyr.gdf.columns):
        return None
    r = lyr.gdf.iloc[0]
    try:
        f = r.get("freq_ghz")
        f = float(f) if f is not None and f == f else None
        kf = r.get("k_factor")
        kf = float(kf) if kf is not None and kf == kf else 4 / 3
        return {"h_a_m": float(r["h_a_m"]), "h_b_m": float(r["h_b_m"]), "freq_ghz": f, "k": kf}
    except (TypeError, ValueError):
        return None


def for_map(plan, cfg: dict, map_w_mm: float | None = None) -> dict:
    """Everything the render needs from elements.section: {figure: a place_figures item, line: (a, b), ends, notes}. The DEM is the section's
    own (cfg.dem, beside the MapSpec) or the hillshade's; the sun the hillshade's one sun (sun: auto), the one given, or none."""
    verts = cut_vertices(cfg, plan)
    a, b = verts[0], verts[-1]
    dem = cfg.get("dem")
    relief = next((x for x in (plan.basemap or []) if x.get("kind") == "hillshade"), None)
    if dem:
        p = Path(dem)
        dem = str(p if p.is_absolute() else plan.spec_path.parent / p)
    elif relief is not None:
        dem = relief.get("dem_path")
    if not dem or not Path(dem).is_file():
        raise SectionError("elements.section needs a DEM: give elements.section.dem, or draw a role: hillshade layer")
    s = cfg.get("sun", "auto")
    sun = None
    if isinstance(s, dict):
        sun = {"azimuth": float(s.get("azimuth", 315)), "altitude": float(s.get("altitude", 45))}
    elif s == "auto" and relief is not None and relief.get("sun") and not relief["sun"].get("multidirectional"):
        sun = {"azimuth": relief["sun"]["azimuth"], "altitude": relief["sun"]["altitude"]}
    prof = compute(dem, a, b, sun, verts=verts)
    prof["a"], prof["b"], prof["verts"] = a, b, verts
    prof["los"] = los_of(plan, cfg)
    # 5.24.2 (run 11, item 31.14): the box was 120 mm whatever the page, small and flat on a portrait letter map; with no w_mm it takes most
    # of the map's width (map_w_mm, given by the render)
    w_def = 120.0 if not map_w_mm else max(120.0, min(0.86 * float(map_w_mm), 220.0))
    rect = cfg.get("rect_mm") if isinstance(cfg.get("rect_mm"), (list, tuple)) and len(cfg.get("rect_mm")) == 4 else None
    # 5.25.8 (item 44 reader points): a box placed by rect_mm is drawn at that box's width and fills its height
    w_use = float(cfg.get("w_mm") or (rect[2] if rect else w_def))
    inner, box, notes = svg(prof, cfg, plan.tokens, w_use, h_mm=(float(rect[3]) if rect else None))
    ends = list(cfg.get("ends") or ["A", "A′"])
    item = {"_svg": inner, "_box": box, "title": str(cfg.get("title") or "Section"), "position": cfg.get("position", "lower-left"),
            "w_mm": box[2], "h_mm": box[3]}
    if cfg.get("rect_mm"):
        item["rect_mm"] = cfg["rect_mm"]               # from the map frame's top-left corner (from: page measures it from the page)
        if cfg.get("from"):
            item["from"] = cfg["from"]
    else:
        item["_keep_off"] = True                         # 5.22.0 (run day 8, item 24): placed where it covers neither the cut nor its ends
    return {"figure": item, "line": verts, "ends": ends, "notes": prof["notes"] + notes, "profile": prof}


def at_width(plan, cfg: dict, sc: dict, k: float) -> dict:
    """The section's figure drawn again `k` times as wide, its words at their own size."""
    inner, box, _notes = svg(sc["profile"], cfg, plan.tokens, k * float(sc["figure"]["w_mm"]))
    return {**sc["figure"], "_svg": inner, "_box": box, "w_mm": box[2], "h_mm": box[3]}


def map_line(plan, frame, verts, ends, t: dict, label_pt: float, to_sheet) -> str:
    """The cut on the map: a dashed line in the section's ray colour and its end letters, haloed like the map's labels. 5.5.0: along
    the same line the profile follows (every leg on its geodesic), not a straight cut between the ends."""
    import geopandas as gpd
    import shapely
    cat = list(t.get("categorical") or [t["emphasis"]])
    col = cat[4] if len(cat) > 4 else t["emphasis"]
    from pyproj import Geod
    total = sum(Geod(ellps="WGS84").inv(a_[0], a_[1], b_[0], b_[1])[2] for a_, b_ in zip(list(verts)[:-1], list(verts)[1:]))
    pts, _d, _D, _at = poly_points(list(verts), max(1.0, total / 599))
    g = gk.project(gpd.GeoDataFrame(geometry=[shapely.LineString([tuple(p) for p in pts])], crs=WGS84), plan.crs)
    geoms, keep = to_sheet(g, frame, False)
    if not len(geoms) or not keep[0] or geoms[0] is None or geoms[0].is_empty:
        return ""
    ln = geoms[0]
    ln = max(ln.geoms, key=lambda q: q.length) if ln.geom_type == "MultiLineString" else ln
    LAST_SHEET["line"] = ln                               # 5.22.0 (run day 8, item 24): the box keeps off the cut and its ends
    c = list(ln.coords)
    out = [f'<g class="gm-section-line"><path d="M{" L".join(f"{sd.num(x)} {sd.num(y)}" for x, y in c)}" fill="none" stroke="{col}" '
           f'stroke-width="0.4" stroke-dasharray="1.6 0.9" stroke-linecap="round"/>']
    (x0_, y0_), (x1_, y1_) = c[0], c[-1]
    dx, dy = x1_ - x0_, y1_ - y0_
    L = math.hypot(dx, dy) or 1.0
    ux, uy = dx / L, dy / L
    # 5.24.2 (run 11, item 31.14): the letters sat 2.2 mm past the ends and a town's name was set over them ('ASarria'); they stand a
    # little farther out, and their boxes go to the names as obstacles (LAST_SHEET["end_boxes"])
    boxes = []
    for (x, y), lab, s in (((x0_, y0_), ends[0], -1), ((x1_, y1_), ends[-1], 1)):
        tx, ty = x + s * ux * 3.0, y + s * uy * 3.0
        out.append(sd.text(tx, ty + label_pt * PT * 0.35, str(lab), label_pt, t["label"], weight=700, anchor="middle",
                           halo=t["background"], halo_w=0.5))
        hw, hh = max(1.0, len(str(lab)) * label_pt * PT * 0.36) + 0.6, label_pt * PT * 0.6 + 0.6
        boxes.append((tx - hw, ty - hh, tx + hw, ty + hh))
    LAST_SHEET["end_boxes"] = boxes
    out.append("</g>")
    return "".join(out)
