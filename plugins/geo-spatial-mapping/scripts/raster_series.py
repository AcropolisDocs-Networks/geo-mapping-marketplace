#!/usr/bin/env python3
"""raster_series: a time-lapse from a series of raster files, and the frame size that fits the map (5.22.0, run day 3, item 9).

Six years of Black Marble round the Suez Canal needed an atlas folder written by hand (atlas.json and one MapSpec per year) before
map_export --animate would draw them. Now:

    map_export.py --animate --spec map.yaml --frames 2019.tif 2020.tif ... --out OUT [--labels 2019,2020,...] [--layer lights] [--sizes auto]
    raster_series.py map.yaml --frames DIR_OR_FILES... --out OUT [...]

The MapSpec draws ONE of the files (its raster layer, `--layer` or the first raster layer read from a file); every frame is that map with the
layer's file swapped for the next one, in the order given (or by the year or date in the file names). Each frame's period label is the
date in its file name (2019, 2019-06, 2019-06-30), or --labels. A continuous raster is drawn on ONE stretch for every frame (the 2nd to 98th
percentile over all the files, unless the MapSpec gives vmin and vmax or classes), so a brighter year reads brighter. The atlas folder
(atlas.json, specs/) is written under OUT/.series/ and animate.py draws it, as it draws an atlas made with by: time.

The frame. `--sizes auto` takes the size whose map frame is nearest the map box's own shape (portrait for a tall box, square, or slide for a
wide one). A size whose frame is much wider or taller than the box (FIT_RATIO) shows a picture that covers only the box as a strip with bare
sides (a tall Suez window in a 16:9 slide): MAP-OUT-041 WARN says so and names the size that fits.

Findings
  MAP-OUT-041 WARN  the animation's frame is much wider or taller than the map's box, so a raster made for the box is a strip in it
"""
from __future__ import annotations

import argparse
import copy
import json
import math
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import gmap_common as gc  # noqa: E402
import geom as gk

DATE_RE = re.compile(r"(?<!\d)((?:19|20)\d{2})(?:[-_.]?(0[1-9]|1[0-2]))?(?:[-_.]?(0[1-9]|[12]\d|3[01]))?(?!\d)")
FIT_RATIO = 1.4              # a frame this many times wider (or taller) than the box leaves a box-sized picture a strip
RASTER_EXT = (".tif", ".tiff", ".vrt", ".nc", ".img")


class SeriesError(Exception):
    def __init__(self, msg: str, code: int = gc.EXIT_USAGE):
        super().__init__(msg)
        self.code = code


def finding(fid: str, sev: str, msg: str, detail=None) -> dict:
    return {"id": fid, "severity": sev, "message": msg, "detail": detail}


def files_of(items) -> list[Path]:
    """The raster files named: files, folders (every raster in them) and globs, each once."""
    out: list[Path] = []
    for x in items:
        p = Path(str(x))
        if p.is_dir():
            out += sorted(q for q in p.iterdir() if q.suffix.lower() in RASTER_EXT)
        elif p.is_file():
            out.append(p)
        elif any(ch in str(x) for ch in "*?["):
            out += sorted(q for q in p.parent.glob(p.name) if q.suffix.lower() in RASTER_EXT)
        else:
            raise SeriesError(f"{x} is not a raster file or a folder")
    seen, uniq = set(), []
    for q in out:
        k = str(q.resolve())
        if k not in seen:
            seen.add(k)
            uniq.append(q.resolve())
    if len(uniq) < 2:
        raise SeriesError("a time-lapse needs at least two raster files")
    return uniq


def label_of(path: Path) -> str | None:
    """The date in a file name: 2019, 2019-06 or 2019-06-30 (the last one in the name, so a product's version number is passed over)."""
    ms = list(DATE_RE.finditer(path.stem))
    if not ms:
        return None
    m = ms[-1]
    return "-".join(g for g in m.groups() if g)


