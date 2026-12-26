"""capability: what a source can give, declared on its library entry and asked before it is offered or read (specification 5.8, FF-3).

An entry's `capability` block (library/README.md, "What a source can give"; every field may be left out):

    capability:
      coverage: world                  where it has data: world | arctic (60 N and up) | antarctica | bbox:W,S,E,N | country:XX[,YY]
      buffer_deg: 0.3                  how far past a country's outline it reaches
      latitudes: [-56, 60]             the parallels it stops at, south first
      resolution_m: [10, 60]           its finest cell in metres, and its coarsest where it has more than one
      zoom: [0, 16]                    the levels of a tile set
      window_deg: 6                    the widest window one read takes, in degrees
      hosts: [host.example]            where its bytes come from

What the delivery already says is not written twice: `window_deg` is read from `delivery.window` or `delivery.stac`, `zoom` from the tile
provider's own range, `hosts` from the addresses. The rest has one home, here: the elevation chains (terrain_fetch), the source sheet
(offers) and the lint read it through this module.

    of(entry)                          Capability: the declared block and what the delivery says, together
    share(entry, frame, on="box")      the part of a lon/lat box it covers, 0 to 1; on="land" leaves the sea out for a source of countries,
                                       on="heights" for every source
    fits(entry, frame, countries=())   Fit(ok, share, why, notes): whether it can serve the frame, and why not in a sentence
    check(entry)                       what is wrong with an entry's block, in words (library_lint MAP-LIB-019)

A frame may cross 180 degrees (west > east). Reads the bundled country outlines; requests nothing.
"""
from __future__ import annotations

import functools
import re
import urllib.parse
from dataclasses import dataclass

import gmap_common as gc

_COUNTRY = re.compile(r"^country:[A-Z]{2}(?:,[A-Z]{2})*$")


@dataclass(frozen=True)
class Capability:
    coverage: str = "world"
    buffer_deg: float = 0.0
    latitudes: tuple | None = None
    resolution_m: tuple | None = None
    zoom: tuple | None = None
    window_deg: float | None = None
    hosts: tuple = ()
    declared: bool = False                       # the entry says where it has data; without it the geography tag is all there is

    @property
    def national(self) -> bool:
        return self.coverage.startswith("country:")

    @property
    def says(self) -> str:
        """Where it has data, for a reader."""
        if self.latitudes and self.coverage == "world":
            return f"has data from {_parallel(self.latitudes[0])} to {_parallel(self.latitudes[1])}"
        if self.national:
            return f"has data for {', '.join(_names(self.coverage))} only"
        named = regions().get(self.coverage)
        return named["says"] if named else "has data for " + _box_words(box_of(self.coverage)) + " only"


@dataclass(frozen=True)
class Fit:
    ok: bool
    share: float                                 # of the frame (its land, for a source of countries)
    why: str = ""                                # a sentence when it cannot serve the frame
    notes: tuple = ()                            # what holds it back though it can


def _parallel(v: float) -> str:
    return "the equator" if not v else f"{abs(v):g}° {'N' if v > 0 else 'S'}"


def _box_words(b) -> str:
    return "" if b is None else (f"{abs(b[0]):g}° {'W' if b[0] < 0 else 'E'} to {abs(b[2]):g}° {'W' if b[2] < 0 else 'E'}, "
                                 f"{_parallel(b[1])} to {_parallel(b[3])}")


# ---------------------------------------------------------------------------------------------------------------- the schema
@functools.lru_cache(maxsize=1)
def _schema() -> dict:
    return gc.load_yaml(gc.plugin_root() / "library" / "types.yaml")


def fields() -> tuple:
    """The block's fields."""
    return tuple(_schema()["capability_fields"])


@functools.lru_cache(maxsize=1)
def regions() -> dict:
    """{name: {box, says}}: the names a coverage may take in place of a box."""
    return {k: {**v, "box": tuple(float(x) for x in v["box"])} for k, v in _schema()["capability_regions"].items()}


