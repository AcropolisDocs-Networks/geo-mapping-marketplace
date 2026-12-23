#!/usr/bin/env python3
"""credits: one consolidated "Sources:" line for the map footer (0.19.0).

    elements:
      source_note:
        style: consolidated     # one line, each organization once (default on slide and social templates)
        style: detailed         # the per-kind lines of 0.18 (default on print templates): Source / attribution / Basemap / relief / Context
        label: Sources          # the consolidated line's lead word

How the line is built (spec 3.2):
  1. A credit item is taken from every drawn data layer, every basemap piece (ground, tiles), the relief, and every context layer (a context
     layer is credited like a data layer: its source or its library publisher, not only its attribution).
  2. Each item is filed under an organization: a layer's provenance.publisher ({name, product} or a name), else its library entry's
     source.publisher, matched against library/publishers.yaml (entry id globs, then substrings of the publisher name or the source text). An
     item no publisher matches stands under its own name.
  3. Organizations keep first-seen order (data, basemap, relief, context); the products used from each go in one parenthetical, once each.
     Vintages and release ids stay in the provenance JSON unless the layer sets provenance.show_vintage: true.
  4. Wording a licence requires (a layer's attribution under a licence that is not public domain or CC0, a library entry's attribution_text
     under such a licence) is printed as written: it replaces the organization's name, and any parenthetical follows it unchanged.
  5. provenance.derived_from: <publisher key> files a layer under the organization whose data it was made from, its own service in the
     parenthetical: "© OpenStreetMap contributors (walk times by Valhalla, FOSSGIS)".
  6. Public-domain courtesy text ("3DEP data courtesy of ...") is not required wording: the organization and product are printed instead.
  7. After the line is built, every credit `provenance.required_credit_lines` lists must appear in it; one that does not is appended and
     MAP-LIC-014 (WARN) says so. The per-layer record (sources, vintages, licences, hashes) is unchanged in the provenance JSON.

One rule for a context layer, in every medium (5.24.0; spec one-contract W6, audit PAR-09). Rule 1 above was the consolidated line's alone:
the detailed lines of a letter map (`provenance.source_lines`) credited a context layer only when it carried an attribution and dropped its
source, so one MapSpec credited "Synthetic example grid (context only)" on a slide, a sheet and a page and not on the letter map, and the
page said the printed map credited it. `context_sources(plan)` is the rule, written once; `detailed(plan)` is the detailed writer every
medium calls (the letter footer, the page's Notes, the QGIS layout), and `consolidated(plan)` the one-line writer; both credit the same
context layers.
"""
from __future__ import annotations

import fnmatch
import re
from dataclasses import dataclass, field

import licences  # noqa: E402  5.24.0 (spec one-contract W7; audit R-05, PAR-10): the one set, asked the same way at every site

NO_CREDIT_NEEDED = licences.NO_CREDIT_NEEDED
_SCALE = re.compile(r",?\s*\b1?\d{1,3}\s?m\b.*$|,?\s*\b1:[\d,]+.*$", re.I)       # "Roads, 10m" and "1:500,000" are not products


@dataclass
class Item:
    org: str
    products: list = field(default_factory=list)
    required: str | None = None
    via: str | None = None                      # "walk times by Valhalla, FOSSGIS" for a derived layer
    pub: dict | None = None
    kind: str = "data"


_PUBS: list | None = None


def publishers() -> list[dict]:
    global _PUBS
    if _PUBS is None:
        import gmap_common as gc
        p = gc.plugin_root() / "library" / "publishers.yaml"
        _PUBS = list((gc.load_yaml(p) or {}).get("publishers") or []) if p.is_file() else []
    return _PUBS


def match_publisher(text: str, entry_id: str | None = None) -> dict | None:
    t = (text or "").lower()
    for pub in publishers():
        if entry_id and any(fnmatch.fnmatch(entry_id, g) for g in pub.get("ids") or []):
            return pub
    for pub in publishers():
        if any(m.lower() in t for m in pub.get("match") or []):
            return pub
    return None


def match_publishers(text: str) -> list[dict]:
    """5.25.11 (run 17, issue q): every known publisher a source sentence names, in the order the sentence names them (a step that joined ERA5
    and NOAA stations named both, and the page's corner kept the first alone)."""
    t = (text or "").lower()
    hits = []
    for pub in publishers():
        pos = [t.find(m.lower()) for m in pub.get("match") or [] if m and m.lower() in t]
        if pos:
            hits.append((min(pos), pub))
    hits.sort(key=lambda x: x[0])
    out = []
    for _p, pub in hits:
        if pub not in out:
            out.append(pub)
    return out


