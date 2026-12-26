/* gmap web map page: the Leaflet adapter. It draws the map for the engine-neutral controller (page.js) and keeps everything that is
   Leaflet's own here: the bundled background, tile layers, GeoJSON layers, panes, popups, labels and their collision pass, the swipe clip.
   Zoom numbers are Leaflet's (256-pixel tiles), which are the page's own. No network calls of its own: tiles come from the manifest's hosts. */
(function () {
  "use strict";
  window.gmapEngine = {
    name: "leaflet",
    unavailable: function () { return typeof L === "undefined" ? "the map library did not load" : null; },
    create: create
  };

  function create(ctx) {
    var cfg = ctx.cfg, data = ctx.data, reduce = ctx.reduce, tk = cfg.tokens || {};
    var map, bounds, layers = {}, casings = {}, glows = {}, defs = {}, factor = {}, measuring = false, clickFns = [], moveFns = [];
    var timeIndex = null, timeMode = "period";
    var cmp = cfg.compare, cmpX = null;
    var E = { name: "leaflet", snapshot: null };

    E.start = function (ready) {
      // Leaflet draws a dot at a whole number of pixels, so a small one was up to a third larger than its key: here at its own radius
      var cp = L.Canvas && L.Canvas.prototype, round = cp && cp._updateCircle;
      if (round && cp._fillStroke) cp._updateCircle = function (dot) {
        if (dot._radiusY) { round.call(this, dot); return; }
        if (!this._drawing || dot._empty()) return;
        var c = this._ctx;
        c.beginPath(); c.arc(dot._point.x, dot._point.y, Math.max(dot._radius, 0.3), 0, 2 * Math.PI, false);
        this._fillStroke(c, dot);
      };
      map = L.map("gm-map", {
        minZoom: cfg.minZoom, maxZoom: cfg.maxZoom, zoomControl: false, attributionControl: false,
        maxBounds: cfg.maxBounds, maxBoundsViscosity: 0.8, preferCanvas: true,
        zoomAnimation: !reduce, fadeAnimation: !reduce, markerZoomAnimation: !reduce, zoomSnap: 0.5
      });
      E.map = map;
      bounds = L.latLngBounds([cfg.bounds[1], cfg.bounds[0]], [cfg.bounds[3], cfg.bounds[2]]);
      E.resetView();
      buildBundled();
      buildPanes();
      cfg.layers.forEach(buildLayer);
      zoomLayers();
      map.on("zoomend", zoomLayers);
      buildLabels();
      buildNames();
      map.on("zoomend moveend", thinLabels);
      map.whenReady(function () { setTimeout(thinLabels, 0); });
      // 5.24.0 (audit PAR-18): the system or systems the print scale bar shows (cfg.metric, cfg.imperial), not always both
      if (cfg.controls.scale) L.control.scale({ position: "bottomleft", metric: cfg.metric !== false, imperial: !!cfg.imperial, maxWidth: 120 }).addTo(map);
      map.on("click", function (e) { clickFns.forEach(function (fn) { fn(e.latlng.lng, e.latlng.lat); }); });
      map.on("moveend", function () { moveFns.forEach(function (fn) { fn(); }); });
      map.on("move", clipPanes);
      map.on("resize", clipPanes);
      ready();
    };

    // 5.20.0 (run day 2, items 5 and 6): on a phone (a map under 640 px wide) the first view fits the data closely: the margin is at most 4%
    // of the map's shorter side, and the fit is taken to a tenth of a zoom (half-zoom steps opened a phone view up to half as wide again)
    function sheetPeek() {
      var r = document.querySelector("[data-sheet]");
      if (!r || r.getAttribute("data-sheet") !== "peek") return 0;
      return parseFloat(getComputedStyle(r).getPropertyValue("--gm-peek")) || 0;
    }
    E.resetView = function () {
      var sz = map.getSize(), phone = sz.x < 640, snap = map.options.zoomSnap;
      var pd = phone ? Math.max(4, Math.min(cfg.padding, Math.round(0.04 * Math.min(sz.x, sz.y)))) : cfg.padding;
      // 5.23.3 (run day 9, items 26 and 27): a desktop view snapped to whole zooms opened a box of the Mediterranean as half of Europe; the
      // first fit is taken to a quarter zoom
      map.options.zoomSnap = phone ? 0.1 : 0.25;
      // 5.25.6 (run 13 item 37): the phone's sheet lies over the foot of the map; the first view keeps the data above its peek row
      var pk = phone ? sheetPeek() : 0;
      // 5.25.11 (run 18, issue 54-21): the phone's small key sits in the top-left corner; the first view starts below it
      var k = phone ? document.querySelector(".gm-minikey") : null, kr = k && k.offsetParent !== null ? k.offsetTop + k.offsetHeight + 4 : 0;
      // 5.25.12 (run 19, issue 55-25): the credit bar lies over the map's foot on the right; the first view keeps the data above it
      var cb = phone ? 0 : creditRoom();
      try {
        map.fitBounds(bounds, { paddingTopLeft: [pd, pd + kr], paddingBottomRight: [pd, pd + Math.max(pk, cb)], animate: false });
        // 5.25.12 (run 19, issues 55-25 / 57-40): a box far wider than a phone's map opened as a thin strip across its middle; the phone
        // zooms in (at most two steps) until the data fills about 60% of the map's height, on the box's centre; the reader pans for the rest
        if (phone) {
          var a = map.latLngToContainerPoint(bounds.getNorthWest()), b = map.latLngToContainerPoint(bounds.getSouthEast());
          var room = sz.y - kr - pk - 2 * pd, dh = Math.abs(b.y - a.y);
          // 5.25.15 (run 22, item 65): never so far that the data's sides leave the view (both coasts were cut); 5.25.17 (item 72): not at all (Tulsa was)
          var most = Math.log2(0.98 * sz.x / Math.max(1, Math.abs(b.x - a.x)));
          if (dh > 0 && room > 0 && dh < 0.45 * room && most > 0) {
            var c = map.getCenter();
            map.setView(bounds.getCenter ? bounds.getCenter() : c, map.getZoom() + Math.min(2, most, Math.log2(0.6 * room / dh)), { animate: false });
          }
        }
      } finally { map.options.zoomSnap = snap; }
    };
    function creditRoom() {
      var c = document.getElementById("gm-credits"), m = map.getContainer();
      if (!c || c.offsetParent === null || !m) return 0;
      var r = c.getBoundingClientRect(), mr = m.getBoundingClientRect();
      // only a bar that runs across a good part of the map's foot takes room: a small corner credit does not
      return r.width > 0.3 * mr.width && r.bottom >= mr.bottom - 2 ? Math.round(r.height) + 4 : 0;
    }
    E.getView = function () { var c = map.getCenter(); return { z: map.getZoom(), lat: c.lat, lng: c.lng }; };
    E.setView = function (z, lat, lng) { map.setView([lat, lng], z, { animate: false }); };
    E.zoom = function () { return map.getZoom(); };
    E.onMove = function (fn) { moveFns.push(fn); };
    // 2.3.0: a place on screen, and a call on every frame of a move or zoom (the story's marks follow the map)
    E.project = function (lng, lat) { var pt = map.latLngToContainerPoint([lat, lng]); return { x: pt.x, y: pt.y }; };
    E.onRender = function (fn) { map.on("move zoom viewreset resize zoomanim", function () { fn(); }); };
    E.onMapClick = function (fn) { clickFns.push(fn); };
    E.idle = function (fn) { setTimeout(fn, 0); };
    E.setMeasuring = function (on) { measuring = on; if (on) map.closePopup(); map.getContainer().style.cursor = on ? "crosshair" : ""; };

    // ---- basemaps: the bundled background always sits underneath, so a failing tile host never leaves the page empty
    function buildBundled() {
      var bundled = L.layerGroup();
      // 5.22.0 (run day 5, items 16, 18): the bundled background in a pane of its own under the tile pane (200), so a tile basemap is drawn
      // over it; in the overlay pane (400) it covered the tiles and only their edges showed
      map.createPane("gm-bundled").style.zIndex = 150;
      map.getPane("gm-bundled").style.pointerEvents = "none";
      var bundledRenderer = L.svg({ pane: "gm-bundled" });
      (cfg.bundled || []).forEach(function (b) {
        var st = {};
        for (var k in b.style) { if (Object.prototype.hasOwnProperty.call(b.style, k)) st[k] = b.style[k]; }
        st.className = "gm-bundled";
        // an area with a cut edge (_pc) is filled only; its own outline follows it as a line (_pe)
        var fillOnly = Object.assign({}, st, { stroke: false }), lineOnly = Object.assign({}, st, { fill: false });
        L.geoJSON(data[b.id], { interactive: false, pane: "gm-bundled", renderer: bundledRenderer,
          style: function (f) { var p = f.properties || {}; return p._pc ? fillOnly : p._pe ? lineOnly : st; } }).addTo(bundled);
      });
      bundled.addTo(map);
      // past the zoom where the generalized background holds its shape, it is faded so it is not read as a position reference
      function fadeBundled() { map.getContainer().classList.toggle("gm-faint", map.getZoom() > (cfg.bundledDetailZoom || 8)); }
      map.on("zoomend", fadeBundled);
      fadeBundled();
    }
    var tileLayers = {}, errCount = {};
    function makeTiles(b) {
      // maxNativeZoom: past the provider's last zoom, its last tiles are enlarged, not requested (they do not exist); zoomOffset: 512 tiles
      var t = L.tileLayer(b.url, { maxZoom: b.maxZoom, maxNativeZoom: b.nativeMaxZoom, minNativeZoom: b.nativeMinZoom || 0, zoomOffset: b.zoomOffset || 0,
                                   tileSize: b.tileSize || 256, attribution: b.attribution, crossOrigin: false, detectRetina: false,
                                   opacity: b.treatment ? b.treatment.opacity : 1 });     // 0.22.0: over the land colour, as the print's treatment
      t.on("tileerror", function () {
        var h = b.host;
        errCount[h] = (errCount[h] || 0) + 1;
        if (errCount[h] === 4) ctx.banner("tiles-" + h, "Basemap tiles from " + h + " are not loading. The bundled background is shown; data layers are not affected.");
      });
      return t;
    }
    var activeBase = null;
    E.setBase = function (id) {
      if (activeBase && tileLayers[activeBase]) { map.removeLayer(tileLayers[activeBase]); }
      activeBase = id;
      var b = (cfg.basemaps || []).filter(function (x) { return x.id === id; })[0];
      if (b && b.mode === "tiles") {
        if (!tileLayers[id]) tileLayers[id] = makeTiles(b);
        tileLayers[id].addTo(map).bringToBack();
        if (b.treatment && tileLayers[id].getContainer()) tileLayers[id].getContainer().style.filter = "grayscale(" + b.treatment.grayscale + ")" +
          (b.treatment.brightness ? " brightness(" + b.treatment.brightness + ")" : "");      // 5.23.0: basemap.treatment night
      }
      if (b && b.mode === "tiles") { map.setMaxZoom(Math.min(cfg.maxZoom, b.maxZoom)); }
      else { map.setMaxZoom(Math.min(cfg.maxZoom, cfg.bundledMaxZoom)); }
    };
    // ---- 1.1.0: what the frame's rail and corner need from the engine (Leaflet is flat and north up: no bearing, no pitch)
    E.zoomBy = function (d) { map.setZoom(map.getZoom() + d, { animate: !reduce }); };
    E.getBearingPitch = function () { return { bearing: 0, pitch: 0 }; };
    E.resetNorth = function () {};
    E.onRotate = function () {};
    E.resize = function () { map.invalidateSize({ animate: false }); thinLabels(); };
    E.getBounds = function () { var b = map.getBounds(); return [b.getWest(), b.getSouth(), b.getEast(), b.getNorth()]; };

    // ---- panes: relief and raster pictures over the bundled background and under the data (M12); the two sides of the swipe compare (M14)
    var dataPane, renderers = {};
    function buildPanes() {
      if (cfg.imagePanes || cmp) {
        map.createPane("gm-relief").style.zIndex = 410;
        map.createPane("gm-raster").style.zIndex = 420;
        map.createPane("gm-data").style.zIndex = 450;
        map.getPane("gm-relief").style.pointerEvents = "none";
        map.getPane("gm-raster").style.pointerEvents = "none";
        dataPane = "gm-data";
      }
      if (cmp) {
        [["gm-cmp-li", 422], ["gm-cmp-ri", 423], ["gm-cmp-l", 452], ["gm-cmp-r", 453]].forEach(function (p) {
          map.createPane(p[0]).style.zIndex = p[1];
          if (p[0].slice(-1) === "i") map.getPane(p[0]).style.pointerEvents = "none";
          else renderers[p[0]] = L.canvas({ pane: p[0] });
        });
      }
      map.createPane("gm-measure").style.zIndex = 640;
      renderers["gm-measure"] = L.canvas({ pane: "gm-measure" });
    }
    function picture(def) { return def.kind === "image" || (def.kind === "live" && def.raster); }
    function paneFor(def) {
      if (cmp && def.side) return picture(def) ? (def.side === "left" ? "gm-cmp-li" : "gm-cmp-ri") : (def.side === "left" ? "gm-cmp-l" : "gm-cmp-r");
      return picture(def) ? (def.pane || "overlayPane") : (dataPane || "overlayPane");
    }
    function clipPanes() {
      if (!cmp || cmpX == null) return;
      var nw = map.containerPointToLayerPoint([0, 0]), se = map.containerPointToLayerPoint(map.getSize());
      var cx = nw.x + cmpX;
      var left = "rect(" + [nw.y, cx, se.y, nw.x].join("px,") + "px)", right = "rect(" + [nw.y, se.x, se.y, cx].join("px,") + "px)";
      map.getPane("gm-cmp-l").style.clip = left; map.getPane("gm-cmp-li").style.clip = left;
      map.getPane("gm-cmp-r").style.clip = right; map.getPane("gm-cmp-ri").style.clip = right;
    }
    E.setCompare = function (x, stageLeft) {   // 5.24.1 (run day 11, item 33): x on the stage, moved into the map's own box
      cmpX = x + (stageLeft == null ? 0 : stageLeft - map.getContainer().getBoundingClientRect().left); clipPanes();
    };

    // ---- data layers
    function timeOk(f) {
      if (timeIndex == null) return true;
      var t = (f.properties || {})._t;
      if (t == null || t < 0) return false;
      return timeMode === "cumulative" ? t <= timeIndex : t === timeIndex;
    }
    // 5.23.0 (map-types spec T5): a vector field's three densities: tier 0 and 1 at the first zoom, tier 2 one zoom in
    var tierBase = null;
    function tierOk(def, f) {
      if (!def.style || !def.style.zoomTiers) return true;
      var t = (f.properties || {})._zt;
      if (t == null) return true;
      if (tierBase == null) tierBase = map.getZoom();
      return t <= map.getZoom() - tierBase + 1;
    }
    var chHl = null;                                                    // 2.3.0: the open story chapter's highlight {layer, key}
    function hlState(def, p) {
      if (chHl && chHl.layer === def.id) return String(p._hc || "").indexOf(chHl.key) >= 0 ? 1 : 0;
      return p._hl;
    }
    // an area's edge is thinner while its areas are small on the screen: `edge0` is its width at zoom 0, `weight` its full width, `edgeMin`
    // what an outline keeps
    function edgeWidth(s, z) { return s.edge0 ? Math.min(s.weight, Math.max(s.edgeMin || 0, s.edge0 * Math.pow(2, z))) : s.weight; }
    function styleFor(def, f) {
      var s = def.style, p = (f && f.properties) || {}, k = factor[def.id] == null ? 1 : factor[def.id];
      var hs = 1, hv = hlState(def, p);                                 // 0.23.0: the print's highlight: the rest faded, the subset larger
      if (s.highlight && hv === 0) k *= s.highlight.rest;
      if (s.highlight && hv === 1) hs = s.highlight.size;
      var op = (s.opacity == null ? 1 : s.opacity) * k;
      var ink = (s.highlight && hv === 0 && p._cr) || p._c;             // a point held back is solid in a colour of its own
      var edge = s.edgeInFill && ink ? ink : s.stroke;                  // each class's edge in its own colour
      if (def.kind === "polygon") {
        // a class drawn weaker than the layer (no data, a receding class) carries its own strength (`_o`); where a highlight keeps the rest
        // as it is, the highlighted areas take an edge of their own
        var own = hv === 1 && s.highlight && s.highlight.edge, w = own ? own.weight : edgeWidth(s, map.getZoom());
        var line = { color: own ? own.color : edge, weight: w, opacity: op, stroke: w > 0, dashArray: s.dash || null };
        if (p._pe) { line.fill = false; return line; }
        var fill = { fillColor: p._c || s.fill, fillOpacity: s.fillOpacity * k * (p._o == null ? 1 : p._o) };
        if (p._pc) { fill.stroke = false; return fill; }
        line.fillColor = fill.fillColor; line.fillOpacity = fill.fillOpacity;
        return line;
      }
      if (def.kind === "line") {
        var heavy = def.contour && p._i === 1;                          // index contours heavier and darker
        // 5.20.0 (run day 2, item 6): a graduated line's own width (`_w`), as the print draws each class wider
        return { color: heavy ? def.contour.index_stroke : (p._c || s.stroke), weight: (heavy ? def.contour.index_weight : (p._w || s.weight)) * hs, opacity: op,
                 dashArray: p._d || s.dash || null, lineCap: "round" };
      }
      // 5.24.0 (audit PAR-05): a point's outline at the layer's own strength too (a supporting layer is quiet all through)
      return { radius: (p._r || s.radius) * hs, fillColor: ink || s.fill, fillOpacity: s.fillOpacity * k, color: edge, weight: (s.pointWeight === 0 ? 0 : (s.pointWeight || 1)), stroke: s.pointWeight !== 0, opacity: op };
    }
    // 5.23.0 (map-types spec T4): the print's glow as stacked see-through paths under the layer (no filter): each pass wider and fainter,
    // in the feature's own colour, so the glow never carries a value alone
    function glowLayer(def, pane, rend) {
      var g = def.style.glow, s = def.style, grp = L.layerGroup(), P = g.passes || 3;
      for (var k = P; k >= 1; k--) {
        (function (f, op) {
          var o = { interactive: false, filter: def.time ? timeOk : null,
                    style: function (ft) { var p = (ft && ft.properties) || {}, c = p._c || (def.kind === "line" ? s.stroke : s.fill);
                      return { color: c, weight: (def.kind === "line" ? (p._w || s.weight) : 0) + 2 * g.line_px * f, opacity: op * (factor[def.id] == null ? 1 : factor[def.id]),
                               fill: false, lineCap: "round", lineJoin: "round", interactive: false }; },
                    pointToLayer: function (ft, ll) { var p = (ft && ft.properties) || {};
                      return L.circleMarker(ll, { radius: (p._r || s.radius) + g.px * f, stroke: false, fillColor: p._c || s.fill,
                                                  fillOpacity: op * (factor[def.id] == null ? 1 : factor[def.id]), interactive: false, pane: pane, renderer: rend }); } };
          if (pane !== "overlayPane") o.pane = pane;
          if (rend) o.renderer = rend;
          grp.addLayer(L.geoJSON(data[def.id], o));
        })(k / P, def.kind === "point" ? g.core * 0.5 * Math.pow((P - k + 1) / P, 1.5) : g.pass_opacity[P - k]);
      }
      return grp;
    }
    function casingFor(def, f) {                        // 0.22.0: the print's casing under a data line, a wider line in the land colour
      var c = def.style.casing, k = factor[def.id] == null ? 1 : factor[def.id], p = (f && f.properties) || {};
      var w = p._w ? c.weight + p._w - def.style.weight : c.weight;       // 5.20.0: as much wider than a graduated line as it is than the plain one
      if (def.style.highlight && hlState(def, p) === 0) k = 0;            // what a highlight holds back has no casing
      return { color: c.color, weight: w, opacity: c.opacity * k, lineCap: "round", lineJoin: "round", interactive: false };
    }
    // 5.20.0 (run day 2, item 4): a point's shape as the print draws it (summits as triangles): squares, triangles, diamonds and crosses are
    // small SVG markers of the dot's size, fill and outline; circles stay canvas dots
    function shapePath(shape, r) {                                      // the sheet's own corners, given for a radius of 10
      var c = (cfg.shapes || {})[shape];
      return c ? "M" + c.map(function (q) { return (q[0] * r / 10).toFixed(2) + "," + (q[1] * r / 10).toFixed(2); }).join("L") + "Z" : null;
    }
    // a point drawn as a small picture takes a new style (a chapter's highlight, the opacity slider) by drawing its picture again
    function iconMarker(ll, pane, icon, o) {
      var m = L.marker(ll, { pane: pane, icon: icon(o), keyboard: false });
      m.setStyle = function (n) { m.setIcon(icon(n)); m.setZIndexOffset(0); return m; };
      m.bringToFront = function () { m.setZIndexOffset(1000); return m; };
      return m;
    }
    function shapeIcon(f, o) {
      var path = shapePath(f.properties._s, o.radius || 4);
      var w = Math.ceil(2 * (o.radius || 4) * 1.4 + 2 * (o.weight || 1) + 2), c = w / 2;
      var svg = '<svg xmlns="http://www.w3.org/2000/svg" width="' + w + '" height="' + w + '" viewBox="-' + c + ' -' + c + ' ' + w + ' ' + w + '">' +
        '<path d="' + path + '" fill="' + o.fillColor + '" fill-opacity="' + (o.fillOpacity == null ? cfg.pointOpacity : o.fillOpacity) + '" stroke="' + o.color +
        '" stroke-width="' + (o.weight || 0) + '" stroke-opacity="' + (o.opacity == null ? 1 : o.opacity) + '" stroke-linejoin="round"/></svg>';
      return L.divIcon({ className: "gm-shape-icon", html: svg, iconSize: [w, w], iconAnchor: [c, c] });
    }
    // ---- 5.20.0 (run day 1, item 3; decided 2026-12-01): a point layer past 300 points is clustered on a Leaflet page as on MapLibre
    // (Leaflet.markercluster 2.0.0): numbered circles in the colour of most of their points' class, so the classes still read before the
    // points stand apart; a click zooms in, and search opens the clustered point
    var clusterGroups = {};
    function textOn(hex) {
      var m = /^#?([0-9a-f]{2})([0-9a-f]{2})([0-9a-f]{2})/i.exec(String(hex || "")), lum = 0.5;
      if (m) {
        lum = [m[1], m[2], m[3]].map(function (h) { var v = parseInt(h, 16) / 255; return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); })
          .reduce(function (s, v, i) { return s + v * [0.2126, 0.7152, 0.0722][i]; }, 0);
      }
      return lum > 0.4 ? tk.label : tk.legend_bg;
    }
    function clusterIcon(def) {
      return function (cl) {
        var kids = cl.getAllChildMarkers(), n = kids.length, counts = {}, best = def.cluster.fill, bn = 0;
        kids.forEach(function (mk) {
          var col = (mk.feature && mk.feature.properties && mk.feature.properties._c) || def.cluster.fill;
          counts[col] = (counts[col] || 0) + 1;
          if (counts[col] > bn) { bn = counts[col]; best = col; }
        });
        var size = n < 100 ? 26 : n < 1000 ? 32 : n < 10000 ? 42 : 54;
        var txt = n >= 10000 ? Math.round(n / 1000) + "k" : n >= 1000 ? (Math.round(n / 100) / 10) + "k" : String(n);
        var box = document.createElement("div");
        box.className = "gm-mc";
        // 5.23.3 (run day 9, item 27; run day 5): a cluster of mixed classes keeps every class in sight: a ring split by each class's share
        // round the disc of the class most of its points hold (a small class, "operating mine", was lost under the majority's colour)
        var cols = Object.keys(counts), bg = best;
        if (cols.length > 1) {
          cols.sort(function (a, b) { return counts[b] - counts[a]; });
          var at = 0, stops = cols.map(function (c) { var a0 = at; at += 100 * counts[c] / n; return c + " " + a0.toFixed(1) + "% " + at.toFixed(1) + "%"; });
          bg = "radial-gradient(circle," + best + " 0 56%,transparent 57%),conic-gradient(" + stops.join(",") + ")";
          box.setAttribute("data-classes", String(cols.length));
        }
        box.setAttribute("style", "width:" + size + "px;height:" + size + "px;background:" + bg + ";border-color:" + def.cluster.stroke + ";color:" + textOn(best));
        box.setAttribute("data-color", best);
        box.textContent = txt;
        return L.divIcon({ html: box, className: "gm-mc-icon", iconSize: [size, size] });
      };
    }
    function clusterOf(def, g) {
      var Group = L.MarkerClusterGroup;
      if (!def.cluster || def.kind !== "point" || def.time || typeof Group !== "function") return null;
      var mcg = new Group({ iconCreateFunction: clusterIcon(def), showCoverageOnHover: false, maxClusterRadius: 50, spiderfyOnMaxZoom: true,
                            zoomToBoundsOnClick: false, chunkedLoading: true, animate: !reduce, removeOutsideVisibleBounds: true });
      // 5.21.5 (run day 5 TODO, item 13): while measuring, a click on a cluster is a measuring point, not a zoom
      mcg.on("clusterclick", function (e) {
        if (measuring) { clickFns.forEach(function (fn) { fn(e.latlng.lng, e.latlng.lat); }); return; }
        var cl = e.layer;
        if (map.getZoom() >= map.getMaxZoom() || cl.getBounds().getNorthEast().equals(cl.getBounds().getSouthWest())) cl.spiderfy();
        else cl.zoomToBounds({ padding: [20, 20] });
      });
      mcg.addLayer(g);
      clusterGroups[def.id] = mcg;
      return mcg;
    }
    function shown(id) { return clusterGroups[id] || layers[id]; }      // what is on the map for a layer: its cluster group, or the layer
    E.reveal = function (def, f, done) {
      var mcg = clusterGroups[def.id], g = layers[def.id], hit = null;
      if (!mcg || !g || !map.hasLayer(mcg)) return false;
      g.eachLayer(function (lyr) { if (!hit && lyr.feature === f) hit = lyr; });
      if (!hit) return false;
      mcg.zoomToShowLayer(hit, function () { done(); });
      return true;
    };
    E.clusterColors = function (id) {                  // for tests and the read-back: the colours of the clusters on screen
      var out = [];
      [].forEach.call(document.querySelectorAll(".gm-mc"), function (el) { out.push(el.getAttribute("data-color")); });
      return clusterGroups[id] ? out : null;
    };
    // ---- live service layers (0.15.0): a WMS or a tile template as pictures (no CORS needed), a WFS read once as GeoJSON for the page's area
    function liveFail(def, text) { if (ctx.liveFailed) ctx.liveFailed(def.id, text); else ctx.banner("live-" + def.id, text); }
    function liveErrors(def, lyr) {
      var n = 0;
      lyr.on("tileerror", function () {
        n += 1;
        if (n === 4) liveFail(def, "The live layer " + def.title + " is not loading from " + def.host + ". The rest of the map is not affected.");
      });
    }
    function buildLive(def) {
      var lyr, o = { pane: paneFor(def), opacity: def.opacity == null ? 1 : def.opacity, attribution: def.credit || "", maxZoom: cfg.maxZoom,
                     minNativeZoom: def.minzoom || 0, maxNativeZoom: def.maxzoom || 19, crossOrigin: false };
      if (def.live === "wms") lyr = L.tileLayer.wms(def.wmsBase, Object.assign(o, def.wms));
      else lyr = L.tileLayer(def.url, o);
      liveErrors(def, lyr);
      layers[def.id] = lyr;
      if (def.visible) lyr.addTo(map);
    }
    function buildLayer(def) {
      defs[def.id] = def;
      if (def.kind === "live" && def.raster) { buildLive(def); return; }
      var liveWfs = def.kind === "live" && def.live === "wfs";
      if (liveWfs) { def = Object.assign({}, def, { kind: def.geometry }); defs[def.id] = def; data[def.id] = { type: "FeatureCollection", features: [] }; }
      if (def.kind === "image") {                       // a raster or relief picture: the print picture warped to Web Mercator (data URI)
        var im = L.imageOverlay(def.url, def.bounds, { opacity: def.opacity == null ? 1 : def.opacity, interactive: false, pane: paneFor(def),
                                                       alt: def.title, className: "gm-img-" + def.role });
        layers[def.id] = im;
        if (def.visible) im.addTo(map);
        return;
      }
      var pane = paneFor(def), rend = renderers[pane];
      var opts = {
        interactive: !def.quiet,                              // popup: false on the layer: a click goes to what lies under it
        style: function (f) { return styleFor(def, f); },
        filter: (def.time || def.style.zoomTiers) ? function (f) { return (!def.time || timeOk(f)) && tierOk(def, f); } : null,
        pointToLayer: function (f, ll) {
          var o = styleFor(def, f); o.pane = pane; if (rend) o.renderer = rend;
          if (def.quiet) o.interactive = false;
          var svgI = f.properties && f.properties._svg;
          if (def.style.svgIcons && svgI) {
            // 5.23.0 (map-types spec T2, T5): a chart, or an arrow turned to its heading, as the print draws it (one SVG per feature)
            var wh = /width="([\d.]+)" height="([\d.]+)"/.exec(svgI), iw = wh ? +wh[1] : 24, ih = wh ? +wh[2] : 24, ir = f.properties._rot;
            var html = ir != null ? '<div style="transform:rotate(' + ir + 'deg);width:' + iw + 'px;height:' + ih + 'px">' + svgI + "</div>" : svgI;
            return L.marker(ll, { pane: pane, icon: L.divIcon({ className: "gm-svg", html: html, iconSize: [iw, ih], iconAnchor: [iw / 2, ih / 2] }),
                                  keyboard: false });
          }
          var rot = f.properties && f.properties._rot;
          if (def.style.pointer && rot != null && cfg.pointer) return iconMarker(ll, pane, function (o) {
            // the direction of travel, as on paper: the print pointer turned to the heading (north is up here)
            var d = 2 * (o.radius || 4), s = d / 20, w = Math.ceil(d * 2.1);
            var svg = '<svg xmlns="http://www.w3.org/2000/svg" width="' + w + '" height="' + w + '" viewBox="-21 -21 42 42">' +
              '<path d="' + cfg.pointer + '" transform="rotate(' + rot + ') scale(' + (20 * s / d) + ')" fill="' + o.fillColor + '" fill-opacity="' +
              (o.fillOpacity == null ? cfg.pointOpacity : o.fillOpacity) + '" stroke="' + o.color + '" stroke-width="' + Math.max(1, (o.weight || 1) / s) + '" stroke-linejoin="round"/></svg>';
            return L.divIcon({ className: "gm-ptr", html: svg, iconSize: [w, w], iconAnchor: [w / 2, w / 2] });
          }, o);
          if (f.properties && (cfg.shapes || {})[f.properties._s]) return iconMarker(ll, pane, function (o) { return shapeIcon(f, o); }, o);
          return L.circleMarker(ll, o);
        }
      };
      if (pane !== "overlayPane") opts.pane = pane;
      if (rend) opts.renderer = rend;
      if (def.kind === "line" && def.style.casing) {
        var co = { style: function (f) { return casingFor(def, f); }, filter: opts.filter, interactive: false };
        if (pane !== "overlayPane") co.pane = pane;
        if (rend) co.renderer = rend;
        casings[def.id] = L.geoJSON(data[def.id], co);
        if (def.visible) casings[def.id].addTo(map);
      }
      if (def.style.glow && def.kind !== "image") {           // 5.23.0 (T4): the glow goes under the layer, as the casing does
        glows[def.id] = glowLayer(def, pane, rend);
        if (def.visible) glows[def.id].addTo(map);
      }
      var g = L.geoJSON(data[def.id], opts);
      g.on("click", function (e) {
        if (!measuring && e.layer && e.layer.feature && ctx.onFeature) ctx.onFeature(def, e.layer.feature.properties || {});
        if (measuring || !cfg.controls.popups || !def.popup || !e.layer || !e.layer.feature) return;
        if (ctx.claimFeature && ctx.claimFeature(def, e.layer.feature.properties || {})) return;
        L.popup({ maxWidth: 280 }).setLatLng(e.latlng).setContent(ctx.popupContent(def, e.layer.feature.properties || {})).openOn(map);
      });
      layers[def.id] = g;
      if (def.style.edge0) {
        var edgeNow = edgeWidth(def.style, map.getZoom());
        map.on("zoomend", function () {
          var w = edgeWidth(def.style, map.getZoom());
          if (w !== edgeNow) { edgeNow = w; g.setStyle(function (f) { return styleFor(def, f); }); }
        });
      }
      if (def.style.zoomTiers) map.on("zoomend", function () { g.clearLayers(); g.addData(data[def.id]); });     // 5.23.0: the densities by zoom
      var mcg = clusterOf(def, g);
      if (def.visible) (mcg || g).addTo(map);
      if (liveWfs) {
        fetch(def.url, { credentials: "omit", mode: "cors" }).then(function (r) { if (!r.ok) throw new Error(String(r.status)); return r.json(); })
          .then(function (j) { if (j && j.features) { g.addData(j); thinLabels(); } })
          .catch(function () { liveFail(def, "The live layer " + def.title + " could not be read from " + def.host + " (it may not allow requests from web pages)."); });
      }
    }
    // 5.25.16 (run 23, item 67): a layer's zoomRange on a Leaflet page as on MapLibre (PUMAs, then ZIP code areas, then block groups were all
    // drawn at once). `want` is what the reader switched on; the layer is on the map only while the page's zoom is in its range too.
    var want = {};
    function inZoom(id) {
      var r = (defs[id] || {}).zoomRange, z = map.getZoom();
      return !r || ((r.min == null || z >= r.min) && (r.max == null || z < r.max));
    }
    function restack(id) {                          // a layer put back on the map was drawn over the layers listed after it
      var past = false;
      cfg.layers.forEach(function (d) {
        if (past) [glows[d.id], casings[d.id], layers[d.id]].forEach(function (g) { if (g && map.hasLayer(g) && g.bringToFront) g.bringToFront(); });
        if (d.id === id) past = true;
      });
    }
    E.setLayerVisible = function (id, on) {
      want[id] = !!on;
      put(id, on && inZoom(id));
    };
    function put(id, on) {
      var g = shown(id), c = casings[id], gw = glows[id];
      if (!g) return;
      var had = map.hasLayer(g);
      if (gw && on && !map.hasLayer(gw)) { gw.addTo(map); if (map.hasLayer(g)) { map.removeLayer(g); } }    // 5.23.0: the glow goes under
      if (gw && !on && map.hasLayer(gw)) map.removeLayer(gw);
      if (c && on && !map.hasLayer(c)) { c.addTo(map); if (map.hasLayer(g)) { map.removeLayer(g); } }      // the casing goes under
      if (c && !on && map.hasLayer(c)) map.removeLayer(c);
      if (on && !map.hasLayer(g)) g.addTo(map);
      if (!on && map.hasLayer(g)) map.removeLayer(g);
      if (on && !had) restack(id);
      thinLabels();
    }
    E.isLayerVisible = function (id) { return !!shown(id) && ((defs[id] || {}).zoomRange && want[id] != null ? want[id] : map.hasLayer(shown(id))); };
    function zoomLayers() {
      cfg.layers.forEach(function (d) {
        if (!d.zoomRange || !shown(d.id)) return;
        if (want[d.id] == null) want[d.id] = !!d.visible;
        if ((want[d.id] && inZoom(d.id)) !== map.hasLayer(shown(d.id))) put(d.id, want[d.id] && inZoom(d.id));
      });
    }
    // 2.3.0: a story chapter's highlight on a Leaflet page, as MapLibre draws it: on the chapter's layer the features whose chapter list (_hc)
    // holds this chapter are drawn at full strength and the rest faded; every other layer gets the map's own highlight (_hl) back.
    E.storyHighlight = function (i, lid, all) {
      chHl = lid ? { layer: lid, key: "," + i + "," } : null;
      (all || []).forEach(function (id) {
        var g = layers[id], def = defs[id];
        if (!g || !def || picture(def) || !g.setStyle) return;
        g.setStyle(function (f) { return styleFor(def, f); });
        if (id === lid && g.eachLayer) g.eachLayer(function (lyr) {                    // the picked features over the faded rest
          if (lyr.feature && hlState(def, lyr.feature.properties || {}) === 1 && lyr.bringToFront) lyr.bringToFront(); });
      });
    };
    E.setLayerOpacity = function (id, k) {
      var g = layers[id], def = defs[id];
      if (!g || !def) return;
      if (picture(def)) { g.setOpacity(k); return; }                  // a picture's slider is its opacity
      factor[id] = k;
      g.setStyle(function (f) { return styleFor(def, f); });
      if (casings[id]) casings[id].setStyle(function (f) { return casingFor(def, f); });
    };
    E.setTime = function (i, mode) {
      timeIndex = i; timeMode = mode || "period";
      cfg.layers.forEach(function (def) {
        if (!def.time || !layers[def.id]) return;
        var g = layers[def.id];
        if (casings[def.id]) { casings[def.id].clearLayers(); casings[def.id].addData(data[def.id]); }
        if (glows[def.id]) glows[def.id].eachLayer(function (x) { x.clearLayers(); x.addData(data[def.id]); });
        g.clearLayers();
        g.addData(data[def.id]);
        bindLabels(def.id);
      });
      thinLabels();
    };

    // ---- feature labels: the layers the MapSpec labels get a permanent tooltip per point, shown from the zoom the data fits at
    var labelled = {};
    function bindLabels(layerId) {
      (cfg.featureLabels || []).forEach(function (fl) {
        if (fl.layer !== layerId) return;
        var g = layers[fl.layer];
        labelled[fl.layer] = [];
        if (!g) return;
        g.eachLayer(function (lyr) {
          var v = (lyr.feature && lyr.feature.properties || {})[fl.field];
          if (v == null || v === "" || lyr.feature.properties._pe) return;      // an area's outline is no second area
          if (lyr.getLatLng) {
            lyr.bindTooltip(String(v), { permanent: true, direction: "right", offset: [4, 0], className: "gm-flabel", interactive: false, opacity: 1 });
          } else if (lyr.getBounds) {
            // 5.25.7 (run 16, issue 47-17): an area layer's label (a district's number) sits at the area's centre, as in print;
            // 5.25.15 (run 22, item 66): at its inner point (`_lp`) where it has one: a bent area's centre lay in the next district
            var lp = lyr.feature.properties._lp;
            if (lp) lyr.getCenter = function () { return L.latLng(lp[1], lp[0]); };
            lyr.bindTooltip(String(v), { permanent: true, direction: "center", className: "gm-flabel" + (lyr.feature.properties._ink ? " gm-flabel-lt" : ""), interactive: false, opacity: 1 });
          } else { return; }
          if (fl.color || fl.weight) lyr.on("tooltipopen", function (e) {
            var el = e.tooltip.getElement();
            if (el && fl.color) el.style.color = fl.color;
            if (el && fl.weight) el.style.fontWeight = fl.weight;
          });
          labelled[fl.layer].push(lyr);
        });
        // 5.27.0: the largest first (`_sk`, webmap.name_order), as the MapLibre page and the print place them
        labelled[fl.layer].sort(function (a, b) { return (a.feature.properties._sk || 0) - (b.feature.properties._sk || 0); });
      });
    }
    function buildLabels() { (cfg.featureLabels || []).forEach(function (fl) { bindLabels(fl.layer); }); buildContourLabels(); }

    // ---- 0.23.0: index contours carry their elevation at the deeper zooms, as on the MapLibre page (one label at each line's middle)
    var contourLabels = [];
    function buildContourLabels() {
      cfg.layers.forEach(function (def) {
        if (!def.contour || !def.contour.labels || !layers[def.id]) return;
        layers[def.id].eachLayer(function (lyr) {
          var p = (lyr.feature && lyr.feature.properties) || {};
          if (p._i !== 1 || p._e == null || !lyr.getLatLngs) return;
          var ll = lyr.getLatLngs(); while (ll.length && Array.isArray(ll[0]) && ll[0].length && !(ll[0] instanceof L.LatLng)) ll = ll[0];
          if (!ll.length || !(ll[0] instanceof L.LatLng)) return;
          var t = L.tooltip({ permanent: true, direction: "center", className: "gm-elev", interactive: false, opacity: 1 }).setLatLng(ll[Math.floor(ll.length / 2)]).setContent(String(p._e));
          contourLabels.push({ t: t, def: def });
        });
      });
      function show() {
        var z = map.getZoom();
        contourLabels.forEach(function (c) {
          var on = z >= (c.def.contour.label_zoom || 0) && map.hasLayer(layers[c.def.id]);
          if (on && !map.hasLayer(c.t)) c.t.addTo(map); else if (!on && map.hasLayer(c.t)) map.removeLayer(c.t);
        });
      }
      if (contourLabels.length) { map.on("zoomend overlayadd overlayremove", show); show(); }
    }

    // ---- place, water and admin names: text labels tiered by zoom (Natural Earth's min_zoom), thinned by a greedy screen-space pass
    var namesLayer = L.layerGroup(), names = [];
    var TIER_RANK = { fit: 6, admin: 5, capital: 4, city: 3, water: 2, town: 1, village: 0 };
    function fitSize(n, z) {                              // 5.23.0 (T10): a fitted name doubles at each zoom level in, as its area does
      var px = n.fit.fs * Math.pow(2, z - n.fit.fz);
      if (n.fitPx !== px) { n.text.style.fontSize = px.toFixed(1) + "px"; n.fitPx = px; if (boxes) boxes.delete(n.text); }
      return px >= 7;                                     // too small to read at this zoom: hidden (area_names.PAGE_MIN_PX)
    }
    function nameIcon(p) {
      var box = document.createElement("div");
      box.className = "gm-name gm-name-" + p.tier + (p.on ? " gm-name-on" : "") + (p.asis ? " gm-name-asis" : "");
      box.setAttribute("data-min-zoom", String(p.min_zoom || 0));
      if (p.kind === "place") { var dot = document.createElement("span"); dot.className = "gm-name-dot"; box.appendChild(dot); }
      var txt = document.createElement("span"); txt.className = "gm-name-text"; txt.textContent = String(p.name); box.appendChild(txt);
      if (p.tier === "fit") {                            // 5.23.0 (T10): a name that fills its area: centred, turned, its size set by fitSize
        txt.style.left = "0"; txt.style.top = "0"; txt.style.whiteSpace = "nowrap"; txt.style.fontWeight = String(p.w || 600);
        txt.style.transform = "translate(-50%,-50%) rotate(" + (p.rot || 0) + "deg)";
      }
      return { icon: L.divIcon({ html: box, className: "gm-name-icon", iconSize: [0, 0], iconAnchor: [0, 0] }), box: box, text: txt };
    }
    function buildNames() {
      if (!(cfg.names && cfg.names.on && data[cfg.names.id])) return;
      (data[cfg.names.id].features || []).forEach(function (f) {
        var p = f.properties || {}, c = f.geometry && f.geometry.coordinates;
        if (!c) return;
        var ic = nameIcon(p);
        var m = L.marker([c[1], c[0]], { icon: ic.icon, interactive: false, keyboard: false });
        m.addTo(namesLayer);
        names.push({ marker: m, box: ic.box, text: ic.text, ll: L.latLng(c[1], c[0]), minZoom: p.min_zoom || 0, maxZoom: p.max_zoom || 99,
                     prio: (TIER_RANK[p.tier] || 0) * 1e10 + (p.prio || 0), fit: p.tier === "fit" ? { fs: p.fs, fz: p.fz } : null });
      });
      names.sort(function (a, b) { return b.prio - a.prio; });
      namesLayer.addTo(map);
    }
    E.setNamesVisible = function (on) { if (on) namesLayer.addTo(map); else map.removeLayer(namesLayer); thinLabels(); };
    E.namesVisible = function () { return map.hasLayer(namesLayer); };

    // The collision pass. A label's box relative to its anchor point never changes (the label is drawn at a fixed size whatever the zoom),
    // so it is measured from the page once and cached; every later pass works it out from the anchor's screen position alone (TODO M10).
    var boxes = typeof WeakMap === "function" ? new WeakMap() : null;
    function overlaps(a, b) { return a.left < b.right && b.left < a.right && a.top < b.bottom && b.top < a.bottom; }
    function boxOf(el, ll, view) {
      var pt = map.latLngToContainerPoint(ll), c = boxes && boxes.get(el);
      if (!c) {
        var r = el.getBoundingClientRect();
        if (r.width === 0 && r.height === 0) return null;
        // 5.25.16 (run 23, item 67): measured from the name's own marker (a point, no size), not from where the map says it is: a name measured
        // while a phone's first view was still moving kept a wrong box, and "South Boston" was written over "Boston"
        var host = el.closest && el.closest(".gm-name-icon"), o = host ? host.getBoundingClientRect() : null;
        c = { dx: r.left - (o ? o.left : view.left + pt.x), dy: r.top - (o ? o.top : view.top + pt.y), w: r.width, h: r.height };
        if (boxes) boxes.set(el, c);
      }
      return { left: pt.x + c.dx, top: pt.y + c.dy, right: pt.x + c.dx + c.w, bottom: pt.y + c.dy + c.h };
    }
    function thinLabels() {
      // data labels first (they belong to the map's own point), then names by tier and size; whatever would overlap an accepted box is hidden
      if (!map) return;
      var z = map.getZoom(), view = map.getContainer().getBoundingClientRect(), size = map.getSize(), taken = [];
      [].forEach.call(document.querySelectorAll("#gm-rail, .gm-chipbar, .gm-caption.gm-has, #gm-flegend"), function (el) {
        var r = el.getBoundingClientRect();
        if (r.width && r.height && el.offsetParent !== null) taken.push({ left: r.left - view.left - 4, top: r.top - view.top - 4, right: r.right - view.left + 4, bottom: r.bottom - view.top + 4 });
      });
      // 5.25.15 (run 22, item 64): a summit's name lay over the next summit's triangle; a point's label that would cover another point of its
      // layer goes to the left of its point, above it or below it, where it covers none
      function clearSide(el, ll, b, pts) {
        var p = map.latLngToContainerPoint(ll), w = b.right - b.left, h = b.bottom - b.top, gap = Math.max(4, b.left - p.x);
        var at = [[0, 0], [p.x - gap - w - b.left, 0], [p.x - w / 2 - b.left, p.y - gap - h - b.top], [p.x - w / 2 - b.left, p.y + gap - b.top]];
        function shifted(o) { return { left: b.left + o[0], top: b.top + o[1], right: b.right + o[0], bottom: b.bottom + o[1] }; }
        for (var i = 0; i < at.length; i++) {
          var q = shifted(at[i]);
          var hit = pts.some(function (m) { return (Math.abs(m.x - p.x) > 1 || Math.abs(m.y - p.y) > 1) && m.x > q.left - 4 && m.x < q.right + 4 && m.y > q.top - 3 && m.y < q.bottom + 3; });
          if (!hit && !taken.some(function (t) { return overlaps(q, t); })) {
            var m0 = el._gmM || [0, 0];
            el.style.margin = i ? (m0[1] + at[i][1]).toFixed(0) + "px 0 0 " + (m0[0] + at[i][0]).toFixed(0) + "px" : "";
            return q;
          }
        }
        el.style.margin = "";
        return b;
      }
      function consider(el, measureEl, ll, show, whole, pts) {
        if (!el) return;
        if (!show) { el.classList.add("gm-hidden"); return; }
        el.classList.remove("gm-hidden");
        if (pts && !(boxes && boxes.get(el))) {
          el.style.margin = "";
          var cs = getComputedStyle(el); el._gmM = [parseFloat(cs.marginLeft) || 0, parseFloat(cs.marginTop) || 0];     // Leaflet's own margin of a side label
        }
        var b = boxOf(measureEl || el, ll, view);
        if (b && pts) b = clearSide(el, ll, b, pts);
        if (!b || b.right < 0 || b.left > size.x || b.bottom < 0 || b.top > size.y) return;
        // 5.25.12 (run 19, issue 56-14): a place name cut by the map's edge read as a stray fragment ('end' of Gila Bend on a phone); a
        // name is shown whole or not at all
        if (whole && (b.left < 0 || b.top < 0 || b.right > size.x || b.bottom > size.y)) { el.classList.add("gm-hidden"); return; }
        var pad = 2, box = { left: b.left - pad, top: b.top - pad, right: b.right + pad, bottom: b.bottom + pad };
        for (var i = 0; i < taken.length; i++) { if (overlaps(box, taken[i])) { el.classList.add("gm-hidden"); return; } }
        taken.push(box);
      }
      Object.keys(labelled).forEach(function (lid) {
        var all = labelled[lid].filter(function (l) { return l.getLatLng && map.hasLayer(l); });
        var pts = all.length > 1 && all.length <= 400 ? all.map(function (l) { return map.latLngToContainerPoint(l.getLatLng()); }) : null;
        labelled[lid].forEach(function (lyr) {
          var tt = lyr.getTooltip && lyr.getTooltip();
          var el = tt && tt.getElement && tt.getElement();
          consider(el, null, lyr.getLatLng ? lyr.getLatLng() : lyr.getBounds().getCenter(), z >= (cfg.labelZoom || 0) && map.hasLayer(lyr), true, lyr.getLatLng ? pts : null);
          // 5.25.15 (run 22, item 64): 'Loch' of Lochnagar at a phone's edge: a feature's name is shown whole or not at all, as a place's is
        });
      });
      if (map.hasLayer(namesLayer)) {
        names.forEach(function (n) {
          var big = n.fit ? fitSize(n, z) : true;
          consider(n.marker.getElement() ? n.box : null, n.text, n.ll, big && z >= n.minZoom && z <= n.maxZoom, true);
        });
      }
    }

    // ---- popups, search, measure
    E.popup = function (lng, lat, node) { L.popup({ maxWidth: 280 }).setLatLng([lat, lng]).setContent(node).openOn(map); };
    E.goTo = function (t) {
      if (t.bbox) map.fitBounds([[t.bbox[1], t.bbox[0]], [t.bbox[3], t.bbox[2]]], { maxZoom: t.maxZoom || 9, animate: !reduce });
      else map.setView([t.lat, t.lng], Math.min(cfg.maxZoom, t.zoom || 12), { animate: !reduce });
    };
    // a story chapter's view (M15): Leaflet is always flat and north up, so a chapter's pitch and bearing are not drawn here
    var pad = { top: 0, right: 0, bottom: 0, left: 0 };
    E.has3D = false;
    E.is3D = function () { return false; };
    E.setPadding = function (p) { pad = Object.assign(pad, p || {}); };
    E.flyTo = function (v, animate) {
      var anim = !reduce && animate !== false, o = { paddingTopLeft: [pad.left + 20, pad.top + 20], paddingBottomRight: [pad.right + 20, pad.bottom + 20], animate: anim };
      if (v.bbox) map[anim ? "flyToBounds" : "fitBounds"]([[v.bbox[1], v.bbox[0]], [v.bbox[3], v.bbox[2]]], Object.assign(o, { maxZoom: cfg.maxZoom, duration: 1.6 }));
      else if (anim) map.flyTo([v.center[1], v.center[0]], Math.min(cfg.maxZoom, v.zoom || map.getZoom()), { duration: 1.6 });
      else map.setView([v.center[1], v.center[0]], Math.min(cfg.maxZoom, v.zoom || map.getZoom()), { animate: false });
    };
    var mGroup = null;
    E.drawMeasure = function (pts, closed) {
      if (mGroup) { map.removeLayer(mGroup); mGroup = null; }
      if (!pts.length) return;
      mGroup = L.layerGroup();
      var lls = pts.map(function (p) { return [p[1], p[0]]; });
      var o = { pane: "gm-measure", renderer: renderers["gm-measure"], color: tk.emphasis, weight: 2.5, opacity: 1, dashArray: "6 4", interactive: false };
      if (closed && lls.length >= 3) { o.fillColor = tk.emphasis; o.fillOpacity = 0.12; L.polygon(lls, o).addTo(mGroup); }
      else if (lls.length >= 2) L.polyline(lls, o).addTo(mGroup);
      lls.forEach(function (ll) {
        L.circleMarker(ll, { pane: "gm-measure", renderer: renderers["gm-measure"], radius: 4, color: tk.emphasis, weight: 2, fillColor: tk.legend_bg, fillOpacity: 1, interactive: false }).addTo(mGroup);
      });
      mGroup.addTo(map);
    };
    return E;
  }
})();
