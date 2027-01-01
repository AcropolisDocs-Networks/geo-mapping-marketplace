/* gmap web map page: the MapLibre adapter. It draws the map for the engine-neutral controller (page.js) from the style the builder wrote
   (#gmap-style): GeoJSON sources filled from #gmap-data, large layers read from PMTiles archives embedded in the page through an in-memory
   source, the Inter glyphs from #gmap-glyphs, pictures from their data URIs. All of it goes through maplibregl.addProtocol, so nothing is
   fetched unless the person chose an online basemap. MapLibre counts 512-pixel tiles: its zoom is the page's minus one, converted here. */
(function () {
  "use strict";
  function webgl() {
    try { var c = document.createElement("canvas"); return !!(c.getContext("webgl2") || c.getContext("webgl")); } catch (e) { return false; }
  }
  window.gmapEngine = {
    name: "maplibre",
    unavailable: function () {
      if (typeof maplibregl === "undefined") return "the map library did not load";
      if (typeof pmtiles === "undefined") return "the tile reader did not load";
      if (!webgl()) return "this browser cannot draw WebGL maps";
      return null;
    },
    create: create
  };

  function b64buf(s) {
    var bin = atob(s), n = bin.length, u = new Uint8Array(n);
    for (var i = 0; i < n; i++) u[i] = bin.charCodeAt(i);
    return u.buffer;
  }

  function create(ctx) {
    var cfg = ctx.cfg, data = ctx.data, reduce = ctx.reduce, tk = cfg.tokens || {}, ml = cfg.ml || {};
    var defs = {}, vis = {}, factor = {}, namesOn = true, measuring = false, clickFns = [], moveFns = [];
    var cmp = cfg.compare, cmpX = null, cmpSoon = 0, atRest = false, maps = [], map = null, mapB = null, style = null, timeFilter = null, mPts = [], mClosed = false;
    var V = cfg.view3d || null, mode3d = !!(V && V.start === "3d"), profiles = {}, btn3d = null, scales = [];
    var E = { name: "maplibre" };
    cfg.layers.forEach(function (d) { defs[d.id] = d; vis[d.id] = !!d.visible; });

    function utf8(buf) {
      if (window.TextDecoder) return new TextDecoder("utf-8").decode(new Uint8Array(buf));
      var s = "", u = new Uint8Array(buf); for (var i = 0; i < u.length; i++) s += String.fromCharCode(u[i]);
      return decodeURIComponent(escape(s));
    }
    function terrainProtocol() {
      // the terrain: Terrarium PNG tiles in one embedded block, indexed by z/x/y; a tile the page does not carry is the flat one
      var D = ml.dem, pe = document.getElementById("gmap-profiles");
      if (pe) { try { profiles = JSON.parse(utf8(b64buf(pe.textContent.trim()))); } catch (e) { profiles = {}; } pe.textContent = ""; }
      setTimeout(function () { detailsProfile(); }, 0);   // 5.25.2 (item 44.19): before the map loads, so a slow basemap never delays it
      if (!D) return;
      var el = document.getElementById(D.el), buf = b64buf(el.textContent.trim());
      el.textContent = "";
      // 1.6.0 (R4-SKY): beyond the window the margin is cut coarser; a tile the page does not carry is its nearest carried ancestor's
      // quarter, enlarged pixel for pixel (Terrarium heights cannot be blended), so the far ground keeps its height and no curtain shows
      function ancestor(z, x, y) {
        for (var k = 1; k <= 4 && z - k >= 0; k++) {
          var key = (z - k) + "/" + (x >> k) + "/" + (y >> k);
          if (D.index[key]) return { ix: D.index[key], k: k, dx: x - ((x >> k) << k), dy: y - ((y >> k) << k) };
        }
        return null;
      }
      function enlarge(a) {
        var src = new Blob([buf.slice(a.ix[0], a.ix[0] + a.ix[1])], { type: "image/png" });
        return createImageBitmap(src).then(function (bmp) {
          var n = bmp.width, part = n >> a.k, c = new OffscreenCanvas(n, n), g = c.getContext("2d");
          g.imageSmoothingEnabled = false;
          g.drawImage(bmp, a.dx * part, a.dy * part, part, part, 0, 0, n, n);
          return c.convertToBlob({ type: "image/png" });
        }).then(function (b) { return b.arrayBuffer(); });
      }
      maplibregl.addProtocol("gmdem", function (params) {
        var m = /^gmdem:\/\/(\d+)\/(\d+)\/(\d+)/.exec(params.url), ix = m && D.index[m[1] + "/" + m[2] + "/" + m[3]];
        if (!ix && m && D.margin && typeof OffscreenCanvas !== "undefined") {
          var a = ancestor(+m[1], +m[2], +m[3]);
          if (a) return enlarge(a).then(function (data) { return { data: data }; });
        }
        ix = ix || D.index.flat;
        return Promise.resolve({ data: buf.slice(ix[0], ix[0] + ix[1]) });
      });
    }

    function protocols() {
      terrainProtocol();
      var G = JSON.parse(document.getElementById("gmap-glyphs").textContent);
      var empty = new ArrayBuffer(0);
      maplibregl.addProtocol("gmglyph", function (params) {
        var m = /^gmglyph:\/\/(.+)\/(\d+-\d+)\.pbf$/.exec(params.url);
        var key = m ? decodeURIComponent(m[1]).split(",")[0] + "/" + m[2] : "";
        return Promise.resolve({ data: G[key] ? b64buf(G[key]) : empty });
      });
      var proto = new pmtiles.Protocol();
      (ml.pmtiles || []).forEach(function (p) {
        var el = document.getElementById(p.el), buf = b64buf(el.textContent.trim());
        el.textContent = "";                                         // the text copy is no longer needed
        proto.add(new pmtiles.PMTiles({ getKey: function () { return p.key; }, getBytes: function (o, l) { return Promise.resolve({ data: buf.slice(o, o + l) }); } }));
      });
      maplibregl.addProtocol("pmtiles", proto.tile);
      maplibregl.addProtocol("gmimg", function (params) {
        var d = defs[decodeURIComponent(params.url.slice("gmimg://".length))];
        return Promise.resolve({ data: d ? b64buf(d.url.slice(d.url.indexOf(",") + 1)) : empty });
      });
    }

    function images(m) {
      function add(id, w, h, ratio, draw, sdf) {
        if (m.hasImage(id)) return;
        var c = document.createElement("canvas"); c.width = w; c.height = h;
        var g = c.getContext("2d"); if (draw) draw(g);
        m.addImage(id, g.getImageData(0, 0, w, h), sdf ? { pixelRatio: ratio, sdf: true } : { pixelRatio: ratio });
      }
      // 1.14.0: the direction-of-travel pointer (the print map's shape), drawn white and coloured by the layer's paint (SDF)
      add("gm-pointer", 48, 48, 2, function (g) {
        g.translate(24, 24); g.scale(1.1, 1.1); g.fillStyle = "#fff"; g.fill(new Path2D(cfg.pointer || "M0 -10A10 10 0 1 1 0 10A10 10 0 1 1 0 -10Z"));
      }, true);
      // the sheet's point shapes as distance fields (webmap_maplibre.SHAPE_ICON_PX), so the layer's paint colours them and their outline is
      // as wide as a dot's: 0.75 on the edge, an eighth less for each CSS pixel outside it
      function shape(id, pts) {
        if (m.hasImage(id)) return;
        var N = 48, out = new Uint8ClampedArray(4 * N * N);
        for (var y = 0; y < N; y++) for (var x = 0; x < N; x++) {
          var px = x + 0.5 - N / 2, py = y + 0.5 - N / 2, d = 1e9, inside = false;
          for (var i = 0, j = pts.length - 1; i < pts.length; j = i++) {
            var a = pts[j], b = pts[i], ux = b[0] - a[0], uy = b[1] - a[1], t = Math.max(0, Math.min(1, ((px - a[0]) * ux + (py - a[1]) * uy) / (ux * ux + uy * uy || 1)));
            d = Math.min(d, Math.hypot(px - a[0] - t * ux, py - a[1] - t * uy));
            if ((a[1] > py) !== (b[1] > py) && px < ux * (py - a[1]) / uy + a[0]) inside = !inside;
          }
          var o = 4 * (y * N + x);
          out[o] = out[o + 1] = out[o + 2] = 255;
          out[o + 3] = Math.round(255 * Math.max(0, Math.min(1, 0.75 + (inside ? d : -d) / 16)));
        }
        m.addImage(id, { width: N, height: N, data: out }, { pixelRatio: 2, sdf: true });
      }
      Object.keys(cfg.shapes || {}).forEach(function (k) { shape("gm-shape-" + k, cfg.shapes[k]); });
      // 5.23.0 (map-types spec T2, T5): a chart or an arrow per feature, its own SVG (`_svg`) loaded as the image `_icon` names
      cfg.layers.forEach(function (d) {
        if (!d.style || !d.style.svgIcons) return;
        ((data[d.id] || {}).features || []).forEach(function (f) {
          var p = f.properties || {}, id = p._icon;
          if (!id || !p._svg || m.hasImage(id)) return;
          var im = new Image();
          im.onload = function () { if (!m.hasImage(id)) m.addImage(id, im, { pixelRatio: 1 }); };
          im.src = "data:image/svg+xml;charset=utf-8," + encodeURIComponent(p._svg);
        });
      });
      add("gm-box", 8, 8, 1, null);                                    // an invisible box: the room a data symbol takes, so names avoid it
      add("gm-dot", 12, 12, 2, function (g) {               // with the ring of the land's colour that its name has round it: read on a dark class too
        [[tk.land || tk.background, 5.7], [tk.label, 4]].forEach(function (d) { g.fillStyle = d[0]; g.beginPath(); g.arc(6, 6, d[1], 0, 2 * Math.PI); g.fill(); });
      });
      add("gm-dot-capital", 14, 14, 2, function (g) {
        g.fillStyle = tk.legend_bg; g.strokeStyle = tk.label; g.lineWidth = 3; g.beginPath(); g.arc(7, 7, 5, 0, 2 * Math.PI); g.fill(); g.stroke();
      });
    }

    function layerIds(id, roles) {
      return style.layers.filter(function (l) {
        var md = l.metadata || {};
        return md["gm:layer"] === id && (!roles || roles.indexOf(md["gm:role"]) >= 0);
      }).map(function (l) { return l.id; });
    }
    function sideOk(m, id) {
      var d = defs[id];
      if (!cmp || !d || !d.side) return true;
      return (m === map) === (d.side === "left");
    }
    function modeOk(lid) {
      // a layer drawn only in 3D (an extrusion, a mast, a link in the air) or only in 2D (the flat footprint or line under it)
      var l = style.layers.filter(function (x) { return x.id === lid; })[0], md = (l && l.metadata) || {};
      return md["gm:mode"] === "3d" ? mode3d : (md["gm:mode"] === "2d" ? !mode3d : true);
    }
    function apply(m) {
      applyLinks(m);
      redrawCaps(m);
      cfg.layers.forEach(function (d) {
        layerIds(d.id).forEach(function (lid) {
          if (m.getLayer(lid)) m.setLayoutProperty(lid, "visibility", vis[d.id] && sideOk(m, d.id) && modeOk(lid) ? "visible" : "none");
        });
      });
      style.layers.forEach(function (l) {
        if ((l.metadata || {})["gm:role"] === "names" && m.getLayer(l.id)) m.setLayoutProperty(l.id, "visibility", namesOn ? "visible" : "none");
      });
      groundOf(m);
    }
    // the ground a view is drawn on: the finer outlines while all of it lies in their window, the whole coarse world in any other
    var tilesOn = false;
    function groundOf(m) {
      var c = m.getCenter(), el = m.getContainer(), turn = 512 * Math.pow(2, m.getZoom());
      style.layers.forEach(function (l) {
        var md = l.metadata || {}, g = md["gm:ground"], of = md["gm:over"];
        if ((!g && !of) || !m.getLayer(l.id)) return;
        // what lies over the data goes with it, and under a tile basemap the tiles are the ground
        var on = (!of || (vis[of] && sideOk(m, of) && !tilesOn)) && gmapView.ground(g || {}, c.lng, c.lat, el.clientWidth, el.clientHeight, turn, openZoom == null ? 0 : openZoom - 1 - m.getZoom()) ? "visible" : "none";
        if (m.getLayoutProperty(l.id, "visibility") !== on && !(on === "visible" && m.getLayoutProperty(l.id, "visibility") == null)) m.setLayoutProperty(l.id, "visibility", on);
      });
    }
    function prepStyle(side) {
      var s = JSON.parse(document.getElementById("gmap-style").textContent);
      Object.keys(s.sources).forEach(function (k) {
        var src = s.sources[k];
        if (src.type === "geojson" && src.data && src.data.gm) src.data = data[src.data.gm] || { type: "FeatureCollection", features: [] };
      });
      s.layers.forEach(function (l) {
        var md = l.metadata || {}, d = defs[md["gm:layer"]];
        if (d && d.side && side && d.side !== side) { l.layout = l.layout || {}; l.layout.visibility = "none"; }
      });
      return s;
    }
    // 1.6.0 (R4-FLY): ?gm-capture=1 opens the page for a flythrough capture: the map fills the window, no controls or panels, the drawing
    // buffer kept so a frame can be read, one device pixel per CSS pixel, no fades; the map is window.__gmMap
    var capture = /[?&]gm-capture=1(&|$)/.test(location.search);
    // 5.25.11 (run 17, item 50 issue an): the globe view the page was built for holds the data's edge fitPx from the centre; a smaller map
    // (a phone) zooms out, and below zoom 0 looks down from a lower latitude, where the globe is drawn smaller
    function globeFit(el) {
      var g = cfg.globe, w = (el && el.clientWidth) || 1080, h = (el && el.clientHeight) || 900;
      var room = 0.42 * Math.min(w, h), z = g.zoom + Math.log2(room / (g.fitPx || 340)), lat = g.center[1];
      if (z < 0) {
        var c = Math.min(1, Math.cos(lat * Math.PI / 180) / Math.pow(2, z));
        lat = (lat < 0 ? -1 : 1) * Math.acos(c) * 180 / Math.PI; z = 0;
      }
      return { center: [g.center[0], lat], zoom: Math.min(z, 6) };
    }
    function map_el(c) { return typeof c === "string" ? document.getElementById(c) : c; }
    function newMap(container, s) {
      var b = cfg.bounds, mb = cfg.maxBounds;
      // 5.20.0 (run day 1, item 3): limits that span the whole world from -180 to 180 made MapLibre's transform singular ("Cannot read
      // properties of null (reading '0')" as the map was built), so a world page of 1,248 points never started; the east edge stays a hair inside
      if (mb[1][1] - mb[0][1] >= 360) mb = [[mb[0][0], mb[0][1]], [mb[1][0], mb[0][1] + 359.9999]];
      // 5.25.15 (run 22, item 65): a west limit of exactly -180 made MapLibre hold the centre against that edge, so a page of the 48 states
      // opened on the Pacific; an edge on the antimeridian stays a hair inside too
      mb = [[mb[0][0], mb[0][1] === -180 ? -179.999 : mb[0][1]], [mb[1][0], mb[1][1] === 180 ? 179.999 : mb[1][1]]];
      // 5.25.16 (run 23, item 69): a box beside the antimeridian (the western Pacific, 112 to 180 E) in a wide window has to show ground past
      // 180; held inside -180..180 the page slid west and opened with the data in its right-hand third. There the world goes on round
      var my = function (la) { la = Math.max(-85, Math.min(85, la)) * Math.PI / 180; return Math.log(Math.tan(Math.PI / 4 + la / 2)) * 180 / Math.PI; };
      var need = Math.max(b[2] - b[0], (my(b[3]) - my(b[1])) * 1.8), mid = (b[0] + b[2]) / 2;
      var round = need < 300 && (mid + need / 2 > 180 || mid - need / 2 < -180);
      if (round) { var hw = Math.min(179.9, 1.5 * need); mb = [[mb[0][0], mid - hw], [mb[1][0], mid + hw]]; }
      // 5.25.17 (run 24, item 72): MapLibre never zooms out past its limits, so on a tall phone a wide box (Oklahoma) opened zoomed in until the
      // window's height fitted the limits, with the east of the state cut off. The limits hold the whole window at the data's fit
      var ce_ = typeof container === "string" ? document.getElementById(container) : container, cw_ = (ce_ && ce_.clientWidth) || 0, ch_ = (ce_ && ce_.clientHeight) || 0;
      if (cw_ > 0 && ch_ > 0 && !round) {
        var inv = function (y) { return (2 * Math.atan(Math.exp(y * Math.PI / 180)) - Math.PI / 2) * 180 / Math.PI; };
        var yc = (my(b[1]) + my(b[3])) / 2, room = 1.3 * Math.max((b[2] - b[0]) * ch_ / cw_, my(b[3]) - my(b[1])) / 2 * cw_ / Math.max(60, cw_ - 2 * cfg.padding);
        mb = [[Math.max(-85, Math.min(mb[0][0], inv(yc - room))), mb[0][1]], [Math.min(85, Math.max(mb[1][0], inv(yc + room))), mb[1][1]]];
      }
      var opts = {
        container: container, style: s, bounds: [[b[0], b[1]], [b[2], b[3]]], fitBoundsOptions: { padding: cfg.padding },
        minZoom: Math.max(0, cfg.minZoom - 1), maxZoom: cfg.maxZoom - 1, maxBounds: [[mb[0][1], mb[0][0]], [mb[1][1], mb[1][0]]],
        attributionControl: false, dragRotate: !!V, pitchWithRotate: !!V, touchPitch: !!V, renderWorldCopies: round,
        maxPitch: V ? V.maxPitch : 60, fadeDuration: (reduce || capture) ? 0 : 300, cooperativeGestures: false
      };
      if (capture) {
        opts.canvasContextAttributes = { preserveDrawingBuffer: true, antialias: true };
        opts.pixelRatio = 1;
        opts.maxBounds = null;
        var cs = document.createElement("style");
        cs.textContent = ".maplibregl-control-container{display:none!important}";
        document.head.appendChild(cs);
        var el = typeof container === "string" ? document.getElementById(container) : container;
        if (el) el.setAttribute("style", "position:fixed;left:0;top:0;width:100vw;height:100vh;z-index:2147483000;margin:0");
        document.documentElement.classList.add("gm-capture");
      }
      if (cfg.globe) {                                   // 5.25.11 (run 17, item 50 issue an): a map round a pole opens on the globe
        delete opts.bounds; delete opts.fitBoundsOptions;
        var gv = globeFit(typeof container === "string" ? document.getElementById(container) : container);
        opts.center = gv.center; opts.zoom = gv.zoom; opts.maxBounds = null;
        opts.minZoom = Math.max(0, gv.zoom - 0.6);       // the sphere stays the size of a map: farther out there is nothing to read on it
        s.projection = { type: "globe" };
        map_el(container).classList.add("gm-globe");     // what lies round the sphere is not sea
      }
      var m = new maplibregl.Map(opts);
      if (capture && !window.__gmMap) window.__gmMap = m;
      if (V && mode3d) m.jumpTo(open3d(m));
      rotation(m, !!(V && mode3d));
      m.once("render", function () { if (!window.__gmFirstRender) window.__gmFirstRender = Math.round(performance.now()); });   // timing for tests
      images(m);
      m.on("styleimagemissing", function () { images(m); });
      m.once("idle", function () {                       // 5.23.0: a vector field's densities: tier k from the first zoom + k - 1
        style.layers.forEach(function (l) {
          var md = l.metadata || {};
          if (md["gm:tier"] != null && m.getLayer(l.id)) m.setLayerZoomRange(l.id, Math.max(0, m.getZoom() + md["gm:tier"] - 1), 24);
        });
      });
      m.on("error", function (e) {
        // 5.30.0: MapLibre draws no frame after a tile that fails, so a map whose last tiles all failed never said it was at rest: its names
        // waited for that, and so did whatever takes its picture. The next frame says it.
        m.triggerRepaint();
        var sid = e && e.sourceId;
        if (sid && /^base-/.test(sid)) ctx.banner("tiles-" + sid, "Basemap tiles are not loading. The bundled background is shown; data layers are not affected.");
        else if (sid && /^live-/.test(sid)) {
          var ld = defs[sid.slice(5)] || {};
          var lt = "The live layer " + (ld.title || sid.slice(5)) + " is not loading from " + (ld.host || "its service") + " (it may not allow requests from web pages). The rest of the map is not affected.";
          if (ctx.liveFailed) ctx.liveFailed(sid.slice(5), lt); else ctx.banner("src-" + sid, lt);
        }
        else if (sid) ctx.banner("src-" + sid, "Part of the map could not be drawn (" + sid.replace(/^(data|tiles|img)-/, "") + ").");
      });
      wireClicks(m);
      return m;
    }

    // 5.23.0 (cold read of the golden space-time cube): the opening 3D camera; a page that stands tall (a cube) also says where to centre and how
    // far to step back, so the whole of it is in view once tilted
    var PHONE_PITCH = 40, TALL = 1.2;
    function flat(cv) {
      var r = gmapView.room(cv, cfg), l = gmapView.first(cfg, r, gmapView.withLabels(cfg, data, cfg.bounds));
      gmapView.clear(r, cfg, data, l.box, l.label);
      var o = gmapView.opening(l.box, r, [Math.max(1, cfg.minZoom), cfg.maxZoom]);
      return { center: o.center, zoom: o.zoom - 1 };
    }
    // the marks of a small screen (view.js marks): each data layer's radius, line width and icon size, times one number
    var openZoom = null, markK = 1;
    function times(v, k) {                                             // a zoom curve stays the outermost expression, as the style needs it
      if (typeof v === "number") return v * k;
      if (!Array.isArray(v)) return v;
      if (/^interpolate/.test(v[0])) return v.map(function (x, i) { return i >= 4 && i % 2 === 0 ? times(x, k) : x; });
      if (v[0] === "step") return v.map(function (x, i) { return i >= 2 && i % 2 === 0 ? times(x, k) : x; });
      return ["*", k, v];
    }
    function sizeMarks() {
      if (!map || !style) return;
      var k = Math.round(20 * gmapView.marks(map.getContainer().clientWidth || 1000, map.getZoom() + 1, openZoom == null ? map.getZoom() + 1 : openZoom)) / 20;
      if (k === markK) return;
      markK = k;
      style.layers.forEach(function (l) {
        var md = l.metadata || {}, d = defs[md["gm:layer"]];
        if (!d || d.kind === "polygon" || md["gm:role"] === "names" || md["gm:role"] === "extrusion") return;
        [["paint", "circle-radius"], ["paint", "line-width"], ["layout", "icon-size"]].forEach(function (w) {
          var v = (l[w[0]] || {})[w[1]];
          if (v == null) return;
          maps.forEach(function (m) { if (m.getLayer(l.id)) m[w[0] === "paint" ? "setPaintProperty" : "setLayoutProperty"](l.id, w[1], times(v, k)); });
        });
      });
    }
    function open3d(m) {
      var c = { pitch: V.pitch, bearing: V.bearing };
      if (V.center) c.center = V.center;
      if (V.zoomOut) c.zoom = Math.max(0, m.getZoom() - V.zoomOut);
      // 5.25.11 (run 18, issue 53-8): a tall map (a phone held upright) took the desktop camera: at a pitch of 60 degrees the city was a
      // thin strip across the middle. There the pitch is lower and the view is fitted at the camera's own bearing
      var cv = m.getContainer(), w = cv.clientWidth || 800, h = cv.clientHeight || 600;
      if (V.fit && !V.center && h <= TALL * w) {
        // 5.25.11 (run 18, issue 54-14): a picture draped on the terrain fills the tilted view; the relief round it stays in the distance
        var fb = gmapView.withLabels(cfg, data, V.fit).box, ff = m.cameraForBounds([[fb[0], fb[1]], [fb[2], fb[3]]], { bearing: c.bearing || 0, padding: Math.round(0.04 * Math.min(w, h)) });
        // a tilted camera foreshortens the far half: the picture is brought a little nearer, by half the zooms the tilt costs it
        var lift = 0.5 * Math.log(1 / Math.max(0.3, Math.cos((c.pitch || 0) * Math.PI / 180))) / Math.LN2;
        if (ff) { c.center = ff.center; c.zoom = Math.max(0, ff.zoom + lift - (V.zoomOut || 0)); }
      }
      if (h > TALL * w) {
        c.pitch = Math.min(c.pitch, PHONE_PITCH);
        var b = gmapView.withLabels(cfg, data, V.fit || cfg.bounds).box, p0 = Math.max(4, Math.round(0.04 * w)), bb = [[b[0], b[1]], [b[2], b[3]]];
        var pd = { top: Math.max(p0, gmapView.room(cv, cfg).top), left: p0, right: p0, bottom: p0 };
        var b0 = c.bearing || 0, f = m.cameraForBounds(bb, { bearing: b0, padding: pd });
        if (!V.center) {
          // a wide subject on an upright screen is turned a quarter round (the way nearer the page's own bearing), or set north up, when
          // that fits it larger
          [b0 + (b0 > 0 ? -90 : 90), 0].forEach(function (b1) {
            var f1 = m.cameraForBounds(bb, { bearing: b1, padding: pd });
            if (f1 && f && f1.zoom > f.zoom + 0.25) { f = f1; c.bearing = b1; }
          });
          if (f) { c.center = f.center; c.zoom = Math.max(0, f.zoom - (V.zoomOut || 0)); }
        }
      }
      return c;
    }
    function rotation(m, on) {
      // rotation and pitch only in 3D: a flat page stays north up
      m.dragRotate[on ? "enable" : "disable"]();
      m.touchZoomRotate[on ? "enableRotation" : "disableRotation"]();
      m.keyboard[on ? "enableRotation" : "disableRotation"]();
      if (m.touchPitch) m.touchPitch[on ? "enable" : "disable"]();
    }
    function label3d() {
      if (!btn3d) return;
      btn3d.textContent = mode3d ? "2D" : "3D";
      btn3d.setAttribute("aria-pressed", mode3d ? "true" : "false");
      btn3d.setAttribute("aria-label", mode3d ? "Show the map flat, from above (2D)" : "Show the map in 3D");
      btn3d.title = btn3d.getAttribute("aria-label");
    }

    function scaleNote() {
      // on a pitched view the bar holds across the middle of the view only, and says so; ground drawn steeper than it is says by how much
      var tilted = !!(map && map.getPitch() > 5), steep = mode3d && V.terrain && ml.dem && V.terrainOn !== false && V.exaggeration > 1;
      scales.forEach(function (s) {
        var el = s._container;
        if (!el) return;
        el.classList.toggle("gm-scale-mid", tilted);
        if (steep) el.setAttribute("data-steep", ", heights ×" + (+V.exaggeration).toFixed(1).replace(".0", "")); else el.removeAttribute("data-steep");
        el.title = tilted ? "Scale across the middle of the tilted view" : "";
      });
    }
    E.start = function (ready) {
      protocols();
      style = prepStyle(null);
      map = newMap("gm-map", cmp ? prepStyle("left") : style);
      E.map = map;
      maps = [map];
      if (cfg.controls.scale) {
        scales = [];                                   // 5.24.0 (audit PAR-18): the system or systems the print scale bar shows
        if (cfg.metric !== false) scales.push(new maplibregl.ScaleControl({ unit: "metric", maxWidth: 120 }));
        if (cfg.imperial) scales.push(new maplibregl.ScaleControl({ unit: "imperial", maxWidth: 120 }));
        scales.forEach(function (s) { map.addControl(s, "bottom-left"); });
        scaleNote();
        map.on("pitchend", scaleNote);
      }
      // 1.1.0: no engine controls. The frame's rail (zoom, compass, 2D/3D, reset, full screen) and its credits corner replace MapLibre's
      // navigation and attribution controls, so both engines look the same; the corner is built from the library's attribution blocks
      btn3d = document.getElementById("gm-3d");
      if (btn3d) btn3d.addEventListener("click", function () { E.set3D(!mode3d); });
      label3d();
      var pending = 1;
      if (cmp) {
        var bDiv = document.createElement("div");
        bDiv.id = "gm-map-b";
        bDiv.setAttribute("aria-hidden", "true");
        var a = document.getElementById("gm-map");
        a.parentNode.insertBefore(bDiv, a.nextSibling);
        // 5.25.10 (run day 18, issue 52-12): until the page placed the divider (after the maps loaded) the right map covered the whole
        // stage, so a picture taken early showed the right layer on both sides; it is clipped at the configured position from the start
        bDiv.style.clipPath = cmpX != null ? "inset(0 0 0 " + Math.round(cmpX) + "px)" : "inset(0 0 0 " + (100 * (cmp.position == null ? 0.5 : cmp.position)).toFixed(2) + "%)";
        mapB = newMap(bDiv, prepStyle("right"));
        maps.push(mapB);
        E.mapB = mapB;
        pending = 2;
        var syncing = false;
        var sync = function (from, to) {
          if (syncing) return;
          syncing = true;
          to.jumpTo({ center: from.getCenter(), zoom: from.getZoom(), pitch: from.getPitch(), bearing: from.getBearing() });
          syncing = false;
        };
        map.on("move", function () { sync(map, mapB); });
        mapB.on("move", function () { sync(mapB, map); });
        // the controls belong to the first map but must stay above both: they move to a layer of their own over the two maps
        var host = document.createElement("div");
        host.id = "gm-ctl-host"; host.className = "maplibregl-map";
        bDiv.parentNode.insertBefore(host, bDiv.nextSibling);
        host.appendChild(map.getContainer().querySelector(".maplibregl-control-container"));
      }
      maps.forEach(function (m) {
        m.on("load", function () {
          markLayers(m);
          measureLayers(m);
          groundOf(m);
          m.on("zoom", function () { groundOf(m); });
          m.on("moveend", function () { groundOf(m); });
          m.on("resize", function () { groundOf(m); });
          addLinkLayers(m);
          applyLinks(m);
          detailsProfile();
          if (--pending === 0) {
            map.on("moveend", function () { moveFns.forEach(function (fn) { fn(); }); });
            map.on("zoomend", sizeMarks);
            map.on("resize", sizeMarks);
            map.on("moveend", wholeNames);
            map.once("idle", function () { atRest = true; wholeNames(); });
            ready();
          }
        });
      });
    };

    // ---- clicks: a cluster zooms in, a feature opens its popup; while measuring, every click is a point
    function interactive(m) {
      return style.layers.filter(function (l) {
        var md = l.metadata || {}, d = defs[md["gm:layer"]];
        return d && !d.quiet && (md["gm:role"] === "data" || md["gm:role"] === "cluster" || md["gm:role"] === "extrusion") && m.getLayer(l.id)
          && m.getLayoutProperty(l.id, "visibility") !== "none";
      }).map(function (l) { return l.id; });
    }
    // 5.25.2 (run 15, item 44.19): a page with one line-of-sight link shows its profile chart under the legend from the start (graders read the
    // page's claim only from a chart they had to click for); a click on the chart opens it large, a second click closes it
    function detailsProfile() {
      var keys = Object.keys(profiles), tp = document.getElementById("gm-tp-legend");
      if (keys.length !== 1 || !tp || tp.querySelector(".gm-lg-profile")) return;
      for (var id in defs) {
        var f = ((data[id] || {}).features || []).filter(function (g) { return (g.properties || {})._p === keys[0]; })[0];
        if (!f) continue;
        var box = linkPopup(defs[id], f.properties), wrap = document.createElement("div");
        wrap.className = "gm-lg-profile";
        var h = box.querySelector("strong");
        if (h) { var h3 = document.createElement("h3"); h3.textContent = "Path profile: " + h.textContent; wrap.appendChild(h3); }
        var svg = box.querySelector(".gm-profile");
        if (!svg) return;
        svg.setAttribute("role", "button"); svg.setAttribute("tabindex", "0"); svg.setAttribute("aria-label", "Open the path profile large");
        var flip = function () { svg.classList.toggle("gm-profile-big"); };
        svg.addEventListener("click", flip);
        svg.addEventListener("keydown", function (e) { if (e.key === "Enter" || e.key === " " || (e.key === "Escape" && svg.classList.contains("gm-profile-big"))) { e.preventDefault(); flip(); } });
        wrap.appendChild(svg);
        tp.appendChild(wrap);
        return;
      }
    }
    function linkPopup(d, p) {
      // a line-of-sight link: its verdict and its profile chart (drawn at build time, inline so it is set in the page's Inter); a segment
      // of the link in the air carries only the link's key, the link's own fields are on the 2D line
      var own = ((data[d.id] || {}).features || []).filter(function (f) { return (f.properties || {})._p === p._p; })[0];
      if (own) p = own.properties;
      var box = document.createElement("div");
      box.className = "gm-popup gm-link-pop";
      var h = document.createElement("strong");
      h.textContent = (p.a != null ? p.a : "A") + " to " + (p.b != null ? p.b : "B") + (p._k ? ": " + p._k : "");
      box.appendChild(h);
      var svg = profiles[p._p];
      if (svg && window.DOMParser) {
        var doc = new DOMParser().parseFromString(svg, "image/svg+xml");
        if (doc && doc.documentElement && doc.documentElement.nodeName === "svg") {
          var el = document.importNode(doc.documentElement, true);
          el.setAttribute("class", "gm-profile");
          box.appendChild(el);
        }
      } else if (p.verdict) {
        var v = document.createElement("p"); v.textContent = String(p.verdict); box.appendChild(v);
      }
      return box;
    }
    // ---- 1.15.0: line-of-sight links as real lines in the air, drawn by the page's own WebGL layer and picked by its own hit test
    // Each link point is [lon, lat, ground above the page's base, clearance of the ray]; it is lifted to ground x exaggeration + clearance
    // (flat ground when the terrain is off), so the line is the ray itself. The line is a screen-space ribbon a few pixels wide; a click
    // within a few pixels of it opens the link's profile chart, at any pitch, without reading the terrain back from the GPU.
    var L3 = ml.links3d || {}, linkLayers = [];
    function hexRgb(h) {
      var m_ = /^#?([0-9a-f]{6})$/i.exec(String(h || "")); var n = m_ ? parseInt(m_[1], 16) : 0x444444;
      return [((n >> 16) & 255) / 255, ((n >> 8) & 255) / 255, (n & 255) / 255];
    }
    function mul4(a, b) {
      var o = new Float64Array(16);
      for (var i = 0; i < 4; i++) for (var j = 0; j < 4; j++) {
        var s_ = 0; for (var k = 0; k < 4; k++) s_ += a[k * 4 + j] * b[i * 4 + k]; o[i * 4 + j] = s_;
      }
      return o;
    }
    function linkLayer(m, lid, spec) {
      var gl_ = null, prog = null, vbo = null, ibo = null, count = 0, origin = null, last = null, built = null, alpha = 1;
      var tk3 = { on: true };
      function lift() {
        var ter = mode3d && V && V.terrain && ml.dem && V.terrainOn !== false, ex = ter ? (V.exaggeration || 1) : 0;
        return spec.links.map(function (lk) {
          return lk.pts.map(function (q) { return maplibregl.MercatorCoordinate.fromLngLat([q[0], q[1]], q[2] * ex + q[3]); });
        });
      }
      function build() {
        var lines = lift(), verts = [], idx = [], base = spec.links.length ? lines[0][0] : { x: 0, y: 0, z: 0 };
        origin = [base.x, base.y, 0];
        lines.forEach(function (pts, li) {
          var c = hexRgb(spec.links[li].c || spec.color);
          for (var i = 0; i + 1 < pts.length; i++) {
            var a = [pts[i].x - origin[0], pts[i].y - origin[1], pts[i].z], b = [pts[i + 1].x - origin[0], pts[i + 1].y - origin[1], pts[i + 1].z];
            var v0 = verts.length / 10;
            [[a, b, 1], [a, b, -1], [b, a, -1], [b, a, 1]].forEach(function (t) { verts.push(t[0][0], t[0][1], t[0][2], t[1][0], t[1][1], t[1][2], t[2], c[0], c[1], c[2]); });
            idx.push(v0, v0 + 1, v0 + 2, v0 + 1, v0 + 3, v0 + 2);
          }
        });
        built = lines;
        if (!gl_) return;
        gl_.bindBuffer(gl_.ARRAY_BUFFER, vbo); gl_.bufferData(gl_.ARRAY_BUFFER, new Float32Array(verts), gl_.STATIC_DRAW);
        gl_.bindBuffer(gl_.ELEMENT_ARRAY_BUFFER, ibo);
        gl_.bufferData(gl_.ELEMENT_ARRAY_BUFFER, verts.length / 10 > 65535 ? new Uint32Array(idx) : new Uint16Array(idx), gl_.STATIC_DRAW);
        count = idx.length; tk3.big = verts.length / 10 > 65535;
      }
      var VS = "uniform mat4 u_m; uniform vec2 u_vp; uniform float u_w; attribute vec3 a_pos; attribute vec3 a_oth; attribute float a_side; attribute vec3 a_col; varying vec3 v_col;" +
        "void main(){ vec4 c0 = u_m * vec4(a_pos, 1.0); vec4 c1 = u_m * vec4(a_oth, 1.0); vec2 d = (c1.xy / c1.w - c0.xy / c0.w) * u_vp;" +
        " float l = length(d); vec2 dir = l > 0.0 ? d / l : vec2(1.0, 0.0); vec2 n = vec2(-dir.y, dir.x);" +
        " c0.xy += n * a_side * u_w * 2.0 / u_vp * c0.w; gl_Position = c0; v_col = a_col; }";
      var FS = "precision mediump float; uniform float u_a; varying vec3 v_col; void main(){ gl_FragColor = vec4(v_col * u_a, u_a); }";
      var layer = {
        id: lid + "--link3d", type: "custom", renderingMode: "3d",
        onAdd: function (map_, gl) {
          gl_ = gl;
          function sh(type, src) { var o = gl.createShader(type); gl.shaderSource(o, src); gl.compileShader(o); return o; }
          prog = gl.createProgram();
          gl.attachShader(prog, sh(gl.VERTEX_SHADER, VS)); gl.attachShader(prog, sh(gl.FRAGMENT_SHADER, FS)); gl.linkProgram(prog);
          vbo = gl.createBuffer(); ibo = gl.createBuffer();
          if (!gl.getExtension("OES_element_index_uint") && !(typeof WebGL2RenderingContext !== "undefined" && gl instanceof WebGL2RenderingContext)) tk3.noUint = true;
          build();
        },
        render: function (gl, args) {
          var pd = args && args.defaultProjectionData, mm = pd ? pd.mainMatrix : args;
          var t = new Float64Array(16); t[0] = t[5] = t[10] = t[15] = 1; t[12] = origin[0]; t[13] = origin[1];
          last = mul4(mm, t);                                  // kept even when the layer is off, so the screen position can be asked
          if (!tk3.on || !count || !mode3d) return;
          gl.useProgram(prog);
          gl.uniformMatrix4fv(gl.getUniformLocation(prog, "u_m"), false, new Float32Array(last));
          gl.uniform2f(gl.getUniformLocation(prog, "u_vp"), gl.drawingBufferWidth, gl.drawingBufferHeight);
          gl.uniform1f(gl.getUniformLocation(prog, "u_w"), (spec.width || 3) * (window.devicePixelRatio || 1) / 2);
          gl.uniform1f(gl.getUniformLocation(prog, "u_a"), alpha);
          gl.bindBuffer(gl.ARRAY_BUFFER, vbo); gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, ibo);
          var st_ = 40, at = function (n_, size, off) { var l_ = gl.getAttribLocation(prog, n_); gl.enableVertexAttribArray(l_); gl.vertexAttribPointer(l_, size, gl.FLOAT, false, st_, off); };
          at("a_pos", 3, 0); at("a_oth", 3, 12); at("a_side", 1, 24); at("a_col", 3, 28);
          gl.enable(gl.DEPTH_TEST); gl.depthFunc(gl.LEQUAL); gl.enable(gl.BLEND); gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA);
          gl.drawElements(gl.TRIANGLES, count, tk3.big ? gl.UNSIGNED_INT : gl.UNSIGNED_SHORT, 0);
          window.__gmLinkFrames = (window.__gmLinkFrames || 0) + 1;
        }
      };
      return {
        layer: layer, id: lid,
        setOn: function (on) { tk3.on = !!on; },
        isOn: function () { return tk3.on && mode3d; },
        rebuild: function () { build(); m.triggerRepaint(); },
        setAlpha: function (k) { alpha = k; m.triggerRepaint(); },
        // the hit test: every segment projected with the matrix of the last frame drawn; the nearest within `px` pixels wins
        pick: function (pt, px) {
          if (!last || !built || !tk3.on || !mode3d) return null;
          var cv = m.getCanvas(), W = cv.clientWidth, H = cv.clientHeight, best = null, bd = px || 7;
          function scr(q) {
            var x = q.x - origin[0], y = q.y - origin[1], z = q.z, M = last;
            var cx = M[0] * x + M[4] * y + M[8] * z + M[12], cy = M[1] * x + M[5] * y + M[9] * z + M[13], cw = M[3] * x + M[7] * y + M[11] * z + M[15];
            if (cw <= 0) return null;
            return [(cx / cw + 1) / 2 * W, (1 - cy / cw) / 2 * H];
          }
          built.forEach(function (pts, li) {
            var prev = null;
            pts.forEach(function (q) {
              var s_ = scr(q);
              if (prev && s_) {
                var dx = s_[0] - prev[0], dy = s_[1] - prev[1], L2 = dx * dx + dy * dy, t_ = L2 ? Math.max(0, Math.min(1, ((pt.x - prev[0]) * dx + (pt.y - prev[1]) * dy) / L2)) : 0;
                var d_ = Math.hypot(pt.x - (prev[0] + t_ * dx), pt.y - (prev[1] + t_ * dy));
                if (d_ < bd) { bd = d_; best = { link: spec.links[li], px: d_ }; }
              }
              prev = s_;
            });
          });
          return best;
        },
        screen: function (key, share) {
          // where a link is on the screen (for tests and the keyboard): the point at `share` of its length
          var li = -1; spec.links.forEach(function (lk, i) { if (lk.key === key) li = i; });
          if (li < 0 || !last) return null;
          var pts = built[li], q = pts[Math.min(pts.length - 1, Math.round((pts.length - 1) * (share == null ? 0.5 : share)))];
          var x = q.x - origin[0], y = q.y - origin[1], z = q.z, M = last, cw = M[3] * x + M[7] * y + M[11] * z + M[15];
          var cv = m.getCanvas();
          return [((M[0] * x + M[4] * y + M[8] * z + M[12]) / cw + 1) / 2 * cv.clientWidth, (1 - (M[1] * x + M[5] * y + M[9] * z + M[13]) / cw) / 2 * cv.clientHeight];
        }
      };
    }
    // ---- 1.16.0: the underside of a raised extrusion (a roof canopy, a bridge deck). MapLibre's fill-extrusion has no
    // bottom face, so from under a canopy it read as thin slivers. Each raised footprint's triangles are drawn at its base height by this
    // layer, both faces, in a shade darker than the block, lifted as MapLibre lifts the block (the ground under its vertices' mean).
    var U3 = ml.undersides || {}, underLayers = [];
    function underLayer(m, lid, spec) {
      var gl_ = null, prog = null, vbo = null, count = 0, origin = null, alpha = 1, on = true;
      function build() {
        var ter = mode3d && V && V.terrain && ml.dem && V.terrainOn !== false, ex = ter ? (V.exaggeration || 1) : 0, verts = [];
        var k = spec.shade == null ? 0.72 : spec.shade, c = hexRgb(spec.color).map(function (v) { return v * k; }), o = null;
        (spec.parts || []).forEach(function (pt) {
          var z = (pt.g || 0) * ex + pt.b, t = pt.t;
          for (var i = 0; i + 1 < t.length; i += 2) {
            var q = maplibregl.MercatorCoordinate.fromLngLat([t[i], t[i + 1]], z);
            if (!o) o = [q.x, q.y];
            verts.push(q.x - o[0], q.y - o[1], q.z, c[0], c[1], c[2]);
          }
        });
        origin = o || [0, 0];
        count = verts.length / 6;
        if (!gl_) return;
        gl_.bindBuffer(gl_.ARRAY_BUFFER, vbo); gl_.bufferData(gl_.ARRAY_BUFFER, new Float32Array(verts), gl_.STATIC_DRAW);
      }
      var VS = "uniform mat4 u_m; attribute vec3 a_pos; attribute vec3 a_col; varying vec3 v_col; void main(){ gl_Position = u_m * vec4(a_pos, 1.0); v_col = a_col; }";
      var FS = "precision mediump float; uniform float u_a; varying vec3 v_col; void main(){ gl_FragColor = vec4(v_col * u_a, u_a); }";
      var layer = {
        id: lid + "--under3d", type: "custom", renderingMode: "3d",
        onAdd: function (map_, gl) {
          gl_ = gl;
          function sh(type, src) { var x = gl.createShader(type); gl.shaderSource(x, src); gl.compileShader(x); return x; }
          prog = gl.createProgram();
          gl.attachShader(prog, sh(gl.VERTEX_SHADER, VS)); gl.attachShader(prog, sh(gl.FRAGMENT_SHADER, FS)); gl.linkProgram(prog);
          vbo = gl.createBuffer();
          build();
        },
        render: function (gl, args) {
          if (!on || !count || !mode3d) return;
          var pd = args && args.defaultProjectionData, mm = pd ? pd.mainMatrix : args;
          var t = new Float64Array(16); t[0] = t[5] = t[10] = t[15] = 1; t[12] = origin[0]; t[13] = origin[1];
          gl.useProgram(prog);
          gl.uniformMatrix4fv(gl.getUniformLocation(prog, "u_m"), false, new Float32Array(mul4(mm, t)));
          gl.uniform1f(gl.getUniformLocation(prog, "u_a"), alpha * (spec.opacity == null ? 1 : spec.opacity));
          gl.bindBuffer(gl.ARRAY_BUFFER, vbo);
          var at = function (n_, size, off) { var l_ = gl.getAttribLocation(prog, n_); gl.enableVertexAttribArray(l_); gl.vertexAttribPointer(l_, size, gl.FLOAT, false, 24, off); };
          at("a_pos", 3, 0); at("a_col", 3, 12);
          gl.disable(gl.CULL_FACE); gl.enable(gl.DEPTH_TEST); gl.depthFunc(gl.LEQUAL); gl.enable(gl.BLEND); gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA);
          gl.drawArrays(gl.TRIANGLES, 0, count);
          window.__gmUnderFrames = (window.__gmUnderFrames || 0) + 1;
        }
      };
      return { layer: layer, id: lid, setOn: function (v) { on = !!v; }, rebuild: function () { build(); m.triggerRepaint(); },
               setAlpha: function (k) { alpha = k; m.triggerRepaint(); }, triangles: function () { return count / 3; } };
    }
    E.undersideTriangles = function (lid) {
      var u = underLayers.filter(function (x) { return x.id === lid && x.map === map; })[0];
      return u ? u.triangles() : 0;
    };
    // ---- 5.25.17 (run 24, item 71): the pole. Web Mercator ends at 85.05 degrees, and on the globe MapLibre draws every fill out from there to
    // the pole as a wedge, so an elevation of Antarctica showed a white disc and the Ross Ice Shelf a spike. The disc round the pole the page looks
    // down on is drawn here from the page's own layers, in their order, on a canvas laid over the sphere.
    var CAP_DEG = 5.0, CAP_PX = 1024, caps = [];
    function capPole() {
      var c = cfg.globe && cfg.globe.center;
      return c && Math.abs(c[1]) > 45 ? (c[1] > 0 ? 1 : -1) : 0;
    }
    function capNeeded(pole) {
      if (!pole) return false;
      if (cfg.layers.some(function (d) { return d.cap; })) return true;
      var hit = false;
      function walk(a) {
        if (hit) return;
        if (typeof a[0] === "number") { var y = a[1] * pole; if (y > 85.06 && y < 89.9) hit = true; } else a.forEach(walk);
      }
      style.layers.forEach(function (l) {
        var src = l.type === "fill" && l.source && style.sources[l.source];
        if (!hit && src && src.type === "geojson" && src.data && src.data.features) src.data.features.forEach(function (f) { if (f.geometry && f.geometry.coordinates) walk(f.geometry.coordinates); });
      });
      return hit;
    }
    function capColor(v, p) {
      if (typeof v === "string") return v;
      if (!Array.isArray(v)) return null;
      if (v[0] === "get") return p[v[1]] || null;
      if (v[0] === "coalesce") { for (var i = 1; i < v.length; i++) { var c = capColor(v[i], p); if (c) return c; } return null; }
      return capColor(v[v.length - 1], p);
    }
    function capLayer(m, pole) {
      var cv = document.createElement("canvas"), pics = {}, gl_ = null, prog = null, vbo = null, tex = null, count = 0, dirty = true, H = CAP_PX / 2;
      cv.width = cv.height = CAP_PX;
      cfg.layers.forEach(function (d) {
        if (!d.cap) return;
        var im = new Image();
        im.onload = function () { pics[d.id] = im; redraw(); };
        im.src = d.cap;
      });
      function at(q) {
        var r = (90 - q[1] * pole) / CAP_DEG * H, a = q[0] * Math.PI / 180;
        return [H + r * Math.sin(a), H + r * Math.cos(a)];
      }
      function trace(x, ring, close) {
        ring.forEach(function (q, i) {
          if (!i) { var s0 = at(q); x.moveTo(s0[0], s0[1]); return; }
          var b = ring[i - 1], n = Math.min(180, Math.max(1, Math.ceil(Math.abs(q[0] - b[0]) / 2)));
          for (var k = 1; k <= n; k++) { var s1 = at([b[0] + (q[0] - b[0]) * k / n, b[1] + (q[1] - b[1]) * k / n]); x.lineTo(s1[0], s1[1]); }
        });
        if (close) x.closePath();
      }
      function near(a) { return typeof a[0] === "number" ? a[1] * pole > 90 - CAP_DEG - 1 : a.some(near); }
      function lines(g) {
        return g.type === "Polygon" ? g.coordinates : g.type === "MultiPolygon" ? [].concat.apply([], g.coordinates) :
          g.type === "LineString" ? [g.coordinates] : g.type === "MultiLineString" ? g.coordinates : [];
      }
      function draw() {
        var x = cv.getContext("2d");
        // canvas pixels to a screen pixel at the zoom of the view, so a line here is as wide as the same line outside the disc
        var k = H / Math.max(20, 512 / (2 * Math.PI) * Math.pow(2, m.getZoom()) / Math.cos(m.getCenter().lat * Math.PI / 180) * Math.sin(CAP_DEG * Math.PI / 180));
        x.clearRect(0, 0, CAP_PX, CAP_PX);
        style.layers.forEach(function (l) {
          if (!m.getLayer(l.id) || m.getLayoutProperty(l.id, "visibility") === "none") return;
          var z = m.getZoom();
          if ((l.minzoom != null && z < l.minzoom) || (l.maxzoom != null && z >= l.maxzoom)) return;
          function paint(n, dflt) { var v = m.getPaintProperty(l.id, n); return v == null ? dflt : v; }
          function num(v, dflt) { return typeof v === "number" ? v : Array.isArray(v) && v[0] === "interpolate" ? v[4] : dflt; }
          var src = l.source && style.sources[l.source], md = l.metadata || {}, flt = JSON.stringify(l.filter || "");
          x.setLineDash([]);
          if (l.type === "background") {
            var bg = capColor(paint("background-color"), {});
            if (bg) { x.globalAlpha = num(paint("background-opacity"), 1); x.fillStyle = bg; x.fillRect(0, 0, CAP_PX, CAP_PX); }
          } else if (l.type === "raster" && pics[md["gm:layer"]]) {
            x.globalAlpha = num(paint("raster-opacity"), 1);
            x.drawImage(pics[md["gm:layer"]], 0, 0, CAP_PX, CAP_PX);
          } else if ((l.type === "fill" || l.type === "line") && src && src.type === "geojson" && src.data && src.data.features) {
            src.data.features.forEach(function (f) {
              var g = f.geometry, p = f.properties || {};
              if (!g || !g.coordinates || !g.coordinates.length || !near(g.coordinates)) return;
              if (l.type === "fill") {
                if (!/Polygon/.test(g.type)) return;
                if (flt.indexOf('"_o"') >= 0 && (flt.indexOf('["!",["has","_o"]]') >= 0 ? p._o != null : flt.indexOf('["==",["get","_o"],' + p._o + "]") < 0)) return;
                var c = capColor(paint("fill-color"), p);
                if (!c) return;
                x.globalAlpha = num(paint("fill-opacity"), 1); x.fillStyle = c;
                x.beginPath(); lines(g).forEach(function (r) { trace(x, r, true); }); x.fill("evenodd");
              } else {
                if (p._pc === 1 && flt.indexOf('"_pc"') >= 0) return;
                var lc = capColor(paint("line-color"), p), lw = paint("line-width"), w = num(lw, p._w || 1);
                if (lw && lw[0] === "interpolate" && lw.length === 7) w = Math.min(lw[6], lw[4] * Math.pow(2, z));      // an edge that thins with the zoom
                if (!lc) return;
                x.globalAlpha = num(paint("line-opacity"), 1); x.strokeStyle = lc; x.lineWidth = w * k;
                var ds = paint("line-dasharray");
                if (ds) x.setLineDash(ds.map(function (v) { return v * w * k; }));
                x.beginPath(); lines(g).forEach(function (r) { trace(x, r, false); }); x.stroke();
              }
            });
          }
        });
        x.globalAlpha = 1;
      }
      function redraw() { dirty = true; m.triggerRepaint(); }
      var VS = "uniform mat4 u_m; uniform vec4 u_c; attribute vec3 a_pos; attribute vec2 a_uv; varying vec2 v_uv; varying float v_d;" +
        " void main(){ gl_Position = u_m * vec4(a_pos, 1.0); gl_Position.z = 0.0; v_uv = a_uv; v_d = dot(a_pos, u_c.xyz) + u_c.w; }";
      var FS = "precision mediump float; uniform sampler2D u_t; varying vec2 v_uv; varying float v_d;" +
        " void main(){ if (v_d < 0.0) discard; gl_FragColor = texture2D(u_t, v_uv); }";
      m.on("zoomend", redraw);
      return {
        map: m, redraw: redraw,
        layer: {
          id: "gm-pole", type: "custom", renderingMode: "2d",
          onAdd: function (map_, gl) {
            gl_ = gl;
            function sh(type, src) { var o = gl.createShader(type); gl.shaderSource(o, src); gl.compileShader(o); return o; }
            prog = gl.createProgram();
            gl.attachShader(prog, sh(gl.VERTEX_SHADER, VS)); gl.attachShader(prog, sh(gl.FRAGMENT_SHADER, FS)); gl.linkProgram(prog);
            var v = [], R = 8, S = 96, D = Math.PI / 180;
            function pt(i, j) {
              var c = i / R * (CAP_DEG - 0.04), a = j / S * 2 * Math.PI, sn = Math.sin(c * D), r = c / CAP_DEG / 2;
              v.push(Math.sin(a) * sn, pole * Math.cos(c * D), Math.cos(a) * sn, 0.5 + r * Math.sin(a), 0.5 + r * Math.cos(a));
            }
            for (var i = 0; i < R; i++) for (var j = 0; j < S; j++) { pt(i, j); pt(i + 1, j); pt(i + 1, j + 1); pt(i, j); pt(i + 1, j + 1); pt(i, j + 1); }
            count = v.length / 5;
            vbo = gl.createBuffer(); gl.bindBuffer(gl.ARRAY_BUFFER, vbo); gl.bufferData(gl.ARRAY_BUFFER, new Float32Array(v), gl.STATIC_DRAW);
            tex = gl.createTexture();
          },
          render: function (gl, args) {
            var pd = args && args.defaultProjectionData;
            if (!pd || !(pd.projectionTransition > 0.99)) return;                     // the flat map has no pole
            gl.useProgram(prog);
            gl.activeTexture(gl.TEXTURE0); gl.bindTexture(gl.TEXTURE_2D, tex);
            if (dirty) {
              dirty = false; draw();
              gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, false); gl.pixelStorei(gl.UNPACK_PREMULTIPLY_ALPHA_WEBGL, true);
              gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, cv);
              gl.generateMipmap(gl.TEXTURE_2D);
              gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR_MIPMAP_LINEAR); gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
              gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE); gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
            }
            gl.uniform1i(gl.getUniformLocation(prog, "u_t"), 0);
            gl.uniformMatrix4fv(gl.getUniformLocation(prog, "u_m"), false, new Float32Array(pd.mainMatrix));
            gl.uniform4fv(gl.getUniformLocation(prog, "u_c"), new Float32Array(pd.clippingPlane));
            gl.bindBuffer(gl.ARRAY_BUFFER, vbo);
            var a0 = gl.getAttribLocation(prog, "a_pos"), a1 = gl.getAttribLocation(prog, "a_uv");
            gl.enableVertexAttribArray(a0); gl.vertexAttribPointer(a0, 3, gl.FLOAT, false, 20, 0);
            gl.enableVertexAttribArray(a1); gl.vertexAttribPointer(a1, 2, gl.FLOAT, false, 20, 12);
            gl.disable(gl.CULL_FACE); gl.disable(gl.DEPTH_TEST); gl.disable(gl.STENCIL_TEST); gl.enable(gl.BLEND); gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA);
            gl.drawArrays(gl.TRIANGLES, 0, count);
            window.__gmPoleFrames = (window.__gmPoleFrames || 0) + 1;
          }
        }
      };
    }
    function redrawCaps(m) { caps.forEach(function (c) { if (!m || c.map === m) c.redraw(); }); }
    function addLinkLayers(m) {
      var pole = capPole();
      if (capNeeded(pole)) {
        var pc = capLayer(m, pole), top = style.layers.filter(function (l) { return l.type === "symbol" && m.getLayer(l.id); })[0];
        caps.push(pc);
        m.addLayer(pc.layer, top ? top.id : undefined);
      }
      Object.keys(U3).forEach(function (lid) {
        var ul = underLayer(m, lid, U3[lid]);
        var before = style.layers.filter(function (l) { return l.type === "symbol" && m.getLayer(l.id); })[0];
        m.addLayer(ul.layer, before ? before.id : undefined);
        ul.map = m;
        underLayers.push(ul);
      });
      Object.keys(L3).forEach(function (lid) {
        var ll = linkLayer(m, lid, L3[lid]);
        var before = style.layers.filter(function (l) { return l.type === "symbol" && m.getLayer(l.id); })[0];
        m.addLayer(ll.layer, before ? before.id : undefined);
        ll.map = m;
        linkLayers.push(ll);
      });
    }
    function applyLinks(m) {
      linkLayers.forEach(function (ll) { if (ll.map === m) ll.setOn(vis[ll.id] && sideOk(m, ll.id)); });
      underLayers.forEach(function (ul) { if (ul.map === m) ul.setOn(vis[ul.id] && sideOk(m, ul.id)); });
    }
    function pickLink(m, point) {
      var hit = null;
      linkLayers.forEach(function (ll) {
        if (ll.map === m && ll.isOn()) { var h = ll.pick(point, 7); if (h && (!hit || h.px < hit.px)) hit = { d: defs[ll.id], link: h.link, px: h.px }; }
      });
      return hit;
    }
    E.linksDrawn = function (lid) {
      // how many of the layer's links were drawn in the last frame with a point inside the map (0 when the layer is off or the page is flat)
      var ll = linkLayers.filter(function (x) { return x.id === lid && x.map === map; })[0], cv = map.getCanvas(), n = 0;
      if (!ll || !ll.isOn()) return 0;
      (L3[lid].links || []).forEach(function (lk) {
        for (var k = 0; k <= 4; k++) {
          var q = ll.screen(lk.key, k / 4);
          if (q && q[0] >= 0 && q[1] >= 0 && q[0] <= cv.clientWidth && q[1] <= cv.clientHeight) { n++; break; }
        }
      });
      return n;
    };
    E.linkVisible = function (lid) { return linkLayers.some(function (x) { return x.id === lid && x.map === map && x.isOn(); }); };
    E.linkOnScreen = function (lid, key, share) {
      // the map that draws the layer (the right one of a swipe compare when the layer is a right-side layer); both share one camera
      var ll = linkLayers.filter(function (x) { return x.id === lid && x.isOn(); })[0] || linkLayers.filter(function (x) { return x.id === lid && x.map === map; })[0];
      return ll ? ll.screen(key, share) : null;
    };

    // what a click means, the first the one meant (find.js meant): a dot or a line right under the pointer before one a few pixels off, the areas from the top down
    function hitsAt(m, pt) {
      var ids = interactive(m), tol = ctx.tolerance(), seen = {}, marks = [], areas = [], rims = [];
      if (!ids.length) return [];
      var area = function (f, d) { return f.layer.type === "fill" || f.layer.type === "fill-extrusion" || d.kind === "polygon"; };
      var take = function (f, near) {
        var md = f.layer.metadata || {}, d = defs[md["gm:layer"]], p = f.properties || {}, key = md["gm:layer"] + JSON.stringify(p);
        if (!d || seen[key] || p._pe || (near && area(f, d)) || (area(f, d) && f.layer.type === "line")) return;
        seen[key] = 1;
        (!area(f, d) ? marks : d.style && d.style.fillOpacity === 0 ? rims : areas).push({ def: d, p: p, g: f.geometry, from: f });
      };
      m.queryRenderedFeatures(pt, { layers: ids }).forEach(function (f) { take(f, false); });
      m.queryRenderedFeatures([[pt.x - tol, pt.y - tol], [pt.x + tol, pt.y + tol]], { layers: ids }).forEach(function (f) { take(f, true); });
      return window.gmapFind.meant(marks, areas, rims);
    }
    function wireClicks(m) {
      m.on("click", function (e) {
        clickFns.forEach(function (fn) { fn(e.lngLat.lng, e.lngLat.lat); });
        if (measuring) return;
        var lk = pickLink(m, e.point);
        // a link a few pixels off gives way to a mast, a building or a point right under the pointer (links meet at the mast heads)
        if (lk && lk.px > 2.5 && m.queryRenderedFeatures(e.point, { layers: interactive(m) }).length) lk = null;
        if (lk) {
          var lp = { _p: lk.link.key, status: lk.link.status };
          if (ctx.onFeature && lk.d) ctx.onFeature(lk.d, lp);
          if (cfg.controls.popups && profiles[lk.link.key]) {
            new maplibregl.Popup({ maxWidth: "min(640px, 94vw)", className: "gm-link-popup" }).setLngLat(e.lngLat).setDOMContent(linkPopup(lk.d, lp)).addTo(m);
          }
          return;
        }
        var hits = hitsAt(m, e.point);
        if (!hits.length) { ctx.clicked([], e.lngLat.lng, e.lngLat.lat); return; }
        var f = hits[0].from, md = f.layer.metadata || {}, d = hits[0].def;
        if (ctx.onFeature && d) ctx.onFeature(d, f.properties || {});
        if (f.properties && f.properties._p && profiles[f.properties._p] && cfg.controls.popups) {
          new maplibregl.Popup({ maxWidth: "min(640px, 94vw)", className: "gm-link-popup" }).setLngLat(e.lngLat).setDOMContent(linkPopup(d, f.properties)).addTo(m);
          return;
        }
        if (md["gm:role"] === "cluster") {
          var src = m.getSource(f.layer.source), cid = f.properties.cluster_id, c = f.geometry.coordinates;
          var pz = (ml.clusters[d.id] || {}).pointsZoom;
          if (src && src.getClusterExpansionZoom && cid != null) {
            src.getClusterExpansionZoom(cid).then(function (z) { m.easeTo({ center: c, zoom: z, animate: !reduce }); });
          } else m.easeTo({ center: c, zoom: Math.min(pz != null ? pz : m.getZoom() + 2, m.getZoom() + 3), animate: !reduce });
          return;
        }
        ctx.clicked(hits, e.lngLat.lng, e.lngLat.lat);
      });
      m.on("mousemove", function (e) {
        if (measuring) { m.getCanvas().style.cursor = "crosshair"; return; }
        var n = pickLink(m, e.point) ? 1 : hitsAt(m, e.point).length;
        m.getCanvas().style.cursor = n ? "pointer" : "";
      });
    }

    E.resetView = function () {
      // the page's opening view (view.js): the box whole in the part of the map that nothing lies over
      var cv = map.getContainer();
      if (cfg.globe) { var gr = globeFit(cv); map.jumpTo({ center: gr.center, zoom: gr.zoom, bearing: 0 }); }
      else map.jumpTo(Object.assign(flat(cv), { bearing: 0, pitch: 0 }));
      openZoom = map.getZoom() + 1;
      sizeMarks();
      if (V && mode3d) map.jumpTo(open3d(map));
    };
    E.getView = function () { var c = map.getCenter(); return { z: map.getZoom() + 1, lat: c.lat, lng: c.lng, pitch: map.getPitch(), bearing: map.getBearing() }; };
    E.setView = function (z, lat, lng, pitch, bearing) {
      var o = { center: [lng, lat], zoom: Math.max(0, z - 1) };
      if (V && mode3d && pitch != null) { o.pitch = pitch; o.bearing = bearing || 0; }
      map.jumpTo(o);
    };
    // ---- 3D: terrain on or off, the extrusions or the flat layers under them, rotation, the camera
    E.has3D = !!V;
    E.is3D = function () { return mode3d; };
    E.set3D = function (on, opts) {
      if (!V) return;
      mode3d = !!on;
      maps.forEach(function (m) {
        if (V.terrain && ml.dem) m.setTerrain(mode3d && V.terrainOn !== false ? { source: "gm-dem", exaggeration: V.exaggeration } : null);
        apply(m);
        rotation(m, mode3d);
      });
      linkLayers.concat(underLayers).forEach(function (ll) { ll.rebuild(); });          // the links follow the terrain on or off
      scaleNote();
      label3d();
      var cam = mode3d ? { pitch: (opts && opts.pitch != null) ? opts.pitch : V.pitch, bearing: (opts && opts.bearing != null) ? opts.bearing : V.bearing } : { pitch: 0, bearing: 0 };
      if (reduce || (opts && opts.animate === false)) map.jumpTo(cam); else map.easeTo(Object.assign(cam, { duration: 700 }));
      if (ctx.on3D) ctx.on3D(mode3d);
    };
    // the room the story's column takes: kept here and given to each camera move as an offset (map.setPadding redraws the terrain
    // synchronously, which takes a minute with software WebGL)
    var pad = { top: 0, right: 0, bottom: 0, left: 0 };
    E.setPadding = function (p) { pad = Object.assign({ top: 0, right: 0, bottom: 0, left: 0 }, p || {}); };
    E.flyTo = function (v, animate) {
      // a story chapter's view: a box or a centre and a zoom (the page's numbers), with a pitch and a bearing when the page is in 3D
      var cam = {}, off = [(pad.left - pad.right) / 2, (pad.top - pad.bottom) / 2];
      if (V && mode3d) { cam.pitch = v.pitch != null ? v.pitch : V.pitch; cam.bearing = v.bearing != null ? v.bearing : V.bearing; }
      else { cam.pitch = 0; cam.bearing = 0; }
      gmapView.asked = null;
      if (v.bbox && !cam.pitch && !cam.bearing) {                       // a flat chapter opens as the page does (view.js)
        var vo = gmapView.opening(v.bbox, gmapView.room(map.getContainer(), cfg, pad), [Math.max(1, cfg.minZoom), cfg.maxZoom]);
        cam.center = vo.center; cam.zoom = vo.zoom - 1; off = [0, 0];
      } else if (v.bbox) {
        var ph = (pad.left + pad.right) / 2 + 30, pv = (pad.top + pad.bottom) / 2 + 30;      // sized for the room left, centred by the offset
        var c = map.cameraForBounds([[v.bbox[0], v.bbox[1]], [v.bbox[2], v.bbox[3]]], { bearing: cam.bearing, padding: { top: pv, bottom: pv, left: ph, right: ph } });
        if (!c) return;
        cam.center = c.center; cam.zoom = Math.min(c.zoom, cfg.maxZoom - 1);
      } else {
        cam.center = [v.center[0], v.center[1]]; cam.zoom = Math.max(0, (v.zoom != null ? v.zoom : map.getZoom() + 1) - 1);
      }
      // the target sits in the middle of the room the column leaves: the camera centre moves by the offset, worked out on the ground
      // (MapLibre's own offset reads the terrain back from the GPU on every call, which software WebGL takes many seconds over)
      if (off[0] || off[1]) {
        var mc = maplibregl.MercatorCoordinate.fromLngLat(cam.center), k = 1 / (512 * Math.pow(2, cam.zoom)), br = cam.bearing * Math.PI / 180;
        var oy = off[1] / Math.max(0.3, Math.cos(cam.pitch * Math.PI / 180));        // up the screen, a pixel covers more ground on a tilted view
        var dx = (off[0] * Math.cos(br) - oy * Math.sin(br)) * k, dy = (off[0] * Math.sin(br) + oy * Math.cos(br)) * k;
        cam.center = new maplibregl.MercatorCoordinate(mc.x - dx, mc.y - dy, 0).toLngLat();
      }
      if (reduce || animate === false) map.jumpTo(cam);
      else map.flyTo(Object.assign(cam, { duration: 2200, essential: false }));
    };
    E.zoom = function () { return map.getZoom() + 1; };
    E.onMove = function (fn) { moveFns.push(fn); };
    // 2.3.0: a place on screen, and a call on every frame the map draws (the story's marks follow the map, also under pitch and bearing)
    E.project = function (lng, lat) { var pt = map.project([lng, lat]); return { x: pt.x, y: pt.y }; };
    E.onRender = function (fn) { map.on("render", function () { fn(); }); };
    E.onMapClick = function (fn) { clickFns.push(fn); };
    E.idle = function (fn) {
      var n = maps.length, k = 0;
      maps.forEach(function (m) {
        var go = function () { if (++k === n) fn(); };
        if (m.loaded() && !m.isMoving() && m.areTilesLoaded()) go(); else { m.once("idle", go); m.triggerRepaint(); }
      });
    };
    E.setMeasuring = function (on) {
      measuring = on;
      maps.forEach(function (m) { m.getCanvas().style.cursor = on ? "crosshair" : ""; m.doubleClickZoom[on ? "disable" : "enable"](); });
    };

    E.setBase = function (id) {
      var b = (cfg.basemaps || []).filter(function (x) { return x.id === id; })[0];
      maps.forEach(function (m) {
        (cfg.basemaps || []).forEach(function (x) {
          style.layers.forEach(function (l) {
            if ((l.metadata || {})["gm:layer"] === "base:" + x.id && m.getLayer(l.id)) m.setLayoutProperty(l.id, "visibility", x.id === id ? "visible" : "none");
          });
        });
        var mz = b && b.mode !== "bundled" ? Math.min(cfg.maxZoom, b.maxZoom) : Math.min(cfg.maxZoom, cfg.bundledMaxZoom);
        m.setMaxZoom(mz - 1);
        tilesOn = !!b && b.mode !== "bundled";
        groundOf(m);
      });
    };
    // ---- 1.1.0: what the frame's rail and corner need from the engine
    E.zoomEnds = function () { var z = map.getZoom(); return { near: z >= map.getMaxZoom() - 0.01, far: z <= map.getMinZoom() + 0.01 }; };
    E.zoomBy = function (d) { map.easeTo({ zoom: map.getZoom() + d, duration: reduce ? 0 : 250 }); };
    E.getBearingPitch = function () { return { bearing: map.getBearing(), pitch: map.getPitch() }; };
    E.resetNorth = function () { map.easeTo({ bearing: 0, pitch: 0, duration: reduce ? 0 : 500 }); };
    E.onRotate = function (fn) { map.on("rotate", fn); map.on("pitch", fn); };
    E.resize = function () { maps.forEach(function (m) { m.resize(); }); };
    E.namesShown = function () {                                          // the place names in view, each once, for the page's own state
      var ids = map.getStyle().layers.map(function (l) { return l.id; }).filter(function (id) { return id.indexOf("gm-names") === 0; }), seen = {};
      return (ids.length ? map.queryRenderedFeatures({ layers: ids }) : []).map(function (f) {
        var g = f.geometry, p = g.type === "Point" ? map.project(g.coordinates) : { x: 0, y: 0 }, q = f.properties;
        return { t: q.name, place: q.kind === "place", must: !!q.must, out: !!q.out, x: Math.round(p.x), y: Math.round(p.y) };
      }).filter(function (n) { var k = n.t + "|" + n.x + "|" + n.y; return n.t && !seen[k] && (seen[k] = true); });
    };
    E.getBounds = function () { var b = map.getBounds(); return [b.getWest(), b.getSouth(), b.getEast(), b.getNorth()]; };
    E.setTerrainOpts = function (o) {
      if (!V || !V.terrain || !ml.dem) return;
      if (o.exaggeration != null) V.exaggeration = o.exaggeration;
      if (o.on != null) V.terrainOn = !!o.on;
      var want = mode3d && V.terrainOn !== false;
      maps.forEach(function (m) { m.setTerrain(want ? { source: "gm-dem", exaggeration: V.exaggeration } : null); });
      linkLayers.concat(underLayers).forEach(function (ll) { ll.rebuild(); });
      scaleNote();
    };

    E.setLayerVisible = function (id, on) { vis[id] = !!on; maps.forEach(apply); };
    E.isLayerVisible = function (id) { return !!vis[id]; };
    // a name cut by the map's edge, or half under the key, the sheet or a button, is not shown: a reader takes 'eham' for a name
    // A town whose name would be cut on the right of its dot takes it on the left, and the other way round; a district's stays on its middle there.
    var cutNow = "", cutData = {}, WIDE = { hood: 4.3, admin: 4.8, capital: 4.8, country: 5.2 };
    function wholeNames() { wholeLabels(); wholePlaces(); }
    // the names of the data's own points the same way: a peak's stood cut at the edge of a phone, and behind the title of a video
    function wholeLabels() {
      if (!map || !style) return;
      var cv = map.getContainer(), w = cv.clientWidth, h = cv.clientHeight, boxes = gmapView.over(cv);
      (cfg.featureLabels || []).forEach(function (fl) {
        var l = style.layers.filter(function (x) { return x.id === fl.layer + "--sym" && x.type === "symbol" && (x.layout || {})["text-variable-anchor"] && map.getLayer(x.id); })[0];
        var fs = (data[fl.layer] || {}).features || [];
        if (!l || !fs.length || fs.length > MOST_LABELS || (l.layout || {})["icon-image"]) return;
        var gone = {}, turn = {}, keep = {}, under = {}, big = window.__gmMarks || 1, above = l.layout["text-variable-anchor"].length === 1;      // a video's names are drawn larger
        var said = [], places = l.layout["text-variable-anchor"], runs = fl.off && !above ? gmapSides.lines(data, fl.off, fl.field, function (c) { return map.project(c); }, w, h) : null;
        fs.forEach(function (f) {
          var g = f.geometry, words = f.properties && f.properties[fl.field] != null ? String(f.properties[fl.field]) : "";
          if (!g || g.type !== "Point" || !words) return;
          var q = map.project(g.coordinates), n = Math.min(words.length, 12), wide = (6.6 * Math.max(n, Math.ceil(words.length / Math.max(1, Math.ceil(words.length / 14)))) + 9) * big;
          function out(a, b) { return gmapView.cut({ left: a, right: b, top: q.y - (above ? 26 : 9) * big, bottom: q.y + (above ? 0 : 9) * big }, w, h, boxes); }
          if (q.x < -wide || q.x > w + wide || q.y < -20 * big || q.y > h + 20 * big) return;
          if (window.__gmOver && window.__gmOver.some(function (t) { return q.x > t.left && q.x < t.right && q.y > t.top && q.y < t.bottom; })) under[words] = 1;
          if (runs) said.push({ words: words, x: q.x, y: q.y, wide: wide - 9 * big });
          if (above) { if (out(q.x - wide / 2, q.x + wide / 2)) gone[words] = 1; return; }
          var r = out(q.x, q.x + wide), s = out(q.x - wide, q.x);
          if (r && s) gone[words] = 1; else if (r) turn[words] = 1; else if (s) keep[words] = 1;
        });
        // on a map of lines a name keeps off the lines its point is not on, or waits for a closer zoom
        var sides = gmapSides.of(said, places, runs, { high: 12 * big, gap: 9 * big }) || {}, kinds = {};
        Object.keys(sides).forEach(function (n) {
          var free = sides[n].filter(function (p) { return !(turn[n] ? /left$/ : keep[n] ? /right$/ : /^$/).test(p); });
          if (!free.length) gone[n] = 1; else { (kinds[free.join()] = kinds[free.join()] || []).push(n); }
          delete turn[n]; delete keep[n];
        });
        var a = Object.keys(gone).sort(), left = Object.keys(turn).sort(), right = Object.keys(keep).sort(), covered = Object.keys(under).sort(), key = [a, left, right, covered].concat(Object.keys(kinds).sort().map(function (k) { return [k].concat(kinds[k].sort()); })).map(function (v) { return v.join("|"); }).join("||");
        if (key === (cutData[l.id] || "||||||")) return;
        cutData[l.id] = key;
        if (window.__gmOver) offCovered(fl, covered);
        var gap = l.layout["text-radial-offset"], d = typeof gap === "number" ? gap : 1, k = 0.7 * d;
        var to = { left: [d, 0], right: [-d, 0], top: [0, d], bottom: [0, -d], "top-left": [k, k], "top-right": [-k, k], "bottom-left": [k, -k], "bottom-right": [-k, -k] };
        var at = l.layout["text-variable-anchor"].reduce(function (v, w1) { return v.concat([w1, to[w1]]); }, []);
        var get = ["to-string", ["get", fl.field]], no = ["!", ["in", get, ["literal", a]]], cases = [[left, /right$/], [right, /left$/]].concat(Object.keys(kinds).map(function (k) {
          return [kinds[k], new RegExp("^(" + k.split(",").join("|") + ")$")]; })).filter(function (c) { return c[0].length; });
        maps.forEach(function (m) {
          if (!m.getLayer(l.id)) return;
          m.setFilter(l.id, a.length ? (l.filter ? ["all", l.filter, no] : no) : (l.filter || null));
          m.setLayoutProperty(l.id, "text-variable-anchor-offset", cases.length ? cases.reduce(function (v, c) {
            return v.concat([["in", get, ["literal", c[0]]], ["literal", only(at, c[1])]]); }, ["case"]).concat([["literal", at]]) : undefined);
        });
      });
    }
    // a video's title, key and compass lie over the ground for good: a mark half under one of them is left out with its name
    function offCovered(fl, words) {
      var no = ["!", ["in", ["to-string", ["get", fl.field]], ["literal", words]]];
      style.layers.filter(function (x) { return x.source && (x.metadata || {})["gm:layer"] === fl.layer && (x.type === "circle" || x.id === fl.layer + "--shape"); }).forEach(function (x) {
        maps.forEach(function (m) { if (m.getLayer(x.id)) m.setFilter(x.id, words.length ? (x.filter ? ["all", x.filter, no] : no) : (x.filter || null)); });
      });
    }
    var MOST_LABELS = 400;
    function wholePlaces() {
      if (!map || !style || !cfg.names) return;
      var ids = style.layers.filter(function (l) { return (l.metadata || {})["gm:role"] === "names" && l.type === "symbol" && map.getLayer(l.id); });
      if (!ids.length) return;
      var cv = map.getContainer(), w = cv.clientWidth, h = cv.clientHeight, boxes = gmapView.over(cv), gone = {}, turn = {}, keep = {};
      ((data[cfg.names.id] || {}).features || []).forEach(function (f) {
        var g = f.geometry, p = f.properties || {}, words = String(p.name || "");
        if (!g || g.type !== "Point" || !words) return;
        var q = map.project(g.coordinates), half = (WIDE[p.tier] || 3.4) * Math.max.apply(null, words.split("\n").map(function (x) { return x.length; }));
        function out(x) { return gmapView.cut({ left: x - half, right: x + half, top: q.y - 9, bottom: q.y + 9 }, w, h, boxes); }
        if (!/^(capital|city|town|village)$/.test(p.tier)) {
          if (out(q.x)) gone[words] = 1; else if (out(q.x - half - 11) || out(q.x + half + 11)) turn[words] = 1;
          return;
        }
        if (q.x < 0 || q.x > w) { if (q.x + 2 * half + 5 > 0 && q.x - 2 * half - 5 < w) gone[words] = 1; return; }
        if (!out(q.x + half + 5)) { if (out(q.x - half - 5)) keep[words] = 1; return; }
        if (!out(q.x - half - 5)) turn[words] = 1; else if (out(q.x)) gone[words] = 1;
      });
      var list = Object.keys(gone).sort(), left = Object.keys(turn).sort(), right = Object.keys(keep).sort(), key = [list, left, right].map(function (v) { return v.join("|"); }).join("||"), no = ["!", ["in", ["get", "name"], ["literal", list]]];
      if (key === cutNow) return;
      cutNow = key;
      ids.forEach(function (l) {
        maps.forEach(function (m) { if (m.getLayer(l.id)) m.setFilter(l.id, list.length ? (l.filter ? ["all", l.filter, no] : no) : (l.filter || null)); });
        var at = beside(l.layout || {});
        if (at) maps.forEach(function (m) {
          if (m.getLayer(l.id)) m.setLayoutProperty(l.id, "text-variable-anchor-offset", left.length + right.length ? ["case",
            ["in", ["get", "name"], ["literal", left]], ["literal", only(at, at[0] === "left" ? /right/ : /^(center|top|bottom)$/)],
            ["in", ["get", "name"], ["literal", right]], ["literal", only(at, at[0] === "left" ? /left/ : /./)], ["literal", at]] : at);
        });
      });
    }
    function only(at, kind) { return at.filter(function (v, i) { return kind.test(at[i - i % 2]); }); }      // of the places about a dot, those of a kind
    function beside(lay) {                                // where a layer's names may stand about their dots, or null
      var o = lay["text-variable-anchor-offset"], a = lay["text-variable-anchor"], r = lay["text-radial-offset"];
      if (o || !a) return o || null;
      var to = { left: [r, 0], right: [-r, 0], top: [0, r], bottom: [0, -r], center: [0, 0] };
      return a.reduce(function (s, k) { return s.concat([k, to[k]]); }, []);
    }
    E.setNamesVisible = function (on) { namesOn = !!on; maps.forEach(apply); };
    E.namesVisible = function () { return namesOn; };
    var OPACITY = { fill: ["fill-opacity"], line: ["line-opacity"], circle: ["circle-opacity", "circle-stroke-opacity"], symbol: ["text-opacity", "icon-opacity"], raster: ["raster-opacity"],
                    "fill-extrusion": ["fill-extrusion-opacity"] };
    E.setLayerOpacity = function (id, k) {
      var d = defs[id];
      if (!d) return;
      factor[id] = k;
      linkLayers.concat(underLayers).forEach(function (ll) { if (ll.id === id) ll.setAlpha(k); });
      style.layers.forEach(function (l) {
        if ((l.metadata || {})["gm:layer"] !== id) return;
        (OPACITY[l.type] || []).forEach(function (prop) {
          var base = (l.paint || {})[prop];
          if (base == null) base = 1;
          var v;
          if (Array.isArray(base) && base[0] === "step") {               // a mast or link width band: its zoom steps keep, its 1 becomes k
            v = base.map(function (x, i) { return i >= 2 && i % 2 === 0 && typeof x === "number" ? x * k : x; });
          } else if (typeof base !== "number") return;
          else v = d.kind === "image" || (d.kind === "live" && d.raster) ? k : base * k;      // a picture's slider is its opacity
          maps.forEach(function (m) { if (m.getLayer(l.id)) m.setPaintProperty(l.id, prop, v); });
        });
      });
      redrawCaps();
    };
    // 2.0.0: a story chapter's highlight. Each layer a chapter can highlight is drawn in two passes (webmap_maplibre.highlight_passes): the
    // rest, faded, and the features that stand out. A chapter that highlights the layer swaps both passes' test from the map's own (_hl) to
    // "this chapter is in the feature's list" (_hc, a text such as ",0,2,"); any other chapter puts the map's own test back. The layer's
    // other filters, and the time slider's, are kept.
    E.storyHighlight = function (i, lid, all) {
      var key = "," + i + ",", has = ["in", key, ["coalesce", ["to-string", ["get", "_hc"]], ""]];
      style.layers.forEach(function (l) {
        var md = l.metadata || {}, id = md["gm:layer"];
        if ((all || []).indexOf(id) < 0 || md["gm:period"]) return;
        if (l._gmOwn === undefined) l._gmOwn = l.filter || null;                    // the filter the page was built with
        var own = l._gmOwn, f = own;
        if (id === lid) {
          var cond = /--rest$/.test(l.id) ? ["!", has] : has;
          var keep = own && own[0] === "all" && own.length === 3 ? own[1] : null;   // ["all", the layer's own filter, the _hl test]
          f = keep ? ["all", keep, cond] : cond;
        }
        l.filter = f;
        var d = defs[id], g = d && d.time && timeFilter ? (f ? ["all", f, timeFilter] : timeFilter) : f;
        maps.forEach(function (m) { if (m.getLayer(l.id)) m.setFilter(l.id, g); });
      });
      // the names: what this chapter singles out; and a name that is light for the dark fill under it is dark again while that fill is faded
      var faded = !!lid && (defs[lid] || {}).kind === "polygon", tk = cfg.tokens || {};
      style.layers.forEach(function (l) {
        if (l.source !== "gm-names") return;
        if (l.id === "gm-names-chapter") { l.filter = ["in", key, ["coalesce", ["get", "ch"], ""]]; cutNow = null; wholeNames(); }
        else if (!l.paint || !tk.label) return;
        else ["text-color", "text-halo-color"].forEach(function (k) {
          var own = l.paint[k], dark = k === "text-color" ? tk.label : tk.land || tk.background;
          if (!Array.isArray(own) || own[0] !== "case" || JSON.stringify(own[1]) !== '["==",["get","on"],2]') return;
          var now = faded ? own.slice(0, 2).concat([dark], own.slice(3)) : own;
          maps.forEach(function (m) { if (m.getLayer(l.id)) m.setPaintProperty(l.id, k, now); });
        });
      });
    };
    E.setTime = function (i, mode) {
      var tf = mode === "cumulative" ? ["all", [">=", ["get", "_t"], 0], ["<=", ["get", "_t"], i]] : ["==", ["get", "_t"], i];
      timeFilter = tf;
      style.layers.forEach(function (l) {
        var d = defs[(l.metadata || {})["gm:layer"]];
        if (!d || !d.time) return;
        // 1.11.0: a cluster layer of a layer on the slider holds one cluster set per period; the slider picks the set
        var md = l.metadata || {}, f;
        if (md["gm:period"] && md["gm:z"] != null) f = ["all", ["==", ["get", "_z"], md["gm:z"]], ["==", ["get", "_per"], i]];   // 1.12.0: a GeoJSON layer's sets
        else if (md["gm:period"]) f = ["==", ["get", "_per"], i];
        else if (d.timeMode === "before") f = l.filter ? ["all", l.filter, ["<", ["get", "_t"], i]] : ["all", [">=", ["get", "_t"], 0], ["<", ["get", "_t"], i]];   // 5.23.0: a cube's earlier periods
        else f = l.filter ? ["all", l.filter, tf] : tf;
        maps.forEach(function (m) { if (m.getLayer(l.id)) m.setFilter(l.id, f); });
      });
    };
    E.setCompare = function (x, stageLeft) {
      cmpX = x;
      // 5.24.1 (run day 11, item 33): x is measured on the stage beside the panel; the map's own box may start under the panel, so the clip
      // is moved by the gap between the two (with the panel open the left picture was hidden under it)
      if (mapB) {
        var c = mapB.getContainer(), off = stageLeft == null ? 0 : stageLeft - c.getBoundingClientRect().left;
        c.style.clipPath = "inset(0 0 0 " + Math.round(x + off) + "px)";
      }
      clearTimeout(cmpSoon); cmpSoon = setTimeout(function () { if (atRest) wholeNames(); }, 200);       // the names under the divider's tags give way where it comes to rest
    };

    // ---- popups, search, measure
    var pop = null;
    E.popup = function (lng, lat, node) { E.closePopup(); pop = new maplibregl.Popup({ maxWidth: "280px" }).setLngLat([lng, lat]).setDOMContent(node).addTo(map); };
    E.closePopup = function () { if (pop) { pop.remove(); pop = null; } };
    E.goTo = function (t) {
      if (t.bbox) map.fitBounds([[t.bbox[0], t.bbox[1]], [t.bbox[2], t.bbox[3]]], { maxZoom: (t.maxZoom || 9) - 1, padding: 40, animate: !reduce });
      else map.jumpTo({ center: [t.lng, t.lat], zoom: Math.min(cfg.maxZoom, t.zoom || 12) - 1 });
    };
    function measureLayers(m) {
      m.addSource("gm-measure", { type: "geojson", data: { type: "FeatureCollection", features: [] } });
      m.addLayer({ id: "gm-measure-fill", type: "fill", source: "gm-measure", filter: ["==", ["geometry-type"], "Polygon"], paint: { "fill-color": tk.emphasis, "fill-opacity": 0.12 } });
      m.addLayer({ id: "gm-measure-line", type: "line", source: "gm-measure", filter: ["!=", ["geometry-type"], "Point"],
                   paint: { "line-color": tk.emphasis, "line-width": 2.5, "line-dasharray": [3, 2] } });
      m.addLayer({ id: "gm-measure-pt", type: "circle", source: "gm-measure", filter: ["==", ["geometry-type"], "Point"],
                   paint: { "circle-radius": 4, "circle-color": tk.legend_bg, "circle-stroke-color": tk.emphasis, "circle-stroke-width": 2 } });
    }
    // the thing clicked or found: its own outline, light under dark, over the data and under the names; a piece of a tile is tinted, its cut has no line
    function markLayers(m) {
      var src = function (id) { m.addSource(id, { type: "geojson", data: { type: "FeatureCollection", features: [] } }); };
      src("gm-mark"); src("gm-mark-cut");
      var over = style.layers.filter(function (l) { return l.type === "symbol" && m.getLayer(l.id); })[0], before = over ? over.id : undefined;
      m.addLayer({ id: "gm-mark-tint", type: "fill", source: "gm-mark-cut", paint: { "fill-color": tk.emphasis, "fill-opacity": 0.35 } }, before);
      m.addLayer({ id: "gm-mark-case", type: "line", source: "gm-mark", layout: { "line-join": "round", "line-cap": "round" }, paint: { "line-color": tk.legend_bg, "line-width": 6, "line-opacity": 0.9 } }, before);
      m.addLayer({ id: "gm-mark-line", type: "line", source: "gm-mark", layout: { "line-join": "round", "line-cap": "round" }, paint: { "line-color": tk.label, "line-width": 2.5 } }, before);
      m.addLayer({ id: "gm-mark-dot", type: "circle", source: "gm-mark", filter: ["==", ["geometry-type"], "Point"],
                   paint: { "circle-radius": 11, "circle-opacity": 0, "circle-stroke-color": tk.label, "circle-stroke-width": 3 } });
    }
    E.mark = function (whole, cut) {
      var put = function (m, id, fs) { var s = m.getSource(id); if (s) s.setData({ type: "FeatureCollection", features: fs.map(function (f) { return { type: "Feature", properties: {}, geometry: f.geometry }; }) }); };
      maps.forEach(function (m) { put(m, "gm-mark", whole); put(m, "gm-mark-cut", cut); });
    };
    E.drawMeasure = function (pts, closed) {
      mPts = pts; mClosed = closed;
      var fs = pts.map(function (p) { return { type: "Feature", properties: {}, geometry: { type: "Point", coordinates: p } }; });
      if (closed && pts.length >= 3) fs.push({ type: "Feature", properties: {}, geometry: { type: "Polygon", coordinates: [pts.concat([pts[0]])] } });
      else if (pts.length >= 2) fs.push({ type: "Feature", properties: {}, geometry: { type: "LineString", coordinates: pts } });
      maps.forEach(function (m) { var s = m.getSource("gm-measure"); if (s) s.setData({ type: "FeatureCollection", features: fs }); });
    };

    // ---- image export: each map's canvas copied in its own render event (the drawing buffer is still whole then)
    // a browser prints a WebGL canvas empty: for the sheet each map's picture, read right after it is drawn, stands where its canvas is
    E.printPicture = function (on) {
      maps.forEach(function (m) {
        var cv = m.getCanvas(), old = cv.parentNode.querySelector(".gm-shot"), im;
        if (old) old.remove();
        if (!on) return;
        im = document.createElement("canvas");             // a 2D canvas prints, and is filled at once (an image may still be decoding)
        im.className = "gm-shot"; im.width = cv.width; im.height = cv.height;
        m.redraw();
        im.getContext("2d").drawImage(cv, 0, 0);
        cv.parentNode.insertBefore(im, cv);
      });
    };
    E.snapshot = function (cb) {
      var W = map.getCanvas().width, H = map.getCanvas().height, scale = W / Math.max(1, map.getContainer().clientWidth), parts = [], n = 0;
      maps.forEach(function (m, i) {
        m.once("render", function () {
          var c = document.createElement("canvas"); c.width = W; c.height = H;
          c.getContext("2d").drawImage(m.getCanvas(), 0, 0, W, H);
          parts[i] = c;
          if (++n === maps.length) {
            var x = cmpX == null ? null : Math.round(cmpX * scale);
            cb({ width: W, height: H, scale: scale, divider: mapB ? x : null,
                 parts: mapB ? [{ canvas: parts[0], x0: 0, x1: x }, { canvas: parts[1], x0: x, x1: W }] : [{ canvas: parts[0], x0: 0, x1: W }] });
          }
        });
        m.triggerRepaint();
      });
    };
    return E;
  }
})();
