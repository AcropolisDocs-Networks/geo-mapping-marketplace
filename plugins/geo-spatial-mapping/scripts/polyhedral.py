"""polyhedral: the world on the faces of a solid, unfolded into a net (5.23.0, TODO "Polyhedral projections" and "polyhedral solids beyond
the four", spec 3.7.0 C1 to C4).

# 5.23.0 (TODO, waiting list: polyhedral projections, held by D12): PROJ has no polyhedral net (only `isea`, one fixed icosahedron), so this
# is the plugin's own transform. The plan and the renderer keep their pyproj CRS; a polyhedral map takes its own road (polyhedral_map.py),
# which projects every layer here and draws the net, the furniture and the folded solid itself.

The pieces:
  - Solids: cube, octahedron, icosahedron, truncated-icosahedron (the football: 12 pentagons, 20 hexagons), dymaxion (Fuller's icosahedron,
    placed so its twelve corners lie in the ocean), rhombicuboctahedron (18 squares, 8 triangles) and geodesic-N (a myriahedral solid: the
    icosahedron's faces cut into N x N triangles, 20 N^2 faces, for van Wijk's myriahedral nets).
  - Each face is a gnomonic projection: a point of the globe goes to the face its ray from the centre meets first, where the ray meets the
    face's plane. Great circles are straight on every face, so a face's edges cut the globe along great circles and clipping is exact.
  - Orientation: [lon, lat, roll] puts that place at the centre of the first face, turned `roll` degrees about it; `auto` is a seeded search
    scored as a test map (keep a layer's points together on one face, off the seams, a layer off the cut seams).
  - Net: a spanning tree of the faces, each child face unfolded about the edge it shares with its parent. `auto` joins the faces across the
    seams that carry the most land and never lets two faces overlap (a face that cannot be placed without overlapping is placed anyway and
    reported, which only a myriahedral solid can need). A list of face numbers is the order they are joined in.
  - Clipping: polygons are clipped to each face's cone in 3D (Sutherland-Hodgman against the face's edge planes, which pass through the
    centre); lines are cut where they pass from one face to the next, at the exact plane between the two faces, so a line crossing a cut seam
    is split and one crossing a joined seam stays continuous.
  - The fold: the net folded back into the solid, face by face about its hinge (`fold_frames`), for the inset and the animation.
"""
from __future__ import annotations

import heapq
import math
from dataclasses import dataclass, field

import numpy as np
import geom as gk

SOLIDS = ("cube", "octahedron", "icosahedron", "truncated-icosahedron", "dymaxion", "rhombicuboctahedron")
GEODESIC_MAX = 8
DENSIFY_DEG = 1.0
PHI = (1 + 5 ** 0.5) / 2
# Fuller's icosahedron, as Robert W. Gray published it for the Dymaxion map: six corners (the other six are their antipodes), unit vectors in
# the frame x = (0 E, 0 N), y = (90 E, 0 N), z = north pole. Every one of the twelve lies in the ocean.
FULLER = np.array([
    [0.420152426708710003, 0.078145249402782959, 0.904082550615019298],
    [0.995009439436241649, -0.091347795276427931, 0.040147175877166645],
    [0.518836730327364437, 0.835420380378235850, 0.181331837557262454],
    [-0.414682225320335218, 0.655962405434800777, 0.630675807891475371],
    [-0.515455959944041808, -0.381716898287133011, 0.767200992517747538],
    [0.355781402532944713, -0.843580002466178147, 0.402234226602925571],
])


class PolyError(ValueError):
    def __init__(self, message: str, rule: str = "MAP-POLY-001"):
        super().__init__(message)
        self.rule = rule


# ---------------------------------------------------------------------------------------------------------------- the globe in 3D
def to_xyz(lon, lat) -> np.ndarray:
    lon, lat = np.radians(np.asarray(lon, float)), np.radians(np.asarray(lat, float))
    c = np.cos(lat)
    return np.stack([c * np.cos(lon), c * np.sin(lon), np.sin(lat)], axis=-1)


