#!/usr/bin/env python3
"""compose_transit: what compose writes for a map of a transit feed.

    settle(job, layers, spec_dir)   the lines of the modes that run on rails carry the map, one colour a line; buses and the areas they cross lie behind
    frame(job, spec, spec_dir)      the map's box (window) and the stations' names (names), where the person set neither
    window(job, layers, spec_dir)   the box of the network, when the areas handed over with it reach far past it
    names(layers)                   the stations' label, the ones most lines meet at first
    need_of(job, layer)             the rail need a feed's rail layer answers when it is handed in under a name of its own
    far_lines(job, ly, gdf, f)      a line of the feed that runs wholly outside the place the map is of is left out, and said
    how_timed(layers, spec_dir)     the line under a travel-time key: whose timetable, which hours, how the walking was reckoned

A feed's layers came out of compose bare: every bus route in a stroke as strong as the four metro lines the map was about, the municipalities'
borders the darkest lines on the sheet, and a frame round the whole province's worth of them. What a person sets on a layer stays (`layer_sets`).
"""
from __future__ import annotations

import re
from pathlib import Path

import geom as gk
import limits

RAIL = ("subway", "light_rail", "rail", "monorail", "funicular", "cable_tram")
BUS = ("bus", "trolleybus", "coach")
WORDS = {"subway": "Metro line", "light_rail": "Light rail line", "rail": "Rail line", "monorail": "Monorail", "funicular": "Funicular", "cable_tram": "Cable tram",
         "bus": "Bus route", "trolleybus": "Trolleybus route", "coach": "Coach route"}
STATION_PT = limits.get("transit_station_size_pt")
BEHIND_PT = limits.get("transit_behind_width_pt")
LINES_MAX = int(limits.get("transit_lines_coloured_max"))
REACH = limits.get("transit_areas_reach_times")


def _feed(ly: dict) -> tuple[str, str] | None:
    """("routes", "bus") for a layer read from a GTFS feed, by its `layer:`."""
    what, _, mode = str((ly.get("source") or {}).get("layer") or "").partition(":")
    return (what, mode) if what in ("routes", "shapes", "stations", "stops") and (ly.get("source") or {}).get("path") else None


def _read(ly: dict, spec_dir: Path):
    import geo_io
    return geo_io.read((Path(spec_dir) / ly["source"]["path"]).resolve(), layer=ly["source"].get("layer")).gdf


def line_field(gdf) -> str | None:
    """The column that tells one line from another as its riders do: the name the line goes by ("1 Line", "Red Line"), or its long name where the
    short one is a bare number or letter."""
    n = gdf["route_id"].nunique() if "route_id" in gdf.columns else None
    fits = {}
    for f in ("route_name", "route_short_name", "route_long_name"):
        if f in gdf.columns:
            v = gdf[f].dropna().astype(str).str.strip()
            if len(v) == len(gdf) and v.ne("").all() and (v.nunique() == n if n else v.nunique() > 1):
                fits[f] = v
    said = next((f for f, v in fits.items() if v.str.len().gt(2).all()), None)
    return said or next(iter(fits), None)


def need_of(job: dict, layer: str | None) -> str | None:
    """"rail-transit" where the job still needs it and the layer handed in is a feed's rail lines, whatever the person called it."""
    what, _, mode = str(layer or "").partition(":")
    if what not in ("routes", "shapes") or mode not in RAIL:
        return None
    return next((n["theme"] for n in job.get("needs") or [] if n["theme"] == "rail-transit" and n.get("status") not in ("chosen", "declined", "served")), None)


def far_lines(job: dict, ly: dict, gdf, f: str) -> list[str]:
    """Names of lines that never come inside the place the map is of, when others do: Tacoma's T Line, in the feed of Seattle's two, pulled the frame
    30 km south. They are left out with a filter a person can take off."""
    at = ((job.get("brief") or {}).get("region_resolved") or {}).get("frame_bounds")
    if not at or ly.get("ops") or gdf.crs is None:
        return []
    import shapely
    box = shapely.box(*at)
    near = gk.measure(gdf, 4326).geometry.intersects(box).groupby(gdf[f].astype(str)).any()
    far = [str(x) for x in near.index[~near]]
    if not far or not near.any():
        return []
    ly["ops"] = [{"op": "filter", "field": f, "in": [str(x) for x in near.index[near]]}]
    return far


