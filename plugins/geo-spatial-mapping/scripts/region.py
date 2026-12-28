#!/usr/bin/env python3
"""region: the place a map is about, resolved once (2.6.0 for the H3 complete grid; 3.0.0, spec global-regions G-01 to G-05).

    region: {admin: US-WA}                         an ISO 3166-1 country (KE) or ISO 3166-2 admin-1 area (US-WA, DE-BY, CA-BC)
    region: {admin: [US-WA, US-OR, CA-BC]}          several, across borders (G-04)
    region: {admin2: {in: US-ID, names: [Bonner, Boundary]}}    admin-2 areas inside one admin-1 area
    region: "Maricopa County, Arizona"   "Orleans Parish, LA"   "04013"     a county by its plain name (with its state when the name is in more
                                                    than one) or by its code
    region: {place: "Idaho Panhandle"}              a named region from the gazetteer (data/regions.yaml, and the person's own)
    region: {file: area.gpkg}  {bbox: [W, S, E, N]}  {h3: [cells]}
    any of them with buffer_km: 10

    resolve(block, base) -> Region(geometry (lon/lat), name, definition, countries, admin1, partitions, sources, notes)
    region.py resolve --spec map.yaml | --place "Cascadia" | --admin US-WA,CA-BC     prints what a region resolves to (no map)

Where the shapes come from (G-02). Countries and admin-1 areas worldwide: Natural Earth 1:10m admin-1 (bundled, offline), second-level areas from
geoBoundaries ADM2 (CC BY 4.0, fetched once by the library's geoboundaries route) when the person allows the fetch; a country whose profile names a
module of its own (the United States: the Census cartographic boundaries, bundled) from that. The region keeps the ISO
codes; `sources` names every boundary source used, for the provenance.

A place is named by the resolver (resolve.py: the gazetteer, the other places in the ask, "no confident match" with the three nearest); this
module holds shapes only, one for each kind of place (shape_of). A country with finer files of its own has them read by the module its profile
names (data/country-profiles, `shapes`).

Partitions. The adapters split their fetches by the region's own partitions: `countries` (ISO 3166-1 alpha-2) and `admin1` (ISO 3166-2), the areas
the region touches by more than a sliver, and `split`, the parts each country's files come by, from its profile.
"""
from __future__ import annotations

import json
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import gmap_common as gc  # noqa: E402
import geom as gk  # noqa: E402
import limits  # noqa: E402
from resolve_text import name_key  # noqa: E402

KEYS = ("admin", "admin2", "place", "file", "bbox", "h3")
ADMIN1 = "ne_10m_admin1_loc.parquet"
COUNTRIES = "ne_110m_countries.parquet"
PLACES = "ne_10m_places.parquet"
URBAN = "ne_10m_urban_areas.parquet"
MARINE = "ne_10m_marine_areas.parquet"
LAKES = "ne_10m_lakes.parquet"
PHYSICAL = "ne_10m_physical_regions.parquet"
INSET_DEG = 0.03                  # about 3 km: the region is shrunk this much before its partitions are read
SLIVER = 0.001                    # a partition counts when the region covers more than this share of it, or it covers this share of the region
CODE = re.compile(r"^[A-Z]{2}(?:-[A-Z0-9]{1,3})?$")
_CACHE: dict = {}


class RegionError(Exception):
    def __init__(self, message: str, code: int = gc.EXIT_USAGE, rule: str = "MAP-REG-001"):
        super().__init__(message)
        self.code = code
        self.rule = rule


def _beside(parts, main):
    """The parts as they lie round the main one: a part of degrees on the far side of 180 degrees is moved a turn, so the Aleutians past the line are as near to
    Alaska as they are on the ground. For measuring distances only."""
    import numpy as np
    import shapely
    b = shapely.bounds(parts)
    x = (b[:, 0] + b[:, 2]) / 2
    if not len(b) or np.abs(b[:, [0, 2]]).max() > 180.0 + 1e-6 or np.abs(b[:, [1, 3]]).max() > 90.0 + 1e-6:
        return parts
    turn = -np.round((x - x[main]) / 360.0) * 360.0
    out = parts.copy()
    for t in np.unique(turn[turn != 0]):
        out[turn == t] = shapely.transform(parts[turn == t], lambda a, t=t: a + [t, 0.0])
    return out


def _chained(parts, held, reach: float):
    """Which parts are held, or lie within `reach` of one that is, or of one that joined so (an island chain stays whole)."""
    import numpy as np
    from shapely import STRtree
    held = held.copy()
    tree, front = STRtree(parts), np.flatnonzero(held)
    while len(front) and not held.all():
        _i, got = tree.query(parts[front], predicate="dwithin", distance=reach)
        front = np.setdiff1d(got, np.flatnonzero(held))
        held[front] = True
    return held


def _one(parts):
    """The parts of a valid (multi)polygon as one again: they do not overlap, so nothing has to be joined."""
    import shapely
    return parts[0] if len(parts) == 1 else gk.valid(shapely.multipolygons(parts)) if (shapely.get_type_id(parts) == 3).all() else shapely.union_all(parts)


def drop_specks(geom, share: float = 0.005, reach: float = 0.2):
    """3.1.0: a (multi)polygon without its remote specks: parts under `share` of the area that lie farther from the rest than `reach` times the
    rest's size (Rockall off Scotland, the Prince Edward Islands of the Western Cape). Any CRS; the geometry itself when nothing is dropped."""
    import numpy as np
    import shapely
    parts = shapely.get_parts(geom)
    if len(parts) < 2:
        return geom
    size = shapely.area(parts)
    big = size >= share * (size.sum() or 1.0)
    at = _beside(parts, int(np.argmax(size)))
    core = shapely.multipolygons(at[big]) if (shapely.get_type_id(at) == 3).all() else shapely.union_all(at[big])
    W, S, E, N = core.bounds
    far = reach * max(E - W, N - S)
    shapely.prepare(core)
    near = ~big & shapely.dwithin(at, core, far)
    # 5.25.7 (run 16, item 48.19): Shetland was dropped from Scotland's frame (each island a speck, all of them 80-170 km off the mainland);
    # a speck near any part already kept is kept, so an island group joined to the rest by its neighbours (Orkney, Fair Isle, Shetland)
    # stays in the frame, and only a speck alone far out (Rockall) is left out: a short hop (Fair Isle to Orkney); St Kilda and Rockall stay out
    small = np.flatnonzero(~big)
    keep = big.copy()
    if len(small):
        keep[small] = _chained(at[small], near[small], far / 2)
    return geom if keep.all() else _one(parts[keep])


