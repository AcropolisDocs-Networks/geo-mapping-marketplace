#!/usr/bin/env python3
"""compose_ask: what the ask's own words, and the files handed over with it, say about the layers compose draws.

Kept apart from gmap.py, as compose_rules is. Each rule reads the job record (job.json) and answers one question:

- `handed_file`: whether the person already gave the file a source would be fetched for.
- `asked_category` / `named_number`: which column of a file the ask, the title or the message is about.
- `state_only`: a state's map keeps that state's areas.
- `one_level`: a source of every level of areas is drawn at one level.
- `kinds_apart`: a file of streets, tracks and buildings is one layer a kind.
- `crowded_points`: more points than a sheet can show become circles sized by their count.
- `print_settings`: the resolution, bleed, crop marks and PDF/A the ask names.
- `part_said`: a source that holds only a part of what its layer is called says so in the key.
- `only_layer_leads`: the map's one layer is its subject.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

import classify
import compose_rules
import geom as gk
import limits

UNIT_ENDS = {"m": "m", "km": "km", "ft": "ft", "mi": "mi", "km2": "km²", "ha": "ha", "pct": "%", "percent": "%", "mbps": "Mbps", "min": "min", "c": "°C", "mm": "mm"}
FILE_WORDS = frozenset({"data", "file", "table", "layer", "public", "world", "national", "state", "states", "county", "counties", "city", "year", "statistic",
                        "boundary", "infrastructure", "service", "final", "location", "locations", "sites", "points", "estimates", "2020", "2021",
                        "2022", "2023", "2024", "2025", "2026", "with", "from", "households", "population", "summary", "basemap", "context", "terrain"})
CROWDED = 5000       # points on a printed sheet: about 12 on each cm2 of a letter page's map, where MAP-CART-011 says they overplot


def road():
    """The road itself (gmap.py): its log and its readers of the job, whether it runs as the script or was imported."""
    main = sys.modules.get("__main__")
    if hasattr(main, "compose_spec") and hasattr(main, "log"):
        return main
    import gmap
    return gmap


NOT_A_MEASURE = re.compile(r"^(fid|ogc_fid|objectid|gid|id|index|geoid|code|zip|zipcode|postcode|year|month|day|hour|lon|lat|longitude|latitude|x|y|n|rank|"
                           r"shape_?(area|leng(th)?)|(shape__)?(area|length)|aland|awater)$|(_id|_code|fips)$", re.I)


def _numbers(g) -> list[str]:
    """The columns of a file that measure something: numbers that vary, not ids, codes, dates or places."""
    return [c for c in g.columns if c != g.geometry.name and g[c].dtype.kind in "iuf" and g[c].nunique() >= 3 and not NOT_A_MEASURE.search(str(c))]


PER_CENT = frozenset("share pct percent percentage".split())


def column_title(col) -> str:
    """A column's name as the key's title: its words, the unit its name ends in, and a number apart from the unit written against it ("share_1km" was
    'Share 1km' over the classes)."""
    words = [w for w in str(col).replace("-", "_").split("_") if w]
    unit = UNIT_ENDS.get(words[-1].lower()) if len(words) > 1 else None
    if unit is None and PER_CENT & {w.lower() for w in words}:
        unit = "%"
    kept = words[:-1] if unit and words[-1].lower() in UNIT_ENDS else words
    title = " ".join(re.sub(r"^(\d+)(km|m|mi|ft|min|h|kw|mw|gb|mb)$", r"\1 \2", w, flags=re.IGNORECASE) for w in kept)
    return title[:1].upper() + title[1:] + (f" ({unit})" if unit else "")


def no_value_said(job: dict, layers: list[dict]) -> None:
    """The areas that were left with nothing to colour them by, said once compose has looked for a number itself."""
    for ly in layers:
        if ly.pop("_no_value", None) and not ly.get("value_field"):
            road().log(job, "compose", f"layer {ly['id']}: no value to classify, drawn as {ly['role']} (not a choropleth)")


def _drawn_by(job: dict, ly: dict, col: str, why: str) -> None:
    ly.update(role="choropleth", value_field=col, classification={"method": "auto"}, why=f"compose: {why}")
    ly.setdefault("legend", {}).setdefault("title", column_title(col))
    road().log(job, "compose", f"layer {ly['id']}: drawn by {col}, {why}")


def _full(ly: dict, spec_dir: Path) -> str:
    p = Path((ly.get("source") or {})["path"])
    return str((p if p.is_absolute() else spec_dir / p).resolve())


def _said_choropleth(job: dict) -> set[str]:
    """The files a step handed over as `:choropleth`: its maker asked for areas coloured by a number."""
    return {str(Path(d["path"]).resolve()) for d in job.get("data") or [] if d.get("role") == "choropleth" and d.get("path")}


def named_number(job: dict, layers: list[dict], spec_dir: Path) -> None:
    """The map's one polygon layer is drawn by the number the title or the message is about: a file of buildings with height_m on a map called
    Building Heights came out in one plain colour. On a map asked for as areas coloured by a number, the file's only number is that number, and where
    it has several the choice is said with their names: the areas came out in one colour, and the road had nothing to say of it."""
    data_ = [x for x in layers if x.get("role") not in ("context", "hillshade", "contour", "raster") and x.get("draw") is not False]
    br = job.get("brief") or {}
    asked = str(br.get("intent") or "") == "choropleth" or bool(_said_choropleth(job) & {str((x.get("source") or {}).get("path") and _full(x, spec_dir)) for x in data_})
    if any(x.get("value_field") or x.get("join") for x in data_):
        return
    plain = [x for x in data_ if x.get("role") == "polygons" and not x.get("classification")]
    if len(plain) != 1 or (len(data_) != 1 and not asked):
        return
    ly = plain[0]
    src = ly.get("source") or {}
    if src.get("type") != "file" or not src.get("path"):
        return
    p = Path(src["path"])
    try:
        import geo_io
        g = geo_io.read(p if p.is_absolute() else spec_dir / p, layer=src.get("layer")).gdf
    except Exception:  # noqa: BLE001 - a file compose cannot read here is left as it is
        return
    said = set(_said([br.get(k) for k in ("title", "subtitle", "message")]).split())
    said |= {w[:-1] for w in said if w.endswith("s")}
    numbers, hits = _numbers(g), []
    for c in numbers:
        words = str(c).lower().split("_")
        words = words[:-1] if len(words) > 1 and words[-1] in UNIT_ENDS else words
        if g[c].nunique() >= 5 and all(w in said for w in words):
            hits.append(c)
    if len(hits) == 1:
        _drawn_by(job, ly, hits[0], "the number the title or the message is about")
    elif asked and len(numbers) == 1:
        _drawn_by(job, ly, numbers[0], "the only number its file has, on a map of areas coloured by a number")
    elif asked and len(rates := [c for c in numbers if classify.RATE_HINT.search(str(c))]) == 1:
        _drawn_by(job, ly, rates[0], "the one rate among its file's numbers, on areas coloured by a number")
    elif asked:
        road().log(job, "compose", f"layer {ly['id']} is drawn in one colour: this map is asked for as areas coloured by a number, and "
                   + (f"its file has {len(numbers)} ({', '.join(numbers[:8])}). Name one: gmap.py set value_field={numbers[0]} role=choropleth --layer {ly['id']}"
                      if numbers else "its file has none to colour them by. Bring the table with the number: gmap.py data add NEED --file TABLE"))


def one_level(job: dict, layers: list[dict]) -> None:
    """A source that holds every level of a country's areas in one file is drawn at one level: the level the words of the brief name, else the one that
    suits the width of the map. All of them were drawn on top of each other, 1,176 areas in one city, and nothing was said."""
    br = job.get("brief") or {}
    box = _box(br)
    for ly in layers:
        src = ly.get("source") or {}
        lv = (((road()._entry(str(src.get("id"))) or {}).get("delivery") or {}).get("window") or {}).get("levels") if src.get("type") == "ref" else None
        if not lv or src.get("where"):
            continue
        need = next((n for n in job.get("needs") or [] if n.get("chosen") == src["id"]), {})
        said = _said([need.get("asked_as"), need.get("unit"), *(br.get(k) for k in ("needs", "title", "subtitle", "message") if isinstance(br.get(k), str)),
                      *[x for x in br.get("needs") or [] if isinstance(x, str)]])
        named = next((k for k, words in lv["words"].items() if any(f" {w} " in said for w in words)), None)
        if not named and not box:
            continue
        level = named or next(k for deg, k in lv["by_span_deg"] if max(box[2] - box[0], box[3] - box[1]) >= deg)
        cs = (br.get("region_resolved") or {}).get("countries") or []
        src["where"] = " AND ".join([f"{lv['column']} = '{level}'", *([lv["also"]] if lv.get("also") else []),
                                     *([f"{lv['country']} = '{cs[0]}'"] if len(cs) == 1 and lv.get("country") else [])])
        others = ", ".join(k for k in lv["words"] if k != level)
        road().log(job, "compose", f"layer {ly['id']}: its source holds every level of areas; drawn at the level {level} ({'named in the brief' if named else 'by the width of the map'}). "
                   f"Another ({others}): gmap.py set \"source.where={lv['column']} = 'LEVEL'\" --layer {ly['id']}")


def _box(br: dict):
    r = br.get("region_resolved") or {}
    b = br.get("bbox") or r.get("bbox") or (r.get("place") or {}).get("bbox")
    if not b or len(b) != 4:
        return None
    w, s, e, n = (float(v) for v in b)
    return w, s, e + (360.0 if e < w else 0.0), n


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
    from display.classes import catkey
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


def _kind_rows() -> list[dict]:
    import yaml
    return yaml.safe_load((Path(__file__).resolve().parent.parent / "data" / "tag-kinds.yaml").read_text(encoding="utf-8"))["kinds"]


def kinds_apart(job: dict, layers: list[dict], spec_dir: Path) -> None:
    """A tagged file's lines came out as one plain layer of streets, streetcar tracks and railroads, and its wharves inside its buildings, though the
    brief named each (first pass 70-40). Where the columns say the features are of several kinds, each kind is a layer with its own name in the key; a
    file with features of no known kind, a layer drawn by a field and a layer with a filter of its own stay as they are."""
    import geopandas as gpd
    said = _said([(job.get("brief") or {}).get(k) for k in ("title", "subtitle", "message", "outcome")]
                 + [a.get("words") if isinstance(a, dict) else a for a in job.get("asks") or []] + [n.get("asked_as") for n in job.get("needs") or []])
    for ly in list(layers):
        src = ly.get("source") or {}
        shape = {"lines": "line", "polygons": "polygon", "context": None}.get(ly.get("role"))
        if not shape or src.get("type") != "file" or not src.get("path") or any(ly.get(k) for k in ("filter", "value_field", "classification", "ops")):
            continue
        p = Path(src["path"])
        try:
            g = gpd.read_file(p if p.is_absolute() else spec_dir / p, **({"layer": src["layer"]} if src.get("layer") else {}), ignore_geometry=True)
        except Exception:  # noqa: BLE001 - a file compose cannot read here is left as it is
            continue
        rest, got = g.index, []
        for k in _kind_rows():
            if k["geometry"] != shape or k["column"] not in g.columns:
                continue
            v = g.loc[rest, k["column"]].dropna().astype(str)
            own = v[v.isin(k["in"]) if k.get("in") else ~v.isin(k["not_in"])]
            if len(own):
                got.append((k, own))
                rest = rest.difference(own.index)
        if len(got) < 2 or len(rest):
            continue
        new, columns = [], [k["column"] for k, _own in got]
        for k, own in got:
            title = next((t for w, t in k["words"].items() if f" {w} " in said or f" {w}s " in said), next(iter(k["words"].values())))
            keep = {"column": k["column"], "in": sorted(own.unique())} if columns.count(k["column"]) > 1 or k.get("in") else {"column": k["column"], "not_in": k["not_in"]}
            new.append({**ly, "id": f"{ly['id']}_{k['id']}", "name": title, "filter": keep, "why": f"compose: the file's {k['column']} column says what each is"})
        i = layers.index(ly)
        layers[i:i + 1] = new
        road().log(job, "compose", f"layer {ly['id']}: its features are of {len(new)} kinds, so each is a layer: "
                   + ", ".join(f"{x['name']} ({len(own)})" for x, (_k, own) in zip(new, got, strict=True)))


PORTRAIT_BELOW = limits.get("portrait_sheet_below")     # a box narrower than this (width over height, on the ground) goes on the portrait form of the sheet


def sheet_for_box(template: str, bbox, chosen) -> str | None:
    """A square or tall box on the default landscape sheet left wide empty margins either side of the data. When
    the person named no sheet, the portrait form of the same paper is used. -> the template, or None to keep the one given."""
    import math

    import gmap_common as gc
    if chosen or not str(template or "").endswith("-landscape"):
        return None
    try:
        w, s_, e, n = (float(v) for v in bbox[:4])
    except (TypeError, ValueError, IndexError):
        return None
    if n <= s_ or e <= w:
        return None
    aspect = (e - w) * math.cos(math.radians((n + s_) / 2)) / (n - s_)
    if aspect >= PORTRAIT_BELOW:
        return None
    turned = str(template)[: -len("-landscape")] + "-portrait"
    return turned if (gc.plugin_root() / "templates" / f"{turned}.yaml").is_file() else None


def tall_sheet(job: dict, spec: dict, window_of) -> None:
    """A tall country or state on the default landscape sheet stood between two wide empty strips; a box asked for was turned already."""
    b = job["brief"]
    if str(b.get("kind") or "print") not in ("print", "map"):
        return
    turned = sheet_for_box(spec["template"], window_of(job), (b.get("chosen") or {}).get("template"))
    if turned:
        spec["template"] = turned
        road().log(job, "compose", f"the sheet is {turned}: the place is taller than it is wide (gmap.py set template=... picks another)")


def drawn_once(job: dict, layers: list[dict], spec_dir: Path) -> None:
    """One file taken for two needs, or brought and then written over by an op, is one layer: the power lines of a solar map were drawn twice."""
    seen: dict = {}
    for ly in list(layers):
        src = ly.get("source") or {}
        if src.get("type") != "file" or not src.get("path") or any(ly.get(k) for k in ("filter", "value_field", "ops", "join")) or src.get("where"):
            continue
        key = (_full(ly, spec_dir), str(src.get("layer") or ""), str(ly.get("role")))
        first = seen.setdefault(key, ly)
        if first is not ly:
            layers.remove(ly)
            road().log(job, "compose", f"layer {ly['id']}: the same file as {first['id']}; drawn once")


def named_areas(job: dict, layers: list[dict], spec_dir: Path) -> None:
    """A map of who holds which ground, whose areas are a library's few districts or regions named in the title ("nine congressional districts"): one
    colour an area, by its name. They were written as one plain layer, though the intent's own brief says one colour per holder."""
    import geo_io
    from display.classes import catkey
    if str((job.get("brief") or {}).get("intent") or "") != "reference":
        return
    for ly in layers:
        src = ly.get("source") or {}
        eid = compose_rules.entry_of(ly)
        if ly.get("role") != "polygons" or ".boundary." not in eid or any(ly.get(k) for k in ("value_field", "classification", "join", "symbol")) or not src.get("path"):
            continue
        said = _said([(job.get("brief") or {}).get(k) for k in ("title", "message")])
        about = [w for w in re.findall(r"[a-z]{5,}", f"{ly.get('id')} {(road()._entry(eid) or {}).get('title')}".lower()) if w not in FILE_WORDS]
        if not any(f" {w} " in said or f" {w}s " in said for w in about):
            continue
        try:
            g = geo_io.read(Path(_full(ly, spec_dir)), layer=src.get("layer")).gdf
        except Exception:  # noqa: BLE001 - a file compose cannot read here is left as it is
            continue
        col = next((c for want in ("name", "namelsad", "name_long", "name_en", "label") for c in g.columns if str(c).lower() == want), None)
        if col is None or not 2 <= g[col].nunique() <= road().TEXT_CLASSES_MAX or g[col].nunique() < len(g) * 0.5:
            continue
        order = sorted({str(v) for v in g[col].dropna()}, key=lambda v: (len(re.sub(r"\D", "", v)), re.sub(r"\D", "", v), catkey(v)))
        ly.update(value_field=col, classification={"method": "categorical", "order": order}, why=f"compose: one colour an area, by {col}: the title is about them")
        road().log(job, "compose", f"layer {ly['id']}: one colour an area, by {col} ({len(order)} areas)")