def by_key(key: str) -> dict | None:
    return next((p for p in publishers() if p.get("key") == key or p.get("name") == key), None)


def product_of(pub: dict | None, *texts) -> str | None:
    if not pub or pub.get("products") == "none":
        return None
    blob = " ".join(str(x) for x in texts if x)
    for rule in pub.get("products") or []:
        m = str(rule.get("match", ""))
        if m and re.search(r"(?<![A-Za-z0-9])" + re.escape(m) + r"(?![A-Za-z0-9])", blob, re.IGNORECASE):     # 1.2.0: whole words
            return rule.get("product")
    return None


def _clean_product(p) -> str | None:
    if not p:
        return None
    s = _SCALE.sub("", str(p)).strip(" ,;.")
    return s or None


# 5.11.0 (J11): the short forms an entry carries (`source.short`, `license.attribution_short`), used only when the full line will
# not fit the footer at its smallest text size. A short required wording is the entry author's statement that the terms allow it.
_SHORT = {"on": False}


def _short_name(src: dict, name):
    return (src.get("short") if _SHORT["on"] and src.get("short") else name)


def _short_req(lic: dict, req):
    return (str(lic["attribution_short"]).strip().rstrip(".") if _SHORT["on"] and req and lic.get("attribution_short") else req)


def _required(lic: str, text) -> str | None:
    if not text or str(lic or "").strip().lower() in NO_CREDIT_NEEDED:
        return None
    # 5.21.3 (run day 7, item 20): GPW's wording begins "Source: CIESIN ...", printed as "Sources: Source: CIESIN ..."; the line has its label
    return re.sub(r"^\s*sources?\s*:\s*", "", str(text).strip(), flags=re.I).rstrip(".")


def layer_item(l, kind: str) -> Item | None:
    import provenance as pv
    p = l.provenance or {}
    entry = l.entry or {}
    esrc = entry.get("source") or {}
    pub_decl = p.get("publisher")
    if isinstance(pub_decl, str):
        pub_decl = {"name": pub_decl}
    source = pv.withheld(p.get("source")) if p.get("source") else None
    name = (pub_decl or {}).get("name") or _short_name(esrc, esrc.get("publisher")) or source
    if not name:
        return None
    pub = match_publisher(str(name), entry.get("id")) or match_publisher(str(source or ""), entry.get("id"))
    prod = (pub_decl or {}).get("product") or product_of(pub, source, esrc.get("product"), (pub_decl or {}).get("name"))
    if prod is None and pub is None:
        prod = _clean_product(esrc.get("product"))
    if prod and p.get("show_vintage") and p.get("vintage"):
        prod = f"{prod} {p['vintage']}"
    lic = p.get("license") or (entry.get("license") or {}).get("class")
    elic = entry.get("license") or {}
    own = _required(lic, p.get("attribution"))
    if own and elic.get("attribution_text") and _norm_credit(own) == _norm_credit(elic["attribution_text"]):
        own = _short_req(elic, own)                 # the entry's own wording, carried into the layer by the fetch: its short form applies
    req = own or _short_req(elic, _required(elic.get("class"), elic.get("attribution_text")))
    if pub is None and prod and req:
        # 5.25.16 (run 23, item 68): "Public transport data: Entur, Norwegian Licence ..., Entur JourneyPlanner v3 and national GTFS": a product
        # that opens with the party the licence's own words already name says it twice
        lead = str(prod).split()[0]
        if len(lead) >= 4 and re.search(r"(?<!\w)" + re.escape(lead) + r"(?!\w)", req) and lead.lower() == str(name).split()[0].lower():
            prod = None
    it = Item(org=pub["name"] if pub else str(name), products=[prod] if prod else [], required=req, pub=pub, kind=kind)
    # 5.22.0 (run day 3, items 7, 8): a source that names OpenStreetMap only after its own words ("Walk times: Valhalla (FOSSGIS) on
    # OpenStreetMap", "Wikidata venues geocoded by Nominatim (© OpenStreetMap contributors) and Geoapify") was folded into the ground's OSM
    # credit and its own makers were lost from the footer. Those words now ride along as the layer's own part of the credit, as a declared
    # provenance.derived_from does: "© OpenStreetMap contributors (walk times by Valhalla (FOSSGIS))".
    if pub and not pub_decl and not p.get("derived_from") and not esrc.get("publisher") and source:
        own_words = _own_words(str(source), pub)
        if own_words:
            it.via, it.products = own_words, []
    if p.get("derived_from"):                       # made from another organization's data: filed under that organization (spec 3.2.6)
        base = by_key(str(p["derived_from"]))
        if base:
            what = (pub_decl or {}).get("product") or p.get("derived_what") or "derived"
            it.via = f"{what} by {(pub_decl or {}).get('name') or it.org}"
            it.org, it.pub, it.products = base["name"], base, []
            if it.required and base["name"].lower().strip("© ") in it.required.lower():
                pass
    return it