def drop_remote(geom, far_k: float = 2.0, share: float = 0.25):
    """5.24.3 (run day 12, i035.65): a (multi)polygon without the parts that lie far from its main body: each under `share` of the area and
    farther from the main part than `far_k` times the main part's size (French Guiana, Réunion and Mayotte from France, 7,000 km and more
    from Paris; France was framed from the Caribbean to Strasbourg). The Canaries, about one Spain's width off it, stay; a part near any
    part kept is kept, so an island chain stays whole."""
    import numpy as np
    import shapely
    parts = shapely.get_parts(geom)
    if len(parts) < 2:
        return geom
    size = shapely.area(parts)
    main = int(np.argmax(size))
    at = _beside(parts, main)
    W, S, E, N = at[main].bounds
    held = size >= share * (size.sum() or 1.0)
    held[main] = True
    keep = _chained(at, held, far_k * max(E - W, N - S))
    return geom if keep.all() else _one(parts[keep])


@dataclass
class Region:
    geometry: object
    name: str
    definition: str
    countries: list = field(default_factory=list)
    admin1: list = field(default_factory=list)
    partitions: dict = field(default_factory=dict)
    sources: list = field(default_factory=list)
    notes: list = field(default_factory=list)
    members: list = field(default_factory=list)
    findings: list = field(default_factory=list)            # MAP-REG-004 when a region fell back to a coarser outline
    place: dict | None = None                               # what the resolver named: its kind, country, first-level area and the name to write
    round: bool = False                                     # a reach round a point, not a place's own outline: it frames, and nothing draws it
    _framed: tuple | None = field(default=None, repr=False, compare=False)

    @property
    def bounds(self) -> tuple:
        return tuple(float(v) for v in self.geometry.bounds)

    @property
    def frame_geometry(self):
        """3.1.0: the region without its remote specks (Rockall off Scotland), so the frame fits the land people mean. The data and the
        outline keep every part. 5.24.3 (run day 12, i035.65): and without its far overseas parts (drop_remote), so France is framed on
        its metropolitan part as the United States is on the lower 48."""
        if self._framed is None or self._framed[0] is not self.geometry:           # asked for many times in a build
            self._framed = (self.geometry, self._usual() or drop_remote(drop_specks(self.geometry)))
        return self._framed[1]

    def _usual(self):
        """The part of a country its maps are framed on, where the country's profile names one: the lower 48 of the United States."""
        import country_profile
        if len(self.members) != 1 or len(self.countries) != 1 or country_profile.iso2(self.members[0]) != self.countries[0] or "-" in str(self.members[0]):
            return None
        box = (country_profile.profile(self.countries[0]).get("frame") or {}).get("box")
        cut = self.geometry.intersection(gk.Bounds.parse(box).to_geometry()) if box else None
        return cut if cut is not None and not cut.is_empty else None

    @property
    def window(self) -> gk.Bounds:
        """The window of frame_geometry, over 180 degrees when the land is (Fiji, New Zealand with the Chathams, the Pacific Ocean)."""
        return gk.Bounds.from_geometry(self.frame_geometry)

    @property
    def frame_bounds(self) -> tuple:
        """The same as one plain box, west under east, for what takes no other."""
        return self.window.plain()

    @property
    def id(self) -> str:
        """3.1.0: a file-name-safe slug of the region's name (adapters name their cached files by it)."""
        import re as _re
        return _re.sub(r"[^a-z0-9]+", "-", str(self.name).lower()).strip("-")[:60] or "region"

    def gdf(self):
        import geopandas as gpd
        return gpd.GeoDataFrame({"name": [self.name], "definition": [self.definition]}, geometry=[self.geometry], crs="EPSG:4326")

    def record(self) -> dict:
        return {"name": self.name, "definition": self.definition, "countries": self.countries, "admin1": self.admin1,
                "partitions": self.partitions, "sources": self.sources, "bounds": [round(v, 5) for v in self.bounds], "members": self.members}


def _basemap(name: str):
    if name not in _CACHE:
        import geopandas as gpd
        _CACHE[name] = gpd.read_parquet(gc.plugin_root() / "assets" / "basemaps" / name)
        if name == ADMIN1:
            import admin1_now
            _CACHE[name] = admin1_now.current(_CACHE[name])
    return _CACHE[name]


def continent_shape(name: str):
    """A continent's land (data/continents.yaml): its countries cut to its frame, and other countries' overseas parts inside that frame."""
    import resolve_places
    from shapely.geometry import box
    from shapely.ops import unary_union
    row = next(c for c in resolve_places.continents()["continents"] if c["name"] == name)
    frame = box(*row["frame"])
    cs = _basemap(COUNTRIES)
    mem = cs[(cs["CONTINENT"] == name) | cs["ISO_A2_EH"].isin(row.get("also") or ())]
    parts = [g.intersection(frame) for g in mem.geometry if g is not None]
    for g in cs[~cs.index.isin(mem.index)].geometry:
        if g is None:
            continue
        polys = sorted(getattr(g, "geoms", [g]), key=lambda x: x.area, reverse=True)
        if len(polys) > 1 and not frame.contains(polys[0].representative_point()):
            parts += [p for p in polys[1:] if frame.contains(p.representative_point())]
    geom = unary_union([p for p in parts if not p.is_empty])
    return geom if geom.is_valid else geom.buffer(0)


def named_region(code: str, base: Path | None = None) -> dict | None:
    """The named region a code of its own answers to (GB-SCT is Scotland), else None."""
    import resolve_places
    return next((r for r in resolve_places.named_regions(base) if str(code).upper() in [str(c).upper() for c in r.get("codes") or []]), None)


# ---------------------------------------------------------------------------------------------------------------- shapes
def admin_shape(code: str, base: Path | None = None):
    """(geometry, source, name) for a country or admin-1 code, or a gazetteer code (GB-SCT)."""
    code = str(code).strip().upper()
    g = named_region(code, base)
    if g is not None:
        geom, srcs, _members = _members_of(g, base)
        return geom, "; ".join(dict.fromkeys(srcs)), g["name"]
    if not CODE.match(code):
        import resolve_places
        if code in resolve_places.gazetteer(base).by_code:         # a county by the code its country's own tables write
            sh = shape_of(resolve_places.find(code, base=base), base)
            return sh.geometry, sh.source, sh.name
        raise RegionError(f"region admin code '{code}' is not ISO 3166 (KE, US-WA, DE-BY)")
    if "-" in code:
        own = _own_shapes(code)
        hit = own.state_shape(code) if own is not None else None
        if hit is not None:
            return hit
    a1 = _basemap(ADMIN1)
    if "-" in code:
        hit = a1[a1["iso_3166_2"] == code]
        if not len(hit):
            far = _first_level_elsewhere(code)
            if far is not None:
                return far
            raise RegionError(f"no admin-1 area {code} (ISO 3166-2) in Natural Earth's admin-1 table")
        return hit.geometry.union_all(), "Natural Earth 1:10m admin-1 (bundled)", str(hit["name"].iloc[0])
    hit = a1[a1["iso_a2"] == code]
    if len(hit):
        c = _basemap(COUNTRIES)
        nm = c[c["ISO_A2_EH"] == code]
        return _without_gaps(hit.geometry.union_all(), hit["iso_3166_2"].tolist()), "Natural Earth 1:10m admin-1, as one country (bundled)", (str(nm["NAME"].iloc[0]) if len(nm) else code)
    far = far_land(code)
    if len(far):
        import country_profile
        return far.geometry.union_all(), "Natural Earth 1:10m admin-1 (bundled)", str(country_profile.profile(code)["name"])
    c = _basemap(COUNTRIES)
    hit = c[c["ISO_A2_EH"] == code]
    if not len(hit):
        raise RegionError(f"no country {code} (ISO 3166-1 alpha-2)")
    return hit.geometry.union_all(), "Natural Earth 1:110m countries (bundled)", str(hit["NAME"].iloc[0])


