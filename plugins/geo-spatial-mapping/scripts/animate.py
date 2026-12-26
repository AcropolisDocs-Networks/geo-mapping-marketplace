#!/usr/bin/env python3
"""animate: an animated GIF and an MP4 from the pages of an atlas-by-time run (gap P2-2, M15).

    animate.py ATLAS_DIR --out DIR [--sizes square,slide] [--formats gif,mp4] [--hold 1.0] [--last-hold 3.0]
    map_export.py --animate ATLAS_DIR --out DIR [...]          (the same, from the export command)

ATLAS_DIR is a deliverable folder of the map-atlas-run pipeline made with `by: time` (it holds `atlas.json` and `specs/`, one MapSpec per period
in time order). Every period is drawn again at each size as its own map, never scaled from the print page:

    square   the square-social template at 108 dpi: 1080 x 1080 px (LinkedIn, Instagram)
    portrait the portrait-social template at 135 dpi: 1080 x 1350 px (4:5, for a tall subject; 1.2.0, asked for only)
    slide    the 16x9-slide template at 144 dpi: 1920 x 1080 px (a deck, a screen)

Each frame holds `hold` seconds, the last `last_hold` seconds; a thin progress bar in two brand neutrals runs along the inside of the map
frame's bottom edge (the period's share of the run; 5.7.0: inside the map's border, never under the credits). The GIF is written with Pillow (an adaptive 256-colour palette per frame). The MP4 needs ffmpeg, a SOFT dependency
found through imageio-ffmpeg (pip install imageio-ffmpeg) or on the PATH: H.264, `-preset veryfast`, yuv420p, even dimensions, 25 fps,
+faststart. Without ffmpeg the GIF is still written and the report says how to get the MP4. Nothing reaches the network.

5.8.0: `--timeline T.yaml` with a `chart:` draws the timeline's chart on every period's frame, inside the map frame and clear of the
legend, locator, title and logo (the plugin's own chart panel, heat_anim.paint_chart). Its rows follow the periods: by label when the atlas
names its periods, else in order. A chart with `source: table.csv, label: year, bar: col, baseline: first, reveal: true` shows each period's
change from the first, bar by bar. Only the chart is drawn on an atlas animation; a timeline's story lines and counters are noted as left out.

The hidden accreditation goes into the GIF comment and the MP4 metadata (comment, copyright), never into a frame. output_lint.check_gif and
check_mp4 read both files back (MAP-OUT-013): frame count, size, timing, codec and pixel format.
"""
from __future__ import annotations

import argparse
import io
import json
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from functools import partial
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "lints"))
import gmap_common as gc  # noqa: E402
import video_text  # noqa: E402

SIZES = {"square": {"template": "square-social", "px": (1080, 1080), "dpi": 108.0},
         "portrait": {"template": "portrait-social", "px": (1080, 1350), "dpi": 135.0},      # 1.2.0: 4:5 for tall subjects
         "slide": {"template": "16x9-slide", "px": (1920, 1080), "dpi": 144.0}}
FPS = 25
BAR_PX = {"square": 6, "portrait": 6, "slide": 6}
SECONDS_PER_RENDER = 6


class AnimateError(RuntimeError):
    pass


TIMELAPSE_TARGET_S = 30.0   # 5.24.2 (run 11, item 33.14): a time-lapse with no --hold runs about this long

def ffmpeg_exe() -> str | None:
    """imageio-ffmpeg's bundled binary first, then a system ffmpeg; None when neither is there."""
    try:
        import imageio_ffmpeg
        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if exe and Path(exe).is_file():
            return exe
    except Exception:  # noqa: BLE001 - not installed, or its binary is missing
        pass
    return shutil.which("ffmpeg")


FFMPEG_MISSING = "the MP4 needs ffmpeg: pip install imageio-ffmpeg (or install ffmpeg on the PATH); the GIF was written without it"


def cost(n_periods: int, sizes: list[str], formats: list[str]) -> dict:
    """What an animation costs: one render per period and size (the frames), the files it writes and about how long it takes."""
    frames = n_periods * len(sizes)
    return {"frames": frames, "renders": frames, "files_written": len(sizes) * len(formats), "est_seconds": frames * SECONDS_PER_RENDER + 10 * len(sizes),
            "note": f"animation: {frames} frame render(s) ({n_periods} period(s) x {len(sizes)} size(s): {', '.join(sizes)}), "
                    f"{', '.join(f.upper() for f in formats)}" + ("" if "mp4" not in formats or ffmpeg_exe() else "; ffmpeg is missing, so no MP4")}


def check_sizes(sizes: list[str]) -> list[str]:
    bad = [s for s in sizes if s not in SIZES]
    if bad:
        raise AnimateError(f"unknown animation size(s) {', '.join(bad)}; use square (1080 x 1080), portrait (1080 x 1350), slide (1920 x 1080) or auto")
    return sizes


def fit_frame(png: bytes, w: int, h: int, ground: tuple[int, int, int]):
    """The rendered page at exactly w x h pixels (a page rasterised at a fractional size can come out a pixel short): pad or crop, never scale."""
    from PIL import Image
    im = Image.open(io.BytesIO(png)).convert("RGB")
    if im.size == (w, h):
        return im
    out = Image.new("RGB", (w, h), ground)
    out.paste(im.crop((0, 0, min(w, im.width), min(h, im.height))), (0, 0))
    return out


def _rgb(hexs: str) -> tuple[int, int, int]:
    h = hexs.lstrip("#")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def progress_bar(im, i: int, n: int, tokens: dict, px: int, fill: bool = True, rect=None):
    """A thin bar: the track in the neutral ramp's second step, the filled share (period i of n) in its last. `fill=False` draws the track
    only (the MP4's fill is drawn by ffmpeg and moves smoothly through each hold, 1.0.0). 5.7.0 (a map is everything inside its border): with
    `rect` (the map frame in pixels, x0 y0 x1 y1) the bar runs along the inside of the frame's bottom edge, never under the credits; without
    it, along the picture's bottom edge (a bare frame)."""
    w, h = im.size
    x0, x1, y1 = (0, w, h) if rect is None else (round(rect[0]), round(rect[2]), round(rect[3]))
    d = video_text.pen(im)
    ramp = tokens["neutral_ramp"]
    d.rectangle([x0, y1 - px, x1, y1], fill=_rgb(ramp[1]))
    if fill:
        d.rectangle([x0, y1 - px, x0 + round((x1 - x0) * (i + 1) / n), y1], fill=_rgb(ramp[-1]))
    return im


def smooth_bar_filter(w: int, h: int, px: int, n: int, hold: float, last_hold: float, ink: str, rect=None) -> str:
    """1.0.0 (TODO M15): the ffmpeg filter graph that slides the bar's fill in through each hold: period k of n fills from k/n to (k+1)/n
    over its own hold (the last over last_hold), so the bar reaches the end as the video does."""
    t1 = hold * (n - 1)
    frac = f"if(lt(t\\,{t1:g})\\,t/{hold * n:g}\\,({n - 1}+(t-{t1:g})/{last_hold:g})/{n})"
    x0, x1, y1 = (0, w, h) if rect is None else (round(rect[0]), round(rect[2]), round(rect[3]))
    bw = x1 - x0                                     # 5.7.0: the bar's own strip inside the map frame; the fill slides in within it
    ink_ = ink.lstrip("#")
    return (f"[0:v]fps={FPS},split[pic][cut];[cut]crop={bw}:{px}:{x0}:{y1 - px}[band];color=c=0x{ink_}:s={bw}x{px}:r={FPS}[bar];"
            f"[band][bar]overlay=x='-{bw}+{bw}*min(1\\,{frac})':y=0:eval=frame:shortest=1[filled];"
            f"[pic][filled]overlay=x={x0}:y={y1 - px}:shortest=1,format=yuv420p")


