#!/usr/bin/env python3
"""isochrone: travel-time areas (isochrones) around sites, stations or venues: how far you get in 5, 10 or 15 minutes on foot, by bike, by car or by
transit (0.11.0).

    isochrone.py --in stations.gpkg --id stop_name --mode walk --minutes 5,10,15 --provider valhalla --out walk.gpkg
    isochrone.py --point=-122.3367,47.6116 --name Westlake --mode drive --minutes 10,20,30 --provider ors --credential cred:ors --out drive.gpkg
    isochrone.py --point=-122.3367,47.6116 --name Westlake --mode transit --gtfs st_rail_gtfs.zip --date 2026-11-10 --depart 08:00 \
                 --window 60 --minutes 15,30,45 --out transit.gpkg
    isochrone.py providers                                    what each provider does, its limits and terms
    (a western longitude starts with a minus sign, so write --point=LON,LAT with the equals sign)

Providers:
  valhalla  the FOSSGIS public Valhalla server on OpenStreetMap data (valhalla1.openstreetmap.de): walk, bike, drive; no key; a shared community
            server, so one request a second and at most 25 origins a run, kept by the plugin (MAP-ISO-001, 002); a default, so nothing to acknowledge.
            5.22.0: more origins go in runs of 25, one after another, in one command that continues across calls and joins the bands (MAP-ISO-010). `--valhalla-url` points at the
            person's own public Valhalla instead (same API, no origin cap). Sent as GET (`/isochrone?json=...`) through SafeHTTP.
  ors       openrouteservice.org with the person's own key (`cred:ors`, registered with map-credentials: host api.heigit.org, header
            Authorization): walk, bike, drive, up to 60 minutes; the free plan allows 20 requests a minute, so one request every 3.1 seconds. The
            isochrone endpoint takes POST only, so it is the second fixed address this plugin POSTs to (POST_ALLOWED); the body is the query.
  gtfs      transit, computed here from a GTFS feed (no service): walk from the origin to the stops it can reach, ride the timetable (a connection
            scan over the trips in service on the date), walk on from every stop reached in the time left. Walking is straight-line distance times a
            detour factor (1.3) at 4.5 km/h. One departure, or the median over a window of departures (`--window 60 --step 10`), since a single
            departure time depends on luck with the timetable (MAP-ISO-006 says which). The walking parts are an approximation; the routing services
            draw walk, bike and drive areas on the real street network.

Output: polygons in EPSG:4326, one per origin and band (or one per band with --dissolve: the area within N minutes of any origin), as rings that do
not overlap (0-5, 5-10, 10-15 min; --nested keeps each band whole), with origin, mode, minutes, band (a label such as "5-10 min"), band_index
(0 = nearest), provider and, for transit, date and departure (5.25.16: `--depart 08:00,23:00` or `00:00-23:00` writes each time's bands). Beside it, `<out>.isochrone.json`: provider, endpoint, parameters, origins, the audit of
every request (URLs redacted, SHA-256 of each body), the attribution the map must carry and the method. A capture: a map build reads the file and never
calls a provider.

Nothing here fetches at map-build time; the person's key is read only for the request and never written (MAP-CRED-006).
"""
from __future__ import annotations

import argparse
import bisect
import datetime as dt
import itertools
import json
import math
import socket
import statistics
import sys
import time
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "mcp"))
import gmap_common as gc  # noqa: E402
import geom as gk  # noqa: E402

WGS84 = "EPSG:4326"
MODES = ("walk", "bike", "drive", "transit")
PROVIDERS = ("valhalla", "ors", "geoapify", "gtfs")
VALHALLA_URL = "https://valhalla1.openstreetmap.de/isochrone"
VALHALLA_COSTING = {"walk": "pedestrian", "bike": "bicycle", "drive": "auto"}
VALHALLA_MAX_CONTOURS = 4
VALHALLA_MAX_MINUTES = 120
FOSSGIS_MAX_MINUTES = 60      # 5.23.4 (run day 10, item 28): the public server answers 'Exceeded max time: 60' (error 151) past an hour
# 5.24.0: decided 2026-12-10 by the owner ("Keep 60min the longest"): 60 minutes is the longest drive-time band on the free routes; the
# refusal says so, so a run does not stop to ask again. Your own Valhalla server (valhalla_url=) still draws up to 120.
LONGEST_BAND_NOTE = ". The standing decision (2026-12-10) keeps 60 minutes as the longest band: draw 60 and say so"
PUBLIC_VALHALLA_MAX_ORIGINS = 25
PUBLIC_VALHALLA_INTERVAL_S = 1.0
ORS_URL = "https://api.heigit.org/openrouteservice/v2/isochrones/{profile}"     # 5.20.1 (run day 3, item 8): api.openrouteservice.org answers 410 since 2026-11-24
ORS_HOST = "api.heigit.org"
ORS_OLD_HOST = "api.openrouteservice.org"           # a key registered for the old host is sent to the new one (credentials.MOVED_HOSTS)
ORS_PROFILE = {"walk": "foot-walking", "bike": "cycling-regular", "drive": "driving-car"}
ORS_MAX_MINUTES = 60
ORS_MAX_RANGES = 10
ORS_INTERVAL_S = 3.1
ORS_MAX_ORIGINS = 200
# 5.25.7 (run 16, item 48.4): Geoapify isolines with the person's own key (the one geocode uses: cred:geoapify, inject query:apiKey)
GEOAPIFY_URL = "https://api.geoapify.com/v1/isoline"
GEOAPIFY_HOST = "api.geoapify.com"
GEOAPIFY_MODE = {"walk": "walk", "bike": "bicycle", "drive": "drive"}
GEOAPIFY_MAX_MINUTES = 60
GEOAPIFY_INTERVAL_S = 0.25        # the free plan allows five requests a second; four are sent
GEOAPIFY_MAX_ORIGINS = 100
GEOAPIFY_POLLS = 20               # a long isoline is answered "pending" with an id, read again once a second
POST_ALLOWED = tuple(ORS_URL.format(profile=p) for p in ORS_PROFILE.values())
LIMITS = {"timeout_s": 90, "max_bytes": 20_000_000}
OSM_ATTRIBUTION = "Routing data © OpenStreetMap contributors, ODbL"
ATTRIBUTION = {"valhalla": OSM_ATTRIBUTION + "; travel times by Valhalla (FOSSGIS public server)",
               "valhalla-own": OSM_ATTRIBUTION + "; travel times by Valhalla",
               "ors": OSM_ATTRIBUTION + "; travel times © openrouteservice by HeiGIT",
               "geoapify": OSM_ATTRIBUTION + "; travel times Powered by Geoapify"}   # the wording the HeiGIT terms ask for (1.1.2)
VALHALLA_TERMS = ("FOSSGIS runs valhalla1.openstreetmap.de as a free community server for light use: identify the application, one request a second, "
                  "no bulk or production load, credit OpenStreetMap. For more origins use your own openrouteservice key or your own Valhalla server.")
WALK_MPS = 1.25          # 4.5 km/h
DETOUR = 1.3             # street distance / straight-line distance, a common urban average
TRANSFER_M = 250         # stops this close are a walking transfer (plus every pair transfers.txt names)
DAY_S = 86400
NIGHT_END_S = 6 * 3600     # the hour by which the last trips of the evening before (24:30, 27:10) have finished
MAX_DEPARTS = 48         # departure times of one run (every half hour of a day)
MAX_TRANSIT_MINUTES = 120


class IsoError(ValueError):
    """A usage error, safe to show."""


class IsoPaused(IsoError):
    """5.25.7 (run 16, item 48.5): the provider's rate limit held after the waits; what is in is kept and the same command continues later."""


class IsoRefused(IsoError):
    def __init__(self, findings: list[dict]):
        super().__init__(findings[0]["message"] if findings else "refused")
        self.findings = findings


def finding(fid: str, sev: str, message: str, detail=None) -> dict:
    return {"id": fid, "severity": sev, "message": message, "detail": detail}


def parse_minutes(text) -> list[int]:
    vals = sorted({int(round(float(x))) for x in (text.split(",") if isinstance(text, str) else text) if str(x).strip()})
    if not vals or vals[0] <= 0:
        raise IsoError("give the band limits in whole minutes, e.g. 5,10,15")
    return vals


def band_label(lo: int, hi: int) -> str:
    return f"{lo}-{hi} min"


# ---------------------------------------------------------------------------------------------------------------- origins
EDGE_ORIGINS_MAX = 8          # 5.11.0 (B2): an area entered at its edge is asked from at most this many points round its outline


def edge_budget_for(provider: str, own_server: bool = False) -> int | None:
    """5.14.0: how many origins `--entry auto` may make of the areas' edges: the provider's cap a run (none for GTFS or your own server)."""
    if provider == "gtfs" or own_server:
        return None
    return {"valhalla": PUBLIC_VALHALLA_MAX_ORIGINS, "geoapify": GEOAPIFY_MAX_ORIGINS}.get(provider, ORS_MAX_ORIGINS)


