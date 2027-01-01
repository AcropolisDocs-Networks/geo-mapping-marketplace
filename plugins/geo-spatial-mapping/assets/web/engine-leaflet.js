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
    var cmp = cfg.compare, cmpX = null, cmpSoon = 0;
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
      // ...and an area's corners at whole pixels, which gave a small circle a ragged edge
      var area = L.Polygon && L.Polygon.prototype;
      if (area && area._projectLatlngs) area._projectLatlngs = function (ll, out, box) {
        if (!ll.length || !("lat" in ll[0])) { for (var j = 0; j < ll.length; j++) this._projectLatlngs(ll[j], out, box); return; }
        var from = this._map.getPixelOrigin(), m = this._map;
        out.push(ll.map(function (x) { var p = m.project(x).subtract(from); box.extend(p); return p; }));
      };
      map = L.map("gm-map", {
        minZoom: cfg.minZoom, maxZoom: cfg.maxZoom, zoomControl: false, attributionControl: false,
        maxBounds: cfg.maxBounds, maxBoundsViscosity: 0.8, preferCanvas: true,
        zoomAnimation: !reduce, fadeAnimation: !reduce, markerZoomAnimation: !reduce, zoomSnap: 0.5
      });
      E.map = map;
      // the pan back into the page's bounds rounds the zoom, and the opening view was cut at an edge: it pans, and the zoom stays
      var pan = map.panInsideBounds;
      map.panInsideBounds = function (b, o) {
        var snap = map.options.zoomSnap;
        map.options.zoomSnap = 0;
        try { return pan.call(map, b, o); } finally { map.options.zoomSnap = snap; }
      };
      bounds = L.latLngBounds([cfg.bounds[1], cfg.bounds[0]], [cfg.bounds[3], cfg.bounds[2]]);
      E.resetView();
      buildBundled();
      buildPanes();
      cfg.layers.forEach(buildLayer);
      buildOvers();
      zoomLayers();
      map.on("zoomend", zoomLayers);
      map.on("zoomend resize", sizeMarks);
      buildLabels();
      buildNames();
      map.on("zoomend moveend", thinLabels);
      map.whenReady(function () { setTimeout(thinLabels, 0); });
      // 5.24.0 (audit PAR-18): the system or systems the print scale bar shows (cfg.metric, cfg.imperial), not always both
      if (cfg.controls.scale) L.control.scale({ position: "bottomleft", metric: cfg.metric !== false, imperial: !!cfg.imperial, maxWidth: 120 }).addTo(map);
      map.on("click", function (e) {
        clickFns.forEach(function (fn) { fn(e.latlng.lng, e.latlng.lat); });
        if (measuring || (answered && answered === e.originalEvent)) return;
        ctx.clicked(hitsAt(e.latlng, null), e.latlng.lng, e.latlng.lat);        // a line or a dot a few pixels off, or an empty place
      });
      map.on("moveend", function () { moveFns.forEach(function (fn) { fn(); }); });
      map.on("move", clipPanes);
      map.on("resize", clipPanes);
      ready();
    };

    // the page's opening view (view.js): the box whole in the part of the map that nothing lies over, at its own zoom and not a rounded one
    E.resetView = function () {
      var el = map.getContainer(), r = gmapView.room(el, cfg), l = gmapView.first(cfg, r, gmapView.withLabels(cfg, data, cfg.bounds)), snap = map.options.zoomSnap;
      gmapView.clear(r, cfg, data, l.box, l.label);
      var o = gmapView.opening(l.box, r, [cfg.minZoom, cfg.maxZoom]);
      map.options.zoomSnap = 0;
      try { map.setView([o.center[1], o.center[0]], o.zoom, { animate: false }); } finally { map.options.zoomSnap = snap; }
      openZoom = o.zoom;
      sizeMarks();
    };
    // the marks of a small screen (view.js marks): drawn again only when their size changes
    var openZoom = null, markK = 1, crowdZoom = null;
    function crowd(s) {                                                // a crowd of dots opens small and doubles with each zoom step
      return s.dense ? Math.min(1, s.dense.k * Math.pow(2, map.getZoom() - s.dense.zoom)) : 1;
    }
    function sizeMarks() {
      var k = Math.round(20 * gmapView.marks(map.getSize().x, map.getZoom(), openZoom == null ? map.getZoom() : openZoom)) / 20;
      var crowds = crowdZoom !== map.getZoom() && Object.keys(defs).some(function (id) { return (defs[id].style || {}).dense; });
      if (k === markK && !crowds) return;
      markK = k;
      crowdZoom = map.getZoom();
      Object.keys(layers).forEach(function (id) {
        var def = defs[id], g = layers[id];
        if (!def || def.kind === "polygon" || picture(def) || !g || !g.setStyle) return;
        g.setStyle(function (f) { return styleFor(def, f); });
        if (casings[id]) casings[id].setStyle(function (f) { return casingFor(def, f); });
      });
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
      (cfg.bundled || []).filter(function (b) { return !b.over; }).forEach(function (b) {
        var st = {};
        for (var k in b.style) { if (Object.prototype.hasOwnProperty.call(b.style, k)) st[k] = b.style[k]; }
        st.className = "gm-bundled";
        // an area with a cut edge (_pc) is filled only; its own outline follows it as a line (_pe)
        var fillOnly = Object.assign({}, st, { stroke: false }), lineOnly = Object.assign({}, st, { fill: false });
        L.geoJSON(data[b.id], { interactive: false, pane: "gm-bundled", renderer: bundledRenderer,
          style: function (f) { var p = f.properties || {}; return p._pc ? fillOnly : p._pe ? lineOnly : st; } }).addTo(bundled).gmWin = b;
      });
      bundled.addTo(map);
      // the finer outlines while the whole view lies in their window, the whole coarse world in any other
      function groundOf() {
        var c = map.getCenter(), s = map.getSize(), turn = 256 * Math.pow(2, map.getZoom());
        bundled.eachLayer(function (g) {
          if (!g.gmWin.within && !g.gmWin.past && !g.gmWin.near) return;
          var on = gmapView.ground(g.gmWin, c.lng, c.lat, s.x, s.y, turn, openZoom == null ? 0 : openZoom - map.getZoom());
          g.eachLayer(function (p) { var e = p.getElement && p.getElement(); if (e) e.style.display = on ? "" : "none"; });
        });
      }
      map.on("zoomend moveend resize", groundOf);
      groundOf();
      // past the zoom where the generalized background holds its shape, it is faded so it is not read as a position reference
      function fadeBundled() { map.getContainer().classList.toggle("gm-faint", map.getZoom() > (cfg.bundledDetailZoom || 8)); }
      map.on("zoomend", fadeBundled);
      fadeBundled();
    }
    // lakes, rivers and borders again over a layer that hides them: they go with it, and under a tile basemap the tiles are the ground
    var overs = {};
    function buildOvers() {
      (cfg.bundled || []).forEach(function (b) {
        if (!b.over || !defs[b.over]) return;
        var pic = picture(defs[b.over]), pane = pic ? "gm-over-pic" : paneFor(defs[b.over]), o = { interactive: false, pane: pane };
        if (pic && !map.getPane(pane)) { map.createPane(pane).style.zIndex = 430; map.getPane(pane).style.pointerEvents = "none"; }
        if (!pic && renderers[pane]) o.renderer = renderers[pane];
        o.style = function (f) {
          var p = f.properties || {}, line = b.lines || p._pe;
          return Object.assign({}, b.style, o.renderer ? { renderer: o.renderer } : {}, { interactive: false, pane: pane, fill: !line, stroke: !p._pc && b.style.weight > 0 });
        };
        (overs[b.over] = overs[b.over] || []).push({ b: b, g: L.geoJSON(data[b.data], o) });
      });
      map.on("zoomend moveend resize", showOvers);
      showOvers();
    }
    function showOvers() {
      var c = map.getCenter(), s = map.getSize(), turn = 256 * Math.pow(2, map.getZoom()), moved = false;
      var tiles = !!(activeBase && tileLayers[activeBase] && map.hasLayer(tileLayers[activeBase]));
      cfg.layers.forEach(function (d) {
        (overs[d.id] || []).forEach(function (x) {
          var rough = !x.b.lines && !x.b.detail && map.getZoom() > (cfg.bundledDetailZoom || 8);      // a generalized lake would hide the data's shore
          var on = !tiles && !rough && shown(d.id) && map.hasLayer(shown(d.id)) && gmapView.ground(x.b, c.lng, c.lat, s.x, s.y, turn, openZoom == null ? 0 : openZoom - map.getZoom());
          if (!!on === map.hasLayer(x.g)) return;
          if (on) { x.g.addTo(map); moved = true; } else map.removeLayer(x.g);
        });
      });
      if (moved && cfg.layers.length) restack(null);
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
    E.zoomEnds = function () { var z = map.getZoom(); return { near: z >= map.getMaxZoom() - 0.01, far: z <= map.getMinZoom() + 0.01 }; };
    E.zoomBy = function (d) { map.setZoom(map.getZoom() + d, { animate: !reduce }); };
    E.getBearingPitch = function () { return { bearing: 0, pitch: 0 }; };
    E.resetNorth = function () {};
    E.onRotate = function () {};
    E.resize = function () { map.invalidateSize({ animate: false }); thinLabels(); };
    E.namesShown = function () {                                          // as on the other engine
      if (!namesLayer || !map.hasLayer(namesLayer)) return [];
      return names.filter(function (n) { return n.marker.getElement() && !n.box.classList.contains("gm-hidden") && map.getBounds().contains(n.ll); }).map(function (n) {
        var p = map.latLngToContainerPoint(n.ll), q = n.props;
        return { t: q.name, place: q.kind === "place", must: !!q.must, out: !!q.out, x: Math.round(p.x), y: Math.round(p.y) };
      });
    };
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
      clearTimeout(cmpSoon); cmpSoon = setTimeout(thinLabels, 200);       // the names under the divider's tags give way where it comes to rest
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
    var chNow = "";                                                     // the open story chapter, whose names are shown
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
        return { color: heavy ? def.contour.index_stroke : (p._c || s.stroke), weight: (heavy ? def.contour.index_weight : (p._w || s.weight)) * hs * markK, opacity: op,
                 dashArray: p._d || s.dash || null, lineCap: "round" };
      }
      // 5.24.0 (audit PAR-05): a point's outline at the layer's own strength too (a supporting layer is quiet all through)
      var dk = crowd(s);
      return { radius: (p._r || s.radius) * hs * markK * dk, fillColor: ink || s.fill, fillOpacity: s.fillOpacity * k, color: edge, weight: (s.pointWeight === 0 ? 0 : (s.pointWeight || 1)) * markK * dk, stroke: s.pointWeight !== 0, opacity: op };
    }
    // 5.23.0 (map-types spec T4): the print's glow as stacked see-through paths under the layer (no filter): each pass wider and fainter,
    // in the feature's own colour, so the glow never carries a value alone
    function glowLayer(def, pane, rend) {
      var g = def.style.glow, s = def.style, grp = L.layerGroup(), P = g.passes || 3;
      for (var k = P; k >= 1; k--) {
        (function (f, op) {
          var o = { interactive: false, filter: def.time ? timeOk : null,
                    style: function (ft) { var p = (ft && ft.properties) || {}, c = p._c || (def.kind === "line" ? s.stroke : s.fill);
                      return { color: c, weight: ((def.kind === "line" ? (p._w || s.weight) : 0) + 2 * g.line_px * f) * markK, opacity: op * (factor[def.id] == null ? 1 : factor[def.id]),
                               fill: false, lineCap: "round", lineJoin: "round", interactive: false }; },
                    pointToLayer: function (ft, ll) { var p = (ft && ft.properties) || {};
                      return L.circleMarker(ll, { radius: ((p._r || s.radius) + g.px * f) * markK, stroke: false, fillColor: p._c || s.fill,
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
      return { color: c.color, weight: w * markK, opacity: c.opacity * k, lineCap: "round", lineJoin: "round", interactive: false };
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
    var clusterGroups = {}, answered = null;       // answered: the click a feature has taken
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
        var size = n < 100 ? 26 : n < 1000 ? 32 : n < 3000 ? 42 : n < 10000 ? 50 : n < 30000 ? 58 : 68;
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
        if (def.fade) {                                 // relief: gone where its cells are wider than what they show
          var ease = function () { im.setOpacity(def.opacity * Math.max(0, Math.min(1, (def.fade[1] - map.getZoom()) / (def.fade[1] - def.fade[0])))); };
          map.on("zoomend", ease); im.on("add", ease);
        }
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
      if (def.kind === "polygon") opts.smoothFactor = 0.2;      // Leaflet's own step of a pixel cut a circle to a figure of fourteen sides
      var g = L.geoJSON(data[def.id], opts);
      g.on("click", function (e) {
        if (measuring || !e.layer || !e.layer.feature) return;
        answered = e.originalEvent;
        if (ctx.onFeature) ctx.onFeature(def, e.layer.feature.properties || {});
        ctx.clicked(hitsAt(e.latlng, { def: def, f: e.layer.feature }), e.latlng.lng, e.latlng.lat);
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
      var past = id == null;
      cfg.layers.forEach(function (d) {
        if (past) [glows[d.id], casings[d.id], shown(d.id)].concat((overs[d.id] || []).map(function (x) { return x.g; })).forEach(function (g) { if (g && map.hasLayer(g) && g.bringToFront) g.bringToFront(); });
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
      showOvers();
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
      chHl = lid ? { layer: lid, key: "," + i + "," } : null; chNow = "," + i + ",";
      map.getContainer().classList.toggle("gm-faded", !!lid && (defs[lid] || {}).kind === "polygon");
      (all || []).forEach(function (id) {
        var g = layers[id], def = defs[id];
        if (!g || !def || picture(def) || !g.setStyle) return;
        g.setStyle(function (f) { return styleFor(def, f); });
        if (id === lid && g.eachLayer) g.eachLayer(function (lyr) {                    // the picked features over the faded rest
          if (lyr.feature && hlState(def, lyr.feature.properties || {}) === 1 && lyr.bringToFront) lyr.bringToFront(); });
      });
      thinLabels();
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
          // before the name is bound: on a layer that is already drawn it opens at once
          if (fl.color || fl.weight) lyr.on("tooltipopen", function (e) {
            var el = e.tooltip.getElement();
            if (el && fl.color) el.style.color = fl.color;
            if (el && fl.weight) el.style.fontWeight = fl.weight;
          });
          if (lyr.getLatLng) {
            lyr.bindTooltip(String(v), { permanent: true, direction: fl.alone ? "center" : "right", offset: [fl.alone ? 0 : 4, 0], className: "gm-flabel", interactive: false, opacity: 1 });
          } else if (lyr.getBounds) {
            // 5.25.7 (run 16, issue 47-17): an area layer's label (a district's number) sits at the area's centre, as in print;
            // 5.25.15 (run 22, item 66): at its inner point (`_lp`) where it has one: a bent area's centre lay in the next district
            var lp = lyr.feature.properties._lp;
            if (lp) lyr.getCenter = function () { return L.latLng(lp[1], lp[0]); };
            lyr.bindTooltip(String(v), { permanent: true, direction: fl.along ? "top" : "center", className: "gm-flabel" + (lyr.feature.properties._ink ? " gm-flabel-lt" : ""), interactive: false, opacity: 1 });
          } else { return; }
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
    var TIER_RANK = { chapter: 7, fit: 6, admin: 5, capital: 4, city: 3, country: 2.5, water: 2, town: 1, village: 0 };
    function fitSize(n, z) {                              // 5.23.0 (T10): a fitted name doubles at each zoom level in, as its area does
      var px = n.fit.fs * Math.pow(2, z - n.fit.fz);
      if (n.fitPx !== px) { n.text.style.fontSize = px.toFixed(1) + "px"; n.fitPx = px; if (boxes) boxes.delete(n.text); }
      return px >= 7;                                     // too small to read at this zoom: hidden (area_names.PAGE_MIN_PX)
    }
    function nameIcon(p) {
      var box = document.createElement("div");
      box.className = "gm-name gm-name-" + p.tier + (p.on ? " gm-name-on" + (p.on > 1 ? "2" : "") : "") + (p.out ? " gm-name-out" : "") + (p.asis ? " gm-name-asis" : "") + (p.wet ? " gm-name-wet" : "") + (p.beside ? " gm-name-beside" : "");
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
        names.push({ props: p, marker: m, box: ic.box, text: ic.text, ll: L.latLng(c[1], c[0]), minZoom: p.min_zoom || 0, maxZoom: p.max_zoom || 99,
                     prio: (p.must ? 1e12 : 0) + (p.wide ? 4.5 : TIER_RANK[p.tier] || 0) * 1e10 * (p.out ? 0.001 : 1) + (p.prio || 0), fit: p.tier === "fit" ? { fs: p.fs, fz: p.fz } : null });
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
    // 5.29.0 (first pass, name-over-data): where the data's own symbols stand, as boxes on the screen: a place name gives way to them, or takes its other side
    function dots(size) {
      var out = [];
      cfg.layers.forEach(function (d) {
        var g = shown(d.id);
        if (!g || !g.eachLayer || !map.hasLayer(g) || out.length > 3000) return;
        if (clusterGroups[d.id]) {
          var o = map.getContainer().getBoundingClientRect();
          Array.prototype.forEach.call(map.getPanes().markerPane.querySelectorAll(".gm-cluster"), function (el) {
            var b = el.getBoundingClientRect(); out.push({ left: b.left - o.left, top: b.top - o.top, right: b.right - o.left, bottom: b.bottom - o.top });
          });
        }
        (clusterGroups[d.id] ? layers[d.id] : g).eachLayer(function (l) {
          if (!l.getLatLng || !map.hasLayer(l)) return;
          var q = map.latLngToContainerPoint(l.getLatLng()), ic = l.options.icon && l.options.icon.options.iconSize, k = l.getRadius ? l.getRadius() : ic ? (ic[0] || ic.x || 10) / 2 : 5;
          if (l.options.opacity === 0 && l.options.fillOpacity === 0 || q.x < -k || q.y < -k || q.x > size.x + k || q.y > size.y + k) return;
          out.push({ left: q.x - k, top: q.y - k, right: q.x + k, bottom: q.y + k });
        });
      });
      return out;
    }
    // where else a name may stand: a town's on the left of its dot, over it or under it, the largest town's further off as well; a country's a line or two up or down
    var BARE_PX = 14;                     // so near a point of the map that has no name of its own, no town is named
    var NAME_SLACK = 0.05;                // zooms: a phone that opened at 5.997 left out every town that has its name from 6
    function sides(n, b, x, main) {
      if (n.props.kind === "place") {
        var left = n.left = 2 * x - b.left - b.right, h = b.bottom - b.top, at = [0, 0, left, 0, left / 2, h, left / 2, -h];
        for (var k = 1.5; n === main && k < 4; k++) at.push(0, k * h, 0, -k * h, left, k * h, left, -k * h, left / 2, (k + 0.5) * h, left / 2, -(k + 0.5) * h);
        return at;
      }
      if (n.props.msg) { var hh = b.bottom - b.top; return [0, 0, 0, hh, 0, -hh, 0, 2 * hh, 0, -2 * hh]; }     // 5.32.3 (62-22): a quarter the message names
      return n.props.kind === "country" ? [0, 0, 0, 16, 0, -16, 0, 30, 0, -30] : [0, 0];
    }
    function thinLabels() {
      // data labels first (they belong to the map's own point), then names by tier and size; whatever would overlap an accepted box is hidden
      if (!map) return;
      var z = map.getZoom(), view = map.getContainer().getBoundingClientRect(), size = map.getSize(), taken = gmapView.over(map.getContainer());
      // 5.25.15 (run 22, item 64): a summit's name lay over the next summit's triangle; a point's label that would cover another point of its
      // layer goes to the left of its point, above it or below it, where it covers none
      function clearSide(el, ll, b, pts, runs) {
        var p = map.latLngToContainerPoint(ll), w = b.right - b.left, h = b.bottom - b.top, gap = Math.max(4, b.left - p.x);
        var at = [[0, 0], [p.x - gap - w - b.left, 0], [p.x - w / 2 - b.left, p.y - gap - h - b.top], [p.x - w / 2 - b.left, p.y + gap - b.top]], over = runs && gmapSides.foreign(runs, p.x, p.y);
        if (over) at.push([0, -0.7 * h], [0, 0.7 * h], [at[1][0], -0.7 * h], [at[1][0], 0.7 * h]);
        function shifted(o) { return { left: b.left + o[0], top: b.top + o[1], right: b.right + o[0], bottom: b.bottom + o[1] }; }
        for (var i = 0; i < at.length; i++) {
          var q = shifted(at[i]);
          var hit = pts.some(function (m) { return (Math.abs(m.x - p.x) > 1 || Math.abs(m.y - p.y) > 1) && m.x > q.left - 4 && m.x < q.right + 4 && m.y > q.top - 3 && m.y < q.bottom + 3; });
          if (!hit && !(over && over(q)) && !taken.some(function (t) { return overlaps(q, t); })) {
            var m0 = el._gmM || [0, 0];
            el.style.margin = i ? (m0[1] + at[i][1]).toFixed(0) + "px 0 0 " + (m0[0] + at[i][0]).toFixed(0) + "px" : "";
            return q;
          }
        }
        el.style.margin = "";
        return over && over(b) ? null : b;                 // on a map of lines a name keeps off the lines its point is not on, or waits for a closer zoom
      }
      // an area's name that would lie on another name goes up, down or aside within its own area before it is left out: the small districts of a
      // city had none, and could be told only by matching colours
      function within(el, ll, b, shape) {
        var free = function (q) { return q.left >= 0 && q.top >= 0 && q.right <= size.x && q.bottom <= size.y && !taken.some(function (t) { return overlaps(q, t); }); };
        var w = b.right - b.left, h = b.bottom - b.top, m0 = el._gmM || [0, 0];
        el.style.margin = "";
        for (var r = 0; r < 4; r++) {
          for (var k = 0; k < (r ? 8 : 1); k++) {
            var dx = r * 0.4 * w * Math.round(Math.cos(k * Math.PI / 4)), dy = r * 1.2 * h * Math.round(Math.sin(k * Math.PI / 4));
            var q = { left: b.left + dx, top: b.top + dy, right: b.right + dx, bottom: b.bottom + dy };
            if (!free({ left: q.left - 2, top: q.top - 2, right: q.right + 2, bottom: q.bottom + 2 })) continue;
            var on = map.containerPointToLatLng([(q.left + q.right) / 2, (q.top + q.bottom) / 2]);
            if (r && !window.gmapFind.inside(shape, on.lng, on.lat)) continue;
            if (r) el.style.margin = (m0[1] + dy).toFixed(0) + "px 0 0 " + (m0[0] + dx).toFixed(0) + "px";
            return q;
          }
        }
        return b;
      }
      function consider(el, measureEl, ll, show, whole, pts, shape, runs) {
        if (!el) return;
        if (!show) { el.classList.add("gm-hidden"); return; }
        el.classList.remove("gm-hidden");
        if ((pts || shape) && !(boxes && boxes.get(el))) {
          el.style.margin = "";
          var cs = getComputedStyle(el); el._gmM = [parseFloat(cs.marginLeft) || 0, parseFloat(cs.marginTop) || 0];     // Leaflet's own margin of a side label
        }
        var b = boxOf(measureEl || el, ll, view);
        if (b && pts && !(b = clearSide(el, ll, b, pts, runs))) { el.classList.add("gm-hidden"); return; }
        if (b && shape && !pts) b = within(el, ll, b, shape);
        if (!b || b.right < 0 || b.left > size.x || b.bottom < 0 || b.top > size.y) return;
        // 5.25.12 (run 19, issue 56-14): a place name cut by the map's edge read as a stray fragment ('end' of Gila Bend on a phone); a
        // name is shown whole or not at all
        if (whole && (b.left < 0 || b.top < 0 || b.right > size.x || b.bottom > size.y)) { el.classList.add("gm-hidden"); return; }
        var pad = 2, box = { left: b.left - pad, top: b.top - pad, right: b.right + pad, bottom: b.bottom + pad };
        for (var i = 0; i < taken.length; i++) { if (overlaps(box, taken[i])) { el.classList.add("gm-hidden"); return; } }
        box.el = el;
        taken.push(box);
      }
      function hitOf(q) { return function (t) { return overlaps(q, t); }; }
      function aside(n, x, y) {
        n.text.style.margin = x || y ? y.toFixed(0) + "px 0 0 " + x.toFixed(0) + "px" : "";
        if (n.props.onr == null) return;                    // the ground is dark on one side of its dot only: the ink of the side the name stands on
        var ink = x === 0 ? n.props.onr : x === n.left ? n.props.onl : 0;
        n.box.classList.toggle("gm-name-on", ink === 1); n.box.classList.toggle("gm-name-on2", ink === 2);
      }
      var bare = [];                                        // the map's own points left without their name at this zoom: a town's name beside one is read as its name
      Object.keys(labelled).forEach(function (lid) {
        var all = labelled[lid].filter(function (l) { return l.getLatLng && map.hasLayer(l); });
        var pts = all.length > 1 && all.length <= 400 ? all.map(function (l) { return map.latLngToContainerPoint(l.getLatLng()); }) : null;
        var off = ((cfg.featureLabels || []).filter(function (f) { return f.layer === lid; })[0] || {}).off;
        var runs = off && pts ? gmapSides.lines(data, off.filter(function (id) { return shown(id); }), null, function (c) { return map.latLngToContainerPoint([c[1], c[0]]); }, size.x, size.y) : null;
        labelled[lid].forEach(function (lyr) {
          var tt = lyr.getTooltip && lyr.getTooltip();
          var el = tt && tt.getElement && tt.getElement();
          if (el && !lyr.getLatLng && lyr.feature.properties._ink) {      // a name much wider than its area stands on the ground, where the light ink is lost
            var e = lyr.getBounds(), across = map.latLngToContainerPoint(e.getSouthEast()).x - map.latLngToContainerPoint(e.getNorthWest()).x;
            el.classList.toggle("gm-flabel-lt", 0.7 * el.offsetWidth < across);
          }
          // measured from where the name itself stands: the middle of an area's box lies off it, farther with every zoom, and a name kept clear of
          // that place was written over a town
          var stands = lyr.getLatLng ? lyr.getLatLng() : (tt && tt.getLatLng && tt.getLatLng()) || lyr.getBounds().getCenter();
          var g = lyr.feature && lyr.feature.geometry, area = g && g.type.indexOf("Polygon") >= 0 ? g : null;
          consider(el, null, stands, z >= (cfg.labelZoom || 0) && map.hasLayer(lyr), true, lyr.getLatLng ? pts : null, area, runs);
          if (pts && el && el.classList.contains("gm-hidden") && lyr.getLatLng && map.hasLayer(lyr) && z >= (cfg.labelZoom || 0)) {
            var at0 = map.latLngToContainerPoint(stands); bare.push({ left: at0.x - BARE_PX, right: at0.x + BARE_PX, top: at0.y - BARE_PX, bottom: at0.y + BARE_PX });
          }
          // 5.25.15 (run 22, item 64): 'Loch' of Lochnagar at a phone's edge: a feature's name is shown whole or not at all, as a place's is
        });
      });
      if (map.hasLayer(namesLayer)) {
        var marks = dots(size), some = false, crowded = null, own = null, main = names.filter(function (n) { return n.props.must; })[0];
        // the dots of the capital and the largest towns: none of their names is set over another's dot (Ottawa's stood on Montr\u00e9al, which then had none)
        var mains = names.filter(function (n) { return n.props.must && z >= n.minZoom - NAME_SLACK && z <= n.maxZoom; }).map(function (n) {
          var q = map.latLngToContainerPoint(n.ll); return { n: n, left: q.x - 4, right: q.x + 4, top: q.y - 4, bottom: q.y + 4 };
        });
        names.forEach(function (n) {
          var big = n.fit ? fitSize(n, z) : true, show = big && z >= n.minZoom - NAME_SLACK && z <= n.maxZoom && (!n.props.ch || n.props.ch.indexOf(chNow) >= 0), el = n.marker.getElement() ? n.box : null;
          if (!el || n.fit) { consider(el, n.text, n.ll, show, true); return; }
          if (!show) { el.classList.add("gm-hidden"); return; }
          el.classList.remove("gm-hidden"); own = null;
          var b = boxOf(n.text, n.ll, view), at = b ? sides(n, b, map.latLngToContainerPoint(n.ll).x, main) : [], done = false, far = false;
          if (n.props.kind === "place") {                   // its dot under a name of the data: a stray mark in another's word ("Los Angeles" set higher, its dot in "Crypto.com Arena")
            var c = map.latLngToContainerPoint(n.ll), spot = { left: c.x - 5, right: c.x + 5, top: c.y - 5, bottom: c.y + 5 };
            far = taken.some(function (t) { return t.el && overlaps(spot, t); });
            if (far && !n.props.must && !n.props.given) { el.classList.add("gm-hidden"); return; }
          }
          for (var i = 0; i < at.length && !done; i += 2) {
            var q = { left: b.left + at[i] - 2, top: b.top + at[i + 1] - 2, right: b.right + at[i] + 2, bottom: b.bottom + at[i + 1] + 2 };
            if (q.left < -2 || q.top < -2 || q.right > size.x + 2 || q.bottom > size.y + 2) continue;
            var hit = function (t) { return overlaps(q, t); };
            if (taken.some(hit) || (n.props.kind === "place" && bare.some(hit))) continue;
            var on = marks.concat(mains.filter(function (m) { return m.n !== n; })).filter(hit).length;
            if (on) { if (!own || on < own.on) own = { n: n, el: el, x: at[i], y: at[i + 1], q: q, on: on }; continue; }
            aside(n, at[i], at[i + 1]); far = far || i >= 8;
            taken.push(q); done = some = true;
          }
          if (!done && n.props.given && b) {          // a name the person asked for: where it covers the fewest of the data's own names, which wait for a closer view
            var least = null;
            for (i = 0; i < Math.min(at.length, 8); i += 2) {
              q = { left: b.left + at[i] - 2, top: b.top + at[i + 1] - 2, right: b.right + at[i] + 2, bottom: b.bottom + at[i + 1] + 2 };
              if (q.left < -2 || q.top < -2 || q.right > size.x + 2 || q.bottom > size.y + 2) continue;
              var under = taken.filter(hitOf(q));
              if (under.every(function (t) { return t.el; }) && (!least || under.length < least.under.length)) least = { x: at[i], y: at[i + 1], q: q, under: under };
            }
            if (least) {
              least.under.forEach(function (t) { t.el.classList.add("gm-hidden"); taken.splice(taken.indexOf(t), 1); });
              aside(n, least.x, least.y);
              taken.push(least.q); done = some = true;
            }
          }
          // the city the page is about, and a capital, is named among its stations, where it covers the fewest; so is a quarter the message names
          // (5.32.3, 62-22: Eastleigh stands among hundreds of Nairobi's site dots and the page left it out)
          if (!done && (n.props.must || n.props.msg) && own) {
            aside(n, own.x, own.y);
            taken.push(own.q); done = some = true;
          }
          n.box.classList.toggle("gm-name-far", far);
          if (!crowded) crowded = own;
          if (!done) el.classList.add("gm-hidden");
        });
        if (!some && crowded) {                             // far out, the data lies on every side of the one town: a map with no name at all says less
          crowded.el.classList.remove("gm-hidden");
          aside(crowded.n, crowded.x, crowded.y);
        }
      }
    }

    // ---- popups, search, measure
    E.popup = function (lng, lat, node) { L.popup({ maxWidth: 280 }).setLatLng([lat, lng]).setContent(node).openOn(map); };
    E.closePopup = function () { map.closePopup(); };
    // the thing clicked or found: its own outline, light under dark, over the data and under the names
    var markLayer = null;
    E.mark = function (whole, cut) {
      if (markLayer) { map.removeLayer(markLayer); markLayer = null; }
      if (!whole.length && !cut.length) return;
      if (!map.getPane("gm-mark")) { var pn = map.createPane("gm-mark"); pn.style.zIndex = 590; pn.style.pointerEvents = "none"; }
      var ring = function (f, ll) { return L.circleMarker(ll, { pane: "gm-mark", interactive: false, radius: 11, weight: 3, color: tk.label, fill: false }); };
      var draw = function (o) { return L.geoJSON({ type: "FeatureCollection", features: whole }, { pane: "gm-mark", interactive: false, pointToLayer: ring, style: function (f) { return f.geometry.type === "Point" ? {} : o; } }); };
      markLayer = L.layerGroup([draw({ fill: false, color: tk.legend_bg, weight: 6, opacity: 0.9, lineJoin: "round" }), draw({ fill: false, color: tk.label, weight: 2.5, opacity: 1, lineJoin: "round" })]).addTo(map);
    };
    // what a click means, the first the one meant: what the click hit, a dot or a line a few pixels off, then the areas from the top down, an area
    // drawn as an outline only last (it lies over everything inside it)
    var boxes = new WeakMap();
    function bare(d) { return !!d.style && d.style.fillOpacity === 0; }
    function hitsAt(ll, top) {
      var tol = ctx.tolerance(), G = window.gmapFind, at = function (lng, lat) { return map.latLngToContainerPoint([lat, lng]); }, q = map.latLngToContainerPoint(ll);
      var marks = [], areas = [], rims = [], deg = 360 / (256 * Math.pow(2, map.getZoom())) * (tol + 14);
      cfg.layers.slice().reverse().forEach(function (d) {
        if (!d.popup || d.quiet || !layers[d.id] || !E.isLayerVisible(d.id) || clusterGroups[d.id]) return;
        ((data[d.id] || {}).features || []).forEach(function (f) {
          if ((f.properties || {})._pe || (top && f === top.f) || (d.time && !timeOk(f)) || !tierOk(d, f)) return;
          var b = boxes.get(f);
          if (!b) { b = G.box(f.geometry); boxes.set(f, b); }
          if (ll.lng < b[0] - deg || ll.lng > b[2] + deg || ll.lat < b[1] - deg || ll.lat > b[3] + deg) return;
          if (d.kind === "polygon") { if (G.inside(f.geometry, ll.lng, ll.lat)) (bare(d) ? rims : areas).push({ def: d, p: f.properties || {}, f: f, g: f.geometry }); return; }
          var o = d.kind === "point" ? styleFor(d, f) : null;
          if (G.away(f.geometry, q.x, q.y, at) <= tol + (o && o.radius ? o.radius : 0)) marks.push({ def: d, p: f.properties || {}, f: f, g: f.geometry });
        });
      });
      if (!top) return G.meant(marks, areas, rims);
      var first = { def: top.def, p: top.f.properties || {}, f: top.f, g: top.f.geometry };       // the one on top under the pointer, before the others of its kind
      (top.def.kind !== "polygon" ? marks : bare(top.def) ? rims : areas).unshift(first);
      return G.meant(marks, areas, rims);
    }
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
      var anim = !reduce && animate !== false;
      gmapView.asked = null;
      if (v.bbox) {                                                        // a chapter opens as the page does (view.js)
        var vo = gmapView.opening(v.bbox, gmapView.room(map.getContainer(), cfg, pad), [cfg.minZoom, cfg.maxZoom]), snap = map.options.zoomSnap;
        map.options.zoomSnap = 0;
        try { map[anim ? "flyTo" : "setView"]([vo.center[1], vo.center[0]], vo.zoom, anim ? { duration: 1.6 } : { animate: false }); } finally { map.options.zoomSnap = snap; }
      }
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