def render_frames(specs: list[Path], size: str, work: Path, *, brand: str | None = None, collect: dict | None = None,
                  frame_out: dict | None = None) -> tuple[list, dict, list[dict]]:
    """Each period's MapSpec drawn at one animation size. -> (frames as RGB images, the plan's tokens, findings). `collect` (1.3.0) gathers each
    frame's provenance records and the text it shows, for the video's terms register. 1.11.0: the frames share one ground and one read of
    every library layer (map_plan.frame_session), since only the data changes from period to period."""
    import map_plan as mp
    with mp.frame_session() as sess:
        sess["frames"] = True                      # 5.8.0: a frame's PNG is read back into the video, not kept: no slow optimize pass
        return _render_frames(specs, size, work, brand, collect, frame_out)


def _frame_spec(sp: Path, size: str, brand: str | None) -> dict:
    """A period's MapSpec as the frame draws it: the size's template and dpi; the brand the run names, if any, over the spec's own."""
    cfg = SIZES[size]
    spec = gc.load_mapspec(sp)
    spec["template"] = cfg["template"]
    spec["export"] = {**(spec.get("export") or {}), "dpi": cfg["dpi"]}
    if brand:
        spec.pop("brand", None)
    _inside_composite(spec, cfg["template"])
    return spec


def _inside_composite(spec: dict, template: str) -> None:
    """5.20.0 (run day 1, item 1): a page that reads a prepared tile composite (`basemap.prepared_as`, the job's own Esri composite) is framed
    inside it at the frame's own shape. The page's window is the draft's; a square or slide frame fitted round it reached past the composite,
    and the frame was drawn on the background there (or dropped to the bundled basemap). The frame shows the composite's centre at its shape."""
    bm = spec.get("basemap") if isinstance(spec.get("basemap"), dict) else {}
    if not bm.get("prepared_as"):
        return
    import basemap_render as br
    import layout as lo
    rec = br.load_prepared(str(bm["prepared_as"]))
    if not rec or "error" in rec or not rec.get("bbox_3857"):
        return
    try:
        r = lo.rect_of(lo.load_template(template)["map"])
        asp = float(r.w) / float(r.h)
    except Exception:  # noqa: BLE001 - the page's own extent stays
        return
    x0, y0, x1, y1 = [float(v) for v in rec["bbox_3857"]]
    if (spec.get("crs") or {}).get("display") not in (None, "auto", "EPSG:3857"):
        return                                           # a composite warped to a projection of its own: the page's extent stays
    cb = rec.get("bbox_wgs84")
    if cb:                                               # the window the composite was made for (its tile grid reaches past it)
        mx0, my0 = br.lonlat_to_merc(float(cb[0]), float(cb[1]))
        mx1, my1 = br.lonlat_to_merc(float(cb[2]), float(cb[3]))
        x0, y0, x1, y1 = max(x0, mx0), max(y0, my0), min(x1, mx1), min(y1, my1)
    w, h = x1 - x0, y1 - y0
    if w <= 0 or h <= 0:
        return
    if w / h > asp:
        w = h * asp
    else:
        h = w / asp
    w, h = w * 0.98, h * 0.98                            # a hair inside, so the window the build fits to the frame stays on the composite
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    lo0, la0 = br.merc_to_lonlat(cx - w / 2, cy - h / 2)
    lo1, la1 = br.merc_to_lonlat(cx + w / 2, cy + h / 2)
    spec["extent"] = {"mode": "bbox", "bbox": [lo0, la0, lo1, la1], "padding_pct": 0}


def _prepare_ground(spec: Path) -> None:
    """5.25.16 (run 23, item 68): on the road, the detailed ground of the video's own frame, once. The frame of a slide is wider than the
    atlas's page, so the ground read for the pages did not cover it and Oslo's fjord was drawn as three straight strokes."""
    import os
    import subprocess
    if os.environ.get("GMAP_ROAD") != "1" or os.environ.get("GMAP_OFFLINE") == "1":
        return
    env = {**os.environ, "GEO_MAPPING_CALL_BUDGET_S": os.environ.get("GEO_MAPPING_CALL_BUDGET_S") or "150"}
    subprocess.run([sys.executable, str(HERE / "ground_detail.py"), "prepare", "--spec", str(spec)], capture_output=True, text=True,
                   cwd=str(spec.parent), env=env)          # a ground that cannot be read is the build's own finding (MAP-GND-002)


def _render_one(k: int, sp: Path, size: str, work: Path, brand: str | None) -> tuple[object, dict]:
    """One frame: build the period's map at the size into `work`. -> (the frame as an RGB image, what the video needs from its build)."""
    import build_map as bm
    import map_plan as mp
    import yaml
    cfg = SIZES[size]
    spec = _frame_spec(sp, size, brand)
    work.mkdir(parents=True, exist_ok=True)
    tmp = work / f"{size}-{k:03d}.yaml"
    tmp.write_text(yaml.safe_dump(spec, sort_keys=False, allow_unicode=True), encoding="utf-8")
    if k == 0:
        _prepare_ground(tmp)
    try:
        res = bm.build(str(tmp), str(work / f"{size}-{k:03d}"), ["png"], brand=brand or spec.get("brand"), keep=True)
    except mp.PlanError as ex:
        raise AnimateError(f"frame {k + 1} ({sp.name}) cannot be built: {str(ex).splitlines()[0]}") from None
    obj = res.pop("_objects")
    tokens = obj["plan"].tokens
    info = {"tokens": tokens, "findings": [{**f, "message": f"[frame {k + 1} {size}] {f['message']}"} for f in res["findings"]
                                           if f["severity"] in ("BLOCK", "WARN")]}
    win = (res.get("report") or {}).get("map_window") or {}
    if win.get("rect_mm"):
        ppm = float(cfg["dpi"]) / 25.4                 # 5.7.0: the map frame in the frame's pixels, for the progress bar inside it
        info["frame_out"] = {"rect_px": [v * ppm for v in win["rect_mm"]], "report": res.get("report") or {}, "ppm": ppm}
    import terms_register as tr
    info["records"] = obj.get("records") or []
    info["shown"] = tr.svg_shown(obj["rendered"].svg)
    # 5.24.0 (spec one-contract W5): what the video's record keeps of each frame's build: the ledger of the checks that ran, the brand
    # and the style pack (the overlay's words are set in the pack's faces)
    info["checks"], info["display"] = res.get("checks") or {}, res.get("display") or {}
    info["brand"] = obj["plan"].brand
    st_ = getattr(obj["plan"], "style", None)
    info["style"] = getattr(st_, "id", None)
    png = Path(next(f for f in res["files"] if f.endswith(".png"))).read_bytes()
    return fit_frame(png, *cfg["px"], _rgb(tokens["background"])), info


def _render_frames(specs: list[Path], size: str, work: Path, brand: str | None, collect: dict | None,
                   frame_out: dict | None = None) -> tuple[list, dict, list[dict]]:
    frames, findings, tokens = [], [], None
    for k, sp in enumerate(specs):
        im, info = _render_one(k, sp, size, work, brand)
        tokens = info["tokens"]
        if frame_out is not None and info.get("frame_out") and "rect_px" not in frame_out:
            frame_out.update(info["frame_out"])            # 5.8.0: the elements' boxes, which a timeline chart keeps clear of
        if collect is not None:
            collect.setdefault("records", []).extend(info["records"])
            collect.setdefault("shown", []).append(info["shown"])
        findings += info["findings"]
        frames.append(im)
    return frames, tokens, findings


