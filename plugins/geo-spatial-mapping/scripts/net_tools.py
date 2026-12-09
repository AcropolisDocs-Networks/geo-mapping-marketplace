"""net_tools: the data server's network-path tools (5.23.0): `trace_geolocate` and `atlas_traces`, kept here so service_tools stays as it was.

# 5.23.0 (TODO, waiting list: trace_geolocate and atlas_traces): each returns counts, findings and the path of a
# GeoJSON file in the work folder's data/network/ (never the bulk data), like the other fetch tools of the server.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import gmap_common as gc


def _fail(rule: str, message: str, kind: str = "usage") -> dict:
    return {"ok": False, "error_kind": kind, "findings": [{"id": rule, "severity": "BLOCK", "message": message, "detail": None}]}


def _write(name: str, geojson: dict) -> str:
    folder = gc.data_dir("network")
    folder.mkdir(parents=True, exist_ok=True)
    f = folder / name
    f.write_text(json.dumps(geojson), encoding="utf-8")
    return str(f)


def _slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", str(s).lower()).strip("-")[:40] or "trace"


def trace_geolocate_tool(text: str = "", file: str = "", start: str = "", lookup: str = "ripestat", fmt: str = "auto", name: str = "", http=None) -> dict:
    import trace_geo as tg
    try:
        if file and not text:
            text = Path(file).read_text(encoding="utf-8", errors="replace")
        if not str(text or "").strip():
            return _fail("MAP-NET-001", "text is the trace (tracert, traceroute or mtr output) or file= names a file holding it")
        st = [float(v) for v in start.split(",")] if start else None
        if st is not None and (len(st) != 2 or not (-180 <= st[0] <= 180 and -90 <= st[1] <= 90)):
            return _fail("MAP-NET-001", "start is LON,LAT of the place the trace was run from")
        if lookup not in ("ripestat", "ipinfo", "none") and not Path(lookup).is_file():
            return _fail("MAP-NET-001", "lookup is ripestat, ipinfo, none or the path of a CSV (ip or prefix, lon, lat, city, asn)")
        res = tg.geolocate_text(text, fmt=fmt, start=st, lookup=lookup, http=http)
    except tg.TraceError as ex:
        return _fail(ex.rule, str(ex))
    except (OSError, ValueError) as ex:
        return _fail("MAP-NET-001", str(ex)[:300])
    tgt = (res.get("target") or {}).get("name") or name or "trace"
    out = {k: v for k, v in res.items() if k not in ("geojson", "hops")}
    out["hops"] = [{k: h[k] for k in ("hop", "host", "ip", "rtt_ms", "city", "asn", "placed_by", "light_ok", "note")} for h in res["hops"]]
    if res["geojson"]["features"]:
        out["file"] = _write(f"trace-{_slug(name or tgt)}.geojson", res["geojson"])
    return out


def atlas_traces_tool(near: str, asn: str, target: str, radius_km: float = 50.0, max_probes: int = 10, lookup: str = "ripestat", http=None) -> dict:
    import ripe_atlas as ra
    try:
        res = ra.traces(near, asn, target, radius_km=radius_km, max_probes=max_probes, lookup=lookup, http=http)
    except ra.AtlasError as ex:
        return _fail(ex.rule, str(ex), "offline" if ex.rule == "MAP-NET-005" else "usage")
    except Exception as ex:  # noqa: BLE001 - a service error is said, never raised through the server
        return _fail("MAP-NET-005", f"RIPE Atlas did not answer: {str(ex)[:200]}", "service")
    out = {k: v for k, v in res.items() if k != "geojson"}
    if res["geojson"]["features"]:
        out["file"] = _write(f"atlas-AS{res['asn']}-{_slug(target)}.geojson", res["geojson"])
    return out