def to_lonlat(xyz) -> np.ndarray:
    x = np.asarray(xyz, float)
    x = x / np.linalg.norm(x, axis=-1, keepdims=True)
    return np.stack([np.degrees(np.arctan2(x[..., 1], x[..., 0])), np.degrees(np.arcsin(np.clip(x[..., 2], -1, 1)))], axis=-1)


def rot_axis(axis, angle: float) -> np.ndarray:
    a = np.asarray(axis, float)
    a = a / np.linalg.norm(a)
    K = np.array([[0, -a[2], a[1]], [a[2], 0, -a[0]], [-a[1], a[0], 0]])
    return np.eye(3) + math.sin(angle) * K + (1 - math.cos(angle)) * K @ K


def rot_between(a, b) -> np.ndarray:
    a, b = np.asarray(a, float) / np.linalg.norm(a), np.asarray(b, float) / np.linalg.norm(b)
    v, c = np.cross(a, b), float(np.dot(a, b))
    if np.linalg.norm(v) < 1e-12:
        if c > 0:
            return np.eye(3)
        perp = np.cross(a, [1, 0, 0] if abs(a[0]) < 0.9 else [0, 1, 0])
        return rot_axis(perp, math.pi)
    return rot_axis(v, math.atan2(np.linalg.norm(v), c))


def random_rotation(rng) -> np.ndarray:
    q = rng.normal(size=4)
    q /= np.linalg.norm(q)
    w, x, y, z = q
    return np.array([[1 - 2 * (y * y + z * z), 2 * (x * y - w * z), 2 * (x * z + w * y)],
                     [2 * (x * y + w * z), 1 - 2 * (x * x + z * z), 2 * (y * z - w * x)],
                     [2 * (x * z - w * y), 2 * (y * z + w * x), 1 - 2 * (x * x + y * y)]])


# ---------------------------------------------------------------------------------------------------------------- solids
@dataclass
class Solid:
    name: str
    verts: np.ndarray                    # (V, 3), circumradius 1
    faces: list                          # each a list of vertex indices, counter-clockwise seen from outside
    normals: np.ndarray = None           # (F, 3) outward unit normals
    dist: np.ndarray = None              # (F,) plane distance from the centre
    centers: np.ndarray = None           # (F, 3) unit direction of each face's centre
    basis: list = None                   # per face (u, v): in-plane axes, u x v = normal
    edge_planes: list = None             # per face (k, 3): normals of the planes through the centre and each edge, pointing inwards
    adjacency: dict = field(default_factory=dict)   # (f, g) -> (vertex a, vertex b) of the shared edge

    def kind_of(self, f: int) -> str:
        return {3: "triangle", 4: "square", 5: "pentagon", 6: "hexagon"}.get(len(self.faces[f]), f"{len(self.faces[f])}-gon")


def _hull_faces(pts: np.ndarray, tol: float = 1e-6) -> list:
    from scipy.spatial import ConvexHull
    h = ConvexHull(pts)
    groups: dict = {}
    for simp, eq in zip(h.simplices, h.equations):
        key = None
        for k in groups:
            if np.allclose(eq, k, atol=tol * 10):
                key = k
                break
        if key is None:
            key = tuple(eq)
            groups[key] = set()
        groups[key].update(int(i) for i in simp)
    faces = []
    for eq, vs in groups.items():
        n = np.array(eq[:3])
        vs = list(vs)
        c = pts[vs].mean(axis=0)
        u = pts[vs[0]] - c
        u /= np.linalg.norm(u)
        v = np.cross(n, u)
        ang = [math.atan2(np.dot(pts[i] - c, v), np.dot(pts[i] - c, u)) for i in vs]
        faces.append([vs[i] for i in np.argsort(ang)])
    return faces