# ---------------------------------------------------------------------------------------------------------------- kept frames (5.9.0)
FRAMES_DIR = ".frames"
_CODE_ID: str | None = None


def code_id() -> str:
    """What drew a frame: the plugin's version and a digest of its scripts and lints, so a frame drawn by another plugin is drawn again."""
    global _CODE_ID
    if _CODE_ID is None:
        import hashlib
        h = hashlib.blake2b(digest_size=12)
        root = HERE.parent
        for d in (HERE, root / "lints"):
            for f in sorted(d.glob("*.py")):
                h.update(f.name.encode())
                h.update(f.read_bytes())
        for f in (root / "VERSION", root / "BUILD-MANIFEST.json", root.parent / "VERSION"):
            if f.is_file():
                h.update(f.read_bytes())
        _CODE_ID = h.hexdigest()
    return _CODE_ID


def _files_named(obj, bases: list[Path], out: dict) -> dict:
    """Every file a MapSpec names (absolute, or beside the spec or the working folder), with its size and time: a frame whose data file
    changed is drawn again even when the spec's text did not."""
    if isinstance(obj, dict):
        for v in obj.values():
            _files_named(v, bases, out)
    elif isinstance(obj, list):
        for v in obj:
            _files_named(v, bases, out)
    elif isinstance(obj, str) and 0 < len(obj) < 400 and ("/" in obj or "\\" in obj or "." in obj) and "\n" not in obj:
        p = Path(obj)
        for c in ([p] if p.is_absolute() else [b / p for b in bases]):
            try:
                if c.is_file():
                    st = c.stat()
                    out[str(c.resolve())] = [st.st_size, st.st_mtime_ns]
                    break
            except OSError:
                continue
    return out


def frame_key(sp: Path, size: str, brand: str | None) -> str:
    """The key a kept frame is filed under: the frame's MapSpec as drawn, the size, the brand, the files it names and the plugin."""
    import hashlib
    spec = _frame_spec(sp, size, brand)
    files = _files_named(spec, [sp.parent, Path.cwd()], {})
    # 5.24.0 (audit RM-06): the standing rules' mode is part of what a frame is drawn from: a frame kept from a run that only reported
    # the deviations is not the frame a job's build draws (a default put back), so it is drawn again
    import policy
    blob = json.dumps({"spec": spec, "size": size, "brand": brand, "files": files, "code": code_id(), "rules": policy.mode()}, sort_keys=True, default=str)
    return hashlib.blake2b(blob.encode("utf-8"), digest_size=16).hexdigest()


def _kept(fdir: Path, k: int, key: str):
    """(image, info) of frame k when it is kept under the same key, else None."""
    side, png = fdir / f"{k:03d}.json", fdir / f"{k:03d}.png"
    try:
        info = json.loads(side.read_text(encoding="utf-8"))
        if info.get("key") != key or not png.is_file():
            return None
        from PIL import Image
        with Image.open(png) as im:
            return im.convert("RGB"), info
    except (OSError, ValueError):
        return None


def _keep(fdir: Path, k: int, key: str, im, info: dict, attention=None) -> dict:
    """File frame k: the picture first, then its sidecar (written last, so a frame cut off half way is drawn again)."""
    fdir.mkdir(parents=True, exist_ok=True)
    tmp = fdir / f"{k:03d}.png.part"
    im.save(tmp, format="PNG", compress_level=1)
    tmp.replace(fdir / f"{k:03d}.png")
    text = json.dumps({**info, "key": key, "frame": k, "attention": attention}, default=str)
    side = fdir / f"{k:03d}.json"
    side.with_suffix(".part").write_text(text, encoding="utf-8")
    side.with_suffix(".part").replace(side)
    return json.loads(text)                          # what a later run reads back, so a drawn frame and a kept one give the same report


def _frames_job(job: dict) -> list[int]:
    """A worker's share of the frames (5.9.0, --jobs): one frame session for its frames, seeded with the first frame's attention decision so
    every frame is drawn as a single run would draw it. Each frame is filed as soon as it is drawn."""
    import map_plan as mp
    done = []
    fdir = Path(job["fdir"])
    with mp.frame_session() as sess:
        sess["frames"] = True
        if job.get("attention") is not None:
            sess["attention"] = job["attention"]
        with tempfile.TemporaryDirectory() as td:
            for k in job["frames"]:
                im, info = _render_one(k, Path(job["specs"][k]), job["size"], Path(td), job["brand"])
                _keep(fdir, k, job["keys"][k], im, info, job.get("attention"))
                done.append(k)
    return done


