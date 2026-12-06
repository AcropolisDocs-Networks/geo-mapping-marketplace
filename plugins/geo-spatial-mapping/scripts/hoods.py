#!/usr/bin/env python3
"""hoods: neighbourhood names for city and local maps, from Overture's divisions theme (5.12.0, B5; decision DEC-5).

    hoods.py prepare --bbox=W,S,E,N [--refresh]      read the division points of a window (neighbourhood, macrohood) once and keep them
    hoods.py status  --bbox=W,S,E,N                  whether a kept file covers the window

The build never fetches: `ground_detail.py prepare --spec` runs this for a map at city or local scale, and draw_names reads what is kept
(names.neighbourhoods: auto, the default, draws them at 1:300,000 and larger; macrohoods first, neighbourhoods from 1:60,000). Overture's
divisions are ODbL (with OpenStreetMap's): the source line credits them, and a web page or data output carries the share-alike notice.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import gmap_common as gc  # noqa: E402

ENTRY = "ref.boundary.world.division.overture"
SUBTYPES = ("macrohood", "neighborhood", "microhood")
MAX_DEN = 300_000            # names.neighbourhoods auto: drawn at this scale and larger...
FINE_DEN = 60_000            # ...macrohoods only above this, neighbourhoods too below it
CAP_BYTES = 120_000_000


def _release() -> str:
    import map_plan as mp
    e = mp.library_entry(ENTRY)
    return str((e.get("delivery") or {}).get("release") or (e.get("vintage") or {}).get("current"))


def _dir() -> Path:
    return gc.data_dir("names")


def _key(window, release: str) -> str:
    return hashlib.sha256(json.dumps([release, [round(float(v), 4) for v in window]]).encode()).hexdigest()[:12]


def _dirs() -> list[Path]:
    """5.21.2 (run day 6, items 16 and 18): where kept names may be. `ground_detail.py prepare --spec` runs inside a tool call that names the
    MapSpec's folder, so it keeps them in <job>/data/names; the build looked only in .geo-mapping/cache/library/names, so the names it had
    just read were never drawn (MAP-B5 'no neighbourhood names are kept'). Both places, for every cache root."""
    out, seen = [], set()
    cands = [_dir()]
    for root in gc.cache_roots():
        cands += [root / "cache" / "library" / "names", root.parent / "data" / "names"]
    for c in cands:
        try:
            k = c.resolve()
        except OSError:
            continue
        if k not in seen and c.is_dir():
            seen.add(k)
            out.append(c)
    return out


def find(window) -> Path | None:
    """A kept file whose window covers this one, newest first."""
    best = None
    for side in sorted(p for d in _dirs() for p in d.glob("hoods-*.json")):
        try:
            rec = json.loads(side.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        w = rec.get("window") or [0, 0, 0, 0]
        if w[0] <= window[0] and w[1] <= window[1] and w[2] >= window[2] and w[3] >= window[3]:
            p = side.with_suffix(".parquet")
            if p.is_file() and (best is None or p.stat().st_mtime > best.stat().st_mtime):
                best = p
    return best


def prepare(window, *, refresh: bool = False, http=None) -> dict:
    """Read the division points in `window` (lon/lat), keep the neighbourhood levels with a name. -> {path, features, release, cached}."""
    import overture_io as ov
    window = [float(v) for v in window]
    have = None if refresh else find(window)
    if have is not None:
        return {"path": str(have), "cached": True, "features": int(json.loads(have.with_suffix(".json").read_text(encoding="utf-8"))["features"])}
    release = _release()
    g, cost = ov.read_window(release, "division", window, theme="divisions", http=http, cap_bytes=CAP_BYTES)
    if len(g) and "subtype" in g.columns:
        g = g[g["subtype"].isin(SUBTYPES) & g["name"].notna()]
    g = g[[c for c in ("name", "subtype", "population", "geometry") if c in g.columns]]
    d = _dir()
    d.mkdir(parents=True, exist_ok=True)
    p = d / f"hoods-{_key(window, release)}.parquet"
    g.to_parquet(p)
    rec = {"window": window, "release": release, "features": int(len(g)), "entry": ENTRY, "cost": {k: cost.get(k) for k in ("bytes", "requests")}}
    p.with_suffix(".json").write_text(json.dumps(rec, indent=1), encoding="utf-8")
    return {"path": str(p), "cached": False, **rec}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("cmd", choices=("prepare", "status"))
    ap.add_argument("--bbox", required=True)
    ap.add_argument("--refresh", action="store_true")
    a = ap.parse_args(argv)
    win = [float(v) for v in a.bbox.split(",")]
    if a.cmd == "status":
        p = find(win)
        print(json.dumps({"kept": str(p) if p else None}))
        return gc.EXIT_OK
    try:
        print(json.dumps(prepare(win, refresh=a.refresh), indent=1, default=str))
    except Exception as ex:  # noqa: BLE001 - said, with what to do
        print(f"hoods: the neighbourhood names could not be read ({type(ex).__name__}: {str(ex)[:200]})", file=sys.stderr)
        return gc.EXIT_SERVICE
    return gc.EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
