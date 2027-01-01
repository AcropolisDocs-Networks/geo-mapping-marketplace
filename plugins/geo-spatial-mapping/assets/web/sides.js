/* AcropolisDocs maps: on which sides of its point a name may stand on a map of lines (5.34.0).
 *
 * A station's name written over another line reads as a stop of that line. For each name of a labelled layer, gmapSides.of says which of its places about the
 * point keep off every line the point is not on; a name with no such place waits for a closer zoom. The lines are the map's own (`off`, webmap.py). */
(function () {
  "use strict";
  var ON = 5, MOST = 40000;                                 // a line this near a point, in pixels, is its own; with more corners than this nothing is weighed

  function parts(g) { return !g ? [] : g.type === "LineString" ? [g.coordinates] : g.type === "MultiLineString" ? g.coordinates : []; }

  // The lines in view as runs of pixels, one list a class of a layer: two directions of one line are one line.
  function lines(data, ids, field, project, w, h) {
    var out = {}, n = 0;
    ids.forEach(function (id) {
      ((data[id] || {}).features || []).forEach(function (f) {
        var p = f.properties || {}, k = id + "|" + (p._c != null ? p._c : p._k != null ? p._k : ""), run = out[k] = out[k] || [];
        parts(f.geometry).forEach(function (c) {
          for (var i = 0, a = null; i < c.length; i++) {
            if (++n > MOST) return;
            var q = project(c[i]), b = [q.x, q.y];
            if (a && Math.max(a[0], b[0]) > -50 && Math.min(a[0], b[0]) < w + 50 && Math.max(a[1], b[1]) > -50 && Math.min(a[1], b[1]) < h + 50) run.push([a[0], a[1], b[0], b[1]]);
            a = b;
          }
        });
      });
    });
    return n > MOST ? null : out;
  }
  function away(s, x, y) {                                  // how far a run of a line passes from a point
    var dx = s[2] - s[0], dy = s[3] - s[1], l = dx * dx + dy * dy, t = l ? Math.max(0, Math.min(1, ((x - s[0]) * dx + (y - s[1]) * dy) / l)) : 0;
    return Math.hypot(s[0] + t * dx - x, s[1] + t * dy - y);
  }
  function crosses(s, b) {                                  // whether it runs through a box
    var t0 = 0, t1 = 1, d = [s[2] - s[0], s[3] - s[1]], lo = [b.left, b.top], hi = [b.right, b.bottom];
    for (var i = 0; i < 2; i++) {
      if (Math.abs(d[i]) < 1e-9) { if (s[i] < lo[i] || s[i] > hi[i]) return false; continue; }
      var a = (lo[i] - s[i]) / d[i], c = (hi[i] - s[i]) / d[i];
      t0 = Math.max(t0, Math.min(a, c)); t1 = Math.min(t1, Math.max(a, c));
      if (t0 > t1) return false;
    }
    return true;
  }
  // The box of a name `wide` by `high` pixels at one of its places: "left" holds the name by its left end, so it stands right of the point.
  function box(at, x, y, wide, high, gap) {
    var lr = /left$/.test(at) ? 1 : /right$/.test(at) ? -1 : 0, tb = /^top/.test(at) ? 1 : /^bottom/.test(at) ? -1 : 0, g = lr && tb ? 0.7 * gap : gap;
    var x0 = lr > 0 ? x + g : lr < 0 ? x - g - wide : x - wide / 2, y0 = tb > 0 ? y + g : tb < 0 ? y - g - high : y - high / 2;
    return { left: x0, top: y0, right: x0 + wide, bottom: y0 + high };
  }
  // Whether a box crosses a line that the point it names is not on.
  function foreign(runs, x, y) {
    var others = Object.keys(runs || {}).filter(function (k) { return !runs[k].some(function (s) { return away(s, x, y) <= ON; }); });
    return function (b) { return others.some(function (k) { return runs[k].some(function (s) { return crosses(s, b); }); }); };
  }
  // {name: [places that keep off the other lines]} for the names that have fewer than all of `places`; null where there is nothing to keep off.
  function of(names, places, runs, size) {
    var out = {};
    if (!runs) return null;
    names.forEach(function (n) {
      var over = foreign(runs, n.x, n.y), free = places.filter(function (at) { return !over(box(at, n.x, n.y, n.wide, size.high, size.gap)); });
      if (free.length < places.length) out[n.words] = out[n.words] ? out[n.words].filter(function (a) { return free.indexOf(a) >= 0; }) : free;
    });
    return out;
  }
  window.gmapSides = { lines: lines, of: of, foreign: foreign, box: box, crosses: crosses };
})();