def far_land(code: str):
    """The rows of the first-level table that are a country of the ISO list drawn as a part of another one (Réunion in France, Bonaire in the
    Netherlands, Svalbard in Norway): by its name, by its two letters numbered, by a name inside the other, by its two letters."""
    import country_profile
    a1, name = _basemap(ADMIN1), name_key(str(country_profile.profile(code)["name"] or "-"))
    names, codes = a1["name"].fillna("").map(name_key), a1["iso_3166_2"].astype(str)
    inside = names.map(lambda n: len(n) > 3 and (f" {n} " in f" {name} " or f" {name} " in f" {n} "))
    ways = (names == name, codes.str.fullmatch("[A-Z][A-Z]-" + code + "[0-9]"), inside, codes.str.fullmatch("[A-Z][A-Z]-" + code))
    return next((a1[w] for w in ways if w.any()), a1.iloc[0:0])


def _own_shapes(area: str):
    """The module that holds a country's own finer shapes, by its profile, or None: the world's tables serve it."""
    import importlib
    import country_profile
    name = country_profile.profile(area).get("shapes")
    return importlib.import_module(name) if name else None


def _first_level_elsewhere(code: str) -> tuple | None:
    """A first-level area the bundled table has not got (it still draws the areas a reform replaced), from the source the country's profile names."""
    import resolve_places
    row = resolve_places.gazetteer().by_code.get(code)
    if row is None or _first_level_source(code) != GEOBOUNDARIES:
        return None
    name = resolve_places.gazetteer().places[row].name
    g, src = geoboundaries_areas(code.split("-")[0], "adm1")
    iso = g["shapeISO"].astype(str).str.upper() == code if "shapeISO" in g.columns else None
    hit = g[iso] if iso is not None and iso.any() else g[g["shapeName"].map(name_key) == name_key(name)]
    return (hit.geometry.union_all(), src, name) if len(hit) else None


def admin2_shape(block: dict, base: Path | None = None, fetch=None):
    parent = str(block.get("in") or "").upper()
    names = [str(n) for n in block.get("names") or []]
    if not parent or not names:
        raise RegionError("region admin2 needs in: <admin-1 code> and names: [...]")
    own = _own_shapes(parent)
    if own is not None:
        pool, src_name, _cols = own.second_level(parent)
        rows = {n: own.county_rows(pool, n) for n in names}
        missing = [n for n, r in rows.items() if not len(r)]
        if missing:
            raise RegionError(f"region admin2: no county {', '.join(missing)} in {parent} (the Census names are: {', '.join(sorted(pool['NAME'])[:12])}, ...)")
        import pandas as pd
        hit = pd.concat(list(rows.values()))
        hit = hit[~hit.index.duplicated()]
        return gk.measure(hit, "EPSG:4326").geometry.union_all(), src_name, hit
    if fetch is None:
        raise RegionError(f"region admin2 in {parent} reads geoBoundaries ADM2: fetch it with "
                          f"ref_fetch.py fetch ref.boundary.world.admin2.geoboundaries --variant {parent.split('-')[0]}, then name the file "
                          "(region: {file: ...}) or let the build fetch it", gc.EXIT_REFUSED, "MAP-REG-002")
    gdf, src = fetch(parent)
    col = next((c for c in ("shapeName", "name", "NAME") if c in gdf.columns), None)
    hit = gdf[gdf[col].map(name_key).isin({name_key(n) for n in names})] if col else gdf.iloc[0:0]
    if not len(hit):
        raise RegionError(f"region admin2: none of {', '.join(names)} found in {parent}")
    return gk.measure(hit, "EPSG:4326").geometry.union_all(), src, hit


GEOBOUNDARIES = "ref.boundary.world.country.geoboundaries"


def iso3_of(iso2: str) -> str | None:
    """ISO alpha-3 (lower case) of an alpha-2 code, from data/countries.yaml; None when unknown."""
    import country_profile
    c = country_profile.profile(iso2).get("iso3")
    return str(c).lower() if c else None


def geoboundaries_areas(iso2: str, level: str) -> tuple:
    """One level of any country from geoBoundaries (gbOpen, CC BY 4.0 or more open), fetched through the library and kept: (the areas, the
    source's name). MAP-REG-002 when it cannot be read."""
    import geopandas as gpd
    import ref_fetch
    iso3 = iso3_of(iso2)
    if iso3 is None:
        raise RegionError(f"no ISO alpha-3 code is known for {iso2}", gc.EXIT_USAGE, "MAP-REG-002") from None
    try:
        r = ref_fetch.fetch_entry(GEOBOUNDARIES, variant=iso3, level=level)
    except Exception as ex:  # noqa: BLE001 - offline, or the country's licence is not open enough
        raise RegionError(f"the {level.upper()} areas of {iso2} come from geoBoundaries, which could not be read here ({str(ex).splitlines()[0][:160]}); fetch it on a "
                          f"computer with network: ref_fetch.py fetch {GEOBOUNDARIES} --variant {iso3} --level {level}", gc.EXIT_REFUSED, "MAP-REG-002") from None
    path = Path(r["path"])
    g = gpd.read_parquet(path) if path.suffix == ".parquet" else gpd.read_file(path)
    return gk.measure(g, "EPSG:4326"), f"geoBoundaries {level.upper()} ({iso2}, gbOpen)"


def geoboundaries_admin2(parent: str):
    """The second-level areas of a country from geoBoundaries; for a first-level parent (DE-BY) only the areas inside it."""
    g, src = geoboundaries_areas(str(parent).upper().split("-")[0], "adm2")
    if "-" in str(parent):
        a1 = _basemap(ADMIN1)
        sh = a1[a1["iso_3166_2"] == str(parent).upper()]
        if len(sh):
            pts = g.geometry.representative_point()
            g = g[pts.within(sh.geometry.union_all().buffer(0.01))]
    return g, src


