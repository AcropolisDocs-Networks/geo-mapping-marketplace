"""map_types: the map types of the 2026-12-03 map-types spec (T2, T3, T5, T6, T7) on the road and in the plan (5.23.0).

Three jobs, each a short hook the big modules call:

  compose(job, layers, spec_dir)   gmap compose: the brief's map type (`gmap brief --map-type chart-symbols`, or the `flow` intent's choice
                                   from the data) is planned from its library entry's `recommended` block: the layer's role, ops, chart,
                                   symbol, value field and classes, every <placeholder> filled from the data's own columns. No hand-written
                                   step: the entry is the plan. Each layer it plans says why (`why:`), so the road counts no unexplained
                                   deviation.
  extra_layers(spec)               map_plan.prepare: an interpolated surface's samples are drawn too, small, over it (a layer of the same
                                   source with the ops before the interpolation), unless the spec draws them already.
  after_ops(layer, provenance)     map_plan, after a layer's ops: the defaults each new op's result needs to read (the band classes and
                                   their labels, the legend note naming the method or the mask, graduated widths on flow, the arrow symbol).
  style_hook(plan, l)              display.layer_style: role charts (chart_symbols.style) and the arrow key (vector_field.key).
"""
from __future__ import annotations

import re
from pathlib import Path

import flow_look

TYPES = ("chart-symbols", "coxcomb", "interpolated-surface", "isolines", "time-bands", "vector-field", "radial-flow", "network-flow", "flow-tree",
         "dasymetric")
FLOW_TYPES = ("radial-flow", "network-flow", "flow-tree")
PLACEHOLDER = re.compile(r"^<.*>$")
# 5.23.0 (cold reads of the golden jobs, fixkeys 2): a <placeholder> anywhere in a text ("Interpolated from <N> points"): PLACEHOLDER is anchored
# to the whole value, so the entry's legend note passed it and "<N>" was drawn in the key
PLACEHOLDER_IN = re.compile(r"<[^<>\n]{1,40}>")
COORD = re.compile(r"^(x|y|lon|lng|long|lat|latitude|longitude|easting|northing|fid|id|objectid|gid|index)$", re.I)
TO_X = re.compile(r"^(to_?x|to_?lon(g|gitude)?|d(est(ination)?)?_?(x|lon(g|gitude)?)|x_?(to|dest|2)|lon(g)?_?(to|dest|2))$", re.I)
TO_Y = re.compile(r"^(to_?y|to_?lat(itude)?|d(est(ination)?)?_?(y|lat(itude)?)|y_?(to|dest|2)|lat_?(to|dest|2))$", re.I)
U_COL = re.compile(r"^(u|u10|u_?wind|wind_?u|u_?component|ugrd)$", re.I)
V_COL = re.compile(r"^(v|v10|v_?wind|wind_?v|v_?component|vgrd)$", re.I)
SPEED = re.compile(r"(speed|spd|^ws$|velocity|knots|kmh|m_?s$)", re.I)
DIRN = re.compile(r"(direction|^dir$|_dir$|^dir_|^wd$|bearing|heading|azimuth)", re.I)
TIME = re.compile(r"(date|time|on_?air|launch|opened|year|_at$)", re.I)


def entry_id(name: str) -> str:
    short = str(name).strip().lower().replace("_", "-")
    short = short.split(".")[-1] if short.startswith("ref.map-type.") else short
    return f"ref.map-type.{short}"


def known(name: str) -> bool:
    return entry_id(name).rsplit(".", 1)[-1] in TYPES


def other_way(name: str) -> str:
    """What to say of a map type the library holds that is not planned from its entry: how it is asked for ("" for a name it does not hold)."""
    e = _entry(entry_id(name))
    if not e or e.get("status") != "active":
        return ""
    rec = e.get("recommended") or {}
    if rec.get("palette_kind") == "status":
        return (f". {e.get('title')} is drawn from the data's own status: leave --map-type out, take --intent choropleth (areas) or site-map (points), and give the "
                "layer classification: {method: status, field: <the status column>}; areas also take patterns: true in it")
    how = f"--intent {rec['intent']}" if rec.get("intent") else "the intent that fits its data (gmap.py intents)"
    return f". {e.get('title') or name} is asked for without --map-type: {how}"


def intent_of(name: str) -> str | None:
    """The intent the map type's entry recommends (the brief's default when --intent is not given)."""
    e = _entry(entry_id(name)) or {}
    return (e.get("recommended") or {}).get("intent")


def _entry(eid: str) -> dict | None:
    try:
        import map_plan as mp
        return mp.library_entry(eid)
    except Exception:  # noqa: BLE001 - an entry this library does not hold
        return None


# ---------------------------------------------------------------------------------------------------------------- the data's columns
def _frame(path: Path):
    """The first rows of a layer's file (a GeoDataFrame or a DataFrame), or None."""
    try:
        if path.suffix.lower() in (".csv", ".tsv", ".txt"):
            import pandas as pd
            return pd.read_csv(path, nrows=200, sep="\t" if path.suffix.lower() == ".tsv" else ",")
        import geopandas as gpd
        return gpd.read_file(path, rows=200)
    except Exception:  # noqa: BLE001 - a file compose cannot read keeps its plain layer
        return None