def order_and_labels(files: list[Path], labels: list[str] | None) -> tuple[list[Path], list[str], str]:
    """The files in time order with their labels: --labels as given (the files' order kept), else the dates in the names (sorted by them),
    else the names in the order given."""
    if labels:
        if len(labels) != len(files):
            raise SeriesError(f"--labels has {len(labels)} labels for {len(files)} files")
        return files, [str(x) for x in labels], "given"
    found = [label_of(f) for f in files]
    if all(found):
        pairs = sorted(zip(found, files), key=lambda p: p[0])
        if len({p[0] for p in pairs}) != len(pairs):
            raise SeriesError("two files carry the same date in their names; give --labels")
        return [p[1] for p in pairs], [p[0] for p in pairs], "file names"
    return files, [f.stem for f in files], "file stems"


def raster_layer(spec: dict, layer: str | None) -> dict:
    lays = [ly for ly in spec.get("layers") or [] if isinstance(ly, dict)]
    if layer:
        ly = next((x for x in lays if x.get("id") == layer), None)
        if ly is None:
            raise SeriesError(f"the MapSpec has no layer '{layer}'")
        return ly
    for ly in lays:
        src = ly.get("source") or {}
        if str(ly.get("role")) == "raster" and (str(src.get("type")) == "file" or (ly.get("raster") or {}).get("path")):
            return ly
    raise SeriesError("the MapSpec has no raster layer read from a file (role: raster, source: {type: file, path: ...}); name one with --layer")


def shared_stretch(files: list[Path], band: int = 1) -> dict | None:
    """vmin and vmax for every frame: the lowest 2nd and the highest 98th percentile over the files."""
    import raster_io as rio
    lo, hi = [], []
    for f in files:
        try:
            st = rio.stats(str(f), band=band, percentiles=(2, 98))
        except Exception:  # noqa: BLE001 - a file that cannot be read is said when its frame is drawn
            continue
        pc = st.get("percentiles") or {}
        if pc.get("p2") is not None and pc.get("p98") is not None:
            lo.append(float(pc["p2"]))
            hi.append(float(pc["p98"]))
    if not lo or max(hi) <= min(lo):
        return None
    return {"vmin": min(lo), "vmax": max(hi)}


def _pictures(files: list[Path]) -> bool:
    """Every file of the series a colour picture (map_raster.is_colour_picture)."""
    import map_raster as mr
    import raster_io as rio
    try:
        return bool(files) and all(mr.is_colour_picture(rio.open_info(str(f))) for f in files)
    except Exception:  # noqa: BLE001 - a file that cannot be read is said when its frame is drawn
        return False


def _slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", str(s).lower()).strip("-") or "frame"


