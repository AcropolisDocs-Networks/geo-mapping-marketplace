#!/usr/bin/env python3
"""web_layout_check: the web map page's frame checked in a headless browser (1.1.0).

    python3 web_layout_check.py page.html [--out DIR] [--json]

The page is opened at 1440x900, 1024x768 and 390x844 (the last as a touch screen) with the Chromium the build already uses for fallback
pictures. In each state (panel open; panel collapsed; each story chapter; playing; the phone's sheet at peek, half and full) every frame
element's box is measured, and:

  MAP-WEB-034 BLOCK  a frame element covers the credits corner or a provider logo: the element found at each corner of the credits box
                     (and of the logo) must be the credits box (the logo) itself
  MAP-WEB-035 WARN   two frame elements overlap (rail, dock, brand chip, credits, logo, title chip, caption card, floating legend, scale bar)
  MAP-WEB-033 WARN   the credits text is under 11 px, or under 4.5:1 on its own ground (its ground mixed over the map's background)
  MAP-WEB-038 WARN   the active story card is more than 40 percent empty
  MAP-WEB-039 WARN   the map is under 75 percent of a 1440 x 900 window with the panel open, or under 60 percent of a phone at the sheet's peek
  MAP-WEB-040 WARN   a frame control is under 32 px on a desktop or 44 px on the touch screen
  MAP-WEB-051 BLOCK  the page never becomes ready: its script stopped, so a reader sees no map (WARN: ready, but its script raised an error)

It writes layout_report.json and one screenshot per size and state into --out. Without Playwright and Chromium the check is skipped with a
note (a SOFT dependency, like the fallback picture). It never fetches: a page's tile requests are answered empty.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import gmap_common as gc  # noqa: E402
import limits  # noqa: E402

SIZES = [(1440, 900, "desktop"), (1024, 768, "desktop-small"), (390, 844, "phone")]
# 5.24.0 (spec one-contract W5; audit L-13): the numbers a page is measured against are data/limits.yaml's (they were literals here and in
# web_lint's reading of the same credits)
CREDITS_MIN_PX = limits.get("credits_min_px", "web")
CREDITS_CONTRAST_MIN = limits.get("text_contrast_min", "web")
TARGET_MIN_PX = limits.get("target_min_px", "web")
TOUCH_TARGET_MIN_PX = limits.get("touch_target_min_px", "web")
MAP_SHARE_MIN_PCT = limits.get("map_share_min_pct", "web")
PHONE_MAP_SHARE_MIN_PCT = limits.get("phone_map_share_min_pct", "web")
FRAME = {"rail": "#gm-rail", "dock": "#gm-time.gm-dock-map", "brand": "#gm-brand", "credits": "#gm-credits", "logo": "#gm-wordmark:not([hidden])",
         "chip": ".gm-chipbar", "caption": "#gm-caption.gm-has", "flegend": "#gm-flegend:not([hidden])",
         "scale": ".maplibregl-ctrl-bottom-left .maplibregl-ctrl-scale, .leaflet-bottom.leaflet-left .leaflet-control-scale"}
COVER_SAFE = {"credits", "logo"}

JS_MEASURE = """(frame) => {
  const out = {boxes: {}, credits: null, logo: null, targets: [], card: null};
  const vis = (el) => { if (!el) return false; const s = getComputedStyle(el); if (s.display === 'none' || s.visibility === 'hidden') return false;
                        const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
  for (const [k, sel] of Object.entries(frame)) {
    const el = document.querySelector(sel);
    if (vis(el)) { const r = el.getBoundingClientRect(); out.boxes[k] = [r.left, r.top, r.right, r.bottom]; }
  }
  const stage = document.getElementById('gm-stage');
  const sr = stage ? stage.getBoundingClientRect() : null;
  out.stage = sr ? [sr.left, sr.top, sr.right, sr.bottom] : null;
  out.window = [innerWidth, innerHeight];
  const corners = (el) => {
    if (!vis(el)) return null;
    // 5.24.5 (run 13, item 37): a rounded corner is not part of the box; a point 1 px in from it lies outside the credits and hit the map's
    // own SVG behind them (MAP-WEB-034 on a page that was fine). Each corner is tested its radius in from the edge
    const cs = getComputedStyle(el), rad = (p) => Math.max(1, Math.ceil((parseFloat(cs[p]) || 0) * 0.3) + 1);
    const tl = rad('borderTopLeftRadius'), tr = rad('borderTopRightRadius'), bl = rad('borderBottomLeftRadius'), br = rad('borderBottomRightRadius');
    const r = el.getBoundingClientRect(), pts = [[r.left + tl, r.top + tl], [r.right - tr, r.top + tr], [r.left + bl, r.bottom - bl], [r.right - br, r.bottom - br]];
    return pts.map(([x, y]) => { const hit = document.elementFromPoint(x, y); return !!hit && (hit === el || el.contains(hit)) ? null : (hit ? (hit.id || hit.className || hit.tagName) : 'outside'); });
  };
  const cr = document.getElementById('gm-credits');
  out.credits = corners(cr);
  out.logo = corners(document.querySelector('#gm-wordmark:not([hidden])'));
  if (vis(cr)) {
    const s = getComputedStyle(cr), li = cr.querySelector('.gm-cr') || cr;
    out.credits_style = {color: getComputedStyle(li).color, bg: s.backgroundColor, ground: stage ? getComputedStyle(stage).backgroundColor : 'rgb(255,255,255)',
                         size: parseFloat(getComputedStyle(li).fontSize)};
  }
  document.querySelectorAll('#gm-root button, #gm-root select, #gm-root summary').forEach((b) => {
    if (!vis(b) || b.closest('.gm-sr') || b.closest('[hidden]') || b.closest('.maplibregl-popup, .leaflet-popup, .gm-chapter, .gm-lg ul')) return;
    if (b.closest('#gm-tools-menu') || b.closest('#gm-help') || b.closest('#gm-cr-pop')) return;
    const r = b.getBoundingClientRect();
    if (r.bottom < 0 || r.top > innerHeight || r.right < 0 || r.left > innerWidth) return;
    out.targets.push({id: b.id || b.className || b.tagName, w: Math.round(r.width), h: Math.round(r.height)});
  });
  const card = document.querySelector('.gm-chapter.gm-active');
  if (vis(card)) {
    let used = 0; for (const c of card.children) { if (vis(c)) used += c.getBoundingClientRect().height; }
    const r = card.getBoundingClientRect(); out.card = {h: r.height, used: used + 24};
  }
  return out;
}"""


def finding(fid: str, sev: str, message: str, detail=None) -> dict:
    return {"id": fid, "severity": sev, "message": message, "detail": detail}


def _rgb(s: str) -> tuple:
    """rgb(), rgba() or color(srgb r g b / a) as 0-1 floats (Chromium reports color-mix() results in the last form)."""
    import re
    s = s or ""
    v = [float(x) for x in re.findall(r"[\d.]+", s.replace("srgb", ""))]
    if len(v) < 3:
        return (1.0, 1.0, 1.0, 1.0)
    if s.strip().startswith("color("):
        return (v[0], v[1], v[2], v[3] if len(v) > 3 else 1.0)
    return (v[0] / 255, v[1] / 255, v[2] / 255, v[3] if len(v) > 3 else 1.0)


def _lum(c) -> float:
    f = [x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4 for x in c[:3]]
    return 0.2126 * f[0] + 0.7152 * f[1] + 0.0722 * f[2]


def contrast(fg: str, bg: str, ground: str) -> float:
    b, g, f = _rgb(bg), _rgb(ground), _rgb(fg)
    mix = tuple(b[i] * b[3] + g[i] * (1 - b[3]) for i in range(3))
    la, lb = _lum(f), _lum(mix)
    return round((max(la, lb) + 0.05) / (min(la, lb) + 0.05), 2)


def _overlap(a, b) -> bool:
    return a[0] < b[2] - 1 and b[0] < a[2] - 1 and a[1] < b[3] - 1 and b[1] < a[3] - 1


def judge(m: dict, *, size: str, state: str, touch: bool) -> list[dict]:
    """The findings of one measured state."""
    fs = []
    where = f"{size}, {state}"
    for what in ("credits", "logo"):
        hits = [h for h in (m.get(what) or []) if h]
        if hits:
            fs.append(finding("MAP-WEB-034", "BLOCK", f"{where}: the {'credits corner' if what == 'credits' else 'provider logo'} is covered by {hits[0]}", hits))
    keys = sorted(m["boxes"])
    for i, a in enumerate(keys):
        for b in keys[i + 1:]:
            if not _overlap(m["boxes"][a], m["boxes"][b]) or {a, b} == {"chip", "caption"}:
                continue
            if {a, b} & COVER_SAFE:
                fs.append(finding("MAP-WEB-034", "BLOCK", f"{where}: {a} and {b} overlap: nothing may lie over the credits or a provider logo", [a, b]))
            else:
                fs.append(finding("MAP-WEB-035", "WARN", f"{where}: {a} and {b} overlap", [a, b]))
    cs = m.get("credits_style")
    if cs:
        c = contrast(cs["color"], cs["bg"], cs["ground"])
        if cs["size"] < CREDITS_MIN_PX or c < CREDITS_CONTRAST_MIN:
            fs.append(finding("MAP-WEB-033", "WARN", f"{where}: the credits are {cs['size']:g} px at {c}:1 on their ground ({CREDITS_MIN_PX:g} px and "
                                                     f"{CREDITS_CONTRAST_MIN:g}:1 at least)", {"size": cs["size"], "contrast": c}))
    if m.get("stage"):
        st, (W, H) = m["stage"], m["window"]
        share = max(0.0, (st[2] - st[0]) * (st[3] - st[1])) / (W * H)
        m["map_share"] = round(share, 3)
        if size == "desktop" and state == "panel open" and share < MAP_SHARE_MIN_PCT / 100.0:
            fs.append(finding("MAP-WEB-039", "WARN", f"{where}: the map is {share:.0%} of the window ({MAP_SHARE_MIN_PCT:g}% at least)", share))
        if size == "phone" and state == "sheet peek" and share < PHONE_MAP_SHARE_MIN_PCT / 100.0:
            fs.append(finding("MAP-WEB-039", "WARN", f"{where}: the map is {share:.0%} of the screen at the sheet's peek ({PHONE_MAP_SHARE_MIN_PCT:g}% at least)", share))
    least = int(TOUCH_TARGET_MIN_PX if touch else TARGET_MIN_PX)
    small = [t for t in m.get("targets") or [] if min(t["w"], t["h"]) < least - 0.5]
    if small:
        fs.append(finding("MAP-WEB-040", "WARN", f"{where}: {len(small)} control(s) under {least} px: " + ", ".join(f"{t['id']} {t['w']}x{t['h']}" for t in small[:5]), small[:10]))
    card = m.get("card")
    if card and card["h"] > 0 and (card["h"] - card["used"]) / card["h"] > 0.40:
        fs.append(finding("MAP-WEB-038", "WARN", f"{where}: the active story card is {(card['h'] - card['used']) / card['h']:.0%} empty", card))
    return fs


# 5.29.0 (MAP-INV-701): the ground alone, as the page draws it at one zoom, against the page's own outlines: [[x, y, "land" colour asked for]] on a grid
# of points that stand clear of every coast. A shape can be drawn inside out at one zoom only; nothing but the drawn picture shows it.
JS_GROUND = """() => {
  const m = window.gmapMap; if (!m || !m.getStyle) return null;
  const st = m.getStyle(), z = m.getZoom(), W = m.getCanvas().clientWidth, H = m.getCanvas().clientHeight, fills = [];
  let bg = null;
  for (const l of st.layers) {
    const keep = (l.metadata || {})['gm:role'] === 'bundled' && (l.type === 'fill' || l.type === 'background');
    const vis = (l.layout || {}).visibility !== 'none' && z >= (l.minzoom || 0) && z < (l.maxzoom || 25);
    if (!keep) { m.setLayoutProperty(l.id, 'visibility', 'none'); continue; }
    if (l.type === 'background') { bg = l.paint['background-color']; continue; }
    if (!vis) continue;
    const d = (st.sources[l.source] || {}).data, c = (l.paint || {})['fill-color'], o = (l.paint || {})['fill-opacity'];
    if (typeof c !== 'string' || !d || !d.features || (o != null && o !== 1)) return null;
    const polys = [];
    for (const f of d.features) { const g = f.geometry || {}; for (const p of g.type === 'Polygon' ? [g.coordinates] : g.type === 'MultiPolygon' ? g.coordinates : []) {
      let x0 = 1e9, y0 = 1e9, x1 = -1e9, y1 = -1e9;
      for (const q of p[0]) { if (q[0] < x0) x0 = q[0]; if (q[0] > x1) x1 = q[0]; if (q[1] < y0) y0 = q[1]; if (q[1] > y1) y1 = q[1]; }
      polys.push([x0, y0, x1, y1, p]); } }
    fills.push([c, polys]);
  }
  if (!fills.length) return null;
  const inside = (x, y, rings) => { let odd = false; for (const r of rings) for (let i = 0, j = r.length - 1; i < r.length; j = i++) {
    const a = r[i], b = r[j]; if ((a[1] > y) !== (b[1] > y) && x < (b[0] - a[0]) * (y - a[1]) / (b[1] - a[1]) + a[0]) odd = !odd; } return odd; };
  const at = (px, py) => { const q = m.unproject([px, py]), s = m.project(q); let c = bg;
    if (Math.abs(s.x - px) + Math.abs(s.y - py) > 2) return null;                      // beside the globe, or over the horizon, there is no ground
    for (const [col, polys] of fills) for (const p of polys)
    if (q.lng >= p[0] && q.lng <= p[2] && q.lat >= p[1] && q.lat <= p[3] && inside(q.lng, q.lat, p[4])) { c = col; break; } return c; };
  const out = [], G = 6;
  for (let i = 1; i < 16; i++) for (let j = 1; j < 10; j++) { const x = Math.round(W * i / 16), y = Math.round(H * j / 10), c = at(x, y);
    if (c !== null && [[G, 0], [-G, 0], [0, G], [0, -G]].every(d => at(x + d[0], y + d[1]) === c)) out.push([x, y, c]); }
  const r = m.getCanvas().getBoundingClientRect();
  return { zoom: z, at: out, left: r.left, top: r.top };
}"""
IDLE = ("(cap) => new Promise(res => { const P = window.gmapPage; if (!P || !P.idle) return res(false); const t = setTimeout(() => res(false), cap);"
        " try { P.idle(() => { clearTimeout(t); res(true); }); } catch (e) { clearTimeout(t); res(false); } })")


def ground_drawn(pg, cap_ms: int = 8000) -> list[dict]:
    """[{zoom, of, wrong: [[x, y]]}] at the opening view and two closer zooms: where the ground is not the colour its own outlines say. The page is spent
    after it (its other layers are off)."""
    import io

    from PIL import Image, ImageColor
    out = []
    pg.add_style_tag(content="body *{visibility:hidden!important}canvas.maplibregl-canvas{visibility:visible!important}")      # a picture of the ground, not of a caption over it
    for step in (0, 2, 2):
        if step:
            pg.evaluate(f"window.gmapMap && window.gmapMap.jumpTo && window.gmapMap.jumpTo({{zoom: window.gmapMap.getZoom() + {step}}})")
            pg.evaluate(IDLE, cap_ms)
        got = pg.evaluate(JS_GROUND)
        if not got:
            break
        pg.evaluate(IDLE, cap_ms)
        pic = Image.open(io.BytesIO(pg.locator("canvas.maplibregl-canvas").screenshot())).convert("RGB")
        wrong = [[x, y] for x, y, c in got["at"] if x < pic.width and y < pic.height and max(abs(a - b) for a, b in zip(pic.getpixel((x, y)), ImageColor.getrgb(c)[:3], strict=True)) > GROUND_OFF]
        out.append({"zoom": round(got["zoom"] + 1, 1), "of": len(got["at"]), "wrong": wrong})
    return out


GROUND_OFF = int(limits.get("page_ground_off_max"))   # how far a pixel of the ground may be from its colour, of 255


def available() -> str | None:
    try:
        import playwright  # noqa: F401
    except ImportError:
        return "Playwright is not installed"
    return None


def wait_ready(pg, errs: list, timeout_ms: int, *, grace_ms: int = 4000) -> bool:
    """True once the page says it is ready; False when it has not by `timeout_ms`, or by `grace_ms` after its script raised an error."""
    left, since = int(timeout_ms), None
    while left > 0:
        if pg.query_selector("#gm-root.gm-ready"):
            return True
        if errs:
            since = left if since is None else since
            if since - left >= grace_ms:
                return False
        pg.wait_for_timeout(250)
        left -= 250
    return False


ARGS = ["--use-angle=swiftshader", "--enable-unsafe-swiftshader"]


def _at_size(br, page: Path, out_dir: Path | None, screenshots: bool, timeout_ms: int, w: int, h: int, size: str) -> dict:
    """The page measured at one window size -> {findings, sizes, seen, popups?, ground?, stopped?}."""
    out: dict = {"findings": [], "sizes": [], "seen": []}
    touch = size == "phone"
    ctx = br.new_context(viewport={"width": w, "height": h}, device_scale_factor=1, has_touch=touch, is_mobile=touch)
    ctx.route("**/*", lambda r: r.continue_() if r.request.url.startswith(("file:", "data:", "blob:")) else r.fulfill(status=204, body=b""))
    pg = ctx.new_page()
    errs: list[str] = []
    pg.on("pageerror", lambda e, errs=errs: errs.append(str(e).splitlines()[0][:200] if str(e) else "an error with no message"))
    pg.goto(page.as_uri())
    if not wait_ready(pg, errs, timeout_ms):
        # a page whose script stopped never becomes ready. The check waited the full 90 s, then filed an
        # INFO "could not run", and a blank map went out as 0 BLOCK
        said = f"its script stopped: {errs[0]}" if errs else f"it was not ready after {timeout_ms / 1000:.0f} s"
        out["findings"].append(finding("MAP-WEB-051", "BLOCK", f"the page does not work in a browser ({said}); a reader sees no map"))
        ctx.close()
        out["sizes"].append({"size": size, "width": w, "height": h, "states": []})
        return {**out, "stopped": True}
    pg.wait_for_timeout(800)
    try:                                     # the map drawn whole before it is photographed
        pg.evaluate(IDLE, min(int(timeout_ms), 15000))
    except Exception:  # noqa: BLE001 - measured as it stands
        pass
    try:                                     # 5.27.0: the page's own account of what it shows, at its opening view (invariants.py)
        out["seen"].append({"size": size, "state": pg.evaluate("window.__gmap ? window.__gmap.state() : null")})
    except Exception:  # noqa: BLE001 - a page of an earlier edition has none
        pass
    states = []

    def snap(state):
        m = pg.evaluate(JS_MEASURE, FRAME)
        out["findings"] += judge(m, size=size, state=state, touch=touch)
        shot = None
        if out_dir and screenshots:
            shot = f"layout_{size}_{state.replace(' ', '-')}.png"
            pg.screenshot(path=str(out_dir / shot))
        states.append({"state": state, "boxes": m["boxes"], "map_share": m.get("map_share"), "targets": m.get("targets") or [], "screenshot": shot})
    has_panel = pg.evaluate("!!document.getElementById('gm-panel')")
    if touch:
        snap("sheet peek")
        if has_panel:
            for s in ("half", "full"):
                pg.click("#gm-handle")
                pg.wait_for_timeout(500)
                snap(f"sheet {s}")
            pg.click("#gm-handle")
            pg.wait_for_timeout(400)
    else:
        snap("panel open" if has_panel else "no panel")
        n = pg.evaluate("(window.gmapPage && window.gmapPage.story) ? JSON.parse(document.getElementById('gmap-config').textContent).story.chapters.length : 0")
        for i in range(1, n):
            pg.evaluate(f"window.gmapPage.story.go({i})")
            pg.wait_for_timeout(400)
            snap(f"chapter {i + 1}")
        if pg.evaluate("!!document.getElementById('gm-time-play')"):
            pg.click("#gm-time-play")
            pg.wait_for_timeout(600)
            snap("playing")
            pg.click("#gm-time-play")
        if has_panel:
            pg.keyboard.press("[")
            pg.wait_for_timeout(600)
            snap("panel collapsed")
        try:                                 # what a click answers, and the ground at closer zooms (MAP-INV-701, 702)
            out["popups"] = pg.evaluate("window.__gmap && window.__gmap.answers ? window.__gmap.answers() : []")
            out["ground"] = ground_drawn(pg)
        except Exception:  # noqa: BLE001 - not measured
            pass
    if errs:
        out["findings"].append(finding("MAP-WEB-051", "WARN", f"the page's script raised an error in a browser: {errs[0]}"))
    out["sizes"].append({"size": size, "width": w, "height": h, "states": states})
    ctx.close()
    return out


def check(page: Path, out_dir: Path | None = None, *, screenshots: bool = True, timeout_ms: int = 90_000) -> dict:
    """-> {"findings": [...], "report": {...}, "skipped": reason or None}"""
    why = available()
    if why:
        return {"findings": [finding("MAP-WEB-039", "INFO", f"the layout check was skipped ({why}); the page is not measured in a browser")], "report": {}, "skipped": why}
    from playwright.sync_api import sync_playwright
    page = Path(page).resolve()
    if out_dir:
        out_dir.mkdir(parents=True, exist_ok=True)
    rep: dict = {"page": page.name, "sizes": []}
    fs: list[dict] = []
    seen = set()

    def take(got: dict) -> bool:
        """One size's answer into the report; True where the page stopped, so no other size is worth opening."""
        for f in got["findings"]:
            if (k := (f["id"], f["message"])) not in seen:
                seen.add(k)
                fs.append(f)
        rep["sizes"] += got["sizes"]
        if got["seen"]:
            rep.setdefault("seen", []).extend(got["seen"])
        rep.update({k: got[k] for k in ("popups", "ground") if k in got})
        return bool(got.get("stopped"))

    def alone(one) -> dict:
        with sync_playwright() as pw:
            br = gc.launch_chromium(pw, args=ARGS)
            try:
                return _at_size(br, page, out_dir, screenshots, timeout_ms, *one)
            finally:
                br.close()
    try:
        if '"view3d"' in page.read_text(encoding="utf-8", errors="replace"):
            # a tilted page with no graphics card takes a minute and a half a window, most of it waiting: a browser each, side by side
            from concurrent.futures import ThreadPoolExecutor
            with ThreadPoolExecutor(len(SIZES)) as ex:
                for got in ex.map(alone, SIZES):
                    if take(got):
                        break
        else:
            with sync_playwright() as pw:
                br = gc.launch_chromium(pw, args=ARGS)
                for one in SIZES:
                    if take(_at_size(br, page, out_dir, screenshots, timeout_ms, *one)):
                        break
                br.close()
    except Exception as ex:  # noqa: BLE001 - a page the browser cannot open is reported, never a crash of the build
        return {"findings": [finding("MAP-WEB-039", "INFO", f"the layout check could not run ({str(ex).splitlines()[0][:160]})")], "report": rep, "skipped": str(ex)[:200]}
    rep["findings"] = fs
    if out_dir:
        (out_dir / "layout_report.json").write_text(json.dumps(rep, indent=2), encoding="utf-8")
    return {"findings": fs, "report": rep, "skipped": None}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("page")
    ap.add_argument("--out")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    r = check(Path(a.page), Path(a.out) if a.out else None)
    if a.json:
        print(json.dumps(r, indent=2, default=str))
    else:
        for f in r["findings"]:
            print(f"{f['severity']:5} {f['id']} {f['message']}")
        print(f"{len(r['findings'])} finding(s)" + (f"; skipped: {r['skipped']}" if r["skipped"] else ""))
    return 3 if any(f["severity"] == "BLOCK" for f in r["findings"]) else 0


if __name__ == "__main__":
    sys.exit(main())
