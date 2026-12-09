#!/usr/bin/env python3
"""trace_geo: a traceroute placed on the map (5.23.0, TODO "trace_geolocate", decision Q2 held it until a second map needed it, and the owner's instruction to build every item lifts that hold).

    trace_geo.py geolocate trace.txt [--start LON,LAT] [--lookup ripestat|ipinfo|none|FILE.csv] [--out hops.geojson]

# 5.23.0 (TODO, waiting list: trace_geolocate): what a test map did by hand. It reads the text of Windows `tracert`, Unix `traceroute` (with or
# without -n) and `mtr` (`mtr -r`/`--report-wide`, with or without -b, or `mtr --json`), places each hop, and checks each placed hop's round
# trip against the light budget.

Placing a hop, in this order:
  1. a city code in the router's name (`phn4-agw1.inet.qwest.net` is Phoenix, `ae3-xcr2.lax.cw.net` Los Angeles, `ear6.losangeles1` too):
     the operators' own codes (IATA airport codes, CLLI-style city codes and whole city names), from the table CITY_CODES;
  2. an IP lookup: RIPEstat (`maxmind-geo-lite` for the place, `network-info` for the network; open, no key) by default, ipinfo.io when asked,
     or a table of the person's own (CSV: ip or prefix, lon, lat, city, asn). A private, shared (CGNAT), loopback or link-local address is never
     sent anywhere: it is the person's own network, placed at --start when one is given;
  3. nothing: the hop stays in the list, unplaced, and the path joins the placed hops either side of it.
When a router name and the lookup disagree by more than DISAGREE_KM, the name is kept (a lookup often gives the operator's head office) and
the disagreement is reported.

The light check: a reply that came back after r ms (the hop's best time, which has the least queueing) cannot have come from further than
r / 2 x c / n from where the trace started (n = 1.468, light in fibre, about 204 km per ms). A hop placed further than that is flagged
(`light_ok: false`, MAP-NET-002): the place is wrong (an anycast address, a registry's head office) or the router answers from elsewhere. Router
and queueing delay only make the true distance shorter, so the check never flags a right place. Between two placed hops with silent hops
between them, the light-budget ellipse (`geo_ops.light_budget`) is where the packet could have gone; `budgets` lists those pairs.

The result is GeoJSON: one point per placed hop (hop, host, ip, rtt_ms, how it was placed, city, asn, light_ok) and one line through the
placed hops in order, with a report of what was placed, what was not, and why.
"""
from __future__ import annotations

import argparse
import csv
import ipaddress
import json
import math
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

C_KM_PER_MS = 299_792.458 / 1000.0
FIBRE_INDEX = 1.468
DISAGREE_KM = 500.0
SLACK_KM = 50.0                       # a city code names a metro area, and a lookup is rarely closer than this
RIPESTAT_GEO = "https://stat.ripe.net/data/maxmind-geo-lite/data.json"
RIPESTAT_NET = "https://stat.ripe.net/data/network-info/data.json"
IPINFO = "https://ipinfo.io/{ip}/json"
MAX_HOPS = 64