def _country(ly: dict, spec_dir: Path) -> str | None:
    """The country a layer lies in, for the words of its note."""
    import geo_io
    import geo_locale
    try:
        box = gk.box_of(gk.measure(geo_io.read((Path(spec_dir) / ly["source"]["path"]).resolve(), layer=ly["source"].get("layer")).gdf, 4326))
    except Exception:  # noqa: BLE001 - what cannot be read here is said by the draft
        return None
    return geo_locale.country_at((box[0] + box[2]) / 2, (box[1] + box[3]) / 2) if box else None


def _reckoned(d: dict, kmh: float, iso: str | None) -> str:
    """"Modelled from the timetable of January 5, 2027, leaving 8 to 9 a.m., with walking at 2.8 mph, paths taken as 1.3 times the straight line", as the map's own date is written."""
    import datetime as dt

    import geo_locale
    import scalebar
    hour = dt.datetime.strptime(str(d.get("depart") or "00:00"), "%H:%M")
    to = hour + dt.timedelta(minutes=float(d.get("window_min") or 0))
    miles = (geo_locale.country(iso) or {}).get("units") == "mi" if iso else False
    way = geo_locale.locale_for(iso) if iso in geo_locale.ENGLISH_READERS else "en-US"       # as the map's date stamp is written
    ends = [hour, to] if to > hour else [hour]
    if way == "en-US":
        half = [f"{t:%p}"[0].lower() + ".m." for t in ends]
        clock = [f"{t.hour % 12 or 12}" + (f":{t:%M}" if t.minute else "") for t in ends]
        when = f"{clock[0]} to {clock[1]} {half[1]}" if len(set(half)) == 1 and len(ends) == 2 else " to ".join(f"{c} {h}" for c, h in zip(clock, half, strict=True))
    else:
        when = " to ".join(f"{t:%H:%M}" for t in ends)
    day = f" of {geo_locale.date_text(dt.date.fromisoformat(str(d['date'])), way)}" if d.get("date") else ""
    pace = f"{kmh * 1000 / scalebar.M_PER_MI:.1f} mph" if miles else f"{kmh:g} km/h"
    more = float((d.get("method") or {}).get("detour") or 1)
    path = f", paths taken as {more:g} times the straight line" if more > 1 else " in straight lines"
    who = re.search(r"from (.+?) GTFS", str(d.get("attribution") or ""))
    whose = f"{who[1]}'s" if who and who[1] != "the agency" else "the"       # the reach is that of one agency's lines, and the key says whose
    return f"Modelled from {whose} timetable{day}, leaving {when}, with walking at {pace}{path}"


def how_timed(layers: list[dict], spec_dir: Path) -> list[str]:
    """A travel-time layer's key says what its minutes are: read from the record isochrone.py leaves beside the file."""
    import json
    said = []
    for ly in layers:
        p = (ly.get("source") or {}).get("path")
        rec = (Path(spec_dir) / p).resolve().with_suffix(".isochrone.json") if p else None
        if rec is None or not rec.is_file() or (ly.get("legend") or {}).get("note"):
            continue
        d = json.loads(rec.read_text(encoding="utf-8"))
        how = d.get("method") or {}
        if d.get("mode") != "transit" or not how.get("walk_kmh"):
            continue
        ly.setdefault("legend", {})["note"] = _reckoned(d, how["walk_kmh"], _country(ly, spec_dir))
        said.append(f"{ly['id']}: the key says how the minutes were reckoned")
    return said