def numeric_columns(df) -> list[str]:
    """The columns that hold numbers and are not coordinates or ids, in the file's order."""
    import pandas as pd
    out = []
    for c in df.columns:
        if c == getattr(df, "_geometry_column_name", None) or str(c) == "geometry" or COORD.match(str(c)) or TO_X.match(str(c)) or TO_Y.match(str(c)):
            continue
        s = pd.to_numeric(df[c], errors="coerce")
        if s.notna().sum() >= max(1, 0.8 * df[c].notna().sum()) and df[c].notna().any():
            out.append(str(c))
    return out


def time_columns(df) -> list[str]:
    import pandas as pd
    out = []
    for c in df.columns:
        if str(c) == "geometry" or not TIME.search(str(c)):
            continue
        t = pd.to_datetime(df[c].astype(str), errors="coerce", format="mixed")
        if t.notna().sum() >= max(1, 0.8 * df[c].notna().sum()):
            out.append(str(c))
    return out


def _pick(cols, rx) -> str | None:
    return next((c for c in cols if rx.search(str(c))), None)


# ---------------------------------------------------------------------------------------------------------------- compose
def flow_choice(job: dict, layers: list[dict], spec_dir: Path) -> str:
    """The flow intent's map type from the data: network-flow when a line layer stands beside the pairs, flow-tree when every row starts at
    one place and the message speaks of distribution or supply, radial-flow when every row starts at one place, else the plain flow lines."""
    has_lines = any(ly.get("role") in ("lines",) for ly in layers)
    if has_lines and any(ly.get("role") == "points" for ly in layers):
        return "network-flow"
    pts = next((ly for ly in layers if ly.get("role") == "points"), None)
    one_origin = False
    if pts is not None:
        df = _frame(_path(pts, spec_dir))
        if df is not None and hasattr(df, "geometry") and len(df):
            one_origin = df.geometry.round(6).astype(str).nunique() == 1 if hasattr(df.geometry, "round") else \
                len({(round(g.x, 6), round(g.y, 6)) for g in df.geometry}) == 1
    msg = str(job.get("brief", {}).get("message") or "").lower()
    if one_origin and re.search(r"\b(distribut\w*|suppl\w*|branch\w*|tree)\b", msg):
        return "flow-tree"
    return "radial-flow" if one_origin else "flow-line"


def _path(ly: dict, spec_dir: Path) -> Path:
    p = Path(str((ly.get("source") or {}).get("path") or ""))
    return p if p.is_absolute() else (Path(spec_dir) / p)


def compose(job: dict, layers: list[dict], spec_dir: Path) -> list[str]:
    """Plan the brief's map type onto the composed layers (in place). -> what was done, one line each, for the job's log."""
    b = job.get("brief") or {}
    name = b.get("map_type")
    if not name and b.get("intent") == "flow":
        name = flow_choice(job, layers, spec_dir)
    if not name:
        return []
    eid = entry_id(name)
    e = _entry(eid)
    if not e or e.get("status") not in ("active", "deprecated"):
        return [f"map type {eid}: no active library entry; the layers are drawn as composed"]
    rec = dict(e.get("recommended") or {})
    ops = [dict(o) for o in rec.get("ops") or [] if isinstance(o, dict)]
    want = _geometry_for(ops, rec)
    target = next((ly for ly in layers if _kind(ly) == want and ly.get("source", {}).get("type") == "file"), None) or \
        next((ly for ly in layers if _kind(ly) == want), None)
    if target is None:
        return [f"map type {eid}: no {want} layer to plan it on; the layers are drawn as composed"]
    df = _frame(_path(target, spec_dir)) if (target.get("source") or {}).get("type") == "file" else None
    cols = [str(c) for c in df.columns] if df is not None else []
    nums = numeric_columns(df) if df is not None else []
    out = []
    others = [ly for ly in layers if ly is not target]
    for o in ops:
        miss = _fill_op(o, cols, nums, df, others)
        if miss:
            return [f"map type {eid}: {o.get('op')} needs {', '.join(miss)}, which the data does not show; set it on layer {target['id']} (gmap set)"]
    if ops:
        target["ops"] = ops
    if rec.get("role"):
        target["role"] = rec["role"]
    for k in ("value_field",):
        if rec.get(k) and not PLACEHOLDER.match(str(rec[k])):
            target[k] = rec[k]
    if isinstance(rec.get("classification"), dict) and not any(PLACEHOLDER.match(str(v)) for v in rec["classification"].values()):
        target["classification"] = dict(rec["classification"])
    if isinstance(rec.get("symbol"), dict):
        target["symbol"] = {**{k: v for k, v in rec["symbol"].items() if not PLACEHOLDER.match(str(v))}, **(target.get("symbol") or {})}
    if isinstance(rec.get("chart"), dict):
        ch = dict(rec["chart"])
        if not isinstance(ch.get("fields"), list) or any(PLACEHOLDER.match(str(f)) for f in ch.get("fields") or []):
            if len(nums) < 2:
                return [f"map type {eid}: a chart needs two or more number columns; {target['id']} has {', '.join(nums) or 'none'}"]
            ch["fields"] = nums[:8]
        target["chart"] = ch
        target.pop("value_field", None)
    if rec.get("legend_note") and not PLACEHOLDER_IN.search(str(rec["legend_note"])):
        target.setdefault("legend", {}).setdefault("note", rec["legend_note"])
    _reader_words(target, ops)
    target["why"] = f"the map type {eid} (its library entry's recommended role, ops and classes)"
    out.append(f"map type {eid}: layer {target['id']} planned from its entry (role {target.get('role')}"
               + (f", ops {', '.join(str(o.get('op')) for o in ops)}" if ops else "") + (f", chart {target['chart'].get('kind')} of "
                                                                                        f"{', '.join(target['chart']['fields'])}" if target.get("chart") else "") + ")")
    for o in ops:                                 # a helper layer the op reads is loaded, not drawn as data on its own
        for k in ("network", "mask"):
            ref = o.get(k)
            other = next((ly for ly in others if ly.get("id") == ref), None)
            if other is not None and k == "mask":
                other["draw"] = False
                out.append(f"map type {eid}: layer {ref} is the mask, loaded for the op and not drawn")
            elif other is not None and k == "network":
                other["role"] = "context" if other.get("role") == "lines" else other.get("role")
                out.append(f"map type {eid}: layer {ref} is the network the volumes are put on, drawn under them as context")
    return out