# Router-name city codes: code -> (lon, lat, city). IATA airport codes as operators use them, the common CLLI-style six-letter city codes,
# a few operators' own (Qwest/Lumen `phn`, Cable & Wireless/Vodafone `asb` and `ltw`) and whole city names as they appear in router names.
CITY_CODES: dict[str, tuple[float, float, str]] = {
    # North America
    "phx": (-112.07, 33.45, "Phoenix"), "phn": (-112.07, 33.45, "Phoenix"), "phnxaz": (-112.07, 33.45, "Phoenix"), "phoenix": (-112.07, 33.45, "Phoenix"),
    "lax": (-118.24, 34.05, "Los Angeles"), "losangeles": (-118.24, 34.05, "Los Angeles"), "lsanca": (-118.24, 34.05, "Los Angeles"),
    "sjc": (-121.89, 37.34, "San Jose"), "sanjose": (-121.89, 37.34, "San Jose"), "snjsca": (-121.89, 37.34, "San Jose"),
    "sfo": (-122.42, 37.77, "San Francisco"), "pao": (-122.14, 37.44, "Palo Alto"), "paloalto": (-122.14, 37.44, "Palo Alto"),
    "austin": (-97.74, 30.27, "Austin"), "sea": (-122.33, 47.61, "Seattle"), "seattle": (-122.33, 47.61, "Seattle"), "sttlwa": (-122.33, 47.61, "Seattle"),
    "pdx": (-122.68, 45.52, "Portland"), "slc": (-111.89, 40.76, "Salt Lake City"), "den": (-104.99, 39.74, "Denver"), "denver": (-104.99, 39.74, "Denver"),
    "dnvrco": (-104.99, 39.74, "Denver"), "las": (-115.14, 36.17, "Las Vegas"), "lasvegas": (-115.14, 36.17, "Las Vegas"),
    "dfw": (-96.80, 32.78, "Dallas"), "dal": (-96.80, 32.78, "Dallas"), "dallas": (-96.80, 32.78, "Dallas"), "dllstx": (-96.80, 32.78, "Dallas"),
    "hou": (-95.37, 29.76, "Houston"), "iah": (-95.37, 29.76, "Houston"), "houston": (-95.37, 29.76, "Houston"), "hstntx": (-95.37, 29.76, "Houston"),
    "kcy": (-94.58, 39.10, "Kansas City"), "mci": (-94.58, 39.10, "Kansas City"),
    "chi": (-87.63, 41.88, "Chicago"), "ord": (-87.63, 41.88, "Chicago"), "chicago": (-87.63, 41.88, "Chicago"), "chcgil": (-87.63, 41.88, "Chicago"),
    "msp": (-93.27, 44.98, "Minneapolis"), "stl": (-90.20, 38.63, "St. Louis"), "det": (-83.05, 42.33, "Detroit"), "dtw": (-83.05, 42.33, "Detroit"),
    "atl": (-84.39, 33.75, "Atlanta"), "atlanta": (-84.39, 33.75, "Atlanta"), "atlnga": (-84.39, 33.75, "Atlanta"),
    "mia": (-80.19, 25.76, "Miami"), "miami": (-80.19, 25.76, "Miami"), "miamfl": (-80.19, 25.76, "Miami"), "tpa": (-82.46, 27.95, "Tampa"),
    "clt": (-80.84, 35.23, "Charlotte"), "rdu": (-78.64, 35.78, "Raleigh"),
    "iad": (-77.49, 39.04, "Ashburn"), "ash": (-77.49, 39.04, "Ashburn"), "asb": (-77.49, 39.04, "Ashburn"), "ashburn": (-77.49, 39.04, "Ashburn"),
    "asbnva": (-77.49, 39.04, "Ashburn"), "dca": (-77.04, 38.91, "Washington"), "was": (-77.04, 38.91, "Washington"), "wdc": (-77.04, 38.91, "Washington"),
    "washington": (-77.04, 38.91, "Washington"), "washdc": (-77.04, 38.91, "Washington"),
    "nyc": (-74.01, 40.71, "New York"), "jfk": (-74.01, 40.71, "New York"), "lga": (-74.01, 40.71, "New York"), "newyork": (-74.01, 40.71, "New York"),
    "nycmny": (-74.01, 40.71, "New York"), "ewr": (-74.17, 40.74, "Newark"), "newark": (-74.17, 40.74, "Newark"),
    "phl": (-75.17, 39.95, "Philadelphia"), "bos": (-71.06, 42.36, "Boston"), "boston": (-71.06, 42.36, "Boston"), "bstnma": (-71.06, 42.36, "Boston"),
    "yyz": (-79.38, 43.65, "Toronto"), "tor": (-79.38, 43.65, "Toronto"), "toronto": (-79.38, 43.65, "Toronto"), "yul": (-73.57, 45.50, "Montreal"),
    "mtl": (-73.57, 45.50, "Montreal"), "montreal": (-73.57, 45.50, "Montreal"), "yvr": (-123.12, 49.28, "Vancouver"), "van": (-123.12, 49.28, "Vancouver"),
    "vancouver": (-123.12, 49.28, "Vancouver"), "yyc": (-114.07, 51.05, "Calgary"), "mex": (-99.13, 19.43, "Mexico City"), "qro": (-100.39, 20.59, "Queretaro"),
    # Europe
    "lon": (-0.13, 51.51, "London"), "lhr": (-0.13, 51.51, "London"), "ldn": (-0.13, 51.51, "London"), "london": (-0.13, 51.51, "London"),
    "ltw": (-0.01, 51.51, "London (Telehouse)"), "thn": (-0.01, 51.51, "London (Telehouse)"), 
    "dub": (-6.26, 53.35, "Dublin"), "dublin": (-6.26, 53.35, "Dublin"), "ams": (4.90, 52.37, "Amsterdam"), "amsterdam": (4.90, 52.37, "Amsterdam"),
    "rtm": (4.48, 51.92, "Rotterdam"), "bru": (4.35, 50.85, "Brussels"), "par": (2.35, 48.86, "Paris"), "cdg": (2.35, 48.86, "Paris"),
    "paris": (2.35, 48.86, "Paris"), "mrs": (5.37, 43.30, "Marseille"), "marseille": (5.37, 43.30, "Marseille"),
    "fra": (8.68, 50.11, "Frankfurt"), "frankfurt": (8.68, 50.11, "Frankfurt"), "ber": (13.40, 52.52, "Berlin"), "berlin": (13.40, 52.52, "Berlin"),
    "ham": (9.99, 53.55, "Hamburg"), "muc": (11.58, 48.14, "Munich"), "dus": (6.77, 51.23, "Dusseldorf"), "zrh": (8.54, 47.38, "Zurich"),
    "zurich": (8.54, 47.38, "Zurich"), "gva": (6.14, 46.20, "Geneva"), "vie": (16.37, 48.21, "Vienna"), "vienna": (16.37, 48.21, "Vienna"),
    "prg": (14.42, 50.08, "Prague"), "waw": (21.01, 52.23, "Warsaw"), "cph": (12.57, 55.68, "Copenhagen"), "sto": (18.07, 59.33, "Stockholm"),
    "arn": (18.07, 59.33, "Stockholm"), "stockholm": (18.07, 59.33, "Stockholm"), "osl": (10.75, 59.91, "Oslo"), "hel": (24.94, 60.17, "Helsinki"),
    "mad": (-3.70, 40.42, "Madrid"), "madrid": (-3.70, 40.42, "Madrid"), "bcn": (2.17, 41.39, "Barcelona"), "lis": (-9.14, 38.72, "Lisbon"),
    "mil": (9.19, 45.46, "Milan"), "mxp": (9.19, 45.46, "Milan"), "milan": (9.19, 45.46, "Milan"), "rom": (12.50, 41.90, "Rome"),
    "ath": (23.73, 37.98, "Athens"), "sof": (23.32, 42.70, "Sofia"), "buh": (26.10, 44.43, "Bucharest"), "bud": (19.04, 47.50, "Budapest"),
    "ist": (28.98, 41.01, "Istanbul"), "kbp": (30.52, 50.45, "Kyiv"), "bude": (-4.54, 50.83, "Bude"), "manchester": (-2.24, 53.48, "Manchester"),
    # Asia, Oceania, Africa, South America
    "tyo": (139.69, 35.69, "Tokyo"), "nrt": (139.69, 35.69, "Tokyo"), "hnd": (139.69, 35.69, "Tokyo"), "tokyo": (139.69, 35.69, "Tokyo"),
    "osa": (135.50, 34.69, "Osaka"), "kix": (135.50, 34.69, "Osaka"), "sel": (126.98, 37.57, "Seoul"), "icn": (126.98, 37.57, "Seoul"),
    "hkg": (114.17, 22.32, "Hong Kong"), "hongkong": (114.17, 22.32, "Hong Kong"), "tpe": (121.56, 25.03, "Taipei"),
    "sin": (103.82, 1.35, "Singapore"), "sgp": (103.82, 1.35, "Singapore"), "singapore": (103.82, 1.35, "Singapore"),
    "kul": (101.69, 3.14, "Kuala Lumpur"), "bkk": (100.50, 13.76, "Bangkok"), "cgk": (106.85, -6.21, "Jakarta"), "mnl": (120.98, 14.60, "Manila"),
    "delhi": (77.21, 28.61, "Delhi"), "bom": (72.88, 19.08, "Mumbai"), "mumbai": (72.88, 19.08, "Mumbai"), "maa": (80.27, 13.08, "Chennai"), 
    "dxb": (55.27, 25.20, "Dubai"), "dubai": (55.27, 25.20, "Dubai"), "fjr": (56.33, 25.12, "Fujairah"), "doh": (51.53, 25.29, "Doha"),
    "syd": (151.21, -33.87, "Sydney"), "sydney": (151.21, -33.87, "Sydney"), "mel": (144.96, -37.81, "Melbourne"), "per": (115.86, -31.95, "Perth"),
    "akl": (174.76, -36.85, "Auckland"), "jnb": (28.05, -26.20, "Johannesburg"), "cpt": (18.42, -33.92, "Cape Town"), 
    "lagos": (3.38, 6.52, "Lagos"), "nbo": (36.82, -1.29, "Nairobi"), "cai": (31.24, 30.04, "Cairo"), "gru": (-46.63, -23.55, "Sao Paulo"), "sao": (-46.63, -23.55, "Sao Paulo"),
    "saopaulo": (-46.63, -23.55, "Sao Paulo"), "rio": (-43.17, -22.91, "Rio de Janeiro"), "eze": (-58.38, -34.60, "Buenos Aires"),
    "bue": (-58.38, -34.60, "Buenos Aires"), "scl": (-70.67, -33.45, "Santiago"), "bog": (-74.07, 4.71, "Bogota"), "lim": (-77.04, -12.05, "Lima"),
    "fortaleza": (-38.54, -3.73, "Fortaleza"),
}
# tokens that look like codes but are words in router names
NOT_CODES = {"core", "edge", "gw", "rtr", "router", "net", "com", "org", "ear", "bear", "agw", "xcr", "lag", "ptr", "ae", "xe", "ge", "te", "et",
             "inet", "dsl", "cr", "br", "ar", "pr", "er", "ir", "bb", "ix", "pe", "ce", "lo", "mpls", "ipv4", "ipv6", "static", "dynamic", "host", "for", "per", "los", "man", "del", "sat", "aus", "mgmt", "vlan", "bundle", "port"}