def _icosahedron() -> np.ndarray:
    p = []
    for a in (-1, 1):
        for b in (-PHI, PHI):
            p += [(0, a, b), (a, b, 0), (b, 0, a)]
    return np.array(p, float)


def _edges(pts: np.ndarray) -> list:
    d = np.linalg.norm(pts[:, None] - pts[None], axis=-1)
    m = d[d > 1e-9].min()
    return [(i, j) for i in range(len(pts)) for j in range(i + 1, len(pts)) if abs(d[i, j] - m) < 1e-6 * max(1.0, m)]


def _vertices(name: str) -> np.ndarray:
    if name == "cube":
        return np.array([(x, y, z) for x in (-1, 1) for y in (-1, 1) for z in (-1, 1)], float)
    if name == "octahedron":
        return np.array([(1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1), (0, 0, -1)], float)
    if name == "icosahedron":
        return _icosahedron()
    if name == "dymaxion":
        return np.vstack([FULLER, -FULLER])
    if name == "truncated-icosahedron":
        ico = _icosahedron()
        out = []
        for i, j in _edges(ico):
            a, b = ico[i], ico[j]
            out += [a + (b - a) / 3, a + 2 * (b - a) / 3]
        return np.array(out)
    if name == "rhombicuboctahedron":
        s = 1 + 2 ** 0.5
        base = set()
        for x in (-1, 1):
            for y in (-1, 1):
                for z in (-s, s):
                    for perm in ((x, y, z), (x, z, y), (z, x, y)):
                        base.add(perm)
        return np.array(sorted(base), float)
    m = __import__("re").match(r"^geodesic-(\d+)$", name)
    if m:
        n = int(m.group(1))
        if not 1 <= n <= GEODESIC_MAX:
            raise PolyError(f"geodesic-N takes N from 1 to {GEODESIC_MAX} (20 N^2 faces)")
        ico = _icosahedron()
        ico /= np.linalg.norm(ico, axis=1, keepdims=True)
        tris = _hull_faces(ico)
        pts = []
        for t in tris:
            a, b, c = ico[t[0]], ico[t[1]], ico[t[2]]
            for i in range(n + 1):
                for j in range(n + 1 - i):
                    k = n - i - j
                    p = (a * i + b * j + c * k) / n
                    pts.append(p / np.linalg.norm(p))
        pts = np.array(pts)
        keep = []
        for p in pts:
            if not any(np.linalg.norm(p - q) < 1e-9 for q in keep):
                keep.append(p)
        return np.array(keep)
    raise PolyError(f"solid is one of {', '.join(SOLIDS)} or geodesic-N (N 1 to {GEODESIC_MAX}), not '{name}'")


_CACHE: dict = {}


def solid(name: str) -> Solid:
    """A solid with circumradius 1, its faces, planes, bases, edge planes and adjacency."""
    name = str(name or "").strip().lower()
    if name == "football":
        name = "truncated-icosahedron"
    if name in _CACHE:
        return _CACHE[name]
    v = _vertices(name)
    v = v / np.linalg.norm(v, axis=1, keepdims=True)
    faces = _hull_faces(v)
    normals, dist, centers, basis, planes = [], [], [], [], []
    for f in faces:
        P = v[f]
        c = P.mean(axis=0)
        n = np.cross(P[1] - P[0], P[2] - P[0])
        n /= np.linalg.norm(n)
        if np.dot(n, c) < 0:
            n = -n
            f.reverse()
            P = v[f]
        d = float(np.dot(n, P[0]))
        u = P[0] - n * d
        u -= n * np.dot(u, n)
        u /= np.linalg.norm(u)
        normals.append(n)
        dist.append(d)
        centers.append(n)
        basis.append((u, np.cross(n, u)))
        ep = []
        for i in range(len(f)):
            m = np.cross(v[f[i]], v[f[(i + 1) % len(f)]])
            ep.append(m if np.dot(m, n) > 0 else -m)
        planes.append(np.array(ep))
    s = Solid(name, v, faces, np.array(normals), np.array(dist), np.array(centers), basis, planes)
    edge_of: dict = {}
    for fi, f in enumerate(faces):
        for i in range(len(f)):
            a, b = f[i], f[(i + 1) % len(f)]
            edge_of.setdefault((min(a, b), max(a, b)), []).append(fi)
    for (a, b), fs in edge_of.items():
        if len(fs) == 2:
            s.adjacency[(fs[0], fs[1])] = (a, b)
            s.adjacency[(fs[1], fs[0])] = (a, b)
    _CACHE[name] = s
    return s