FEW_NAMED = int(limits.get("names_of_few_max"))
NAMED_BY = ("name", "name_en", "namelsad", "name_long", "nombre", "nom", "nome", "nomgeo", "naam", "navn", "label")


# the ops after which a layer's rows are still the places of its file, with their names; an arrow of a vector field or a band of time has none
KEEP_NAMES = frozenset({"clip", "repair", "make_valid", "simplify", "area", "length", "count_in", "sum_in", "nearest", "population_covered", "coverage_share", "class_share",
                        "raster_zonal", "spatial_join", "centroid", "representative_point", "reconcile", "fill_holes", "cartogram", "massing"})


def names_of_few(job: dict, spec: dict, spec_dir: Path) -> None:
    """The few places or areas a map is about carry their names. Thirty-seven ports stood without one among inland towns the gazetteer named, and the boroughs
    a page was about were left to whichever towns inside them the gazetteer held."""
    if "labels" in spec:
        return                                            # the person's own, an empty list too
    import geo_io
    mine = [ly for ly in spec.get("layers") or [] if ly.get("role") in ("points", "proportional", "choropleth", "polygons") and (ly.get("source") or {}).get("path")
            and str(ly.get("emphasis") or "primary") == "primary" and (ly.get("legend") or {}).get("direct") is not True]
    valued = [ly for ly in mine if ly.get("value_field") or ly.get("classification")]
    ly = (valued or mine)[0] if len(valued) == 1 or not valued and len(mine) == 1 else None
    if ly is None or not {str((o or {}).get("op")) for o in ly.get("ops") or []} <= KEEP_NAMES:
        return
    try:
        g = geo_io.read(Path(_full(ly, spec_dir)), layer=ly["source"].get("layer")).gdf
    except Exception:  # noqa: BLE001 - a file compose cannot read here is left as it is
        return
    col = next((c for want in NAMED_BY for c in g.columns if str(c).lower() == want), None)
    if col is None or not 2 <= len(g) <= FEW_NAMED or g[col].isna().any() or g[col].nunique() < len(g) or not g[col].astype(str).str.contains(r"[^\W\d]{2}").all():
        return
    spec["labels"] = [{"layer": ly["id"], "field": col}]
    road().log(job, "compose", f"layer {ly['id']}: its {len(g)} {'areas' if ly['role'] in ('choropleth', 'polygons') else 'places'} are named on the map by {col} (labels; `gmap.py set labels=[]` takes them off)")