def build(spec_path, frames, out_dir, *, labels: list[str] | None = None, layer: str | None = None) -> dict:
    """The atlas folder for a series of raster files. -> {atlas_dir, periods, labels, notes}."""
    import yaml
    import atlas
    spec_path = Path(spec_path).resolve()
    base = gc.load_mapspec(spec_path)
    ly0 = raster_layer(base, layer)
    files, labs, how = order_and_labels(files_of(frames), labels)
    notes = [f"series: {len(files)} raster files, ordered and labelled by {how}"]
    r = dict(ly0.get("raster") or {})
    shared = None
    picture = bool(r.get("rgb")) or _pictures(files)
    if picture:
        # 5.24.4 (run 11, item 33.13): true-colour frames are pictures: drawn red, green and blue as they are, no stretch and no legend
        notes.append("series: colour pictures (red, green and blue bands): every frame drawn as it is, with no stretch and no legend")
    elif str(r.get("ramp") or "sequential") in ("sequential", "diverging") and r.get("vmin") is None and r.get("vmax") is None and not r.get("classes"):
        shared = shared_stretch(files, int(r.get("band") or 1))
        if shared:
            notes.append(f"series: one stretch for every frame, {shared['vmin']:.4g} to {shared['vmax']:.4g} (the 2nd to 98th percentile over all the files)")
    dest = Path(out_dir) / ".series" / f"{base.get('id', 'map')}-atlas"
    sd_ = dest / "specs"
    sd_.mkdir(parents=True, exist_ok=True)
    for old in sd_.glob("*.yaml"):
        old.unlink()
    longest = max(labs, key=len)
    periods = []
    width = max(2, len(str(len(files))))
    for k, (f, lab) in enumerate(zip(files, labs)):
        s = copy.deepcopy(base)
        atlas._abs_paths(s, spec_path.parent)
        ly = raster_layer(s, ly0.get("id"))
        ly["source"] = {"type": "file", "path": str(f)}
        rr = dict(ly.get("raster") or {})
        rr.pop("path", None)
        if shared:
            rr.update(shared)
        if picture and rr.get("rgb") is None:
            rr["rgb"] = True
        if rr or "raster" in ly:
            ly["raster"] = rr
        s["id"] = f"{base.get('id', 'map')}-{_slug(lab)}"
        title = dict((s.get("elements") or {}).get("title") or {})
        title["on"] = True
        title["frame_label"] = lab
        title["frame_label_reserve"] = longest
        s.setdefault("elements", {})["title"] = title
        name = f"{k:0{width}d}-{_slug(lab)}.yaml"
        (sd_ / name).write_text(yaml.safe_dump(s, sort_keys=False, allow_unicode=True), encoding="utf-8")
        periods.append({"period": k, "label": lab, "file": f.name, "spec": f"specs/{name}"})
    meta = {"by": "time", "series": "raster-files", "base_id": str(base.get("id") or "map"), "title": ((base.get("elements") or {}).get("title") or {}).get("text"),
            "layer": ly0.get("id"), "periods": periods, "stretch": shared}
    (dest / "atlas.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    return {"atlas_dir": str(dest), "periods": len(periods), "labels": labs, "notes": notes, "stretch": shared}


# ---------------------------------------------------------------------------------------------------------------- the frame
def box_aspect(spec: dict) -> float | None:
    """The map box's width over its height, in Web Mercator (as the frame draws a lon/lat box near enough): None without a bbox."""
    ext = spec.get("extent") or {}
    b = ext.get("bbox") if isinstance(ext, dict) else None
    reg = spec.get("region") or {}
    if not b and isinstance(reg, dict):
        b = reg.get("bbox")
    if not b or len(b) != 4:
        return None
    W, S, E, N = (float(v) for v in b)

    def my(lat):
        lat = gk.clamp_lat(lat, 85.0)
        return math.log(math.tan(math.pi / 4 + math.radians(lat) / 2))
    h = my(N) - my(S)
    return (math.radians(E - W)) / h if h > 0 else None


def frame_aspect(size: str) -> float:
    """The map frame's width over its height in a size's template."""
    import animate
    import layout as lo
    try:
        r = lo.rect_of(lo.load_template(animate.SIZES[size]["template"])["map"])
        return float(r.w) / float(r.h)
    except Exception:  # noqa: BLE001 - the picture's own shape
        w, h = animate.SIZES[size]["px"]
        return w / h


def best_size(spec: dict) -> str:
    """The size whose frame is nearest the box's shape (slide when the box is unknown)."""
    import animate
    a = box_aspect(spec)
    if a is None:
        return "slide"
    return min(animate.SIZES, key=lambda s: abs(math.log(frame_aspect(s) / a)))


def resolve_sizes(sizes: list[str], spec: dict) -> tuple[list[str], list[str]]:
    """`auto` in --sizes becomes the size that fits the map's box. -> (sizes, notes)."""
    out, notes = [], []
    for s in sizes:
        if s == "auto":
            b = best_size(spec)
            notes.append(f"--sizes auto: {b}, the frame nearest the map box's shape")
            s = b
        if s not in out:
            out.append(s)
    return out, notes


def fit_findings(spec: dict, sizes: list[str]) -> list[dict]:
    """MAP-OUT-041 for a size whose frame is FIT_RATIO times wider or taller than the map's box."""
    a = box_aspect(spec)
    if a is None:
        return []
    out = []
    for s in sizes:
        k = frame_aspect(s) / a
        if k >= FIT_RATIO or k <= 1 / FIT_RATIO:
            way = "wider" if k > 1 else "taller"
            b = best_size(spec)
            out.append(finding("MAP-OUT-041", "WARN", f"the {s} frame is {max(k, 1 / k):.1f} times {way} than the map's box, so a raster made for the "
                                                      f"box is a strip with bare sides in it; --sizes {b} (or auto) fits the box",
                               {"size": s, "frame_over_box": round(k, 2), "fits": b}))
    return out


def read_series(path, frames=None, labels=None, layer=None) -> tuple:
    """5.25.6: a series file beside the MapSpec: {frames: [files or a folder], labels: [..] or "a,b", layer: id}; paths relative to the
    file. What the command line gives wins. -> (frames, labels as one comma string or None, layer)."""
    import yaml
    p = Path(path)
    try:
        doc = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as ex:
        raise SeriesError(f"cannot read {p.name}: {ex}")
    if not isinstance(doc, dict):
        raise SeriesError(f"{p.name}: give frames: [files], and labels: and layer: if wanted")
    fr = frames or [str((p.parent / str(x)).resolve()) if not Path(str(x)).is_absolute() else str(x) for x in (doc.get("frames") or [])]
    lb = labels or doc.get("labels")
    if isinstance(lb, list):
        lb = ",".join(str(x) for x in lb)
    return fr, lb, layer or doc.get("layer")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("spec")
    ap.add_argument("--frames", nargs="+")
    ap.add_argument("--series", help="5.25.6: a series.yaml (frames: [files], labels: [..], layer: id), paths relative to it")
    ap.add_argument("--out", required=True)
    ap.add_argument("--labels")
    ap.add_argument("--layer")
    ap.add_argument("--sizes", default="auto")
    ap.add_argument("--formats", default="gif,mp4")
    ap.add_argument("--hold", type=float, help="seconds a frame is held (5.24.4, run 11 item 33.14: by default each frame holds so the run is about 30 s)")
    ap.add_argument("--last-hold", type=float, default=3.0)
    ap.add_argument("--fade", type=float, default=0.0)
    ap.add_argument("--brand")
    ap.add_argument("--jobs", default="auto")
    ap.add_argument("--fresh", action="store_true")
    ap.add_argument("--plan", action="store_true", help="write the atlas folder only; draw nothing")
    import made
    made.add_digest_flag(ap)
    a = ap.parse_args(argv)
    if a.series:
        try:
            a.frames, a.labels, a.layer = read_series(a.series, a.frames, a.labels, a.layer)
        except SeriesError as ex:
            print(f"raster_series: {ex}", file=sys.stderr)
            return ex.code
    if not a.frames:
        print("raster_series: give --frames FILE ... or --series series.yaml", file=sys.stderr)
        return gc.EXIT_USAGE
    try:
        s = build(a.spec, a.frames, a.out, labels=[x.strip() for x in a.labels.split(",")] if a.labels else None, layer=a.layer)
    except SeriesError as ex:
        print(f"raster_series: {ex}", file=sys.stderr)
        return ex.code
    if a.plan:
        print(json.dumps(s, indent=2))
        return gc.EXIT_OK
    import animate as an
    try:
        # 5.24.0 (spec one-contract W2, W4): the MapSpec the series was made from is the time-lapse's own, so its job's rules hold for
        # every frame and the video is recorded against that job (animate.animate, spec_path)
        r = an.animate(s["atlas_dir"], a.out, sizes=[x.strip() for x in a.sizes.split(",") if x.strip()],
                       formats=[x.strip() for x in a.formats.split(",") if x.strip()], hold=a.hold, last_hold=a.last_hold, brand=a.brand,
                       jobs=a.jobs, fresh=a.fresh, fade=a.fade, progress=lambda m: print(m, file=sys.stderr, flush=True), spec_path=a.spec)
    except an.AnimateError as ex:
        print(f"raster_series: {ex}", file=sys.stderr)
        return gc.EXIT_USAGE
    r["notes"] = s["notes"] + list(r.get("notes") or [])
    r["series"] = {k: v for k, v in s.items() if k != "notes"}
    made.say(r, r.get("_record"), digest=a.digest)
    return gc.EXIT_LINT if r.get("blocked") else gc.EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