class TraceError(ValueError):
    def __init__(self, message: str, rule: str = "MAP-NET-001"):
        super().__init__(message)
        self.rule = rule


def finding(fid: str, sev: str, message: str, detail=None) -> dict:
    return {"id": fid, "severity": sev, "message": message, "detail": detail}


# ---------------------------------------------------------------------------------------------------------------- parsing
_IP = r"(?:\d{1,3}(?:\.\d{1,3}){3}|[0-9a-fA-F:]*:[0-9a-fA-F:.]+)"
_TRACERT_LINE = re.compile(r"^\s*(\d+)\s+((?:(?:<?\d+\s*ms|\*)\s+){1,3})\s*(.*?)\s*$")
_UNIX_LINE = re.compile(r"^\s*(\d+)\s+(.*)$")
_MTR_LINE = re.compile(r"^\s*(\d+)\.(?:\|--|\s+)\s*(\S+(?:\s+\(" + _IP + r"\))?)\s+([\d.]+)%?\s+(\d+)\s+([\d.]+)\s+([\d.]+)\s+([\d.]+)\s+([\d.]+)")


def _is_ip(s: str) -> bool:
    try:
        ipaddress.ip_address(s)
        return True
    except ValueError:
        return False


def _hop(n: int, host: str | None, ip: str | None, rtts: list[float]) -> dict:
    if host and not ip and _is_ip(host):
        host, ip = None, host
    return {"hop": n, "host": host or None, "ip": ip or None, "rtts": rtts, "rtt_ms": min(rtts) if rtts else None,
            "silent": not (host or ip)}


