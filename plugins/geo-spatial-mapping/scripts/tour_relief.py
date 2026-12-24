#!/usr/bin/env python3
"""tour_relief: one DEM for every render of a camera tour (5.22.0, run day 7, item 21).

A camera tour renders each stop (1.6 times wider than its view) and a wide picture through the print builder. With relief on, every render
fetched its own DEM for its own window at the video's resolution: a Switzerland tour read 277 MB and never finished inside a 180-second call.
And with GMAP_OFFLINE=1 the relief was simply missing from every frame, with no finding (each render's MAP-TER-008 is INFO offline, and the
tour keeps only BLOCKs from its renders).

Before the renders, `prefetch` reads ONE DEM for the union of the tour's windows (each grown to the video's shape and by the stop's oversize),
at the finest ground size a stop needs, held to TOUR_DEM_MAX_PX a side, through the same relief chain and cache as a print map
(terrain_fetch.dem_for). Every render then names that file as terrain.source, credited to the source it came from (terrain.entry and
terrain.provenance), so a stop reads its window from the local file and fetches nothing. Offline, a cached DEM for the tour is used; with
none, the relief is turned off for the renders and the tour says so once (MAP-TER-008 WARN). A DEM file already named in the MapSpec is used
as it is.
"""
from __future__ import annotations

import math
from pathlib import Path

TOUR_DEM_MAX_PX = 4096       # the tour's one DEM is at most this many cells a side (the relief under a 1920-pixel video)
GROW = 1.15                  # each window grown this much past its oversize: the build reads a tenth round the frame


def finding(fid: str, sev: str, msg: str, detail=None) -> dict:
    return {"id": fid, "severity": sev, "message": msg, "detail": detail}


def relief_on(plan0) -> bool:
    """Whether the print map draws relief from its terrain block (a role: hillshade layer names its own DEM and is left to itself)."""
    import map_raster as mr_
    spec = plan0.spec or {}
    if any(b.get("kind") == "hillshade" and b.get("layer_id") == "terrain" for b in plan0.basemap or []):
        return True
    cfg = mr_.terrain_config(spec)
    return cfg.get("on") is True


def _width_m(b) -> float:
    W, S, E, N = (float(v) for v in b)
    return max(1.0, (E - W) * 111320.0 * math.cos(math.radians((S + N) / 2)))


def _height_m(b) -> float:
    return max(1.0, (float(b[3]) - float(b[1])) * 110540.0)


def tour_window(windows_ll: list) -> list[float]:
    """The union of the tour's lon/lat windows, grown by GROW about its own centre."""
    W = min(float(b[0]) for b in windows_ll)
    S = min(float(b[1]) for b in windows_ll)
    E = max(float(b[2]) for b in windows_ll)
    N = max(float(b[3]) for b in windows_ll)
    cx, cy, w, h = (W + E) / 2, (S + N) / 2, (E - W) * GROW, (N - S) * GROW
    return [max(-180.0, cx - w / 2), max(-85.0, cy - h / 2), min(180.0, cx + w / 2), min(85.0, cy + h / 2)]


def tour_resolution(windows_ll: list, px_across: list[int], union) -> tuple[float, bool]:
    """The DEM's ground size: the finest any window needs (its width over the pixels it is drawn at), never finer than 10 m, and coarse
    enough that the union is at most TOUR_DEM_MAX_PX a side. -> (metres, held by the size cap)."""
    import map_raster as mr_
    need = min(_width_m(b) / max(1, int(px)) for b, px in zip(windows_ll, px_across)) if windows_ll else 30.0
    res = max(mr_.MIN_DEM_M, need)
    cap = max(_width_m(union), _height_m(union)) / float(TOUR_DEM_MAX_PX)
    return (max(res, cap), cap > res)