def needs_without_a_layer(job: dict, spec: dict) -> None:
    """A source chosen for a need and not on the map is said, with the line that draws it: a counties need was dropped without a word."""
    told = " ".join(str(x.get("what") or x.get("text") or x) for x in job.get("log") or [])[-20000:]
    drawn = {compose_rules.entry_of(ly) for ly in spec.get("layers") or []} | {str(e) for ly in spec.get("layers") or [] for e in (ly.get("provenance") or {}).get("derived_from") or []}
    served = " ".join(spec.get("_served_by_map") or [])
    for n in job.get("needs") or []:
        eid = str(n.get("chosen") or "")
        if n.get("status") != "chosen" or not eid or eid in drawn or eid in served or n["theme"] in served or f"{n['theme']}:" in told or eid.endswith(("overpass", "geofabrik")):
            continue
        if any(d.get("need") == n["theme"] for d in job.get("data") or []) or n["theme"] in ("elevation", "bathymetry"):
            continue
        road().log(job, "compose", f"{n['theme']}: {eid} was chosen and no layer draws it (a step or another layer holds its data). To draw it: gmap.py data plan {n['theme']}")


def crowded_points(job: dict, layers: list[dict], spec_dir: Path) -> None:
    """More points than a sheet can show, over a shaded map, are circles sized by how many stand there: 68,390 dots hid the counties' shading
    and compose said nothing. A layer drawn by a field keeps it, a web page keeps its points (it groups them itself), and
    a few thousand points on their own stay as asked. Past `points_drawn_max` no medium can show them apart, and they are counted in hexagons."""
    many = {compose_rules.norm(d["path"]): _rows(d) for d in job.get("data") or [] if d.get("path") and d.get("kind") == "point"}
    page = (job.get("brief") or {}).get("kind") == "web"
    over = any(x.get("role") == "choropleth" for x in layers)
    for ly in layers:
        n = many.get(compose_rules.norm(spec_dir / str((ly.get("source") or {}).get("path") or "")), 0)
        if ly.get("role") != "points" or ly.get("value_field") or ly.get("ops") or n <= CROWDED:
            continue
        if n > limits.get("points_drawn_max", "web" if page else "print"):
            # millions of places were written as one dot each: a sheet of solid ink, and a page no browser opens
            ly.update(role="hexbin", hexbin={"resolution": "auto"}, why=f"compose: {n:,} points are more than can be told apart, so the map counts them in hexagons")
            road().log(job, "compose", f"layer {ly['id']}: {n:,} points are counted in hexagons (role hexbin): one dot each would be a solid patch. "
                       f"Finer or coarser: gmap.py set hexbin.resolution=N --layer {ly['id']}; a part of them: gmap.py data derive ... --op filter")
            continue
        if page or not over:
            continue
        ly.update(role="proportional", value_field="count", ops=[{"op": "hexbin", "as": "points"}],
                  why=f"compose: {n:,} points hide the shading under them, so a circle stands for the ones near it")
        road().log(job, "compose", f"layer {ly['id']}: {n:,} points drawn as circles sized by how many stand there (hexbin, as: points)")