# ---------------------------------------------------------------------------------------------------------------- the block
def block(entry: dict | None) -> dict:
    b = (entry or {}).get("capability")
    return b if isinstance(b, dict) else {}


def _pair(v) -> tuple | None:
    if v is None:
        return None
    v = v if isinstance(v, (list, tuple)) else [v]
    return tuple(float(x) for x in v)


def of(entry: dict | None) -> Capability:
    b, d, p = block(entry), (entry or {}).get("delivery") or {}, (entry or {}).get("provider") or {}
    wide = b.get("window_deg")
    for k in ("window", "stac"):
        part = d.get(k)
        if wide is None and isinstance(part, dict):
            wide = part.get("max_span_deg") or _default_span(k)
    zoom = b.get("zoom") or ([p.get("min_zoom") or 0, p["max_zoom"]] if p.get("max_zoom") is not None else None)
    res = b.get("resolution_m") or ((d.get("stac") or {}).get("native_m") if isinstance(d.get("stac"), dict) else None)
    return Capability(str(b.get("coverage") or "world"), float(b.get("buffer_deg") or 0.0), _pair(b.get("latitudes")), _pair(res), _pair(zoom),
                      float(wide) if wide else None, tuple(b.get("hosts") or hosts_of(entry)), bool(b.get("coverage") or b.get("latitudes")))


def _default_span(kind: str) -> float | None:
    """The width a reader refuses when the entry names none: the reader's own number."""
    try:
        if kind == "window":
            import window_read
            return float(window_read.MAX_SPAN_DEG)
        import imagery
        return float(imagery.MAX_SPAN_DEG)
    except Exception:  # noqa: BLE001 - a reader that cannot be loaded here sets no width
        return None


def hosts_of(entry: dict | None) -> list[str]:
    """The hosts a source's bytes come from, the delivery's own first: its API host, its addresses, its service profile's, its catalogue routes.
    The publisher's page is a host of the data only when the delivery names none."""
    d = (entry or {}).get("delivery") or {}
    api = d.get("api")
    found = [str(api.get("host") or "")] if isinstance(api, dict) else []
    urls = [d.get("url"), d.get("url_template"), (entry or {}).get("url_template") if (entry or {}).get("type") == "basemap-provider" else None]
    urls += [r.get("root") for r in ((d.get("stac") or {}).get("routes") or []) if isinstance(r, dict)] if isinstance(d.get("stac"), dict) else []
    urls += [d["cog"].get("url_template")] if isinstance(d.get("cog"), dict) else []
    if d.get("mode") == "service" and d.get("profile"):
        try:
            import service_registry as sr
            urls.insert(0, (sr.load(d["profile"]) or {}).get("base_url"))
        except Exception:  # noqa: BLE001 - no profile: the other addresses stand
            pass
    found += [_host(u) for u in urls if isinstance(u, str)]
    out = [h.lower() for h in dict.fromkeys(found) if h and "{" not in h]
    return out or [h for h in [_host(((entry or {}).get("source") or {}).get("url"))] if h]


def _host(url) -> str:
    return (urllib.parse.urlsplit(str(url or "")).hostname or "").lower()


# ---------------------------------------------------------------------------------------------------------------- where it has data
def box_of(coverage: str) -> tuple | None:
    """The lon/lat box of a coverage that is one, else None."""
    if coverage in regions():
        return regions()[coverage]["box"]
    if coverage.startswith("bbox:"):
        try:
            b = tuple(float(v) for v in coverage[5:].split(","))
        except ValueError:
            return None
        return b if len(b) == 4 else None
    return None


@functools.lru_cache(maxsize=1)
def _countries():
    """The country outlines (Natural Earth 1:50,000,000; a coarser file ends France west of the Mer de Glace)."""
    import geopandas as gpd
    base = gc.plugin_root() / "assets" / "basemaps"
    fine = base / "ne_50m_countries.parquet"
    return gpd.read_parquet(fine if fine.is_file() else base / "ne_110m_countries.parquet")