def _first_level_source(area: str) -> str | None:
    """Where a country's first-level areas are drawn from: geoBoundaries where a reform replaced the bundled ones, else what its profile says (the
    bundled table, or an entry of the library)."""
    import admin1_now
    import country_profile
    if admin1_now.replaced(area.split("-")[0]):
        return GEOBOUNDARIES
    return next((x["boundary"] for x in country_profile.profile(area)["levels"] if x["level"] == "admin1"), None)


def _as_units(g):
    """The areas of a geoBoundaries file as a series reads them: code, name and geometry."""
    import geopandas as gpd
    cc = next((c for c in ("shapeISO", "shapeID") if c in g.columns), None)
    nc = next((c for c in ("shapeName", "name", "NAME") if c in g.columns), None)
    code, name = (g[c] if c else g.index.to_series() for c in (cc, nc))
    return gpd.GeoDataFrame({"code": code.astype(str).to_numpy(), "name": name.astype(str).to_numpy()}, geometry=g.geometry.to_numpy(), crs="EPSG:4326")


def units_in(region: "Region", level: str, *, resolution: int = 5, base: Path | None = None):
    """3.1.0 (G-05): the areas of one level inside a region, for a series (map-atlas by:, market-map): a GeoDataFrame with code, name and
    geometry (EPSG:4326). level admin1 (ISO 3166-2 areas), admin2 (US counties; elsewhere geoBoundaries ADM2) or h3 (cells at `resolution`)."""
    import geopandas as gpd
    lvl = str(level).lower()
    geom = region.geometry
    if lvl in ("admin1", "state", "province"):
        import pandas as pd
        elsewhere = [cc for cc in region.countries if _first_level_source(cc) == GEOBOUNDARIES]
        a1 = _basemap(ADMIN1)
        a1 = a1[a1["iso_3166_2"].isin(region.admin1) if region.admin1 else a1["iso_a2"].isin(region.countries)]
        a1 = a1[~a1["iso_a2"].isin(elsewhere)]
        frames = [gpd.GeoDataFrame({"code": a1["iso_3166_2"].to_numpy(), "name": a1["name"].to_numpy()}, geometry=a1.geometry.to_numpy(), crs="EPSG:4326")]
        for cc in elsewhere:                              # a region that is one or more of them, or all that lie in it
            g = _as_units(geoboundaries_areas(cc, "adm1")[0])
            named = g["code"].isin(region.admin1)
            frames.append(g[named] if named.any() else g)
        out = gpd.GeoDataFrame(pd.concat([f for f in frames if len(f)] or frames[:1], ignore_index=True), crs="EPSG:4326")
        return out[out.geometry.intersects(geom)].reset_index(drop=True)
    if lvl in ("admin2", "county", "district"):
        parents = list(region.admin1) or list(units_in(region, "admin1")["code"])
        frames = []
        for par in parents:
            own = _own_shapes(par)
            if own is not None:
                pool, _src, (code, nm) = own.second_level(par)
                frames.append(gpd.GeoDataFrame({"code": pool[code].to_numpy(), "name": pool[nm].to_numpy()}, geometry=pool.geometry.to_numpy(), crs="EPSG:4326"))
            else:
                frames.append(_as_units(geoboundaries_admin2(par)[0]))
        import pandas as pd
        out = gpd.GeoDataFrame(pd.concat(frames, ignore_index=True), crs="EPSG:4326") if frames else gpd.GeoDataFrame({"code": [], "name": []}, geometry=[], crs="EPSG:4326")
        return out[out.geometry.intersects(geom)].reset_index(drop=True)
    if lvl == "h3":
        import h3_source as hs
        cells, _sh = hs.complete_grid(geom, int(resolution), "centre")
        g = hs.cells_gdf(__import__("pandas").DataFrame(index=__import__("pandas").Index(cells, name="h3")), int(resolution))
        return gpd.GeoDataFrame({"code": list(cells), "name": list(cells)}, geometry=g.geometry.to_numpy(), crs="EPSG:4326")
    raise RegionError(f"units: level is admin1, admin2 or h3, not '{level}'")


def _buffer(geom, km: float):
    import geopandas as gpd
    c = geom.centroid
    aeqd = f"+proj=aeqd +lat_0={c.y} +lon_0={c.x} +datum=WGS84 +units=m"
    g = gk.measure(gk.measure(gpd.GeoSeries([geom], crs="EPSG:4326"), aeqd).buffer(km * 1000.0), "EPSG:4326")
    return g.iloc[0]


# ---------------------------------------------------------------------------------------------------------------- 4.0.0: a town by name
TOWN_BUFFER_KM = 10.0
TOWN_IDS = ("ref.gazetteer.world.place.geonames-cities1000", "ref.gazetteer.world.place.geonames")


def town_place(text: str, *, fetch: bool = True) -> dict | None:
    """{name, lon, lat, where, source} for one town by name from GeoNames' towns of a thousand people or more, or None: the towns under the bundled
    gazetteer's smallest. What follows a comma narrows it ("Bellevue, US-WA", "Tempe, Arizona"); a name several towns bear, with nothing that
    tells them apart, is None. Read from the library cache, fetched once when it is not there and the network allows."""
    import resolve_places
    nm, _comma, qual = (x.strip() for x in str(text).partition(","))
    scopes = resolve_places.scopes(qual) if qual else []
    if not nm or (qual and not scopes):
        return None
    for eid in TOWN_IDS:
        try:
            import map_plan as mp
            import ref_fetch
            e = ref_fetch.find_entry(eid)
            if ref_fetch.cached_path(e) is None:
                if not fetch:
                    continue
                ref_fetch.fetch_entry(eid)
            g, _e = mp.load_ref_layer(eid)
        except Exception:  # noqa: BLE001 - no GeoNames here: the bundled gazetteer's answer stands
            continue

        def held(h):
            """The rows that lie in what the qualifier names, by their point (GeoNames numbers most countries' areas its own way)."""
            if not scopes or not len(h):
                return h
            return h[[any((not s.cc or s.cc == str(cc).upper()) and (not s.a1 or s.a1 == _area_at(pt, str(cc))) for s in scopes)
                      for cc, pt in zip(h["country_code"], h.geometry)]]
        key = name_key(nm)
        keys = g["name"].map(name_key)
        ascii_ = g["asciiname"].astype(str).map(name_key) if "asciiname" in g.columns else keys
        hit = held(g[(keys == key) | (ascii_ == key)])
        if not len(hit):
            # "Chamonix" is GeoNames' "Chamonix-Mont-Blanc": a name that goes on after the word, or one of the town's other names, when no
            # town has the name itself; the largest such town in what the qualifier names
            alt = g["alternatenames"].astype(str).str.lower().map(lambda v: nm.lower() in v.split(",")) if "alternatenames" in g.columns else keys == ""
            hit = held(g[keys.str.startswith(key + " ") | ascii_.str.startswith(key + " ") | alt])
            if len(hit) > 1 and scopes and "population" in hit.columns:
                pop = hit["population"].astype(float).sort_values(ascending=False)
                hit = hit.loc[[pop.index[0]]] if pop.iloc[0] >= 5 * max(pop.iloc[1], 1.0) else hit
        if len(hit) != 1:
            return None
        row = hit.iloc[0]
        cc = str(row.get("country_code") or "")
        return {"name": str(row["name"]), "lon": float(row.geometry.x), "lat": float(row.geometry.y), "where": _area_at(row.geometry, cc) or cc, "source": "GeoNames (CC BY 4.0)",
                "people": float(row.get("population") or 0) or None}
    return None