HOW_MANY = re.compile(r"\b(how many|number of|most|fewest|largest|biggest|busiest|population|people|million|thousand)\b|\d,\d{3}")


def counted_points(job: dict, layers: list[dict], spec_dir: Path) -> None:
    """A few places with one count each, on a map whose message is about how many: circles sized by the count. They came out as dots of one size,
    and the numbers the message speaks of were in the popup only. Several counts are said, so the person's choice is one command."""
    br = job.get("brief") or {}
    data_ = [x for x in layers if x.get("role") not in ("context", "hillshade", "contour", "raster") and x.get("draw") is not False]
    points = [x for x in data_ if x.get("role") == "points" and not x.get("classification") and not x.get("ops")]
    said = _said([br.get(k) for k in ("title", "subtitle", "message")])
    if len(points) != 1 or any(x.get("value_field") for x in data_) or not HOW_MANY.search(str(br.get("message") or "").lower()):
        return
    ly = points[0]
    src = ly.get("source") or {}
    if src.get("type") != "file" or not src.get("path"):
        return
    try:                                                   # 5.32.3 (62-17): the MapSpec already sizes it (set by hand, kept by compose): nothing to say
        import gmap_common as _gc
        was = next((x for x in (_gc.load_mapspec(Path(job.get("spec") or spec_dir / "map.yaml")).get("layers") or []) if isinstance(x, dict) and x.get("id") == ly.get("id")), {})
        if was.get("value_field") or was.get("role") not in (None, "points"):
            return
    except Exception:  # noqa: BLE001 - no MapSpec yet
        pass
    p = Path(src["path"])
    try:
        import geo_io
        g = geo_io.read(p if p.is_absolute() else spec_dir / p, layer=src.get("layer")).gdf
    except Exception:  # noqa: BLE001 - a file compose cannot read here is left as it is
        return
    if len(g) > CROWDED:
        return
    counts = [c for c in _numbers(g) if (g[c].dropna() >= 0).all() and (g[c].dropna() % 1 == 0).all()]
    named = [c for c in counts if any(f" {w} " in said or f" {w}s " in said for w in str(c).lower().split("_") if len(w) > 3)]
    pick = named if len(named) == 1 else counts if len(counts) == 1 else []
    if pick:
        ly.update(role="proportional", value_field=pick[0], why=f"compose: the message is about how many, and {pick[0]} is the count each place has")
        road().log(job, "compose", f"layer {ly['id']}: circles sized by {pick[0]}: the message is about how many (dots of one size: gmap.py set role=points --layer {ly['id']})")
    elif counts:
        road().log(job, "compose", f"layer {ly['id']} is drawn as dots of one size, and the message is about how many: its file has {len(counts)} counts ({', '.join(counts[:8])}). "
                   f"For circles sized by one: gmap.py set role=proportional value_field={(named or counts)[0]} --layer {ly['id']}")