_DERIVED = re.compile(r"^Derived \([^)]*\) from (.+)$")


def derived_items(l, kind: str) -> list:
    """5.25.7 (run 16, item 48.17): a layer an op made from several sources ("Derived (difference) from drive times by Geoapify on
    OpenStreetMap and Ordnance Survey: OS Open Built Up Areas") was one credit filed under the first publisher its words named: Geoapify,
    openrouteservice and Ordnance Survey dropped out of the footer. Each first-hand source is credited as its own layer would be, the layer's
    attribution parts going to the source they name (the rest to the first)."""
    import types
    p = l.provenance or {}
    m = _DERIVED.match(str(p.get("source") or ""))
    parts = [x.strip() for x in re.split(r" and (?=[A-Z0-9©]|drive |walk |bike |transit )", m.group(1))] if m else []
    parts = [x for x in parts if x]
    if not m and ";" in str(p.get("source") or "") and not p.get("publisher"):
        # 5.25.15 (run 22, item 65): a step's layer named its sources in one sentence ("FCC Auction 105 results by license; U.S. Census Bureau
        # counties; Natural Earth") and the footer kept the Census alone; each part is a credit when at least two name a known publisher
        told = [x.strip() for x in str(p["source"]).split(";") if x.strip()]
        if len({id(q) for q in (match_publisher(x) for x in told) if q}) >= 2:
            parts = told
    if len(parts) < 2 or (l.entry or {}).get("id"):
        it = layer_item(l, kind)
        return [it] if it else []
    atts = [a.strip() for a in re.split(r";\s*", str(p.get("attribution") or "")) if a.strip()]
    owner: dict[int, list[str]] = {}
    for a in atts:
        pa = match_publisher(a)
        hit = next((i for i, x in enumerate(parts) if (pa and match_publisher(x) is pa) or _same_party(a, x) or _norm_credit(a) in _norm_credit(x)), None)
        if hit is None:                                  # "Contains OS data ..." goes to "Ordnance Survey: OS Open Built Up Areas": the words they share
            stop = {"the", "and", "data", "of", "on", "by", "contains", "copyright", "database", "right", "open", "licence", "license"}
            aw = {w for w in re.findall(r"[A-Za-z]{2,}", a) if w.lower() not in stop}
            score = [len(aw & {w for w in re.findall(r"[A-Za-z]{2,}", x) if w.lower() not in stop}) for x in parts]
            hit = max(range(len(parts)), key=lambda i: score[i]) if max(score) > 0 else 0
        owner.setdefault(hit, []).append(a)
    out = []
    for i, x in enumerate(parts):
        sub = {k: v for k, v in p.items() if k not in ("source", "attribution", "derived_from", "publisher")}
        mm = re.match(r"^(.+?)\s*\((.+)\)$", x)              # "© OpenStreetMap contributors (drive times by Geoapify)": the maker rides along
        pub_ = match_publisher(mm.group(1)) if mm else None
        sub["source"] = f"{mm.group(2)} on {mm.group(1)}" if (mm and pub_ and re.search(r"\bby\b", mm.group(2))) else x
        if owner.get(i):
            sub["attribution"] = "; ".join(owner[i])
        ln = types.SimpleNamespace(id=getattr(l, "id", ""), role=getattr(l, "role", "data"), provenance=sub, entry={})
        it = layer_item(ln, kind)
        if it:
            out.append(it)
    return out


