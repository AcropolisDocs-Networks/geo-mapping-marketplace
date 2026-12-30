/* gmap web map page: what both engines share about a view. The opening window of a map of any size, the strength of its marks on a small
   screen, and which names a reader cannot read whole. No map library and no network calls here: numbers in, numbers out.
   Zoom numbers are the page's own (256-pixel tiles). */
(function () {
  "use strict";
  var GROUP = 26, MARK = 5, PHONE = 640, PHONE_MARGIN = 12, FULL = 900, LEAST = 0.6, STEPS = 3, NEAR_OUT = 0.3, STRIP = 0.5;

  function mercY(lat) { var s = Math.sin(Math.max(-85.0511, Math.min(85.0511, lat)) * Math.PI / 180); return 0.5 - Math.log((1 + s) / (1 - s)) / (4 * Math.PI); }
  function latOf(y) { return (2 * Math.atan(Math.exp((0.5 - y) * 2 * Math.PI)) - Math.PI / 2) * 180 / Math.PI; }

  // How much of the map's foot the phone's sheet covers now: none when the map ends where the sheet begins.
  function sheet(el) {
    var p = el.clientWidth < PHONE ? document.getElementById("gm-panel") : null;
    if (!p || p.offsetParent === null) return 0;
    return Math.max(0, Math.min(el.clientHeight / 2, el.getBoundingClientRect().bottom - p.getBoundingClientRect().top));
  }

  // What lies over the map while the page opens: {top, right, bottom, left} in pixels, with the margin. A phone's sheet and small key are
  // counted, and on a wider page a credit line that runs across the map's foot.
  // `more` is what the page itself keeps free (a drawer over the map).
  function room(el, cfg, more) {
    var w = el.clientWidth || 800, h = el.clientHeight || 600, phone = w < PHONE;
    var pad = phone ? Math.max(PHONE_MARGIN, Math.min(cfg.padding, Math.round(0.04 * Math.min(w, h)))) : cfg.padding;
    var out = { top: pad, right: pad, bottom: pad, left: pad, phone: phone, w: w, h: h };
    if (phone) {
      var k = document.querySelector(".gm-minikey");
      if (k && k.offsetParent !== null) out.top += k.offsetTop + k.offsetHeight + 4;
      out.bottom += sheet(el);
      var rail = document.getElementById("gm-rail");      // the buttons stand over the ground at the right: the map keeps to the left of them where it has room
      if (rail && rail.offsetParent !== null) out.rail = Math.max(0, el.getBoundingClientRect().right - rail.getBoundingClientRect().left + 4 - pad);
      out.lies = over(el, "#gm-rail, #gm-credits");
    } else {
      out.lies = over(el, ".gm-dock-map");                 // the time control stands on the map's foot
      var c = document.getElementById("gm-credits");
      if (c && c.offsetParent !== null) {
        var r = c.getBoundingClientRect(), m = el.getBoundingClientRect();
        if (r.width > 0.3 * m.width && r.bottom >= m.bottom - 2) out.bottom += Math.round(r.height) + 4;
      }
    }
    if (more) ["top", "right", "bottom", "left"].forEach(function (s) { out[s] += more[s] || 0; });
    return out;
  }

  // The view that holds a box [west, south, east, north] whole and as large as it goes in the part of the map that nothing lies over.
  function opening(box, room, zooms) {
    api.asked = box.slice();
    var x0 = (box[0] + 180) / 360, x1 = (box[2] + 180) / 360, y0 = mercY(box[3]), y1 = mercY(box[1]);
    var aw = Math.max(40, room.w - room.left - room.right), ah = Math.max(40, room.h - room.top - room.bottom);
    var z = Math.log2(Math.min(aw / (256 * Math.max(x1 - x0, 1e-9)), ah / (256 * Math.max(y1 - y0, 1e-9))));
    z = Math.max(zooms[0], Math.min(zooms[1], z));
    var px = 256 * Math.pow(2, z), aside = Math.max(0, Math.min(room.rail || 0, (aw - px * (x1 - x0)) / 2));
    // a page that may not zoom out so far keeps the box on the screen before it keeps it clear of what lies over the map
    function within(by, free) { free = Math.max(0, free / 2 - PHONE_MARGIN); return Math.max(-free, Math.min(free, by)); }
    var cx = (x0 + x1) / 2 + within((room.right - room.left) / 2 + aside, room.w - px * (x1 - x0)) / px;
    var cy = (y0 + y1) / 2 + within((room.bottom - room.top) / 2, room.h - px * (y1 - y0)) / px;
    return { zoom: z, center: [cx * 360 - 180, latOf(cy)] };
  }

  // A phone opens nearer to a wide map whose data is a strip across its middle: on the part that holds nearly all of it (cfg.phoneBounds). The
  // home button shows the whole of it.
  function first(cfg, room, l) {
    var p = cfg.phoneBounds, b = l.box;
    if (!p || !room.phone || api.whole) return l;
    var wide = (b[2] - b[0]) / 360, high = mercY(b[1]) - mercY(b[3]), aw = room.w - room.left - room.right, ah = room.h - room.top - room.bottom;
    return high / wide * aw < STRIP * ah ? { box: p, label: 0 } : l;
  }

  // A point's name runs to the right of it: a labelled point near the box's right edge asks for that much more margin there, and one just
  // past the box (a peak at the window's edge) is taken into it.
  function withLabels(cfg, data, box) {
    var dw = box[2] - box[0], o = box.slice(), longest = 0;
    (cfg.featureLabels || []).forEach(function (fl) {
      ((data[fl.layer] || {}).features || []).forEach(function (f) {
        var g = f.geometry, v = (f.properties || {})[fl.field];
        if (!g || g.type !== "Point" || v == null) return;
        var x = g.coordinates[0], y = g.coordinates[1];
        if (x >= box[2] - 0.1 * dw && x <= box[2] + 0.15 * dw) longest = Math.max(longest, 6.4 * String(v).length + 14);
        if (y < box[1] || y > box[3]) return;
        if (x > box[2] && x <= box[2] + 0.15 * dw) o[2] = Math.max(o[2], x);
        if (x < box[0] && x >= box[0] - 0.15 * dw) o[0] = Math.min(o[0], x);
      });
    });
    return { box: o, label: Math.min(longest, 180) };
  }

  // The opening view's room beside its box: a name at the right edge, and at every edge the circle that stands on it (half of it was cut off).
  function clear(r, cfg, data, box, name) {
    var dw = box[2] - box[0], y0 = mercY(box[3]), dh = mercY(box[1]) - y0, k = marks(r.w, 0, 0), by = { left: 0, right: name || 0, top: 0, bottom: 0 };
    function stands(x, y, px) {                            // what of a circle reaches past the margin there is; x and y in shares of the box
      if (x < 0 || x > 1 || y < 0 || y > 1) return;
      by.left = Math.max(by.left, px - x * r.w - r.left); by.right = Math.max(by.right, px - (1 - x) * r.w - r.right);
      by.top = Math.max(by.top, px - y * r.h - r.top); by.bottom = Math.max(by.bottom, px - (1 - y) * r.h - r.bottom);
    }
    var gathered = {};                                     // points under numbered circles: the circle's room, and its step aside for one of another class
    (cfg.layers || []).forEach(function (d) {
      if (!d.cluster || d.kind !== "point") return;
      gathered[d.id] = 1;
      if (!((data[d.id] || {}).features || []).length) { stands(0, 0.5, GROUP); stands(1, 0.5, GROUP); }       // its points come in tiles: they may stand on either side
    });
    Object.keys(data || {}).forEach(function (id) {
      ((data[id] || {}).features || []).forEach(function (f) {
        var g = f.geometry, px = gathered[id] ? GROUP : ((f.properties || {})._r || 0) * k;
        if (px && g && g.type === "Point") stands((g.coordinates[0] - box[0]) / dw, (mercY(g.coordinates[1]) - y0) / dh, px);
      });
    });
    ["left", "right", "top", "bottom"].forEach(function (s) { r[s] += Math.min(by[s], 0.2 * (s === "left" || s === "right" ? r.w : r.h)); });
    return aside(r, cfg, box, data);
  }

  // Every corner of a line or an area, or an even choice of them where there are very many.
  function corners(data, areas, see) {
    var step = 1, n = 0;
    function walk(c, f) { if (typeof c[0] === "number") f(c); else for (var i = 0; i < c.length; i++) walk(c[i], f); }
    var geoms = [];
    Object.keys(areas).forEach(function (id) { ((data[id] || {}).features || []).forEach(function (f) { if (f.geometry && f.geometry.coordinates) geoms.push(f.geometry.coordinates); }); });
    geoms.forEach(function (c) { walk(c, function () { n++; }); });
    step = Math.max(1, Math.ceil(n / 20000)); n = 0;
    geoms.forEach(function (c) { walk(c, function (p) { if (n++ % step === 0) see(p); }); });
  }

  // On a phone the buttons and the credits lie over the ground, on a wide page the time control. Where a mark of the opening view would stand under one of
  // them, or an area under one that lies along the map's foot, the map gives up that strip.
  function aside(r, cfg, box, data) {
    if ((cfg.featureLabels || []).some(function (fl) { return ((data[fl.layer] || {}).features || []).length; })) r.rail = 0;      // its names may run to the left edge: it moves only for a mark
    var plain = {}, areas = {};                            // a layer of one size says no radius on its points
    (cfg.layers || []).forEach(function (d) { if ((d.kind === "polygon" || d.kind === "line") && !d.context) areas[d.id] = 1; });
    (cfg.layers || []).forEach(function (d) { if (d.kind === "point" && !d.context) plain[d.id] = MARK; });
    (r.lies || []).forEach(function (t) {
      var v = opening(box, r, [0, 22]), px = 256 * Math.pow(2, v.zoom), x0 = r.w / 2 - (v.center[0] + 180) / 360 * px, y0 = r.h / 2 - mercY(v.center[1]) * px;
      var under = Object.keys(data || {}).some(function (id) {
        return ((data[id] || {}).features || []).some(function (f) {
          var g = f.geometry, m = (f.properties || {})._r || plain[id];
          if (!m || !g || g.type !== "Point") return false;
          var c = g.coordinates, x = x0 + (c[0] + 180) / 360 * px, y = y0 + mercY(c[1]) * px;
          return c[0] >= box[0] && c[0] <= box[2] && c[1] >= box[1] && c[1] <= box[3] && x + m > t.left && x - m < t.right && y + m > t.top && y - m < t.bottom;
        });
      });
      if (!under && t.right - t.left > t.bottom - t.top) corners(data || {}, areas, function (c) {
        var x = x0 + (c[0] + 180) / 360 * px, y = y0 + mercY(c[1]) * px;
        if (c[0] >= box[0] && c[0] <= box[2] && c[1] >= box[1] && c[1] <= box[3] && x > t.left && x < t.right && y > t.top && y < t.bottom) under = true;
      });
      if (!under) return;
      if (t.bottom - t.top > t.right - t.left) { r.right += Math.max(0, r.w - t.left + MARK - r.right); r.rail = 0; } else r.bottom += Math.max(0, r.h - t.top + MARK - r.bottom);
    });
    return r;
  }

  // Marks are sized for a map FULL pixels wide. On a narrower one they shrink with the ground (never under LEAST), and are back at their full
  // size STEPS zooms closer in, where they stand apart.
  function marks(w, zoom, open) {
    if (!(w < FULL)) return 1;
    var k = Math.max(LEAST, Math.sqrt(w / FULL)), t = Math.max(0, Math.min(1, (zoom - open) / STEPS));
    return k + (1 - k) * t;
  }

  // The boxes that lie over the map, in the map's own pixels.
  function over(el, sel) {
    var m = el.getBoundingClientRect(), out = [];
    [].forEach.call(document.querySelectorAll(sel || "#gm-rail, .gm-chipbar, .gm-caption.gm-has, #gm-flegend, .gm-minikey, #gm-credits, #gm-brand, .gm-dock-map, .gm-cmp-tag, #gm-compare button"), function (e) {
      var r = e.getBoundingClientRect();
      if (r.width && r.height && e.offsetParent !== null) out.push({ left: r.left - m.left - 4, top: r.top - m.top - 4, right: r.right - m.left + 4, bottom: r.bottom - m.top + 4 });
    });
    var h = sheet(el);
    if (h) out.push({ left: 0, top: el.clientHeight - h, right: el.clientWidth, bottom: el.clientHeight });
    if (!sel && window.__gmOver) out = out.concat(window.__gmOver);      // what a video draws over its frames
    return out;
  }
  function cut(b, w, h, boxes) {
    if (b.right < 0 || b.left > w || b.bottom < 0 || b.top > h) return false;
    if (b.left < 0 || b.top < 0 || b.right > w || b.bottom > h) return true;
    return boxes.some(function (t) { return b.left < t.right && t.left < b.right && b.top < t.bottom && t.top < b.bottom; });
  }

  // The ground a view is drawn on (its centre, its size in the map's pixels, the pixels of a whole turn, how many zooms out of the opening view it is). `g` says
  // when a piece of it is: `within` a window that holds the whole view, `past` one that does not, or `near` what was read for the map's own sheet (the opening
  // view and closer, their middle in it: from further out its edge would show).
  function ground(g, lng, lat, w, h, turn, out) {
    function y(d) { return d >= 85 ? 1e6 : d <= -85 ? -1e6 : Math.log(Math.tan(Math.PI / 4 + d * Math.PI / 360)) * 180 / Math.PI; }
    function holds(win, dx, dy) {
      var x = lng + 360 * Math.round(((win[0] + win[2]) / 2 - lng) / 360), v = y(lat);
      return (win[2] - win[0] >= 360 || (x - dx >= win[0] && x + dx <= win[2])) && v - dy >= y(win[1]) && v + dy <= y(win[3]);
    }
    var dx = w * 180 / turn, dy = h * 180 / turn;
    if (g.past) return !holds(g.past, dx, dy);
    if (g.within && !holds(g.within, dx, dy)) return false;
    return !g.near || (out <= NEAR_OUT && holds(g.near, 0, 0));
  }

  // `asked` is the box the page last opened on, for its own state (window.__gmap.state()); null after a view given as a centre and a zoom.
  var api = { room: room, opening: opening, withLabels: withLabels, first: first, whole: false, clear: clear, marks: marks, over: over, cut: cut, ground: ground, asked: null };
  window.gmapView = api;
})();
