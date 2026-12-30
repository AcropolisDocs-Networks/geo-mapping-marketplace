/* gmap web map page: what a reader finds and clicks. One search over every name and word the page carries, one answer to a click whatever
 * lies there, and the thing found or clicked outlined on the map itself, not only named beside it. Engine-neutral: the engines hand over the
 * features under a click (E.hits) and draw the outline (E.mark). Loaded before the controller (page.js), which starts it.
 */
(function () {
  "use strict";
  var MOST = 8;                                   // rows of the list under the search box
  var NEAR = 5, NEAR_TOUCH = 10;                  // how far from a line or a dot a click still means it, in px (touch: a finger's width)
  var OVER = 20;                                  // the features a click answers with at most
  var SMALL = 26;                                 // a thing smaller than this on the screen, in px, is ringed as well as outlined

  function own(f) { return !(f.properties && f.properties._pe); }

  // ---- shapes: the middle of a thing lies on the thing
  function parts(g) {
    if (!g) return [];
    if (g.type === "GeometryCollection") return g.geometries.reduce(function (a, x) { return a.concat(parts(x)); }, []);
    if (g.type.indexOf("Multi") === 0) return g.coordinates.map(function (c) { return { type: g.type.slice(5), coordinates: c }; });
    return [g];
  }
  function box(g, b) {
    b = b || [Infinity, Infinity, -Infinity, -Infinity];
    (function walk(c) {
      if (typeof c[0] === "number") { b[0] = Math.min(b[0], c[0]); b[1] = Math.min(b[1], c[1]); b[2] = Math.max(b[2], c[0]); b[3] = Math.max(b[3], c[1]); } else c.forEach(walk);
    })(g.type === "GeometryCollection" ? g.geometries.map(function (x) { return x.coordinates; }) : g.coordinates);
    return b;
  }
  function size(b) { return Math.max(b[2] - b[0], b[3] - b[1]); }
  function middle(g) {
    var ps = parts(g), big = ps[0], best = -1;
    ps.forEach(function (p) { var s = size(box(p)); if (s > best) { best = s; big = p; } });
    if (!big) return null;
    if (big.type === "Point") return big.coordinates;
    if (big.type === "LineString") {
      var c = big.coordinates, run = [0];
      for (var i = 1; i < c.length; i++) run.push(run[i - 1] + Math.hypot(c[i][0] - c[i - 1][0], c[i][1] - c[i - 1][1]));
      var half = run[run.length - 1] / 2, k = 1;
      while (k < run.length - 1 && run[k] < half) k++;
      var t = run[k] > run[k - 1] ? (half - run[k - 1]) / (run[k] - run[k - 1]) : 0;
      return c.length < 2 ? c[0] : [c[k - 1][0] + t * (c[k][0] - c[k - 1][0]), c[k - 1][1] + t * (c[k][1] - c[k - 1][1])];
    }
    // an area: the middle of the widest stretch inside it on the level of its box's middle
    var b = box(big), y = (b[1] + b[3]) / 2 + (b[3] - b[1]) * 1e-6, xs = [];
    big.coordinates.forEach(function (r) {
      for (var j = 1; j < r.length; j++) {
        var p = r[j - 1], q = r[j];
        if ((p[1] > y) !== (q[1] > y)) xs.push(p[0] + (y - p[1]) / (q[1] - p[1]) * (q[0] - p[0]));
      }
    });
    xs.sort(function (m, n) { return m - n; });
    var at = [(b[0] + b[2]) / 2, y], w = -1;
    for (var n = 1; n < xs.length; n += 2) if (xs[n] - xs[n - 1] > w) { w = xs[n] - xs[n - 1]; at = [(xs[n] + xs[n - 1]) / 2, y]; }
    return at;
  }
  function inside(g, lng, lat) {
    return parts(g).some(function (p) {
      if (p.type !== "Polygon") return false;
      var odd = false;
      p.coordinates.forEach(function (r) {
        for (var i = 1; i < r.length; i++) {
          var a = r[i - 1], c = r[i];
          if ((a[1] > lat) !== (c[1] > lat) && lng < a[0] + (lat - a[1]) / (c[1] - a[1]) * (c[0] - a[0])) odd = !odd;
        }
      });
      return odd;
    });
  }
  // how far a dot or a line lies from a place, in px; `at` puts a lon/lat on the screen
  function away(g, x, y, at) {
    var least = Infinity;
    parts(g).forEach(function (p) {
      if (p.type === "Point") { var q = at(p.coordinates[0], p.coordinates[1]); least = Math.min(least, Math.hypot(q.x - x, q.y - y)); return; }
      (p.type === "Polygon" ? p.coordinates : [p.coordinates]).forEach(function (r) {
        var a = null;
        r.forEach(function (c) {
          var b = at(c[0], c[1]);
          if (a) {
            var dx = b.x - a.x, dy = b.y - a.y, l2 = dx * dx + dy * dy, t = l2 ? Math.max(0, Math.min(1, ((x - a.x) * dx + (y - a.y) * dy) / l2)) : 0;
            least = Math.min(least, Math.hypot(a.x + t * dx - x, a.y + t * dy - y));
          }
          a = b;
        });
      });
    });
    return least;
  }

  // the order a click means things in: the map's own dots and lines, an outlined area smaller than the filled one it lies in, the filled areas,
  // the wider outlines (they lie over everything inside them), and the ground's own rivers and roads last, where the data has an area there.
  // Each hit: {def, p, g}, `g` its shape.
  function meant(marks, areas, rims) {
    var ground = function (h) { return !!h.def.context; }, data = function (h) { return !ground(h); };
    var least = areas.reduce(function (m, h) { return Math.min(m, size(box(h.g))); }, Infinity);
    var small = rims.filter(function (h) { return areas.length && size(box(h.g)) < least; });
    small.sort(function (a, b) { return size(box(a.g)) - size(box(b.g)); });
    var wide = rims.filter(function (h) { return small.indexOf(h) < 0; }), all = small.concat(areas, wide);
    var far = all.some(data) ? marks.filter(ground) : [];
    return marks.filter(function (h) { return far.indexOf(h) < 0; }).concat(all, far);
  }

  function init(x) {
    var cfg = x.cfg, data = x.data, E = x.E, F = x.F || {}, S = {};
    var defs = {}, cur = null;                      // cur: the thing the page answers for now {def, p, row}
    cfg.layers.forEach(function (d) { defs[d.id] = d; });
    var popups = cfg.controls.popups;

    // ---- the outline: what was clicked or found, in the emphasis colour, on the thing itself
    var ring = null, ringAt = null;
    function placeRing() {
      if (!ring || !ringAt || ring.hidden) return;
      var q = E.project(ringAt[0], ringAt[1]);
      ring.style.transform = "translate(" + Math.round(q.x - 15) + "px," + Math.round(q.y - 15) + "px)";
    }
    function circle(at) {
      var host = document.getElementById("gm-map");
      if (!host || !E.project) return;
      if (!ring) {
        ring = document.createElement("div");
        ring.id = "gm-found"; ring.className = "gm-found"; ring.setAttribute("aria-hidden", "true");
        host.appendChild(ring);
        if (E.onRender) E.onRender(placeRing);
        if (E.onMove) E.onMove(placeRing);
      }
      ringAt = at; ring.hidden = !at; placeRing();
    }
    function small(b) {
      var p = E.project(b[0], b[1]), q = E.project(b[2], b[3]);
      return Math.max(Math.abs(p.x - q.x), Math.abs(p.y - q.y)) < SMALL;
    }
    function outline(fs) {
      var gs = fs.filter(function (f) { return f && f.geometry && !f.cut; }), tint = fs.filter(function (f) { return f && f.geometry && f.cut; });
      if (E.mark) E.mark(gs.filter(function (f) { return f.geometry.type.indexOf("Point") < 0; }), tint);
      var one = gs.length === 1 ? gs[0].geometry : null, b = one && box(one);
      circle(one && (one.type === "Point" || small(b)) ? middle(one) : null);
    }
    // the whole feature of the page's own data behind a piece an engine hands over: a tile holds a cut of it, with its values as they were packed
    function whole(def, p, g) {
      var col = data[def.id];
      var same = function (f) {
        var q = f.properties || {};
        return own(f) && Object.keys(p).every(function (k) { return k === "_pc" || (typeof p[k] === "string" && typeof q[k] === "object" && q[k] !== null) || p[k] === q[k]; });
      };
      var hit = ((col && col.features) || []).filter(same)[0];
      if (hit && hit.properties._pc) {
        // an area cut for the page (at 180 degrees, a pole): its own outline follows it as a line
        var i = col.features.indexOf(hit), line = col.features[i + 1];
        if (line && line.properties && line.properties._pe) return line;
      }
      return hit || (g ? { type: "Feature", properties: p, geometry: g, cut: g.type.indexOf("Point") < 0 } : null);
    }

    function clear() {
      cur = null;
      circle(null);
      if (E.mark) E.mark([], []);
      if (F.clearFeature) F.clearFeature();
      if (E.closePopup) E.closePopup();
    }
    S.clear = clear;

    // ---- an answer: one thing at a time, with a way through the others that lie there
    function answer(hits, lng, lat, row) {
      var i = 0, node = document.createElement("div");
      var say = function () {
        var h = hits[i];
        cur = { def: h.def, p: h.p, row: row, node: node, hits: hits };
        node.textContent = "";
        if (hits.length > 1) {
          var nav = document.createElement("div"), prev = document.createElement("button"), next = document.createElement("button"), n = document.createElement("span");
          nav.className = "gm-pager"; prev.type = next.type = "button";
          prev.textContent = "\u2039"; next.textContent = "\u203a";
          prev.setAttribute("aria-label", "Previous feature here"); next.setAttribute("aria-label", "Next feature here");
          n.textContent = (i + 1) + " of " + hits.length; n.setAttribute("aria-live", "polite");
          prev.addEventListener("click", function () { i = (i + hits.length - 1) % hits.length; say(); node.querySelectorAll(".gm-pager button")[0].focus(); });
          next.addEventListener("click", function () { i = (i + 1) % hits.length; say(); node.querySelectorAll(".gm-pager button")[1].focus(); });
          nav.appendChild(prev); nav.appendChild(n); nav.appendChild(next);
          node.appendChild(nav);
        }
        node.appendChild(x.popupContent(h.def, h.p));
        if (!row) outline(h.p && h.p._n > 1 && h.def.kind === "polygon" ? [] : [h.f || whole(h.def, h.p, h.g)]);
      };
      say();
      if (!popups) return;
      if (F.claimFeature && F.claimFeature(hits[0].def, hits[0].p, node)) return;
      E.popup(lng, lat, node);
    }
    S.touch = false;
    document.addEventListener("pointerdown", function (e) { S.touch = e.pointerType === "touch"; }, true);
    S.tolerance = function () { return S.touch ? NEAR_TOUCH : NEAR; };
    // hits: [{def, p, f or g}], the first the one on top; none: an empty place, which answers for nothing any more
    S.clicked = function (hits, lng, lat) {
      var z = E.zoom ? E.zoom() : null;
      hits = hits.filter(function (h) {                     // a layer the zoom leaves out is not on the map, so it answers no click
        var r = h.def && h.def.zoomRange;
        return h.def && h.def.popup && !(r && z != null && ((r.min != null && z < r.min) || (r.max != null && z >= r.max)));
      }).slice(0, OVER);
      if (!hits.length) { clear(); return; }
      if (E.closePopup) E.closePopup();
      answer(hits, lng, lat, null);
    };

    // ---- a step in time: the same thing in the period now shown, or nothing
    S.period = function (inPeriod) {
      if (!cur || !cur.def.time) return;
      var name = x.headingOf(cur.def, cur.p), def = cur.def, col = data[def.id];
      var f = name && ((col && col.features) || []).filter(function (g) { return own(g) && inPeriod(def, g) && x.headingOf(def, g.properties || {}) === name; })[0];
      if (!f) { clear(); return; }
      cur.p = f.properties;
      cur.node.textContent = "";
      cur.node.appendChild(x.popupContent(def, f.properties));
      outline([f]);
    };

    // ---- the search
    var inp = document.getElementById("gm-search"), res = document.getElementById("gm-search-results");
    if (!inp || !res) return S;
    var rows = [], byKey = {};
    function fold(s) { s = String(s).toLowerCase(); return s.normalize ? s.normalize("NFD").replace(/[\u0300-\u036f]/g, "") : s; }
    // a name in its own letters is found by the Latin ones a reader has under the fingers (Београд: Beograd)
    var ROMAN = {}, UK = { "\u0438": "y", "\u0457": "i" };
    ("\u0430a \u0431b \u0432v \u0433g \u0434d \u0452dj \u0435e \u0436z \u0437z \u0438i \u0456i \u0439y \u0458j \u043ak \u043bl \u0459lj \u043cm \u043dn \u045anj \u043eo \u043fp \u0440r \u0441s \u0442t " +
     "\u045bc \u0443u \u0444f \u0445h \u0446c \u0447c \u045fdz \u0448s \u0449sht \u044aa \u044by \u044c \u044de \u044eyu \u044fya \u0454ye \u0457yi \u0451yo \u0453gj \u045ckj \u0455dz " +
     "\u03b1a \u03b2v \u03b3g \u03b4d \u03b5e \u03b6z \u03b7i \u03b8th \u03b9i \u03bak \u03bbl \u03bcm \u03bdn \u03bex \u03bfo \u03c0p \u03c1r \u03c3s \u03c2s \u03c4t \u03c5y \u03c6f \u03c7ch \u03c8ps \u03c9o")
      .split(" ").forEach(function (w) { ROMAN[w.charAt(0)] = w.slice(1); });
    function latin(s) {
      var uk = /[\u0456\u0457\u0454]/i.test(s), had = false;
      var out = String(s).split("").map(function (c) {
        var low = c.toLowerCase(), bare = ROMAN[low] == null && low.normalize ? low.normalize("NFD").charAt(0) : low, r = uk && UK[low] ? UK[low] : ROMAN[bare];
        if (r == null) return c;
        had = true;
        return c === low ? r : r.charAt(0).toUpperCase() + r.slice(1);
      }).join("");
      return had ? out : null;
    }
    function words(name, also) { var l = latin(name); return l && also.indexOf(l) < 0 ? also.concat(l) : also; }
    function add(def, text, also, thing) {
      text = String(text).trim();
      also = words(text, also);
      if (!text) return;
      var key = def.id + "\u001f" + fold(text), row = byKey[key];
      if (!row) { row = byKey[key] = { text: text, low: fold(text), def: def, also: [], fs: [], pts: [] }; rows.push(row); }
      also.forEach(function (w) { if (row.also.length < 40 && row.also.indexOf(w) < 0) row.also.push(w); });
      if (thing.geometry) row.fs.push(thing); else row.pts.push(thing);
    }
    // 1.0.0: a very large tiled layer's index comes packed (gzip): texts joined by U+001F, then int32 longitudes and latitudes at 1e-5 degree
    function unpack(elId, def) {
      var el = document.getElementById(elId);
      if (!el || typeof DecompressionStream !== "function" || typeof Response !== "function") return;
      var s = atob(el.textContent.trim()), bin = new Uint8Array(s.length);
      for (var i = 0; i < s.length; i++) bin[i] = s.charCodeAt(i);
      el.textContent = "";
      new Response(new Blob([bin]).stream().pipeThrough(new DecompressionStream("gzip"))).arrayBuffer().then(function (buf) {
        var dv = new DataView(buf), n = dv.getUint32(0, true), tl = dv.getUint32(4, true);
        var txt = new TextDecoder().decode(new Uint8Array(buf, 8, tl)).replace(/\u0000+$/, "").split("\u001f");
        var xs = new Int32Array(buf, 8 + tl, n), ys = new Int32Array(buf, 8 + tl + 4 * n, n);
        for (var k = 0; k < n; k++) add(def, txt[k], [], [xs[k] / 1e5, ys[k] / 1e5]);
        window.gmapSearchUnpacked = (window.gmapSearchUnpacked || 0) + n;
      }).catch(function () {});
    }
    cfg.layers.forEach(function (def) {
      if (!def.searchable) return;
      var how = def.search || {}, pk = cfg.searchPacked && cfg.searchPacked[def.id], si = cfg.searchIndex && cfg.searchIndex[def.id];
      if (pk) { unpack(pk, def); return; }
      if (si) { si.t.forEach(function (t, i) { add(def, t, si.a && si.a[i] ? si.a[i].split("\u001f") : [], [si.x[i], si.y[i]]); }); return; }
      ((data[def.id] && data[def.id].features) || []).forEach(function (f) {
        if (!own(f)) return;
        var p = f.properties || {}, words = (how.also || []).map(function (k) { return p[k]; }).filter(function (v) { return v != null && v !== ""; }).map(String);
        var name = how.name && p[how.name] != null && p[how.name] !== "" ? p[how.name] : x.headingOf(def, p) || words[0];
        if (name != null) add(def, name, words.filter(function (w) { return w !== String(name); }), f);
      });
    });
    var spots = [];
    if (cfg.searchNames && cfg.names && cfg.names.on && data[cfg.names.id]) {
      (data[cfg.names.id].features || []).forEach(function (f) {
        var p = f.properties || {}, c = f.geometry.coordinates;
        spots.push({ text: String(p.name), low: fold(p.name), also: words(p.name, p.en ? [String(p.en)] : []), place: { admin: "state", place: "place", hood: "area" }[p.kind] || "water",
                     at: c, zoom: Math.max(8, Math.min(12, (p.min_zoom || 6) + 3)) });
      });
    }
    function reach(row) {
      if (row.b) return row.b;
      var b = null;
      row.fs.forEach(function (f) { b = box(f.geometry, b); });
      row.pts.forEach(function (c) { b = box({ type: "Point", coordinates: c }, b); });
      return (row.b = b);
    }
    function alike(a, b) {
      var p = reach(a), q = reach(b), tol = Math.max(1e-4, 0.05 * Math.max(size(p), size(q)));
      return [0, 1, 2, 3].every(function (i) { return Math.abs(p[i] - q[i]) <= tol; });
    }
    function found(text) {
      var q = fold(text), hits = [];
      rows.forEach(function (r) {
        var k = r.low.indexOf(q), w = k < 0 ? r.also.filter(function (s) { return fold(s).indexOf(q) >= 0; })[0] : null;
        if (k >= 0 || w) hits.push({ row: r, rank: k === 0 ? 0 : k > 0 ? 1 : 3, by: w });
      });
      spots.forEach(function (r) {
        var k = r.low.indexOf(q), w = k < 0 ? r.also.filter(function (s) { return fold(s).indexOf(q) >= 0; })[0] : null;
        if (k >= 0 || w) hits.push({ row: r, rank: k === 0 ? 0.5 : w ? 1.2 : 1.5, by: w });
      });
      hits.sort(function (a, b) { return a.rank - b.rank; });
      // the same thing in two layers (the two sides of a compare, a name printed on the ground) is one row; the layer's own comes first
      var out = [];
      hits.forEach(function (h) {
        var twin = out.filter(function (o) {
          if (o.row.low !== h.row.low) return false;
          if (h.row.place && !o.row.place) { var b = reach(o.row), s = Math.max(0.05, size(b)); return h.row.at[0] > b[0] - s && h.row.at[0] < b[2] + s && h.row.at[1] > b[1] - s && h.row.at[1] < b[3] + s; }
          return !h.row.place && !o.row.place && alike(o.row, h.row);
        })[0];
        if (!twin) out.push(h); else if (E.isLayerVisible && h.row.def && !E.isLayerVisible(twin.row.def.id) && E.isLayerVisible(h.row.def.id)) twin.row = h.row;
      });
      return out.slice(0, MOST);
    }
    function show(list) {
      res.textContent = "";
      list.forEach(function (h) {
        var r = h.row, li = document.createElement("li"), b = document.createElement("button"), more = [];
        b.type = "button"; b.textContent = r.text;
        if (h.by) more.push(h.by);
        if (r.place) more.push(r.place);
        else if (list.some(function (o) { return o !== h && o.row.low === r.low; })) more.push(r.def.title);
        var n = places(r).length;
        if (n > 1 && isPoint(r)) more.push(n + " places");
        if (more.length) { var k = document.createElement("span"); k.className = "gm-kind"; k.textContent = " \u00b7 " + more.join(" \u00b7 "); b.appendChild(k); }
        b.addEventListener("click", function () { go(r); });
        li.appendChild(b); res.appendChild(li);
      });
      res.hidden = !list.length;
    }
    function isPoint(r) { return r.pts.length > 0 || (r.fs[0] && r.fs[0].geometry.type === "Point"); }
    function shownNow(r) {
      var now = r.def.time && x.inPeriod ? r.fs.filter(function (f) { return x.inPeriod(r.def, f); }) : [];
      return now.length ? now : r.fs;
    }
    function places(r) {
      if (r.place) return [r.at];
      var seen = {}, out = [];
      r.pts.concat(shownNow(r).filter(function (f) { return f.geometry.type === "Point"; }).map(function (f) { return f.geometry.coordinates; })).forEach(function (c) {
        var k = c[0].toFixed(4) + "," + c[1].toFixed(4);
        if (!seen[k]) { seen[k] = 1; out.push(c); }
      });
      return out;
    }
    function go(r) {
      res.hidden = true;
      clear();
      // nearer than the reader stands is asked for by a search; farther only when the thing is larger than the map
      var z = E.getView().z, near = Math.max(z, (cfg.openZoom == null ? z : cfg.openZoom) + 2), pz = r.def && r.def.cluster && r.def.cluster.pointsZoom ? r.def.cluster.pointsZoom : 0;
      if (r.place) {
        E.goTo({ lng: r.at[0], lat: r.at[1], zoom: Math.min(cfg.maxZoom, Math.max(z, r.zoom)) });
        circle(r.at);
        return;
      }
      var spot = places(r), fs = shownNow(r), f = fs[0];
      var tell = function () {
        if (spot.length > 1) { if (E.mark) E.mark(spot.map(function (c) { return { type: "Feature", properties: {}, geometry: { type: "Point", coordinates: c } }; }), []); }
        else if (spot.length) circle(spot[0]);
        else outline(fs.map(function (g) { return g.properties && g.properties._pc ? whole(r.def, g.properties, g.geometry) : g; }));
        if (f && r.def.popup && popups) {
          var at = middle(f.geometry), hits = fs.map(function (g) { return { def: r.def, p: g.properties || {}, f: g }; });
          var one = spot.length > 1 ? hits : hits.slice(0, 1);
          answer(one, at[0], at[1], r);
        }
      };
      if (spot.length === 1) {
        if (f && E.reveal && E.reveal(r.def, f, tell)) return;            // Leaflet: zoomed until its cluster opens, then marked
        E.goTo({ lng: spot[0][0], lat: spot[0][1], zoom: Math.min(cfg.maxZoom, Math.max(near + 1, pz)) });
      } else {
        var b = null;
        if (spot.length) spot.forEach(function (c) { b = box({ type: "Point", coordinates: c }, b); }); else fs.forEach(function (g) { b = box(g.geometry, b); });
        E.goTo({ bbox: b, maxZoom: Math.min(cfg.maxZoom, near) });
      }
      tell();
    }
    inp.addEventListener("input", function () {
      var q = inp.value.trim();
      if (!q) { show([]); return; }
      var hits = found(q);
      show(hits);
      // 5.21.5 (run day 4 TODO): a search with no match says so rather than nothing
      if (!hits.length) { var li = document.createElement("li"); li.className = "gm-nomatch"; li.textContent = "No match for \u201c" + q + "\u201d"; res.appendChild(li); res.hidden = false; }
    });
    inp.addEventListener("keydown", function (e) {
      if (e.key === "Enter") { var first = res.querySelector("button"); if (first) first.click(); }
      if (e.key === "Escape") show([]);
    });
    S.rows = function () { return rows.length + spots.length; };
    return S;
  }

  window.gmapFind = { init: init, box: box, middle: middle, inside: inside, away: away, parts: parts, meant: meant };
})();