def layer_credit(l) -> str | None:
    """5.25.7 (run 16, item 48.17): one layer's own credit, as the footer gives it (each first-hand source, its makers in brackets), for a
    web page's attribution: the page credited a derived layer by its inputs' wording alone and Geoapify dropped out. None when none."""
    try:
        its = derived_items(l, "data")
    except Exception:  # noqa: BLE001 - the caller falls back to the layer's own wording
        return None
    groups: dict = {}
    for it in its:                                       # one organization once, its makers together
        g = groups.setdefault(it.org.lower(), {"it": it, "products": [], "required": [], "vias": []})
        g["products"] += [x for x in it.products if x not in g["products"]]
        if it.required and it.required not in g["required"]:
            g["required"].append(it.required)
        if it.via and it.via not in g["vias"]:
            g["vias"].append(it.via)
    parts = []
    for g in groups.values():
        x = _display(g["it"].org, g["it"].pub, g["products"], g["required"], g["vias"])
        if x and x not in parts:
            parts.append(x)
    return "; ".join(parts) or None


_JOINS = r"(?:on|from|via|with|using|by|and|over|of|after)"


def _own_words(source: str, pub: dict) -> str | None:
    """5.22.0: the words a layer's source says of itself before it names `pub` ("Walk times: Valhalla (FOSSGIS)" in "... on
    OpenStreetMap"), with the publisher's mention taken out and what follows kept ("... Nominatim and Geoapify"); None when the source
    starts with the publisher, or the words before it are only joining words."""
    low = source.lower()
    hits = [(low.find(m.lower()), m) for m in pub.get("match") or [] if m and low.find(m.lower()) >= 0]
    if not hits:
        return None
    i, term = min(hits)
    head = re.sub(r"[\s(,;:©\-]*(?:\b" + _JOINS + r"\b[\s(,;:©\-]*)*$", "", source[:i], flags=re.I).strip()
    if len(re.findall(r"[A-Za-z]{2,}", head)) < 2:      # "© OpenStreetMap", "OSM data": the publisher's own credit, not another maker's
        return None
    if not re.search(r"\s[A-Z][A-Za-z]", head):           # "Points of interest from OpenStreetMap" names no maker of its own
        return None
    # the mention itself: "(© OpenStreetMap contributors)" or "on OpenStreetMap" (a bracketed credit is taken out whole)
    j = i + len(term)
    tail = source[j:]
    opened = source[:i].rstrip(" ©").endswith("(")
    if opened and ")" in tail:
        tail = tail[tail.index(")") + 1:]
    else:
        tail = re.sub(r"^\s*contributors\b", "", tail, flags=re.I)
    tail = re.sub(r"^[\s),;.]*", " ", tail).rstrip(" .;,")
    words = (head + tail).strip()
    words = re.sub(r"\s{2,}", " ", words).strip(" ,;")
    m = re.match(r"^([^:]{2,40}):\s*(.+)$", words)        # "Walk times: Valhalla (FOSSGIS)" -> "walk times by Valhalla (FOSSGIS)"
    if m:
        words = f"{m.group(1).strip().lower()} by {m.group(2).strip()}"
    return words or None


def basemap_item(b: dict) -> Item | None:
    e = b.get("entry") or {}
    src = e.get("source") or {}
    lic = e.get("license") or {}
    name = _short_name(src, src.get("publisher")) or lic.get("attribution_text") or (b.get("record") or {}).get("source_name")
    if not name:
        return None
    pub = match_publisher(str(name), e.get("id")) or match_publisher(str(lic.get("attribution_text") or ""), e.get("id"))
    prod = product_of(pub, src.get("product"), lic.get("attribution_text"), name)
    if prod is None and pub is None:
        prod = _clean_product(src.get("product"))
    return Item(org=pub["name"] if pub else str(name).rstrip("."), products=[prod] if prod else [], pub=pub,
                required=_short_req(lic, _required(lic.get("class"), lic.get("attribution_text"))), kind="relief" if b.get("kind") == "hillshade" else "basemap")