def _codes(coverage: str) -> list[str]:
    return [c.strip().upper() for c in coverage.split(":", 1)[1].split(",")]


def _names(coverage: str) -> list[str]:
    try:
        g = _countries()
        by = dict(zip(g["ISO_A2_EH"], g["NAME"] if "NAME" in g.columns else g["ADMIN"]))
        return [str(by.get(c, c)) for c in _codes(coverage)]
    except Exception:  # noqa: BLE001 - the codes say it too
        return _codes(coverage)


@functools.lru_cache(maxsize=128)
def shape(coverage: str, buffer_deg: float = 0.0, latitudes: tuple | None = None):
    """The outline of a coverage in lon/lat, or None for the whole world. A country the outlines do not hold is an empty outline: nothing is
    read from a source whose place is not known."""
    from shapely.geometry import Polygon, box
    from shapely.ops import unary_union
    if _COUNTRY.match(coverage):
        g = _countries()
        sel = list(g[g["ISO_A2_EH"].isin(_codes(coverage))].geometry)
        out = unary_union(sel).buffer(buffer_deg) if sel else Polygon()
    else:
        b = box_of(coverage)
        if b is None:
            return Polygon()
        out = None if tuple(b) == regions()["world"]["box"] else box(*b)
    if latitudes:
        band = box(-180.0, latitudes[0], 180.0, latitudes[1])
        out = band if out is None else out.intersection(band)
    return out


def _parts(frame) -> list[tuple]:
    w, s, e, n = (float(v) for v in frame)
    return [(w, s, 180.0, n), (-180.0, s, e, n)] if w > e else [(w, s, e, n)]


@functools.lru_cache(maxsize=64)
def _land(frame: tuple, countries: tuple = ()):
    from shapely.geometry import box
    from shapely.ops import unary_union
    window = unary_union([box(*p) for p in _parts(frame)])
    g = _countries()
    near = g.iloc[g.sindex.query(window)]
    near = near[near["ISO_A2_EH"].isin(countries)] if countries else near
    return unary_union([x.buffer(0).intersection(window) for x in near.geometry])


def share(entry_or_capability, frame, on: str = "box", countries=()) -> float:
    """The part of the frame the source covers. on="land": a source made of countries is measured on the land in the frame, of the map's own
    `countries` when it is a map of them, so neither the sea around an island nation nor a neighbour in the box is counted against its own source. on="heights": every source is, so an elevation set that ends at 85 degrees
    misses nothing round the north pole, where there is sea, and misses the ice of the south one."""
    from shapely.geometry import box
    from shapely.ops import unary_union
    c = entry_or_capability if isinstance(entry_or_capability, Capability) else of(entry_or_capability)
    mine = shape(c.coverage, c.buffer_deg, c.latitudes)
    if mine is None:
        return 1.0
    whole = unary_union([box(*p) for p in _parts(frame)])
    if on == "heights" or (on == "land" and c.national):
        land = _land(tuple(float(v) for v in frame), tuple(sorted(countries)))
        whole = land if land.area > 0 else whole
    if whole.area <= 0:
        return float(mine.intersects(whole))
    return float(min(1.0, mine.intersection(whole).area / whole.area))


def span_of(frame) -> float:
    """The longer side of a frame in degrees."""
    return max(sum(p[2] - p[0] for p in _parts(frame)), float(frame[3]) - float(frame[1]))


def metres_across(frame) -> float:
    """Metres of ground along the longer side of a frame."""
    from pyproj import Geod
    g, mid = Geod(ellps="WGS84"), (float(frame[1]) + float(frame[3])) / 2.0
    across = sum(g.line_length([p[0], (p[0] + p[2]) / 2, p[2]], [mid] * 3) for p in _parts(frame))
    up = g.line_length([float(frame[0])] * 2, [float(frame[1]), float(frame[3])])
    return max(across, up)