def layers_elsewhere(spec: dict, spec_dir: Path, block: dict, text: str) -> list[str]:
    """The file layers with nothing in a panel's own place, on a sheet of several places; none where a place or a file cannot be read, and
    never all of them."""
    import brief_place
    try:
        w, s, e, n = brief_place.record(block, text)["bounds"]
        import geo_io
        away, here = [], 0
        for ly in spec.get("layers") or []:
            src = ly.get("source") or {}
            if src.get("type") != "file" or not src.get("path") or ly.get("draw") is False:
                continue
            p = Path(src["path"])
            g = gk.lonlat(geo_io.read(p if p.is_absolute() else spec_dir / p, layer=src.get("layer")).gdf)
            x0, y0, x1, y1 = gk.box_of(g)
            if x1 < w or x0 > e or y1 < s or y0 > n:
                away.append(str(ly["id"]))
            else:
                here += 1
    except Exception:  # noqa: BLE001 - what cannot be looked at is drawn as before
        return []
    return away if here else []


def state_only(job: dict, layers: list[dict]) -> None:
    """A US boundary layer of a state's map keeps that state's areas, whatever the intent and the output: only the choropleth's join did it, so
    the counties of an explore page came with no condition, all 3,144 of them."""
    import us_statistics as us
    st = us._state(job)
    if not st:
        return
    import census_query as cq
    for ly in layers:
        src = ly.get("source") or {}
        lv = us.boundary_level(ly) if src.get("type") == "ref" else None
        if lv in ("county", "tract", "block group", "county subdivision", "place", "puma") and not src.get("where"):
            src["where"] = f"{'STATEFP20' if lv == 'puma' else 'STATEFP'} = '{cq.fips(st)}'"


