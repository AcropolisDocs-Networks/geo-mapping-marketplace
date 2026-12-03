#!/usr/bin/env python3
"""rose_chart: an orientation rose (polar histogram of compass bearings) in the brand (5.20.0, run a test map, item 8).

    rose_chart.py --stats OUT.stats.json --out DIR [--title T] [--formats svg,pdf,png] [--brand SLUG]
    geo_analyze.py orientation --in streets.gpkg --out streets_bearing.gpkg      writes streets_bearing.rose.svg beside the file

a test map's street orientation map (Gilbert against Boston) drew its two roses by hand: the plugin had no rose. The orientation op
(geo_ops.op_orientation) gives each rose's sectors (length-weighted, each street counted both ways), the share of length on the compass grid and
the orientation order; this draws one rose per class, side by side, on one square figure:

  * the sectors as wedges from the centre, their radius by the square root of the share (so a wedge's area reads as its share), north up
  * the compass ring and N, E, S, W; the four grid axes marked
  * under each rose: its name, the share on the grid (against the share at random) and the orientation order (0 none, 1 a perfect grid)
  * the source line, the brand's logo and the date stamp; every colour a brand token, every word Inter
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "lints"))
import gmap_common as gc  # noqa: E402
import geo_locale as gl  # noqa: E402
import svg_draw as sd  # noqa: E402
import textmeasure as tm  # noqa: E402

PT = sd.PT
W_MM, H_MM = 160.0, 120.0
FS = {"title": 14, "label": 8, "axis": 7, "note": 6}


class ChartError(ValueError):
    pass


def _wedge(cx: float, cy: float, r: float, a0: float, a1: float) -> str:
    """A sector from the centre between compass bearings a0 and a1 (degrees clockwise from north)."""
    def pt(a):
        t = math.radians(a)
        return cx + r * math.sin(t), cy - r * math.cos(t)
    x0, y0 = pt(a0)
    x1, y1 = pt(a1)
    large = 1 if (a1 - a0) % 360 > 180 else 0
    return f"M{sd.num(cx)},{sd.num(cy)}L{sd.num(x0)},{sd.num(y0)}A{sd.num(r)},{sd.num(r)} 0 {large} 1 {sd.num(x1)},{sd.num(y1)}Z"


def rose(cx: float, cy: float, R: float, st: dict, t: dict, color: str) -> list[str]:
    """One rose's markup: rings, axes, wedges, compass letters."""
    out = []
    bins = st.get("bins") or []
    n = len(bins)
    if not n:
        return out
    top = max(bins) or 1.0
    for f in (0.5, 1.0):
        out.append(f'<circle cx="{sd.num(cx)}" cy="{sd.num(cy)}" r="{sd.num(R * f)}" fill="none" stroke="{t["frame"]}" stroke-width="0.2"/>')
    for a in (0, 90):
        t_ = math.radians(a)
        out.append(f'<path d="M{sd.num(cx - R * math.sin(t_))},{sd.num(cy + R * math.cos(t_))}L{sd.num(cx + R * math.sin(t_))},{sd.num(cy - R * math.cos(t_))}" '
                   f'stroke="{t["frame"]}" stroke-width="0.2" stroke-dasharray="0.8 0.8" data-role="grid-axis"/>')
    w = 360.0 / n
    paths = []
    for i, s in enumerate(bins):
        if s <= 0:
            continue
        r = R * math.sqrt(s / top)
        paths.append(_wedge(cx, cy, r, i * w - w / 2.0, i * w + w / 2.0))
    if paths:
        out.append(f'<path d="{"".join(paths)}" fill="{color}" fill-opacity="0.85" stroke="{t["background"]}" stroke-width="0.15" data-role="rose"/>')
    for lab, a in (("N", 0), ("E", 90), ("S", 180), ("W", 270)):
        t_ = math.radians(a)
        x, y = cx + (R + 3.2) * math.sin(t_), cy - (R + 3.2) * math.cos(t_) + FS["axis"] * PT * 0.35
        out.append(sd.text(x, y, lab, FS["axis"], t["label"], weight=600, anchor="middle"))
    return out