def _area_at(pt, cc: str) -> str:
    """The ISO code of the first-level area of a country a point lies in, or the nearest one within a tenth of a degree; "" when there is none."""
    a1 = _basemap(ADMIN1)
    near = a1.iloc[a1.sindex.query(pt.buffer(0.1), predicate="intersects")]
    near = near[near["iso_a2"].astype(str) == cc.upper()]
    if not len(near):
        return ""
    return str(near.loc[near.geometry.distance(pt).idxmin(), "iso_3166_2"])


# ---------------------------------------------------------------------------------------------------------------- the shape of a place of each kind
def _km2(g) -> float:
    import geopandas as gpd
    return float(gk.measure(gpd.GeoSeries([g], crs="EPSG:4326"), "EPSG:6933").area.iloc[0]) / 1e6


def city_outline(lon: float, lat: float, named_area: bool) -> tuple | None:
    """(the Natural Earth urban area round a city, whether it is a metropolitan area), cut to a reach that grows with the city: an urban area can
    run along a whole coast. None for a city with none, or under a million people unless an area is named after it (then the city is what is
    meant, and its outline tells it from the area)."""
    from shapely.geometry import Point
    pl = _basemap(PLACES)
    pt = Point(lon, lat)
    near = pl.iloc[pl.sindex.query(pt.buffer(0.2))]
    if not len(near):
        return None
    row = near.loc[near["pop_max"].astype(float).idxmax()]
    people = float(row["pop_max"]) / 1e6
    metro = float(row["pop_max"]) >= limits.get("place_metro_people") and not named_area
    if not metro and not named_area:
        return None
    centre = row.geometry
    km = max(15.0, min(60.0, 15.0 * people ** 0.5)) if metro else max(5.0, min(25.0, 6.0 * people ** 0.5))
    ua = _basemap(URBAN)
    parts = sorted((q for g in ua.iloc[ua.sindex.query(centre.buffer(0.02), predicate="intersects")].geometry for q in getattr(g, "geoms", [g])), key=lambda q: q.distance(centre))
    if not parts:
        return None
    reach = _buffer(centre, km)
    if not metro:
        out = parts[0].intersection(reach)
    else:
        from shapely.ops import unary_union
        out = unary_union([q.intersection(reach) for q in parts if q.intersects(reach)])
    return None if out.is_empty else (out, metro)


def landform_place(text: str, *, fetch: bool = True, opener=None) -> dict | None:
    """5.22.0 (run day 5, item 14): a peak or another landform by name and country ("Mount Fuji, Japan") from GeoNames' class T features
    (landform.py), or None. A name with no country is not looked up (each country's file is read on its own)."""
    parts = [p.strip() for p in str(text).split(",") if p.strip()]
    if len(parts) != 2:
        return None
    import resolve_places
    cc = resolve_places.country_of(parts[1])
    if not cc:
        return None
    try:
        import landform
        return landform.find(parts[0], cc, fetch=fetch and os.environ.get("GMAP_OFFLINE") != "1" or opener is not None, opener=opener)
    except Exception:  # noqa: BLE001 - no GeoNames here: the error below asks for another form
        return None


def district_place(text: str, *, fetch: bool = True, http=None) -> dict | None:
    """5.25.11 (run 18, item 53 issue 1): a district of a city by name and country ("Downtown Core, Singapore", a planning area no gazetteer
    of towns holds), from OpenStreetMap: a boundary or place area of that name inside the country, framed by its bounds. The answer is cached
    under the working folder's osm-places/. None when the name has no country, nothing matches, or Overpass does not answer."""
    import hashlib
    import json
    parts = [p.strip() for p in str(text).split(",") if p.strip()]
    if len(parts) != 2:
        return None
    import resolve_places
    cc = resolve_places.country_of(parts[1])
    if not cc:
        return None
    nm = parts[0].replace('"', "")
    kinds = "|".join(resolve_places.kinds()["district"]["osm_places"])
    q = (f'[out:json][timeout:25];\narea["ISO3166-1"="{cc}"][admin_level=2]->.c;\n(\n  relation["name"="{nm}"]["boundary"](area.c);\n'
         f'  relation["name"="{nm}"]["place"~"^({kinds})$"](area.c);\n  way["name"="{nm}"]["place"~"^({kinds})$"](area.c);\n);\nout bb tags;')
    try:
        import gmap_common as _gc
        cache = _gc.workdir() / "osm-places" / f"district-{hashlib.sha256(q.encode('utf-8')).hexdigest()[:16]}.json"
        if cache.exists():
            doc = json.loads(cache.read_text(encoding="utf-8"))
        else:
            if not fetch or os.environ.get("GMAP_OFFLINE") == "1":
                return None
            import ogc_http as oh
            import osm
            h = http or oh.SafeHTTP(limits={"timeout_s": 40, "max_bytes": 5_000_000, "retries": 0})
            doc, _host, _tried = osm._post_overpass(q, h, lambda _s: None, osm.MIRRORS[:2])
            cache.parent.mkdir(parents=True, exist_ok=True)
            cache.write_text(json.dumps(doc), encoding="utf-8")
    except Exception:  # noqa: BLE001 - no Overpass here: the error below asks for another form (a bbox)
        return None
    els = [e for e in (doc or {}).get("elements") or [] if e.get("bounds")]
    if not els:
        return None
    els.sort(key=lambda e: (0 if e.get("type") == "relation" else 1, 0 if (e.get("tags") or {}).get("boundary") else 1))
    b = els[0]["bounds"]
    from shapely.geometry import box as _box
    geom = _box(float(b["minlon"]), float(b["minlat"]), float(b["maxlon"]), float(b["maxlat"]))
    tg = els[0].get("tags") or {}
    kind = tg.get("place") or (f"admin level {tg.get('admin_level')}" if tg.get("admin_level") else tg.get("boundary") or "area")
    return {"name": tg.get("name:en") or tg.get("name") or nm, "outline": geom, "where": cc, "district": True, "kind": kind,
            "lon": geom.centroid.x, "lat": geom.centroid.y, "source": "OpenStreetMap contributors (ODbL)"}


