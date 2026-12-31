"""geom: the geometry kernel (docs/spec-fix-the-class-2026-12-24.md, 5.6).

The one module that holds lon/lat bounds, and that cuts, clips, densifies, projects and simplifies geometry. Every other module asks here: a
longitude box worked out by hand is right until the data crosses 180 degrees or goes round a pole (class date-line-poles).

    Bounds(west, south, east, north)      a window in degrees. West may be greater than east: the window then crosses 180 degrees
        .parse(value)                     from a Bounds, or any four numbers in that order
        .world() .cap(lat)                the whole world; everything poleward of a parallel (negative: the southern cap)
        .from_points(lons, lats)          the window that holds the points, across 180 degrees where that is the narrow way
        .from_geometry(geoms, crs=None)   the same for shapes, in degrees or in any projection
        .from_window(box, crs)            the ground a rectangle on a projected sheet shows
        .union_all([...])                 the window that holds them all
        .span .height .crosses_180 .whole_turn .pole .center .size_km
        .union(b) .intersection(b) .pad(...) .contains(lon, lat) .covers(b) .intersects(b)
        .to_boxes() .to_geometry() .plain() .unrolled() .as_list(digits) .round_out(digits)

    project(layer, crs)       a layer moved to a projection so that it can be drawn: cut where the projection cuts the world, joined where the file was
                              cut and the projection is not, kept to the part of the globe the projection can show, its long edges bent, every
                              number finite and every area valid. To degrees: areas across 180 degrees in two, areas round a pole closed on it
    measure(layer, crs)       a layer moved to a CRS to be measured: every row and every vertex as it is
    sheet_box(ground, crs)    the box on a sheet that holds a window in degrees, or shapes: a frame is made from this, never from four corners
    box_of(layer)             the box of a layer in its own numbers, what is not a number left out
    outline(shape)            the edge of an area in degrees without the cuts at 180 degrees, at the poles and at the end of Web Mercator
    valid(shapes)             areas made valid, and still areas
    polar(crs) cut_lon(crs)   whether a projection looks down on a pole; the meridian it cuts the world along
    source_fits(bounds, ..)   how much of a window a source that ends at a parallel can serve (a Web Mercator tile set near 85 degrees)
    to_scale(layer, mm)       a layer thinned to what the sheet can show, when it holds more vertices than a drawing has use for
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from functools import lru_cache

EPS_DEG = 1e-9                    # two longitudes this near are one
EDGE_DEG = 1e-6                   # a vertex this near 180 degrees or a pole lies on it
LAT_SLACK_DEG = 0.01              # published files write the poles a hair past 90
KM_PER_DEG_LAT = 110.574
KM_PER_DEG_LON = 111.32           # at the equator
EARTH_KM = 6371.0088


class GeomError(ValueError):
    """Geometry or a window that cannot be used, said in a sentence."""


def _limit(name: str) -> float:
    import limits
    return limits.get(name)


@lru_cache(maxsize=256)
def _transformer(src: str, dst: str):
    from pyproj import Transformer
    return Transformer.from_crs(src, dst, always_xy=True)


def transformer(src, dst="EPSG:4326"):
    """The pyproj transformer from one CRS to another, x before y, kept for the next call."""
    return _transformer(_crs_text(src), _crs_text(dst))


def _crs_text(crs) -> str:
    if isinstance(crs, str):
        return crs
    from pyproj import CRS
    return _text_of(CRS.from_user_input(crs))


@lru_cache(maxsize=256)
def _text_of(c) -> str:
    from pyproj import CRS
    code = c.to_authority()
    return f"{code[0]}:{code[1]}" if code and CRS.from_authority(*code) == c else c.to_wkt()


def is_degrees(crs) -> bool:
    """Whether a CRS is longitude and latitude. No CRS counts as degrees."""
    if crs is None:
        return True
    from pyproj import CRS
    return CRS.from_user_input(crs).is_geographic


# --------------------------------------------------------------------------------------------------------------------------------- longitudes

def wrap_lon(lon):
    """A longitude, or an array of them, between -180 and 180. A value already there is returned as it is."""
    if hasattr(lon, "__len__"):
        import numpy as np
        a = np.asarray(lon, dtype=float)
        return np.where((a < -180.0) | (a > 180.0), (a + 180.0) % 360.0 - 180.0, a)
    return lon if -180.0 <= lon <= 180.0 else (lon + 180.0) % 360.0 - 180.0


def _narrowest_arc(lo, hi) -> tuple[float, float]:
    """(west, east) of the stretch of longitude that holds every stretch lo..hi (degrees, hi >= lo, any turn). It is the ordinary box between -180 and
    180, or the one across 180 degrees where that is narrower by a real amount: what lies all round the world keeps the ordinary reading."""
    import numpy as np
    lo, hi = np.atleast_1d(np.asarray(lo, dtype=float)), np.atleast_1d(np.asarray(hi, dtype=float))
    width = hi - lo
    if (width >= 360.0 - EPS_DEG).any():
        return -180.0, 180.0
    lo = np.where((lo < -180.0) | (lo > 180.0) | ((lo == 180.0) & (width > 0)), (lo + 180.0) % 360.0 - 180.0, lo)
    hi = lo + width
    west, east = float(lo.min()), float(hi.max())
    over = east > 180.0 + EPS_DEG                                # a stretch crosses 180 degrees itself
    if not over and east - west <= 180.0:
        return west, min(east, 180.0)
    las, his = np.concatenate([lo - 360.0, lo, lo + 360.0]), np.concatenate([hi - 360.0, hi, hi + 360.0])
    order = np.argsort(las, kind="stable")
    las, reach = las[order], np.maximum.accumulate(his[order])
    gap = las[1:] - reach[:-1]
    gap[(reach[:-1] < -180.0 - EPS_DEG) | (reach[:-1] > 180.0 + EPS_DEG)] = -1.0
    k = int(np.argmax(gap))
    plain_gap = 0.0 if over else 360.0 - (east - west)
    if gap[k] < plain_gap + _limit("cross_180_gain_deg"):
        return (-180.0, 180.0) if over else (west, min(east, 180.0))
    return float(las[k + 1]), float(reach[k]) + 360.0


# --------------------------------------------------------------------------------------------------------------------------------- Bounds

@dataclass(frozen=True, slots=True)
class Bounds:
    """A window in degrees: west, south, east, north. West greater than east means that it crosses 180 degrees; -180 to 180 is the whole turn.
    It reads as four numbers (`w, s, e, n = b`), never holds NaN, and is never upside down."""
    west: float
    south: float
    east: float
    north: float

    def __post_init__(self):
        w, s, e, n = (float(v) for v in (self.west, self.south, self.east, self.north))
        if not all(math.isfinite(v) for v in (w, s, e, n)):
            raise GeomError(f"a window needs four numbers; {w:g}, {s:g}, {e:g}, {n:g} has one that is not")
        if s > n:
            raise GeomError(f"the south edge ({s:g}) lies north of the north edge ({n:g}); the order is west, south, east, north")
        if s < -90.0 - LAT_SLACK_DEG or n > 90.0 + LAT_SLACK_DEG or max(abs(w), abs(e)) > 720.0:
            raise GeomError(f"{w:g}, {s:g}, {e:g}, {n:g} are not degrees; the order is west, south, east, north in longitude and latitude")
        s, n = min(max(s, -90.0), 90.0), min(max(n, -90.0), 90.0)
        if e < w:
            e += 360.0 * math.ceil((w - e) / 360.0)
        span = e - w
        if span >= 360.0 - EPS_DEG:
            w, e = -180.0, 180.0
        else:
            if not -180.0 <= w < 180.0:
                w = (w + 180.0) % 360.0 - 180.0
                e = w + span
            if e > 180.0:
                e = 180.0 if e <= 180.0 + EPS_DEG else e - 360.0
        for k, v in zip(("west", "south", "east", "north"), (w, s, e, n), strict=True):
            object.__setattr__(self, k, v + 0.0)                  # + 0.0: no minus zero

    # ---- reads as four numbers
    def __iter__(self):
        return iter((self.west, self.south, self.east, self.north))

    def __len__(self) -> int:
        return 4

    def __getitem__(self, i):
        return (self.west, self.south, self.east, self.north)[i]

    # ---- made from
    @classmethod
    def parse(cls, value) -> Bounds:
        """A Bounds, or four numbers west, south, east, north (a list, a tuple, a numpy row)."""
        if isinstance(value, cls):
            return value
        try:
            v = [float(x) for x in value]
        except (TypeError, ValueError):
            raise GeomError(f"a window is four numbers, west, south, east, north; not {value!r}") from None
        if len(v) != 4:
            raise GeomError(f"a window is four numbers, west, south, east, north; {len(v)} were given")
        return cls(*v)

    @classmethod
    def world(cls, south: float = -90.0, north: float = 90.0) -> Bounds:
        return cls(-180.0, south, 180.0, north)

    @classmethod
    def cap(cls, lat: float) -> Bounds:
        """Everything poleward of a parallel: cap(60) is the Arctic from 60 N, cap(-60) the Antarctic from 60 S."""
        return cls(-180.0, lat, 180.0, 90.0) if lat > 0 else cls(-180.0, -90.0, 180.0, lat)

    @classmethod
    def about(cls, lon: float, lat: float, dlon: float, dlat: float) -> Bounds:
        """The window that runs `dlon` and `dlat` degrees either side of a point; it stops at the poles and goes on over 180 degrees."""
        if dlon >= 180.0:
            return cls(-180.0, max(-90.0, lat - dlat), 180.0, min(90.0, lat + dlat))
        return cls(lon - dlon, max(-90.0, lat - dlat), lon + dlon, min(90.0, lat + dlat))

    @classmethod
    def from_points(cls, lons, lats) -> Bounds | None:
        """The window that holds every point; None when there is none. Points that are not numbers are left out."""
        import numpy as np
        lon, lat = np.atleast_1d(np.asarray(lons, dtype=float)), np.atleast_1d(np.asarray(lats, dtype=float))
        ok = np.isfinite(lon) & np.isfinite(lat)
        if not ok.any():
            return None
        lon, lat = lon[ok], lat[ok]
        w, e = _narrowest_arc(lon, lon)
        return cls(w, float(lat.min()), e, float(lat.max()))

    @classmethod
    def from_geometry(cls, geoms, crs=None) -> Bounds | None:
        """The window that holds the shapes: a GeoDataFrame, a GeoSeries, one shape or an array of them. `crs`: what their numbers are in
        (a layer says it itself; none means degrees). An edge that jumps more than half the way round the world is read as crossing 180 degrees (a
        plain rectangle excepted: it is a window somebody wrote), and an area that goes round a pole holds it. None when there is no shape."""
        import numpy as np
        import shapely
        if hasattr(geoms, "crs"):
            crs = geoms.crs if crs is None else crs
        if hasattr(geoms, "geometry") and hasattr(geoms, "crs"):
            geoms = geoms.geometry.values
        arr = np.atleast_1d(np.asarray(geoms, dtype=object))
        arr = arr[~(shapely.is_missing(arr) | shapely.is_empty(arr))]
        if not len(arr):
            return None
        return _bounds_of_degrees(arr) if is_degrees(crs) else _bounds_of_projected(arr, crs)

    @classmethod
    def of(cls, ground) -> Bounds | None:
        """The window of a layer, or four numbers as they are: for a caller that is given either."""
        return cls.from_geometry(ground) if hasattr(ground, "geometry") and hasattr(ground, "crs") else cls.parse(ground)

    @classmethod
    def from_window(cls, window, crs=None) -> Bounds | None:
        """The ground that a rectangle x0, y0, x1, y1 on a sheet in `crs` shows: its curved edges, the pole it holds and the 180th meridian it
        crosses are all counted, which the four corners alone miss. None when no part of it shows the Earth."""
        x0, y0, x1, y1 = (float(v) for v in window)
        if is_degrees(crs):                                       # a sheet in degrees may show more than the Earth: a net of the globe's faces does
            s, n = max(y0, -90.0), min(y1, 90.0)
            return None if s > n else cls(x0, s, x1, n)
        if not all(math.isfinite(v) for v in (x0, y0, x1, y1)):
            raise GeomError(f"the sheet's window has an edge that is not a number ({x0:g}, {y0:g}, {x1:g}, {y1:g})")
        import shapely
        return _bounds_of_projected([shapely.box(min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))], crs, whole_sheet=True)

    @classmethod
    def union_all(cls, bounds) -> Bounds | None:
        """The window that holds every one of them (None among them is passed over)."""
        bs = [cls.parse(b) for b in bounds if b is not None]
        if not bs:
            return None
        w, e = _narrowest_arc([b.west for b in bs], [b.west + b.span for b in bs])
        return cls(w, min(b.south for b in bs), e, max(b.north for b in bs))

    # ---- what it is
    @property
    def crosses_180(self) -> bool:
        return self.west > self.east

    @property
    def span(self) -> float:
        """How many degrees of longitude it runs, 0 to 360."""
        return self.east - self.west + (360.0 if self.west > self.east else 0.0)

    @property
    def height(self) -> float:
        return self.north - self.south

    @property
    def whole_turn(self) -> bool:
        return self.span >= 360.0 - EPS_DEG

    @property
    def pole(self) -> int:
        """1 when it holds the North Pole, -1 the South Pole, 0 neither (or both: the whole world is no polar view)."""
        if not self.whole_turn:
            return 0
        return int(self.north >= 90.0 - EDGE_DEG) - int(self.south <= -90.0 + EDGE_DEG)

    @property
    def covers_pole(self) -> bool:
        return self.whole_turn and (self.north >= 90.0 - EDGE_DEG or self.south <= -90.0 + EDGE_DEG)

    def round_pole(self, reach: float = 84.0, edge: float = 30.0) -> int:
        """1 for ground round the North Pole, -1 round the South Pole, that a view on that pole shows: more than half the way round, past the parallel
        `reach`, and nothing nearer the equator than `edge`. 0 for the rest."""
        if self.span <= 180.0:
            return 0
        return int(self.north >= reach and self.south >= edge) - int(self.south <= -reach and self.north <= -edge)

    @property
    def center(self) -> tuple[float, float]:
        """(longitude, latitude) of its middle; the pole itself for a cap round one."""
        if self.pole:
            return 0.0, 90.0 * self.pole
        return wrap_lon(self.west + self.span / 2), (self.south + self.north) / 2

    @property
    def size_km(self) -> tuple[float, float]:
        """(across, up) in kilometres at its middle latitude; the diameter both ways for a cap round a pole."""
        if self.pole:
            d = 2 * self.height * KM_PER_DEG_LAT
            return d, d
        return self.span * KM_PER_DEG_LON * math.cos(math.radians((self.south + self.north) / 2)), self.height * KM_PER_DEG_LAT

    # ---- asked about
    def contains(self, lon, lat, tol: float = EPS_DEG):
        """Whether a point (or each point of two arrays) lies in it, its edge included."""
        import numpy as np
        lo, la = np.asarray(lon, dtype=float), np.asarray(lat, dtype=float)
        with np.errstate(invalid="ignore"):
            at = (lo - self.west) % 360.0
            polar = (np.abs(la) >= 90.0 - EPS_DEG) if self.covers_pole else False
            ok = ((at <= self.span + tol) | (at >= 360.0 - tol) | polar) & (la >= self.south - tol) & (la <= self.north + tol)
        return bool(ok) if ok.ndim == 0 else ok

    def covers(self, other, tol: float = EPS_DEG) -> bool:
        """Whether the whole of another window lies in it."""
        o = Bounds.parse(other)
        if o.south < self.south - tol or o.north > self.north + tol:
            return False
        at = (o.west - self.west) % 360.0
        at = 0.0 if at >= 360.0 - tol else at
        return self.whole_turn or at + o.span <= self.span + tol

    def intersects(self, other) -> bool:
        return self.intersection(other) is not None

    # ---- combined
    def union(self, other) -> Bounds:
        return Bounds.union_all([self, other])

    def intersection(self, other) -> Bounds | None:
        """The window both share, edges included; None when they share nothing. Two windows that meet at both ends share two pieces: the narrowest
        window round both pieces is returned."""
        o = Bounds.parse(other)
        s, n = max(self.south, o.south), min(self.north, o.north)
        if s > n:
            return None
        if self.whole_turn or o.whole_turn:
            a = o if self.whole_turn else self
            return Bounds(a.west, s, a.west + a.span, n)
        lo, hi = [], []
        for k in (-360.0, 0.0, 360.0):
            a, b = max(self.west, o.west + k), min(self.west + self.span, o.west + k + o.span)
            if b >= a:
                lo.append(a)
                hi.append(b)
        if not lo:
            return None
        if len(lo) == 1:
            return Bounds(lo[0], s, hi[0], n)
        w, e = _narrowest_arc(lo, hi)
        return Bounds(w, s, e, n)

    def pad(self, deg: float = 0.0, *, share: float = 0.0, km: float = 0.0, stop_at_180: bool = False) -> Bounds:
        """Grown on every side by degrees, by a share of its own size, or by kilometres on the ground (or all three). It stops at the poles, takes the
        whole turn when a distance on the ground reaches one, and crosses 180 degrees when it must (stop_at_180: it does not, for a file or a service
        that ends there)."""
        dlat = deg + share * self.height + km / KM_PER_DEG_LAT
        dlon = deg + share * self.span
        if km > 0:
            r = km / EARTH_KM
            far = math.radians(max(abs(self.south), abs(self.north)))
            dlon = 180.0 if far + r >= math.pi / 2 else dlon + math.degrees(math.asin(min(1.0, math.sin(r) / math.cos(far))))
        s, n = max(-90.0, self.south - dlat), min(90.0, self.north + dlat)
        if s > n:                                                 # a negative pad that eats the whole window leaves its middle
            s = n = (self.south + self.north) / 2
        if self.whole_turn or self.span + 2 * dlon >= 360.0:
            return Bounds(-180.0, s, 180.0, n)
        dlon = max(dlon, -self.span / 2)
        w, e = self.west - dlon, self.west + self.span + dlon
        if stop_at_180 and not self.crosses_180:
            w, e = max(w, -180.0), min(e, 180.0)
        return Bounds(w, s, e, n)

    def clamp_lat(self, limit: float) -> Bounds:
        """Cut to the latitudes -limit to limit (a tile set's end)."""
        s, n = max(-limit, min(limit, self.south)), max(-limit, min(limit, self.north))
        return Bounds(self.west, s, self.west + self.span, n)

    def round_out(self, digits: int = 5) -> Bounds:
        """Rounded so that it never gets smaller."""
        k = 10.0 ** digits
        e = self.west + self.span
        return Bounds(math.floor(self.west * k) / k, max(-90.0, math.floor(self.south * k) / k), math.ceil(e * k) / k, min(90.0, math.ceil(self.north * k) / k))

    # ---- handed on
    def to_boxes(self) -> list[tuple[float, float, float, float]]:
        """One box, or two when it crosses 180 degrees (the eastern hemisphere's first), each with west under east: what a file, a service or a plane
        clip takes."""
        if not self.crosses_180:
            return [(self.west, self.south, self.east, self.north)]
        return [b for b in ((self.west, self.south, 180.0, self.north), (-180.0, self.south, self.east, self.north)) if b[2] > b[0]]

    def to_geometry(self):
        """The window as a shape in degrees: a box, or two."""
        import shapely
        bs = [shapely.box(*b) for b in self.to_boxes()]
        return bs[0] if len(bs) == 1 else shapely.MultiPolygon(bs)

    def plain(self) -> tuple[float, float, float, float]:
        """One box with west under east that holds it: the whole turn when it crosses 180 degrees. Prefer to_boxes()."""
        return (-180.0, self.south, 180.0, self.north) if self.crosses_180 else (self.west, self.south, self.east, self.north)

    def unrolled(self) -> tuple[float, float, float, float]:
        """West, south, east, north with east past 180 when it crosses: for a library that counts longitudes on."""
        return self.west, self.south, self.west + self.span, self.north

    def as_list(self, digits: int | None = None) -> list[float]:
        """Four numbers for a record or a MapSpec."""
        return [v if digits is None else round(v, digits) for v in self]


def _simple(arr):
    """(the single points, lines and areas the shapes are made of, which shape each belongs to): a collection of multi-part shapes is two levels deep."""
    import shapely
    parts, at = shapely.get_parts(arr, return_index=True)
    parts, at2 = shapely.get_parts(parts, return_index=True)
    return parts, at[at2]


def _rings(arr):
    """(every line of the shapes: rings, lines and points as an array of simple shapes, which of them are an area's outer ring)."""
    import numpy as np
    import shapely
    parts, _at = _simple(arr)
    kind = shapely.get_type_id(parts)
    areas = parts[kind == 3]
    outer = shapely.get_exterior_ring(areas)
    rest = parts[(kind != 3) & (kind != 7)]
    out = np.concatenate([outer, rest]) if len(rest) else outer
    return out, np.arange(len(out)) < len(outer)


def _unrolled_runs(lon, idx):
    """(longitudes counted on from vertex to vertex by the short way, whether a step ran exactly from one side of 180 to the other) for lines laid end
    to end, `idx` saying which line each vertex is on."""
    import numpy as np
    d = np.diff(lon)
    same = idx[1:] == idx[:-1]
    turn = np.where(same & (np.abs(d) > 180.0), -np.round(d / 360.0) * 360.0, 0.0)
    whole = same & (np.abs(lon[1:]) >= 180.0 - EDGE_DEG) & (np.abs(lon[:-1]) >= 180.0 - EDGE_DEG) & (np.abs(d) > 180.0)
    shift = np.concatenate([[0.0], np.cumsum(turn)])
    first = np.flatnonzero(np.concatenate([[True], ~same]))       # each line starts its own count
    shift = shift - np.repeat(shift[first], np.diff(np.append(first, len(lon))))
    return lon + shift, first, whole


def _bounds_of_degrees(arr) -> Bounds | None:
    import numpy as np
    import shapely
    b = shapely.total_bounds(arr)
    if not np.isfinite(b).all():
        xy = shapely.get_coordinates(arr)
        return Bounds.from_points(xy[:, 0], xy[:, 1])
    if b[2] - b[0] <= 180.0 and b[0] >= -180.0 and b[2] <= 180.0:                  # no edge can jump, and the plain box is the narrowest
        return Bounds(*(float(v) for v in b))
    lines, outer = _rings(arr)
    xy, idx = shapely.get_coordinates(lines, return_index=True)
    lon, lat = xy[:, 0], xy[:, 1]
    run, first, whole = _unrolled_runs(lon, idx)
    lo, hi = np.minimum.reduceat(run, first), np.maximum.reduceat(run, first)
    for k in np.flatnonzero(outer & (shapely.get_num_coordinates(lines) == 5) & (np.maximum.reduceat(np.abs(run - lon), first) > 0)):
        if shapely.equals(lines[k], shapely.envelope(lines[k]).exterior):
            lo[k], hi[k] = lines[k].bounds[0], lines[k].bounds[2]
    south, north = float(lat.min()), float(lat.max())
    last = np.append(first[1:], len(lon)) - 1
    for k in np.unique(np.searchsorted(first, np.flatnonzero(whole), side="right") - 1):               # it runs along the edge of the world: which way is it written
        as_read, _pole, _changed = _unroll(xy[first[k]:last[k] + 1])
        lo[k], hi[k] = as_read[:, 0].min(), as_read[:, 0].max()
        run[first[k]:last[k] + 1] = as_read[:, 0] if len(as_read) == last[k] + 1 - first[k] else run[first[k]:last[k] + 1]
    winds = outer[idx[first]] & (np.abs(np.abs(run[last] - run[first]) - 360.0) < 1.0)
    for k in np.flatnonzero(winds):                               # an outer ring that goes round the world holds the pole on its side
        mid = float(np.mean(lat[first[k]:last[k] + 1]))
        south, north = (south, 90.0) if mid > 0 else (-90.0, north)
        lo[k], hi[k] = -180.0, 180.0
    w, e = _narrowest_arc(lo, np.minimum(hi, lo + 360.0))
    return Bounds(w, max(-90.0, south) if south >= -90.0 - LAT_SLACK_DEG else south, e, min(90.0, north) if north <= 90.0 + LAT_SLACK_DEG else north)


SHEET_STEPS = 96                  # how finely the edge of a sheet, or of the shapes on it, is followed when it is read back in degrees


def _bounds_of_projected(arr, crs, whole_sheet: bool = False) -> Bounds | None:
    """The window of shapes whose numbers are in a projection. Their edges are followed (a straight edge on the sheet is a curve in degrees), and the
    poles are looked for on the sheet itself."""
    import numpy as np
    import shapely
    arr = np.asarray(arr, dtype=object)
    x0, y0, x1, y1 = shapely.total_bounds(arr)
    if not np.isfinite([x0, y0, x1, y1]).all():
        arr = np.array([g for g in arr if np.isfinite(g.bounds).all()], dtype=object)
        if not len(arr):
            return None
        x0, y0, x1, y1 = shapely.total_bounds(arr)
    step = max(x1 - x0, y1 - y0) / SHEET_STEPS
    lines, outer = _rings(shapely.segmentize(arr, step) if step > 0 else arr)
    xy, idx = shapely.get_coordinates(lines, return_index=True)
    back, out = transformer(crs), transformer("EPSG:4326", crs)
    lon, lat = back.transform(xy[:, 0], xy[:, 1])
    ok = np.isfinite(lon) & np.isfinite(lat)
    if whole_sheet and ok.any():                                  # a corner off the globe can still give numbers: they come back somewhere else
        xx, yy = out.transform(np.where(ok, lon, 0.0), np.where(ok, lat, 0.0))
        with np.errstate(invalid="ignore"):
            ok &= np.hypot(xx - xy[:, 0], yy - xy[:, 1]) <= max(500.0, step / 10)          # an old datum's own shift is up to 200 m
    if not ok.all():
        return _bounds_by_looking(arr, out, lon[ok], lat[ok])
    lon = np.clip(lon, -180.0, 180.0)
    run, first, _whole = _unrolled_runs(lon, idx)
    lo, hi = np.minimum.reduceat(run, first), np.maximum.reduceat(run, first)
    south, north = float(lat.min()), float(lat.max())
    areas = _simple(arr)[0]
    areas = areas[shapely.get_type_id(areas) == 3]
    if len(areas):
        for pole in (90.0, -90.0):
            px, py = out.transform(0.0, pole)
            qx, qy = out.transform(120.0, pole)
            if not np.isfinite([px, py, qx, qy]).all() or math.hypot(px - qx, py - qy) > 1.0:
                continue                                          # the pole is a line on this sheet, or off it
            if (shapely.distance(areas, shapely.Point(px, py)) <= step).any():
                south, north = (south, 90.0) if pole > 0 else (-90.0, north)
                lo, hi = np.array([-180.0]), np.array([180.0])
    w, e = _narrowest_arc(lo, np.minimum(hi, lo + 360.0))
    return Bounds(w, south, e, north)


def _bounds_by_looking(arr, out, lon, lat) -> Bounds | None:
    """For a sheet that reaches past the edge of the globe: every whole degree of the world is put on the sheet, and those that fall in the shapes are
    held, with a degree round them."""
    import numpy as np
    import shapely
    glon, glat = (v.ravel() for v in np.meshgrid(np.arange(-180.0, 180.0), np.arange(-90.0, 91.0)))
    x, y = out.transform(glon, glat)
    ok = np.isfinite(x) & np.isfinite(y)
    area = shapely.union_all(arr)
    hit = np.zeros(len(glon), dtype=bool)
    hit[ok] = shapely.intersects_xy(area, np.asarray(x)[ok], np.asarray(y)[ok])
    lon, lat = np.concatenate([lon, glon[hit]]), np.concatenate([lat, glat[hit]])
    if not len(lon):
        return None
    w, e = _narrowest_arc(lon - 1.0, lon + 1.0)
    return Bounds(w, max(-90.0, float(lat.min()) - 1.0), e, min(90.0, float(lat.max()) + 1.0))


# --------------------------------------------------------------------------------------------------------------------------------- projections

MERCATOR_LAT = 85.0511287798          # where Web Mercator's square world ends
WORLD_KINDS = ("robin", "eqearth", "moll", "wintri", "natearth", "natearth2", "eck1", "eck2", "eck3", "eck4", "eck5", "eck6", "kav5", "kav7", "wag4", "wag5", "wag6", "wag7",
               "hammer", "eqc", "merc", "webmerc", "mill", "goode", "sinu", "times", "patterson", "loxim", "aitoff", "gall", "cea", "vandg", "putp5", "bertin1953")
CONIC_KINDS = ("aea", "lcc", "eqdc", "leac", "bonne", "poly", "imw_p", "tissot", "euler", "murd1", "murd2", "murd3", "pconic", "vitk1")
ZONE_KINDS = ("tmerc", "etmerc", "utm", "omerc", "somerc", "cass", "tcea", "krovak", "nzmg", "labrd", "gstmerc", "tcc")
# how far from its centre an azimuthal projection can show the globe, in degrees: past its horizon, or where the sheet runs to infinity or into a ring
AZIMUTHAL_REACH = {"ortho": 89.9, "gnom": 75.0, "stere": 120.0, "sterea": 120.0, "ups": 120.0, "laea": 179.0, "aeqd": 179.0, "airy": 89.0, "nsper": 80.0, "tpers": 80.0, "geos": 80.0}
ZONE_REACH = 80.0                     # a transverse projection runs to infinity a quarter turn from its meridian
OBLIQUE_REACH = {"somerc": 80.0, "omerc": 80.0, "krovak": 12.0, "nzmg": 20.0, "labrd": 20.0}         # a tilted cylinder or cone, or a series fitted to one country
CONE_REACH = 89.0                     # and a conformal cone at the pole behind it
CUT_KINDS = ("spilhaus", "igh", "igh_o")          # cut in the middle of the map: interrupted.py draws these


@dataclass(frozen=True, slots=True)
class Projection:
    """What the kernel needs to know of a CRS: its PROJ name, its centre, and its kind (degrees, world, cone, azimuthal, zone, cut, other)."""
    proj: str
    lon0: float
    lat0: float
    kind: str

    @property
    def cuts(self) -> bool:
        """Whether it cuts the globe along the meridian opposite its own."""
        return self.kind in ("world", "cone")


@lru_cache(maxsize=256)
def _projection(text: str) -> Projection:
    import warnings
    from pyproj import CRS
    c = CRS.from_user_input(text)
    if c.is_geographic:
        return Projection("longlat", 0.0, 0.0, "degrees")
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")                           # a PROJ string says less than the CRS does; the centre is all that is read
        d = c.to_dict()
    name = str(d.get("proj") or "")

    def num(k, default=0.0):
        try:
            return float(d.get(k, default) or 0.0)
        except (TypeError, ValueError):
            return default
    lon0, lat0 = num("lon_0"), num("lat_0")
    if name == "utm":
        lon0 = float(d.get("zone", 31)) * 6.0 - 183.0
    elif name == "omerc":
        lon0 = num("lonc")
    if d.get("pm") and c.prime_meridian:                          # counted from Paris, Ferro or Oslo
        lon0 += c.prime_meridian.longitude * c.prime_meridian.unit_conversion_factor * 180.0 / math.pi
    kind = ("world" if name in WORLD_KINDS else "cone" if name in CONIC_KINDS else "azimuthal" if name in AZIMUTHAL_REACH else "zone" if name in ZONE_KINDS
            else "cut" if name in CUT_KINDS else "other")
    return Projection(name, wrap_lon(lon0), lat0, kind)


def projection(crs) -> Projection:
    return _projection(_crs_text(crs))


def polar(crs) -> int:
    """1 when a projection looks straight down on the North Pole, -1 on the South Pole, 0 otherwise."""
    p = projection(crs)
    return (1 if p.lat0 > 0 else -1) if p.kind == "azimuthal" and abs(abs(p.lat0) - 90.0) < EDGE_DEG else 0


def cut_lon(crs) -> float | None:
    """The meridian a projection cuts the world along, -180 to 180; None when it cuts nothing (an azimuthal view, a zone)."""
    p = projection(crs)
    if not p.cuts:
        return None
    c = wrap_lon(p.lon0 + 180.0)
    return 180.0 if c == -180.0 else c


def _disc(lon0: float, lat0: float, reach: float):
    """What lies within `reach` degrees of a place, as a shape in degrees laid out from lon0 - 180 to lon0 + 180."""
    import numpy as np
    import shapely
    frame = shapely.box(lon0 - 180.0, -90.0, lon0 + 180.0, 90.0)
    if abs(abs(lat0) - 90.0) < EDGE_DEG:                          # round a pole it is a band of latitudes
        return shapely.box(lon0 - 180.0, 90.0 - reach, lon0 + 180.0, 90.0) if lat0 > 0 else shapely.box(lon0 - 180.0, -90.0, lon0 + 180.0, reach - 90.0)
    far = reach > 90.0                                            # more than half the globe: what is left out is the disc round the other side
    clon, clat, r = (lon0 + 180.0, -lat0, 180.0 - reach) if far else (lon0, lat0, reach)
    if abs(abs(clat) + r - 90.0) < 0.1:                           # a circle that only touches a pole has no telling side of it
        r -= 0.2 if r > 1.0 else 0.2 * r
    a = np.radians(np.linspace(0.0, 360.0, 361))                  # the last point is the first: round a pole the ring must come full circle
    p1, d = math.radians(clat), math.radians(r)
    lat = np.arcsin(np.clip(math.sin(p1) * math.cos(d) + math.cos(p1) * math.sin(d) * np.cos(a), -1.0, 1.0))
    lon = clon + np.degrees(np.arctan2(np.sin(a) * math.sin(d) * math.cos(p1), math.cos(d) - math.sin(p1) * np.sin(lat)))
    ring = np.c_[lon, np.degrees(lat)]
    if abs(clat) + r >= 90.0:                                     # it holds a pole
        round_ = np.degrees(np.unwrap(np.radians(lon)))
        round_[-1], ring[-1, 1] = round_[0] + math.copysign(360.0, round_[-1] - round_[0]), ring[0, 1]
        cap = _closed_on_pole(np.c_[round_, ring[:, 1]], 1 if clat > 0 else -1)
    else:
        cap = shapely.Polygon(ring)
    cap = shapely.union_all(_folded([cap], lon0))
    return shapely.make_valid(shapely.difference(frame, cap)) if far else cap


@lru_cache(maxsize=64)
def _domain(p: Projection):
    """The part of the globe a projection can show, in degrees from lon0 - 180 to lon0 + 180; None when that is all of it."""
    import shapely
    w, e = p.lon0 - 180.0, p.lon0 + 180.0
    if p.kind == "azimuthal":
        return _disc(p.lon0, p.lat0, AZIMUTHAL_REACH[p.proj])
    if p.proj in OBLIQUE_REACH:
        return _disc(p.lon0, p.lat0, OBLIQUE_REACH[p.proj])
    if p.kind == "zone":
        return shapely.box(p.lon0 - ZONE_REACH, -90.0, p.lon0 + ZONE_REACH, 90.0)
    if p.proj in ("merc", "webmerc", "mill"):
        return shapely.box(w, -MERCATOR_LAT, e, MERCATOR_LAT)
    if p.proj == "lcc":
        return shapely.box(w, -CONE_REACH, e, CONE_REACH)
    return None


def world_edge(crs):
    """The edge of the world as a projection of the whole globe draws it, on its sheet: the two sides of its cut and its poles. None for a projection
    that has no edge of its own (a cone, a zone, a view from above, Web Mercator)."""
    import numpy as np
    import shapely
    p = projection(crs)
    if p.kind != "world" or _domain(p) is not None:
        return None
    w, e = p.lon0 - 180.0 + EDGE_DEG, p.lon0 + 180.0 - EDGE_DEG
    lat = np.linspace(-90.0, 90.0, 361)
    ring = np.r_[np.c_[np.full(361, w), lat], np.c_[np.linspace(w, e, 361), np.full(361, 90.0)], np.c_[np.full(361, e), lat[::-1]], np.c_[np.linspace(e, w, 361), np.full(361, -90.0)]]
    x, y = transformer("EPSG:4326", crs).transform(wrap_lon(ring[:, 0]), ring[:, 1])
    ok = np.isfinite(x) & np.isfinite(y)
    return shapely.make_valid(shapely.Polygon(np.c_[x[ok], y[ok]])) if ok.sum() > 3 else None


# --------------------------------------------------------------------------------------------------------------------------------- one ring, one area

def _unroll(xy, sheet: str | None = None, hole: bool = False):
    """(the ring or line with its longitudes counted on across 180 degrees, 1 or -1 when it goes round a pole, whether anything changed). `sheet`: the
    kind of projection it was read off, with outer rings anticlockwise and holes clockwise: which pole a ring holds then follows from the way it runs
    (a file in degrees does not say, and the nearer pole is taken); where a pole is one point its longitude means nothing, and it takes that of its
    neighbours on the ring."""
    import numpy as np
    xy = np.array(xy[:, :2], dtype=float)
    at_pole = np.abs(xy[:, 1]) >= 90.0 - EDGE_DEG
    if sheet == "azimuthal" and at_pole.any() and not at_pole.all():
        closed = np.array_equal(xy[0], xy[-1])
        if closed:                                                # start where there is a longitude
            k = int(np.flatnonzero(~at_pole)[0])
            xy = np.vstack([xy[k:-1], xy[:k + 1]])
            at_pole = np.abs(xy[:, 1]) >= 90.0 - EDGE_DEG
        out = []
        for i in range(len(xy)):
            near = [xy[j][0] for j in (i - 1, i + 1) if 0 <= j < len(xy) and not at_pole[j]] if at_pole[i] else [xy[i][0]]
            out += [[v, xy[i][1]] for v in near]
        xy = np.array(out)
    d = np.diff(xy[:, 0])
    jump = np.abs(d) > 180.0
    if not jump.any():
        return xy, 0, False
    edge = jump & (np.abs(np.abs(xy[1:, 0]) - 180.0) < EDGE_DEG) & (np.abs(np.abs(xy[:-1, 0]) - 180.0) < EDGE_DEG)
    lon = xy[0, 0] + np.concatenate([[0.0], np.cumsum(d - np.where(jump, np.round(d / 360.0) * 360.0, 0.0))])
    net = lon[-1] - lon[0]
    if not sheet and (edge[jump].all() or _cut_on_both_sides(xy)) and _written_flat(xy, lon, net, np.flatnonzero(jump)):
        return xy, 0, False
    if not sheet and len(xy) == 5 and np.array_equal(xy[0], xy[4]) and len(set(xy[:, 0])) == 2 and len(set(xy[:, 1])) == 2 and (d == 0).any():
        return xy, 0, False                                       # and so is a plain rectangle, as Bounds reads it
    side = (net > 0) != hole if sheet else float(np.mean(xy[:, 1])) > 0
    return np.c_[lon, xy[:, 1]], (0 if abs(net) < 180.0 else 1 if side else -1), True


def _turn(xy) -> float:
    """Twice the area a closed run of points goes round, positive when anticlockwise: what a ring with two points a hair apart still says rightly."""
    import numpy as np
    x, y = xy[:, 0] - xy[0, 0], xy[:, 1] - xy[0, 1]
    return float(np.sum(x[:-1] * y[1:] - x[1:] * y[:-1]))


def _cut_on_both_sides(xy) -> bool:
    """Whether a ring runs along 180 degrees and along -180: it was cut there, so a step longer than half the world is a long side and crosses nothing."""
    a, z = xy[:-1], xy[1:]
    return all(bool(((abs(a[:, 0] - v) < EDGE_DEG) & (abs(z[:, 0] - v) < EDGE_DEG) & (a[:, 1] != z[:, 1])).any()) for v in (-180.0, 180.0))


def _written_flat(xy, lon, net: float, jumps) -> bool:
    """Whether a ring or line all of whose jumps run along the edge of the world (from 180 to -180) is a plane shape written as it is: a world ocean, a
    continent closed along a pole's line. A shape that crosses 180 degrees with a vertex on each side of it folds back on itself when read so."""
    import numpy as np
    import shapely
    if not np.array_equal(xy[0], xy[-1]) or len(xy) < 4:
        return bool(np.ptp(lon) < EDGE_DEG)                       # a parallel drawn from end to end
    if abs(net) > 180.0:                                          # it goes round a pole: written flat only when it is shut along its own end
        at = xy[jumps, 1]
        if not (np.isclose(at, xy[:, 1].min()) | np.isclose(at, xy[:, 1].max())).all():
            return False
    return bool(shapely.is_valid(shapely.Polygon(xy)))


def _closed_on_pole(ring, pole: int):
    """A ring that goes round a pole as an area on the plane: shut along the pole's own line. Its longitudes are counted on."""
    import numpy as np
    import shapely
    end = np.array([[ring[-1, 0] if abs(ring[-1, 0] - ring[0, 0]) > 180.0 else ring[0, 0] + math.copysign(360.0, ring[len(ring) // 2, 0] - ring[0, 0]), ring[0, 1]]])
    if abs(ring[-1, 0] - ring[0, 0]) <= 180.0:                    # an open ring: walk on to where it began
        ring = np.vstack([ring, end])
    lat = 90.0 * pole
    return valid(shapely.Polygon(np.vstack([ring, [[ring[-1, 0], lat], [ring[0, 0], lat]]])))


def _folded(shapes, lon0: float) -> list:
    """Shapes whose longitudes may run on, cut at lon0 +- 180 and each piece moved to lie between. Only what is cut is made valid first: the check reads
    every vertex, and a world ocean at 1:10M has 370,000 of them."""
    import shapely
    w, e = lon0 - 180.0, lon0 + 180.0
    frame = shapely.box(w, -90.0, e, 90.0)
    out = []
    for g in shapes:
        if g.is_empty:
            continue
        x0, _y0, x1, _y1 = g.bounds
        if w - EPS_DEG <= x0 and x1 <= e + EPS_DEG:
            out.append(g)
            continue
        dim, g = shapely.get_dimensions(g), valid(g)
        for k in range(math.floor((w - x1) / 360.0), math.ceil((e - x0) / 360.0) + 1):
            if x1 + 360.0 * k < w + EPS_DEG or x0 + 360.0 * k > e - EPS_DEG:
                continue                                          # it does not reach in, or only touches the edge
            moved = shapely.transform(g, lambda a, k=k: a + [360.0 * k, 0.0])
            piece = shapely.intersection(moved, frame)
            out += [q for q in shapely.get_parts(shapely.get_parts(piece)) if shapely.get_dimensions(q) == dim and not q.is_empty]
    return out


def land_of(ground, crs=None):
    """The land a map draws, as one shape (in `crs`, else as it is drawn), or None: its land, its countries and its states. A wide map's land is its
    countries alone, so whoever looks for the kind 'land' finds none there and cuts, shades or names nothing."""
    import numpy as np
    import shapely
    got = [b["gdf"] for b in ground or [] if b.get("kind") in ("land", "country", "state") and b.get("gdf") is not None and len(b["gdf"])]
    arr = np.concatenate([np.asarray((project(g, crs) if crs is not None else g).geometry.values, dtype=object) for g in got]) if got else np.array([], dtype=object)
    arr = arr[~(shapely.is_missing(arr) | shapely.is_empty(arr))]
    if not len(arr):
        return None
    if _LAND and len(_LAND[0]) == len(arr) and all(a is b for a, b in zip(_LAND[0], arr)):       # one map asks for its land several times, 15 s each on a fine coast
        return _LAND[1]
    _LAND[:] = [arr, shapely.union_all(valid(arr))]
    return _LAND[1]


_LAND: list = []


def widened(shape, by: float):
    """A shape grown by `by` on every side. Each piece is grown alone, then they are joined: grown as one, the rings round thousands of buildings or islets
    that cross each other took gigabytes."""
    import shapely
    return shapely.union_all(shapely.buffer(shapely.get_parts(shape), by, quad_segs=16))


def of_dim(shape, dim: int):
    """The parts of a shape that have this dimension, as one shape."""
    import shapely
    if shape.geom_type != "GeometryCollection" and shapely.get_dimensions(shape) == dim:
        return shape
    parts = shapely.get_parts(shapely.get_parts(shape))
    parts = parts[shapely.get_dimensions(parts) == dim]
    if not len(parts):
        return shapely.Polygon() if dim == 2 else shapely.LineString() if dim == 1 else shapely.Point()
    if len(parts) == 1:
        return parts[0]
    return (shapely.multipolygons if dim == 2 else shapely.multilinestrings if dim == 1 else shapely.multipoints)(parts)


def valid(shapes):
    """Areas made valid and kept areas (a repair leaves no stray lines); anything else as it is. One shape, or an array of them. Where two parts of one area
    overlap they are joined; the common repair, which reads all rings as one set of lines, cuts a hole there."""
    import numpy as np
    import shapely
    one = isinstance(shapes, shapely.Geometry) or shapes is None
    arr = np.array([shapes], dtype=object) if one else np.array(shapes, dtype=object)
    bad = ~shapely.is_valid(arr) & (shapely.get_dimensions(arr) == 2)
    for i in np.flatnonzero(bad):
        arr[i] = of_dim(shapely.make_valid(arr[i], method="structure", keep_collapsed=False), 2)
    return arr[0] if one else arr


def _rest_of_world(area, lon0: float):
    import shapely
    return shapely.difference(shapely.box(lon0 - 180.0, -90.0, lon0 + 180.0, 90.0), shapely.union_all(_folded([area], lon0)))


def _relaid(g, lon0: float, seams: list, sheet: str | None = None, runs_on: bool = False):
    """One shape in degrees laid out from lon0 - 180 to lon0 + 180: what its file cut at 180 degrees joined again, what lon0 + 180 crosses cut there, and
    an area round a pole closed along the pole's line. `seams`: the longitudes inside the layout where the shape may have been cut before.
    `runs_on`: its longitudes already go on past 180, so an edge longer than half the world is no jump."""
    import numpy as np
    import shapely
    if shapely.get_type_id(g) in (0, 4):                          # points
        return shapely.transform(g, lambda a: np.c_[(a[:, 0] - lon0 + 180.0) % 360.0 + lon0 - 180.0, a[:, 1]])
    dim = shapely.get_dimensions(g)
    parts = shapely.get_parts(shapely.get_parts(g))
    pieces = []
    for p in parts:
        if runs_on:
            pieces += _folded([p], lon0)
            continue
        if shapely.get_type_id(p) != 3:
            xy, _w, _c = _unroll(shapely.get_coordinates(p), sheet)
            pieces += _folded([shapely.LineString(xy)], lon0) if len(xy) > 1 else []
            continue
        ring, pole, changed = _unroll(shapely.get_coordinates(p.exterior), sheet)
        inner = [_unroll(shapely.get_coordinates(r), sheet, True) for r in p.interiors]
        out = sheet == "azimuthal" and not pole and _turn(ring) < 0
        if not changed and not out and not any(c for _r, _p, c in inner):
            pieces += _folded([p], lon0)
            continue
        shell = _closed_on_pole(ring, pole) if pole else valid(shapely.Polygon(ring))
        if out:                                                   # its rim runs the other way: it goes round the place opposite the centre, and holds the rest
            shell = _rest_of_world(shell, lon0)
        shell = _folded(list(shapely.get_parts(shell)), lon0)
        if len(shell) > 1:                                        # where the ring happened to begin, the two ends lie against each other
            shell = list(shapely.get_parts(shapely.union_all(shell, grid_size=EPS_DEG)))
        if inner:
            holes = [_closed_on_pole(r, w) if w else valid(shapely.Polygon(r)) for r, w, _c in inner if len(r) > 3]
            if sheet == "azimuthal":
                holes = [_rest_of_world(h, lon0) if not w and _turn(r) > 0 else h
                         for h, (r, w) in zip(holes, [(r, w) for r, w, _c in inner if len(r) > 3], strict=True)]
            holes = _folded([q for h in holes for q in shapely.get_parts(h)], lon0)
            holes = [h for h in holes if not h.is_empty]
            if holes:                                             # all at once: one difference per island takes minutes on a world ocean
                shell = [q for q in shapely.get_parts(shapely.difference(shapely.union_all(shell), shapely.union_all(holes))) if shapely.get_dimensions(q) == 2]
        pieces += shell
    if seams and len(pieces) > 1:
        pieces = _joined_at(pieces, seams, dim)
    return shapely.transform(of_dim(shapely.GeometryCollection(pieces), dim), lambda a: np.c_[np.clip(a[:, 0], lon0 - 180.0, lon0 + 180.0), np.clip(a[:, 1], -90.0, 90.0)])


def _joined_at(pieces: list, seams: list, dim: int) -> list:
    """The pieces that end on a meridian from its two sides, made one again."""
    import numpy as np
    import shapely
    b = shapely.bounds(np.array(pieces, dtype=object))
    for m in seams:
        west, east = np.abs(b[:, 2] - m) < EDGE_DEG, np.abs(b[:, 0] - m) < EDGE_DEG
        if west.any() and east.any():
            at = west | east
            one = shapely.union_all(valid([p for p, k in zip(pieces, at, strict=True) if k]))
            one = shapely.line_merge(one) if dim == 1 else one
            return [p for p, k in zip(pieces, at, strict=True) if not k] + [q for q in shapely.get_parts(one) if shapely.get_dimensions(q) == dim]
    return pieces


def _snapped(arr):
    """Longitudes and latitudes a hair off the edge of the world (180.0000001, 90.0002) put on it, and the straight side of a shape cut a few metres short
    of it (Natural Earth's Southern Ocean ends at 179.999897). The same array when there is none."""
    import numpy as np
    import shapely
    b = shapely.bounds(arr)
    with np.errstate(invalid="ignore"):
        off = np.abs(np.abs(b[:, [0, 2]]) - 180.0)
        near = ((off < EDGE_DEG) & (off > 0)).any(axis=1) | (np.abs(b[:, [1, 3]]) > 90.0).any(axis=1)
        near |= (off < SEAM_SLACK_DEG).all(axis=1) & (off > 0).any(axis=1) & (b[:, 2] - b[:, 0] > 180.0)
    if not near.any():
        return arr

    def fix(a):
        a = a.copy()
        off = np.abs(np.abs(a[:, 0]) - 180.0)
        side, cut = off < EDGE_DEG, (off[1:] < SEAM_SLACK_DEG) & (a[1:, 0] == a[:-1, 0]) & (np.abs(np.diff(a[:, 1])) > SEAM_SLACK_DEG)
        side |= np.isin(a[:, 0], a[1:][cut, 0])
        a[side, 0] = np.copysign(180.0, a[side, 0])
        a[:, 1] = np.clip(a[:, 1], -90.0, 90.0)
        return a
    arr = arr.copy()
    arr[near] = shapely.transform(arr[near], fix)
    return arr


def lay_out(shapes, lon0: float = 0.0, *, cuts: bool = True, sheet: str | None = None, seam: float = 180.0):
    """Shapes in degrees laid out from lon0 - 180 to lon0 + 180, those that need it changed. `cuts` False: nothing is cut at lon0 + 180 that need not
    be (an azimuthal view has no edge there); only what is already cut, jumps or runs on is touched. `sheet`: see _unroll. `seam`: the meridian the shapes were cut
    along before, joined again when it lies inside the layout. -> (shapes, how many changed)."""
    import numpy as np
    import shapely
    arr = _snapped(np.array(shapes, dtype=object))
    live = ~(shapely.is_missing(arr) | shapely.is_empty(arr))
    if not live.any():
        return arr, 0
    b = shapely.bounds(arr)
    c = wrap_lon(lon0 + 180.0)
    with np.errstate(invalid="ignore"):
        wide = b[:, 2] - b[:, 0] > 180.0
        past = (b[:, 0] < -180.0 - EPS_DEG) | (b[:, 2] > 180.0 + EPS_DEG)
        seams = [m for m in (seam - 360.0, seam, seam + 360.0) if lon0 - 180.0 + EDGE_DEG < m < lon0 + 180.0 - EDGE_DEG]
        met = np.zeros(len(arr), dtype=bool)
        for m in (seam - 360.0, seam, seam + 360.0) if seams else ():
            met |= (b[:, 0] <= m + EDGE_DEG) & (b[:, 2] >= m - EDGE_DEG)
        over = (b[:, 0] < c - EPS_DEG) & (b[:, 2] > c + EPS_DEG) if cuts and abs(abs(c) - 180.0) > EDGE_DEG else np.zeros(len(arr), dtype=bool)
    need = live & (wide | past | met | over)
    if sheet == "azimuthal":                                      # an outer ring that runs clockwise holds what is outside it
        parts, at = _simple(arr)
        area = shapely.get_type_id(parts) == 3
        need[at[area][[_turn(shapely.get_coordinates(r)) < 0 for r in shapely.get_exterior_ring(parts[area])]]] = True
        need &= live
    n = 0
    for i in np.flatnonzero(need):
        at = seams if met[i] or wide[i] else []
        if past[i] and b[i, 2] - b[i, 0] > 360.0 - EDGE_DEG:       # laid out round another meridian before, and cut where that layout ended
            at = at + [m for m in (b[i, 0], b[i, 2]) if lon0 - 180.0 + EDGE_DEG < m < lon0 + 180.0 - EDGE_DEG]
        new = _relaid(arr[i], lon0, at, sheet, bool(past[i]))
        n += int(not shapely.equals_identical(new, arr[i]))
        arr[i] = new
    if cuts and lon0:                                             # what lies wholly past an edge of the layout goes to its other side, uncut
        b = shapely.bounds(arr)
        with np.errstate(invalid="ignore"):
            turn = np.where(b[:, 0] >= lon0 + 180.0 - EPS_DEG, -360.0, np.where(b[:, 2] <= lon0 - 180.0 + EPS_DEG, 360.0, 0.0))
        for k in (-360.0, 360.0):
            if (turn == k).any():
                arr[turn == k] = shapely.transform(arr[turn == k], lambda a, k=k: a + [k, 0.0])
    return arr, n


def _opened(g, lon0: float):
    """An area laid out from lon0 - 180 to lon0 + 180, as the lines of its true edge: the cut down both sides of that layout and the line along the pole
    are no edge where an azimuthal view shows them. None when it has no such cut on both sides."""
    import numpy as np
    import shapely
    w, e = lon0 - 180.0, lon0 + 180.0
    x0, _y0, x1, _y1 = g.bounds
    if abs(x0 - w) > EDGE_DEG or abs(x1 - e) > EDGE_DEG:
        return None
    chains, seam = [], {w: [], e: []}
    for r in (r for p in shapely.get_parts(g) for r in [p.exterior, *p.interiors]):
        xy = shapely.get_coordinates(r).copy()
        for v in (w, e):
            xy[np.abs(xy[:, 0] - v) < EDGE_DEG, 0] = v
        a, z = xy[:-1], xy[1:]
        gone = np.zeros(len(a), dtype=bool)
        for v in (w, e):
            on = (a[:, 0] == v) & (z[:, 0] == v)
            seam[v] += [tuple(sorted(t)) for t in zip(a[on, 1].tolist(), z[on, 1].tolist(), strict=True) if t[0] != t[1]]
            gone |= on
        gone |= (np.abs(a[:, 1]) >= 90.0 - EDGE_DEG) & (np.abs(z[:, 1]) >= 90.0 - EDGE_DEG)
        if not gone.any():
            chains.append(xy)
            continue
        k = int(np.flatnonzero(gone)[0]) + 1                      # start after a cut, so no chain is broken where the ring happens to begin
        ring, off = np.vstack([a[k:], a[:k], a[k:k + 1] if k < len(a) else a[:1]]), np.roll(gone, -k)
        start = None
        for i, out in enumerate(off):
            if out and start is not None:
                chains.append(ring[start:i + 1])
                start = None
            elif not out and start is None:
                start = i
        if start is not None:
            chains.append(ring[start:])
    if not seam[w] or not seam[e]:
        return None
    lats = np.unique(np.round([v for side in seam.values() for t in side for v in t] + [float(c[k, 1]) for c in chains for k in (0, -1)], 12))
    lats = lats[np.concatenate([[True], np.diff(lats) > EDGE_DEG])]       # the two sides of the cut name one latitude a hair apart

    def at(v):
        return int(np.argmin(np.abs(lats - v)))
    sides = {v: {j for a, b in seam[v] for j in range(*sorted((at(a), at(b))))} for v in seam}
    for j in sorted(sides[w] ^ sides[e]):                         # an edge the area has on one side only is its own
        chains.append(np.array([[w, lats[j]], [w, lats[j + 1]]]))
    out = []
    for c in chains:
        c = c.copy()
        for k in (0, -1):
            if c[k, 0] in (w, e):
                c[k, 1] = lats[at(c[k, 1])]
            if abs(c[k, 1]) >= 90.0 - EDGE_DEG:
                c[k, 1] = math.copysign(90.0, c[k, 1])
        far = float(np.abs(np.diff(c, axis=0)).max()) if len(c) > 1 else 0.0
        if far > 0:                                               # a parallel written with its two ends only is a circle there, whose ends are one point
            out.append(shapely.segmentize(shapely.LineString(c), min(OPENED_STEP_DEG, far / 2) if len(c) == 2 else OPENED_STEP_DEG))
    return shapely.multilinestrings(out) if out else None


# --------------------------------------------------------------------------------------------------------------------------------- moving a layer

def _bent(arr, fwd, width: float):
    """Shapes with vertices added where a straight edge of the file would stray from its true curve on the sheet. A line of two points is a link between
    two places, not an edge of the ground, and stays straight."""
    import numpy as np
    import shapely
    tol = width * _limit("edge_stray_max_pct") / 100.0
    if not tol > 0:
        return arr
    kind = shapely.get_type_id(arr)
    n_xy = shapely.get_num_coordinates(arr)
    who = np.flatnonzero(np.isin(kind, (1, 2, 3, 5, 6, 7)) & (n_xy > 2))
    if not len(who):
        return arr
    b = shapely.bounds(arr[who])
    least = math.sqrt(tol / 1000.0) / 2 if width > 720.0 else tol       # an arc of one degree strays under 250 m on the ground
    who = who[np.maximum(b[:, 2] - b[:, 0], b[:, 3] - b[:, 1]) > least]
    if not len(who):
        return arr
    parts, at = _simple(arr[who])
    keep = shapely.get_type_id(parts) == 1
    rings, ring_of = shapely.get_rings(parts, return_index=True)
    lines, at = np.concatenate([rings, parts[keep]]), np.concatenate([at[ring_of], at[keep]])
    if not len(lines):
        return arr
    xy, idx = shapely.get_coordinates(lines, return_index=True)
    same = idx[1:] == idx[:-1]
    a, z = xy[:-1], xy[1:]
    size = np.hypot(z[:, 0] - a[:, 0], z[:, 1] - a[:, 1])
    k = np.flatnonzero(same & (size > least))
    if not len(k):
        return arr
    ax, ay = fwd(a[k, 0], a[k, 1])
    zx, zy = fwd(z[k, 0], z[k, 1])
    off = np.zeros(len(k))
    for t in (0.5, 0.25, 0.75):                                   # an edge that runs through the centre bends both ways and has a straight middle
        mx, my = fwd(a[k, 0] + t * (z[k, 0] - a[k, 0]), a[k, 1] + t * (z[k, 1] - a[k, 1]))
        with np.errstate(invalid="ignore"):
            off = np.fmax(off, np.hypot(mx - (ax + t * (zx - ax)), my - (ay + t * (zy - ay))))
    off = np.where(np.isfinite(off), np.minimum(off, width), width)
    bends = off > tol
    if not bends.any():
        return arr
    step = np.full(len(arr), np.inf)
    np.minimum.at(step, who[at[idx[:-1][k[bends]]]], size[k[bends]] / np.ceil(np.sqrt(off[bends] / tol)))
    arr = arr.copy()
    m = np.isfinite(step)
    arr[m] = shapely.segmentize(arr[m], step[m])
    return arr


def _finite(arr):
    """Shapes without the vertices that have no place on the sheet: a line is broken there, a ring closes over them, a point goes."""
    import numpy as np
    import shapely
    xy, idx = shapely.get_coordinates(arr, return_index=True)
    bad = np.unique(idx[~np.isfinite(xy).all(axis=1)])
    if not len(bad):
        return arr
    arr = arr.copy()
    for i in bad:
        g = arr[i]
        dim = shapely.get_dimensions(g)
        out = []
        for p in shapely.get_parts(shapely.get_parts(g)):
            t = shapely.get_type_id(p)
            if t == 0:
                out += [p] if np.isfinite(shapely.get_coordinates(p)).all() else []
            elif t == 3:
                rings = [c[np.isfinite(c).all(axis=1)] for c in (shapely.get_coordinates(r) for r in [p.exterior, *p.interiors])]
                if len(rings[0]) > 3:
                    out += list(shapely.get_parts(valid(shapely.Polygon(rings[0], [r for r in rings[1:] if len(r) > 3]))))
            else:
                c = shapely.get_coordinates(p)
                ok = np.isfinite(c).all(axis=1)
                for run in np.split(np.arange(len(c)), np.flatnonzero(np.diff(ok.astype(int))) + 1):
                    if len(run) > 1 and ok[run[0]]:
                        out.append(shapely.LineString(c[run]))
        arr[i] = of_dim(shapely.GeometryCollection(out), dim)
    return arr


def _moved(arr, src, dst):
    import geopandas as gpd
    import numpy as np
    return np.array(gpd.GeoSeries(arr, crs=src).to_crs(dst).values, dtype=object)


def _clipped(arr, bounds: Bounds):
    """Shapes in degrees cut to a window, which may cross 180 degrees."""
    import numpy as np
    import shapely
    b = shapely.bounds(arr)
    boxes = bounds.to_boxes()
    with np.errstate(invalid="ignore"):
        whole = np.zeros(len(arr), dtype=bool)
        for x0, y0, x1, y1 in boxes:
            whole |= (b[:, 0] >= x0) & (b[:, 1] >= y0) & (b[:, 2] <= x1) & (b[:, 3] <= y1)
    todo = np.flatnonzero(~whole & ~shapely.is_missing(arr))
    if not len(todo):
        return arr
    arr = arr.copy()
    cut = [shapely.clip_by_rect(arr[todo], *x) for x in boxes]
    if len(cut) == 1:
        arr[todo] = cut[0]
    else:
        for i, two in zip(todo, zip(*cut, strict=True), strict=True):
            dim = shapely.get_dimensions(arr[i])
            arr[i] = of_dim(shapely.GeometryCollection([q for p in two for q in shapely.get_parts(p) if not q.is_empty]), dim)
    b = shapely.bounds(arr[todo])
    with np.errstate(invalid="ignore"):
        long = todo[b[:, 2] - b[:, 0] > 180.0]
    arr[long] = shapely.segmentize(arr[long], 90.0)               # the window's own edge may be longer than half the world, and would be read as the way round
    return arr


@lru_cache(maxsize=256)
def _own_degrees(crs_text: str) -> str:
    """The degrees a projection is made from. From EPSG:4326 its datum's shift, a metre or a hundred, carries a vertex on the cut over it, and one on a
    pole to any longitude."""
    import warnings
    from pyproj import CRS
    own = CRS.from_user_input(crs_text).geodetic_crs
    if own is None or abs(own.prime_meridian.longitude) > 0:
        return "EPSG:4326"
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return _crs_text(own.to_2d())


def _to_sheet(arr, crs, edge: float | None, bend: bool, said: list | None):
    """Shapes in degrees (EPSG:4326) put on a sheet."""
    import numpy as np
    import shapely
    p = projection(crs)
    if p.kind in ("cut", "other"):
        arr = _bent(_snapped(arr), transformer("EPSG:4326", crs).transform, _sheet_width(arr, crs)) if bend else _snapped(arr)
        return valid(_finite(_moved(arr, "EPSG:4326", crs)))
    file = arr
    arr, n = lay_out(file, p.lon0, cuts=p.cuts)
    dom = _domain(p)
    if edge is not None and polar(crs):                           # a round map: nothing is drawn far past its rim
        rim = min(edge + 1.0, 90.0) if p.lat0 < 0 else max(edge - 1.0, -90.0)
        cap = shapely.box(p.lon0 - 180.0, -90.0, p.lon0 + 180.0, rim) if p.lat0 < 0 else shapely.box(p.lon0 - 180.0, rim, p.lon0 + 180.0, 90.0)
        dom = shapely.intersection(dom, cap)
    live = ~(shapely.is_missing(arr) | shapely.is_empty(arr))
    if dom is not None and live.any():
        b = shapely.bounds(arr)
        shift = np.where(b[:, 0] < p.lon0 - 180.0 - EPS_DEG, 360.0, np.where(b[:, 2] > p.lon0 + 180.0 + EPS_DEG, -360.0, 0.0))
        shapely.prepare(dom)
        far = live & ~shapely.covers(dom, shapely.box(b[:, 0] + shift, b[:, 1], b[:, 2] + shift, b[:, 3]))
        if far.any():
            idx = np.flatnonzero(far)
            laid = np.array([_folded_one(g, p.lon0) for g in lay_out(file[idx], p.lon0, cuts=True)[0]], dtype=object)
            dims = shapely.get_dimensions(laid)
            cut = shapely.intersection(valid(laid), dom)
            arr = arr.copy()
            arr[idx] = [of_dim(g, int(d)) if d >= 0 else g for g, d in zip(cut, dims, strict=True)]
            if said is not None:
                gone = int(shapely.is_empty(arr[idx]).sum())
                said.append(f"{len(idx)} feature(s) reach past the part of the globe this projection can show and end there" + (f"; {gone} lie wholly past it" if gone else ""))
    opened, routes = {}, np.zeros(len(arr), dtype=bool)
    if p.kind == "azimuthal":
        arr, b, dims = arr.copy(), shapely.bounds(arr), shapely.get_dimensions(arr)
        with np.errstate(invalid="ignore"):
            both = (np.abs(b[:, 0] - (p.lon0 - 180.0)) < EDGE_DEG) & (np.abs(b[:, 2] - (p.lon0 + 180.0)) < EDGE_DEG)
        routes = both & (dims == 1) & (shapely.get_num_geometries(arr) > 1)
        for i in np.flatnonzero(both & (dims == 2)):
            o = _opened(arr[i], p.lon0)
            if o is not None:
                arr[i], opened[i] = o, arr[i]
    own, rim = "EPSG:4326", np.zeros(len(arr), dtype=bool)
    if p.cuts:                                                    # the two sides of the cut are one meridian: each keeps to its own edge of the sheet
        own, b, w, e = _own_degrees(_crs_text(crs)), shapely.bounds(arr), p.lon0 - 180.0, p.lon0 + 180.0
        with np.errstate(invalid="ignore"):
            rim = (np.abs(b[:, 0] - w) < EDGE_DEG) | (np.abs(b[:, 2] - e) < EDGE_DEG) | (np.abs(b[:, [1, 3]]) > 89.0).any(axis=1)
        if rim.any() and p.lon0:
            arr = arr.copy()
            arr[rim] = shapely.transform(arr[rim], lambda a: np.c_[np.clip(a[:, 0], w + EPS_DEG, e - EPS_DEG), a[:, 1]])
    if bend:
        arr = _bent(arr, transformer(own, crs).transform, _sheet_width(arr, crs))
    out = _moved(arr, "EPSG:4326", crs)
    if own != "EPSG:4326" and rim.any():
        out[rim] = _moved(arr[rim], own, crs)
    out = _finite(out)
    for i, area in opened.items():
        out[i] = _area_of(out[i], area, crs, p.lon0)
    for i in np.flatnonzero(routes):
        met = _met(out[i])
        out[i] = shapely.line_merge(shapely.multilinestrings([shapely.LineString(r) for r in met])) if met else out[i]
    if said is not None and n and p.cuts:
        c = cut_lon(crs)
        said.append(f"laid out for the projection's cut at {abs(c):g}{chr(176)}{'E' if c >= 0 else 'W'}: {n} feature(s) that cross it, or were cut at 180{chr(176)}, changed")
    elif said is not None and (n or opened):
        said.append(f"{max(n, len(opened))} feature(s) written with a cut at 180{chr(176)} were joined along it")
    return valid(out)


OPENED_STEP_DEG = 15.0            # an outline round a pole has a vertex this often before it is bent
CUT_STEP_DEG, CUT_JUMP_M = 0.02, 200_000.0    # a step this small that lands this far off crossed the cut of the sheet (true ground under it is 2 km)
SHEET_HAIR = 1e-6                 # a share of the distance from a sheet's centre: under 20 m at the edge of a world map, which reads back wrong by as much
SEAM_SLACK_DEG = 5e-4             # so what comes back this near the cut lies on it
MEET = 0.01                       # the two ends of an opened outline are one place of the globe: nearer than this on the sheet


def _met(lines) -> list:
    """The lines as runs of numbers, with ends that name one place made one point."""
    import numpy as np
    import shapely
    runs = [shapely.get_coordinates(ln).copy() for ln in shapely.get_parts(lines)]
    if not runs:
        return []
    ends = np.array([r[k] for r in runs for k in (0, -1)])
    spots, first = shapely.points(ends), np.arange(len(ends))                # a table of every end against every other took 3 GB for the coasts of the world
    np.minimum.at(first, *shapely.STRtree(spots).query(spots, predicate="dwithin", distance=MEET))
    for i, r in enumerate(runs):
        r[0], r[-1] = ends[first[2 * i]], ends[first[2 * i + 1]]
    return [r for r in runs if len(r) > 1 and np.ptp(r, axis=0).max() > 0]


def _area_of(lines, area, crs, lon0: float):
    """The area the lines of an opened outline enclose on a sheet: of the faces they cut it into, those whose inside lies in the shape they came from
    (`area`, in degrees laid out round lon0). Two lines a hair apart in degrees may cross on the sheet, so which ring lies in which says nothing."""
    import numpy as np
    import shapely
    runs = _met(lines)
    if not runs:
        return shapely.Polygon()
    faces = shapely.get_parts(shapely.polygonize([shapely.union_all([shapely.LineString(r) for r in runs])]))
    if not len(faces):
        return shapely.Polygon()
    at = shapely.get_coordinates(shapely.point_on_surface(faces))
    lon, lat = (np.asarray(v) for v in transformer(crs).transform(at[:, 0], at[:, 1]))
    ok = np.isfinite(lon) & np.isfinite(lat)
    shapely.prepare(area)
    ok[ok] = shapely.intersects_xy(area, (lon[ok] - lon0 + 180.0) % 360.0 + lon0 - 180.0, lat[ok])
    return of_dim(shapely.union_all(faces[ok]), 2) if ok.any() else shapely.Polygon()


def _folded_one(g, lon0: float):
    import shapely
    if g is None or g.is_empty or shapely.get_dimensions(g) == 0:
        return g
    x0, _y0, x1, _y1 = g.bounds
    if lon0 - 180.0 - EPS_DEG <= x0 and x1 <= lon0 + 180.0 + EPS_DEG:
        return g
    return of_dim(shapely.GeometryCollection(_folded(list(shapely.get_parts(g)), lon0)), shapely.get_dimensions(g))


def _sheet_width(arr, crs) -> float:
    """How wide shapes in degrees are on a sheet, near enough to say how closely an edge is followed."""
    import numpy as np
    import shapely
    b = shapely.total_bounds(arr)
    if not np.isfinite(b).all():
        return 0.0
    X, Y = np.meshgrid(np.linspace(b[0], b[2], 9), np.linspace(b[1], b[3], 9))
    x, y = transformer("EPSG:4326", crs).transform(X.ravel(), Y.ravel())
    ok = np.isfinite(x) & np.isfinite(y)
    return float(np.hypot(np.ptp(np.asarray(x)[ok]), np.ptp(np.asarray(y)[ok]))) if ok.any() else 0.0


def _to_degrees(arr, src, bend: bool):
    """Shapes in a projection written in degrees on a plane, -180 to 180."""
    import numpy as np
    import shapely
    p = projection(src)
    if p.cuts:                                                    # an edge longer than half the world would be read as going the other way round
        arr = shapely.segmentize(arr, 45.0 * KM_PER_DEG_LON * 1000.0)
    if bend:
        back = transformer(src)
        b = shapely.total_bounds(arr)
        if np.isfinite(b).all():
            lon, _lat = back.transform([b[0], b[2], (b[0] + b[2]) / 2], [b[1], b[3], (b[1] + b[3]) / 2])
            width = max(b[2] - b[0], b[3] - b[1]) / KM_PER_DEG_LON / 1000.0
            if np.isfinite(lon).all() and 0 < width < 90.0 and Bounds.from_window(b, src).span < 180.0:
                arr = _bent(arr, back.transform, width)
            else:                                                 # round a pole, or the world: a straight edge of the sheet runs through every longitude
                long = shapely.get_num_coordinates(arr) > 2
                arr = arr.copy()
                arr[long] = shapely.segmentize(arr[long], max(b[2] - b[0], b[3] - b[1]) / SHEET_STEPS)
    arr = shapely.orient_polygons(arr)
    out = _moved(arr, src, "EPSG:4326")
    if p.cuts:                                                    # a vertex on the very edge of the sheet may have no place in degrees: a hair inside it has
        xy, idx = shapely.get_coordinates(out, return_index=True)
        bad = np.unique(idx[~np.isfinite(xy).all(axis=1)])
        if len(bad):
            c = np.array(transformer("EPSG:4326", src).transform(p.lon0, p.lat0))
            out = out.copy()
            out[bad] = _moved(shapely.transform(arr[bad], lambda a: c + (a - c) * (1.0 - SHEET_HAIR)), src, "EPSG:4326")
        c = cut_lon(src)
        near = np.abs((shapely.bounds(out)[:, [0, 2]] - c + 180.0) % 360.0 - 180.0).min(axis=1) < SEAM_SLACK_DEG
        near |= np.ptp(shapely.bounds(out)[:, [0, 2]], axis=1) > 180.0
        if near.any():
            out = out.copy()
            out[near] = shapely.transform(out[near], lambda a: np.c_[np.where(np.abs((a[:, 0] - c + 180.0) % 360.0 - 180.0) < SEAM_SLACK_DEG, c, a[:, 0]), a[:, 1]])
        return valid(lay_out(_finite(out), 0.0, sheet=p.kind, seam=c)[0])
    return valid(lay_out(_finite(out), 0.0, sheet=p.kind)[0])


def _shapes(layer):
    import numpy as np
    s = layer.geometry if hasattr(layer, "geometry") else layer
    return s, np.array(getattr(s, "values", s), dtype=object)       # a layer, its column or the column's array


NAME_COLS = ("name", "NAME", "name_en")


def _halves(layer, arr):
    """{row: the rows that are its other half}: one thing written as two areas of one name, one on each side of 180 degrees (the Ross Ice Shelf in
    Natural Earth). `arr`: the shapes in degrees."""
    import numpy as np
    import shapely
    col = next((c for c in NAME_COLS if c in getattr(layer, "columns", ())), None)
    if col is None or len(arr) < 2:
        return {}
    b = shapely.bounds(arr)
    with np.errstate(invalid="ignore"):
        west, east = b[:, 0] <= -180.0 + EDGE_DEG, b[:, 2] >= 180.0 - EDGE_DEG
    rows = np.flatnonzero((west ^ east) & (shapely.get_dimensions(arr) == 2))
    by: dict = {}
    for i in rows:
        by.setdefault(str(layer[col].iloc[int(i)]).strip(), []).append(int(i))
    out = {}
    for name, idx in by.items():
        a, z = [i for i in idx if east[i]], [i for i in idx if west[i]]
        if not a or not z or name in ("", "nan", "None"):
            continue
        over = shapely.transform(shapely.union_all(arr[z]), lambda v: v + [360.0, 0.0])
        if shapely.distance(shapely.union_all(arr[a]), over) <= EDGE_DEG:
            first, *rest = sorted(idx)
            out[first] = rest
    return out


def _same_crs(a, b) -> bool:
    from pyproj import CRS
    return a == b or CRS.from_user_input(a).equals(b)


def project(layer, crs, *, window=None, edge: float | None = None, bend: bool = True, said: list | None = None, rows: bool = False):
    """A layer (GeoDataFrame or GeoSeries) moved to `crs` so that it can be drawn there.

    window   only what lies in this window of degrees (a Bounds, or four numbers) is kept
    edge     the parallel a round polar map ends at
    bend     False: no vertex is added (a file that is handed on)
    said     a list that is given a sentence for each thing that was done to the shapes
    rows     True: every row stays, an empty shape where nothing is left (a caller that holds one value per row beside the layer)
    Without `rows`, a row of a GeoDataFrame that has nothing left is dropped and the others keep their index; a GeoSeries keeps every row."""
    import numpy as np
    import shapely
    if layer.crs is None:
        raise GeomError("the layer states no coordinate system; say which one it is in before it is moved")
    s, arr = _shapes(layer)
    if not len(arr):
        return layer.to_crs(crs)
    had = ~(shapely.is_missing(arr) | shapely.is_empty(arr))
    src, to_deg = layer.crs, is_degrees(crs)
    if src.is_projected and _same_crs(src, crs) and window is None:
        return layer
    if not had.any():
        return layer.to_crs(crs)
    if src.is_geographic:
        deg = arr if src.equals("EPSG:4326") else _moved(arr, src, "EPSG:4326")
    elif not to_deg and window is None and _near(arr, src, crs):
        deg = None
    else:
        deg = _to_degrees(arr, src, bend)
    gone = np.zeros(len(arr), dtype=bool)
    if deg is None:
        new = valid(_finite(_moved(arr, src, crs)))
    else:
        cut = None if to_deg or rows else cut_lon(crs)
        if not to_deg and not rows and (cut is None or abs(abs(cut) - 180.0) > EDGE_DEG):
            for first, rest in _halves(layer, deg).items():       # the sheet is whole at 180 degrees, so the two halves are one shape there
                deg = deg.copy()
                deg[first], gone[rest] = shapely.union_all(deg[[first, *rest]]), True
                deg[rest] = shapely.Polygon()
                if said is not None:
                    said.append("one thing written as two features, one on each side of 180 degrees, was joined")
        if window is not None:
            deg = _clipped(lay_out(deg, 0.0)[0], Bounds.parse(window))
        if to_deg:
            new = valid(lay_out(deg, 0.0)[0])
            b = shapely.bounds(new)
            over = int(((b[:, 0] <= -180.0 + EDGE_DEG) & (b[:, 2] >= 180.0 - EDGE_DEG) & (shapely.get_num_geometries(new) > 1) & (shapely.get_dimensions(new) > 0)).sum())
            if said is not None and over:
                said.append(f"{over} feature(s) that touch or cross 180 degrees were cut along it, so none spans the world")
            new = new if _same_crs(crs, "EPSG:4326") else _moved(new, "EPSG:4326", crs)
        else:
            new = _to_sheet(deg, crs, edge, bend, said)
    gone = gone | (had & (shapely.is_missing(new) | shapely.is_empty(new)))
    if not hasattr(layer, "columns"):
        import geopandas as gpd
        return gpd.GeoSeries(new, index=layer.index, crs=crs, name=layer.name)
    out = layer.set_geometry(list(new), crs=crs) if layer.geometry.name == "geometry" else layer.assign(**{layer.geometry.name: list(new)}).set_geometry(layer.geometry.name, crs=crs)
    return out[~np.asarray(gone)] if gone.any() and not rows else out


def _near(arr, src, crs) -> bool:
    """Whether shapes in one projection can go straight to another: they lie on one piece of ground that neither cuts."""
    import numpy as np
    import shapely
    b = shapely.total_bounds(arr)
    if not np.isfinite(b).all():
        return False
    w = Bounds.from_window(b, src)
    if w is None or w.crosses_180 or w.covers_pole or w.span > 60.0 or min(abs(abs(w.west) - 180.0), abs(abs(w.east) - 180.0)) < 1.0:
        return False
    c = cut_lon(crs)
    dom = _domain(projection(crs))
    return (c is None or not w.contains(c, w.south)) and (dom is None or bool(shapely.covers(dom, _folded_one(w.to_geometry(), projection(crs).lon0))))


def degrees(layer, **kw):
    """A layer in longitude and latitude (EPSG:4326), ready for a page or a file that reads them on a plane: every row stays."""
    return project(layer, "EPSG:4326", **{"rows": True, **kw})


def measure(layer, crs):
    """A layer moved to a CRS to be measured, joined or compared: every row and every vertex stays; a shape that has no place there is empty."""
    import numpy as np
    import shapely
    if layer.crs is None:
        raise GeomError("the layer states no coordinate system; say which one it is in before it is measured")
    if _same_crs(layer.crs, crs):
        return layer.copy(deep=False)
    out = layer.to_crs(crs)
    _s, arr = _shapes(out)
    b = shapely.total_bounds(arr) if len(arr) else np.zeros(4)
    if np.isfinite(b).all():
        return out
    new = _finite(arr)
    return out.set_geometry(list(new), crs=out.crs) if hasattr(out, "columns") else type(out)(new, index=out.index, crs=out.crs)


def lonlat(layer):
    """measure(layer, "EPSG:4326") for a layer that may state no coordinate system: it is then taken to hold degrees already."""
    if layer.crs is None:
        return layer.set_crs("EPSG:4326")
    return measure(layer, "EPSG:4326")


def on_sheet(shape, crs, src="EPSG:4326", *, measured: bool = False):
    """One shape moved to a sheet, as project() moves a layer; `measured`: as measure() does, with no vertex added. An empty shape when it has no place
    there."""
    import geopandas as gpd
    one = gpd.GeoSeries([shape], crs=src)
    return (measure(one, crs) if measured else project(one, crs)).iloc[0]


def areas_km2(layer):
    """The ground area of each shape in square kilometres, as an array: equal-area whatever the layer's own projection, with a shape over 180 degrees or
    round a pole read as the shape it is."""
    import numpy as np
    import shapely
    if not len(layer):
        return np.zeros(0)
    if layer.crs is None:
        raise GeomError("the layer states no coordinate system; say which one it is in before it is measured")
    s, arr = _shapes(layer)
    src = s.crs
    if src.is_geographic:
        arr = lay_out(arr, 0.0)[0]
    elif not _near(arr, src, "EPSG:6933"):
        arr, src = _to_degrees(arr, src, True), "EPSG:4326"
    return np.nan_to_num(shapely.area(_finite(_moved(arr, src, "EPSG:6933")))) / 1e6


def is_grid(layer) -> bool:
    """Whether the areas of a layer are the cells of one grid: a column of H3 cells, or squares or hexagons of one size nearly throughout."""
    import numpy as np
    import shapely
    if any(str(c).lower() in ("h3", "h3_index", "h3_cell", "hex_id") for c in getattr(layer, "columns", ())):
        return True
    arr = np.asarray(layer.geometry.values, dtype=object)
    if len(arr) < _limit("grid_cells_min") or not (shapely.get_type_id(arr) == 3).all():
        return False
    corners = shapely.get_num_coordinates(arr)
    if not np.isin(corners, (5, 7)).mean() > _limit("grid_cells_alike_min") or len(np.unique(corners)) > 2:
        return False
    size = np.asarray(areas_km2(layer), dtype=float)
    mid = float(np.median(size))
    return bool(mid > 0 and (np.abs(size / mid - 1) < _limit("grid_cell_size_off")).mean() > _limit("grid_cells_alike_min"))


def cells_missing(layer) -> int:
    """How many cells a grid leaves out inside itself: the holes in the ground its cells cover, in cells. 0 for a grid with none, and for one
    of more cells than are worth joining."""
    import numpy as np
    import shapely
    arr = np.asarray(layer.geometry.values, dtype=object)
    if not len(arr) or len(arr) > _limit("grid_holes_cells_max"):
        return 0
    size = float(np.median(shapely.area(arr)))
    if size <= 0:
        return 0
    whole = shapely.get_parts(shapely.union_all(shapely.make_valid(arr), grid_size=0.01 * size ** 0.5))
    holes = [shapely.area(shapely.polygons(r)) for p in whole if p.geom_type == "Polygon" for r in p.interiors]
    return int(sum(round(h / size) for h in holes if h > 0.6 * size))


def inside_points(layer):
    """One point inside each shape, in its largest part by ground area: the point that stands for a realm of a mainland and islands is on the mainland.
    A line or a point is as shapely places it. A GeoSeries with the layer's own index and projection."""
    import geopandas as gpd
    import shapely
    s, arr = _shapes(layer)
    whole = arr.copy()
    many = [i for i, g in enumerate(arr) if g is not None and g.geom_type in ("MultiPolygon", "GeometryCollection") and len(g.geoms) > 1]
    for i in many:
        parts = [q for q in shapely.get_parts(arr[i]) if q.geom_type == "Polygon" and not q.is_empty]
        if parts:
            size = areas_km2(gpd.GeoSeries(parts, crs=s.crs)) if s.crs is not None else shapely.area(parts)
            whole[i] = parts[int(size.argmax())]
    return gpd.GeoSeries(shapely.point_on_surface(whole), index=layer.index, crs=s.crs)


def clamp_lat(lat, limit: float = MERCATOR_LAT):
    """A latitude, or an array of them, held to what a map in Web Mercator can show, or to another parallel."""
    import numpy as np
    return np.clip(lat, -limit, limit) if hasattr(lat, "__len__") else max(-limit, min(limit, float(lat)))


def held(box, lat: float = 90.0) -> tuple[float, float, float, float]:
    """A plain box of degrees (west under east) held to the world: -180 to 180, and between the parallels -lat and lat. For a caller that takes one box
    and knows no window over 180 degrees; Bounds.pad keeps what crosses it."""
    w, s, e, n = (float(v) for v in box)
    return max(-180.0, w), max(-lat, s), min(180.0, e), min(lat, n)


def box_of(shapes) -> tuple[float, float, float, float] | None:
    """The box of a layer, a list of shapes or one shape in its own numbers; what is not a number is left out. None when nothing is left."""
    import numpy as np
    import shapely
    arr = _shapes(shapes)[1] if hasattr(shapes, "crs") else np.atleast_1d(np.array(shapes, dtype=object))
    b = shapely.bounds(arr) if len(arr) else np.zeros((0, 4))
    b = b[np.isfinite(b).all(axis=1)]
    if not len(b):
        return None
    return float(b[:, 0].min()), float(b[:, 1].min()), float(b[:, 2].max()), float(b[:, 3].max())


def sheet_box(ground, crs) -> tuple[float, float, float, float]:
    """The box on a sheet in `crs` that holds a window in degrees (a Bounds or four numbers), or a layer. A window's edges are followed, not its four
    corners; it is cut to what the projection can show, and a pole or a cut inside it is counted."""
    import geopandas as gpd
    import shapely
    if hasattr(ground, "crs"):
        b = box_of(project(ground, crs))
    else:
        w = Bounds.parse(ground)
        if is_degrees(crs):
            return w.unrolled()
        s, n = (w.south, w.north) if w.height > 0 else (max(-90.0, w.south - EDGE_DEG), min(90.0, w.north + EDGE_DEG))
        w = Bounds(w.west, s, w.west + (w.span or EDGE_DEG), n)
        g = shapely.segmentize(w.to_geometry(), min(1.0, max(w.span, w.height) / 40.0))
        b = box_of(project(gpd.GeoSeries([g], crs="EPSG:4326"), crs))
    if b is None:
        raise GeomError(f"nothing of the window lies on a sheet in {_crs_text(crs)[:60]}")
    return b


def shown(window, crs):
    """The ground that a rectangle x0, y0, x1, y1 on a sheet in `crs` shows, as a shape in degrees: what of it lies off the edge of the world is left out."""
    import geopandas as gpd
    import shapely
    x0, y0, x1, y1 = (float(v) for v in window)
    box = shapely.box(min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))
    if is_degrees(crs):
        return Bounds.parse(window).to_geometry()
    world = on_sheet(Bounds.world().to_geometry(), crs)
    return degrees(gpd.GeoSeries([shapely.intersection(box, world)], crs=crs)).iloc[0]


# --------------------------------------------------------------------------------------------------------------------------------- edges, sources, size

def far_ends(line) -> tuple[tuple[float, float], tuple[float, float]] | None:
    """The two ends of a line in degrees that lie farthest apart on the ground, ((lon, lat), (lon, lat)). Where a line of several parts touches 180 degrees on
    both sides it goes on there and does not end. None when it has no two ends."""
    import numpy as np
    import shapely
    if line is None or line.is_empty or shapely.get_dimensions(line) != 1:
        return None
    parts, _at = _simple(np.array([line], dtype=object))
    ends = np.array([shapely.get_coordinates(p)[k] for p in parts for k in (0, -1)])
    key = np.round(np.c_[np.where(np.abs(ends[:, 0]) >= 180.0 - EDGE_DEG, 180.0, ends[:, 0]), ends[:, 1]], 6)
    _u, back, n = np.unique(key, axis=0, return_inverse=True, return_counts=True)
    free = ends[n[back.ravel()] == 1]
    if len(free) < 2:
        return None
    free = free[:: max(1, len(free) // 1000)]
    lon, lat = np.radians(free[:, 0]), np.radians(free[:, 1])
    xyz = np.c_[np.cos(lat) * np.cos(lon), np.cos(lat) * np.sin(lon), np.sin(lat)]
    i, j = divmod(int(np.argmin(xyz @ xyz.T)), len(free))
    i, j = sorted((i, j))
    return tuple(map(float, free[i])), tuple(map(float, free[j]))


def cut_ends(layer):
    """The ends of a layer's lines that lie on its sheet's cut, as an array of points in its CRS: there the line goes on at the other side of the sheet, so the
    end is no place (no dot, no arrowhead, no label belongs on it)."""
    import numpy as np
    import shapely
    s, arr = _shapes(layer)
    src = s.crs
    parts = shapely.get_parts(shapely.get_parts(arr[~shapely.is_missing(arr)]))
    parts = parts[shapely.get_type_id(parts) == 1]
    ends = np.unique(np.concatenate([shapely.get_coordinates(shapely.get_point(parts, k)) for k in (0, -1)]), axis=0) if len(parts) else np.zeros((0, 2))
    if src is None or not len(ends):
        return ends[:0]
    if is_degrees(src):
        return ends[np.abs(ends[:, 0]) >= 180.0 - CUT_STEP_DEG]
    lon, lat = transformer(src, "EPSG:4326").transform(*ends.T)
    fwd = transformer("EPSG:4326", src)
    far = ~np.isfinite(lon)                                    # a hair past the sheet's edge: it does not read back
    with np.errstate(invalid="ignore"):
        for dx, dy in ((CUT_STEP_DEG, 0.0), (-CUT_STEP_DEG, 0.0), (0.0, CUT_STEP_DEG), (0.0, -CUT_STEP_DEG)):          # a step that lands across the sheet
            x, y = fwd.transform(wrap_lon(np.where(far, 0.0, lon) + dx), np.clip(np.where(far, 0.0, lat) + dy, -90.0, 90.0))
            far |= np.hypot(np.asarray(x) - ends[:, 0], np.asarray(y) - ends[:, 1]) > CUT_JUMP_M
    return ends[far]


def spots(areas) -> tuple:
    """(points in a layer's areas, what each stands for): points spread evenly over the layer, in no row or column, or a point in each part, by its area, where the parts are too thin or
    too few for them. What most of a layer lies on is a question for a few thousand points, not for the overlay of every edge."""
    import numpy as np
    import shapely
    geoms = np.asarray(areas, dtype=object)
    x0, y0, x1, y1 = shapely.total_bounds(geoms)
    n = int(_limit("overlay_spots_across"))
    k = np.arange(1, n * n + 1)
    pts = shapely.points(x0 + (x1 - x0) * (k * 0.7548776662466927 % 1), y0 + (y1 - y0) * (k * 0.5698402909980532 % 1))      # the plane's golden ratio: a grid fell in step with a survey's square lots
    pts = pts[held_by(pts, geoms)]
    if len(pts) >= n:
        return pts, np.ones(len(pts))
    parts = shapely.get_parts(geoms)
    return shapely.point_on_surface(parts), shapely.area(parts)


def held_by(pts, areas):
    """Which of the points lie in any of the areas."""
    import numpy as np
    import shapely
    out = np.zeros(len(pts), dtype=bool)
    out[np.unique(shapely.STRtree(shapely.get_parts(np.asarray(areas, dtype=object))).query(pts, predicate="intersects")[0])] = True
    return out


def _crossing(areas) -> int:
    """How many of an array's areas cross themselves. One in very many parts is looked at part by part: two parts that touch are drawn right, and
    the test of every part against every other took minutes."""
    import numpy as np
    import shapely
    many = shapely.get_num_geometries(areas) > _limit("overlay_parts_max")
    parts, at = shapely.get_parts(areas[many], return_index=True)
    return int((~shapely.is_valid(areas[~many])).sum()) + len(np.unique(at[~shapely.is_valid(parts)]))


def faults(layer, width: float) -> dict:
    """What a projected layer must not hold when it is drawn on a sheet `width` across, each with how many of its features do: `nan`, a vertex that is no
    number; `invalid`, an area that crosses itself; `long`, an edge over half the sheet long that goes the wrong way round the world: its middle is far off
    the way between its two ends. An edge that ends on the sheet's cut is the edge of the sheet."""
    import numpy as np
    import shapely
    s, arr = _shapes(layer)
    arr = arr[~shapely.is_missing(arr)]
    xy, at = shapely.get_coordinates(arr, return_index=True)
    out = {"nan": len(np.unique(at[~np.isfinite(xy).all(axis=1)])), "invalid": _crossing(arr[shapely.get_dimensions(arr) == 2])}
    if s.crs is None or is_degrees(s.crs):
        return {k: v for k, v in out.items() if v}
    arr = np.delete(arr, np.unique(at[~np.isfinite(xy).all(axis=1)]))
    xy, at = shapely.get_coordinates(arr, return_index=True)
    leap = (at[1:] == at[:-1]) & (np.hypot(*np.diff(xy, axis=0).T) > width / 2)          # between two parts of a feature too: those are looked at below
    rows, bad = np.unique(at[1:][leap]), 0
    back, cut = transformer(s.crs, "EPSG:4326"), cut_lon(s.crs)
    for g in arr[rows]:
        parts = shapely.get_parts(shapely.get_parts(g))
        for line in [*parts[shapely.get_type_id(parts) == 1], *shapely.get_rings(parts[shapely.get_type_id(parts) == 3])]:
            c = shapely.get_coordinates(line)
            k = np.flatnonzero(np.hypot(*np.diff(c, axis=0).T) > width / 2)
            if not len(k):
                continue
            (a, b, m) = (np.array(back.transform(*p.T)) for p in (c[k], c[k + 1], (c[k] + c[k + 1]) / 2))
            sure = np.isfinite(a + b + m).all(axis=0)
            a, b, m = a[:, sure], b[:, sure], m[:, sure]
            on = np.zeros(sure.sum(), bool) if cut is None else np.min([np.abs(wrap_lon(e[0] - cut)) for e in (a, b)], axis=0) < CUT_STEP_DEG
            if (~on & (_apart(a, m) + _apart(m, b) > 2.0 * _apart(a, b) + 1.0)).any():
                bad += 1
                break
    return {k: v for k, v in {**out, "long": bad}.items() if v}


def _apart(a, b):
    """Degrees of arc between two arrays of (lon, lat)."""
    import numpy as np
    (x, y), (u, v) = np.radians(a), np.radians(b)
    return np.degrees(np.arccos(np.clip(np.sin(y) * np.sin(v) + np.cos(y) * np.cos(v) * np.cos(x - u), -1.0, 1.0)))


def outlines(layer) -> list | None:
    """outline() of each row of a layer in degrees; None when no row has an edge that is only the plane's."""
    import numpy as np
    import shapely
    _s, arr = _shapes(layer)
    b = shapely.bounds(arr) if len(arr) else np.zeros((0, 4))
    with np.errstate(invalid="ignore"):
        at = (np.abs(b[:, [0, 2]]).max(axis=1, initial=0.0) >= 180.0 - EDGE_DEG) | (np.abs(b[:, [1, 3]]).max(axis=1, initial=0.0) >= 85.0 - LAT_SLACK_DEG)
    out = [outline(g) if a else None for g, a in zip(arr, at, strict=True)]
    return out if any(o is not None for o in out) else None


def tidy_area(shapes, gap: float):
    """One area of the shapes together for an outline drawn over a map: inlets narrower than twice `gap` are bridged, and islets and ponds that a line
    of that size would only fill in are left out (the largest part always stays), so a harbour is not a tangle of lines. Units are the shapes' own."""
    import numpy as np
    import shapely
    arr = np.asarray([g for g in np.atleast_1d(np.asarray(shapes, dtype=object)) if g is not None and not g.is_empty], dtype=object)
    if not len(arr):
        return shapely.Polygon()
    shut = shapely.make_valid(shapely.buffer(shapely.buffer(shapely.union_all(shapely.make_valid(arr)), gap, join_style="mitre", mitre_limit=2.0), -gap, join_style="mitre", mitre_limit=2.0))
    parts = [p for p in shapely.get_parts(shapely.get_parts(shut)) if p.geom_type == "Polygon" and not p.is_empty]
    if not parts:
        return shapely.union_all(arr)
    least = TIDY_PART_GAPS * gap * gap
    size = max(p.area for p in parts)
    kept = [shapely.Polygon(p.exterior, [r for r in p.interiors if shapely.Polygon(r).area >= least]) for p in parts if p.area >= min(least, size)]
    return kept[0] if len(kept) == 1 else shapely.MultiPolygon(kept)


TIDY_PART_GAPS = _limit("tidy_part_gaps")             # a part of an outlined area under this many squares of the gap is no more than its own line


def outline(shape):
    """The edge of an area in degrees as lines, without what is only the edge of the plane it was cut on: 180 degrees, the poles, and the parallel where
    Web Mercator ends. None when the area has no such edge: its own rings are its outline."""
    import numpy as np
    import shapely
    if shape is None or shape.is_empty or shapely.get_dimensions(shape) != 2:
        return None
    b = shape.bounds
    if b[0] > -180.0 + EDGE_DEG and b[2] < 180.0 - EDGE_DEG and max(abs(b[1]), abs(b[3])) < 85.0 - LAT_SLACK_DEG:
        return None
    lines, cut = [], False
    for r in (r for p in shapely.get_parts(shapely.get_parts(shape)) if p.geom_type == "Polygon" for r in [p.exterior, *p.interiors]):
        xy = shapely.get_coordinates(r)
        a, z = xy[:-1], xy[1:]
        on = (np.abs(a[:, 0]) >= 180.0 - EDGE_DEG) & (np.abs(z[:, 0]) >= 180.0 - EDGE_DEG)
        for lat in (90.0, MERCATOR_LAT, 85.0):
            for end in (b[1], b[3]):                              # a cut there is flat, and the shape ends at it
                if abs(abs(end) - lat) < LAT_SLACK_DEG:
                    on |= (np.abs(a[:, 1] - end) < EDGE_DEG) & (np.abs(z[:, 1] - end) < EDGE_DEG)
        jump = np.abs(z[:, 0] - a[:, 0]) > 180.0
        if not on.any() and not jump.any():
            lines.append(shapely.LineString(xy))
            continue
        cut = True
        k = int(np.flatnonzero(on | jump)[0]) + 1
        ring, off, leap = np.vstack([a[k:], a[:k], a[k:k + 1] if k < len(a) else a[:1]]), np.roll(on, -k), np.roll(jump, -k)
        run = []
        for i in range(len(off)):
            if off[i]:
                lines += [shapely.LineString(run)] if len(run) > 1 else []
                run = []
                continue
            run = run or [ring[i]]
            if leap[i]:                                           # the edge crosses 180 degrees: it ends on the meridian and goes on across it
                side = math.copysign(180.0, ring[i][0])
                x = ring[i + 1][0] + 2 * side
                t = (side - ring[i][0]) / (x - ring[i][0]) if x != ring[i][0] else 0.0
                y = ring[i][1] + t * (ring[i + 1][1] - ring[i][1])
                run.append(np.array([side, y]))
                lines += [shapely.LineString(run)]
                run = [np.array([-side, y])]
            run.append(ring[i + 1])
        lines += [shapely.LineString(run)] if len(run) > 1 else []
    lines = [ln for ln in lines if ln.length > 0]
    if not cut or not lines:
        return None
    return shapely.multilinestrings(lines) if len(lines) > 1 else lines[0]


@dataclass(frozen=True, slots=True)
class Fit:
    """How much of a window a source serves: `ok` when all of it, `share` of its height between its parallels, `part` the window it does serve."""
    ok: bool
    share: float
    part: Bounds | None
    why: str


def source_fits(window, *, south: float = -MERCATOR_LAT, north: float = MERCATOR_LAT, of: str = "Web Mercator tiles") -> Fit:
    """How much of a window a source can serve that ends at two parallels. Every tile set in Web Mercator ends near 85 degrees; past it a window needs a
    polar source, or none."""
    w = Bounds.parse(window)
    s, n = max(w.south, south), min(w.north, north)
    if s > w.south + LAT_SLACK_DEG or n < w.north - LAT_SLACK_DEG:
        end = " and ".join(f"{abs(v):.0f}{chr(176)}{'S' if v < 0 else 'N'}" for v, hit in ((south, w.south < south), (north, w.north > north)) if hit)
        if s >= n:
            return Fit(False, 0.0, None, f"{of} end at {end}; the window lies wholly past it")
        part = Bounds(w.west, s, w.west + w.span, n)
        return Fit(False, (n - s) / w.height, part, f"{of} end at {end}, and the window reaches {max(abs(w.south), abs(w.north)):.0f}{chr(176)}")
    return Fit(True, 1.0, w, "")


def thin(shapes, tol: float, speck: float) -> tuple:
    """(shapes, parts dropped): an array of areas or lines simplified by `tol` part by part, without the parts smaller than `speck` across; the largest part
    of each shape stays. A thousand islands are a thousand small jobs here, where one shape of them all is a million."""
    import numpy as np
    import shapely
    arr = np.asarray(shapes, dtype=object)
    parts, at = shapely.get_parts(arr, return_index=True)
    if not len(parts):
        return arr, 0
    size = np.where(shapely.get_dimensions(parts) == 2, np.sqrt(shapely.area(parts)), shapely.length(parts))
    keep = (size >= speck) | (shapely.get_dimensions(parts) == 0)
    order = np.lexsort((-size, at))
    keep[order[np.concatenate([[True], np.diff(at[order]) > 0])]] = True          # the largest part of each feature stays
    whole = _without_pinholes(parts[keep], speck)
    got = shapely.simplify(whole, tol, preserve_topology=True)
    got = np.where(shapely.is_empty(got), whole, got)
    new = arr.copy()
    at = at[keep]
    for i, group in zip(np.unique(at), np.split(got, np.flatnonzero(np.diff(at)) + 1), strict=True):
        new[i] = of_dim(shapely.GeometryCollection(list(group)), int(shapely.get_dimensions(arr[i])))
    for i in np.flatnonzero(~shapely.is_valid(new)):               # two neighbours that now touch or overlap are one
        new[i] = of_dim(shapely.union_all(valid(shapely.get_parts(new[i]))), int(shapely.get_dimensions(new[i])))
    return new, int((~keep).sum())


def _without_pinholes(parts, speck: float):
    """Areas without the holes too small to be seen: a cleared county with 36,000 holes of one cell each is 36,000 edges to keep apart for nothing."""
    import numpy as np
    import shapely
    out = parts.copy()
    for i in np.flatnonzero(shapely.get_num_interior_rings(parts) > 0):
        holes = shapely.get_rings(parts[i])[1:]
        seen = np.sqrt(shapely.area(shapely.polygons(holes))) >= speck
        if not seen.all():
            out[i] = shapely.polygons(shapely.get_exterior_ring(parts[i]), holes[seen])
    return out


def for_pen(shape, pen: float):
    """An area as a thick pen can outline it: the creeks and gaps its two strokes would fill are closed, and holes and islands of a few pens across are left
    out (never the largest part). `pen`: the width of the stroke, in the units of the shape."""
    import numpy as np
    import shapely
    if shape is None or shape.is_empty or not pen > 0 or shapely.get_dimensions(shape) != 2:
        return shape
    least = (_limit("pen_speck") * pen) ** 2
    parts = shapely.get_parts(of_dim(valid(shape), 2).buffer(pen).buffer(-pen))
    size = shapely.area(parts)
    parts = parts[(size >= least) | (size == size.max(initial=0.0))]
    if not len(parts):
        return shape
    whole = [shapely.Polygon(p.exterior, [r for r in p.interiors if shapely.Polygon(r).area >= least]) for p in parts]
    return of_dim(shapely.union_all(np.array(whole, dtype=object)), 2)


_THINNED: dict = {}                # what to_scale() made of a layer, for the many who ask for the same one in a build


def to_scale(layer, unit_per_mm: float, *, said: list | None = None, force: bool = False):
    """A projected layer of areas or lines thinned to what a sheet can show, when it holds more vertices or parts than a drawing has use for: specks under a
    dot of the pen go (never the last part of a feature), and edges are simplified to a fraction of the finest line. Under that budget it comes back as
    it is. `unit_per_mm`: how many of its units one printed millimetre covers."""
    import weakref
    import shapely
    if layer is None or not len(layer) or not unit_per_mm > 0:
        return layer
    _s, arr = _shapes(layer)
    before = int(shapely.get_num_coordinates(arr).sum())
    was, asked = _THINNED.get(id(layer)), (unit_per_mm, force, before)
    if was and was[0]() is layer and was[1] == asked:
        return was[2]
    out = layer
    if force or before > _limit("drawn_vertices_max") or int(shapely.get_num_geometries(arr).sum()) > _limit("drawn_parts_max") + len(arr):
        tol = _limit("simplify_max_mm") * unit_per_mm
        new, dropped = thin(arr, tol, 2 * tol)
        if said is not None:
            said.append(f"thinned to what the sheet can show: {before:,} vertices to {int(shapely.get_num_coordinates(new).sum()):,}"
                        + (f", {dropped:,} specks smaller than a dot left out" if dropped else ""))
        out = layer.set_geometry(list(new), crs=layer.crs) if hasattr(layer, "columns") else type(layer)(new, index=layer.index, crs=layer.crs)
    for k in [k for k, v in _THINNED.items() if v[0]() is None]:
        del _THINNED[k]
    _THINNED[id(layer)] = (weakref.ref(layer), asked, out)
    return out


SAMPLED = int(_limit("layer_samples_max"))      # features enough to say what share of a layer lies on something


def samples(layers, each: int = 40, most: int = SAMPLED):
    """Points that stand for the features of these layers: a point itself, `each` points along a line. A layer of a continent's 24,000 railway lines was a
    million points, asked one by one of an unprepared coastline (a minute of a draft): of more than `most` features, evenly spaced ones are taken."""
    import numpy as np
    import shapely
    out = []
    for values in layers:
        g = np.asarray(values, dtype=object)
        g = shapely.get_parts(g[~(shapely.is_missing(g) | shapely.is_empty(g))])
        if len(g) > most:
            g = g[np.linspace(0, len(g) - 1, most).astype(int)]
        dot = shapely.get_type_id(g) == 0
        out.append(g[dot])
        lines = g[~dot]
        lines = np.where(np.isin(shapely.get_type_id(lines), (3,)), shapely.boundary(lines), lines) if len(lines) else lines
        if len(lines):
            out.append(shapely.line_interpolate_point(lines[:, None], np.linspace(0, 1, each)[None, :], normalized=True).ravel())
    return np.concatenate(out) if out else np.empty(0, dtype=object)


def joined(shapes):
    """The union of many areas, joined only where they meet. Land comes as thousands of islands that lie clear of each other: joining the coast of a whole
    continent as one took over a minute, three times in a build."""
    import numpy as np
    import shapely
    got = shapely.get_parts(np.asarray(shapes, dtype=object).ravel())
    got = got[(shapely.get_type_id(got) == 3) & ~shapely.is_empty(got)]
    if not len(got):
        return shapely.Polygon()
    order = np.argsort(-shapely.get_num_coordinates(got), kind="stable")
    got = got[order]                                      # the long coasts first: each is prepared once and asked about the small ones
    a, b = shapely.STRtree(got).query(got)
    a, b = a[a < b], b[a < b]
    shapely.prepare(got[np.unique(a)])
    met = shapely.intersects(got[a], got[b])
    a, b = np.r_[a[met], b[met]], np.r_[b[met], a[met]]
    group = np.arange(len(got))
    while len(a):                                         # each takes the lowest number of those it meets, until nothing changes
        new = group.copy()
        np.minimum.at(new, a, group[b])
        new = new[new]
        if (new == group).all():
            break
        group = new
    alone = np.bincount(group, minlength=len(got))[group] == 1
    out = list(got[alone])
    order = np.argsort(group[~alone], kind="stable")
    rest, of = got[~alone][order], group[~alone][order]
    for piece in np.split(rest, np.flatnonzero(np.diff(of)) + 1) if len(rest) else []:
        try:
            whole = shapely.union_all(piece)
        except shapely.errors.GEOSException:              # an area that crosses itself, as many a hand-drawn or thinned one does: mended first
            whole = shapely.union_all(shapely.make_valid(piece))
        out += [p for p in shapely.get_parts(shapely.get_parts(whole)) if p.geom_type == "Polygon"]
    return shapely.MultiPolygon(out) if len(out) > 1 else out[0]