def _reader_words(target: dict, ops: list[dict]) -> None:
    """5.23.0 (cold reads of the golden jobs, fixkeys 3): the key in a reader's words, set where the spec says nothing: an interpolated value's
    unit read from its column name (rsrp -> dBm, temp_c -> °C), a chart's parts named ("mhz_600" -> "600 MHz", "h18" -> "18:00"), its key
    titled by what the parts are ("Band (MHz)", "Hour of day", not the layer's name), and its size key given the unit."""
    import reader_words as rw
    for o in ops:
        if str(o.get("op")) == "interpolate" and o.get("value") and not o.get("unit"):
            u = rw.unit_for(o["value"])
            if u:
                o["unit"] = u
    ch = target.get("chart")
    if isinstance(ch, dict) and isinstance(ch.get("fields"), list):
        fields = [str(f) for f in ch["fields"]]
        ch["labels"] = {**{f: rw.label(f) for f in fields if rw.label(f) != f}, **(ch.get("labels") or {})} or ch.get("labels")
        if not ch["labels"]:
            ch.pop("labels")
        lg = target.setdefault("legend", {})
        fam = rw.family_title(fields)
        if fam and not lg.get("title"):
            lg["title"] = fam
        u = ch.get("unit") or rw.common_unit(fields)
        if u and not ch.get("unit"):
            ch["unit"] = u


def _geometry_for(ops: list[dict], rec: dict) -> str:
    names = {str(o.get("op")) for o in ops}
    if "dasymetric" in names:
        return "polygon"
    if names & {"interpolate", "vector_field", "flow_assign", "flow_tree", "flow_lines"}:
        return "point"
    return "point" if rec.get("role") == "charts" and not rec.get("geometry") else str(rec.get("geometry") or "point")


def _kind(ly: dict) -> str:
    r = ly.get("role")
    return {"points": "point", "proportional": "point", "charts": "point", "lines": "line", "context": "line"}.get(r, "polygon")


def _fill_op(o: dict, cols: list[str], nums: list[str], df, others: list[dict]) -> list[str]:
    """Fill an op's <placeholders> from the columns (in place). -> the parameters still missing."""
    op = str(o.get("op"))
    lines = [ly["id"] for ly in others if _kind(ly) == "line"]
    polys = [ly["id"] for ly in others if _kind(ly) == "polygon"]
    for k, v in list(o.items()):
        if not (isinstance(v, str) and PLACEHOLDER.match(v)):
            continue
        val = None
        if k == "to_x":
            val = _pick(cols, TO_X)
        elif k == "to_y":
            val = _pick(cols, TO_Y)
        elif k == "u":
            val = _pick(cols, U_COL)
        elif k == "v":
            val = _pick(cols, V_COL)
        elif k == "speed":
            val = _pick(nums, SPEED)
        elif k == "direction":
            val = _pick(nums, DIRN)
        elif k == "network":
            val = lines[0] if lines else None
        elif k == "mask":
            val = (polys[0] if polys else "built-up")
        elif k == "value":
            if op == "interpolate" and "time" in v.lower():
                tc = time_columns(df) if df is not None else []
                val = tc[0] if tc else None
            else:
                pool = [c for c in nums if not (U_COL.match(c) or V_COL.match(c) or DIRN.search(c))]
                val = pool[0] if pool else None
        if val is None:
            o.pop(k)
        else:
            o[k] = val
    if op == "vector_field":                       # one pair of columns is enough: u and v, or speed and direction
        if o.get("u") and o.get("v"):
            o.pop("speed", None)
            o.pop("direction", None)
            o.pop("direction_is", None)
        elif not (o.get("speed") and o.get("direction")):
            return ["u and v (or speed and direction) columns"]
    need = {"interpolate": ["value"], "flow_assign": ["network", "to_x", "to_y"], "flow_tree": ["to_x", "to_y"], "flow_lines": ["to_x", "to_y"],
            "dasymetric": ["value", "mask"]}.get(op, [])
    return [k for k in need if not o.get(k)]


# ---------------------------------------------------------------------------------------------------------------- the plan
VALUE_OF = {"dasymetric": "density_km2", "flow_assign": "flow", "flow_tree": "flow"}


