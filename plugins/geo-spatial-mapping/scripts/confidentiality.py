#!/usr/bin/env python3
"""confidentiality: what each handling class of a layer requires, in every medium (5.24.0; spec one-contract 4.4 and W6, decision D1).

A layer's `confidentiality:` is one of four classes (the MapSpec schema): `public`, `internal`, `restricted-license`, `client-confidential`.
Until 5.24.0 the test for "confidential" was written in seven places with two meanings: the data package refused anything that was not
public, while the print map, the page, the georeferenced export, the QGIS layout and the telecom lint looked for `client-confidential` only,
so a layer marked `internal` was refused by the package and then embedded in a page at full precision, offered as a download and indexed,
with no banner on either medium (audit PAR-01). This module is the one table and the one accessor every reader uses:

    map_render (the banner on a print map)        webmap, web_lint (banner, noindex, download, publish, MAP-WEB-013 and 050)
    georef (MAP-GEO-001)                          qgis_layout (the banner in the layout)
    pipelines (MAP-LIC-007, the data package)     telecom_lint (MAP-TEL-002)
    sheet and video builders                      `banner(plan)` gives them the text and the colour token to draw

    requires(cls, key)          one cell of the table
    layers(plan, key, want)     the ids of the layers whose class has `want` in column `key` (default: every layer that is not public)
    banner(plan)                None, or {"text", "token", "fill", "ink", "layers", "classes", "class"} for the map's strictest class
    banner_state(plan, els)     (banner dict or None, the layers that need one, True when the MapSpec turned a needed banner off)
    summary(plan)               the whole treatment of one map as data (the parity check and the result record read it)

The columns:

    rank             which class's banner wins when a map holds several (the strictest)
    banner           the banner's default text (elements.confidentiality_banner.text replaces it); None: no banner
    page_download    may the layer be offered by the page's "Download data"
    page_indexable   may a page that carries the layer be indexed by search engines (False: the page is marked noindex)
    page_publish     "free", or "confirm": a page is published as a shareable artifact only with webmap.confirm_publish
    search_index     may the layer's names be in the page's own Find index (they are already in the page's data, so nothing more leaves)
    popups           may the page show the layer's popups (the fields the page already carries)
    georef_export    "free", or "confirm": a GeoPDF or GeoTIFF only with export.georeference.allow_confidential and a reason (MAP-GEO-001)
    data_package     "free", or "confirm": raw coordinates in a data package only with include_confidential (MAP-LIC-007)
    qgis             "plain", or "banner": the QGIS layout kit carries the banner (the kit is a working file for the person's own QGIS)
    precision_note   True: full-precision points on an external map are MAP-TEL-002 (the telecom rule names client data only)

Built as decision D1: `internal` and `restricted-license` are treated as confidential in every medium; `client-confidential` is as it was.
The banner is one colour on every medium, the brand's danger status (audit PAR-15: the page drew it in the emphasis colour).
"""
from __future__ import annotations

PUBLIC = "public"
INTERNAL = "internal"
RESTRICTED = "restricted-license"
CLIENT = "client-confidential"

BANNER_TOKEN = "status.danger"          # the one banner colour, as a path into the brand tokens (print, page, QGIS, sheet, video)

TABLE: dict[str, dict] = {
    PUBLIC: {"rank": 0, "banner": None, "page_download": True, "page_indexable": True, "page_publish": "free", "search_index": True,
             "popups": True, "georef_export": "free", "data_package": "free", "qgis": "plain", "precision_note": False},
    INTERNAL: {"rank": 1, "banner": "INTERNAL USE ONLY", "page_download": False, "page_indexable": False, "page_publish": "confirm",
               "search_index": True, "popups": True, "georef_export": "confirm", "data_package": "confirm", "qgis": "banner",
               "precision_note": False},
    RESTRICTED: {"rank": 2, "banner": "RESTRICTED LICENSE: DO NOT REDISTRIBUTE", "page_download": False, "page_indexable": False,
                 "page_publish": "confirm", "search_index": True, "popups": True, "georef_export": "confirm", "data_package": "confirm",
                 "qgis": "banner", "precision_note": False},
    CLIENT: {"rank": 3, "banner": "CLIENT CONFIDENTIAL", "page_download": False, "page_indexable": False, "page_publish": "confirm",
             "search_index": True, "popups": True, "georef_export": "confirm", "data_package": "confirm", "qgis": "banner",
             "precision_note": True},
}
CLASSES = tuple(TABLE)
COLUMNS = tuple(TABLE[PUBLIC])