PLAIN_WORDS = {"map", "show", "shows", "shown", "with", "the", "a", "an", "of", "in", "by", "from", "for", "and", "on", "at", "to", "as", "per", "each", "every", "its", "their", "data",
               "area", "areas", "layer", "bureau", "interactive", "page", "please", "draw", "drawn", "i", "want", "all"}
OUTLINE_WORDS = {"outline", "outlined", "outlines", "border", "borders", "bordered", "boundary", "boundaries", "lines"}


def answered(said: str | None, spec: dict, job: dict, entry) -> bool:
    """Whether the layers compose wrote already do what these words ask: every word of them is a layer's name, its source's or its need's, or the
    place's. A word that is none of those (a size, a colour, a time) asks for more."""
    from resolve_text import words
    left = [w for w in words(said or "") if w not in PLAIN_WORDS]
    if not left:
        return False
    have, lines = [], False
    by_id = {str(n.get("chosen")): n for n in job.get("needs") or []}
    for ly in spec.get("layers") or []:
        eid = str((ly.get("source") or {}).get("id") or (ly.get("provenance") or {}).get("library_entry") or "")
        table = str((((ly.get("join") or {}).get("table") or {}) if isinstance((ly.get("join") or {}).get("table"), dict) else {}).get("library") or "")
        lines = lines or ly.get("role") in ("lines", "boundary")
        for i in (eid, table):
            e = (entry(i) or {}) if i else {}
            have += [e.get("title"), (e.get("source") or {}).get("publisher"), (by_id.get(i) or {}).get("asked_as"), *((by_id.get(i) or {}).get("also_asked_as") or [])]
        have += [ly.get("name"), (ly.get("legend") or {}).get("title"), (ly.get("legend") or {}).get("label"), ly.get("value_field")]
    br = job.get("brief") or {}
    place = br.get("region_resolved") or {}
    have += [place.get("name"), br.get("place_name"), (br.get("region") or {}).get("place") if isinstance(br.get("region"), dict) else None]

    def root(w):
        return w[:-1] if len(w) > 3 and w.endswith("s") else w
    held = {root(w) for x in have if x for w in words(str(x))}
    return all(root(w) in held or lines and w in OUTLINE_WORDS for w in left)