def extra_layers(spec: dict) -> None:
    """Before the MapSpec is checked: the value field each new op writes, where the layer names none (a choropleth of an interpolated surface
    is classed on `band` before the op has run); and an interpolated surface's samples, drawn small over it (the spec's T3: the samples are
    drawn), unless the spec draws them already."""
    layers = spec.get("layers")
    if not isinstance(layers, list):
        return
    for ly in layers:
        if not isinstance(ly, dict) or ly.get("value_field") or ly.get("role") == "charts":
            continue
        last = next((o for o in reversed([o for o in ly.get("ops") or [] if isinstance(o, dict)])
                     if str(o.get("op")).lower() in (*VALUE_OF, "interpolate")), None)
        if last is not None:
            op = str(last.get("op")).lower()
            ly["value_field"] = VALUE_OF.get(op) or ("value" if str(last.get("as")) == "lines" else "band")
    add = []
    for ly in layers:
        if not isinstance(ly, dict) or ly.get("draw") is False:
            continue
        ops = [o for o in ly.get("ops") or [] if isinstance(o, dict)]
        k = next((i for i, o in enumerate(ops) if str(o.get("op")).lower() == "interpolate"), None)
        if k is None or (ly.get("samples") is False):
            continue
        src = ly.get("source")
        if any(x is not ly and isinstance(x, dict) and x.get("source") == src and not any(
                str((o or {}).get("op")).lower() == "interpolate" for o in (x.get("ops") or []) if isinstance(o, dict)) for x in layers):
            continue
        lid = f"{ly.get('id')}-samples"
        if any(isinstance(x, dict) and x.get("id") == lid for x in layers):
            continue
        val = ops[k].get("value")
        # 5.23.0 (cold reads, fixkeys 3 and 4): the samples keyed in words ("Measured points (RSRP, dBm)", "(on-air date)", not the column
        # name) and drawn a little larger with a light casing, so a dot on the darkest band is still seen
        what = _sample_words(val, ops[k].get("unit"))
        add.append((ly, {"id": lid, "name": "Measured points", "source": src, "role": "points", **({"ops": ops[:k]} if ops[:k] else {}),
                         **({"provenance": ly["provenance"]} if ly.get("provenance") else {}),
                         "symbol": {"size": 4.4, "color": "@brand.label", "stroke": "@brand.background", "stroke_width": 0.9},
                         "legend": {"label": f"Measured points ({what})" if what else "Measured points"},
                         # the samples belong to the surface: both drawn at full strength, so the samples' key words matching the message
                         # ("on-air date" in "came on air") never make the surface a supporting layer at 55 percent
                         "emphasis": ly.get("emphasis") or "primary",
                         "why": "an interpolated surface draws its samples (map-types spec T3)"}))
        if not ly.get("emphasis"):
            ly["emphasis"] = "primary"
    for ly, x in add:
        layers.insert(layers.index(ly) + 1, x)
    isoline_extras(spec)
    zones = []
    for ly in layers:
        if not isinstance(ly, dict) or ly.get("draw") is False or ly.get("zones") is False:
            continue
        if not any(isinstance(o, dict) and str(o.get("op")).lower() == "dasymetric" for o in ly.get("ops") or []):
            continue
        lid = f"{ly.get('id')}-zones"
        if any(isinstance(x, dict) and x.get("id") == lid for x in layers):
            continue
        # 5.23.0 (cold reads, fixkeys 5): a dasymetric map draws its zones' outlines over the parts, so a reader sees which squares belong to
        # which zone (the op's result has only the inhabited parts); the zones are named in the key by the layer's own name
        name = str(ly.get("name") or str(ly.get("id")).replace("_", " ").replace("-", " ")).strip()
        zones.append((ly, {"id": lid, "name": name[:1].upper() + name[1:], "source": ly.get("source"), "role": "polygons",
                           **({"provenance": ly["provenance"]} if ly.get("provenance") else {}),
                           "symbol": {"fill": "none", "stroke": "@brand.label", "stroke_width": 0.7, "opacity": 1.0},
                           "legend": {"label": f"{name[:1].upper() + name[1:]} (the areas the totals are for)"},
                           "emphasis": "supporting",          # the outlines guide the eye; the parts stay the subject
                           "why": "a dasymetric map draws the zones its totals belong to (fixkeys 5)"}))
    for ly, x in zones:
        layers.insert(layers.index(ly) + 1, x)
    flow_ends(spec)


ISOLINE_FILL_OPACITY = 0.85         # the bands under isolines: light, so the lines and their values stay the subject


def isoline_extras(spec: dict) -> None:
    """5.23.0 (cold read of the golden isolines: "no fill, so I could not tell which side is warmer"; "the stations have no values"): an
    isoline layer gets a light band fill under it, cut at the lines' own levels from the same smoothed surface (`<id>-bands`, keyed with the
    ranges, so the warmer side reads at a glance), and its samples are labelled with their measured values. `bands: false` on the layer
    leaves the fill off; `samples: false` leaves the samples (and their values) off; a labels entry for the samples layer is kept as written."""
    layers = spec.get("layers") or []
    labels = spec.get("labels") if isinstance(spec.get("labels"), list) else None
    add = []
    for ly in layers:
        if not isinstance(ly, dict) or ly.get("draw") is False:
            continue
        ops = [o for o in ly.get("ops") or [] if isinstance(o, dict)]
        k = next((i for i, o in enumerate(ops) if str(o.get("op")).lower() == "interpolate" and str(o.get("as")) == "lines"), None)
        if k is None:
            continue
        lid = str(ly.get("id"))
        if ly.get("bands") is not False and isinstance(ly.get("legend", {}), dict):
            ly.setdefault("legend", {}).setdefault("title", "")       # one title over the key: the bands' ("Temperature (°C)")
        if ly.get("bands") is not False and not any(isinstance(x, dict) and x.get("id") == f"{lid}-bands" for x in layers):
            bop = {kk: vv for kk, vv in ops[k].items() if kk not in ("as", "classes")}
            bop.update({"as": "bands", "levels": "lines"})
            add.append((ly, {"id": f"{lid}-bands", "name": "Bands between the lines", "source": ly.get("source"), "role": "choropleth",
                             **({"provenance": ly["provenance"]} if ly.get("provenance") else {}),
                             "ops": ops[:k] + [bop], "value_field": "band", "fill_under": lid,
                             "symbol": {"opacity": ISOLINE_FILL_OPACITY, "stroke": "none"},
                             "emphasis": "supporting",          # the lines and the measured values are the subject; the fill hints
                             "why": "isolines are filled lightly between their levels, so the higher side reads (5.23.0)"}))
        sid = f"{lid}-samples"
        val = ops[k].get("value")
        if val and any(isinstance(x, dict) and x.get("id") == sid for x in layers):
            if labels is None:
                labels = spec["labels"] = []
            if not any(isinstance(b, dict) and b.get("layer") == sid for b in labels):
                labels.append({"layer": sid, "field": val, "decimals": 1})
    for ly, x in add:
        layers.insert(layers.index(ly), x)                # under the lines