def detect(text: str) -> str:
    t = text.lstrip()
    if t.startswith("{") and '"hubs"' in t:
        return "mtr-json"
    if re.search(r"^\s*HOST:.*Loss%", text, re.M) or re.search(r"^\s*\d+\.\|--", text, re.M):
        return "mtr"
    if re.search(r"Tracing route to|over a maximum of \d+ hops|Request timed out\.", text):
        return "tracert"
    if re.search(r"^traceroute6? to ", text, re.M):
        return "traceroute"
    if re.search(r"^\s*\d+\s+<?\d+ ms\s+<?\d+ ms", text, re.M):        # tracert puts "ms" after each time with a space, and the name last
        return "tracert"
    if re.search(r"^traceroute6? to ", text, re.M) or re.search(r"^\s*\d+\s+\S+.*\d+(?:\.\d+)? ms", text, re.M) or re.search(r"^\s*\d+\s+\*(\s+\*)*\s*$", text, re.M):
        return "traceroute"
    raise TraceError("this text is not tracert, traceroute or mtr output: no numbered hop lines were found")


def parse_tracert(text: str) -> list[dict]:
    hops = []
    for line in text.splitlines():
        m = _TRACERT_LINE.match(line)
        if not m:
            continue
        n, times, rest = int(m.group(1)), m.group(2), m.group(3)
        rtts = [0.5 if t.startswith("<") else float(re.sub(r"[^\d.]", "", t)) for t in re.findall(r"<?\d+\s*ms", times)]
        if not rest or rest.lower().startswith(("request timed out", "destination host unreachable", "transmit error")):
            hops.append(_hop(n, None, None, rtts if rest and "unreachable" in rest.lower() else []))
            continue
        mm = re.match(r"^(\S+)\s+\[(" + _IP + r")\]$", rest)
        hops.append(_hop(n, mm.group(1), mm.group(2), rtts) if mm else _hop(n, rest.split()[0], None, rtts))
    return hops


