#!/usr/bin/env python3
"""drawon: a finished map drawn line by line, as if by a fast hand with a pen (5.16.0).

    map_export.py --draw MAP.svg --out DIR [--timeline T.yaml] [--duration 40] [--size 1920x1080] [--fps 25] [--formats mp4,html,gif]
    drawon.py MAP.svg --out DIR [...]                    (the same)

The map is built first, in any pack (the `ink` pack is made for it): what is drawn is the map exactly as it was built, never a second
drawing of the data. The SVG is put in one self-contained page with a small player, and the draw is a pure function of the time
(`gmSeek(t)`), so the page plays it live and the capture (Playwright Chromium, one screenshot per frame) gives the same frames every run.

How each part of the map is drawn (a phase is a selector over the sheet's groups and a way of drawing):
  instant  there from the first frame (the paper)
  fade     comes up over its share of the time (the pencil guides, the logo, the credits)
  stroke   every stroked line is drawn along its length (stroke-dasharray), one after another, the pen moving to the nearest next line;
           a line with a fill (a hatched building, a block) gets its fill when its outline closes
  fill     a fill with no outline is laid down by a sweep along the hatching direction (the water, a wash)
  wipe     text and boxes are written from left to right, one after another (names, title, legend, callouts)
A phase's share of the time follows how much it holds (ink length for strokes, width for writing), with a floor; within a phase the hand
speeds up (ease, `speed_up`), so it reads as fast and sure. The pen is a plain fineliner drawn in the page, its tip on the line being drawn;
it is hidden in fades and in the closing hold. The timeline's `draw:` key changes any of it:

    draw:
      duration: 40          # seconds, the hold included (at most 45 by default: max_s)
      hold: 4               # the finished map held at the end
      pen: on
      pen_scale: 0.6        # the pen's length as a share of a sixth of the sheet's width
      rest_s: 0.8           # what no phase names fades in last over this long
      poster_s: 1.0         # the finished map shown first for this long (a feed's thumbnail is the first frame), then drawn; 0: none (default 1.0, 5.25.7)
      poster_fade_s: 0.5    # 5.17.0: the finished map dissolves to the blank sheet over this long after poster_s (0: a cut)
      speed_up: 1.5         # 1 = an even pace; above 1 each phase starts slowly and races to its end
      phases:               # in order; the defaults (DEFAULT_PHASES) when left out
        - {name: paper, select: ".gm-page, .gm-frame-bg, .gm-paper", kind: instant}
        - {name: shore, select: "#gm-layer-shore", kind: stroke, weight: 1.5}

The hidden accreditation goes into the MP4 metadata, never into a frame; output_lint.check_mp4 reads the file back.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "lints"))
import gmap_common as gc  # noqa: E402

FPS = 25
MAX_S = 45.0
SIZES = {"1920x1080": (1920, 1080), "1280x720": (1280, 720), "3840x2160": (3840, 2160), "1080x1080": (1080, 1080), "1080x1350": (1080, 1350)}

# The default order: page, pencil guides, frame and title, the shore and ground, the key, the data layers in the order the sheet stacks them, then the
# names; the north arrow, scale bar and locator, and the logo and credits close it. The title and the key came last, so for twenty-five seconds
# lines and dots were drawn that nobody could name.
# `ground` and `layers` are filled in from the sheet: the map's groups up to its first layer, and every gm-layer-* group with what lies among them,
# in order. The furniture is drawn last (north arrow, scale bar and locator right after the frame would stand on screen from the first seconds), and
# the paper's instant phase never takes a piece of the furniture (a locator's own background).
FURNITURE_SELECT = ".gm-north, .gm-scalebar, .gm-inset"
_NOT_FURNITURE = ":not(.gm-north *):not(.gm-scalebar *):not(.gm-inset *):not(.gm-legend *):not(.gm-title *)"
DEFAULT_PHASES = [
    {"name": "paper", "select": ", ".join(s + _NOT_FURNITURE for s in (".gm-page", ".gm-frame-bg", ".gm-paper", "[class*='gm-paper']")),
     "kind": "instant"},
    {"name": "pencil", "select": ".gm-grid, [class*='gm-grid']", "kind": "fade", "seconds": 1.2},
    {"name": "frame", "select": ".gm-neatline, .gm-border", "kind": "stroke", "seconds": 1.2},
    {"name": "title", "select": ".gm-title", "kind": "wipe", "seconds": 2.2},
    {"name": "ground", "select": "@ground", "kind": "stroke", "weight": 0.7},
    {"name": "legend", "select": ".gm-legend", "kind": "wipe", "seconds": 2.0},
    {"name": "layers", "select": "@layers", "kind": "stroke", "weight": 1.2},
    {"name": "names", "select": ".gm-names, .gm-labels", "kind": "wipe", "weight": 0.9},
    {"name": "callouts", "select": ".gm-callout", "kind": "wipe", "weight": 0.4},
    {"name": "furniture", "select": FURNITURE_SELECT, "kind": "stroke", "seconds": 1.6},
    {"name": "logo", "select": ".gm-logo, .gm-footer, .gm-provider-logo", "kind": "fade", "seconds": 0.8},
]
KINDS = ("instant", "fade", "stroke", "fill", "wipe")


class DrawError(ValueError):
    pass


DEFAULT_POSTER_S = 1.0       # 5.25.7: the finished map first, for this long, when the timeline does not say


def load_draw(timeline) -> dict:
    """The `draw:` key of a timeline (a path, a YAML string or a dict), with the defaults filled in and checked."""
    import yaml
    d: dict = {}
    if isinstance(timeline, dict):
        d = timeline
    elif timeline:
        p = Path(str(timeline))
        d = yaml.safe_load(p.read_text(encoding="utf-8") if p.is_file() else str(timeline)) or {}
    d = dict(d.get("draw") or d) if isinstance(d, dict) else {}
    out = {"duration": float(d.get("duration", 40)), "hold": float(d.get("hold", 4)), "pen": d.get("pen", True) not in (False, "off", "no"),
           "speed_up": float(d.get("speed_up", 1.5)), "max_s": float(d.get("max_s", MAX_S)), "phases": d.get("phases") or DEFAULT_PHASES,
           "pen_scale": float(d.get("pen_scale", 0.6)), "rest_s": float(d.get("rest_s", 0.8)),
           "poster_s": float(d.get("poster_s", 0.0)), "poster_fade_s": float(d.get("poster_fade_s", 0.5))}
    if "poster_s" not in d and out["duration"] - out["hold"] - DEFAULT_POSTER_S - out["poster_fade_s"] >= 3:
        # 5.25.7 (run 16, issue 47-18): the video opens on the finished map, then draws it; with poster_s 0 its first frame (a feed's
        # thumbnail, the grader's first look) was a blank sheet. poster_s: 0 keeps the old opening
        out["poster_s"] = DEFAULT_POSTER_S
    if not (5 <= out["duration"] <= out["max_s"]):
        raise DrawError(f"duration {out['duration']:g} s is outside 5 to {out['max_s']:g} s (max_s)")
    if not (0 <= out["hold"] < out["duration"] - 3):
        raise DrawError("hold is 0 or more and leaves at least 3 s to draw")
    if not (0.5 <= out["speed_up"] <= 4):
        raise DrawError("speed_up is 0.5 to 4")
    if not (0.2 <= out["pen_scale"] <= 2) or not (0 <= out["rest_s"] <= 5):
        raise DrawError("pen_scale is 0.2 to 2 and rest_s 0 to 5 seconds")
    if not out["poster_s"]:
        out["poster_fade_s"] = 0.0
    if not (0 <= out["poster_s"] <= 5) or not (0 <= out["poster_fade_s"] <= 2) or \
            out["duration"] - out["hold"] - out["poster_s"] - out["poster_fade_s"] < 3:
        raise DrawError("poster_s is 0 to 5 seconds, poster_fade_s 0 to 2, and with the hold they leave at least 3 s to draw")
    for ph in out["phases"]:
        if not isinstance(ph, dict) or not ph.get("select") or ph.get("kind") not in KINDS:
            raise DrawError(f"a phase needs select and kind ({', '.join(KINDS)}): {ph}")
    return out


def prepare_svg(svg_text: str) -> tuple[str, list[str]]:
    """The sheet ready to draw: open stroked paths with several parts are split into one path a part (so the pen goes part by part, nearest
    first); the ids of the layer groups, in stacking order, for `@layers`."""
    from lxml import etree
    ns = "{http://www.w3.org/2000/svg}"
    parser = etree.XMLParser(huge_tree=True, remove_blank_text=False)
    root = etree.fromstring(svg_text.encode("utf-8"), parser)
    layers = [g.get("id") for g in root.iter(f"{ns}g") if (g.get("id") or "").startswith("gm-layer-")]
    split = 0
    for p in list(root.iter(f"{ns}path")):
        d = p.get("d") or ""
        if d.count("M") < 2:
            continue
        parts = [m for m in re.split(r"(?=M)", d) if m.strip()]
        if len(parts) < 2 or len(parts) > 4000:
            continue
        # 5.20.0 (run day 2, item 6): a filled path of small round or square marks (a line's end nodes, lines too short to draw, point
        # symbols) is split too, a mark a path, each marked as a dot: the pen sets each one down as it reaches it. It was one path whose
        # outlines were traced mark by mark, so a line's end showed as a dot before the line was drawn. Other filled paths (areas with holes)
        # stay whole.
        dots = _filled(p) and all(_mark_size(m) is not None for m in parts)
        if _filled(p) and not dots:
            continue
        par = p.getparent()
        i = par.index(p)
        for k, part in enumerate(parts):
            q = etree.Element(p.tag, dict(p.attrib))
            q.set("d", part)
            if p.get("id"):
                q.set("id", f"{p.get('id')}-{k}")
            if dots:
                q.set("data-gm-dot", "1")
            par.insert(i + k, q)
        par.remove(p)
        split += 1
    return etree.tostring(root, encoding="unicode"), layers


DOT_MAX_MM = 6.0


def _mark_size(part: str) -> float | None:
    """The size of one closed mark of svg_draw.symbol_paths (a circle of two arcs, or a square of h/v steps), or None for anything else."""
    m = re.fullmatch(r"\s*M\s*[-0-9.eE]+[ ,]+[-0-9.eE]+\s*a\s*([0-9.eE]+)[ ,].*[zZ]\s*", part, re.S)
    if m:
        s = 2 * float(m.group(1))
    else:
        m = re.fullmatch(r"\s*M\s*[-0-9.eE]+[ ,]+[-0-9.eE]+\s*h\s*([-0-9.eE]+)\s*v\s*([-0-9.eE]+)\s*h\s*[-0-9.eE]+\s*[zZ]\s*", part)
        if not m:
            return None
        s = max(abs(float(m.group(1))), abs(float(m.group(2))))
    return s if s <= DOT_MAX_MM else None


def _filled(el) -> bool:
    f = el.get("fill")
    a = el.getparent()
    while f is None and a is not None:
        f = a.get("fill")
        a = a.getparent()
    return f not in (None, "none", "transparent")


PEN_SVG = """<g id="gm-pen" style="display:none" pointer-events="none"><g id="gm-pen-r">
<path d="M1.2 -0.6 L46 -26 L49 -20.5 L4.2 5.2 Z" fill="rgb(29,28,34)" fill-opacity="0.16" transform="translate(3 4)"/>
<path d="M0 0 L3.2 -4.6 L6.4 -2.8 Z" fill="rgb(43,42,49)"/>
<path d="M3.2 -4.6 L9.6 -8.3 L12.1 -3.9 L6.4 -2.8 Z" fill="rgb(154,160,168)"/>
<path d="M9.6 -8.3 L46 -29.3 L49.2 -23.8 L12.1 -3.9 Z" fill="rgb(51,50,59)"/>
<path d="M10.5 -7.4 L45.6 -27.6 L46.5 -26 L11.4 -5.8 Z" fill="rgb(255,255,255)" fill-opacity="0.18"/>
<path d="M30 -18.5 L41 -24.8 L43.3 -20.8 L32.3 -14.5 Z" fill="rgb(85,84,94)"/>
</g></g>"""

PLAYER_JS = r"""
(function(){
const CFG = __CFG__;
const svg = document.querySelector('#gm-sheet svg');
const pen = svg.querySelector('#gm-pen'), penR = svg.querySelector('#gm-pen-r');
const vb = svg.viewBox.baseVal;
const pg = svg.querySelector('.gm-page'); if (pg) document.documentElement.style.setProperty('--gm-page', getComputedStyle(pg).fill);
penR.setAttribute('transform', 'scale(' + (vb.width / 340 * CFG.pen_scale) + ')');
const rootInv = svg.querySelector('#gm-pen').getCTM().inverse();
function sel(s){
  if (s === '@ground' || s === '@layers'){             // the map's own groups in the sheet's order, but those another phase names: whatever a
    const map = svg.getElementById('gm-map');           // treatment adds (an inked shore, hills) is drawn with what it lies among
    const named = CFG.phases.map(p => p.select).filter(x => x[0] !== '@').join(', ') || 'none';
    const kids = map ? Array.from(map.children).filter(e => e.matches('g, svg') && !e.matches(named)) : [];
    const own = CFG.layers.map(id => svg.getElementById(id)).filter(Boolean);
    const first = kids.findIndex(e => own.includes(e));
    if (s === '@ground') return first < 0 ? kids : kids.slice(0, first);
    return own.concat(first < 0 ? [] : kids.slice(first).filter(e => !own.includes(e))).sort((a, b) => a.compareDocumentPosition(b) & 4 ? -1 : 1);
  }
  try { return Array.from(svg.querySelectorAll(s)); } catch(e) { return []; }
}
const claimed = new Set();
function drawables(groups, kind){
  const out = [];
  const leaf = 'path,line,polyline,polygon,rect,circle,ellipse';
  for (const g of groups){
    if (claimed.has(g)) continue;
    let items;
    if (kind === 'stroke' || kind === 'fill'){
      items = g.matches(leaf) ? [g] : Array.from(g.querySelectorAll(leaf));
      items = items.filter(e => !e.closest('defs,pattern,clipPath,mask,symbol,#gm-pen'));
    } else if (kind === 'wipe'){
      const kids = Array.from(g.children).filter(e => !e.matches('defs,title,desc'));
      items = kids.length > 1 && kids.length < 4000 ? kids : [g];
    } else items = [g];
    for (const e of items){ if (!claimed.has(e)){ claimed.add(e); out.push(e); } }
  }
  return out;
}
const PALE = 75;       // how far a wash stands from the paper, in 8-bit steps of the three channels together (a lavender sea on a warm page: 53)
function apart(a, b, strength){
  const n = c => (c.match(/[\d.]+/g) || []).slice(0, 3).map(Number), x = n(a), y = n(b);
  return x.length < 3 || y.length < 3 ? 999 : Math.round(x.reduce((t, v, i) => t + Math.abs(v - y[i]), 0) * strength);
}
function bbox(e){ try { return e.getBBox(); } catch(_) { return {x:0,y:0,width:0,height:0}; } }
function toRoot(e, x, y){
  const m = rootInv.multiply(e.getCTM());
  return [m.a * x + m.c * y + m.e, m.b * x + m.d * y + m.f, Math.hypot(m.a, m.b)];
}
// 5.20.0 (run day 2, item 6): the box a line is seen in: the sheet, cut by every clip-path on the way up (the map frame's clip). A ground
// drawn from the world's coastlines spent the first tenth of the video on lines outside the frame: a blank sheet, the pen off the map.
const clipCache = new Map();
function clipBox(e){
  let box = [vb.x, vb.y, vb.x + vb.width, vb.y + vb.height];
  for (let a = e; a && a !== svg; a = a.parentElement){
    const m = /url\(\s*["']?#([^)"']+)/.exec((a.getAttribute && a.getAttribute('clip-path')) || '');
    if (!m) continue;
    const key = a;
    let cb = clipCache.get(key);
    if (cb === undefined){
      cb = null;
      const c = svg.getElementById(m[1]);
      if (c && c.getAttribute('clipPathUnits') !== 'objectBoundingBox'){
        for (const k of c.children){
          let b; try { b = k.getBBox(); } catch(_) { continue; }
          if (!(b.width > 0 && b.height > 0)) continue;
          const p0 = toRoot(a, b.x, b.y), p1 = toRoot(a, b.x + b.width, b.y + b.height);
          const r = [Math.min(p0[0], p1[0]), Math.min(p0[1], p1[1]), Math.max(p0[0], p1[0]), Math.max(p0[1], p1[1])];
          cb = cb ? [Math.min(cb[0], r[0]), Math.min(cb[1], r[1]), Math.max(cb[2], r[2]), Math.max(cb[3], r[3])] : r;
        }
      }
      clipCache.set(key, cb);
    }
    if (cb) box = [Math.max(box[0], cb[0]), Math.max(box[1], cb[1]), Math.min(box[2], cb[2]), Math.min(box[3], cb[3])];
  }
  return box;
}
const inBox = (b, x, y, pad) => x >= b[0] - pad && x <= b[2] + pad && y >= b[1] - pad && y <= b[3] + pad;
// the stretch of a line that is seen: [from, to] along its length (sampled), or null when none of it is
function seenSpan(e, len, box, pad){
  const b = bbox(e), p0 = toRoot(e, b.x, b.y), p1 = toRoot(e, b.x + b.width, b.y + b.height);
  if (inBox(box, Math.min(p0[0], p1[0]), Math.min(p0[1], p1[1]), pad) && inBox(box, Math.max(p0[0], p1[0]), Math.max(p0[1], p1[1]), pad)) return [0, len];
  if (Math.max(p0[0], p1[0]) < box[0] - pad || Math.min(p0[0], p1[0]) > box[2] + pad || Math.max(p0[1], p1[1]) < box[1] - pad || Math.min(p0[1], p1[1]) > box[3] + pad) return null;
  const n = Math.max(8, Math.min(160, Math.ceil(len * p0[2] / 1.5)));
  let i0 = -1, i1 = -1;
  for (let i = 0; i <= n; i++){
    const q = e.getPointAtLength(len * i / n), r = toRoot(e, q.x, q.y);
    if (inBox(box, r[0], r[1], pad)){ if (i0 < 0) i0 = i; i1 = i; }
  }
  if (i0 < 0) return null;
  const inside = (l) => { const q = e.getPointAtLength(l), r = toRoot(e, q.x, q.y); return inBox(box, r[0], r[1], pad); };
  const edge = (out, inn) => { for (let k = 0; k < 14; k++){ const m = (out + inn) / 2; if (inside(m)) inn = m; else out = m; } return out; };
  // the sampled ends refined to where the line crosses the box, so the pen starts where the line comes into view
  return [i0 > 0 ? edge(len * (i0 - 1) / n, len * i0 / n) : 0, i1 < n ? edge(len * (i1 + 1) / n, len * i1 / n) : len];
}
// ---- build the units of every phase
const phases = [];
for (const ph of CFG.phases){
  const groups = sel(ph.select);
  const els = drawables(groups, ph.kind);
  const units = [];
  for (const e of els){
    const cs = getComputedStyle(e);
    if (cs.display === 'none') continue;
    let kind = ph.kind;
    let len = 0, b = null, pale = false;
    const stroked = cs.stroke && cs.stroke !== 'none' && parseFloat(cs.strokeWidth) > 0;
    const filled = cs.fill && cs.fill !== 'none';
    if (kind === 'stroke' && !stroked) kind = filled ? 'fill' : 'skip';
    if (kind === 'skip') continue;
    if (kind === 'stroke'){
      try { len = e.getTotalLength(); } catch(_) { len = 0; }
      if (!(len > 0)) { kind = filled ? 'fill' : 'fade'; }
    }
    // 5.20.0 (run day 2, item 6): a dot (a line's end node, a line too short to draw, a round point: data-gm-dot or a zero-length round cap)
    // comes up as the pen reaches it, never traced and never before the line it ends
    const dot = ph.kind === 'stroke' && (e.hasAttribute('data-gm-dot') || (kind === 'fade' && !filled));
    if (dot) kind = 'fade';
    b = bbox(e);
    const [rx, ry, sc] = toRoot(e, b.x, b.y);
    const w = Math.max(b.width * sc, 0.01), h = Math.max(b.height * sc, 0.01);
    let la = 0, lz = len, box = null;
    if (kind === 'stroke'){                          // 5.20.0: only the stretch inside the map's clip is drawn; the rest is there at once
      box = clipBox(e);
      const sp = seenSpan(e, len, box, (parseFloat(cs.strokeWidth) || 0) * sc);
      if (!sp) { kind = 'fade'; }
      else { la = sp[0]; lz = sp[1]; }
    }
    let fa = 0, fz = 1, vis = [rx, ry, rx + w, ry + h];
    if (kind === 'fill'){                            // 5.20.0: a wash is swept across the part of it the clip shows
      box = clipBox(e);
      vis = [Math.max(rx, box[0]), Math.max(ry, box[1]), Math.min(rx + w, box[2]), Math.min(ry + h, box[3])];
      // a wash in the paper's own colour shows nothing: it takes no time (the bundled ground's land under an ink map)
      const from = pg ? apart(cs.fill, getComputedStyle(pg).fill, (parseFloat(cs.fillOpacity) || 0) * (parseFloat(cs.opacity) || 0)) : 999;
      if (!(vis[2] > vis[0] && vis[3] > vis[1]) || from === 0) kind = 'fade';
      else if (from < PALE) { kind = 'fade'; pale = true; }      // a pen sweeping over a wash this pale draws nothing a viewer sees: it comes up by itself, soon
      else { fa = (vis[0] - rx) / w; fz = (vis[2] - rx) / w; }
    }
    let size;
    if (kind === 'stroke') size = (lz - la) * sc;
    else if (kind === 'wipe') size = w + 2;
    else if (kind === 'fill') size = Math.sqrt((vis[2] - vis[0]) * (vis[3] - vis[1])) * 2;
    else if (pale) size = 2;
    else size = (ph.kind === 'stroke' && !dot) ? 0 : 1;
    let sx = rx, sy = ry, ex = rx + w, ey = ry + h;
    if (kind === 'stroke'){
      const p0 = e.getPointAtLength(la), p1 = e.getPointAtLength(lz);
      [sx, sy] = toRoot(e, p0.x, p0.y); [ex, ey] = toRoot(e, p1.x, p1.y);
    } else if (kind === 'wipe'){ sx = rx; sy = ry + h * 0.6; ex = rx + w; ey = sy; }
    else if (kind === 'fill'){ sx = vis[0]; sy = vis[1]; ex = vis[2]; ey = vis[3]; }
    else if (dot){ sx = ex = rx + w / 2; sy = ey = ry + h / 2; }
    units.push({e, kind, len, la, lz, fa, fz, box, dot, w, h, size, b, filled, sx, sy, ex, ey, state: -1,
                fo: e.style.fillOpacity, op: e.style.opacity});
  }
  // the pen goes to the nearest next line (greedy), stroke phases only
  if (ph.kind === 'stroke' && units.length > 1 && units.length < 6000){
    const left = units.slice(), ord = [];
    let cur = left.reduce((a, u) => (u.sx + u.sy < a.sx + a.sy ? u : a), left[0]);
    while (left.length){
      left.splice(left.indexOf(cur), 1); ord.push(cur);
      let best = null, bd = Infinity;
      for (const u of left){ const d = (u.sx - cur.ex) ** 2 + (u.sy - cur.ey) ** 2; if (d < bd){ bd = d; best = u; } }
      cur = best;
    }
    units.splice(0, units.length, ...ord);
    // 5.20.0 (run day 2, item 6): each dot right after the line that ends (or starts) at it; a dot on no line keeps its place
    const lines = units.filter(u => u.kind === 'stroke' && !u.dot), after = new Map(), placed = new Set();
    if (lines.length && lines.length < 6000) for (const d of units){
      if (!d.dot) continue;
      const tol = Math.max(d.w, d.h) * 1.5 + 0.3;
      let best = null, bd = tol * tol;
      for (const l of lines){
        const m = Math.min((l.ex - d.sx) ** 2 + (l.ey - d.sy) ** 2, (l.sx - d.sx) ** 2 + (l.sy - d.sy) ** 2);
        if (m <= bd){ bd = m; best = l; }
      }
      if (best){ if (!after.has(best)) after.set(best, []); after.get(best).push(d); placed.add(d); }
    }
    if (placed.size){
      const ord2 = [];
      for (const u of units){ if (placed.has(u)) continue; ord2.push(u); for (const d of (after.get(u) || [])) ord2.push(d); }
      units.splice(0, units.length, ...ord2);
    }
  } else if (ph.kind === 'wipe' && units.length > 1){
    units.sort((a, b) => (Math.round(a.sy / 12) - Math.round(b.sy / 12)) || (a.sx - b.sx));
  }
  const total = units.reduce((s, u) => s + u.size, 0);
  phases.push({...ph, units, total});
}
// ---- whatever no phase named (a number of the scale bar, a name in the locator) comes up with the last phase, never there from the start
(function(){
  const rest = [];
  const inClaimed = e => { for (let a = e; a && a !== svg; a = a.parentElement) if (claimed.has(a)) return true; return false; };
  for (const e of svg.querySelectorAll('path,line,polyline,polygon,rect,circle,ellipse,text,image,use')){
    if (e.closest('defs,pattern,clipPath,mask,symbol,#gm-pen') || inClaimed(e)) continue;
    rest.push({e, kind: 'fade', len: 0, size: 1, b: null, filled: false, sx: 0, sy: 0, ex: 0, ey: 0, state: -1, fo: e.style.fillOpacity, op: e.style.opacity});
  }
  if (rest.length) phases.push({name: 'the rest', kind: 'fade', seconds: CFG.rest_s, units: rest, total: rest.length});
})();
// ---- time: fixed seconds first, then the rest by weight x ink (a floor of 0.8 s), in order
const fade = CFG.poster_fade_s || 0;            // 5.17.0: the finished map dissolves to the blank sheet, never a cut
const lead = (CFG.poster_s || 0) + fade;        // the finished map first (the thumbnail a feed shows), then the drawing
const drawS = CFG.duration - CFG.hold - lead;
const veil = document.createElementNS('http://www.w3.org/2000/svg', 'rect');
veil.setAttribute('x', vb.x); veil.setAttribute('y', vb.y); veil.setAttribute('width', vb.width); veil.setAttribute('height', vb.height);
veil.setAttribute('pointer-events', 'none'); veil.style.opacity = '0';
{ const pg0 = svg.querySelector('.gm-page'); veil.setAttribute('fill', pg0 ? getComputedStyle(pg0).fill : 'white'); }
svg.insertBefore(veil, svg.querySelector('#gm-pen'));
let fixed = 0, wsum = 0;
for (const p of phases){
  if (!p.units.length) { p.secs = 0; continue; }
  if (p.kind === 'instant') { p.secs = 0; continue; }
  if (p.seconds != null) { p.secs = +p.seconds; fixed += p.secs; continue; }
  p.w = (p.weight != null ? +p.weight : 1) * Math.sqrt(p.total + 1); wsum += p.w;
}
const free = Math.max(drawS - fixed, 1);
for (const p of phases) if (p.w != null) p.secs = Math.max(0.8, free * p.w / wsum);
const sum = phases.reduce((s, p) => s + (p.secs || 0), 0), k = drawS / Math.max(sum, 1e-6);
let t0 = 0;
for (const p of phases){
  p.t0 = t0; p.secs = (p.secs || 0) * k; t0 += p.secs;
  let c = 0;
  for (const u of p.units){ u.a = c / (p.total || 1); c += u.size; u.z = c / (p.total || 1); }
}
const ease = x => CFG.speed_up === 1 ? x : (CFG.speed_up > 1 ? Math.pow(x, CFG.speed_up) : 1 - Math.pow(1 - x, 1 / CFG.speed_up));
// progress through a phase is eased so the hand starts sure and races to the end: the phase's units are laid along the eased curve
function inv(y){ // x such that ease(x) = y, by bisection (monotone)
  let lo = 0, hi = 1; for (let i = 0; i < 30; i++){ const m = (lo + hi) / 2; if (ease(m) < y) lo = m; else hi = m; } return (lo + hi) / 2;
}
for (const p of phases) for (const u of p.units){ u.ta = p.t0 + p.secs * (1 - inv(1 - u.a)); u.tz = p.t0 + p.secs * (1 - inv(1 - u.z)); }
// ---- clip rects for wipes and fills (one per unit, made once)
const NS = 'http://www.w3.org/2000/svg';
let defs = svg.querySelector('defs'); if (!defs){ defs = document.createElementNS(NS, 'defs'); svg.insertBefore(defs, svg.firstChild); }
let cid = 0;
for (const p of phases) for (const u of p.units){
  if (u.kind === 'wipe' || u.kind === 'fill'){
    const cp = document.createElementNS(NS, 'clipPath'); cp.setAttribute('id', 'gm-dc' + (cid++));
    cp.setAttribute('clipPathUnits', 'objectBoundingBox');
    const r = document.createElementNS(NS, 'rect'); r.setAttribute('x', -0.02); r.setAttribute('y', -0.3); r.setAttribute('height', 1.6); r.setAttribute('width', 0);
    if (u.kind === 'fill') r.setAttribute('transform', 'skewX(-30)');
    cp.appendChild(r); defs.appendChild(cp); u.clip = r; u.cid = cp.id;
  }
  if (u.kind === 'stroke'){ u.e.style.strokeDasharray = u.len + ' ' + (u.len + 1); }
}
function setUnit(u, t){
  const s = t < u.ta ? 0 : (t >= u.tz ? 2 : 1);
  if (s === 0){
    if (u.state !== 0){ u.e.style.opacity = '0'; u.state = 0; }
    return null;
  }
  const f = s === 2 ? 1 : (t - u.ta) / Math.max(u.tz - u.ta, 1e-6);
  if (u.state === 0 || u.state === -1) u.e.style.opacity = u.op || '';
  u.state = s;
  if (u.kind === 'stroke'){
    const at = s === 2 ? u.len : u.la + (u.lz - u.la) * f;     // 5.20.0: the unseen stretch before the clip is there at once
    u.e.style.strokeDashoffset = String(u.len - at);
    if (u.filled) u.e.style.fillOpacity = s === 2 ? (u.fo || '') : '0';
    if (s === 1){
      const p = u.e.getPointAtLength(at), r = toRoot(u.e, p.x, p.y);
      return (u.box && !inBox(u.box, r[0], r[1], 1)) ? null : r;          // the pen stays on the map it draws
    }
  } else if (u.kind === 'wipe' || u.kind === 'fill'){
    if (s === 2){ u.e.removeAttribute('clip-path'); }
    else { u.e.setAttribute('clip-path', 'url(#' + u.cid + ')');
           u.clip.setAttribute('width', (u.kind === 'fill' ? (u.fa + (u.fz - u.fa) * f) * 1.7 : f * 1.04).toFixed(4)); }
    if (s === 1) return [u.sx + (u.ex - u.sx) * f, u.kind === 'fill' ? u.sy + (u.ey - u.sy) * f : u.sy];
  } else if (u.kind === 'fade'){
    u.e.style.opacity = s === 2 ? (u.op || '') : String(f);
  }
  return null;
}
let last = -1;
window.gmSeek = function(t0){
  const t = t0 < lead ? 1e9 : t0 - lead;
  veil.style.opacity = (fade > 0 && t0 >= lead - fade && t0 < lead) ? String((t0 - (lead - fade)) / fade) : '0';
  let tip = null;
  for (const p of phases){
    for (const u of p.units){
      if (p.kind === 'instant'){ if (u.state !== 2){ u.e.style.opacity = u.op || ''; u.state = 2; } continue; }
      const r = setUnit(u, t); if (r) tip = r;
    }
  }
  if (tip && (tip[0] < vb.x || tip[1] < vb.y || tip[0] > vb.x + vb.width || tip[1] > vb.y + vb.height)) tip = null;   // 5.17.0: on the sheet only
  if (CFG.pen && tip && t < drawS){ pen.style.display = ''; pen.setAttribute('transform', 'translate(' + tip[0].toFixed(2) + ' ' + tip[1].toFixed(2) + ')'); }
  else pen.style.display = 'none';
  last = t; return true;
};
window.gmInfo = function(){
  return {duration: CFG.duration, hold: CFG.hold, phases: phases.map(p => ({name: p.name, kind: p.kind, units: p.units.length, t0: +p.t0.toFixed(2), secs: +p.secs.toFixed(2)}))};
};
gmSeek(0);
if (!CFG.capture){
  let start = null;
  const btn = document.getElementById('gm-replay');
  function tick(ts){ if (start === null) start = ts; const t = (ts - start) / 1000; gmSeek(Math.min(t, CFG.duration)); if (t < CFG.duration) requestAnimationFrame(tick); else btn.style.display = ''; }
  btn.onclick = () => { btn.style.display = 'none'; start = null; requestAnimationFrame(tick); };
  requestAnimationFrame(tick);
}
})();
"""


def page_html(svg_text: str, cfg: dict, title: str, size: tuple[int, int], capture: bool = False) -> str:
    """The self-contained draw page: the prepared sheet, the pen and the player."""
    svg2, layers = prepare_svg(svg_text)
    svg2 = re.sub(r"</svg>\s*$", PEN_SVG + "</svg>", svg2.strip())
    svg2 = re.sub(r"<svg\b([^>]*?)\swidth=\"[^\"]*\"", r"<svg\1", svg2, count=1)
    svg2 = re.sub(r"<svg\b([^>]*?)\sheight=\"[^\"]*\"", r"<svg\1", svg2, count=1)
    js_cfg = {**cfg, "layers": layers, "capture": capture}
    w, h = size
    css = ("html,body{margin:0;height:100%;background:var(--gm-page,white)}#gm-sheet{width:100vw;height:100vh;display:flex;align-items:center;"
           "justify-content:center}#gm-sheet svg{width:100%;height:100%}#gm-replay{position:fixed;right:16px;bottom:16px;font:14px system-ui;"
           "padding:6px 12px;border:1px solid currentColor;background:white;border-radius:4px;cursor:pointer}")
    if capture:
        css += f"html,body{{width:{w}px;height:{h}px;overflow:hidden}}#gm-sheet{{width:{w}px;height:{h}px}}"
    return ("<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\"><meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
            f"<title>{_esc(title)}</title><style>{css}</style></head><body><div id=\"gm-sheet\">{svg2}</div>"
            "<button id=\"gm-replay\" style=\"display:none\">Draw again</button>"
            f"<script>{PLAYER_JS.replace('__CFG__', json.dumps(js_cfg))}</script></body></html>")


def _esc(s: str) -> str:
    return str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def keep_for(frames_dir: Path, html_path: Path) -> int:
    """How many frames of this very page are kept in the folder; the frames of another page are deleted. What the frames are of is written
    before the first one is drawn, so a run cut off half way goes on from where it stopped."""
    import hashlib
    key = hashlib.sha256(html_path.read_bytes()).hexdigest()[:16]
    man = frames_dir / "manifest.json"
    try:
        old = json.loads(man.read_text(encoding="utf-8")).get("key")
    except (OSError, ValueError, AttributeError):
        old = None
    if old != key:
        for f in frames_dir.glob("f*.png"):
            f.unlink()
        man.write_text(json.dumps({"key": key}), encoding="utf-8")
    return len(list(frames_dir.glob("f*.png")))


def capture(html_path: Path, frames_dir: Path, size: tuple[int, int], duration: float, fps: int = FPS, progress=None) -> dict:
    """One PNG a frame from the page in capture mode (Playwright Chromium). Frames already in frames_dir for the same page are kept."""
    gc.use_plugin_browsers()  # 5.20.0 (run day 2, platform item 4): Chromium from the plugin's folder on Windows
    from playwright.sync_api import sync_playwright
    frames_dir.mkdir(parents=True, exist_ok=True)
    keep_for(frames_dir, html_path)
    n = int(round(duration * fps))
    w, h = size
    t0 = time.time()
    with sync_playwright() as pw:
        try:
            b = gc.launch_chromium(pw)
        except Exception as ex:  # noqa: BLE001 - 5.21.5 (run day 5 TODO, item 14): no browser here, said in one line
            raise DrawError("the drawn video needs Chromium (Playwright's browser) and none is installed where this runs; run it where "
                            "Playwright's browser is installed, or run `python -m playwright install chromium` there "
                            f"({str(ex).splitlines()[0][:160] if str(ex) else type(ex).__name__})") from None
        pg = b.new_page(viewport={"width": w, "height": h}, device_scale_factor=1)
        pg.goto(html_path.resolve().as_uri())
        pg.wait_for_function("typeof window.gmSeek === 'function'", timeout=120000)
        info = pg.evaluate("gmInfo()")
        done = 0
        for i in range(n + 1):
            fp = frames_dir / f"f{i:05d}.png"
            if fp.is_file():
                continue
            pg.evaluate(f"gmSeek({i / fps:.4f})")
            part = fp.with_name("part.png")                 # written whole, then named: a run cut off leaves no half frame
            pg.screenshot(path=str(part), type="png")
            part.replace(fp)
            done += 1
            if progress and i % 50 == 0:
                progress(i, n)
        b.close()
    return {"frames": n + 1, "drawn": done, "seconds": round(time.time() - t0, 1), "info": info}


def encode(frames_dir: Path, out: Path, fps: int, meta: dict) -> dict:
    import animate
    exe = animate.ffmpeg_exe()
    if not exe:
        raise DrawError(animate.FFMPEG_MISSING)
    cmd = [exe, "-y", "-loglevel", "error", "-framerate", str(fps), "-i", str(frames_dir / "f%05d.png"), "-c:v", "libx264", "-preset",
           "veryfast", "-crf", "20", "-pix_fmt", "yuv420p", "-movflags", "+faststart"]
    for k, v in meta.items():
        cmd += ["-metadata", f"{k}={v}"]
    cmd.append(str(out))
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=1200)
    if r.returncode != 0 or not out.is_file():
        raise DrawError(f"ffmpeg failed: {r.stderr.strip()[:300]}")
    return {"path": str(out), "bytes": out.stat().st_size, "fps": fps}


def accreditation(svg_text: str) -> dict:
    """The MP4 metadata: the sheet's own hidden accreditation (its <metadata> or desc), never drawn in a frame."""
    title = re.search(r"<title[^>]*>(.*?)</title>", svg_text, re.S)
    author = re.search(r'data-author="([^"]+)"', svg_text) or re.search(r"<dc:creator>.*?<dc:title>(.*?)</dc:title>", svg_text, re.S)
    acc = re.search(r'data-accreditation="([^"]+)"', svg_text)
    out = {"title": (title.group(1).strip() if title else "Map")[:200]}
    if author:
        out["artist"] = out["copyright"] = author.group(1)[:200]
    # 5.17.0: the software line, so the map trace knows the video as this plugin's output (it was not graded on the day it was made)
    out["comment"] = ((acc.group(1)[:480] + "; ") if acc else "") + "Software: geo-spatial-mapping (drawon)"
    return out


def draw(svg_path, out_dir, **kw) -> dict:
    """The pen drawing (see _draw) as a deliverable of kind video.pen. 5.24.0 (spec one-contract W2, W5): a drawing of a built map keeps
    the map's contract. The SVG it is given goes through the brand guard and the SVG checks (a hand-edited SVG was drawn unchecked); the
    map's own record gives it the BLOCK and WARN findings, the checks that ran and the deviations its build put back; the MP4 is read
    back; the terms register and the provenance record are written beside it from the map's; one result record is written."""
    import deliver
    import made
    svg_path, out = Path(svg_path), Path(out_dir)
    rep = _draw(svg_path, out, **kw)
    checks = deliver.Checks()
    got = made.inherit(checks, "video.pen", svg_path, what="map")
    side = made.sidecar_of(svg_path)
    recs = []
    if side is not None:
        try:
            recs = json.loads(side.read_text(encoding="utf-8")).get("records") or []
        except (OSError, ValueError):
            recs = []
    fs = list(rep.get("findings") or [])
    fs += made.carry(got["findings"], have=fs)
    svg_text = svg_path.read_text(encoding="utf-8")
    # the SVG as read: `brand` and `output` are said for the file this drawing was made from, whatever its own build recorded
    import output_lint
    fs += checks.run("brand", lambda: made.svg_guard(svg_text, records=recs))
    fs += checks.run("output", lambda: output_lint.check_svg(svg_text, svg_path.name))
    paths = [f["path"] for f in rep.get("files") or [] if isinstance(f, dict) and f.get("path")]
    mp4 = next((Path(x) for x in paths if x.endswith(".mp4")), None)
    if mp4 is not None:
        m_ = re.search(r"_(\d+)x(\d+)\.mp4$", mp4.name)
        if m_:
            fs += made.file_checks(mp4, checks=checks, size_px=(int(m_.group(1)), int(m_.group(2))), seconds=float(rep["draw"]["duration"]))
    checks.ran("sequence", len(rep.get("findings") or []))
    stem = str(kw.get("stem") or svg_path.stem) + "_draw"
    bes = {"terms": None, "provenance": None, "findings": []}
    if paths:
        bes = made.beside(out, stem, source_sidecar=side, deliverable="video", checks=checks, shown=_shown(svg_text))
        fs += bes["findings"]
    res = made.finish("video.pen", stem=stem, out_dir=out, files=paths, findings=fs, checks=checks, spec_path=got["spec"], pol=got["pol"],
                      extra={"id": svg_path.stem, "provenance": bes["provenance"], "terms": bes["terms"], "of": got["record"], "svg": str(svg_path)},
                      why_skipped="the map this drawing draws was checked by its own build; not run again for the drawing", tool="drawon")
    rep["terms"], rep["provenance"] = bes["terms"], bes["provenance"]
    made.into_report(rep, res)
    rep["_record"] = res
    rep["ok"] = not rep["blocked"]
    return rep


def _shown(svg_text: str) -> str:
    try:
        import terms_register as tr
        return tr.svg_shown(svg_text)
    except Exception:  # noqa: BLE001 - the sheet's text could not be read back: the register says what it cannot find
        return ""


def _draw(svg_path, out_dir, *, timeline=None, size: str = "1920x1080", fps: int = FPS, formats=("mp4", "html"), stem: str | None = None,
          progress=None, duration: float | None = None) -> dict:
    """The draw page, its frames and the MP4 (and a GIF when asked), read back by the output lint."""
    svg_path, out_dir = Path(svg_path), Path(out_dir)
    if size not in SIZES:
        raise DrawError(f"size {size} is not one of {', '.join(SIZES)}")
    svg_text = svg_path.read_text(encoding="utf-8")
    cfg = load_draw(timeline)
    if duration:
        cfg["duration"] = float(duration)
        cfg = load_draw({"draw": cfg})
    stem = stem or svg_path.stem
    out_dir.mkdir(parents=True, exist_ok=True)
    meta = accreditation(svg_text)
    rep = {"files": [], "findings": [], "notes": [], "draw": {k: cfg[k] for k in ("duration", "hold", "pen", "speed_up")}}
    W, H = SIZES[size]
    if "html" in formats:
        hp = out_dir / f"{stem}_draw.html"
        hp.write_text(page_html(svg_text, cfg, meta["title"], (W, H)), encoding="utf-8")
        rep["files"].append({"path": str(hp), "bytes": hp.stat().st_size})
    if "mp4" in formats or "gif" in formats:
        with tempfile.TemporaryDirectory() as td:
            cp = Path(td) / "capture.html"
            cp.write_text(page_html(svg_text, cfg, meta["title"], (W, H), capture=True), encoding="utf-8")
            fdir = out_dir / ".frames" / size
            cap = capture(cp, fdir, (W, H), cfg["duration"], fps, progress)
        rep["capture"] = {k: cap[k] for k in ("frames", "drawn", "seconds")}
        rep["phases"] = cap["info"]["phases"]
        empty = [p["name"] for p in rep["phases"] if not p["units"]]
        if empty:
            rep["notes"].append(f"phases with nothing on this sheet: {', '.join(empty)}")
        if "mp4" in formats:
            mp = out_dir / f"{stem}_draw_{W}x{H}.mp4"
            m = encode(fdir, mp, fps, meta)
            rep["files"].append(m)
            # (5.24.0: the MP4 is read back by the shared finish in draw(), through the ledger: a check that cannot run is MAP-RUN-005)
        if "gif" in formats:
            from PIL import Image
            fr = sorted(fdir.glob("f*.png"))[:: max(1, fps // 10)]
            ims = [Image.open(f).convert("RGB").resize((W // 2, H // 2)) for f in fr]
            gp = out_dir / f"{stem}_draw_{W // 2}x{H // 2}.gif"
            ims[0].save(gp, save_all=True, append_images=ims[1:], duration=100, loop=0, comment=meta.get("comment", "").encode("utf-8"))
            rep["files"].append({"path": str(gp), "bytes": gp.stat().st_size})
    rep["ok"] = not any(f.get("severity") == "BLOCK" for f in rep["findings"])
    return rep


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("svg")
    ap.add_argument("--out", required=True)
    ap.add_argument("--timeline")
    ap.add_argument("--duration", type=float)
    ap.add_argument("--size", default="1920x1080")
    ap.add_argument("--fps", type=int, default=FPS)
    ap.add_argument("--formats", default="mp4,html")
    ap.add_argument("--stem")
    import made
    made.add_digest_flag(ap)
    a = ap.parse_args(argv)
    try:
        rep = draw(a.svg, a.out, timeline=a.timeline, size=a.size, fps=a.fps, formats=[x.strip() for x in a.formats.split(",") if x.strip()],
                   stem=a.stem, duration=a.duration, progress=lambda i, n: print(f"frame {i}/{n}", file=sys.stderr, flush=True))
    except DrawError as ex:
        print(json.dumps({"ok": False, "findings": [{"id": "MAP-OUT-040", "severity": "BLOCK", "message": str(ex)}]}, indent=2))
        return gc.EXIT_USAGE
    made.say(rep, rep.get("_record"), digest=a.digest)
    return 0 if rep["ok"] else gc.EXIT_LINT


if __name__ == "__main__":
    sys.exit(main())