# ---------------------------------------------------------------------------------------------------------------- orientation
def orientation_matrix(sol: Solid, orientation) -> np.ndarray:
    """R such that R @ globe_xyz is the point in the solid's frame. [lon, lat, roll]: that place at face 0's centre, turned roll degrees."""
    if orientation is None or (isinstance(orientation, str) and orientation == "native"):
        return np.eye(3)
    if isinstance(orientation, np.ndarray) and orientation.shape == (3, 3):
        return orientation
    if not (isinstance(orientation, (list, tuple)) and len(orientation) in (2, 3)):
        raise PolyError("orientation is auto, native or [lon, lat, roll]")
    lon, lat = float(orientation[0]), float(orientation[1])
    roll = float(orientation[2]) if len(orientation) == 3 else 0.0
    if not (-180 <= lon <= 180 and -90 <= lat <= 90):
        raise PolyError("orientation [lon, lat, roll]: longitude -180 to 180, latitude -90 to 90")
    R = rot_between(to_xyz(lon, lat), sol.centers[0])
    return rot_axis(sol.centers[0], math.radians(roll)) @ R


def face_of(sol: Solid, P: np.ndarray) -> np.ndarray:
    """The face each point (N, 3) in the solid's frame projects to: the plane its ray meets first."""
    return np.argmax((P @ sol.normals.T) / sol.dist, axis=1)


def seam_margin(sol: Solid, P: np.ndarray, faces: np.ndarray) -> np.ndarray:
    """Angular distance (degrees) from each point to the nearest edge of its own face."""
    out = np.empty(len(P))
    for i, (p, f) in enumerate(zip(P, faces)):
        s = sol.edge_planes[f] @ p / np.linalg.norm(sol.edge_planes[f], axis=1)
        out[i] = math.degrees(math.asin(max(-1.0, min(1.0, float(s.min())))))
    return out


def auto_orientation(sol: Solid, *, together=None, off_seams=None, land=None, tries: int = 4000, seed: int = 22) -> tuple[np.ndarray, dict]:
    """a test map's search: random rotations (seeded), scored for the `together` points on as few faces as possible and away from the seams, the
    `off_seams` points away from the seams, and land away from the corners. -> (R, report)."""
    rng = np.random.default_rng(seed)
    T = to_xyz(*np.asarray(together, float).T) if together is not None and len(together) else None
    O = to_xyz(*np.asarray(off_seams, float).T) if off_seams is not None and len(off_seams) else None
    L = to_xyz(*np.asarray(land, float).T) if land is not None and len(land) else None
    verts = sol.verts
    best = (None, -1e18, None)
    for k in range(tries):
        R = np.eye(3) if k == 0 else random_rotation(rng)
        score, rep = 0.0, {}
        if T is not None:
            P = T @ R.T
            f = face_of(sol, P)
            nf = len(set(f.tolist()))
            m = seam_margin(sol, P, f).min()
            score += -100.0 * (nf - 1) + 2.0 * min(m, 10.0)
            rep.update(together_faces=nf, together_margin_deg=round(float(m), 2))
        if O is not None:
            P = O @ R.T
            m = seam_margin(sol, P, face_of(sol, P))
            score += 0.5 * float(np.clip(m, 0, 5).mean())
        if L is not None:
            P = L @ R.T
            near = (P @ verts.T).max(axis=1)                     # cos of the angle to the nearest corner
            score -= 20.0 * float((near > math.cos(math.radians(4))).mean())
        if score > best[1]:
            best = (R, score, rep)
    return best[0], {"tries": tries, "seed": seed, "score": round(best[1], 2), **(best[2] or {})}