def table_items(layers) -> list:
    """5.25.12 (run 19, 56-20): a table joined to a layer (an ACS table on the tracts) is a source of the numbers drawn; the consolidated line
    (a slide, a video's footer) credited the boundary only, so the Census API notice the table's terms ask for went missing."""
    import types
    out = []
    for l in layers:
        for t in ((getattr(l, "provenance", None) or {}).get("tables") or []):
            if not isinstance(t, dict) or not (t.get("source") or t.get("attribution")):
                continue
            entry = {}
            if t.get("library_entry"):
                try:
                    import map_plan as mp
                    entry = mp.library_entry(str(t["library_entry"])) or {}
                except Exception:  # noqa: BLE001 - the table's own record names it
                    entry = {}
            ln = types.SimpleNamespace(id=f"{getattr(l, 'id', 'layer')}:table", role="data", provenance=dict(t), entry=entry)
            it = layer_item(ln, "data")
            if it:
                out.append(it)
    return out


def items(plan) -> list[Item]:
    import provenance as pv
    # 1.2.0: a draw: false helper is a source of the map's numbers, so it is credited too (the skill says so)
    layers = [l for l in pv.all_layers(plan) if pv.credited(l)]      # 2.1.0: provenance.credit: false is the map maker's own annotation
    out = [it for l in layers if l.role != "context" for it in derived_items(l, "data")]
    out += table_items(layers)
    out += [basemap_item(b) for b in plan.basemap if b.get("kind") != "hillshade"]
    out += [basemap_item(b) for b in getattr(plan, "detail_basemap", None) or []]       # 5.5.0: the detail inset's own ground
    out += [basemap_item(b) for b in plan.basemap if b.get("kind") == "hillshade"]
    # 2.5.0 (T-03, T-05): a relief mosaicked from several DEMs credits every source the window used
    out += [basemap_item({"entry": e, "kind": "hillshade"}) for b in plan.basemap if b.get("kind") == "hillshade" for e in b.get("extra_entries") or []]
    out += [it for l in layers if l.role == "context" for it in derived_items(l, "context")]
    out += [basemap_item({"entry": e, "kind": "names"}) for e in getattr(plan, "_name_entries", None) or []]     # 3.1.0: GeoNames towns a message named
    # 5.21.7 (run day 8): names another render of the same map drew (a camera tour's stops) are credited on the one footer the tour shows
    seen_ids = {str(e.get("id")) for e in getattr(plan, "_name_entries", None) or [] if isinstance(e, dict)}
    also = (((plan.spec or {}).get("elements") or {}).get("source_note") or {}).get("also_entries") or []
    if also:
        import map_plan as mp
        for eid in also:
            if str(eid) in seen_ids:
                continue
            try:
                out.append(basemap_item({"entry": mp.library_entry(str(eid)), "kind": "names"}))
            except Exception:  # noqa: BLE001
                pass
    # 5.22.0 (run day 4, items 10 to 12): the data layers another render of the same map drew and credited (a camera tour's stops), when the
    # render whose footer the tour shows did not: the footer kept only the ground's credit and left out the data's own source
    have = {str(getattr(l, "id", "")) for l in layers}
    for rec in (((plan.spec or {}).get("elements") or {}).get("source_note") or {}).get("also_layers") or []:
        if isinstance(rec, dict) and rec.get("ground"):      # 5.25.16: a piece of the ground another stop drew (its closer coast)
            try:
                import map_plan as mp
                out.append(basemap_item({"entry": mp.library_entry(str(rec["ground"])), "kind": str(rec.get("kind") or "land")}))
            except Exception:  # noqa: BLE001 - the terms register says what the footer does not show
                pass
            continue
        if not isinstance(rec, dict) or str(rec.get("id")) in have or not isinstance(rec.get("provenance"), dict):
            continue
        entry = {}
        if rec.get("entry"):
            try:
                import map_plan as mp
                entry = mp.library_entry(str(rec["entry"])) or {}
            except Exception:  # noqa: BLE001 - the layer's own record is enough to name it
                entry = {}
        import types
        ln = types.SimpleNamespace(id=str(rec.get("id")), role=str(rec.get("role") or "data"), provenance=dict(rec["provenance"]), entry=entry)
        out.append(layer_item(ln, "context" if ln.role == "context" else "data"))
    return [i for i in out if i]


def context_sources(plan) -> list[str]:
    """The context layers credited by their source: every credited context layer whose provenance gives no attribution of its own (one
    that does is credited by that wording, on the Context or Basemap line), named as the consolidated line names it (its publisher, or
    its source with its vintage), each once, in layer order. The one statement of rule 1 for the detailed lines."""
    import provenance as pv
    out: list[str] = []
    for l in pv.all_layers(plan):
        if l.role != "context" or not pv.credited(l):
            continue
        p = l.provenance or {}
        if p.get("attribution"):
            continue
        src = pv.withheld(p.get("source")) if p.get("source") else None
        name = pv.source_item(src, p.get("vintage")) if src else None
        if not name:
            it = layer_item(l, "context")
            name = it.org if it else None
        if name and str(name).rstrip(".") not in out:
            out.append(str(name).rstrip("."))
    return out