def marine_shape(name: str) -> tuple:
    """(the water of a named sea with its own arms, its kind). The frame is the water and its shores; nothing is masked."""
    from shapely.ops import unary_union
    d = _basemap(MARINE)
    hit = d[d["name"].fillna("").map(name_key) == name_key(name)]
    core = unary_union(list(hit.geometry.values))
    # its own arms: the smaller named seas that meet it (the Mediterranean's Alboran, Tyrrhenian, Adriatic, Ionian and Aegean seas), never a
    # larger water it opens onto (the Atlantic)
    area = gk.measure(d, "EPSG:6933").geometry.area
    near = d[d.geometry.intersects(core.buffer(0.05)) & (area < float(area[hit.index].sum())) & ~d.index.isin(hit.index)]
    near = near[near["featurecla"].fillna("").isin(["sea", "gulf", "bay", "strait", "channel", "sound"])]
    return (unary_union([core, *near.geometry.values]) if len(near) else core), str(hit["featurecla"].iloc[0] or "sea")


@dataclass
class Shaped:
    """A place's shape and what a map says of it."""
    geometry: object
    source: str
    name: str
    definition: str
    members: list = field(default_factory=list)
    grow_km: float | None = None
    cut_round: bool = False                                 # its edge is partly a circle round the city, not its limits


def _members_of(r: dict, base: Path | None, fetch_admin2=None) -> tuple:
    from shapely.ops import unary_union
    geoms, sources, members = [], [], []
    for m in r["members"]:
        if isinstance(m, dict):
            g, s_, _hit = admin2_shape(m, base, fetch_admin2)
            members += [f"{m['in']}:{n}" for n in m["names"]]
        else:
            try:
                g, s_, _n = admin_shape(m, base)
            except RegionError:
                if m in (r.get("grouped") or ()):
                    continue                              # a territory the world's tables draw with the country it belongs to
                raise
            members.append(str(m))
        geoms.append(g)
        sources.append(s_)
    return _without_gaps(unary_union(geoms), r["members"]), sources, members


def _without_gaps(geom, members: list):
    """Areas put together without the gaps between their own outlines: a hole that no other first-level area fills is one. The boroughs of London,
    generalized one by one, leave holes as large as Islington between them, and what lies there was not in London."""
    import shapely
    parts = [p for p in shapely.get_parts(geom) if p.geom_type == "Polygon"]
    holes = [shapely.Polygon(h) for p in parts for h in p.interiors]
    if not holes:
        return geom
    a1 = _basemap(ADMIN1)
    others = a1[~a1["iso_3166_2"].isin([str(m) for m in members])]
    near = others.geometry.to_numpy()
    gaps = [h for h in holes if shapely.area(shapely.intersection(near[shapely.intersects(near, h)], h)).sum() < h.area / 2]
    return shapely.union_all([geom, *gaps]) if gaps else geom


def shape_of(ans: dict, base: Path | None = None, *, fetch_admin2=None, point: bool = False) -> Shaped:
    """The shape of a place the resolver named, by its kind. `point` frames a city round its point, for a reach the person gave."""
    from shapely.geometry import Point, box
    import resolve_places
    kind, name = ans["kind"], ans["name"]
    if kind == "world":
        w = resolve_places.continents()["world"]
        return Shaped(box(*w["frame"]), "a box", name, w["says"])
    if kind == "continent":
        return Shaped(continent_shape(name), "Natural Earth 1:110m countries", name, f"the countries of {name} (Natural Earth), within its usual frame")
    if kind in ("country", "admin1"):
        g, src, nm = admin_shape(ans["code"], base)
        return Shaped(g, src, nm, ans["code"], [ans["code"]])
    if kind == "region":
        r = next(x for x in resolve_places.named_regions(base) if x["name"] == name)
        g, srcs, members = _members_of(r, base, fetch_admin2)
        note = (r.get("note") or f"{len(r['members'])} member area(s)") + (" (your own regions file)" if r.get("origin") == "yours" else "")
        return Shaped(g, "; ".join(dict.fromkeys(srcs)), name, note, members)
    if kind in ("county", "metro"):
        own = _own_shapes(ans["cc"])
        if kind == "metro":
            g, src, title = own.metro_shape(ans["code"])
            return Shaped(g, src, title, f"the metropolitan area {title}", [title])
        parent, full = own.county_by_code(ans["code"])
        g, src, _hit = admin2_shape({"in": parent, "names": [full]}, base)
        return Shaped(g, src, ans["label"], f"the county {full} ({parent}, code {ans['code']})", [f"{parent}:{full}"])
    if kind == "sea":
        g, says = marine_shape(name)
        return Shaped(g, "Natural Earth 1:10m named marine areas", name, f"the {says} {name} and its shores (Natural Earth named marine areas)", [name])
    if kind == "lake":
        d = _basemap(LAKES)
        return Shaped(d[d["ne_id"].astype(str) == ans["code"]].geometry.union_all(), "Natural Earth 1:10m lakes (bundled)", name, f"the lake {name} (Natural Earth)", [name])
    if kind == "physical":
        d = _basemap(PHYSICAL)
        return Shaped(d[d["code"] == ans["code"]].geometry.union_all(), "Natural Earth 1:10m physical regions (bundled, generalised)", name,
                      f"{name} as Natural Earth draws it, generalised", [name])
    at, src = Point(ans["lon"], ans["lat"]), {"gazetteer": "Natural Earth and GeoNames (CC BY 4.0)"}.get(ans["origin"], "GeoNames (CC BY 4.0)")
    if kind in ("peak", "undersea"):
        el = f", {ans['code']}" if kind == "peak" and ans.get("code") else ""
        return Shaped(at, src, name, f"{ans['label']}{el}", [name], float(ans["reach_km"]))
    own = _own_shapes(ans["cc"])
    g = own.town_outline(name, ans["a1"]) if own is not None and ans["a1"] else None
    if g is not None:
        return Shaped(g, "US Census Bureau, cartographic boundary places (1:500,000)", name, f"the town of {name} ({ans['a1']}, US Census place outline)", [name])
    area = next((x for x in ans.get("also") or [] if x["kind"] == "admin1" and x["cc"] == ans["cc"]), None)
    if area is not None and not point and kind == "city":
        try:
            g, asrc, _nm = admin_shape(area["code"], base)
        except RegionError:                                     # its boundary file cannot be read here (Nairobi with no network): the city as it was
            g = None
        if g is not None and _km2(g) <= limits.get("city_own_area_max") and g.buffer(0.05).contains(at):
            # Paris, Berlin, Vienna and Prague are their own first-level areas: the city's limits are that area's
            return Shaped(g, asrc, name, f"the city of {name}, which is its own first-level area ({area['code']})", [area["code"]])
    urban = None if point or own is not None or kind != "city" else city_outline(ans["lon"], ans["lat"], area is not None)
    if urban is not None and urban[1]:
        return Shaped(urban[0], "Natural Earth populated places and urban areas", f"Greater {name}",
                      f"Greater {name} ({ans['cc']}, the Natural Earth urban area round the city; buffer_km frames the city's point instead)", [f"Greater {name}"], cut_round=True)
    if urban is not None:
        return Shaped(urban[0], "Natural Earth populated places and urban areas", name,
                      f"the city of {name} ({ans['cc']}, Natural Earth urban area); the area of that name is admin: {area['code']}", [name], cut_round=True)
    return Shaped(at, src, name, f"the {'district' if kind == 'district' else 'town'} of {ans['label']}", [name], float(ans["reach_km"]))