# ---------------------------------------------------------------------------------------------------------------- face coordinates
def face_xy(sol: Solid, f: int, P: np.ndarray) -> np.ndarray:
    """Gnomonic coordinates on face f of points (N, 3) in the solid's frame (all on f's side)."""
    n, d = sol.normals[f], sol.dist[f]
    q = P * (d / (P @ n))[:, None]
    u, v = sol.basis[f]
    c = n * d
    return np.stack([(q - c) @ u, (q - c) @ v], axis=1)


def face_poly(sol: Solid, f: int) -> np.ndarray:
    return face_xy(sol, f, sol.verts[sol.faces[f]])


def clip_ring(sol: Solid, f: int, X: np.ndarray) -> np.ndarray:
    """A closed ring (N, 3) clipped to face f's cone (Sutherland-Hodgman against each edge plane through the centre)."""
    for m in sol.edge_planes[f]:
        if len(X) == 0:
            break
        s = X @ m
        ins = s >= 0
        if ins.all():
            continue
        if not ins.any():
            return np.empty((0, 3))
        Xn, sn = np.roll(X, -1, axis=0), np.roll(s, -1)
        cross = ins != np.roll(ins, -1)
        with np.errstate(divide="ignore", invalid="ignore"):
            t = np.where(cross, s / (s - sn), 0.0)
        Ipt = X + t[:, None] * (Xn - X)
        pts = np.stack([X, Ipt], axis=1)
        mask = np.stack([ins, cross], axis=1)
        X = pts[mask]
    return X


def split_line(sol: Solid, X: np.ndarray) -> list[tuple[int, np.ndarray]]:
    """A polyline (N, 3) as runs on one face each, each run ending on the exact plane between its face and the next."""
    if len(X) < 2:
        return []
    f = face_of(sol, X)
    out, start = [], 0
    cur = [X[0]]
    for i in range(1, len(X)):
        if f[i] == f[i - 1]:
            cur.append(X[i])
            continue
        a, b = f[i - 1], f[i]
        w = sol.normals[a] / sol.dist[a] - sol.normals[b] / sol.dist[b]
        sa, sb = float(X[i - 1] @ w), float(X[i] @ w)
        t = sa / (sa - sb) if sa != sb else 0.5
        p = X[i - 1] + t * (X[i] - X[i - 1])
        cur.append(p)
        out.append((int(a), np.array(cur)))
        cur = [p, X[i]]
        start = i
    del start
    out.append((int(f[-1]), np.array(cur)))
    return [(fi, r) for fi, r in out if len(r) >= 2]


def densify_lonlat(coords, step: float = DENSIFY_DEG) -> np.ndarray:
    c = np.asarray(coords, float)[:, :2]
    if len(c) < 2:
        return c
    out = [c[0]]
    for a, b in zip(c[:-1], c[1:]):
        n = max(1, int(math.ceil(max(abs(b[0] - a[0]), abs(b[1] - a[1])) / step)))
        if n > 1:
            out.extend(a + (b - a) * (k / n) for k in range(1, n))
        out.append(b)
    return np.array(out)


