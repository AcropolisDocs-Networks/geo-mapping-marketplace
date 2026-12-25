#!/usr/bin/env python3
"""compose_ask: what the ask's own words, and the files handed over with it, say about the layers compose draws.

Kept apart from gmap.py, as compose_rules is. Each rule reads the job record (job.json) and answers one question:

- `handed_file`: whether the person already gave the file a source would be fetched for.
- `entry_measure`: which of a table's measures the ask names (`measures:` in a library entry).
- `asked_category` / `named_number`: which column of a file the ask, the title or the message is about.
- `state_only`: a state's map keeps that state's areas.
- `crowded_points`: more points than a sheet can show become circles sized by their count.
- `only_layer_leads`: the map's one layer is its subject.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

import compose_rules

UNIT_ENDS = {"m": "m", "km": "km", "ft": "ft", "mi": "mi", "km2": "km²", "ha": "ha", "pct": "%", "percent": "%", "mbps": "Mbps", "min": "min", "c": "°C", "mm": "mm"}
FILE_WORDS = frozenset({"data", "file", "table", "layer", "public", "world", "national", "state", "states", "county", "counties", "city", "year", "statistic",
                        "boundary", "infrastructure", "service", "final", "location", "locations", "sites", "points", "estimates", "2020", "2021",
                        "2022", "2023", "2024", "2025", "2026", "with", "from", "households", "population", "summary", "basemap", "context", "terrain"})
CROWDED = 5000       # points on a printed sheet: about 12 on each cm2 of a letter page's map, where MAP-CART-011 says they overplot


def road():
    """The road itself (gmap.py): its log and its readers of the job, whether it runs as the script or was imported."""
    main = sys.modules.get("__main__")
    if hasattr(main, "_job_state") and hasattr(main, "log"):
        return main
    import gmap
    return gmap


def named_number(job: dict, layers: list[dict], spec_dir: Path) -> None:
    """The map's one polygon layer is drawn by the number the title or the message is about: a file of buildings with height_m on a map called
    Building Heights came out in one plain colour. Only when one number column alone has its word there."""
    data_ = [x for x in layers if x.get("role") not in ("context", "hillshade", "contour", "raster") and x.get("draw") is not False]
    br = job.get("brief") or {}
    said = set(_said([br.get(k) for k in ("title", "subtitle", "message")]).split())
    said |= {w[:-1] for w in said if w.endswith("s")}
    if len(data_) != 1 or data_[0].get("role") != "polygons" or data_[0].get("value_field") or data_[0].get("join") or data_[0].get("classification"):
        return
    ly = data_[0]
    src = ly.get("source") or {}
    if src.get("type") != "file" or not src.get("path"):
        return
    p = Path(src["path"])
    try:
        import geo_io
        g = geo_io.read(p if p.is_absolute() else spec_dir / p, layer=src.get("layer")).gdf
    except Exception:  # noqa: BLE001 - a file compose cannot read here is left as it is
        return
    hits = []
    for c in g.columns:
        if c == g.geometry.name or g[c].dtype.kind not in "iuf" or g[c].nunique() < 5:
            continue
        words = str(c).lower().split("_")
        unit = UNIT_ENDS.get(words[-1]) if len(words) > 1 else None
        words = words[:-1] if unit else words
        if words and all(w in said for w in words):
            hits.append((c, " ".join(words).capitalize(), unit))
    if len(hits) == 1:
        c, title, unit = hits[0]
        ly.update(role="choropleth", value_field=c, classification={"method": "auto"}, why=f"compose: the title or the message is about {title.lower()}, the file's {c}")
        ly.setdefault("legend", {}).setdefault("title", title + (f" ({unit})" if unit else ""))
        road().log(job, "compose", f"layer {ly['id']}: drawn by {c}, the number the title or the message is about")


def _said(parts) -> str:
    """The words of several texts, lower case, each text padded with spaces, so ' no internet ' is looked for as whole words."""
    return " ".join(f" {' '.join(re.findall(r'[a-z0-9]+', str(s).lower()))} " for s in parts if s)


def handed_file(job: dict, entry_id: str | None) -> str | None:
    """The path of a file the person handed over with the brief that is this library source's own data: a word of the file's name (b28002, bead)
    is one of the entry's own (its id, its product). None when no name says so."""
    e = road()._entry(entry_id) if entry_id else None
    if not e:
        return None
    src = e.get("source") or {}
    names = set(re.findall(r"[a-z0-9]{4,}", " ".join(str(x) for x in (e.get("id"), e.get("title"), src.get("product"))).lower())) - FILE_WORDS
    return next((str(f["path"]) for f in job.get("files") or [] if f.get("path")
                 and names & set(re.findall(r"[a-z0-9]{4,}", Path(str(f["path"])).stem.lower().replace("_", " ")))), None)


