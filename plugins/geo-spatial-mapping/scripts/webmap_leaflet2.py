"""Leaflet 2.0 pages, behind a switch (5.23.0, TODO "Leaflet 2.0", decided 2026-12-01).

# 5.23.0 (TODO, waiting list: Leaflet 2.0): the npm registry was read on 2026-12-08 and holds no final 2.0.0, only betas up to
# 2.0.0-beta.6 (2026-12-03). The decision says the Leaflet pages move to 2.0 once the final release is out; until then Leaflet 1.9.4
# stays the default and this module builds the 2.0 path against the newest beta, used only when a page asks for it:
#   MapSpec `webmap.leaflet: "2"` (or "1.9", the default), or the environment variable GMAP_LEAFLET=2 for every Leaflet page.
# When 2.0.0 final is published: vendor it in place of the beta (src/vendor/leaflet2), set LEAFLET2_VERSION, and flip DEFAULT to "2".

Leaflet 2.0 is an ES module: no global `L`, classes instead of factories (`new LeafletMap(...)`, `new TileLayer(...)`). A map page is one
self-contained file with no network calls for code, so the page cannot `import` from a URL. Instead the page carries one inline
`<script type="module">` in which:
  1. Leaflet's ES module text runs inside a function whose `export {...}` list is rewritten to `return {...}`: a module-scoped namespace
     `Lf` holding the classes, never a global;
  2. Leaflet.markercluster 2.0.0's ES module build (it peers on `leaflet ^1.9 || ^2.0.0-beta.1`) runs the same way, its one
     `import * as e from "leaflet"` bound to that namespace;
  3. the engine adapter (assets/web/engine-leaflet.js, shared with 1.9) sees a module-local `L` made by `compat_js()` that calls the 2.0
     classes with `new` where 1.9 had factories, so the 1.9 and 2.0 pages draw from one adapter;
  4. frame.js and page.js follow in the same module, so the engine is defined before the page controller reads it.
Module scripts run after the document is parsed, which is where the classic page script ran anyway (the end of <body>).
"""
from __future__ import annotations

import os
import re

DEFAULT = "1.9"
LEAFLET2_VERSION = "2.0.0-beta.6"
LEAFLET2_DIR = "leaflet2"
LEAFLET2_STATUS = "beta"          # becomes "final" when 2.0.0 is vendored
MARKERCLUSTER_ESM = "leaflet.markercluster.esm.js"

EXPORT_RE = re.compile(r"export\s*\{([^}]*)\}\s*;?\s*$")
IMPORT_LEAFLET_RE = re.compile(r"""import\s*\*\s*as\s+([A-Za-z_$][\w$]*)\s+from\s*["'`]leaflet["'`]\s*;?""")

# 1.9 factory -> 2.0 class. The engine adapter calls the factory names; on a 2.0 page each one is `new <class>(...)`.
FACTORIES = {
    "map": "LeafletMap", "tileLayer": "TileLayer", "marker": "Marker", "layerGroup": "LayerGroup", "geoJSON": "GeoJSON",
    "popup": "Popup", "tooltip": "Tooltip", "circleMarker": "CircleMarker", "canvas": "Canvas", "svg": "SVG", "polyline": "Polyline",
    "polygon": "Polygon", "latLng": "LatLng", "latLngBounds": "LatLngBounds", "imageOverlay": "ImageOverlay", "divIcon": "DivIcon",
}


def wanted(spec: dict | None, env: dict | None = None) -> str:
    """"2" when this page is to be built on Leaflet 2.0, else "1.9". The MapSpec wins over the environment."""
    env = os.environ if env is None else env
    asked = str(((spec or {}).get("webmap") or {}).get("leaflet") or env.get("GMAP_LEAFLET") or DEFAULT).strip()
    return "2" if asked.split(".")[0] == "2" else "1.9"


def note(choice: str) -> str | None:
    if choice != "2":
        return None
    if LEAFLET2_STATUS == "beta":
        return (f"the page runs on Leaflet {LEAFLET2_VERSION}, a beta (no final Leaflet 2.0.0 is published yet); "
                "Leaflet 1.9.4 stays the default until it is")
    return f"the page runs on Leaflet {LEAFLET2_VERSION}"