def of(layer_or_class) -> str:
    """The class of a layer (anything with `.confidentiality`), a layer's MapSpec dict, or a class name. Nothing stated is `public`; a value
    the table does not know is handled as the strictest class, so a misspelt class never opens a gate."""
    v = layer_or_class
    if isinstance(v, dict):
        v = v.get("confidentiality")
    elif not isinstance(v, str) and v is not None:
        v = getattr(v, "confidentiality", None)
    s = str(v or "").strip().lower().replace("_", "-")
    if not s:
        return PUBLIC
    return s if s in TABLE else CLIENT


def requires(layer_or_class, key: str):
    """One cell of the table: requires("internal", "page_download") is False; requires(layer, "data_package") is "confirm"."""
    if key not in COLUMNS:
        raise KeyError(f"confidentiality has no column '{key}' (the columns are {', '.join(COLUMNS)})")
    return TABLE[of(layer_or_class)][key]


def is_confidential(layer_or_class) -> bool:
    """True for every class but `public`."""
    return of(layer_or_class) != PUBLIC


def needs_confirmation(layer_or_class, key: str) -> bool:
    """True when column `key` (page_publish, georef_export, data_package) says "confirm" for the class."""
    return requires(layer_or_class, key) == "confirm"


_RESTRICTIVE = {"banner": lambda v: v is not None, "page_download": lambda v: v is False, "page_indexable": lambda v: v is False,
                "search_index": lambda v: v is False, "popups": lambda v: v is False, "precision_note": lambda v: v is True,
                "page_publish": lambda v: v == "confirm", "georef_export": lambda v: v == "confirm", "data_package": lambda v: v == "confirm",
                "qgis": lambda v: v == "banner"}


def layers(plan_or_layers, key: str | None = None) -> list[str]:
    """The ids of the layers a column restricts, in the plan's order: layers(plan) is every layer that is not public; layers(plan,
    "banner") the ones that need the banner; layers(plan, "page_download") the ones the page may not offer as a download."""
    ls = getattr(plan_or_layers, "layers", plan_or_layers) or []
    if key is None:
        return [l.id for l in ls if is_confidential(l)]
    test = _RESTRICTIVE[key]
    return [l.id for l in ls if test(requires(l, key))]


def strictest(plan_or_layers) -> str:
    """The strictest class among the layers (`public` for a map with no confidential layer)."""
    ls = getattr(plan_or_layers, "layers", plan_or_layers) or []
    return max((of(l) for l in ls), key=lambda c: TABLE[c]["rank"], default=PUBLIC)


def token_color(tokens: dict, path: str = BANNER_TOKEN) -> str:
    """A brand token by its dotted path ("status.danger")."""
    v = tokens
    for k in path.split("."):
        v = v[k]
    return str(v)


def banner(plan_or_layers, els: dict | None = None, tokens: dict | None = None) -> dict | None:
    """The confidentiality banner of a map: None when no layer needs one, else its text (the MapSpec's own
    elements.confidentiality_banner.text, or the strictest class's default), the colour token, and, when `tokens` (or the plan's) are at
    hand, the fill and the ink that reads on it. The same on print, page, QGIS layout, sheet and video."""
    ids = layers(plan_or_layers, "banner")
    if not ids:
        return None
    ls = getattr(plan_or_layers, "layers", plan_or_layers) or []
    cls = strictest([l for l in ls if l.id in ids])
    if els is None:
        els = (getattr(plan_or_layers, "spec", None) or {}).get("elements") or {}
    own = (els.get("confidentiality_banner") or {}).get("text") if isinstance(els.get("confidentiality_banner"), dict) else None
    out = {"text": str(own or TABLE[cls]["banner"]), "token": BANNER_TOKEN, "class": cls, "layers": ids,
           "classes": sorted({of(l) for l in ls if l.id in ids}, key=lambda c: TABLE[c]["rank"])}
    t = tokens if tokens is not None else getattr(plan_or_layers, "tokens", None)
    if t:
        import colorlib
        out["fill"] = token_color(t)
        out["ink"] = colorlib.text_on(out["fill"], t["label"], t["background"])
    return out