FLOW_END_KEYS = ("to_x", "to_y", "to_id", "layer", "id_field", "value", "top", "min_value", "to_label")


def flow_ends(spec: dict) -> None:
    """5.23.0 (cold reads of the golden radial flow, network flow and flow tree: "the depot is not marked, so I could not tell where shipments
    start"; "no destinations are marked or named"). Beside every drawn flow layer (flow_lines, flow_assign, flow_tree) two layers of the same
    source: its origin, a marked point labelled with its name (an origin-name column, else the kind of place the message names: Depot,
    Warehouse; else Origin), and its destinations, small dots named when the data has names, both keyed. The message names the depot and
    the stores, but the flows stay the map's subject: the flow layer and its origin are primary, the destinations supporting. `ends: false` on the layer, or a
    layer of that id already in the spec, leaves them out. A flow_assign layer's network is named along its lines when it has a name column (context_names, muted, as the ground's roads are)."""
    import flows
    layers = spec.get("layers")
    if not isinstance(layers, list):
        return
    ids = {x.get("id") for x in layers if isinstance(x, dict)}
    labels = spec.get("labels") if isinstance(spec.get("labels"), list) else []
    add = []
    for ly in layers:
        if not isinstance(ly, dict) or ly.get("draw") is False or ly.get("ends") is False:
            continue
        ops = [o for o in ly.get("ops") or [] if isinstance(o, dict)]
        k = next((i for i in range(len(ops) - 1, -1, -1) if str(ops[i].get("op")).lower() in flows.FLOW_OPS), None)
        if k is None:
            continue
        fo = ops[k]
        word = flows.origin_word(spec.get("message"))
        base = {"source": ly.get("source"), "role": "points", **({"provenance": ly["provenance"]} if ly.get("provenance") else {})}
        keep = {kk: fo[kk] for kk in FLOW_END_KEYS if fo.get(kk) is not None}
        if str(fo.get("op")).lower() != "flow_lines":
            keep.pop("top", None)
            keep.pop("min_value", None)
        oid, did = f"{ly.get('id')}-origin", f"{ly.get('id')}-destinations"
        if oid not in ids:
            unit, _w = flows.unit_of(fo, ly)
            add.append((ly, {"id": oid, "name": word, **base, "ops": ops[:k] + [{"op": "flow_ends", "which": "origin", **keep, "label": word,
                                                                               "unit": unit}],
                             "symbol": {"shape": "square", "size": 8, "color": "@brand.categorical.2", "stroke": "@brand.background"},
                             "legend": {"label": word}, "emphasis": "primary",
                             "why": "a flow map marks where its flows start (5.23.0, cold read of the golden flow maps)"}))
            labels.append({"layer": oid, "field": "label"})
        if did not in ids:
            add.append((ly, {"id": did, "name": "Destinations", **base, "ops": ops[:k] + [{"op": "flow_ends", "which": "destinations", **keep}],
                             "symbol": {"shape": "circle", "size": 4.2, "color": "@brand.accent"}, "legend": {"label": "Destinations"},
                             "emphasis": "supporting",
                             "why": "a flow map marks where its flows end (5.23.0, cold read of the golden flow maps)"}))
            labels.append({"layer": did, "field": "label"})
        net = fo.get("network") if str(fo.get("op")).lower() == "flow_assign" else None
        if net and net in ids and not any(isinstance(b, dict) and b.get("layer") == net for b in labels):
            other = next(x for x in layers if isinstance(x, dict) and x.get("id") == net)
            other.setdefault("_name_lines", True)        # context_names: named along its lines, muted, as the ground's roads are
        if ly.get("emphasis") is None:
            ly["emphasis"] = "primary"                   # the message names the depot and the stores; the flows stay the subject
    for ly, x in reversed(add):
        layers.insert(layers.index(ly) + 1, x)
    if labels:
        spec["labels"] = labels


def _sample_words(val, unit) -> str | None:
    """The samples' key words: the measure in a reader's words and its unit ("RSRP, dBm"), or a date column as a date ("on-air date")."""
    if not val:
        return None
    import reader_words as rw
    if rw.TIME_NAME.search(str(val)) and not rw.unit_for(val):
        return rw.date_label(val)
    u = unit or rw.unit_for(val)
    return f"{rw.label(val)}, {u}" if u else rw.label(val)