def settle(job: dict, layers: list[dict], spec_dir: Path) -> list[str]:
    """-> what was decided, for the job's log."""
    said = how_timed(layers, spec_dir)
    if (job.get("brief") or {}).get("intent") != "transit":
        return said
    feeds = [(ly, *f) for ly in layers if (f := _feed(ly))]
    rails = [ly for ly, what, mode in feeds if what in ("routes", "shapes") and mode in RAIL]
    buses = [ly for ly, what, mode in feeds if what in ("routes", "shapes") and mode in BUS]
    for ly in rails:
        ly.setdefault("emphasis", "primary")
        if ly.get("value_field") or ly.get("classification"):
            continue
        try:
            g = _read(ly, spec_dir)
        except Exception:  # noqa: BLE001 - a feed that cannot be read is said by the draft
            continue
        f = line_field(g)
        far = far_lines(job, ly, g, f) if f else []
        if far:
            said.append(f"{ly['id']}: {', '.join(far)} left out, outside the place the map is of (ops: [] on the layer brings it back)")
            g = g[~g[f].astype(str).isin(far)]
        if f and 2 <= g[f].nunique() <= LINES_MAX:
            ly.update(value_field=f, classification={"method": "categorical"})
            ly.setdefault("legend", {}).setdefault("title", WORDS[_feed(ly)[1]])
            ly.setdefault("symbol", {}).setdefault("parallel", True)
            said.append(f"{ly['id']}: one colour a line, by {f}")
    if rails:
        for ly in buses:
            ly.setdefault("emphasis", "supporting")
            ly.setdefault("symbol", {}).setdefault("width", BEHIND_PT)
            ly["symbol"].setdefault("color", "@brand.neutral.3")
            ly.setdefault("legend", {}).setdefault("label", WORDS[_feed(ly)[1]])
            said.append(f"{ly['id']}: thin and grey behind {', '.join(x['id'] for x in rails)}")
    if rails or buses:
        for ly in layers:
            if ly.get("role") == "polygons" and not ly.get("value_field") and not ly.get("symbol") and not ly.get("classification"):
                ly.setdefault("emphasis", "supporting")
                ly["symbol"] = {"stroke": "@brand.neutral.3", "stroke_width": BEHIND_PT, "dash": "dashed"}
                ly.setdefault("legend", {}).setdefault("label", str(ly.get("name") or ly["id"]).replace("_", " ").capitalize())
                said.append(f"{ly['id']}: a dashed grey outline under the network")
    return said


def window(job: dict, layers: list[dict], spec_dir: Path) -> list[float] | None:
    """The network's own box in degrees, when an area layer beside it reaches more than REACH times as far; None keeps the map's frame."""
    b = job.get("brief") or {}
    if b.get("intent") != "transit" or b.get("bbox"):
        return None
    nets, areas = [], []
    try:
        import geo_io
        for ly in layers:
            if (f := _feed(ly)) and f[0] == "routes":
                nets.append(gk.box_of(gk.measure(_read(ly, spec_dir), 4326)))
            elif ly.get("role") == "polygons" and (ly.get("source") or {}).get("path"):
                areas.append(gk.box_of(gk.measure(geo_io.read((Path(spec_dir) / ly["source"]["path"]).resolve(), layer=ly["source"].get("layer")).gdf, 4326)))
    except Exception:  # noqa: BLE001 - what cannot be read here is said by the draft
        return None
    nets, areas = [b_ for b_ in nets if b_], [b_ for b_ in areas if b_]
    if not nets or not areas:
        return None

    def union(bs):
        return [min(x[0] for x in bs), min(x[1] for x in bs), max(x[2] for x in bs), max(x[3] for x in bs)]
    n, a = union(nets), union(areas)
    if (a[2] - a[0]) * (a[3] - a[1]) < REACH * (n[2] - n[0]) * (n[3] - n[1]):
        return None
    return [round(float(v), 4) for v in n]


def names(layers: list[dict]) -> list[dict]:
    """The labels of the stations of rail lines: [{layer, field, priority_field}]."""
    out = []
    for ly in layers:
        f = _feed(ly)
        if f and f[0] == "stations" and f[1] in RAIL:
            ly.setdefault("legend", {}).setdefault("label", "Station")
            ly.setdefault("symbol", {"size": STATION_PT, "fill": "@brand.background", "stroke": "@brand.label"})      # a stop is a white dot on its line, whatever the line's colour
            out.append({"layer": ly["id"], "field": "station_name", "priority_field": "n_routes"})
    return out


def frame(job: dict, spec: dict, spec_dir: Path) -> list[str]:
    """Write the box and the station names a transit map has no word about yet. -> what was decided, for the job's log."""
    if (job.get("brief") or {}).get("intent") != "transit":
        return []
    said = []
    if not (spec.get("extent") or {}).get("bbox") and (box := window(job, spec["layers"], spec_dir)):
        spec["extent"] = {**(spec.get("extent") or {}), "mode": "bbox", "bbox": box}
        said.append("the frame is the network's own box: the areas beside it reach much further")
    if "labels" not in spec and (lb := names(spec["layers"])):
        spec["labels"] = lb
        said.append(f"{', '.join(x['layer'] for x in lb)}: stations named, the ones where most lines meet first")
    return said