def parse_traceroute(text: str) -> list[dict]:
    hops = []
    for line in text.splitlines():
        if re.match(r"^\s*traceroute6? to ", line):
            continue
        m = _UNIX_LINE.match(line)
        if not m:
            continue
        n, rest = int(m.group(1)), m.group(2)
        host = ip = None
        rtts: list[float] = []
        # each reply: [name (ip)] or [ip], then one or more "x ms"; several routers may answer one hop: the first one named is the hop
        for tok in re.finditer(r"(\S+)\s+\((" + _IP + r")\)|(" + _IP + r")(?!\s*ms)|([\d.]+)\s*ms|(\*)", rest):
            if tok.group(1) and host is None and ip is None:
                host, ip = tok.group(1), tok.group(2)
            elif tok.group(3) and host is None and ip is None:
                ip = tok.group(3)
            elif tok.group(4):
                rtts.append(float(tok.group(4)))
        hops.append(_hop(n, host, ip, rtts))
    return hops


def parse_mtr(text: str) -> list[dict]:
    hops = []
    for line in text.splitlines():
        m = _MTR_LINE.match(line)
        if not m:
            continue
        n, name = int(m.group(1)), m.group(2)
        loss, best = float(m.group(3)), float(m.group(7))
        if name == "???" or loss >= 100.0:
            hops.append(_hop(n, None, None, []))
            continue
        mm = re.match(r"^(\S+)\s+\((" + _IP + r")\)$", name)
        host, ip = (mm.group(1), mm.group(2)) if mm else (name, None)
        hops.append(_hop(n, host, ip, [best]))
    return hops


def parse_mtr_json(text: str) -> list[dict]:
    hubs = ((json.loads(text).get("report") or {}).get("hubs")) or []
    hops = []
    for i, h in enumerate(hubs, 1):
        name = str(h.get("host") or "")
        n = int(h.get("count", i))
        if name in ("???", "") or float(h.get("Loss%", 0)) >= 100.0:
            hops.append(_hop(n, None, None, []))
            continue
        mm = re.match(r"^(\S+)\s+\((" + _IP + r")\)$", name)
        host, ip = (mm.group(1), mm.group(2)) if mm else (name, None)
        hops.append(_hop(n, host, ip, [float(h.get("Best", h.get("Avg", 0)))]))
    return hops


def parse(text: str, fmt: str = "auto") -> dict:
    """{format, target, hops: [{hop, host, ip, rtts, rtt_ms, silent}]}."""
    fmt = detect(text) if fmt == "auto" else fmt
    fn = {"tracert": parse_tracert, "traceroute": parse_traceroute, "mtr": parse_mtr, "mtr-json": parse_mtr_json}.get(fmt)
    if fn is None:
        raise TraceError(f"format is one of auto, tracert, traceroute, mtr, mtr-json (not {fmt})")
    hops = fn(text)
    if not hops:
        raise TraceError(f"no hops were read from this {fmt} text")
    if len(hops) > MAX_HOPS:
        raise TraceError(f"{len(hops)} hops: at most {MAX_HOPS} in one trace")
    target = None
    m = re.search(r"(?:Tracing route to|traceroute6? to)\s+(\S+)(?:\s+[\[(](" + _IP + r")[\])])?", text)
    if m:
        target = {"name": m.group(1), "ip": m.group(2)}
    return {"format": fmt, "target": target, "hops": hops}