def _prov_of(provs, op: str) -> dict | None:
    return next((p for p in reversed(list(provs or [])) if isinstance(p, dict) and p.get("op") == op), None)


def after_ops(layer: dict, provs) -> None:
    """The defaults the new ops' results need (in place on the layer's spec): set only where the spec says nothing."""
    def note(text):
        lg_ = layer.get("legend", {})
        if text and isinstance(lg_, dict) and (not (lg_ or {}).get("note") or PLACEHOLDER_IN.search(str(lg_.get("note")))):
            # 5.23.0 (fixkeys 2): a note still holding a <placeholder> is the entry's template: the op's own note, with the numbers, replaces it
            layer.setdefault("legend", {})["note"] = text
    p = _prov_of(provs, "interpolate")
    if p is not None:
        _interpolate_key(layer, p)
        if p.get("shape") == "lines":
            layer.setdefault("value_field", "value")
        else:
            layer.setdefault("value_field", "band")
            labels = list(p.get("labels") or [])
            if layer.get("value_field") == "band" and not layer.get("classification") and labels:
                layer["classification"] = {"method": "manual", "edges": [i + 0.5 for i in range(len(labels) + 1)], "labels": labels}
        if not layer.get("fill_under") and not (p.get("shape") == "lines" and layer.get("bands") is not False):
            note(p.get("legend_note"))
        elif isinstance(layer.get("legend"), dict) and PLACEHOLDER_IN.search(str(layer["legend"].get("note") or "")):
            # 5.23.0 (cold read of the golden isolines: "the interpolation method repeated in legend and footnote"): isolines over their
            # fill leave the method to the source line, where the error is said with it; the entry's template note is dropped
            layer["legend"].pop("note", None)
    p = _prov_of(provs, "vector_field")
    if p is not None:
        sym = layer.setdefault("symbol", {})
        sym.setdefault("shape", "arrow")
        sym.setdefault("rotate_field", "bearing")
        sym.setdefault("length_field", "speed")
        sym.setdefault("points", "to")
        ops = [o for o in layer.get("ops") or [] if isinstance(o, dict) and o.get("op") == "vector_field"]
        if ops and ops[-1].get("unit"):
            sym.setdefault("unit", ops[-1]["unit"])
        elif p.get("unit"):                               # 5.23.0: the unit the op read from a column's name, or m/s for u and v (MAP-OPS-050)
            sym.setdefault("unit", p["unit"])
    for op in ("flow_assign", "flow_tree"):
        p = _prov_of(provs, op)
        if p is not None:
            layer.setdefault("value_field", "flow")
            if not layer.get("classification"):
                layer["classification"] = {"method": "auto"}
            layer.setdefault("symbol", {}).setdefault("graduated", True)
            layer["symbol"].setdefault("nodes", False)          # a branch's or a route piece's ends are no stops
            note(p.get("legend_note"))
    flow_look.settle(layer, provs)
    p = _prov_of(provs, "network_nearest")
    if p is not None:
        far = str((p.get("params") or {}).get("field") or "walk_min")
        layer.setdefault("value_field", far)
        if layer["value_field"] == far and not layer.get("classification"):
            layer["classification"] = {"method": "manual", "breaks": [0, *[float(b) for b in (p.get("params") or {}).get("bands") or (5, 10, 15)]]}
    flow_unit(layer, provs)
    p = _prov_of(provs, "flow_ends")
    if p is not None and p.get("which") == "destinations" and p.get("plural"):
        lg_ = layer.setdefault("legend", {})
        if lg_.get("label") in (None, "Destinations"):
            lg_["label"] = p["plural"]
        if layer.get("name") == "Destinations":
            layer["name"] = p["plural"]
    p = _prov_of(provs, "dasymetric")
    if p is not None:
        lg_ = layer.get("legend")
        if isinstance(lg_, dict) or lg_ is None:
            # 5.23.0 (cold reads, fixkeys 5): the key's title says what the colour is (people per km² of the ground they live on), not the
            # zones' layer name, which now keys the zones' outlines
            import reader_words as rw
            what = rw.label(p.get("value") or "people")
            layer.setdefault("legend", {}).setdefault("title", f"{what[:1].upper() + what[1:]} per km² where they live")
        layer.setdefault("value_field", "density_km2")
        if not layer.get("classification"):
            layer["classification"] = {"method": "auto"}
        note(p.get("legend_note"))


def _interpolate_key(layer: dict, p: dict) -> None:
    """5.23.0 (cold reads of the golden jobs, fixkeys 3): an interpolated layer's key names the measure and its unit ("RSRP (dBm)",
    "Temperature (°C)") rather than the samples' layer name ("Drive", "Stations"); isolines get their own entry, the line with its interval
    ("Line of equal temperature, every 5 °C"), and are labelled with their values on the sheet (style_hook sets `_isolines`)."""
    import reader_words as rw
    lg_ = layer.get("legend")
    if lg_ is not None and not isinstance(lg_, dict):
        return
    lg_ = layer.setdefault("legend", {})
    val = p.get("value")
    if not val:
        return
    word = rw.label(val)
    unit = p.get("unit") or rw.unit_for(val)
    if p.get("value_kind") == "time":
        return                                      # the bands say "Reached by <date>"; the layer's own title stays
    lg_.setdefault("title", rw.with_unit(word[:1].upper() + word[1:], unit))
    lv = list(p.get("levels") or [])
    if p.get("shape") == "lines" and len(lv) >= 2:
        import interpolate
        step = interpolate.fmt(float(lv[1]) - float(lv[0]))
        lg_.setdefault("label", f"Line of equal {word[:1].lower() + word[1:] if not word.isupper() else word}, every {step}" + (f" {unit}" if unit else ""))