def fits(entry: dict | None, frame, countries=()) -> Fit:
    """Whether a source can serve a frame: it has data there, and one read takes a window this wide. A part of the frame is enough to be offered
    (`share` says how much, the ranking counts it); none of it is not."""
    import limits
    c = of(entry)
    if not frame:
        return Fit(True, 1.0)
    got = share(c, frame, on="land", countries=countries)
    if got <= 0:
        return Fit(False, 0.0, f"{c.says}, and none of that is in this map")
    wide = span_of(frame)
    if c.window_deg and wide > c.window_deg:
        return Fit(False, got, f"is read for windows up to {c.window_deg:g}° wide, and this map is {wide:.3g}° wide")
    notes = []
    if c.resolution_m and metres_across(frame) / c.resolution_m[0] < limits.get("grid_cells_across_min"):
        notes.append(f"its cells of {c.resolution_m[0]:g} m are too coarse for this map")
    return Fit(True, got, "", tuple(notes))


# ---------------------------------------------------------------------------------------------------------------- the lint
def check(entry: dict) -> list[str]:
    """What is wrong with an entry's capability block, in words; empty when it is right or there is none."""
    if "capability" not in entry:
        return []
    raw = entry.get("capability")
    if not isinstance(raw, dict):
        return ["capability is a block of fields (" + ", ".join(fields()) + ")"]
    out = [f"capability.{k} is not a field ({', '.join(fields())})" for k in raw if k not in fields()]
    cov = raw.get("coverage")
    if cov is not None:
        b = box_of(str(cov))
        if b is None and not _COUNTRY.match(str(cov)):
            out.append(f"capability.coverage '{cov}' is not {', '.join(regions())}, bbox:W,S,E,N or country:XX")
        elif b is not None and not (-180 <= b[0] < b[2] <= 180 and -90 <= b[1] < b[3] <= 90):
            out.append(f"capability.coverage '{cov}' is not a lon/lat box, west and south first")
        elif b is None and shape(str(cov)).is_empty:
            out.append(f"capability.coverage '{cov}' names no country of the bundled outlines")
    for k, n, lo, hi in (("latitudes", 2, -90, 90), ("resolution_m", None, 0, None), ("zoom", 2, 0, 30)):
        v = raw.get(k)
        if v is None:
            continue
        try:
            t = _pair(v)
        except (TypeError, ValueError):
            t = ()
        if not t or len(t) > 2 or (n and len(t) != n) or list(t) != sorted(t) or t[0] < lo or (hi is not None and t[-1] > hi) or (k == "resolution_m" and t[0] <= 0):
            out.append(f"capability.{k} is {'two numbers' if n else 'one or two numbers'}, the smaller first" + (f", from {lo} to {hi}" if hi is not None else ""))
    if raw.get("window_deg") is not None and not (isinstance(raw["window_deg"], (int, float)) and 0 < raw["window_deg"] <= 360):
        out.append("capability.window_deg is a width in degrees")
    if raw.get("hosts") is not None and not (isinstance(raw["hosts"], list) and raw["hosts"] and all(re.fullmatch(r"[a-z0-9.-]+\.[a-z]{2,}", str(h)) for h in raw["hosts"])):
        out.append("capability.hosts is a list of host names, with no scheme and no path")
    d = entry.get("delivery") or {}
    for k in ("window", "stac"):
        if raw.get("window_deg") is not None and isinstance(d.get(k), dict) and d[k].get("max_span_deg") not in (None, raw["window_deg"]):
            out.append(f"capability.window_deg says {raw['window_deg']} and delivery.{k}.max_span_deg {d[k]['max_span_deg']}: give it once")
    if raw.get("zoom") is not None and (entry.get("provider") or {}).get("max_zoom") not in (None, _pair(raw["zoom"])[-1] if _pair(raw["zoom"]) else None):
        out.append("capability.zoom and provider.max_zoom differ: give the range once")
    return out