# ---------------------------------------------------------------------------------------------------------------- resolving
def _beyond(text: str) -> dict | None:
    """A place the bundled gazetteer has not got, from the larger ones: a town of a thousand people or more (GeoNames), a landform with its
    country (GeoNames), a district of a city with its country (OpenStreetMap). Each is read from the cache, else fetched when the network allows."""
    import resolve_places
    town = town_place(text)
    if town is not None:
        cc, _dash, a1 = str(town.get("where") or "").partition("-")
        return {"kind": "city", "name": town["name"], "cc": cc, "a1": f"{cc}-{a1}" if a1 else "", "code": "", "lon": town["lon"], "lat": town["lat"], "origin": "geonames",
                "label": f"{town['name']} ({town['where']}, GeoNames)", "reach_km": resolve_places.town_reach(town.get("people"), TOWN_BUFFER_KM), "also": []}
    lf = landform_place(text)
    if lf is not None:
        el = f"{lf['elevation']:,.0f} m" if lf.get("elevation") is not None else ""
        return {"kind": "peak", "name": lf["name"], "cc": lf["country"], "a1": "", "code": el, "lon": lf["lon"], "lat": lf["lat"], "origin": "geonames",
                "label": f"{lf['name']} ({lf['country']}, GeoNames {lf['code']})", "reach_km": resolve_places.kinds()["peak"]["reach_km"], "also": []}
    return None


def _no_place(text: str, ans: dict) -> RegionError:
    """What to write instead, for a name that means no one place: the three nearest, each as it can be written, and the other ways to say where."""
    near = "; ".join(f"\"{n['label']}\"" + (f" ({n['code']})" if n["kind"] in ("country", "admin1") else f" ({n['says']})") for n in ans.get("near") or [])
    return RegionError(f"no confident match for the place '{text}' ({ans.get('why', '').split(': write')[0]})" + (f"; the nearest are {near}" if near else "")
                       + ". Name it with its state or country (\"Bellevue, Washington\", \"Mount Fuji, Japan\", \"Downtown Core, Singapore\"), give admin: with its ISO code, or add it to .geo-mapping/regions.yaml")


def place_shape(text: str, base: Path | None = None, *, around: str = "", fetch_admin2=None, point: bool = False) -> tuple[Shaped, dict]:
    """(the shape of a place by its name, the place as the resolver names it), or RegionError with the three nearest."""
    import resolve

    def named(a: dict) -> dict:
        return {k: a.get(k) for k in ("kind", "name", "cc", "a1", "code", "label")}
    ans = resolve.place(text, around, base=base)
    split = not ans["sure"] and ans["confidence"] > 0 and len(ans.get("near") or []) > 1
    if (not ans["sure"] and not split) or ans.get("unsaid"):
        wider = _beyond(text)
        if wider is not None:
            return shape_of(wider, base, point=point), named(wider)
        if not ans["sure"]:
            d = district_place(text)
            if d is not None:
                return Shaped(d["outline"], d["source"], d["name"], f"{d['name']} ({d['where']}, the bounds of OpenStreetMap's {d['kind']} of that name)", [d["name"]]), \
                    named({"kind": "district", "name": d["name"], "cc": d["where"], "a1": "", "label": f"{d['name']}, {d['where']}"})
    if not ans["sure"]:
        raise _no_place(text, ans)
    return shape_of(ans, base, fetch_admin2=fetch_admin2, point=point), named(ans)


def _several(text: str, base, around: str) -> list[str]:
    """The codes of the states or countries of a list ("Washington and Oregon", "Kenya, Uganda and Tanzania"); [] for one place, whose own name
    may hold an "and" (Bosnia and Herzegovina), and for a list with a name that is not one."""
    import resolve
    parts = [p.strip() for p in re.split(r",\s*(?:and\s+)?|\s+and\s+|\s*&\s*", text) if p.strip()]
    if len(parts) < 2 or not re.search(r"\band\b|&", text) or resolve.place(text, around, base=base)["sure"]:
        return []
    got = [resolve.place(p, text, base=base) for p in parts]
    if len(got) > 2 and re.search(r",\s*(?!and\b)[^,&]+$", text) and got[-1]["sure"] and got[-1].get("kind") == "country" and not re.search(r"(\band\b|&)[^,]*$", text) \
            and all(g["sure"] and g.get("kind") != "country" and g.get("cc") == got[-1].get("cc") for g in got[:-1]):
        got = got[:-1]                                             # "New South Wales and Victoria, Australia": the country only says where they are
    return [str(g["code"]) for g in got] if all(g["sure"] and g.get("kind") in ("admin1", "country", "state") and g.get("code") for g in got) else []