# ---------------------------------------------------------------------------------------------------------------- the net
@dataclass
class Net:
    solid: Solid
    R: np.ndarray
    parent: dict                        # face -> parent face (root: None)
    order: list                         # faces in the order they were joined
    xf: dict                            # face -> (A (2x2), t (2,)): face-local xy -> net xy
    polys: dict                         # face -> (k, 2) polygon in net coords
    overlaps: list = field(default_factory=list)
    cut_land: float = 0.0               # share of the land samples on the seams that are cut

    def to_net(self, f: int, xy: np.ndarray) -> np.ndarray:
        A, t = self.xf[f]
        return xy @ A.T + t

    def rotate(self, deg: float) -> None:
        a = math.radians(deg)
        Rm = np.array([[math.cos(a), -math.sin(a)], [math.sin(a), math.cos(a)]])
        self.xf = {f: (Rm @ A, Rm @ t) for f, (A, t) in self.xf.items()}
        self.polys = {f: p @ Rm.T for f, p in self.polys.items()}

    def bounds(self) -> tuple:
        P = np.vstack(list(self.polys.values()))
        return float(P[:, 0].min()), float(P[:, 1].min()), float(P[:, 0].max()), float(P[:, 1].max())


def _rigid(a_from, b_from, a_to, b_to):
    d1, d2 = b_from - a_from, b_to - a_to
    ang = math.atan2(d2[1], d2[0]) - math.atan2(d1[1], d1[0])
    A = np.array([[math.cos(ang), -math.sin(ang)], [math.sin(ang), math.cos(ang)]])
    return A, a_to - A @ a_from


def seam_land(sol: Solid, R: np.ndarray, land_contains, samples: int = 24) -> dict:
    """(f, g) -> share of land along the seam they share, sampled on the globe."""
    out = {}
    Rt = R.T
    for (f, g), (a, b) in sol.adjacency.items():
        if f > g:
            continue
        t = np.linspace(0.05, 0.95, samples)[:, None]
        P = sol.verts[a] * (1 - t) + sol.verts[b] * t
        ll = to_lonlat(P @ Rt.T)
        share = float(np.mean(land_contains(ll[:, 0], ll[:, 1]))) if land_contains else 0.0
        out[(f, g)] = out[(g, f)] = share
    return out


def unfold(sol: Solid, R: np.ndarray, *, root: int = 0, order=None, weights: dict | None = None, seed: int = 0) -> Net:
    """The net: Prim's tree from `root`, joining across the heaviest seams first (weights: land share), never overlapping when it can be avoided.
    `order` (a list of faces) joins the faces in that order, each to the first face already placed next to it."""
    from shapely import STRtree
    from shapely.geometry import Polygon
    rng = np.random.default_rng(seed)
    local = {f: face_poly(sol, f) for f in range(len(sol.faces))}
    xf = {root: (np.eye(2), np.zeros(2))}
    polys = {root: local[root]}
    shp = {root: Polygon(local[root])}
    parent, placed_order, overlaps = {root: None}, [root], []
    nbrs: dict = {}
    for (f, g) in sol.adjacency:
        nbrs.setdefault(f, []).append(g)
    weights = weights or {}

    def place(child: int, par: int):
        a, b = sol.adjacency[(child, par)]
        fa, fb = sol.faces[par].index(a), sol.faces[par].index(b)
        A_p, B_p = polys[par][fa], polys[par][fb]
        ca, cb = sol.faces[child].index(a), sol.faces[child].index(b)
        A, t = _rigid(local[child][ca], local[child][cb], A_p, B_p)
        return A, t, local[child] @ A.T + t

    def overlaps_any(poly_xy, skip):
        p = Polygon(poly_xy).buffer(-1e-6 * max(1e-9, math.sqrt(abs(Polygon(poly_xy).area))))
        tree = STRtree([shp[k] for k in shp])
        keys = list(shp)
        return any(keys[i] != skip and shp[keys[i]].intersection(p).area > 1e-9 for i in tree.query(p))

    if order:
        want = [int(x) for x in order]
        if sorted(set(want) | {root}) != list(range(len(sol.faces))):
            raise PolyError(f"net lists every face of the {sol.name} once ({len(sol.faces)} faces, 0 to {len(sol.faces) - 1})")
        for f in [x for x in want if x != root]:
            par = next((g for g in nbrs.get(f, []) if g in polys), None)
            if par is None:
                raise PolyError(f"net: face {f} has no neighbour placed before it")
            A, t, P = place(f, par)
            if overlaps_any(P, par):
                overlaps.append(f)
            xf[f], polys[f], shp[f], parent[f] = (A, t), P, Polygon(P), par
            placed_order.append(f)
    else:
        heap = []

        def push(f):
            for g in nbrs.get(f, []):
                if g not in polys:
                    heapq.heappush(heap, (-weights.get((f, g), 0.0), float(rng.random()), g, f))
        push(root)
        deferred: dict = {}
        while len(polys) < len(sol.faces):
            if not heap:
                f, par = next(iter(deferred.items()))
                A, t, P = place(f, par)
                overlaps.append(f)
                xf[f], polys[f], shp[f], parent[f] = (A, t), P, Polygon(P), par
                placed_order.append(f)
                deferred.pop(f, None)
                push(f)
                continue
            _w, _r, f, par = heapq.heappop(heap)
            if f in polys:
                continue
            A, t, P = place(f, par)
            if overlaps_any(P, par):
                deferred.setdefault(f, par)
                continue
            deferred.pop(f, None)
            xf[f], polys[f], shp[f], parent[f] = (A, t), P, Polygon(P), par
            placed_order.append(f)
            push(f)
    net = Net(sol, R, parent, placed_order, xf, polys, overlaps)
    if weights:
        joined = {(min(f, p), max(f, p)) for f, p in parent.items() if p is not None}
        cut = [w for (f, g), w in weights.items() if f < g and (f, g) not in joined]
        tot = sum(w for (f, g), w in weights.items() if f < g)
        net.cut_land = round(sum(cut) / tot, 3) if tot else 0.0
    return net