def asked_category(job: dict, layers: list[dict], spec_dir: Path) -> None:
    """A point or area file whose coded column the ask names in plain words is drawn by it, with the codes read out. `categories:` in a library
    entry says which column answers which words and what each code means (BEAD's served_lvl: 0 unserved, 1 underserved, 2 served). The
    file is the entry's own when it was recorded so, or when a source the job looked at has that column."""
    from map_plan import _catkey as catkey
    text = _said([(job.get("brief") or {}).get(k) for k in ("title", "subtitle", "message")]
                 + [a.get("words") if isinstance(a, dict) else a for a in job.get("asks") or []]
                 + [n.get("asked_as") for n in job.get("needs") or []])
    seen = [c.get("id") for n in job.get("needs") or [] for c in ([{"id": n.get("chosen")}] if n.get("chosen") else []) + list(n.get("candidates") or [])]
    for ly in layers:
        src = ly.get("source") or {}
        if ly.get("classification") or ly.get("value_field") or ly.get("role") not in ("points", "polygons") or src.get("type") != "file" or not src.get("path"):
            continue
        pv = ly.get("provenance") or {}
        ids = dict.fromkeys(x for x in [pv.get("library_entry"), *(pv.get("derived_from") or []), *seen] if x)
        cats = [c for i in ids for c in (road()._entry(i) or {}).get("categories") or [] if any(f" {w} " in text for w in c.get("words") or [])]
        if not cats:
            continue
        p = Path(src["path"])
        cols = file_values(p if p.is_absolute() else spec_dir / p, src.get("layer"), [c["field"] for c in cats])
        for c in cats:
            held = cols.get(c["field"])
            if not held:
                continue
            names = {catkey(k): str(v) for k, v in (c.get("labels") or {}).items()}
            order = [v for k in names for v in held if catkey(v) == k] + [v for v in held if catkey(v) not in names]
            ly.update(value_field=c["field"], why=f"compose: the ask names it, and {c['field']} holds it",
                      classification={"method": "categorical", "order": order, "labels": {v: names.get(catkey(v), str(v)) for v in order}})
            ly.setdefault("legend", {}).setdefault("title", str(c.get("title") or c["field"]))
            road().log(job, "compose", f"layer {ly['id']}: drawn by {c['field']} ({', '.join(names.get(catkey(v), str(v)) for v in order)}), as the ask says")
            break


def only_layer_leads(job: dict, layers: list[dict]) -> None:
    """areas in categories are drawn at 40 percent so that what they sit among shows through. When they are the
    map's one layer nothing else is the subject: the regions of Denmark came out pale and two of their keys alike. The one layer leads."""
    drawn = [ly for ly in layers if (ly.get("source") or {}).get("type") and ly.get("emphasis") != "background"]
    if len(drawn) != 1:
        return
    ly = drawn[0]
    if ly.get("role") != "polygons" or (ly.get("classification") or {}).get("method") != "categorical" or ly.get("emphasis") \
            or "opacity" in (ly.get("symbol") or {}):
        return
    ly["emphasis"] = "primary"
    road().log(job, "compose", f"layer {ly['id']}: the map's one layer, so its colours are drawn at full strength")


def file_values(p: Path, layer, columns: list[str], most: int = 12) -> dict:
    """{column: its values as the file writes them, sorted} for the columns the file holds with at most `most` values."""
    try:
        import geo_io
        import pandas as pd
        g = pd.read_parquet(p) if p.suffix.lower() in (".parquet", ".geoparquet") else geo_io.read(p, layer=layer).gdf
    except Exception:  # noqa: BLE001 - a file compose cannot read here is left as it is
        return {}
    out = {}
    for c in columns:
        if c in g.columns:
            vals = sorted({str(v) for v in g[c].dropna().tolist()})
            if 0 < len(vals) <= most:
                out[c] = vals
    return out