def flow_unit(layer: dict, provs) -> None:
    """5.23.0 (cold reads of the golden flow maps: "the legend's classes have no unit, so I could not tell if these are tons, trips or
    counts"): a flow layer's key title says what the widths measure: "Shipments (tonnes)". The unit is the op's `unit:`, the layer's
    `units: {field: unit}`, or a unit word in the value column's name; with none, MAP-OPS-049 (from the origin's flow_ends) asks for one."""
    import flows
    ops = [o for o in layer.get("ops") or [] if isinstance(o, dict) and str(o.get("op")).lower() in flows.FLOW_OPS]
    if not ops or not any(_prov_of(provs, str(o.get("op")).lower()) for o in ops):
        return
    unit, _where = flows.unit_of(ops[-1], layer)
    lg_ = layer.setdefault("legend", {})
    if not unit:
        return                                           # MAP-OPS-049 (the origin's flow_ends op) asks for one
    if lg_.get("title") and unit.lower() in str(lg_["title"]).lower():
        return
    import legend as _lg
    base = str(lg_.get("title") or layer.get("title") or layer.get("name") or _lg._id_words(str(layer.get("id"))))
    lg_["title"] = f"{base} ({unit})"


AREA_NAMES_FILL_OPACITY = 0.1       # a typographic map's areas: faint footprints under their names
AREA_NAMES_EDGE_OPACITY = 0.4
AREA_NAMES_EDGE_MM = 0.18


def carried_by_names(plan, l) -> bool:
    """Whether an area layer's names are its marks (a typographic map: labels fit: area), sized by the value the map shows."""
    return l.kind == "polygon" and getattr(l, "cls", None) is None and any(
        isinstance(lb, dict) and lb.get("fit") == "area" and lb.get("layer") == l.id for lb in (plan.spec or {}).get("labels") or [])


def faint_named_areas(plan, l) -> None:
    """5.23.0 (cold read of the golden typographic map: "the hexagon outlines also change size, so it is unclear whether the shape or the
    text carries the value"): the areas a typographic map names (labels fit: area) are drawn at their true shape as faint footprints, a light
    fill and a thin pale edge, so the names alone carry the value. A symbol the layer names itself is drawn as named."""
    if not carried_by_names(plan, l):
        return
    own = (l.spec or {}).get("symbol") or {}
    if any(k in own for k in ("fill", "opacity", "stroke_width", "stroke_opacity")):      # (the palette's own stroke is no choice)
        return
    if not l.fill:                                     # an outline layer (no fill named): the footprint in its edge colour
        l.fill = l.stroke
        l.outline = False
    l.fill_opacity = AREA_NAMES_FILL_OPACITY
    l.stroke_opacity = AREA_NAMES_EDGE_OPACITY
    l.stroke_w_mm = AREA_NAMES_EDGE_MM
    l.symbol["opacity"] = AREA_NAMES_FILL_OPACITY
    l.footprint = True                                 # the names are the marks: no rule on what an area needs to be seen makes it stronger


def context_role(plan, l) -> str:
    """The role the context pack reads a layer as (map_plan.add_context: roads are left out under area fills). 5.23.0 (cold reads of the
    golden isolines and typographic maps: "no streets to place the lines or the lots by"): the light fill under isolines reads as its lines,
    and the faint areas of a typographic map as points (their names are the map)."""
    if (l.spec or {}).get("fill_under"):
        return "lines"
    if carried_by_names(plan, l):
        return "points"
    return l.role


def style_hook(plan, l, lg) -> None:
    """display.layer_style's hook for the new symbols: role charts, and the arrows' key; a dasymetric layer's zones with no mask."""
    no_mask(l)
    faint_named_areas(plan, l)
    if l.kind == "line" and any(isinstance(o, dict) and str(o.get("op")).lower() == "interpolate" and str(o.get("as")) == "lines"
                                for o in (l.spec or {}).get("ops") or []) and "label" in getattr(l.gdf, "columns", []):
        l.symbol["_isolines"] = True               # 5.23.0 (fixkeys 3): the values along the lines (map_render.draw_contour_labels)
    if l.role == "charts":
        import chart_symbols
        chart_symbols.style(plan, l, lg)
    elif str((l.symbol or {}).get("shape", "")).lower() == "arrow":
        import vector_field
        vector_field.key(plan, l)


def no_mask(l) -> None:
    """5.23.0 (cold reads of the golden jobs, fixkeys 5): a dasymetric layer's zones with no mask inside them (left unclassed by the op) are
    drawn hatched over the no-data tint, at full strength, and keyed "No mask: people spread over the whole area", so the reader sees they
    are a different thing from the inhabited parts and the big pale block no longer reads as a low class."""
    g = getattr(l, "gdf", None)
    cls = getattr(l, "cls", None)
    blk = getattr(l, "legend_block", None)
    if g is None or cls is None or not getattr(cls, "nodata", 0) or "mask_class" not in getattr(g, "columns", []):
        return
    if not any(isinstance(o, dict) and str(o.get("op")).lower() == "dasymetric" for o in (l.spec or {}).get("ops") or []):
        return
    import dasymetric
    if not (g["mask_class"] == dasymetric.NO_MASK).any():
        return
    l.symbol["_nodata_pattern"] = "hatch"
    l.nodata_opacity = 1.0
    if isinstance(blk, dict):
        for it in blk.get("items") or []:
            if it.get("nodata"):
                it["label"] = dasymetric.NO_MASK_LABEL