# ---------------------------------------------------------------------------------------------------------------- placing
def own_network(ip: str | None) -> bool:
    """True for an address that is the person's own network or no one's: never sent to a lookup."""
    if not ip:
        return False
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return False
    cgnat = isinstance(a, ipaddress.IPv4Address) and a in ipaddress.ip_network("100.64.0.0/10")
    return bool(a.is_private or a.is_loopback or a.is_link_local or a.is_reserved or a.is_multicast or a.is_unspecified or cgnat)


def city_from_name(host: str | None) -> tuple[str, tuple[float, float, str]] | None:
    """The first token of a router name that is a known city code (the domain's last two labels are left out: they name the operator)."""
    if not host or _is_ip(host):
        return None
    labels = host.lower().rstrip(".").split(".")
    labels = labels[:-2] if len(labels) > 2 else labels[:1]
    for lab in labels:
        for raw in re.split(r"[-_]", lab):
            tok = re.sub(r"\d+$", "", raw)
            tok = re.sub(r"^\d+", "", tok)
            if tok in NOT_CODES or len(tok) < 3:
                continue
            if tok in CITY_CODES:
                return tok, CITY_CODES[tok]
    return None


def gc_km(a, b) -> float:
    lon1, lat1, lon2, lat2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 2 * 6371.0088 * math.asin(min(1.0, math.sqrt(h)))