def detailed(plan) -> list[str]:
    """The detailed source lines, with the note that American Community Survey figures are estimates. 5.25.15 (run 22, item 66): the video and
    the page said it; the letter print's own lines, which never carried the consolidated line's method notes, did not."""
    import provenance as pv
    lines = _detailed(plan)
    n = pv.acs_estimate_note(plan)
    return lines + [n] if n and not any(n.rstrip(".") in ln for ln in lines) else lines


def _detailed(plan) -> list[str]:
    """The detailed source lines (Source / attribution / Basemap / relief / Context, then notices), with every context layer credited as
    the consolidated line credits it: a context layer's source joins the Context line unless a line already says it. 5.24.0 (audit
    PAR-09): the writer the letter footer, the page's Notes and the QGIS layout call, in place of provenance.source_lines."""
    import provenance as pv
    lines = list(pv.source_lines(plan))
    # 5.25.14 (run 21, item 63): the gazetteer that named the message's towns (Burnaby and Richmond from GeoNames, CC BY 4.0) was credited
    # on the consolidated line only; the letter footer's detailed lines left it out. Its licence wording joins the Context line
    names_ = []
    for e in getattr(plan, "_name_entries", None) or []:
        lic = (e.get("license") or {}) if isinstance(e, dict) else {}
        w_ = str(lic.get("attribution_text") or "").strip().rstrip(".")
        if w_ and w_ not in names_:
            names_.append(w_)
    more = [n for n in context_sources(plan) + names_
            if not any(_norm_credit(n) in _norm_credit(x) for x in lines) and not pv.restates(n, lines)]
    if not more:
        return lines
    for i, ln in enumerate(lines):
        if ln.startswith("Context: "):
            lines[i] = ln.rstrip(".") + "; " + "; ".join(more) + "."
            return lines
    tail = {x for x in pv.api_notice_lines(plan) + pv.as_of_notes(plan)}
    at = next((i for i, ln in enumerate(lines) if ln in tail), len(lines))       # the Context line sits before the notices, as written there
    lines.insert(at, "Context: " + "; ".join(more) + ".")
    return lines


_FILE_NAME = re.compile(r"\.(pmtiles|mbtiles|gpkg|geojson|parquet|shp|zip|tif|tiff|csv|json|fgb)\b", re.I)


def _norm_credit(x: str) -> str:
    return re.sub(r"\s+", " ", str(x).lower()).strip(" .;")


def _same_party(a: str, b: str) -> bool:
    n = lambda x: re.sub(r"[^a-z0-9]+", " ", str(x).lower().replace("©", "")).strip()
    return bool(n(a)) and (n(a) == n(b) or n(a) in n(b) or n(b) in n(a))


def _acronym_of(word: str, text: str) -> bool:
    """5.21.3: whether `word` is the initials of consecutive words of `text` ("hrsl" in "high resolution settlement layer")."""
    ws = re.findall(r"[a-z0-9]+", text)
    n = len(word)
    return any("".join(w[0] for w in ws[i:i + n]) == word for i in range(len(ws) - n + 1))