def module_body(esm: str, *, name: str, leaflet_ns: str | None = None) -> str:
    """An ES module's text as a function body returning its exports. `leaflet_ns` binds `import * as x from "leaflet"` to that name."""
    text = re.sub(r"\n?//# sourceMappingURL=\S+\s*$", "\n", esm).rstrip()
    m = EXPORT_RE.search(text)
    if not m:
        raise ValueError(f"{name}: no export list at the end of the module")
    pairs = []
    for part in m.group(1).split(","):
        part = part.strip()
        if not part:
            continue
        local, _, exported = part.partition(" as ")
        pairs.append(f"{(exported or local).strip()}:{local.strip()}")
    body = text[:m.start()] + "return {" + ",".join(pairs) + "};"
    imports = IMPORT_LEAFLET_RE.findall(body)
    if imports:
        if not leaflet_ns:
            raise ValueError(f"{name}: imports leaflet but no namespace was given")
        body = IMPORT_LEAFLET_RE.sub(lambda mm: f"const {mm.group(1)}={leaflet_ns};", body)
    if re.search(r"(^|[;\s])import[\s*{]", body) or "import.meta" in body:
        raise ValueError(f"{name}: an import other than leaflet is left in the module")
    return body


def compat_js(ns: str = "Lf", cluster_ns: str = "LfMc") -> str:
    """The module-local `L` the shared engine adapter reads: 1.9 factory names calling the 2.0 classes with `new`."""
    lines = ["const L = {"]
    for f, cls in FACTORIES.items():
        if f == "latLng":    # 2.0's LatLng constructor takes (lat, lng[, alt]) only; the 1.9 factory also took [lat, lng] and {lat, lng}
            lines.append(f"  latLng: function (a, b, c) {{ if (a instanceof {ns}.LatLng) return a; "
                         f"if (Array.isArray(a)) return new {ns}.LatLng(a[0], a[1], a[2]); "
                         f"if (a && typeof a === 'object') return new {ns}.LatLng(a.lat, 'lng' in a ? a.lng : a.lon, a.alt); "
                         f"return new {ns}.LatLng(a, b, c); }},")
        elif f == "map":     # 2.0 removed preferCanvas (it logs an error): the same choice is `renderer: new Canvas()`
            lines.append(f"  map: function (el, o) {{ o = Object.assign({{}}, o); if (o.preferCanvas) {{ if (!o.renderer) o.renderer = new {ns}.Canvas(); }} "
                         f"delete o.preferCanvas; return new {ns}.{cls}(el, o); }},")
        else:
            lines.append(f"  {f}: function () {{ return new {ns}.{cls}(...arguments); }},")
    lines += [
        f"  LatLng: {ns}.LatLng, LatLngBounds: {ns}.LatLngBounds,",
        f"  control: {{ scale: function (o) {{ return new {ns}.ScaleControl(o); }} }},",
        f"  MarkerClusterGroup: {cluster_ns} ? {cluster_ns}.MarkerClusterGroup : undefined,",
        f"  version: {ns}.version",
        "};",
        f"L.tileLayer.wms = function (url, o) {{ return new {ns}.WMSTileLayer(url, o); }};",
        "Object.freeze(L);",
    ]
    return "\n".join(lines)


def page_script(leaflet_esm: str, engine_js: str, frame_js: str, page_js: str, *, cluster_esm: str | None = None) -> str:
    """The one inline module script of a Leaflet 2.0 page."""
    # the vendor markers the page checks know (web_lint.strip_vendor) sit in JS comments around the library code: a library's own colours
    # and strings are not the page's to judge. Each marker opens and closes its HTML comment on one line, so the script ends where it should.
    parts = [f"/* <!-- gmap:vendor:begin leaflet {LEAFLET2_VERSION} (ES module, scoped to this script: no global L) --> */",
             "const Lf = (function () {\n" + module_body(leaflet_esm, name="leaflet") + "\n})();",
             "/* <!-- gmap:vendor:end --> */"]
    if cluster_esm:
        parts += ["/* <!-- gmap:vendor:begin leaflet.markercluster 2.0.0 (ES module) --> */",
                  "const LfMc = (function () {\n" + module_body(cluster_esm, name="leaflet.markercluster", leaflet_ns="Lf") + "\n})();",
                  "/* <!-- gmap:vendor:end --> */"]
    else:
        parts.append("const LfMc = null;")
    for lib in (leaflet_esm, cluster_esm or ""):
        if re.search(r"<script|</script", lib, re.I):
            raise ValueError("a library's text holds a script tag; it cannot be inlined in the page's module script")
    parts += [compat_js(), engine_js, frame_js, page_js]
    return '<script type="module" id="gm-page-js">\n' + "\n".join(parts) + "\n</script>"