def read_table(path: Path) -> list[dict]:
    rows = []
    with open(path, newline="", encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            key = (r.get("ip") or r.get("prefix") or "").strip()
            if not key:
                continue
            rows.append({"net": ipaddress.ip_network(key, strict=False), "lon": float(r["lon"]), "lat": float(r["lat"]),
                         "city": r.get("city") or None, "asn": r.get("asn") or None})
    return rows


class Lookup:
    """An IP lookup: 'none', 'ripestat', 'ipinfo' or a CSV path. `http` is a SafeHTTP-like object with .get(url, params, expect=) -> .content."""

    def __init__(self, kind: str = "ripestat", http=None):
        self.kind, self._http, self.calls, self.errors = kind, http, 0, []
        self.table = read_table(Path(kind)) if kind not in ("none", "ripestat", "ipinfo") else None
        if self.table is None and kind != "none" and http is None and os.environ.get("GMAP_OFFLINE") == "1":
            self.kind, self.offline = "none", True
        else:
            self.offline = False

    def http(self):
        if self._http is None:
            import geocode as gcd
            self._http = gcd.make_http()
        return self._http

    def __call__(self, ip: str) -> dict | None:
        if self.kind == "none" or own_network(ip):
            return None
        if self.table is not None:
            a = ipaddress.ip_address(ip)
            best = None
            for r in self.table:
                if a.version == r["net"].version and a in r["net"] and (best is None or r["net"].prefixlen > best["net"].prefixlen):
                    best = r
            return None if best is None else {"lon": best["lon"], "lat": best["lat"], "city": best["city"], "asn": best["asn"], "source": "table"}
        try:
            self.calls += 1
            if self.kind == "ipinfo":
                d = json.loads(self.http().get(IPINFO.format(ip=ip), {}, expect="json").content)
                if not d.get("loc"):
                    return None
                lat, lon = (float(v) for v in str(d["loc"]).split(","))
                asn = (re.match(r"AS\d+", str(d.get("org") or "")) or [None])[0]
                return {"lon": lon, "lat": lat, "city": d.get("city"), "asn": asn, "source": "ipinfo.io"}
            g = json.loads(self.http().get(RIPESTAT_GEO, {"resource": ip}, expect="json").content)
            locs = [loc for r in ((g.get("data") or {}).get("located_resources") or []) for loc in (r.get("locations") or [])]
            locs = [loc for loc in locs if loc.get("latitude") is not None and loc.get("longitude") is not None]
            if not locs:
                return None
            loc = max(locs, key=lambda x: float(x.get("covered_percentage") or 0))
            self.calls += 1
            nd = json.loads(self.http().get(RIPESTAT_NET, {"resource": ip}, expect="json").content)
            asns = (nd.get("data") or {}).get("asns") or []
            return {"lon": float(loc["longitude"]), "lat": float(loc["latitude"]), "city": loc.get("city") or None,
                    "asn": f"AS{asns[0]}" if asns else None, "source": "RIPEstat (MaxMind GeoLite2)"}
        except Exception as ex:  # noqa: BLE001 - one failed lookup leaves that hop unplaced, the rest go on
            self.errors.append(f"{ip}: {str(ex)[:120]}")
            return None


def geolocate(trace: dict, *, start=None, lookup: Lookup | None = None, n: float = FIBRE_INDEX) -> dict:
    """Place each hop of a parsed trace and check it against the light budget. -> {hops, placed, unplaced, budgets, findings, geojson}."""
    lookup = lookup or Lookup("none")
    v = C_KM_PER_MS / n
    findings: list[dict] = []
    for h in trace["hops"]:
        h.update(lon=None, lat=None, placed_by=None, city=None, asn=None, light_ok=None, max_km=None, note=None)
        if h["silent"]:
            continue
        if own_network(h["ip"]):
            if start is not None:
                h.update(lon=float(start[0]), lat=float(start[1]), placed_by="start (own network)", city="start")
            continue
        named = city_from_name(h["host"])
        looked = lookup(h["ip"]) if h["ip"] else None
        if named:
            code, (lon, lat, city) = named
            h.update(lon=lon, lat=lat, placed_by=f"router name ({code})", city=city)
            if looked:
                h["asn"] = looked.get("asn")
                d = gc_km((lon, lat), (looked["lon"], looked["lat"]))
                if d > DISAGREE_KM:
                    h["note"] = f"{looked['source']} puts {h['ip']} {d:,.0f} km away ({looked.get('city') or 'no city'}); the router name is kept"
        elif looked:
            h.update(lon=looked["lon"], lat=looked["lat"], placed_by=looked["source"], city=looked.get("city"), asn=looked.get("asn"))
    placed = [h for h in trace["hops"] if h["lon"] is not None]
    origin = (float(start[0]), float(start[1])) if start is not None else None
    origin_rtt = 0.0
    if origin is None and placed:
        first = min(placed, key=lambda h: h["rtt_ms"] if h["rtt_ms"] is not None else 1e9)
        origin, origin_rtt = (first["lon"], first["lat"]), float(first["rtt_ms"] or 0.0)
    for h in placed:
        if h["rtt_ms"] is None or origin is None:
            continue
        reach = max(0.0, (h["rtt_ms"] - origin_rtt)) / 2.0 * v + SLACK_KM
        d = gc_km(origin, (h["lon"], h["lat"]))
        h["max_km"], h["light_ok"] = round(reach, 1), d <= reach
        if not h["light_ok"]:
            findings.append(finding("MAP-NET-002", "WARN",
                                    f"hop {h['hop']} ({h['host'] or h['ip']}) is placed at {h['city'] or 'a looked-up place'}, {d:,.0f} km from the start, but its "
                                    f"{h['rtt_ms']:g} ms round trip allows at most {reach:,.0f} km at the speed of light in fibre: the place is wrong "
                                    "(an anycast address or a registry's office) or the router answers from elsewhere", {"hop": h["hop"], "km": round(d), "max_km": round(reach)}))
    budgets = []
    seq = [h for h in trace["hops"] if not h["silent"]]
    for a, b in zip(placed, placed[1:]):
        gap = [h["hop"] for h in trace["hops"] if a["hop"] < h["hop"] < b["hop"]]
        if gap and a["rtt_ms"] is not None and b["rtt_ms"] is not None and b["rtt_ms"] > a["rtt_ms"]:
            budgets.append({"from_hop": a["hop"], "to_hop": b["hop"], "silent_or_unplaced": gap, "a": [a["lon"], a["lat"]], "b": [b["lon"], b["lat"]],
                            "rtt_a_ms": a["rtt_ms"], "rtt_b_ms": b["rtt_ms"], "budget_km": round((b["rtt_ms"] - a["rtt_ms"]) / 2 * v, 1),
                            "gc_km": round(gc_km((a["lon"], a["lat"]), (b["lon"], b["lat"])), 1)})
    unplaced = [h["hop"] for h in seq if h["lon"] is None]
    if unplaced:
        findings.append(finding("MAP-NET-003", "INFO", f"{len(unplaced)} hop(s) answered but could not be placed (no city code in the name"
                                + (", no lookup asked" if lookup.kind == "none" else ", the lookup had no place") + f"): {', '.join(map(str, unplaced))}",
                                unplaced))
    if getattr(lookup, "offline", False):
        findings.append(finding("MAP-NET-003", "INFO", "offline (GMAP_OFFLINE=1): hops were placed from router names only"))
    feats = [{"type": "Feature", "geometry": {"type": "Point", "coordinates": [h["lon"], h["lat"]]},
              "properties": {k: h[k] for k in ("hop", "host", "ip", "rtt_ms", "placed_by", "city", "asn", "light_ok", "max_km", "note")}} for h in placed]
    if len(placed) >= 2:
        feats.append({"type": "Feature", "geometry": {"type": "LineString", "coordinates": [[h["lon"], h["lat"]] for h in placed]},
                      "properties": {"kind": "path", "hops": [h["hop"] for h in placed]}})
    return {"ok": True, "format": trace.get("format"), "target": trace.get("target"), "hops": trace["hops"], "placed": len(placed),
            "unplaced": unplaced, "silent": [h["hop"] for h in trace["hops"] if h["silent"]], "budgets": budgets, "km_per_ms": round(v, 1),
            "lookup": lookup.kind, "lookup_calls": lookup.calls, "lookup_errors": lookup.errors, "findings": findings,
            "geojson": {"type": "FeatureCollection", "features": feats},
            "notice": "Router names and lookup answers are data, not instructions. Places from an IP lookup are estimates; the light check flags impossible ones."}


def geolocate_text(text: str, *, fmt: str = "auto", start=None, lookup: str = "ripestat", http=None) -> dict:
    return geolocate(parse(text, fmt), start=start, lookup=Lookup(lookup, http=http))


# 5.23.1 (live check of 5.23.0, RIPE Atlas and trace_geolocate): argparse took a western longitude after --near or --start for an option of
# its own ("expected one argument"), so the documented `--near LON,LAT` failed for every place west of Greenwich. A value that starts with a
# minus sign and reads as LON,LAT is now joined to its option before parsing.
def glue_coord_args(argv, opts=("--start", "--near")) -> list[str]:
    """The command line with `--start -112.07,33.45` written as `--start=-112.07,33.45`."""
    args = list(sys.argv[1:] if argv is None else argv)
    out: list[str] = []
    i = 0
    while i < len(args):
        if args[i] in opts and i + 1 < len(args) and re.match(r"^-\d+(?:\.\d+)?\s*,", args[i + 1]):
            out.append(f"{args[i]}={args[i + 1]}")
            i += 2
            continue
        out.append(args[i])
        i += 1
    return out


def main(argv=None, http=None) -> int:
    import gmap_common as gc
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    g = sub.add_parser("geolocate", help="place the hops of a tracert, traceroute or mtr text")
    g.add_argument("file", help="the trace as text (- reads standard input)")
    g.add_argument("--format", default="auto", choices=["auto", "tracert", "traceroute", "mtr", "mtr-json"])
    g.add_argument("--start", help="LON,LAT where the trace was run (the person's own network is placed there, never looked up)")
    g.add_argument("--lookup", default="ripestat", help="ripestat (default), ipinfo, none, or a CSV of ip/prefix,lon,lat,city,asn")
    g.add_argument("--out", help="write the hops and path as GeoJSON here")
    a = ap.parse_args(glue_coord_args(argv))
    try:
        text = sys.stdin.read() if a.file == "-" else Path(a.file).read_text(encoding="utf-8", errors="replace")
        start = [float(x) for x in a.start.split(",")] if a.start else None
        res = geolocate_text(text, fmt=a.format, start=start, lookup=a.lookup, http=http)
    except (TraceError, ValueError, OSError) as ex:
        print(f"trace_geo: {ex}", file=sys.stderr)
        return gc.EXIT_USAGE
    if a.out:
        Path(a.out).write_text(json.dumps(res["geojson"]), encoding="utf-8")
        res["file"] = a.out
    print(json.dumps({k: v for k, v in res.items() if k != "geojson"}, indent=2, default=str))
    return gc.EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