def draw(stats: dict, *, title: str | None = None, tolerance: float = 5.0, brand: str | None = None, credit: str | None = None) -> dict:
    """The figure as an SVG master: one rose per class of the orientation op's stats ({class: {bins, grid_share, random_share, order, ...}}).
    -> {svg, title, alt, brand, size_mm, findings}."""
    import brandlib as bl
    import map_render as mr
    if not isinstance(stats, dict) or not stats:
        raise ChartError("no orientation stats to draw (geo_analyze.py orientation writes them)")
    if "bins" in stats:                                   # one rose given bare
        stats = {"all": stats}
    items = [(str(k), v) for k, v in stats.items() if isinstance(v, dict) and v.get("bins")][:4]
    if not items:
        raise ChartError("the orientation stats hold no sectors")
    manifest = gc.build_manifest()
    slug = bl.resolve(manifest, None, brand)["brand"]
    pack = bl.load_pack(slug)
    t = pack["tokens"]["modes"]["print"]
    cats = t.get("categorical") or [t.get("emphasis") or t["label"]]
    m = 10.0
    title = title or ("Street orientation" if len(items) == 1 else "Street orientation: " + " and ".join(k for k, _ in items))
    out = [sd.rect(0, 0, W_MM, H_MM, t["background"])]
    y = m + FS["title"] * PT * 0.9
    for ln in tm.wrap(title, W_MM - 2 * m, FS["title"], 700)[:2]:
        out.append(sd.text(m, y, ln, FS["title"], t["label"], weight=700, extra=' id="gm-title-text"'))
        y += FS["title"] * PT * 1.2
    k = len(items)
    cell = (W_MM - 2 * m) / k
    R = min(cell / 2.0 - 7.0, (H_MM - y - 34.0) / 2.0)
    cy = y + 4.0 + R
    for i, (name, st) in enumerate(items):
        cx = m + cell * (i + 0.5)
        out += rose(cx, cy, R, st, t, cats[i % len(cats)] if k > 1 else cats[0])
        ly = cy + R + 8.0
        if name != "all":
            out.append(sd.text(cx, ly, name, FS["label"], t["label"], weight=700, anchor="middle"))
            ly += FS["label"] * PT * 1.35
        line = f"{st.get('grid_share', 0):.0%} on the grid (random {st.get('random_share', 0):.0%})"
        out.append(sd.text(cx, ly, line, FS["label"], t["label"], anchor="middle", num_cls=True, extra=' data-role="verdict"'))
        if st.get("order") is not None:
            ly += FS["label"] * PT * 1.35
            out.append(sd.text(cx, ly, f"Orientation order {st['order']:.2f}", FS["label"], t["label"], anchor="middle", num_cls=True))
    note = (credit + " " if credit else "") + (f"Length-weighted compass bearings, each line counted both ways; on the grid: within {tolerance:g} degrees of "
                                                "north-south or east-west. Order: 0 no order, 1 a perfect grid (Boeing 2019).")
    plan_like = SimpleNamespace(manifest=manifest, brand=slug, brand_name=bl.brand_name(slug), pack=pack, crs="EPSG:4326", tpl_name="rose",
                                spec={"id": "orientation-rose", "message": title})
    logo_h = 7.0
    logo, lw_ = mr.logo_markup(plan_like, t["background"], 0, 0, logo_h)
    fy = H_MM - m - 8.0
    yy = fy
    for wl in tm.wrap(note, W_MM - 2 * m - lw_ - 6, FS["note"], 400)[:3]:
        out.append(sd.text(m, yy, wl, FS["note"], t["label"], extra=' data-role="credit"'))
        yy += tm.line_height_mm(FS["note"])
    if logo:
        out.append(mr.logo_markup(plan_like, t["background"], W_MM - m - lw_, fy - 3.0, logo_h)[0])
    out.append(sd.text(W_MM - m, H_MM - m + 4.0, f"Chart produced {gl.plan_date_text(plan_like, mr.today())}", FS["note"], t["label"], anchor="end", num_cls=True))
    alt = f"{title}: " + "; ".join(f"{name if name != 'all' else 'the layer'} has {st.get('grid_share', 0):.0%} of its length within {tolerance:g} degrees "
                                    f"of the compass grid" for name, st in items) + "."
    svg = mr.assemble(plan_like, W_MM, H_MM, "".join(out), None, None, title, alt, False)
    return {"svg": svg, "title": title, "alt": alt, "brand": slug, "size_mm": (W_MM, H_MM), "findings": lint_chart(svg, slug, manifest)}


def lint_chart(svg: str, slug: str, manifest: dict) -> list[dict]:
    import brand_lint
    import output_lint
    return (brand_lint.check_palette(svg, slug) + brand_lint.check_fonts(svg) + brand_lint.check_stamps(svg, slug, manifest)
            + brand_lint.check_hidden_accreditation(svg, slug, manifest) + output_lint.check_svg(svg))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--stats", required=True, help="the .stats.json geo_analyze.py orientation wrote")
    ap.add_argument("--out", required=True)
    ap.add_argument("--title")
    ap.add_argument("--formats", default="svg")
    ap.add_argument("--brand")
    a = ap.parse_args(argv)
    try:
        doc = json.loads(Path(a.stats).read_text(encoding="utf-8"))
        ch = draw(doc.get("stats") or doc, title=a.title, brand=a.brand)
    except (ChartError, OSError, ValueError) as ex:
        print(f"rose_chart: {ex}", file=sys.stderr)
        return gc.EXIT_USAGE
    import profile_chart as pc
    files = pc.write(ch, a.out, Path(a.stats).name.split(".")[0] + "_rose", [f.strip() for f in a.formats.split(",") if f.strip()])
    print(json.dumps({"ok": not any(f["severity"] == "BLOCK" for f in ch["findings"]), "files": files, "findings": ch["findings"]}, indent=2))
    return gc.EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