def resolve(block, base: Path | None = None, *, fetch_admin2=None, around: str = "") -> Region:
    """One region block (or a string: a place name or a code) -> Region. `around` is the ask the name stands in: the other places it names
    decide between two of one name."""
    if isinstance(block, str):
        block = {"admin": block} if CODE.match(block.strip().upper()) and block.strip().isupper() else {"place": block}
    if not isinstance(block, dict) or not any(k in block for k in KEYS):
        raise RegionError(f"region needs one of {', '.join(KEYS)}")
    from shapely.ops import unary_union
    fell_back = _fallbacks(clear=True)
    geoms, sources, notes, members, name, definition, who = [], [], [], [], None, None, None
    if "place" in block:
        many = _several(str(block["place"]), base, around)
        if many:
            block = {**{k: v for k, v in block.items() if k != "place"}, "admin": many}
    rough = False
    if "place" in block:
        sh, who = place_shape(str(block["place"]), base, around=around, fetch_admin2=fetch_admin2, point=bool(block.get("buffer_km")))
        if sh.grow_km and not block.get("buffer_km"):
            block = {**block, "buffer_km": sh.grow_km}
        rough = sh.cut_round or bool(sh.grow_km) or (sh.geometry.geom_type == "Point")
        geoms, sources, members, name, definition = [sh.geometry], [sh.source], list(sh.members), sh.name, sh.definition
        notes.append(f"region '{name}': {definition}" + (f", framed {float(block['buffer_km']):g} km around it" if sh.grow_km else ""))
    if "admin" in block:
        import admin1_now                                  # 5.25.16: a code whose unit has merged since names the unit it is in now
        codes = [admin1_now.now_code(c) if isinstance(c, str) else c
                 for c in (block["admin"] if isinstance(block["admin"], (list, tuple)) else [block["admin"]])]
        nm = []
        for c in codes:
            g, s, n = admin_shape(str(c), base)
            geoms.append(g)
            sources.append(s)
            nm.append(n)
            members.append(str(c).upper())
        name = name or (" and ".join(nm) if len(nm) < 4 else ", ".join(nm[:3]) + f" and {len(nm) - 3} more")
        definition = definition or ", ".join(str(c).upper() for c in codes)
    if "admin2" in block:
        g, s, hit = admin2_shape(block["admin2"], base, fetch_admin2)
        geoms.append(g)
        sources.append(s)
        members += [f"{block['admin2']['in']}:{n}" for n in block["admin2"]["names"]]
        name = name or f"{len(block['admin2']['names'])} areas of {block['admin2']['in']}"
        definition = definition or ", ".join(block["admin2"]["names"])
    if "file" in block:
        import geo_io
        p = Path(str(block["file"]))
        p = p if p.is_absolute() or base is None else base / p
        if not p.is_file():
            raise RegionError(f"region file {block['file']} not found")
        r = geo_io.read(p)
        gdf = gk.lonlat(r.gdf)
        geoms.append(gdf.geometry.union_all())
        sources.append(f"the person's file {p.name}")
        name = name or p.stem.replace("_", " ")
        definition = definition or f"the shapes in {p.name}"
    if "bbox" in block:
        from shapely.geometry import box
        b = [float(v) for v in block["bbox"]]
        geoms.append(box(*b))
        sources.append("a box")
        name = name or "the box " + ", ".join(f"{v:g}" for v in b)
        definition = definition or "a lon/lat box"
    if "h3" in block:
        import hexbin
        import shapely
        h3 = hexbin._h3()
        cells = [str(c) for c in block["h3"]]
        geoms.append(unary_union([shapely.Polygon([(lng, lat) for lat, lng in h3.cell_to_boundary(c)]) for c in cells]))
        sources.append("H3 cells")
        name = name or f"{len(cells)} H3 cell(s)"
        definition = definition or "H3 cells"
    geom = unary_union(geoms)
    if block.get("buffer_km"):
        geom = _buffer(geom, float(block["buffer_km"]))
        definition += f", grown by {float(block['buffer_km']):g} km"
    if not geom.is_valid:
        geom = geom.buffer(0)
    reg = Region(geometry=geom, name=str(block.get("name") or name), definition=str(definition), sources=list(dict.fromkeys(sources)),
                 notes=notes, members=members, place=who, round=rough and len(geoms) == 1)
    _partitions(reg)
    for sev, why in dict.fromkeys(fell_back()):                 # never a silent coarse outline
        reg.findings.append({"id": "MAP-REG-004", "severity": "WARN" if sev == "WARN" else "INFO", "message": f"region {reg.name}: {why}, so its outline comes from the bundled "
                             "coarser counties (the outline is drawn from them; a hex grid completed to it can count a few cells differently); "
                             "run ref_fetch.py fetch for them on a computer with network, then build again"})
    return reg


def _fallbacks(clear: bool = False):
    """A reader of the reasons a country's own shape modules fell back to coarser ones, since it was cleared."""
    import country_profile
    import importlib
    mods = [importlib.import_module(m) for m in country_profile.shape_modules()]
    for m in mods if clear else ():
        m.FALLBACK.clear()
    return lambda: [why for m in mods for why in m.FALLBACK]


def _partitions(reg: Region) -> None:
    """The countries and first-level areas the region touches, and the parts its fetches split into by each country's profile (`split`)."""
    a1 = _basemap(ADMIN1)
    g = reg.geometry
    inner = g.buffer(-INSET_DEG)                     # two boundary sources never line up exactly: a shared border is not a partition
    if not inner.is_empty and inner.area > g.area * 0.2:
        g = inner
    try:
        cand = a1.iloc[a1.sindex.query(g, predicate="intersects")]
    except Exception:  # noqa: BLE001
        cand = a1[a1.geometry.intersects(g)]
    keep = []
    ga = g.area or 1e-12
    for _i, row in cand.iterrows():
        inter = row.geometry.intersection(g).area
        if inter / (row.geometry.area or 1e-12) > SLIVER or inter / ga > SLIVER:
            keep.append(row)
    reg.admin1 = sorted({str(r["iso_3166_2"]) for r in keep if r["iso_3166_2"] and str(r["iso_3166_2"]) != "-99"})
    reg.countries = sorted({str(r["iso_a2"]) for r in keep if r["iso_a2"] and str(r["iso_a2"]) not in ("-99", "-1")})
    import country_profile
    reg.partitions = {"countries": reg.countries, "admin1": reg.admin1, "split": country_profile.split(reg.admin1 or reg.countries)}


def region_of(spec: dict, base: Path | None = None) -> Region | None:
    blk = spec.get("region")
    if not blk:
        return None
    return resolve(blk, base)


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description="What a region resolves to: name, definition, countries, admin-1 areas, partitions (no map)")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--spec")
    g.add_argument("--place")
    g.add_argument("--admin", help="comma-separated ISO codes")
    a = ap.parse_args(argv)
    try:
        if a.spec:
            sp = Path(a.spec)
            r = region_of(gc.load_mapspec(sp), sp.parent)
            if r is None:
                print(json.dumps({"ok": False, "message": "the MapSpec has no region: block"}))
                return gc.EXIT_USAGE
        else:
            r = resolve({"place": a.place} if a.place else {"admin": [c.strip() for c in a.admin.split(",") if c.strip()]})
    except RegionError as ex:
        print(json.dumps({"ok": False, "findings": [{"id": ex.rule, "severity": "BLOCK", "message": str(ex)}]}, indent=2))
        return ex.code
    print(json.dumps({"ok": True, **r.record(), "notes": r.notes}, indent=2))
    return gc.EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