# ---------------------------------------------------------------------------------------------------------------- projecting geometry
def project_geom(net: Net, geom) -> list[tuple[int, object]]:
    """A shapely geometry in lon/lat as [(face, geometry in net coords)], clipped per face and split at the seams."""
    import shapely
    from shapely.geometry import LineString, Point, Polygon
    sol, R = net.solid, net.R
    out = []
    gt = geom.geom_type
    if gt in ("Point", "MultiPoint"):
        for p in shapely.get_parts(geom):
            X = to_xyz(p.x, p.y)[None] @ R.T
            f = int(face_of(sol, X)[0])
            xy = net.to_net(f, face_xy(sol, f, X))[0]
            out.append((f, Point(xy)))
        return out
    if gt in ("LineString", "MultiLineString"):
        for ln in shapely.get_parts(geom):
            X = to_xyz(*densify_lonlat(ln.coords).T) @ R.T
            for f, run in split_line(sol, X):
                xy = net.to_net(f, face_xy(sol, f, run))
                if len(xy) >= 2:
                    out.append((f, LineString(xy)))
        return out
    if gt in ("Polygon", "MultiPolygon"):
        cos_r = {f: float(np.min(sol.verts[sol.faces[f]] @ sol.centers[f])) for f in range(len(sol.faces))}
        for pg in shapely.get_parts(geom):
            rings = [densify_lonlat(pg.exterior.coords)] + [densify_lonlat(r.coords) for r in pg.interiors]
            X3 = [to_xyz(*r.T) @ R.T for r in rings]
            for f in range(len(sol.faces)):
                near = float((X3[0] @ sol.centers[f]).max()) >= cos_r[f] - 0.05
                inside = False
                if not near:
                    c = to_lonlat(sol.centers[f] @ R)
                    inside = pg.contains(Point(float(c[0]), float(c[1])))
                    if not inside:
                        continue
                parts = []
                for X in X3:
                    C = clip_ring(sol, f, X)
                    if len(C) >= 3:
                        parts.append(net.to_net(f, face_xy(sol, f, C)))
                if not parts:
                    continue
                try:
                    shell = Polygon(parts[0]).buffer(0)
                    for hole in parts[1:]:
                        shell = shell.difference(Polygon(hole).buffer(0))
                except Exception:  # noqa: BLE001 - a degenerate piece is left out
                    continue
                if not shell.is_empty and shell.area > 1e-10:
                    out.append((f, shell))
        return out
    for g in shapely.get_parts(geom):
        out += project_geom(net, g) if g is not geom else []
    return out