def read_origins(path: str | Path | None = None, *, layer: str | None = None, id_field: str | None = None, points: list | None = None,
                 names: list | None = None, entry: str = "auto", edge_spacing_m: float = 40.0, edge_budget: int | None = None,
                 notes: list | None = None) -> list[dict]:
    """[{id, name, lon, lat}] from a point file (geo_io; polygons and lines use a point on the surface) or from --point lon,lat values.
    5.11.0 (B2): entry edge (auto, for an area) asks from points round the area's outline, every edge_spacing_m and at most EDGE_ORIGINS_MAX,
    each carrying its area's id as `group`; the run joins their bands back into one area per band.
    5.14.0: `auto` is the default. When the edge points of every area would pass `edge_budget` (the provider's origin cap), auto enters the
    areas at their middle instead and says so in `notes` (MAP-ISO-009); `edge` keeps the edge points and the cap then blocks."""
    out = []
    if points:
        for i, p in enumerate(points):
            try:
                lon, lat = (float(x) for x in str(p).split(","))
            except ValueError:
                raise IsoError(f"--point takes lon,lat (decimal degrees), not '{p}'")
            if not (-180 <= lon <= 180 and -90 <= lat <= 90):
                raise IsoError(f"--point {p}: longitude first, then latitude, in degrees")
            nm = names[i] if names and i < len(names) else f"origin {i + 1}"
            out.append({"id": nm, "name": nm, "lon": lon, "lat": lat})
    if path:
        import geo_io
        r = geo_io.read(path, layer=layer)
        g = r.gdf
        if g.crs is None:
            raise IsoError("the origin file has no coordinate system; say which (crs) before asking for travel times")
        g = gk.measure(g[~g.geometry.is_empty & g.geometry.notna()], WGS84)
        if id_field and id_field not in g.columns:
            raise IsoError(f"'{id_field}' is not a column; columns: {', '.join(c for c in g.columns if c != g.geometry.name)}")
        gm = gk.measure(g, g.estimate_utm_crs()) if entry in ("edge", "auto") else None
        if entry == "auto" and edge_budget is not None and gm is not None:
            n_pts = len(out)
            for geom in gm.geometry:
                if geom.geom_type in ("Polygon", "MultiPolygon"):
                    n_pts += int(min(EDGE_ORIGINS_MAX, max(3, geom.boundary.length // max(edge_spacing_m, 1.0))))
                else:
                    n_pts += 1
            if n_pts > int(edge_budget):
                entry, gm = "centroid", None
                if notes is not None:
                    notes.append(finding("MAP-ISO-009", "INFO", f"the areas are entered at their middle: entered at their edge they would be {n_pts} origins, "
                                         f"past the {int(edge_budget)} this provider takes a run; --entry edge with your own server, or fewer areas, "
                                         "enters them at their edge", {"edge_origins": n_pts, "cap": int(edge_budget)}))
        for i, (idx, row) in enumerate(g.iterrows()):
            nm = str(row[id_field]) if id_field else str(idx)
            area = row.geometry.geom_type in ("Polygon", "MultiPolygon")
            if area and entry in ("edge", "auto"):
                ring = gm.geometry.iloc[i].boundary
                n = int(min(EDGE_ORIGINS_MAX, max(3, ring.length // max(edge_spacing_m, 1.0))))
                import geopandas as gpd
                import numpy as np
                pts = gk.measure(gpd.GeoSeries([ring.interpolate(f, normalized=True) for f in np.linspace(0, 1, n, endpoint=False)], crs=gm.crs), WGS84)
                for k, p in enumerate(pts):
                    out.append({"id": f"{nm}#{k + 1}", "name": nm, "group": nm, "lon": round(p.x, 7), "lat": round(p.y, 7)})
                continue
            geom = row.geometry if row.geometry.geom_type == "Point" else row.geometry.representative_point()
            out.append({"id": nm, "name": nm, "lon": round(geom.x, 7), "lat": round(geom.y, 7)})
    if not out:
        raise IsoError("no origins: give --in FILE (points) or --point lon,lat")
    # 5.25.7 (run 16, item 48.7): two origins with one name (two Edinburgh hospitals) were joined into one area without a word; each keeps
    # its own id now ("Name (2)") and the note says which names repeat
    seen: dict = {}
    dup: list[str] = []
    for o in out:
        if o.get("group"):
            continue
        k = o["id"]
        seen[k] = seen.get(k, 0) + 1
        if seen[k] > 1:
            o["id"] = f"{k} ({seen[k]})"
            dup.append(k)
    if dup and notes is not None:
        names_ = sorted(set(dup))
        notes.append(finding("MAP-ISO-009", "INFO", f"{len(dup)} origin(s) share a name with another ({', '.join(names_[:6])}{' ...' if len(names_) > 6 else ''}); "
                             "each is asked on its own and keeps its own area, named \"Name (2)\"; give id_column= a unique column to name them",
                             {"repeated": names_}))
    return out


# ---------------------------------------------------------------------------------------------------------------- the gate
def gate(provider: str, mode: str, minutes: list[int], origins: list[dict], *, terms_acknowledged: bool = False, own_server: bool = False,
         gtfs_path=None, credential: str | None = None) -> list[dict]:
    fs = []
    if provider not in PROVIDERS:
        fs.append(finding("MAP-ISO-004", "BLOCK", f"provider is one of {', '.join(PROVIDERS)}, not '{provider}'"))
        return fs
    if mode not in MODES:
        fs.append(finding("MAP-ISO-004", "BLOCK", f"mode is one of {', '.join(MODES)}, not '{mode}'"))
        return fs
    if (mode == "transit") != (provider == "gtfs"):
        fs.append(finding("MAP-ISO-004", "BLOCK", "transit travel times are computed from a GTFS feed (provider gtfs, --gtfs FEED); the routing services do walk, bike and drive"
                          if mode == "transit" else "provider gtfs computes transit only; use valhalla or ors for walk, bike and drive"))
    if provider == "valhalla":
        lim = VALHALLA_MAX_MINUTES if own_server else FOSSGIS_MAX_MINUTES
        if minutes[-1] > lim:
            fs.append(finding("MAP-ISO-004", "BLOCK", f"{'Valhalla' if own_server else 'The shared FOSSGIS Valhalla server'} draws bands up to {lim} minutes; "
                              f"the largest asked is {minutes[-1]}" + ("" if own_server else ". Openrouteservice also stops at 60; a longer band needs "
                              "your own Valhalla server (valhalla_url=), which this plugin lets draw up to 120") + ("" if own_server else LONGEST_BAND_NOTE)))
        if not own_server:
            # 0.23.0: the default router; the plugin keeps to its terms by itself (one request a second, the origin cap, the credit), so there
            # is nothing to acknowledge. terms_acknowledged is kept for older callers.
            fs.append(finding("MAP-ISO-001", "INFO", "the FOSSGIS Valhalla server is a free community server, and this run keeps to its terms: " + VALHALLA_TERMS))
            if len(origins) > PUBLIC_VALHALLA_MAX_ORIGINS:
                fs.append(finding("MAP-ISO-002", "BLOCK", f"{len(origins)} origins is more than the {PUBLIC_VALHALLA_MAX_ORIGINS} a run sends to the shared FOSSGIS server; "
                                  "use your own openrouteservice key (provider ors) or your own Valhalla server (--valhalla-url), or split the list", len(origins)))
    if provider == "ors":
        if minutes[-1] > ORS_MAX_MINUTES:
            fs.append(finding("MAP-ISO-004", "BLOCK", f"openrouteservice draws bands up to {ORS_MAX_MINUTES} minutes; the largest asked is {minutes[-1]}. "
                              "The shared Valhalla server stops at 60 too; a longer band needs your own Valhalla server (valhalla_url=, up to 120)" + LONGEST_BAND_NOTE))
        if len(minutes) > ORS_MAX_RANGES:
            fs.append(finding("MAP-ISO-004", "BLOCK", f"openrouteservice takes at most {ORS_MAX_RANGES} bands a request"))
        if len(origins) > ORS_MAX_ORIGINS:
            fs.append(finding("MAP-ISO-002", "BLOCK", f"{len(origins)} origins is more than {ORS_MAX_ORIGINS} a run (the free plan allows 500 requests a day)", len(origins)))
        if not credential:
            fs.append(finding("MAP-ISO-008", "BLOCK", "openrouteservice needs your own key: register it with map-credentials (add ors --host api.heigit.org "
                              "--inject header:Authorization) and pass credential cred:ors. Never paste the key into the chat"))
    if provider == "geoapify":
        if minutes[-1] > GEOAPIFY_MAX_MINUTES:
            fs.append(finding("MAP-ISO-004", "BLOCK", f"Geoapify isolines are drawn here up to {GEOAPIFY_MAX_MINUTES} minutes; the largest asked is {minutes[-1]}"
                              + LONGEST_BAND_NOTE))
        if len(origins) > GEOAPIFY_MAX_ORIGINS:
            fs.append(finding("MAP-ISO-002", "BLOCK", f"{len(origins)} origins is more than {GEOAPIFY_MAX_ORIGINS} a run with Geoapify (each band of each origin "
                              "is a request, against the plan's daily credits)", len(origins)))
    if provider == "gtfs":
        if not gtfs_path:
            fs.append(finding("MAP-ISO-004", "BLOCK", "transit travel times need the agency's GTFS feed (--gtfs FEED.zip)"))
        if minutes[-1] > MAX_TRANSIT_MINUTES:
            fs.append(finding("MAP-ISO-004", "BLOCK", f"transit bands go up to {MAX_TRANSIT_MINUTES} minutes; the largest asked is {minutes[-1]}"))
    return fs


# ---------------------------------------------------------------------------------------------------------------- the services
def user_agent() -> str:
    import ogc_http as oh
    return oh.default_user_agent().replace("read-only map data client", "read-only map data client; isochrones")


def make_http(**kw):
    import ogc_http as oh
    kw.setdefault("user_agent", user_agent())
    return oh.SafeHTTP(limits=LIMITS, **kw)


class Pacer:
    def __init__(self, interval: float, sleep=time.sleep, clock=time.monotonic):
        self.interval, self.sleep, self.clock, self.last = interval, sleep, clock, None

    def wait(self):
        if self.last is not None:
            gap = self.interval - (self.clock() - self.last)
            if gap > 0:
                self.sleep(gap)
        self.last = self.clock()


def _polygonal(geojson_geom):
    from shapely.geometry import shape
    g = shape(geojson_geom)
    if g.geom_type in ("LineString", "MultiLineString"):            # Valhalla returns lines when polygons=false; close them
        from shapely.geometry import MultiPolygon, Polygon
        rings = [g] if g.geom_type == "LineString" else list(g.geoms)
        polys = [Polygon(r.coords) for r in rings if len(r.coords) >= 4]
        g = MultiPolygon(polys) if len(polys) > 1 else (polys[0] if polys else None)
    if g is not None and not g.is_valid:
        g = g.buffer(0)
    return g


def valhalla_reason(body) -> str | None:
    """Valhalla's error code and text from a refused request's answer ({"error_code":151,"error":"Exceeded max time: 60"}), or None."""
    try:
        d = json.loads(str(body or "")[str(body or "").index("{"):])
    except (ValueError, TypeError):
        return None
    if isinstance(d, dict) and d.get("error"):
        return f"{d.get('error')} (error {d.get('error_code')})"
    return None


def valhalla_one(http, origin: dict, mode: str, minutes: list[int], url: str = VALHALLA_URL) -> dict:
    """{minutes: geometry} for one origin; contours are asked four at a time (the server's limit)."""
    import ogc_http as oh
    out = {}
    for i in range(0, len(minutes), VALHALLA_MAX_CONTOURS):
        chunk = minutes[i:i + VALHALLA_MAX_CONTOURS]
        q = {"locations": [{"lat": origin["lat"], "lon": origin["lon"]}], "costing": VALHALLA_COSTING[mode],
             "contours": [{"time": m} for m in chunk], "polygons": True, "denoise": 0.5, "generalize": 25}
        try:
            r = http.get(url, params={"json": json.dumps(q, separators=(",", ":"))}, expect="json")
        except oh.ServiceError as ex:
            msg = str(ex)
            if getattr(ex, "status", None) == 400:
                # 5.23.4 (run day 10, item 28): every 400 was said as "no road near it"; Valhalla's own error says which (151: past the
                # server's time limit; 171: no road near the point)
                why = valhalla_reason(getattr(ex, "body", None) or msg)
                if why and "171" not in why and "no suitable edges" not in why.lower():
                    raise IsoError(f"Valhalla refused the request for {origin['name']}: {why}")
                raise IsoError(f"Valhalla could not route from {origin['name']} ({origin['lon']}, {origin['lat']}): no road or path near it")
            raise IsoError(f"Valhalla answered with an error for {origin['name']}: {msg[:200]}")
        doc = json.loads(r.content)
        for f in doc.get("features", []):
            m = int(round(float((f.get("properties") or {}).get("contour", 0))))
            g = _polygonal(f.get("geometry")) if f.get("geometry") else None
            if g is not None and not g.is_empty:
                out[m] = g
    return out


def post_json(url: str, body: dict, cred, *, transport=None, resolver=socket.getaddrinfo, timeout_s: float = 90.0, max_bytes: int = 20_000_000,
              pin: bool = True, audit: list | None = None) -> bytes:
    """A JSON POST to openrouteservice's isochrone endpoints, the credential added at send time. 1.3.0 (R1-REQ): sent through SafeHTTP.request as a
    declared request of the built-in system `openrouteservice` (scripts/declared.py): public addresses only, the checked address connected to,
    no redirect followed, bytes and time capped, the key masked in anything the service echoes, an audit entry with the body's size and hash and
    a redacted copy of the JSON. Never retried, as before (the run paces the origins itself)."""
    import declared as dcl
    import ogc_http as oh
    if url not in POST_ALLOWED:
        raise oh.Refusal("isochrones POST to openrouteservice's isochrone endpoints only; every other request is a GET", "MAP-SVC-002")
    if cred is not None and cred.host != ORS_HOST:
        raise oh.Refusal(f"the credential is registered for {cred.host}, not {ORS_HOST}", "MAP-CRED-013")
    http = oh.SafeHTTP(transport=transport, resolver=resolver, limits={"timeout_s": timeout_s, "max_bytes": max_bytes, "retries": 0}, user_agent=user_agent(),
                       pin=pin, auth=cred)
    base = dcl.BUILTIN["openrouteservice"]
    system = dcl.System(base.name, base.host, [dcl.Declared(d.method, d.path, body=d.body, idempotent=False, changes=False, note=d.note) for d in base.requests],
                        kind=base.kind)
    sent = len(json.dumps(body, separators=(",", ":")).encode("utf-8"))
    try:
        r = http.request("POST", url, system=system, json=body, headers={"Accept": "application/geo+json, application/json"})
    except oh.Refusal:
        raise
    except oh.ServiceError as ex:
        if audit is not None:
            audit += [dict(c, sent_bytes=sent) for c in http.audit.calls]
        st = ex.status
        if st in (401, 403) or ex.rule == "MAP-CRED-008":
            raise oh.ServiceError(f"openrouteservice refused the key ({st}); check it with map-credentials check ors", "MAP-SVC-018", auth=True, status=st) from None
        if st == 429:
            raise oh.ServiceError("openrouteservice says the plan's request limit is reached (429); wait, or ask for fewer origins", "MAP-SVC-013", status=st) from None
        if st in (301, 302, 303, 307, 308) or ex.rule == "MAP-CRED-005":
            raise oh.ServiceError("openrouteservice redirected the request, which is not followed", "MAP-SVC-020", status=st) from None
        if st is not None and st >= 400:
            msg = str(ex).split(": ", 1)[-1] if ": " in str(ex) else ""
            raise oh.ServiceError(f"openrouteservice answered {st}: {oh.untrusted(msg, 160)}", "MAP-SVC-013", status=st) from None
        if "did not answer" in str(ex):
            raise oh.ServiceError(f"openrouteservice did not answer within {timeout_s:.0f} seconds", "MAP-SVC-010") from None
        raise
    if audit is not None:
        audit += [dict(c, sent_bytes=sent) for c in http.audit.calls]
    return r.content


def ors_one(origin: dict, mode: str, minutes: list[int], cred, *, transport=None, resolver=socket.getaddrinfo, pin=True, audit=None) -> dict:
    import ogc_http as oh
    url = ORS_URL.format(profile=ORS_PROFILE[mode])
    body = {"locations": [[origin["lon"], origin["lat"]]], "range": [m * 60 for m in minutes], "range_type": "time", "smoothing": 25}
    try:
        raw = post_json(url, body, cred, transport=transport, resolver=resolver, pin=pin, audit=audit)
    except oh.ServiceError as ex:
        if getattr(ex, "status", None) == 404 or "2010" in str(ex) or "routable point" in str(ex).lower():
            raise IsoError(f"openrouteservice could not route from {origin['name']}: no road or path near it")
        raise
    doc = json.loads(raw)
    out = {}
    for f in doc.get("features", []):
        m = int(round(float((f.get("properties") or {}).get("value", 0)) / 60))
        g = _polygonal(f.get("geometry")) if f.get("geometry") else None
        if g is not None and not g.is_empty:
            out[m] = g
    return out


def geoapify_credential(credential: str | None = None, store=None):
    import credentials as cr
    try:
        return cr.resolve(credential or "cred:geoapify", store=store, host=GEOAPIFY_HOST)
    except cr.CredentialError as ex:
        fs = getattr(ex, "findings", None) or [finding("MAP-ISO-008", "BLOCK", str(ex))]
        raise IsoRefused([dict(f, message=f["message"] + " (Geoapify: map-credentials add geoapify --host api.geoapify.com --inject query:apiKey; never "
                                "paste the key into the chat)") for f in fs]) from None


def geoapify_one(http, origin: dict, mode: str, minutes: list[int], cred, pace, sleep=time.sleep) -> dict:
    """{minutes: geometry} for one origin from Geoapify's isoline API, a GET a band (type=time, range in seconds). A long isoline is answered
    as pending with an id; it is read again by the id, once a second, up to GEOAPIFY_POLLS times."""
    import ogc_http as oh
    out = {}
    for m in minutes:
        params = {"lat": f"{origin['lat']:.6f}", "lon": f"{origin['lon']:.6f}", "type": "time", "mode": GEOAPIFY_MODE[mode], "range": str(m * 60)}
        doc = None
        for _i in range(GEOAPIFY_POLLS + 1):
            pace.wait()
            try:
                r = http.get(GEOAPIFY_URL, params, expect="json", auth=cred)
            except oh.ServiceError as ex:
                st = getattr(ex, "status", None)
                if st in (401, 403):
                    raise IsoRefused([finding("MAP-ISO-008", "BLOCK", f"Geoapify refused the key ({st}); check it with map-credentials check geoapify")]) from None
                if st == 429:
                    raise IsoError(f"Geoapify says the plan's limit is reached (429) at {origin['name']}; run the same command later")
                raise IsoError(f"Geoapify could not route from {origin['name']} ({m} min): {str(ex)[:200]}")
            doc = json.loads(r.content) or {}
            if doc.get("features") or not doc.get("id"):
                break
            params = {"id": str(doc["id"])}             # pending: read again by its id
            sleep(1.0)
        feats = (doc or {}).get("features") or []
        if not feats:
            raise IsoError(f"Geoapify returned no isoline from {origin['name']} for {m} min" + (" (still pending)" if (doc or {}).get("id") else ""))
        from shapely.ops import unary_union
        gs = [g for g in (_polygonal(f.get("geometry")) for f in feats if f.get("geometry")) if g is not None and not g.is_empty]
        if gs:
            out[m] = unary_union(gs)
    return out


ORS_429_WAITS = (62.0, 62.0)      # 5.25.7 (run 16, item 48.5): the free plan's per-minute limit, waited out twice before the run pauses


def _ors_paced(call, sleep=time.sleep):
    """An openrouteservice request that, on 429 (the plan's per-minute limit), waits a minute and asks again (twice); then IsoPaused."""
    import ogc_http as oh
    for wait in (*ORS_429_WAITS, None):
        try:
            return call()
        except oh.ServiceError as ex:
            if getattr(ex, "status", None) != 429:
                raise
            if wait is None:
                raise IsoPaused("openrouteservice still says the plan's request limit is reached (429) after two one-minute waits; the origins "
                                "already in are kept: run the same command again later (the daily limit resets at midnight UTC)") from None
            sleep(wait)


ORS_LOCATIONS_PER_REQUEST = 5      # 5.21.5 (run day 3 TODO, item 8): openrouteservice takes up to five locations in one isochrones request


def ors_many(origins: list[dict], mode: str, minutes: list[int], cred, *, transport=None, resolver=socket.getaddrinfo, pin=True, audit=None) -> list[dict]:
    """Up to five origins in one request: [bands per origin], in the order given (each feature's group_index names its location). An origin
    the router cannot reach fails the request; the caller then asks for that batch one origin at a time."""
    if len(origins) == 1:
        return [ors_one(origins[0], mode, minutes, cred, transport=transport, resolver=resolver, pin=pin, audit=audit)]
    import ogc_http as oh
    url = ORS_URL.format(profile=ORS_PROFILE[mode])
    body = {"locations": [[o["lon"], o["lat"]] for o in origins], "range": [m * 60 for m in minutes], "range_type": "time", "smoothing": 25}
    try:
        raw = post_json(url, body, cred, transport=transport, resolver=resolver, pin=pin, audit=audit)
    except oh.ServiceError as ex:
        if getattr(ex, "status", None) == 404 or "2010" in str(ex) or "routable point" in str(ex).lower():
            raise IsoError("openrouteservice could not route from one of the batch's origins")
        raise
    out: list[dict] = [{} for _ in origins]
    for f in json.loads(raw).get("features", []):
        pr = f.get("properties") or {}
        gi = int(pr.get("group_index", 0) or 0)
        m = int(round(float(pr.get("value", 0)) / 60))
        g = _polygonal(f.get("geometry")) if f.get("geometry") else None
        if 0 <= gi < len(out) and g is not None and not g.is_empty:
            out[gi][m] = g
    return out


# ---------------------------------------------------------------------------------------------------------------- transit (GTFS)
def _secs(t: str) -> int | None:
    try:
        h, m, s = (int(x) for x in t.strip().split(":"))
        return h * 3600 + m * 60 + s
    except (ValueError, AttributeError):
        return None


def active_services(feed, date: dt.date) -> set:
    day = date.strftime("%Y%m%d")
    wd = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")[date.weekday()]
    on = {r["service_id"] for r in feed.table("calendar.txt") if r.get("start_date", "") <= day <= r.get("end_date", "") and r.get(wd) == "1"}
    for r in feed.table("calendar_dates.txt"):
        if r.get("date") == day:
            (on.add if r.get("exception_type") == "1" else on.discard)(r.get("service_id"))
    return on


def _metric_points(lonlats: dict):
    """{id: (lon, lat)} -> ({id: (x, y)} in a local azimuthal equidistant projection, the transformer)."""
    lons = [p[0] for p in lonlats.values()]
    lats = [p[1] for p in lonlats.values()]
    lon0, lat0 = statistics.median(lons), statistics.median(lats)
    tf = gk.transformer(WGS84, f"+proj=aeqd +lat_0={lat0} +lon_0={lon0} +datum=WGS84 +units=m")
    xs, ys = tf.transform(lons, lats)
    return {k: (x, y) for k, x, y in zip(lonlats, xs, ys, strict=True)}, tf


class Timetable:
    """The connections of one service day within a time window: (dep, arr, from_stop, to_stop, trip), sorted by departure."""

    def __init__(self, feed, date: dt.date, t_from: int, t_to: int):
        self.feed = feed
        services = active_services(feed, date)
        # 5.25.16 (run 23, item 68): a service day runs past midnight. A trip leaving at 00:30 on Wednesday is written 24:30 on Tuesday's
        # service, and one after midnight of a 23:30 start is on Thursday's: only the day itself was read, so night reach came out as walking.
        near = {0: services}
        if t_from < NIGHT_END_S:
            near[-DAY_S] = active_services(feed, date - dt.timedelta(days=1))
        if t_to > DAY_S:
            near[DAY_S] = active_services(feed, date + dt.timedelta(days=1))
        trips: dict = {}
        for r in feed.rows("trips.txt", ("trip_id", "service_id", "route_id")):
            offs = [o for o, on in near.items() if r.get("service_id") in on]
            if offs:
                trips[r["trip_id"]] = offs
        self.trips_in_service = sum(1 for offs in trips.values() if 0 in offs)
        freq = defaultdict(list)
        for r in feed.rows("frequencies.txt", ("trip_id", "start_time", "end_time", "headway_secs")):
            a, b = _secs(r.get("start_time", "")), _secs(r.get("end_time", ""))
            if r.get("trip_id") in trips and a is not None and b is not None and str(r.get("headway_secs", "")).isdigit():
                freq[r["trip_id"]].append((a, b, int(r["headway_secs"])))
        seq = defaultdict(list)
        for r in feed.rows("stop_times.txt", ("trip_id", "arrival_time", "departure_time", "stop_id", "stop_sequence")):
            tid = r.get("trip_id")
            if tid not in trips:
                continue
            a, d = _secs(r.get("arrival_time", "")), _secs(r.get("departure_time", ""))
            if a is None and d is None:
                continue
            try:
                n = int(float(r.get("stop_sequence", "0")))
            except ValueError:
                continue
            seq[tid].append((n, a if a is not None else d, d if d is not None else a, r.get("stop_id", "")))
        conns = []
        for tid, s in seq.items():
            s.sort()
            runs = [(0, tid)]
            if tid in freq:                                    # frequency-based trip: one run per headway, the stop times as offsets
                base = s[0][2]
                runs = [(start - base + k * h, f"{tid}@{start + k * h}") for (start, end, h) in freq[tid] for k in range(max(0, (end - start) // h) + 1)]
            for off, rid in [(off + day, f"{rid}~{day}" if day else rid) for off, rid in runs for day in trips[tid]]:
                for (_, _, dep, frm), (_, arr, _, to) in zip(s, s[1:]):
                    d0, a0 = dep + off, arr + off
                    if t_from <= d0 and a0 <= t_to and a0 >= d0:
                        conns.append((d0, a0, frm, to, rid))
        conns.sort()
        self.connections = conns
        self.departs = [c[0] for c in conns]
        self.stops_used = {c[2] for c in conns} | {c[3] for c in conns}


def footpaths(feed, stop_xy: dict) -> dict:
    """stop_id -> [(stop_id, seconds)]: stops within TRANSFER_M of each other, and every pair transfers.txt names (its min_transfer_time if given)."""
    from shapely import STRtree
    from shapely.geometry import Point
    ids = list(stop_xy)
    pts = [Point(*stop_xy[i]) for i in ids]
    tree = STRtree(pts)
    out = defaultdict(list)
    for i, p in enumerate(pts):
        for j in tree.query(p.buffer(TRANSFER_M)):
            if j != i:
                d = p.distance(pts[j])
                if d <= TRANSFER_M:
                    out[ids[i]].append((ids[int(j)], int(d * DETOUR / WALK_MPS)))
    for r in feed.table("transfers.txt"):
        a, b = r.get("from_stop_id"), r.get("to_stop_id")
        if a in stop_xy and b in stop_xy and a != b and r.get("transfer_type") != "3":
            t = int(r["min_transfer_time"]) if str(r.get("min_transfer_time", "")).isdigit() else int(math.dist(stop_xy[a], stop_xy[b]) * DETOUR / WALK_MPS)
            out[a].append((b, t))
    return out


def scan(tt: Timetable, access: dict, foot: dict, t0: int, budget: int) -> dict:
    """Connection scan: earliest arrival (seconds) at each stop, from {stop: arrival} reached on foot, within t0 + budget."""
    INF = float("inf")
    arr = defaultdict(lambda: INF)
    for s, a in access.items():
        arr[s] = min(arr[s], a)
        for f, w in foot.get(s, ()):
            arr[f] = min(arr[f], a + w)
    on_trip = set()
    limit = t0 + budget
    for dep, a, frm, to, trip in itertools.islice(tt.connections, bisect.bisect_left(tt.departs, t0), None):
        if dep > limit:
            break
        if trip in on_trip or arr[frm] <= dep:
            on_trip.add(trip)
            if a < arr[to]:
                arr[to] = a
                for f, w in foot.get(to, ()):
                    if a + w < arr[f]:
                        arr[f] = a + w
    return {s: v for s, v in arr.items() if v <= limit}


def transit_one(feed, tt: Timetable, stop_xy: dict, foot: dict, tf, origin: dict, minutes: list[int], departures: list[int]) -> tuple[dict, dict]:
    """{minutes: geometry (WGS84)} and a summary, for one origin. With several departures, a stop's travel time is the median over them."""
    import numpy as np
    import shapely
    from shapely.geometry import Point
    from shapely.ops import unary_union
    budget = minutes[-1] * 60
    ox, oy = tf.transform(origin["lon"], origin["lat"])
    reach_m = budget * WALK_MPS / DETOUR
    access_d = {s: math.dist((ox, oy), xy) for s, xy in stop_xy.items()}
    access_d = {s: d for s, d in access_d.items() if d <= reach_m}
    per_stop = defaultdict(list)
    for t0 in departures:
        access = {s: t0 + int(d * DETOUR / WALK_MPS) for s, d in access_d.items()}
        for s, a in scan(tt, access, foot, t0, budget).items():
            per_stop[s].append(a - t0)
    n = len(departures)
    travel = {}
    for s, v in per_stop.items():                               # a stop reached on only some departures counts as unreached on the others
        v = sorted(v) + [float("inf")] * (n - len(v))
        med = statistics.median(v)
        if med != float("inf"):
            travel[s] = med
    inv = tf.transform
    out = {}
    for m in minutes:
        T = m * 60
        circles = [Point(ox, oy).buffer(T * WALK_MPS / DETOUR, 24)]
        for s, t in travel.items():
            left = T - t
            if left > 0:
                circles.append(Point(*stop_xy[s]).buffer(left * WALK_MPS / DETOUR, 16))
        out[m] = shapely.transform(unary_union(circles), lambda xy: np.column_stack(inv(xy[:, 0], xy[:, 1], direction="INVERSE")))
    rode = sum(1 for s, t in travel.items() if access_d.get(s, float("inf")) * DETOUR / WALK_MPS > t + 1)
    return out, {"stops_reached": len(travel), "stops_by_vehicle": rode}


def depart_times(depart) -> list[int]:
    """5.25.16 (run 23, item 68): the departure times asked for, in seconds: one (08:00), several (08:00,23:00) or a run of hours (00:00-23:00)."""
    out: list = []
    for part in str(depart).split(","):
        ends = [_secs(x.strip() + (":00" if x.count(":") == 1 else "")) for x in part.split("-")]
        if None in ends or len(ends) > 2 or max(ends) >= NIGHT_END_S + DAY_S:
            raise IsoError("--depart takes HH:MM (24-hour), e.g. 08:00; several as 08:00,23:00; every hour of a run as 05:00-23:00")
        out += [ends[0]] if len(ends) == 1 else range(ends[0], ends[1] + 1, 3600)
    out = list(dict.fromkeys(out))
    if not out or len(out) > MAX_DEPARTS:
        raise IsoError(f"--depart takes 1 to {MAX_DEPARTS} departure times a run, not {len(out)}")
    return out


def transit_setup(gtfs_path, date: dt.date | None, depart: str, window: int, step: int, minutes: list[int]):
    import gtfs
    feed = gtfs.open_feed(gtfs_path)
    fs = []
    if date is None:
        date = dt.date.today()
    start, end, _ = feed.validity()
    day = date.strftime("%Y%m%d")
    if (start and day < start) or (end and day > end):
        raise IsoRefused([finding("MAP-ISO-005", "BLOCK", f"{date.isoformat()} is outside the feed's service dates ({start} to {end}); pick a date inside them")])
    starts = depart_times(depart)
    departures = [list(range(t0, t0 + window * 60 + 1, max(step, 1) * 60)) if window > 0 else [t0] for t0 in starts]
    tt = Timetable(feed, date, min(starts), max(d[-1] for d in departures) + minutes[-1] * 60)
    if not tt.connections:
        raise IsoRefused([finding("MAP-ISO-005", "BLOCK", f"no trips run on {date.isoformat()} ({date.strftime('%A')}) between {depart} and "
                                  f"{minutes[-1]} minutes later in this feed; pick a service day and time")])
    stops = feed.stops()
    lonlat = {s: (float(stops[s]["stop_lon"]), float(stops[s]["stop_lat"])) for s in tt.stops_used if s in stops and gtfs._coord_ok(stops[s])}
    stop_xy, tf = _metric_points(lonlat)
    foot = footpaths(feed, stop_xy)
    d0 = departures[0]
    how = f"median of {len(d0)} departures every {step} min from {_hhmm(d0[0])} to {_hhmm(d0[-1])}" if len(d0) > 1 else f"one departure at {_hhmm(d0[0])}"
    if len(departures) > 1:
        how = (f"{len(departures)} times of day ({', '.join(_hhmm(d[0]) for d in departures)}), each "
               + (f"the median of {len(d0)} departures every {step} min over {window} min" if len(d0) > 1 else "one departure"))
    fs.append(finding("MAP-ISO-006", "INFO", f"transit travel times from the timetable on {date.isoformat()}, {how}; walking at {WALK_MPS * 3.6:.1f} km/h over straight-line "
                      f"distance x {DETOUR} (not the street network); transfers within {TRANSFER_M} m", {"date": date.isoformat(), "departures": [_hhmm(d) for ds in departures for d in ds]}))
    return feed, tt, stop_xy, foot, tf, departures, date, fs


def _hhmm(s: int) -> str:
    return f"{s // 3600:02d}:{s % 3600 // 60:02d}"


# ---------------------------------------------------------------------------------------------------------------- bands
def to_frame(results: list[tuple[dict, dict]], minutes: list[int], mode: str, provider: str, *, dissolve: bool = False, nested: bool = False, extra: dict | None = None):
    """[(origin, {minutes: geometry})] -> GeoDataFrame of bands (rings unless nested), one per origin and band, or per band when dissolved."""
    import geopandas as gpd
    from shapely.ops import unary_union
    groups = [({"id": "all origins", "name": f"{len(results)} origins"}, {m: unary_union([r[m] for _, r in results if m in r]) for m in minutes})] if dissolve else results
    rows, geoms = [], []
    for origin, bands in groups:
        prev = None
        lo = 0
        for i, m in enumerate(minutes):
            g = bands.get(m)
            if g is None or g.is_empty:
                lo = m
                continue
            whole = g if prev is None else unary_union([g, prev])          # a band always holds the smaller ones (providers can disagree at edges)
            shape = whole if (nested or prev is None) else whole.difference(prev)
            if not shape.is_empty:
                rows.append({"origin": origin["id"], "mode": mode, "minutes": m, "band": band_label(0 if nested else lo, m), "band_index": i, "provider": provider, **(extra or {})})
                geoms.append(shape.buffer(0) if not shape.is_valid else shape)
            prev, lo = whole, m
    return gpd.GeoDataFrame(rows, geometry=geoms, crs=WGS84)


# ---------------------------------------------------------------------------------------------------------------- the run
def run(origins: list[dict], mode: str, minutes, provider: str = "valhalla", *, terms_acknowledged: bool = False, valhalla_url: str | None = None,
        credential: str | None = None, gtfs_path=None, date: dt.date | None = None, depart: str = "08:00", window: int = 0, step: int = 10,
        dissolve: bool = False, nested: bool = False, http=None, transport=None, resolver=socket.getaddrinfo, sleep=time.sleep, clock=time.monotonic,
        pin: bool = True, store=None):
    """-> (GeoDataFrame of bands, report dict). Raises IsoRefused on a BLOCK."""
    minutes = parse_minutes(minutes)
    own = bool(valhalla_url)
    fs = gate(provider, mode, minutes, origins, terms_acknowledged=terms_acknowledged, own_server=own, gtfs_path=gtfs_path, credential=credential)
    if any(f["severity"] == "BLOCK" for f in fs):
        raise IsoRefused([f for f in fs if f["severity"] == "BLOCK"])
    results, skipped, audit = [], [], []
    endpoint, attribution, extra, summary, feed_pub = None, None, {}, {}, None
    by_depart: list = []
    if provider == "valhalla":
        url = valhalla_url or VALHALLA_URL
        if own and not url.rstrip("/").endswith("/isochrone"):
            url = url.rstrip("/") + "/isochrone"
        h = http or make_http(transport=transport, resolver=resolver, sleep=sleep, clock=clock, pin=pin)
        pace = Pacer(0 if own else PUBLIC_VALHALLA_INTERVAL_S, sleep, clock)
        for o in origins:
            pace.wait()
            try:
                results.append((o, valhalla_one(h, o, mode, minutes, url)))
            except IsoError as ex:
                skipped.append({"origin": o["id"], "why": str(ex)})
        audit = list(h.audit.calls)
        endpoint, attribution = url, ATTRIBUTION["valhalla-own" if own else "valhalla"]
    elif provider == "ors":
        import credentials as cr
        try:
            cred = cr.resolve(credential, store=store, host=ORS_HOST)
        except cr.CredentialError as ex:
            raise IsoRefused(ex.findings if hasattr(ex, "findings") else [finding("MAP-ISO-008", "BLOCK", str(ex))])
        pace = Pacer(ORS_INTERVAL_S, sleep, clock)
        for i0 in range(0, len(origins), ORS_LOCATIONS_PER_REQUEST):
            batch = origins[i0:i0 + ORS_LOCATIONS_PER_REQUEST]
            pace.wait()
            try:
                results += list(zip(batch, _ors_paced(lambda: ors_many(batch, mode, minutes, cred, transport=transport, resolver=resolver, pin=pin,
                                                                       audit=audit), sleep)))
                continue
            except IsoPaused:
                raise
            except IsoError as ex:
                if len(batch) == 1:
                    skipped.append({"origin": batch[0]["id"], "why": str(ex)})
                    continue
            for o in batch:                              # one origin of the batch cannot be routed: the batch is asked one by one
                pace.wait()
                try:
                    results.append((o, _ors_paced(lambda: ors_one(o, mode, minutes, cred, transport=transport, resolver=resolver, pin=pin, audit=audit),
                                                  sleep)))
                except IsoPaused:
                    raise
                except IsoError as ex:
                    skipped.append({"origin": o["id"], "why": str(ex)})
        endpoint, attribution = ORS_URL.format(profile=ORS_PROFILE[mode]), ATTRIBUTION["ors"]
        del cred
    elif provider == "geoapify":
        cred = geoapify_credential(credential, store)
        h = http or make_http(transport=transport, resolver=resolver, sleep=sleep, clock=clock, pin=pin)
        pace = Pacer(GEOAPIFY_INTERVAL_S, sleep, clock)
        for o in origins:
            try:
                results.append((o, geoapify_one(h, o, mode, minutes, cred, pace, sleep)))
            except IsoError as ex:
                skipped.append({"origin": o["id"], "why": str(ex)})
        audit = list(h.audit.calls)
        endpoint, attribution = GEOAPIFY_URL, ATTRIBUTION["geoapify"]
        del cred
    else:
        feed, tt, stop_xy, foot, tf, departures, date, tfs = transit_setup(gtfs_path, date, depart, window, step, minutes)
        fs += tfs
        fi = (feed.table("feed_info.txt") or [{}])[0]
        by_depart = []
        for deps in departures:
            at, here = _hhmm(deps[0]), []
            for o in origins:
                bands, s = transit_one(feed, tt, stop_xy, foot, tf, o, minutes, deps)
                here.append((o, bands))
                summary[o["id"] if len(departures) == 1 else f"{o['id']} {at}"] = s
                if s["stops_by_vehicle"] == 0:
                    fs.append(finding("MAP-ISO-003", "WARN", f"from {o['name']} no stop is reached by vehicle within {minutes[-1]} min on {date.isoformat()} at {at}; "
                                      "the area is walking only (no service nearby, or none at that time)", o["id"]))
            by_depart.append((at, here))
        results = [x for _, here in by_depart for x in here]
        endpoint = str(Path(gtfs_path).name)
        attribution = f"Transit times from {fi.get('feed_publisher_name') or 'the agency'} GTFS" + (f" ({fi.get('feed_version')})" if fi.get("feed_version") else "")
        # 5.25.13 (run 20, issue 58-22): the layer's source named "the agency's GTFS feed" beside a credit naming SBB, so the note said
        # the feed twice; the feed's publisher names the source too
        depart = ", ".join(at for at, _ in by_depart)
        extra = {"date": date.isoformat(), "depart": by_depart[0][0]}
        feed_pub = fi.get("feed_publisher_name")
    for s in skipped:
        fs.append(finding("MAP-ISO-007", "WARN", s["why"], s["origin"]))
    if not results:
        raise IsoRefused([finding("MAP-ISO-003", "BLOCK", "no origin gave a travel-time area: " + "; ".join(s["why"] for s in skipped)[:400])])
    def grouped(results):                              # 5.11.0 (B2): an area's edge points joined back into one area per band
        if not any(o.get("group") for o, _ in results):
            return results
        from shapely.ops import unary_union
        merged, order = {}, []
        for o, bands_ in results:
            key = o.get("group") or o["id"]
            if key not in merged:
                merged[key] = ({"id": key, "name": o.get("name", key), "lon": o["lon"], "lat": o["lat"]}, {})
                order.append(key)
            for m_, gm_ in bands_.items():
                merged[key][1].setdefault(m_, []).append(gm_)
        return [(merged[k][0], {m_: unary_union(v) for m_, v in merged[k][1].items()}) for k in order]

    label = provider if provider != "valhalla" or not own else "valhalla (own server)"
    if by_depart and len(by_depart) > 1:               # 5.25.16: one set of bands a time of day, told apart by `depart`
        import geopandas as gpd
        import pandas as pd
        gdf = gpd.GeoDataFrame(pd.concat([to_frame(grouped(here), minutes, mode, label, dissolve=dissolve, nested=nested, extra={**extra, "depart": at})
                                          for at, here in by_depart], ignore_index=True), crs=WGS84)
        results = [x for _, here in by_depart for x in grouped(here)]
    else:
        results = grouped(results)
        gdf = to_frame(results, minutes, mode, label, dissolve=dissolve, nested=nested, extra=extra)
    missing = [(o["id"], m) for o, r in results for m in minutes if m not in r or r[m].is_empty]
    if missing:
        fs.append(finding("MAP-ISO-003", "WARN", f"{len(missing)} band(s) came back empty: " + ", ".join(f"{a} {m} min" for a, m in missing[:8]), missing))
    report = {"isochrone_version": 1, "provider": provider, "endpoint": endpoint, "mode": mode, "minutes": minutes, "dissolve": dissolve, "nested": nested,
              "origins": [{"id": o["id"], "lon": o["lon"], "lat": o["lat"]} for o in origins], "skipped": skipped, "features": len(gdf),
              "attribution": attribution, "terms": VALHALLA_TERMS if provider == "valhalla" and not own else None, "terms_acknowledged": bool(terms_acknowledged),
              "method": {"walk_kmh": WALK_MPS * 3.6, "detour": DETOUR, "transfer_m": TRANSFER_M} if provider == "gtfs" else {"network": "OpenStreetMap streets"},
              "transit": summary or None, **({"date": extra.get("date"), "depart": depart, "window_min": window, "step_min": step} if provider == "gtfs" else {}),
              "retrieved_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"), "audit": audit, "findings": fs}
    report["provenance"] = layer_provenance(provider, own, mode, report["retrieved_at"][:10],
                                            {**(extra or {}), **({"feed_publisher_name": feed_pub} if feed_pub else {})})
    # 5.11.0 (B3, eval HON-4): how the bands were made, said once in the small print below the map
    report["provenance"]["ops"] = [{"op": "isochrone", "method_note": method_note(provider, mode, minutes, feed_pub if provider == "gtfs" else None)}]
    if provider == "gtfs" and gtfs_path:
        # 5.25.13 (run 20, issue 58-23): a feed fetched through a library entry (opentransportdata) left its bands under "see the feed", so
        # adding them to the job warned MAP-SRC-015 fourteen times; the entry the feed came from goes with the bands, its licence with it
        ent = feed_entry(gtfs_path)
        if ent:
            report["library_ref"] = ent["entry"]
            report["provenance"]["library_ref"] = ent["entry"]
            report["provenance"]["derived_from"] = ent["entry"]
            if ent.get("attribution"):
                report["provenance"]["feed_attribution"] = ent["attribution"]
            import licences
            import ref_library as rl
            states = licences.entry_terms(next((e for e in rl.all_entries("all") if e.get("id") == ent["entry"]), None)).get("license")
            if states and states != "unknown":
                report["provenance"]["license"] = states
    return gdf, report


def feed_entry(gtfs_path) -> dict | None:
    """The library entry a GTFS file was fetched for, from the request record the library writes beside it (NAME.json with an `entry`)."""
    try:
        rq = Path(gtfs_path).with_suffix(".json")
        d = json.loads(rq.read_text(encoding="utf-8")) if rq.is_file() else {}
    except (OSError, ValueError):
        return None
    return {"entry": str(d["entry"]), "attribution": d.get("attribution")} if isinstance(d, dict) and d.get("entry") else None


# ---------------------------------------------------------------------------------------------------------------- batches (5.22.0)
BATCH_PAUSE_S = 5.0           # a pause between two batches on the shared FOSSGIS server, besides its one request a second
ORS_BATCH_ORIGINS = 20        # 5.23.4: four requests of five origins, about 15-30 s a run
CALL_BUDGET_S = 140.0         # one call stops between batches in time for a shell with a 170-180 s limit; the next call continues


def batch_cap(provider: str, own_server: bool = False) -> int | None:
    """5.22.0 (run day 6, item 18; run day 3, item 8): the origins one run sends to a provider: 25 to the shared FOSSGIS Valhalla server (the
    plugin's courtesy to it, unchanged), 200 to openrouteservice; none for the person's own server or a GTFS feed."""
    if provider == "valhalla" and not own_server:
        return PUBLIC_VALHALLA_MAX_ORIGINS
    if provider == "geoapify":
        return 25                                       # 5.25.7: a run of 25 origins (one request a band each) fits one call's time
    if provider == "ors":
        # 5.23.4 (run day 10, item 28): 200 origins in one run was 40 requests at the free plan's pace, past the data server's 140 s call (the
        # app restarted the server and the call was lost); a run is now what one call sends in time, and the next call continues
        return ORS_BATCH_ORIGINS
    return None


def _origins_key(origins: list[dict], mode: str, minutes: list[int], provider: str) -> str:
    import hashlib
    txt = f"{provider}|{mode}|{','.join(str(m) for m in minutes)}|" + ";".join(f"{o['id']}@{o['lon']:.6f},{o['lat']:.6f}" for o in origins)
    return hashlib.sha256(txt.encode("utf-8")).hexdigest()[:16]


def batches_of(origins: list[dict], size: int) -> list[list[dict]]:
    """The origins in runs of at most `size`, an area's edge points (one `group`) kept in one run where the group fits."""
    out: list[list[dict]] = []
    cur: list[dict] = []
    groups: dict = {}
    for o in origins:
        groups.setdefault(o.get("group") or o["id"], []).append(o)
    for members in groups.values():
        for i in range(0, len(members), size):
            part = members[i:i + size]
            if cur and len(cur) + len(part) > size:
                out.append(cur)
                cur = []
            cur += part
    if cur:
        out.append(cur)
    return out


def run_batched(origins: list[dict], mode: str, minutes, provider: str, out: Path, *, valhalla_url: str | None = None, dissolve: bool = False,
                nested: bool = False, time_budget_s: float | None = None, sleep=time.sleep, clock=time.monotonic, **run_kw):
    """5.22.0 (run day 6, item 18; run day 3, item 8): more origins than a provider takes in a run (25 on the shared Valhalla server), in one
    command: the origins are sent in runs of at most the cap, one after another at the server's pace, each run's bands kept beside OUT
    (<out>.batches/) as it finishes; a call stops between runs when its time is spent (CALL_BUDGET_S, or time_budget_s) and the same command
    continues; when every run is in, the bands are joined (an origin's, or with dissolve the area within N minutes of any origin) into OUT.
    -> (GeoDataFrame or None while runs remain, report: {done, batches, batches_done, origins, findings, ...})."""
    import geopandas as gpd
    import pandas as pd
    minutes_l = parse_minutes(minutes)
    own = bool(valhalla_url)
    cap = batch_cap(provider, own) or max(1, len(origins))
    runs = batches_of(origins, cap)
    out = Path(out)
    work = out.with_name(out.stem + ".batches")
    work.mkdir(parents=True, exist_ok=True)
    key = _origins_key(origins, mode, minutes_l, provider)
    state_p = work / "state.json"
    try:
        state = json.loads(state_p.read_text(encoding="utf-8"))
        if state.get("key") != key:
            state = {}
    except (OSError, ValueError):
        state = {}
    state.update({"key": key, "provider": provider, "mode": mode, "minutes": minutes_l, "origins": len(origins), "batches": len(runs), "cap": cap})
    state.setdefault("done", [])
    budget = CALL_BUDGET_S if time_budget_s is None else float(time_budget_s)
    t0 = clock()
    reports = {}
    ran = 0
    paused = None
    for i, batch in enumerate(runs):
        part = work / f"batch-{i + 1:03d}.parquet"
        if i in state["done"] and part.is_file():
            continue
        if ran and budget > 0 and clock() - t0 > budget:
            break
        if ran and not own and provider == "valhalla":
            sleep(BATCH_PAUSE_S)
        try:
            g, rep = run(batch, mode, minutes_l, provider, valhalla_url=valhalla_url, nested=True, sleep=sleep, clock=clock, **run_kw)
        except IsoPaused as ex:                          # 5.25.7 (run 16, item 48.5): a rate limit pauses the runs; it was a BLOCK
            paused = str(ex)
            break
        g = g.copy()
        g["batch"] = i + 1
        g.to_parquet(part)
        (work / f"batch-{i + 1:03d}.json").write_text(json.dumps(rep, indent=1, default=str), encoding="utf-8")
        reports[i] = rep
        state["done"] = sorted(set(state["done"]) | {i})
        state_p.write_text(json.dumps(state, indent=1), encoding="utf-8")
        ran += 1
    n_done = len([i for i in range(len(runs)) if i in state["done"] and (work / f"batch-{i + 1:03d}.parquet").is_file()])
    base = {"batches": len(runs), "batches_done": n_done, "origins": len(origins), "cap": cap, "batch_folder": str(work)}
    if n_done < len(runs):
        msg = ((paused + "; " if paused else "") + f"{n_done} of {len(runs)} runs of at most {cap} origins are in ({len(origins)} origins); run the "
               "same command again: it continues with the next run and joins the bands when all are in")
        return None, {**base, "done": False, "next": msg, "findings": [finding("MAP-ISO-010", "INFO", msg, base)]}
    frames, recs = [], []
    for i in range(len(runs)):
        frames.append(gpd.read_parquet(work / f"batch-{i + 1:03d}.parquet"))
        try:
            recs.append(reports.get(i) or json.loads((work / f"batch-{i + 1:03d}.json").read_text(encoding="utf-8")))
        except (OSError, ValueError):
            recs.append({})
    allb = gpd.GeoDataFrame(pd.concat(frames, ignore_index=True), crs=WGS84)
    from shapely.ops import unary_union
    results, index = [], {}
    for (oid, m), grp in allb.groupby(["origin", "minutes"], sort=False):
        if oid not in index:
            src = next((o for o in origins if (o.get("group") or o["id"]) == oid), {"lon": None, "lat": None, "name": oid})
            index[oid] = len(results)
            results.append(({"id": oid, "name": src.get("name", oid), "lon": src.get("lon"), "lat": src.get("lat")}, {}))
        results[index[oid]][1][int(m)] = unary_union(list(grp.geometry))
    prov_label = provider if provider != "valhalla" or not own else "valhalla (own server)"
    extra = {k: allb[k].iloc[0] for k in ("date", "depart") if k in allb.columns and len(allb)}
    gdf = to_frame(results, minutes_l, mode, prov_label, dissolve=dissolve, nested=nested, extra=extra or None)
    first = next((r for r in recs if r), {})
    fs = [f for r in recs for f in (r.get("findings") or []) if f.get("id") != "MAP-ISO-001"]
    if any(f.get("id") == "MAP-ISO-001" for r in recs for f in (r.get("findings") or [])):
        fs.insert(0, next(f for r in recs for f in (r.get("findings") or []) if f.get("id") == "MAP-ISO-001"))
    msg = (f"{len(origins)} origins were sent in {len(runs)} runs of at most {cap} (the provider's cap a run), one after another at its pace, "
           f"and their bands joined" + (" into one area per band" if dissolve else " origin by origin"))
    fs.append(finding("MAP-ISO-010", "INFO", msg, base))
    report = {**first, "origins": [{"id": o["id"], "lon": o["lon"], "lat": o["lat"]} for o in origins],
              "skipped": [s_ for r in recs for s_ in (r.get("skipped") or [])], "features": len(gdf), "dissolve": dissolve, "nested": nested,
              "audit": [c for r in recs for c in (r.get("audit") or [])], "findings": fs, **base, "done": True}
    return gdf, report


def method_note(provider: str, mode: str, minutes, operator: str | None = None) -> str:
    what = MODE_WORDS.get(str(mode).lower(), "travel times").capitalize()
    mins = ", ".join(str(m) for m in minutes)
    if provider == "gtfs":
        only = f"; only the services in the timetable of {operator}" if operator else ""      # a district another company serves looks far
        return (f"{what} modelled from the published timetable{only}, with walking at {WALK_MPS * 3.6:.1f} km/h as straight lines x {DETOUR}; "
                f"bands at {mins} min; modelled, not timed")
    return f"{what} modelled along OpenStreetMap streets by the routing service; bands at {mins} min; modelled, not timed"


MODE_WORDS = {"walk": "walk times", "pedestrian": "walk times", "bike": "bike times", "bicycle": "bike times", "drive": "drive times", "auto": "drive times",
              "transit": "transit times"}


def layer_provenance(provider: str, own: bool, mode: str, day: str, extra: dict | None = None) -> dict:
    """The `provenance:` block to copy into the map layer (0.19.0): the consolidated source line files the bands under the organization whose data
    they were made from (OpenStreetMap for Valhalla and openrouteservice), with the service in the parenthetical: "© OpenStreetMap contributors
    (walk times by Valhalla, FOSSGIS)". A GTFS isochrone is filed under the agency named in the feed."""
    what = MODE_WORDS.get(str(mode).lower(), "travel times")
    if provider == "gtfs":
        agency = (extra or {}).get("feed_publisher_name") or (extra or {}).get("agency_name")
        # 5.25.1 (run 14, i038.4): a feed with no publisher name read "from the the agency GTFS feed"
        src = f"Transit times from the {agency} GTFS feed" if agency else "Transit times from the agency's GTFS feed"
        return {"source": src, "publisher": {"name": agency or "the feed's agency", "product": "GTFS"}, "license": "see the feed",
                "retrieved_at": day}
    operator = {"valhalla": "Valhalla" if own else "Valhalla, FOSSGIS", "ors": "openrouteservice, HeiGIT", "geoapify": "Geoapify"}.get(provider, provider)
    return {"source": f"{what} by {operator} on OpenStreetMap", "publisher": {"name": operator, "product": what}, "derived_from": "osm",
            "license": "ODbL-1.0", "attribution": "© OpenStreetMap contributors", "retrieved_at": day}


def write(gdf, report: dict, out: Path) -> tuple[Path, Path]:
    import geo_io
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    geo_io.write(gdf, out, layer="isochrones" if out.suffix.lower() == ".gpkg" else None)
    rec = out.with_name(out.stem + ".isochrone.json")
    rec.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    return out, rec


def providers_info() -> list[dict]:
    return [{"provider": "valhalla", "modes": ["walk", "bike", "drive"], "key": False, "max_minutes": VALHALLA_MAX_MINUTES,
             "limits": f"public FOSSGIS server: 1 request/s, {PUBLIC_VALHALLA_MAX_ORIGINS} origins a run, kept by the plugin; --valhalla-url for your own server",
             "terms": VALHALLA_TERMS, "attribution": ATTRIBUTION["valhalla"]},
            {"provider": "ors", "modes": ["walk", "bike", "drive"], "key": "cred:ors (header Authorization, host api.heigit.org)",
             "max_minutes": ORS_MAX_MINUTES, "limits": "free plan: 20 requests/min, 500/day; up to 10 bands a request", "attribution": ATTRIBUTION["ors"]},
            {"provider": "geoapify", "modes": ["walk", "bike", "drive"], "key": "cred:geoapify (query apiKey, host api.geoapify.com; the geocoder's key)",
             "max_minutes": GEOAPIFY_MAX_MINUTES, "limits": f"free plan: 5 requests/s and daily credits; one request a band; {GEOAPIFY_MAX_ORIGINS} origins a run",
             "attribution": ATTRIBUTION["geoapify"]},
            {"provider": "gtfs", "modes": ["transit"], "key": False, "max_minutes": MAX_TRANSIT_MINUTES,
             "limits": "computed locally from the GTFS feed; walking is straight-line x 1.3 at 4.5 km/h", "attribution": "the agency's GTFS feed"}]


def main(argv=None, http=None, transport=None, resolver=socket.getaddrinfo, sleep=time.sleep) -> int:
    if argv is None:
        argv = sys.argv[1:]
    if argv and argv[0] == "providers":
        print(json.dumps(providers_info(), indent=2))
        return gc.EXIT_OK
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--in", dest="inp")
    ap.add_argument("--layer")
    ap.add_argument("--id", dest="id_field")
    ap.add_argument("--point", action="append")
    ap.add_argument("--name", action="append")
    ap.add_argument("--mode", required=True, choices=MODES)
    ap.add_argument("--minutes", required=True)
    ap.add_argument("--provider", choices=PROVIDERS)
    ap.add_argument("--terms-acknowledged", action="store_true", help=argparse.SUPPRESS)    # older callers; nothing to acknowledge for the defaults
    ap.add_argument("--valhalla-url")
    ap.add_argument("--credential")
    ap.add_argument("--gtfs")
    ap.add_argument("--date")
    ap.add_argument("--depart", default="08:00", help="transit: HH:MM; several (08:00,23:00) or a run of hours (00:00-23:00) make one file, "
                                                     "each time's bands under its own `depart` value")
    ap.add_argument("--window", type=int, default=0)
    ap.add_argument("--step", type=int, default=10)
    ap.add_argument("--dissolve", action="store_true")
    ap.add_argument("--nested", action="store_true")
    ap.add_argument("--entry", choices=("edge", "centroid", "auto"), default="auto",
                    help="where an area is entered: edge (points round its outline), centroid, or auto (5.14.0 default: edge for areas while the "
                         "edge points fit the provider's origin cap, else centroid)")
    ap.add_argument("--edge-spacing-m", type=float, default=40.0)
    ap.add_argument("--time-budget-s", type=float, help="5.22.0: with more origins than the provider takes a run, the seconds this call may spend "
                                                        "(default 140; 0 for no limit); the same command continues")
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    provider = a.provider or ("gtfs" if a.mode == "transit" else "valhalla")
    try:
        budget = edge_budget_for(provider, bool(a.valhalla_url))
        pre: list = []
        origins = read_origins(a.inp, layer=a.layer, id_field=a.id_field, points=a.point, names=a.name, entry=a.entry, edge_spacing_m=a.edge_spacing_m,
                               edge_budget=budget, notes=pre)
        date = dt.date.fromisoformat(a.date) if a.date else None
        cap = batch_cap(provider, bool(a.valhalla_url))
        if cap and len(origins) > cap:                 # 5.22.0 (run day 6, item 18): one command, runs of at most the cap, joined
            gdf, rep = run_batched(origins, a.mode, a.minutes, provider, Path(a.out), valhalla_url=a.valhalla_url, dissolve=a.dissolve,
                                   nested=a.nested, time_budget_s=a.time_budget_s, sleep=sleep, terms_acknowledged=a.terms_acknowledged,
                                   credential=a.credential, http=http, transport=transport, resolver=resolver)
            rep["findings"] = pre + list(rep.get("findings") or [])
            if gdf is None:
                print(json.dumps({"done": False, "batches": rep["batches"], "batches_done": rep["batches_done"], "next": rep["next"],
                                  "findings": rep["findings"]}, indent=2))
                return gc.EXIT_OK
            out, rec = write(gdf, rep, Path(a.out))
            print(json.dumps({"out": str(out), "record": str(rec), "features": len(gdf), "batches": rep["batches"], "attribution": rep.get("attribution"),
                              "findings": rep["findings"]}, indent=2))
            return gc.EXIT_OK
        gdf, rep = run(origins, a.mode, a.minutes, provider, terms_acknowledged=a.terms_acknowledged, valhalla_url=a.valhalla_url, credential=a.credential,
                       gtfs_path=a.gtfs, date=date, depart=a.depart, window=a.window, step=a.step, dissolve=a.dissolve, nested=a.nested, http=http,
                       transport=transport, resolver=resolver, sleep=sleep)
        rep["findings"] = pre + list(rep.get("findings") or [])
        out, rec = write(gdf, rep, Path(a.out))
        print(json.dumps({"out": str(out), "record": str(rec), "features": len(gdf), "attribution": rep["attribution"], "findings": rep["findings"]}, indent=2))
        return gc.EXIT_OK
    except IsoRefused as ex:
        print(json.dumps({"refused": ex.findings}, indent=2))
        return 4
    except (IsoError, ValueError) as ex:
        print(f"isochrone: {ex}", file=sys.stderr)
        return gc.EXIT_USAGE


if __name__ == "__main__":
    sys.exit(main())