def labels_hint(layer: str, val) -> str:
    """How a layer is labelled, for a person who typed a label key on the layer: a command that runs as it is printed."""
    col = str((val.get("field") or val.get("text") or "NAME") if isinstance(val, dict) else val).strip()
    return f"; a layer's names are the labels block: gmap.py set 'labels=[{{\"layer\": \"{layer}\", \"field\": \"{col}\"}}]'"


def print_settings(job: dict, spec: dict) -> None:
    """The print settings the ask names (compose_rules.print_wish) that nobody has set are set under export."""
    have = spec.get("export") or {}
    new = {k: v for k, v in compose_rules.print_wish(compose_rules.brief_words(job)).items() if have.get(k) is None}
    if new:
        spec["export"] = {**have, **new}
        road().log(job, "compose", "print settings the ask names: " + ", ".join(f"export.{k}={v}" for k, v in new.items()))


def part_said(job: dict, layers: list) -> None:
    """The library entry's `holds_only` line under the layer's part of the key: a list of the sites licensed one by one was read as all the
    sites there are. A note, or a key, that the person wrote stays."""
    said: set = set()
    for ly in layers:
        prov = ly.get("provenance") or {}
        lg = ly.get("legend")
        for eid in [prov.get("library_entry"), *(prov.get("derived_from") or [])]:
            line = (road()._entry(str(eid)) or {}).get("holds_only") if eid else None
            if line and line not in said and lg is not False and not (isinstance(lg, dict) and lg.get("note")):
                ly["legend"] = {**(lg if isinstance(lg, dict) else {}), "note": line}
                said.add(line)
                road().log(job, "compose", f"layer {ly['id']}: the key says what its source leaves out (legend.note)")