FIT_SHARE = 0.6          # a bbox the data fills less of than this (by area) is framed on the data instead, for the map types below


def fits_its_data(spec: dict) -> bool:
    """The map types whose frame is their data: isolines (a field is read only where it was measured) and a typographic map (the names are
    the map)."""
    for ly in (spec or {}).get("layers") or []:
        if isinstance(ly, dict) and any(isinstance(o, dict) and str(o.get("op")).lower() == "interpolate" and str(o.get("as")) == "lines"
                                        for o in ly.get("ops") or []):
            return True
    return any(isinstance(lb, dict) and lb.get("fit") == "area" for lb in (spec or {}).get("labels") or [])


def fit_to_data(spec: dict, extent: tuple, data: tuple) -> tuple[tuple, str | None]:
    """5.23.0 (cold reads of the golden isolines and typographic maps: "the frame is much larger than the data", "the lots sit left with the
    right third empty"): an isoline or typographic map whose bbox the data fills less than FIT_SHARE of is framed on the data (inside the
    bbox), its padding kept. extent: {fit_data: false} keeps the bbox as given. -> (extent, note or None)."""
    ext = (spec or {}).get("extent") or {}
    # 5.25.6 (run 14 item 41): a box taken from a named place (the census area round Montréal) reached far past the island the data covers;
    # such a box is framed on the data that is not background, as an isoline map is
    from display import frame as framing
    if not framing.follows_data(spec):          # the box somebody asked for is the frame, whatever the data fills of it
        return extent, None
    x0, y0, x1, y1 = (float(v) for v in extent)
    a0, b0, a1, b1 = (float(v) for v in data)
    a0, b0, a1, b1 = max(a0, x0), max(b0, y0), min(a1, x1), min(b1, y1)
    if a1 <= a0 or b1 <= b0:
        return extent, None
    share = (a1 - a0) * (b1 - b0) / max((x1 - x0) * (y1 - y0), 1e-12)
    if share >= FIT_SHARE and ext.get("fit_data") is not True:
        return extent, None
    why = "a box from a named place is framed on what the map shows" if not fits_its_data(spec) else "an isoline or typographic map is read where its data is"
    return (a0, b0, a1, b1), (f"extent: framed on the data, which filled {share:.0%} of the bbox ({why}; extent: {{fit_data: false}} keeps the bbox)")


def is_smooth(ops) -> bool:
    """An interpolated surface drawn as a continuous ramp (as: raster), as a smooth density surface is."""
    return any(isinstance(o, dict) and o.get("op") == "interpolate" and str(o.get("as")) == "raster" for o in ops or [])


# ---------------------------------------------------------------------------------------------------------------- the web page
def web_extra(plan, l, style: dict, extra: dict) -> tuple[dict, list[str], list[dict]]:
    """The page's own symbols for the new types (webmap.build_page): one SVG per feature (`_svg`: a chart, or an arrow pointing up that the
    page turns by `_rot`), the vector field's density tier (`_zt`, shown from the first zoom + tier - 1), the chart's parts kept for the
    popup. -> (extra properties, more popup fields, findings). Sets style["svgIcons"] (and style["zoomTiers"]) for the engines."""
    extra = dict(extra or {})
    fields: list[str] = []
    finds: list[dict] = []
    if l.role == "charts" and getattr(l, "chart", None) is not None:
        import chart_symbols
        svgs, f = chart_symbols.web_icons(l)
        extra["_svg"] = svgs
        extra["_icon"] = [f"gm-svg-{l.id}-{i}" if s_ else None for i, s_ in enumerate(svgs)]
        style["svgIcons"] = True
        style.pop("pointer", None)
        if f:
            finds.append(f)
    elif l.kind == "point" and str((l.symbol or {}).get("shape", "")).lower() == "arrow":
        import numpy as np
        import pandas as pd

        import vector_field
        sym = l.symbol
        lf = sym.get("length_field")
        vals = pd.to_numeric(l.gdf[lf], errors="coerce").to_numpy(dtype="float64", na_value=np.nan) if lf and lf in l.gdf.columns else np.ones(len(l.gdf))
        lens = vector_field.lengths_mm(vals, sym)
        calm = l.gdf["calm"].to_numpy(dtype=bool) if "calm" in l.gdf.columns else np.zeros(len(l.gdf), bool)
        edge = l.stroke if l.stroke not in (None, "none") else plan.tokens["background"]
        extra["_svg"] = [None if calm[i] else vector_field.web_svg(float(lens[i]), l.fill, edge) for i in range(len(l.gdf))]
        extra["_icon"] = [f"gm-svg-{l.id}-{i}" if s_ else None for i, s_ in enumerate(extra["_svg"])]
        style["svgIcons"] = True
        style.pop("pointer", None)
        if "tier" in l.gdf.columns:
            extra["_zt"] = [int(v) if v == v else 0 for v in pd.to_numeric(l.gdf["tier"], errors="coerce").fillna(0).tolist()]
            style["zoomTiers"] = True
    return extra, fields, finds