def north_angle(net: Net, lon: float, lat: float) -> float:
    """The direction of north at (lon, lat) on the net, in degrees counter-clockwise from +x."""
    sol, R = net.solid, net.R
    a, b = to_xyz(lon, lat)[None] @ R.T, to_xyz(lon, gk.clamp_lat(lat + 0.25, 89.9))[None] @ R.T
    f = int(face_of(sol, a)[0])
    pa, pb = net.to_net(f, face_xy(sol, f, a))[0], net.to_net(f, face_xy(sol, f, b))[0]
    return math.degrees(math.atan2(pb[1] - pa[1], pb[0] - pa[0]))


def km_per_unit(net: Net, f: int) -> float:
    """Scale at the centre of face f: a net unit on the face plane is 6,371 km / d along the globe there."""
    return 6371.0088 / float(net.solid.dist[f])


# ---------------------------------------------------------------------------------------------------------------- folding
def fold_transforms(net: Net, t: float) -> dict:
    """face -> 3x4 affine (rotation | translation) at fold amount t (0 the flat net in the root's plane, 1 the solid), in the solid's frame."""
    sol = net.solid
    M = {}
    for f in net.order:
        p = net.parent[f]
        if p is None:
            M[f] = (np.eye(3), np.zeros(3))
            continue
        a, b = sol.adjacency[(f, p)]
        A, B = sol.verts[a], sol.verts[b]
        axis = B - A
        nf, np_ = sol.normals[f], sol.normals[p]
        phi = math.acos(max(-1.0, min(1.0, float(np.dot(nf, np_)))))
        Rp = rot_axis(axis, phi)
        if np.linalg.norm(Rp @ nf - np_) > 1e-6:
            phi = -phi
        Rl = rot_axis(axis, (1 - t) * phi)
        Rpar, tpar = M[p]
        # x -> Rpar (Rl (x - A) + A) + tpar
        M[f] = (Rpar @ Rl, Rpar @ (A - Rl @ A) + tpar)
    return M


def view_matrix(lon: float, lat: float, R: np.ndarray, tilt_deg: float = 0.0) -> np.ndarray:
    """A camera looking at (lon, lat) on the solid, north up, tilted back by tilt_deg. Rows: screen x, screen y (up), depth (towards)."""
    c = to_xyz(lon, lat) @ R.T
    nth = to_xyz(lon, gk.clamp_lat(lat + 1.0, 89.0)) @ R.T - c
    z = c / np.linalg.norm(c)
    y = nth - z * np.dot(nth, z)
    if np.linalg.norm(y) < 1e-9:
        y = np.cross(z, [1, 0, 0])
    y /= np.linalg.norm(y)
    x = np.cross(y, z)
    V = np.stack([x, y, z])
    if tilt_deg:
        V = rot_axis([1, 0, 0], math.radians(tilt_deg)) @ V
    return V


def solid_faces_3d(net: Net, t: float = 1.0) -> dict:
    """face -> (k, 3) vertices at fold amount t."""
    M = fold_transforms(net, t)
    sol = net.solid
    return {f: sol.verts[sol.faces[f]] @ M[f][0].T + M[f][1] for f in net.order}, M


def lift(net: Net, f: int, xy_net: np.ndarray, M: dict) -> np.ndarray:
    """Net coordinates on face f back to 3D on the face's plane, moved by the fold transform M."""
    sol = net.solid
    A, t = net.xf[f]
    loc = (np.asarray(xy_net) - t) @ np.linalg.inv(A).T
    u, v = sol.basis[f]
    q = sol.normals[f] * sol.dist[f] + loc[:, :1] * u + loc[:, 1:2] * v
    return q @ M[f][0].T + M[f][1]