def auto_jobs(n: int) -> int:
    """Worker processes for n frames to draw: one per core but one, at most four (each holds a map build), one for fewer than four frames."""
    import os
    return 1 if n < 4 else max(1, min(4, (os.cpu_count() or 2) - 1, n // 2))


def kept_frames(specs: list[Path], size: str, fdir: Path, *, brand: str | None = None, jobs=1, fresh: bool = False,
                progress=None) -> tuple[list, list[dict], dict]:
    """5.9.0: every period's frame at one size, kept in `fdir` (NNN.png and its NNN.json). A frame kept under the same key (its MapSpec as
    drawn, the size, the brand, the files it names, the plugin) is read back, not drawn; an animation cut off part way picks up where it
    stopped. `jobs` > 1 (or "auto") draws the frames left after the first in worker processes. -> (frames, infos, counts)."""
    import map_plan as mp
    fdir.mkdir(parents=True, exist_ok=True)
    keys = [frame_key(sp, size, brand) for sp in specs]
    have: dict[int, tuple] = {}
    if not fresh:
        for k, key in enumerate(keys):
            got = _kept(fdir, k, key)
            if got:
                have[k] = got
    todo = [k for k in range(len(specs)) if k not in have]
    n_jobs = auto_jobs(len(todo)) if jobs in ("auto", None, 0) else max(1, int(jobs))
    counts = {"folder": str(fdir), "reused": len(have), "drawn": len(todo), "jobs": 1}
    say = progress or (lambda _m: None)
    attention = (have[0][1].get("attention") if 0 in have else None)
    with mp.frame_session() as sess:
        sess["frames"] = True
        if attention is not None:
            sess["attention"] = attention
        with tempfile.TemporaryDirectory() as td:
            if todo and (0 not in have or n_jobs == 1):
                serial = todo if n_jobs == 1 else todo[:1]       # the first frame decides the attention boost for every frame
                for k in serial:
                    im, info = _render_one(k, specs[k], size, Path(td), brand)
                    attention = sess.get("attention") if k == 0 or attention is None else attention
                    have[k] = (im, _keep(fdir, k, keys[k], im, info, attention))
                    say(f"{size}: frame {k + 1} of {len(specs)} drawn")
                todo = [k for k in todo if k not in have]
    if todo:
        n_jobs = min(n_jobs, len(todo))
        counts["jobs"] = n_jobs
        import multiprocessing as mpr
        from concurrent.futures import ProcessPoolExecutor, as_completed
        base = {"specs": [str(s) for s in specs], "size": size, "brand": brand, "keys": keys, "fdir": str(fdir), "attention": attention}
        broke = None
        try:
            with ProcessPoolExecutor(max_workers=n_jobs, mp_context=mpr.get_context("spawn")) as ex:
                futs = [ex.submit(_frames_job, {**base, "frames": todo[i::n_jobs]}) for i in range(n_jobs)]
                for fu in as_completed(futs):
                    fu.result()
                    say(f"{size}: a worker finished")
        except AnimateError:
            raise
        except Exception as e:  # noqa: BLE001 - workers that could not start or went down: what they filed stays, the rest is drawn here
            broke = f"{type(e).__name__}: {str(e).splitlines()[0] if str(e) else ''}"
        left = []
        for k in todo:
            got = _kept(fdir, k, keys[k])
            if got:
                have[k] = got
            else:
                left.append(k)
        if left:
            counts["note"] = (f"the frame workers stopped ({broke or 'a frame was not filed'}); {len(left)} frame(s) were drawn in this process")
            say(f"{size}: {counts['note']}")
            with mp.frame_session() as sess:
                sess["frames"] = True
                if attention is not None:
                    sess["attention"] = attention
                with tempfile.TemporaryDirectory() as td:
                    for k in left:
                        im, info = _render_one(k, specs[k], size, Path(td), brand)
                        have[k] = (im, _keep(fdir, k, keys[k], im, info, attention))
    frames = [have[k][0] for k in range(len(specs))]
    infos = [have[k][1] for k in range(len(specs))]
    for f in fdir.glob("*.png"):                       # frames past the end of a shorter run are not kept
        if f.stem.isdigit() and int(f.stem) >= len(specs):
            f.unlink(missing_ok=True)
            (fdir / f"{f.stem}.json").unlink(missing_ok=True)
    return frames, infos, counts


class Barred(Sequence):
    """The frames with their progress bar, each drawn on its copy when it is read. 291 frames of 1920 x 1080 were held three
    times over (as drawn, with the bar, with its track), 7.7 GB for a change of shape of 32 seconds."""

    def __init__(self, frames, draw, at=None):
        self.frames, self.draw, self.at = frames, draw, range(len(frames)) if at is None else at

    def __len__(self) -> int:
        return len(self.at)

    def __getitem__(self, k):
        return Barred(self.frames, self.draw, self.at[k]) if isinstance(k, slice) else self.draw(self.frames[self.at[k]].copy(), self.at[k])


GIF_FADE_STEP_S = 0.1          # 5.10.0: a cross-fade in a GIF is a few blended frames, a tenth of a second each


def gif_sequence(frames, hold: float, last_hold: float, fade: float = 0.0) -> tuple[list, list[int]]:
    """The GIF's pictures and their times (ms). 5.10.0: with `fade`, each period holds hold - fade and then dissolves into the next over fade
    seconds in steps of GIF_FADE_STEP_S, so every period still takes `hold` and the run its length."""
    from PIL import Image
    if fade <= 0 or len(frames) < 2:
        return frames, [round(hold * 1000)] * (len(frames) - 1) + [round(last_hold * 1000)]
    steps = max(1, round(fade / GIF_FADE_STEP_S))
    pics, durs = [], []
    for k, f in enumerate(frames[:-1]):
        pics.append(f)
        durs.append(round((hold - fade) * 1000))
        for j in range(1, steps + 1):
            pics.append(Image.blend(f, frames[k + 1], j / (steps + 1)))
            durs.append(round(fade * 1000 / steps))
    pics.append(frames[-1])
    durs.append(round(last_hold * 1000))
    return pics, durs


def write_gif(frames, path: Path, hold: float, last_hold: float, comment: str = "", fade: float = 0.0) -> dict:
    from PIL import Image
    frames, dur = gif_sequence(frames, hold, last_hold, fade)
    pal = [f.quantize(colors=256, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE) for f in frames]
    pal[0].save(path, save_all=True, append_images=pal[1:], duration=dur, loop=0, optimize=False, disposal=1, comment=comment.encode("utf-8"))
    return {"path": str(path), "frames": len(pal), "durations_ms": dur, "bytes": path.stat().st_size}


def xfade_graph(n: int, hold: float, fade: float, tail: str) -> str:
    """5.10.0: the ffmpeg graph that dissolves period k into k + 1 over `fade` seconds, ending where period k + 1 begins its hold; input k
    is looped for hold + fade (the last for its own hold), so the run keeps its length. `tail` follows the chain (the progress bar, the format)."""
    parts = [f"[{k}:v]fps={FPS},format=yuv420p,setsar=1[i{k}]" for k in range(n)]
    cur = "i0"
    for k in range(1, n):
        nxt = f"x{k}"
        parts.append(f"[{cur}][i{k}]xfade=transition=fade:duration={fade:g}:offset={k * hold:g}[{nxt}]")
        cur = nxt
    return ";".join(parts) + f";[{cur}]{tail}"


def write_holds(video: Path, labels: list[str], holds: list[float], fade: float = 0.0) -> Path:
    """5.11.0 (F5): <video>.holds.json beside the MP4: when each view or period is on screen and when the picture is moving, so
    the evaluator reads the middle of each hold (not a frame mid-dissolve) and knows which view a frame shows."""
    rows, t = [], 0.0
    for i, (lab, h) in enumerate(zip(labels, holds)):
        moving = fade if (fade > 0 and i < len(holds) - 1) else 0.0
        rows.append({"label": str(lab), "start": round(t, 3), "end": round(t + h - moving, 3)})
        if moving:
            rows.append({"label": f"{lab} to {labels[i + 1]}", "start": round(t + h - moving, 3), "end": round(t + h, 3), "transition": True})
        t += h
    p = Path(str(video) + ".holds.json")
    p.write_text(json.dumps({"video": Path(video).name, "seconds": round(t, 3), "holds": rows}, indent=1), encoding="utf-8")
    return p


def write_mp4(frames, path: Path, hold: float, last_hold: float, meta: dict, bar: dict | None = None, fade: float = 0.0) -> dict:
    exe = ffmpeg_exe()
    if not exe:
        raise AnimateError(FFMPEG_MISSING)
    w, h = frames[0].size
    if w % 2 or h % 2:
        raise AnimateError(f"H.264 with yuv420p needs even dimensions; the frames are {w} x {h}")
    if fade > 0 and len(frames) > 1:
        return _write_mp4_fade(exe, frames, path, hold, last_hold, meta, bar, fade)
    with tempfile.TemporaryDirectory() as td:
        lst = ["ffconcat version 1.0"]
        for k, f in enumerate(frames):
            p = Path(td) / f"f{k:04d}.png"
            f.save(p)
            lst += [f"file '{p.name}'", f"duration {last_hold if k == len(frames) - 1 else hold:g}"]
        lst.append(f"file 'f{len(frames) - 1:04d}.png'")                 # the concat demuxer drops the last duration without a closing entry
        (Path(td) / "frames.txt").write_text("\n".join(lst) + "\n", encoding="utf-8")
        total = hold * (len(frames) - 1) + last_hold
        # -t: the closing entry's length differs by ffmpeg version (6.1 gives it none, 9.0 the last hold again: 8 s for 5), so the
        # output is cut at the holds' sum; the closing entry keeps older versions from dropping the last hold
        vf = (["-filter_complex", smooth_bar_filter(w, h, bar["px"], len(frames), hold, last_hold, bar["ink"], rect=bar.get("rect"))] if bar
              else ["-vf", f"fps={FPS},format=yuv420p"])
        cmd = [exe, "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(Path(td) / "frames.txt"), *vf,
               "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p", "-movflags", "+faststart", "-t", f"{total:.3f}"]
        for k, v in meta.items():
            cmd += ["-metadata", f"{k}={v}"]
        cmd.append(str(path))
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
        if r.returncode != 0 or not path.is_file():
            raise AnimateError(f"ffmpeg failed: {r.stderr.strip()[:300]}")
    return {"path": str(path), "frames_in": len(frames), "fps": FPS, "seconds": hold * (len(frames) - 1) + last_hold, "bytes": path.stat().st_size}


_GRAPH_ARG: dict[str, str] = {}


def _graph_file_args(exe, gp: Path) -> list[str]:
    """The option that reads a filter graph from a file: -/filter_complex FILE on ffmpeg 7 and later, -filter_complex_script FILE before."""
    key = str(exe)
    if key not in _GRAPH_ARG:
        try:
            out = subprocess.run([exe, "-hide_banner", "-version"], capture_output=True, text=True, timeout=30).stdout
        except (OSError, subprocess.SubprocessError):
            out = ""
        m = re.search(r"ffmpeg version n?(\d+)", out or "")
        _GRAPH_ARG[key] = "-/filter_complex" if (m and int(m.group(1)) >= 7) else "-filter_complex_script"
    return [_GRAPH_ARG[key], str(gp)]


def _write_mp4_fade(exe, frames, path: Path, hold: float, last_hold: float, meta: dict, bar: dict | None, fade: float) -> dict:
    w, h = frames[0].size
    total = hold * (len(frames) - 1) + last_hold
    with tempfile.TemporaryDirectory() as td:
        ins = []
        for k, f in enumerate(frames):
            p = Path(td) / f"f{k:04d}.png"
            f.save(p, compress_level=1)
            ins += ["-loop", "1", "-t", f"{(hold + fade) if k < len(frames) - 1 else last_hold:.3f}", "-i", str(p)]
        if bar:
            sb = smooth_bar_filter(w, h, bar["px"], len(frames), hold, last_hold, bar["ink"], rect=bar.get("rect"))
            tail = "null[faded];" + sb.replace("[0:v]", "[faded]", 1)
        else:
            tail = f"fps={FPS},format=yuv420p"
        graph = xfade_graph(len(frames), hold, fade, tail)
        gp = Path(td) / "graph.txt"
        gp.write_text(graph, encoding="utf-8")
        # 5.23.2 (run day 9, item 26): ffmpeg 7 removed -filter_complex_script ("Unrecognized option"); it reads the graph file with -/filter_complex
        cmd = [exe, "-y", "-loglevel", "error", *ins, *_graph_file_args(exe, gp), "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
               "-pix_fmt", "yuv420p", "-movflags", "+faststart", "-t", f"{total:.3f}"]
        for k, v in meta.items():
            cmd += ["-metadata", f"{k}={v}"]
        cmd.append(str(path))
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=1200)
        if r.returncode != 0 or not path.is_file():
            raise AnimateError(f"ffmpeg failed: {r.stderr.strip()[:300]}")
    return {"path": str(path), "frames_in": len(frames), "fps": FPS, "seconds": total, "bytes": path.stat().st_size, "fade_s": fade}


def atlas_folder(atlas_dir) -> Path:
    """5.18.0: `atlas.py build --out DIR` writes DIR/<id>-atlas/; given DIR, the one atlas inside it is the folder meant."""
    atlas_dir = Path(atlas_dir)
    if not (atlas_dir / "atlas.json").is_file() and atlas_dir.is_dir():
        inner = sorted(atlas_dir.glob("*/atlas.json"))
        if len(inner) == 1:
            return inner[0].parent
    return atlas_dir


def specs_of(atlas_dir: Path) -> tuple[list[Path], dict]:
    atlas_dir = atlas_folder(atlas_dir)
    meta_p = atlas_dir / "atlas.json"
    if not meta_p.is_file():
        raise AnimateError(f"{atlas_dir} has no atlas.json; give the folder the map-atlas-run pipeline wrote (by: time)")
    meta = json.loads(meta_p.read_text(encoding="utf-8"))
    if meta.get("by") != "time" and not (meta.get("time_field") and meta.get("periods")):      # 5.25.16: or by a field of clock times or dates
        raise AnimateError("this atlas is one map per value, not per period; an animation needs an atlas made with by: time")
    specs = sorted((atlas_dir / "specs").glob("*.yaml"))
    if len(specs) < 2:
        raise AnimateError("an animation needs at least two periods (specs/ holds fewer)")
    return specs, meta


def _raw_timeline(timeline) -> tuple[dict, Path | None]:
    """The timeline as a plain mapping and the folder its tables are read from (the file's own)."""
    if isinstance(timeline, dict):
        return dict(timeline.get("timeline") if isinstance(timeline.get("timeline"), dict) else timeline), None
    p = Path(str(timeline))
    if len(str(timeline)) < 1024 and p.is_file():
        import yaml
        try:
            d = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
        except Exception as ex:  # noqa: BLE001
            raise AnimateError(f"the timeline is not YAML or JSON: {str(ex).splitlines()[0]}") from None
        return (dict(d.get("timeline")) if isinstance(d.get("timeline"), dict) else dict(d)), p.resolve().parent
    import yaml
    try:
        d = yaml.safe_load(str(timeline)) or {}
    except Exception as ex:  # noqa: BLE001
        raise AnimateError(f"the timeline is not YAML or JSON: {str(ex).splitlines()[0]}") from None
    if not isinstance(d, dict):
        raise AnimateError("a timeline is a mapping (chart, story, counters)")
    return dict(d), None


def _table_keys(c: dict, base: Path | None, labels: list[str], at: dict) -> list:
    """A counter's keys read from a table (source: areas.csv, label: year, value: area_km2): one key per period that has a row."""
    import csv
    src = Path(str(c["source"]))
    src = src if src.is_absolute() or base is None else base / src
    try:
        with src.open(encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
    except OSError as ex:
        raise AnimateError(f"counter source: {ex}") from None
    lab, val = str(c.get("label") or "period"), str(c.get("value") or "")
    if rows and (lab not in rows[0] or val not in rows[0]):
        raise AnimateError(f"counter source {src.name} needs the columns '{lab}' (label) and '{val}' (value); it has {', '.join(rows[0])}")
    keys = []
    for r in rows:
        k = str(r[lab]).strip()
        if k in at:
            try:
                keys.append([at[k], float(str(r[val]).replace(",", ""))])
            except ValueError:
                raise AnimateError(f"counter source {src.name}: '{r[val]}' ({lab} {k}) is not a number") from None
    if not keys:
        raise AnimateError(f"counter source {src.name}: no row's '{lab}' names a period ({', '.join(labels[:4])}, ...)")
    return keys


def load_timeline(timeline, specs: list[Path], meta: dict, hold: float = 1.0, last_hold: float = 3.0) -> tuple[dict | None, list[int], dict | None, list[str]]:
    """5.8.0: the timeline's chart for an atlas animation and, for each period, the row that is current. 5.10.0: its
    story lines and counters too, written by period: a line `at: "2002"` (until: the period it leaves), a counter's keys `[["1984", 564], ...]`
    or read from a table (source: areas.csv, label: year, value: area_km2). Period k is the video's time k x hold, so a line with no end
    stays its reading time. -> (chart, current rows, overlays timeline, notes)."""
    if not timeline:
        return None, [], None, []
    import timeline as tlm
    raw, base = _raw_timeline(timeline)
    periods = [str(p.get("label") if isinstance(p, dict) else p) for p in (meta.get("periods") or [])]
    labels = periods if len(periods) == len(specs) else [str(k + 1) for k in range(len(specs))]
    at = {lab: round(k * hold, 4) for k, lab in enumerate(labels)}
    total = hold * (len(specs) - 1) + last_hold
    notes = []
    left_out = [k for k in ("keyframes", "features", "values", "flow", "reveal", "grow") if raw.get(k)]
    if left_out:
        notes.append(f"the timeline's {', '.join(left_out)} are not drawn on an atlas animation (its chart, story lines and counters are)")
    over = {"duration": total, "fade_s": 0.0}

    def when(v, what):
        if v is None:
            return None
        if str(v) in at:
            return at[str(v)]
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            return float(v)
        raise AnimateError(f"{what} '{v}' is not one of the periods ({', '.join(labels[:6])}{', ...' if len(labels) > 6 else ''}) nor seconds")
    story = []
    for i, r in enumerate(raw.get("story") or []):
        if not isinstance(r, dict) or not r.get("line"):
            raise AnimateError(f"story line {i + 1} needs line (text) and at (a period)")
        st = when(r.get("at", r.get("start")), f"story line {i + 1}'s at")
        if st is None:
            raise AnimateError(f"story line {i + 1} needs at: the period it starts on")
        en = when(r.get("until", r.get("end")), f"story line {i + 1}'s until")
        story.append({"start": st, "line": str(r["line"]), **({"end": en} if en is not None else {}), **({"for_s": r["for_s"]} if r.get("for_s") else {})})
    counters = []
    for i, c in enumerate(raw.get("counters") or []):
        if not isinstance(c, dict):
            raise AnimateError(f"counter {i + 1} is a mapping")
        c = dict(c)
        if c.get("source"):
            c["keys"] = _table_keys(c, base, labels, at)
            for k in ("source", "label", "value"):
                c.pop(k, None)
        elif c.get("keys"):
            c["keys"] = [[when(k[0], f"counter {i + 1}'s key"), k[1]] for k in c["keys"]]
        c.setdefault("step", True)                     # a period's value holds through its frame
        for k in ("start", "end"):
            if c.get(k) is not None:
                c[k] = when(c[k], f"counter {i + 1}'s {k}")
        counters.append(c)
    over.update(story=story, counters=counters)
    try:
        tl_over = tlm.load(over) if (story or counters) else None
    except tlm.TimelineError as ex:
        raise AnimateError(f"the timeline: {ex}") from None
    ch, cur = None, []
    if raw.get("chart"):
        chart_raw = dict(raw["chart"])
        if chart_raw.get("source") and base is not None and not Path(str(chart_raw["source"])).is_absolute():
            chart_raw["source"] = str(base / str(chart_raw["source"]))
        try:
            ch = tlm.load({"chart": chart_raw}).get("chart")
        except tlm.TimelineError as ex:
            raise AnimateError(f"the timeline: {ex}") from None
        if ch.get("from_layer"):
            raise AnimateError("chart source: layer counts the events of a period video (map_export.py --events ... --periods FIELD); give this chart its rows: or a source: table")
        if ch.get("kind") == "profile":
            raise AnimateError("a profile chart runs along a flow; an atlas animation takes a bars chart")
        rl = [r["label"] for r in ch["rows"]]
        if periods and len(periods) == len(specs) and all(p_ in rl for p_ in periods):
            cur = [rl.index(p_) for p_ in periods]
        elif len(rl) == len(specs):
            cur = list(range(len(specs)))
        else:
            raise AnimateError(f"the chart has {len(rl)} rows and the atlas {len(specs)} periods; name the periods in atlas.json (periods: [...]) "
                               "with the rows' labels, or give one row per period")
        for i, r in enumerate(ch["rows"]):
            r["start"] = float(i)                    # the row current at chart time i; each period's frame is painted at its row's time
    if ch is None and tl_over is None:
        raise AnimateError("an atlas animation draws a timeline's chart, story lines and counters: give it at least one of them")
    return ch, cur, tl_over, notes


def load_timeline_chart(timeline, specs: list[Path], meta: dict) -> tuple[dict | None, list[int], list[str]]:
    """5.8.0's loader, kept for its callers: the chart and the current rows (story lines and counters: load_timeline)."""
    raw, _base = _raw_timeline(timeline) if timeline else ({}, None)
    if not raw.get("chart"):
        raise AnimateError("an atlas animation draws a timeline's chart: give the timeline a chart: block")
    ch, cur, _tl, notes = load_timeline(timeline, specs, meta)
    own = [k for k in ("story", "counters") if raw.get(k)]
    if own:                                           # this loader returns the chart only; animate() draws these (load_timeline)
        notes = [f"the timeline's {', '.join(own)} are not returned by this loader (load_timeline draws them)"] + notes
    return ch, cur, notes


def _style_of(pack_id):
    """The style pack a frame was drawn in, by its id (None for the default pack or one that cannot be read: the brand's Inter)."""
    if not pack_id or pack_id == "default":
        return None
    try:
        import map_style
        return map_style.load(str(pack_id))
    except Exception:  # noqa: BLE001
        return None


def paint_overlay_frames(frames, tl: dict, hold: float, tokens: dict, fr: dict, extra_avoid=None, style=None) -> tuple[list, list[dict]]:
    """5.10.0: the timeline's story line and counters on each period's frame (period k at k x hold), inside the map frame and clear of its
    elements and the chart. 5.24.0 (audit PAR-13): in the style pack's title face, Inter where the pack keeps it."""
    import events_anim as ev
    import flythrough as fl
    import heat_anim
    import timeline as tlm
    font = str(fl.face_ttf(style, "title", 600))
    rect = fr.get("rect_px")
    ppm = fr.get("ppm") or 1.0
    avoid = ev.frame_avoid(fr.get("report"), ppm, frames[0].size, {}) + list(extra_avoid or [])
    win = (fr.get("report") or {}).get("map_window") or {}
    top_px = round((win.get("rect_mm") or [0, 0])[1] * ppm)
    bottom_px = max(0, frames[0].size[1] - round(rect[3])) if rect else 0
    out, outside = [], {}
    if tl.get("story"):                                 # 5.29.0: the line keeps off the ground that changes from frame to frame, as the chart does
        tl["story_ground"] = heat_anim.busy_ground(frames)
    for i, f in enumerate(frames):
        im, pl = tlm.paint(f, i * hold + 1e-3, tl, tokens, font_path=font, logo=None, bottom_px=bottom_px, top_px=top_px, avoid=avoid, frame_px=rect)
        for name_, box_ in [("the story line", pl.get("story_box"))] + [(f"the {p_} counter", b_) for p_, b_ in (pl.get("counter_boxes") or {}).items()]:
            if rect and box_ and not ev.inside_frame(box_, rect):
                outside.setdefault(name_, i + 1)
        out.append(im.convert("RGB"))
    fs = [{"id": "MAP-CART-046", "severity": "WARN", "message": f"{n} leaves the map frame (frame {k})", "detail": None} for n, k in outside.items()]
    return out, fs


def paint_chart_frames(frames, chart: dict, cur: list[int], tokens: dict, fr: dict, style=None) -> tuple[list, list[dict]]:
    """5.8.0: the chart panel on each period's frame (the period's row current), kept inside the map frame and clear of its elements.
    5.24.0 (audit PAR-13): in the style pack's body face, Inter where the pack keeps it."""
    import events_anim as ev
    import flythrough as fl
    import heat_anim as ha
    font = str(fl.face_ttf(style, "body", 600))
    rect = fr.get("rect_px")
    avoid = ev.frame_avoid(fr.get("report"), fr.get("ppm") or 1.0, frames[0].size, {})
    out, findings, outside = [], [], None
    boxes = []
    if chart.get("position", "auto") == "auto":
        chart["_busy"] = ha.busy_ground(frames)
    for i, f in enumerate(frames):
        im, box = ha.paint_chart(f, float(cur[i]), chart, tokens, font_path=font, avoid=avoid, frame=rect)
        if rect and not ev.inside_frame(box, rect) and outside is None:
            outside = i + 1
        out.append(im)
        boxes.append(box)
    if outside:
        findings.append({"id": "MAP-CART-046", "severity": "WARN", "message": f"the chart leaves the map frame (frame {outside})", "detail": None})
    paint_chart_frames.last_boxes = boxes                # 5.10.0: the story line and counters keep clear of the chart
    return out, findings


def animate(atlas_dir, out_dir, *, spec_path=None, **kw) -> dict:
    """The time-lapse (see _animate) as a deliverable of kind video.timelapse. 5.24.0 (spec one-contract W2, W4, W5): `spec_path` is the
    MapSpec the atlas was made from, when the caller knows it (a raster series does; an atlas folder's own atlas.json may say); its job's
    rules hold for every frame, and the video's record is written by deliver.finish."""
    import made
    if spec_path is None:
        try:
            meta_ = json.loads((atlas_folder(atlas_dir) / "atlas.json").read_text(encoding="utf-8"))
            cand = meta_.get("spec") or meta_.get("mapspec")
            spec_path = cand if cand and Path(str(cand)).is_file() else None
        except (OSError, ValueError):
            spec_path = None
    with made.job_rules(spec_path):
        return _animate(atlas_dir, out_dir, spec_path=spec_path, **kw)


def _animate(atlas_dir, out_dir, *, sizes=("square", "slide"), formats=("gif", "mp4"), hold: float | None = None, last_hold: float = 3.0, brand: str | None = None,
             stem: str | None = None, timeline=None, jobs=1, fresh: bool = False, frames_dir=None, progress=None, fade: float = 0.0,
             spec_path=None) -> dict:
    """Frames for every period at every size, then the GIF and the MP4 per size, each read back by the output lint. 5.8.0: `timeline` (a
    path, a YAML string or a dict) with a chart: the chart drawn on every frame. 5.9.0: the frames are kept in `frames_dir` (default
    OUT/.frames/<size>) and read back on the next run when nothing they are drawn from changed; `jobs` draws them in parallel, `fresh`
    draws every frame again."""
    import deliver
    import made
    import map_brand
    import output_lint
    checks = deliver.Checks()
    atlas_dir, out_dir = atlas_folder(atlas_dir), Path(out_dir)
    formats = [f for f in formats if f in ("gif", "mp4")] or ["gif"]
    specs, meta = specs_of(atlas_dir)
    auto_hold = hold is None
    if auto_hold:                                       # 5.24.2 (run 11, item 33.14): 8 periods ran 10 s at a 1-second hold; with no --hold
        hold = max(1.0, min(4.0, (TIMELAPSE_TARGET_S - last_hold) / max(1, len(specs) - 1)))      # each period holds so the run is about 30 s
        last_hold = max(last_hold, hold)
        if (len(specs) - 1) * hold + last_hold < TIMELAPSE_TARGET_S:
            # 5.25.13 (run 20, issue 60-40): six periods at the 4-second cap ran 24 s, under the 30 s a video takes; few periods hold longer
            hold = min(10.0, TIMELAPSE_TARGET_S / len(specs))
            last_hold = max(last_hold, hold)
    if not ((0.04 if meta.get("kind") == "cartogram-morph" else 0.2) <= hold <= 10) or not (hold <= last_hold <= 20):
        raise AnimateError("hold is 0.2 to 10 seconds and last_hold at least hold and at most 20")
    import raster_series as rs_                         # 5.22.0 (run day 3, item 9): --sizes auto, and a frame that leaves the map a strip said
    spec0 = gc.load_mapspec(specs[0])
    sizes, size_notes = rs_.resolve_sizes(list(sizes), spec0)
    sizes = check_sizes(sizes)
    try:                                                # 5.25.12 (run 19, issue 55-40): the size that fits the map's box leads (and is graded):
        best = rs_.best_size(spec0)                     # a subject 1.9 times as wide as tall led with the square, the data 28% of its frame
    except Exception:  # noqa: BLE001
        best = None
    if best in sizes and sizes[0] != best:
        sizes = [best] + [x for x in sizes if x != best]
        size_notes.append(f"the {best} frame leads: it is the nearest to the map box's shape")
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = stem or str(meta.get("base_id") or atlas_dir.name.replace("-atlas", ""))
    # 5.24.0 (audit PS-23): the rules on the MapSpec the frames are drawn from (the atlas's base MapSpec when it is known, else the first
    # period's own): its deviations and what a job's build puts back are the video's
    pol = made.rules_of(spec_path or specs[0])
    rep = {"periods": len(specs), "sizes": sizes, "files": [], "findings": rs_.fit_findings(spec0, sizes), "notes": list(size_notes)}
    if auto_hold:
        rep["notes"].append(f"each period holds {hold:.2g} s (the last {last_hold:.2g} s), so the time-lapse runs about "
                            f"{hold * (len(specs) - 1) + last_hold:.0f} s; --hold sets it")
    seq_n = len(rep["findings"])
    chart, chart_cur, tl_over, cnotes = load_timeline(timeline, specs, meta, hold, last_hold)
    rep["notes"] += cnotes
    if chart:
        rep["chart"] = {"rows": len(chart["rows"]), "baseline": chart.get("baseline"), "reveal": chart.get("reveal")}
    if tl_over:
        rep["overlays"] = {"story_lines": len(tl_over.get("story") or []), "counters": len(tl_over.get("counters") or [])}
    if not 0 <= fade <= hold * 0.8:
        raise AnimateError(f"fade is 0 to {hold * 0.8:g} seconds (at most four fifths of the hold, so each period is seen whole)")
    seen: dict = {}
    fbase = Path(frames_dir) if frames_dir else out_dir / FRAMES_DIR
    rep["frames"] = {}
    frame_fs: list[dict] = []
    n_frames = 0
    for size in sizes:
        frames, infos, counts = kept_frames(specs, size, fbase / size, brand=brand, jobs=jobs, fresh=fresh, progress=progress)
        n_frames += len(infos)
        rep["frames"][size] = counts
        if counts.get("note"):
            rep["notes"].append(f"[{size}] {counts['note']}")
        tokens = infos[-1]["tokens"]
        fr_ = next((i["frame_out"] for i in infos if i.get("frame_out")), {})
        bar_rect = fr_.get("rect_px")
        for i in infos:
            seen.setdefault("records", []).extend(i.get("records") or [])
            seen.setdefault("shown", []).append(i.get("shown") or "")
            seen.setdefault("drew", []).append({"display": i.get("display")})
            frame_fs += i.get("findings") or []
            made.take_ledger(checks, i)
            seen.setdefault("brand", i.get("brand"))
        style_ = _style_of(next((i.get("style") for i in infos if i.get("style")), None))
        cboxes = []
        if chart:
            frames, cfs = paint_chart_frames(frames, chart, chart_cur, tokens, fr_, style=style_)
            cboxes = list(getattr(paint_chart_frames, "last_boxes", []) or [])
            rep["findings"] += [{**f_, "message": f"[{size}] {f_['message']}"} for f_ in cfs]
            seq_n += len(cfs)
        if tl_over:
            frames, ofs = paint_overlay_frames(frames, tl_over, hold, tokens, fr_, extra_avoid=[b_ for b_ in cboxes[:1] if b_], style=style_)
            rep["findings"] += [{**f_, "message": f"[{size}] {f_['message']}"} for f_ in ofs]
            seq_n += len(ofs)
        slug_ = brand or gc.load_mapspec(specs[0]).get("brand")
        props = map_brand.props_for(slug_, gc.build_manifest(), "png")["tEXt"] if slug_ else {}
        comment = "; ".join(f"{k}: {v}" for k, v in props.items() if k in ("Author", "Accreditation", "BrandPack", "Software"))
        w, h = SIZES[size]["px"]
        if "gif" in formats:
            p = out_dir / f"{stem}_{size}_{w}x{h}.gif"
            g = write_gif(Barred(frames, partial(progress_bar, n=len(frames), tokens=tokens, px=BAR_PX[size], rect=bar_rect)), p, hold, last_hold, comment, fade=fade)
            rep["files"].append(g)
            rep["findings"] += made.file_checks(p, checks=checks, own=lambda p=p, g=g, w=w, h=h: output_lint.check_gif(
                str(p), (w, h), g["frames"], hold, last_hold, durations_ms=g["durations_ms"]))
        if "mp4" in formats:
            p = out_dir / f"{stem}_{size}_{w}x{h}.mp4"
            try:
                tracks = Barred(frames, partial(progress_bar, n=len(frames), tokens=tokens, px=BAR_PX[size], fill=False, rect=bar_rect))
                m = write_mp4(tracks, p, hold, last_hold, {"title": str(meta.get("title") or stem), "comment": comment,
                                                            "copyright": props.get("Author", ""), "artist": props.get("Author", "")},
                              bar={"px": BAR_PX[size], "ink": tokens["neutral_ramp"][-1], "rect": bar_rect}, fade=fade)
                rep["files"].append(m)
                rep["findings"] += made.file_checks(p, checks=checks, size_px=(w, h), seconds=hold * (len(frames) - 1) + last_hold)
                pm_ = [x.get("label") if isinstance(x, dict) else x for x in (meta.get("periods") or [])]
                write_holds(p, [str(pm_[i] if i < len(pm_) and pm_[i] is not None else i + 1) for i in range(len(frames))],
                            [hold] * (len(frames) - 1) + [last_hold], fade)
            except AnimateError as ex:
                if FFMPEG_MISSING in str(ex):
                    rep["notes"].append(str(ex))
                    rep["findings"].append({"id": "MAP-OUT-013", "severity": "WARN", "message": str(ex), "detail": None})
                else:
                    raise
    # 5.24.0 (spec one-contract W2, W5; audits L-14, BLD-14, RM-19): the time-lapse finishes through the shared contract. The frames
    # against each other (a frame that leaves the map a strip, an overlay outside the map frame) are the `sequence` family; the
    # timeline's words go through the text and voice rules; the terms register (1.3.0, R1-TERMS: the video's credits are the frames' own
    # source notes) and now the provenance record are written beside the files; one result record; the job told once
    checks.ran("sequence", seq_n)
    said = []
    if chart:
        said += [str(chart.get("title") or "")] + [str(r_.get("label") or "") for r_ in chart.get("rows") or []]
    if tl_over:
        said += [str(r_.get("line") or "") for r_ in tl_over.get("story") or []] + [str(c_.get("text") or "") for c_ in tl_over.get("counters") or []]
    # 5.25.13 (run 20, issue 58-26): each frame's map findings were listed once per frame and size (85 WARN lines on a 14-hour time-lapse:
    # the same datum note 28 times); each is said once with the number of frames, as an atlas says its pages'
    import atlas as _atlas
    rep["findings"] += [dict(f_, message=str(f_["message"]).replace(" pages", " frames").replace("first page's", "first frame's")) if "pages" in str(f_.get("message")) and f_.get("id") != "MAP-POL-001" else f_
                        for f_ in _atlas.collapse_put_backs(frame_fs, n_frames)]
    rep["findings"] += made.words({"captions": [x for x in said if x.strip()]}, seen.get("brand") or brand or spec0.get("brand"), checks=checks)
    aud = None
    for sp_ in specs[:1]:                               # 5.21.5 (TODO, left by 5.20.0): the frames' audience, so an internal video says so
        try:
            aud = (gc.load_yaml(sp_) or {}).get("audience")
        except Exception:  # noqa: BLE001 - a spec that cannot be read again: no audience
            aud = None
    paths = [f["path"] for f in rep["files"]]
    side = {"terms": None, "provenance": None, "findings": []}
    if paths:
        side = made.beside(out_dir, stem, records=seen.get("records"), shown=" ".join(seen.get("shown") or []), deliverable="video",
                           title=str(meta.get("title") or stem), audience=aud, checks=checks,
                           more={"map_id": meta.get("base_id") or stem, **({"audience": str(aud)} if aud else {})})
        rep["findings"] += side["findings"]
        if side["terms"]:
            rep["terms"] = side["terms"]
        if side["provenance"]:
            rep["provenance"] = side["provenance"]
    res = made.finish("video.timelapse", stem=stem, out_dir=out_dir, files=paths, findings=rep["findings"], checks=checks, spec_path=spec_path, pol=pol,
                      extra={"id": meta.get("base_id") or stem, "brand": seen.get("brand") or brand, "provenance": side["provenance"], "terms": side["terms"],
                             "periods": len(specs), "sizes": list(sizes), "atlas": str(atlas_dir)},
                      why_skipped="not run by the time-lapse for these files", tool="animate", drew=seen.get("drew") or ())
    made.into_report(rep, res)
    rep["_record"] = res
    return rep


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--frames" in argv:                              # 5.24.2 (run 11, item 33.12): gmap.py make video.timelapse -- --frames A.tif B.tif ...
        import raster_series as rs_                     # a series of raster files, as map_export --animate --frames takes it
        spec = argv.pop(argv.index("--spec") + 1) if "--spec" in argv else None
        argv = [x for x in argv if x != "--spec"]
        if not spec:
            print("animate: --frames needs --spec MAP.yaml (the map that draws one of the files)", file=sys.stderr)
            return gc.EXIT_USAGE
        return rs_.main([spec] + argv)
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("atlas")
    ap.add_argument("--out", required=True)
    ap.add_argument("--sizes", default="square,slide")
    ap.add_argument("--formats", default="gif,mp4")
    ap.add_argument("--hold", type=float, help="seconds a period is held (5.24.4: by default each period holds so the run is about 30 s, at least 1 s)")
    ap.add_argument("--last-hold", type=float, default=3.0)
    ap.add_argument("--brand")
    ap.add_argument("--timeline", help="5.8.0: a timeline with a chart: block, drawn on every period's frame")
    ap.add_argument("--jobs", default="auto", help="5.9.0: frames drawn at once (worker processes), or auto (one per core but one, at most 4)")
    ap.add_argument("--fresh", action="store_true", help="5.9.0: draw every frame again, not the kept ones")
    ap.add_argument("--fade", type=float, default=0.0, help="5.10.0: seconds each period dissolves into the next (0: a cut)")
    ap.add_argument("--spec", help="5.24.0: the MapSpec the atlas was built from (the road's job MapSpec): its job's rules hold for every "
                                   "frame and the video is recorded against that job")
    import made
    made.add_digest_flag(ap)
    a = ap.parse_args(argv)
    try:
        r = animate(a.atlas, a.out, sizes=[s.strip() for s in a.sizes.split(",") if s.strip()], formats=[s.strip() for s in a.formats.split(",") if s.strip()],
                    hold=a.hold, last_hold=a.last_hold, brand=a.brand, timeline=a.timeline, jobs=a.jobs, fresh=a.fresh, fade=a.fade,
                    progress=lambda m: print(m, file=sys.stderr, flush=True), spec_path=a.spec)
    except AnimateError as ex:
        print(f"animate: {ex}", file=sys.stderr)
        return gc.EXIT_USAGE
    made.say(r, r.get("_record"), digest=a.digest)
    return gc.EXIT_LINT if r["blocked"] else gc.EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