def _display(org: str, pub: dict | None, products: list, required: list, vias: list) -> str:
    # 3.4.0: "derived by © OpenStreetMap contributors" under © OpenStreetMap contributors says the source twice: a via whose maker
    # is the credited organization itself is dropped
    vias = [v for v in vias if not any(_same_party(v.split(" by ", 1)[-1], x) for x in [org, *required])]
    # 5.24.2 (run 11, item 31.18): an empty or bare-punctuation wording printed "Protomaps; (PMTiles archive)" on the tour's footer
    required = [r for r in (str(x).strip().strip(";,").strip() for x in required or []) if r]
    head = "; ".join(dict.fromkeys(required)) if required else org
    inner, seen = [], set()
    for x in products + vias:
        k = _norm_credit(x)
        # 5.5.0: a product said once per organization, and not again when the head already names it ("GEBCO 2026 Grid (GEBCO 2026 Grid)")
        said = re.search(r"(?<![a-z0-9])" + re.escape(k) + r"(?![a-z0-9])", _norm_credit(head)) is not None
        # 5.21.3 (run day 7, items 19, 20): a product whose every word the required wording already holds is said, whatever its brackets:
        # "... High Resolution Settlement Layer, ... CC BY 4.0 (High Resolution Settlement Layer (HRSL))" and "... WorldCover 10 m 2021 v200
        # (2021 (v200))" printed the product twice and pushed a slide's footer over its height (MAP-SPEC-005)
        if not said and required:
            words = set(re.findall(r"[a-z0-9]+", k)) - {"the", "of", "and"}
            hw = set(re.findall(r"[a-z0-9]+", _norm_credit(head)))
            acr = {w for w in words if w not in hw and len(w) >= 3 and _acronym_of(w, _norm_credit(head))}
            said = bool(words) and (words - acr) <= hw
        if k and k not in seen and not (said and (required or k == _norm_credit(org))):
            seen.add(k)
            inner.append(x)
    if not inner:
        return head
    if _SHORT.get("bare"):                       # 5.21.5 (run day 3 TODO, item 8): the barest line, each organization's name alone
        # 5.25.14 (run 21, item 63): a required wording is kept word for word, but the products after it are not required: TransLink's
        # notice "(Open API (GTFS static and real-time))" and GeoNames' "(GeoNames dump, cities1000)" pushed a tour's footer to 13 mm of 10
        return head
    if head.endswith(")"):           # 4.1.0: required wording stays word for word (MAP-LIC-017); "Census (ACS) (Boundary Files)" is not read twice
        return f"{head}, {', '.join(inner)}"
    if pub and pub.get("inline") and len(inner) == 1 and not required:
        return f"{head} {inner[0]}"
    return f"{head} ({', '.join(inner)})"


def _words(x: str) -> str:
    return " " + " ".join(re.findall(r"[a-z0-9]+", str(x).lower())) + " "


def consolidated(plan, label: str = "Sources", short: bool = False, bare: bool = False) -> tuple[str, dict]:
    """(the one footer line, a report): each organization once, its products together, required wording as written (spec 3.2, 3.3).
    5.11.0 (J11): `short` uses the entries' short forms, for a footer the full line will not fit. 5.21.5: `bare` (with short) also leaves out
    the products of an organization whose terms ask for no wording of their own, the last step before a footer is blocked."""
    _SHORT["on"] = bool(short or bare)
    _SHORT["bare"] = bool(bare)
    try:
        return _consolidated(plan, label)
    finally:
        _SHORT["on"] = False
        _SHORT["bare"] = False


def short_forms(plan) -> dict:
    """5.18.0: {a full required citation, normalised: its entry's license.attribution_short}, for the short footer line."""
    import provenance as pv
    ents = [l.entry or {} for l in pv.all_layers(plan)] + [b.get("entry") or {} for b in list(plan.basemap) + list(getattr(plan, "detail_basemap", None) or [])]
    out = {}
    for e in ents:
        lic = e.get("license") or {}
        if lic.get("attribution_text") and lic.get("attribution_short"):
            full = re.sub(r"\s+", " ", str(lic["attribution_text"]).strip().rstrip(".").lower())
            out[full] = str(lic["attribution_short"]).strip()
    return out


def has_short_forms(plan) -> bool:
    import provenance as pv
    ents = [l.entry or {} for l in pv.all_layers(plan)] + [b.get("entry") or {} for b in list(plan.basemap) + list(getattr(plan, "detail_basemap", None) or [])]
    return any((e.get("source") or {}).get("short") or (e.get("license") or {}).get("attribution_short") for e in ents)