def banner_state(plan, els: dict | None = None, tokens: dict | None = None) -> tuple[dict | None, list[str], bool]:
    """How a builder draws the banner: (the banner to draw or None, the ids of the layers that need one, True when the MapSpec turned a
    needed banner off, which is MAP-LIC-007). `elements.confidentiality_banner.on` is auto (drawn when a layer needs it), true (always,
    with the MapSpec's text or the client default) or false."""
    if els is None:
        els = (getattr(plan, "spec", None) or {}).get("elements") or {}
    el = els.get("confidentiality_banner") if isinstance(els.get("confidentiality_banner"), dict) else {}
    on = el.get("on", "auto")
    need = layers(plan, "banner")
    b = banner(plan, els, tokens)
    if on == "auto":
        return b, need, False
    if not on:
        return None, need, bool(need)
    if b is None:                                   # asked for on a map with no confidential layer: the MapSpec's text, or the client default
        b = {"text": str(el.get("text") or TABLE[CLIENT]["banner"]), "token": BANNER_TOKEN, "class": PUBLIC, "layers": [], "classes": []}
        t = tokens if tokens is not None else getattr(plan, "tokens", None)
        if t:
            import colorlib
            b["fill"] = token_color(t)
            b["ink"] = colorlib.text_on(b["fill"], t["label"], t["background"])
    return b, need, False


def off_message(plan, ids: list[str]) -> str:
    """MAP-LIC-007's sentence for a banner the MapSpec turned off, naming each layer's class."""
    by = {l.id: of(l) for l in getattr(plan, "layers", []) or []}
    classes = sorted({by.get(i, CLIENT) for i in ids}, key=lambda c: TABLE[c]["rank"])
    return f"layer(s) {', '.join(ids)} are {' and '.join(classes)} but the confidentiality banner is off"


def precision_text(layer) -> str:
    """What was done about a layer's positions, in words a finding can end with: "at full precision", or "reduced to 500 m (precision)"
    from the `privacy:` record the plan wrote when it applied the reduction."""
    p = getattr(layer, "privacy", None) or {}
    if not p:
        return "at full precision"
    m = p.get("meters")
    how = str(p.get("method") or "precision")
    try:
        return f"reduced to {float(m):g} m ({how})"
    except (TypeError, ValueError):
        return f"reduced ({how})"


def summary(plan) -> dict:
    """The confidentiality treatment of one map as data: its strictest class, each confidential layer with its class and what was done
    about precision, the banner, and what the table says for the whole map (a gate is as strict as its strictest layer)."""
    ls = [l for l in getattr(plan, "layers", []) or [] if is_confidential(l)]
    cls = strictest(ls)
    b = banner(plan)
    return {"class": cls, "layers": [{"id": l.id, "class": of(l), "precision": precision_text(l)} for l in ls],
            "banner": ({"text": b["text"], "token": b["token"]} if b else None),
            "page_download": all(requires(l, "page_download") for l in ls), "page_indexable": all(requires(l, "page_indexable") for l in ls),
            "page_publish": "confirm" if any(needs_confirmation(l, "page_publish") for l in ls) else "free",
            "georef_export": "confirm" if any(needs_confirmation(l, "georef_export") for l in ls) else "free",
            "data_package": "confirm" if any(needs_confirmation(l, "data_package") for l in ls) else "free"}