def prefetch(plan0, windows_ll: list, px_across: list[int], *, fetch=None) -> dict:
    """One DEM for the tour. -> {terrain: the terrain block edit every render takes (or None), findings, notes, record}."""
    import gmap_common as gc
    import map_raster as mr_
    import terrain_fetch as tf
    out = {"terrain": None, "findings": [], "notes": [], "record": None}
    if not windows_ll or not relief_on(plan0):
        return out
    if getattr(plan0, "polar_cap", None):
        # 5.25.17 (run 24, item 71): a lon/lat union cannot hold a pole, and a round map's renders read the polar source for their own windows
        out["notes"].append("tour relief: a round polar map; every render reads the polar elevation for its own window, from the cache after the first")
        return out
    cfg = mr_.terrain_config(plan0.spec or {})
    src = cfg["source"]
    if src not in tf.SOURCE_NAMES:
        out["notes"].append(f"tour relief: every render reads the MapSpec's own DEM ({Path(src).name}); nothing is fetched")
        return out
    union = tour_window(windows_ll)
    res, capped = tour_resolution(windows_ll, px_across, union)
    if cfg.get("resolution_m"):
        res = max(res, float(cfg["resolution_m"]))
    if mr_.offline():
        r = mr_._dem_cached(tuple(union), res, src)
        if r is None:
            out["terrain"] = {"on": False}
            out["findings"].append(finding("MAP-TER-008", "WARN", "the tour has no relief: GMAP_OFFLINE=1 and no DEM is cached for the tour's windows "
                                                                  f"({', '.join(f'{v:.3f}' for v in union)} at {res:.0f} m). Make the tour once online, or give "
                                                                  "terrain.source a DEM file", {"window": union, "res_m": round(res, 1)}))
            return out
    else:
        try:
            r = (fetch or tf.dem_for)(tuple(union), res, src, gc.workdir(create=True), purpose="relief", max_px=int(TOUR_DEM_MAX_PX * 1.25))
        except Exception as ex:  # noqa: BLE001 - a tour without relief is said, not stopped
            import ogc_http as oh
            r = {"ok": False, "findings": [finding("MAP-TER-004", "WARN", f"the DEM could not be fetched ({oh.untrusted(ex, 200)})")]}
        if not r.get("ok"):
            out["terrain"] = {"on": False}
            why = "; ".join(f.get("message", "") for f in r.get("findings") or [])[:300] or "no DEM"
            out["findings"].append(finding("MAP-TER-008", "WARN", f"the tour has no relief: the DEM for its windows could not be read ({why})"))
            return out
    rec = r.get("record") or {}
    edit = {"source": str(r["path"])}
    used = [x.get("source") for x in rec.get("sources") or []] or [rec.get("source")]
    entries = [tf.source_info(u).get("entry") for u in used if u]
    if len(entries) == 1 and entries[0]:
        edit["entry"] = str(entries[0])
    prov = {k: v for k, v in {"source": " and ".join(str(tf.source_info(u).get("title") or u) for u in used if u),
                              "attribution": rec.get("attribution"), "license": rec.get("license")}.items() if v}
    if prov:
        edit["provenance"] = prov
    out["terrain"], out["record"] = edit, {k: rec.get(k) for k in ("source", "res_m", "cached", "retrieved_at")}
    out["notes"].append(f"tour relief: one DEM for every render ({', '.join(str(u) for u in used)}, about {res:.0f} m"
                        + (", held to the tour's size cap" if capped else "") + (", from the cache" if rec.get("cached") else "")
                        + f"), read for {', '.join(f'{v:.3f}' for v in union)}; no render fetches its own")
    return out


def apply(spec: dict, edit: dict | None) -> None:
    """The tour's DEM in a render's MapSpec (the terrain block keeps everything else it says)."""
    if not edit:
        return
    t = dict(spec.get("terrain") or {})
    t.update(edit)
    # 5.24.2 (run 11, item 31.19): relief asked through the context preset is drawn on regional, metro and local sheets only, so a stop closer
    # in or farther out than those tiers lost it (the climb beat had none); the tour drew relief on its first view, so every beat draws it
    if edit.get("source") and t.get("on") is not False:
        t["on"] = True
    spec["terrain"] = t