def _rows(d: dict) -> int:
    """How many features a data item's file holds, read from its header; 0 when it does not say."""
    if d.get("features"):
        return int(d["features"])
    try:
        if Path(d["path"]).suffix.lower() in (".parquet", ".geoparquet"):
            import pyarrow.parquet as pq
            return int(pq.read_metadata(d["path"]).num_rows)
        import pyogrio
        return int(pyogrio.read_info(d["path"], layer=d.get("layer")).get("features") or 0)
    except Exception:  # noqa: BLE001 - a file that does not say how many is not called crowded
        return 0


def crowded_points(job: dict, layers: list[dict], spec_dir: Path) -> None:
    """More points than a sheet can show, over a shaded map, are circles sized by how many stand there: 68,390 dots hid the counties' shading
    and compose said nothing. A layer drawn by a field keeps it, a web page keeps its points (it groups them itself), and
    points on their own stay as asked."""
    if (job.get("brief") or {}).get("kind") == "web" or not any(x.get("role") == "choropleth" for x in layers):
        return
    many = {compose_rules.norm(d["path"]): _rows(d) for d in job.get("data") or [] if d.get("path") and d.get("kind") == "point"}
    for ly in layers:
        n = many.get(compose_rules.norm(spec_dir / str((ly.get("source") or {}).get("path") or "")), 0)
        if ly.get("role") != "points" or ly.get("value_field") or ly.get("ops") or n <= CROWDED:
            continue
        ly.update(role="proportional", value_field="count", ops=[{"op": "hexbin", "as": "points"}],
                  why=f"compose: {n:,} points hide the shading under them, so a circle stands for the ones near it")
        road().log(job, "compose", f"layer {ly['id']}: {n:,} points drawn as circles sized by how many stand there (hexbin, as: points)")


def state_only(job: dict, layers: list[dict]) -> None:
    """A US boundary layer of a state's map keeps that state's areas, whatever the intent and the output: only the choropleth's join did it, so
    the counties of an explore page came with no condition, all 3,144 of them."""
    st = road()._job_state(job)
    if not st:
        return
    import census_query as cq
    for ly in layers:
        src = ly.get("source") or {}
        lv = road()._boundary_level(ly) if src.get("type") == "ref" else None
        if lv in ("county", "tract", "block group", "county subdivision", "place", "puma") and not src.get("where"):
            src["where"] = f"{'STATEFP20' if lv == 'puma' else 'STATEFP'} = '{cq.fips(st)}'"


def entry_measure(job: dict, e: dict) -> dict | None:
    """The measure a statistic's layer draws: the one of the entry's `measures:` whose words the ask uses (the need as it was asked, the title,
    the message), else the entry's `measure:`. Households with no internet and households without a broadband subscription are two numbers of
    one table; the default stood in for the one asked for and nothing said so."""
    base = e.get("measure") if isinstance(e.get("measure"), dict) else None
    n = next((x for x in job.get("needs") or [] if x.get("chosen") == e.get("id")), None) or {}
    br = job.get("brief") or {}
    said = [n.get("asked_as"), *(n.get("also_asked_as") or []), br.get("title"), br.get("subtitle"), br.get("message"),
            *(a.get("words") if isinstance(a, dict) else a for a in job.get("asks") or [])]
    text = _said(said)
    for m in e.get("measures") or []:
        hit = next((w for w in m.get("words") or [] if f" {w} " in text), None)
        if hit:
            road().log(job, "compose", f"{e['id']}: the ask says '{hit}', so the layer draws {m['label']}, not the entry's default"
                                + (f" ({base['label']})" if base else ""))
            return {k: v for k, v in m.items() if k != "words"}
    return base


def labels_hint(layer: str, val) -> str:
    """How a layer is labelled, for a person who typed a label key on the layer: a command that runs as it is printed."""
    col = str((val.get("field") or val.get("text") or "NAME") if isinstance(val, dict) else val).strip()
    return f"; a layer's names are the labels block: gmap.py set 'labels=[{{\"layer\": \"{layer}\", \"field\": \"{col}\"}}]'"