def _consolidated(plan, label: str) -> tuple[str, dict]:
    import provenance as pv
    groups: dict[str, dict] = {}
    for it in items(plan):
        # 3.7.0 (B16): two layers whose required wording is the same ("NYC Open Data") are one credit, and a layer whose wording
        # replaces its own name keeps that name as a product: "NYC Open Data (Restaurant Inspections, Parks Properties)", where the second
        # layer used to drop out of the line
        replaced = bool(it.required) and not _same_party(it.org, it.required)
        key = (it.required if replaced else it.org).lower()
        lab = it.required if replaced else it.org
        if key not in groups:
            # 4.1.0: a credit whose wording names an organization already on the line joins it ("© OpenStreetMap
            # contributors (ODbL), Protomaps" for the ground and "© OpenStreetMap contributors" for three data layers were three credits)
            for k, g0 in groups.items():
                if any(_same_party(x, lab) for x in g0["labels"]):
                    key = k
                    break
        g = groups.setdefault(key, {"org": it.org, "pub": it.pub, "products": [], "required": [], "vias": [], "kinds": [], "labels": []})
        if lab not in g["labels"]:
            g["labels"].append(lab)
        # a layer whose wording replaces its own name keeps that name as a product, unless the name is another known publisher's (the
        # a test map cells, credited to the Census, printed "(© OpenStreetMap contributors)" inside the Census credit)
        own = ([it.org] if replaced and not it.products and it.pub is None else []) + list(it.products)
        own = [x for x in own if not _FILE_NAME.search(str(x))]          # a file name ("phoenix-metro-z13.pmtiles") is not a product
        g["products"] += [p for p in own if p not in g["products"]]
        if it.required and it.required not in g["required"]:
            g["required"].append(it.required)
        if it.via and it.via not in g["vias"]:
            g["vias"].append(it.via)
        g["kinds"].append(it.kind)
    for g in groups.values():                        # the shorter of two wordings one contains is said once, in the longer
        g["required"] = [r for r in g["required"] if not any(r != q and _norm_credit(r) in _norm_credit(q) for q in g["required"])]
    parts = [_display(g["org"], g["pub"], g["products"], g["required"], g["vias"]) for g in groups.values()]
    kept: list[str] = []
    for i, p in enumerate(parts):                    # a credit that another (required) credit already contains word for word is printed once
        # 5.15.0 (R3): and one that adds no word to another, in any order (provenance.restates), the earlier of two that say the same kept
        said_again = any(p != q and (p.lower() in q.lower() or (pv.restates(p, [q]) and (not pv.restates(q, [p]) or j < i)))
                         for j, q in enumerate(parts))
        if not said_again and p not in kept:
            kept.append(p)
    appended = []
    norm = lambda s: re.sub(r"\s+", " ", s.strip().rstrip(".").lower())
    shorts = short_forms(plan) if _SHORT["on"] else {}
    reqs = []
    for req in pv.required_credit_lines(plan):
        # 5.25.7 (run 16, item 48.17): a derived layer's wording joins its sources' ("© OpenStreetMap contributors; Contains OS data ...");
        # each is checked on its own, or the line said both again at its end
        reqs += [x for x in re.split(r";\s+", str(req)) if x.strip()] if ";" in str(req) else [req]
    for req in dict.fromkeys(reqs):
        # 5.18.0: in the short line a required citation is met by its entry's short form (the full GHSL citation was appended after it)
        req = shorts.get(norm(req), req)
        if norm(req).rstrip(")") in norm("; ".join(kept)):     # 4.1.0: "Census (ACS, LODES)" is already said in "Census (ACS, LODES, CBF)"
            continue
        # 5.25.9 (run 17, item 51, issue br): "© OpenStreetMap contributors, ODbL 1.0" beside "© OpenStreetMap contributors (ODbL 1.0)" was
        # printed twice: the same words with other punctuation are the same credit
        if _words(req) and _words(req) in _words("; ".join(kept)):
            continue
        appended.append(req.rstrip("."))
        # 5.25.5 (item 40 rebuild): a credit the required wording contains is replaced by it, not followed by it: layers made from two
        # OpenStreetMap entries printed "© OpenStreetMap contributors; ...; © OpenStreetMap contributors, ODbL 1.0"
        hit = next((i for i, p in enumerate(kept) if norm(p) and norm(p) in norm(req)), None)
        if hit is not None:
            kept[hit] = req.rstrip(".")
        else:
            kept.append(req.rstrip("."))
    body = "; ".join(kept)
    for n in pv.api_notice_lines(plan) + pv.as_of_notes(plan) + pv.method_notes(plan):     # 1.3.0: an API notice and an as-of date; 3.4.0: how a modelled measure was made
        if norm(n) not in norm(body):
            body = (body + ". " if body else "") + n.rstrip(".")
    line = (f"{label}: " if label else "") + body + "."
    return line, {"organizations": [g["org"] for g in groups.values()], "printed": kept, "appended_required": appended}
