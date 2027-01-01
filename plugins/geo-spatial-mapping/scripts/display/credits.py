"""display.credits: the credit ledger (5.27.0; docs/spec-fix-the-class-2026-12-24.md 5.2, classes credit-missing and credit-doubled).

One row a holder, built from the record of what is drawn, and read by every surface: the print footer (credits.py), the page's corner, its
keys and its About tab (webmap_frame.py), the videos' footers and an atlas's or a sheet's one line. Each of those used to gather the
sources for itself, by rules of its own, so a holder was named twice on one, dropped on another and given another agency's data on a third.

    claims(plan)         what each thing a print draws says of its source: one claim a holder a thing names (a layer, a joined table, a piece
                         of the ground, the relief, the names)
    page_claims(...)     the same of what a web page draws, each with the layer it shows with or the background it shows under
    ledger(plan)         the claims as rows, one a holder: [Row], in the order data, tables, ground, relief, context, names
    merge(claims)        the same from claims gathered elsewhere (a tour's stops, a sheet's panels); fold(rows) puts a holder that another row's
                         wording names into that row
    notices(plan)        the lines beside the sources: an API's notice, an as-of date, how a measure was made
    public(rows)         the rows as data, for the display record

What a row says:

    name       the holder, as the registry prints it, or the words an unregistered source stands under
    wordings   what a licence asks to be printed, word for word, its lead label ("Source:", "Elevation:") aside
    uses       each thing drawn from it: {kind, layer, title, source, product, vintage}
    vias       who made a result from the holder's data ("walk times by Valhalla (FOSSGIS)")
    licence    the licence's name, printed after a holder whose wording does not state it
    required   whether a licence asks for the credit on the map; a public-domain source is a courtesy (the footer and the About tab)
    covers     other holders its wording names ("© MapTiler © OpenStreetMap contributors")

A holder whose credit another row's wording already holds is not printed again: its products and makers join that row.
"""
from __future__ import annotations

import html
import re
from dataclasses import dataclass, field, replace

import licences

from . import parties as P

KINDS = ("data", "table", "basemap", "detail", "relief", "context", "names", "live")
_ORDER = {k: i for i, k in enumerate(KINDS)}
_ENTRY_ID = re.compile(r"\bref(?:\.[a-z0-9_-]+){2,}")
_SCALE = re.compile(r",?\s*\b1?\d{1,3}\s?m\b.*$|,?\s*\b1:[\d,]+.*$", re.I)       # "Roads, 10m" and "1:500,000" are not products
_FILE_NAME = re.compile(r"\.(pmtiles|mbtiles|gpkg|geojson|parquet|shp|zip|tiff?|csv|json|fgb)\b", re.I)
_DERIVED = re.compile(r"^Derived (?:\([^)]*\) )?from ")
LICENCE_WORDS = {"ODbL-1.0": "ODbL 1.0", "OGL-UK-3.0": "Open Government Licence v3.0", "GPL-3.0": "GPL-3.0", "ODC-By-1.0": "ODC-By 1.0"}
CORNER_MAX = 90            # a credit longer than this has its holder's short form in the page's corner, and its words behind the button


@dataclass
class Claim:
    """What one drawn thing says of one holder."""
    party: str
    name: str
    kind: str = "data"
    layer: str = ""
    title: str = ""
    source: str = ""                             # the source as the layer or entry gives it, tool names and derivation steps taken out
    product: str | None = None
    vintage: str | None = None
    wording: str | None = None                   # what the licence asks to be printed
    label: str | None = None                     # the wording's lead label ("Elevation")
    courtesy: str | None = None                  # a public-domain source's own suggested credit
    licence: str | None = None
    required: bool = False
    via: str | None = None
    short_name: str | None = None
    short_wording: str | None = None
    entry: str | None = None
    block: dict | None = None                    # an attribution block (corner, links, logo) of the entry or the person's own
    block_of: str = "entry"                      # whose block it is: the person's own ("own"), a tile provider's ("tiles") or an entry's
    base: str | None = None                      # on a page: the background the claim applies under

    def as_dict(self) -> dict:
        return {k: v for k, v in self.__dict__.items() if v not in (None, "", False)}


@dataclass
class Row:
    party: str
    name: str
    pub: dict | None = None
    uses: list = field(default_factory=list)
    wordings: list = field(default_factory=list)
    shorts: dict = field(default_factory=dict)   # a wording -> its entry's short form
    short_name: str | None = None
    vias: list = field(default_factory=list)
    licence: str | None = None
    required: bool = False
    label: str | None = None
    courtesy: str | None = None
    blocks: list = field(default_factory=list)   # (whose, block): the person's own first, then a tile provider's, then an entry's
    covers: set = field(default_factory=set)

    @property
    def kinds(self) -> list[str]:
        return list(dict.fromkeys(u["kind"] for u in self.uses))

    @property
    def layers(self) -> list[str]:
        return list(dict.fromkeys(u["layer"] for u in self.uses if u.get("layer")))

    @property
    def bases(self) -> list[str]:
        return list(dict.fromkeys(u["base"] for u in self.uses if u.get("base")))

    @property
    def always(self) -> bool:
        """On a page: drawn whatever the reader has switched on (the names, a background that is the only one)."""
        return any(not u.get("base") and not u.get("layer") for u in self.uses)

    @property
    def products(self) -> list[str]:
        return list(dict.fromkeys(u["product"] for u in self.uses if u.get("product")))


# ------------------------------------------------------------------------------------------------------------- words
_COMMON = {"via", "from", "by", "and", "the", "of", "with", "courtesy", "provided", "through", "on", "for", "data", "contributors", "contributor",
           "source", "sources", "made", "using", "produced"}


def _words(x) -> set[str]:
    return {w[:-1] if len(w) > 4 and w.endswith("s") and not w.endswith("ss") else w
            for w in re.findall(r"[^\W_]+", str(x or "").lower().replace("©", " "), flags=re.UNICODE)} - _COMMON


GENERIC = {"file", "files", "data", "dataset", "datasets", "layer", "layers"}


def said_in(a, b) -> bool:
    """Whether credit `a` adds no word to credit `b` ("OpenStreetMap" beside "© OpenStreetMap contributors, ODbL 1.0"); a word `b` gives as the
    initials of its own words counts ("HRSL" for High Resolution Settlement Layer)."""
    wa, wb = _words(a), _words(b)
    plain = wa - GENERIC
    if len(plain) > 1 and plain <= wb:
        return True                                        # "Cartographic Boundary Files" beside "cartographic boundary tracts 2025"
    left = {w for w in wa - wb if not (len(w) >= 3 and _initials(w, str(b)))}
    return bool(wa) and not left


def _initials(word: str, text: str) -> bool:
    ws = re.findall(r"[a-z0-9]+", text.lower())
    n = len(word)
    return any("".join(w[0] for w in ws[i:i + n]) == word for i in range(len(ws) - n + 1))


def licence_words(licence) -> str | None:
    """A licence's name as a credit prints it ("ODbL 1.0", "CC BY 4.0"); None for a class word ("attribution") or the public domain."""
    n = licences.name_in(licence)
    if n == "OGL-UK-3.0" and re.search(r"canada", str(licence), re.I):
        return "Open Government Licence - Canada"
    if n in (None, "Public domain", "CC0-1.0", "PDDL-1.0"):
        return None
    m = re.match(r"^CC-(BY(?:-(?:NC|SA|ND))*)-(\d\.\d)$", n)
    return f"CC {m.group(1)} {m.group(2)}" if m else LICENCE_WORDS.get(n, n)


def _named_licence(licence) -> str | None:
    """The one licence a record states; a record of several sources that lists each one's says nothing of which is whose."""
    names = {licences.name_in(x) for x in re.split(r"\s*(?:;|\||\s\+\s)\s*", str(licence or ""))} - {None}
    return licence_words(licence) if len(names) < 2 else None


def _needs(licence) -> bool:
    """Whether a licence word, name or text asks for a credit: anything but the public domain and its like, an unstated licence included."""
    t = str(licence or "").strip().lower()
    return t not in licences.NO_CREDIT_NEEDED and licences.classify(t)["credit_needed"]


# ------------------------------------------------------------------------------------------------------------- claims
def plain(source) -> str:
    """A source as a reader reads it: no "Source:" lead, no tool's name in brackets, and not the steps a file went through (they are in the
    provenance record and the methods page); what it was made from stands."""
    import provenance as pv
    s = pv.plain_source(pv.withheld(source) if source else "")
    s = _DERIVED.sub("", s)
    s = _ENTRY_ID.sub(lambda m: str((_entry(m[0]).get("source") or {}).get("publisher") or m[0]), s)       # a library id is not a reader's word
    return re.sub(r"\s+", " ", s).strip().rstrip(".")


def _clean_product(p) -> str | None:
    s = _SCALE.sub("", str(p or "")).strip(" ,;.")
    s = re.sub(r"\s*\([^()]*$", "", s).strip(" ,;.")    # 5.32.3 (62-24): "2020 (100 m resolution)" lost its scale and kept "2020 ("
    return s or None


def _entry(eid) -> dict:
    import map_plan as mp
    try:
        return mp.library_entry(str(eid)) or {}
    except Exception:  # noqa: BLE001 - a record made from an entry this library does not hold stands on its own words
        return {}


_A = re.compile(r'<a\s[^>]*href="([^"]+)"[^>]*>(.*?)</a>', re.I | re.S)


def links_in(markup: str | None) -> list[dict]:
    """The https links of a provider's attribution markup, as {text, href}."""
    out = []
    for href, txt in _A.findall(markup or ""):
        t = html.unescape(re.sub(r"<[^>]+>", "", txt)).strip()
        if href.startswith("https://") and t:
            out.append({"text": t, "href": href})
    return out


def _blocks(entry: dict) -> list[dict]:
    b = entry.get("attribution") if isinstance(entry.get("attribution"), dict) else None
    if b:
        return [b, *[x for x in b.get("extra") or [] if isinstance(x, dict)]]
    links = links_in((entry.get("provider") or {}).get("attribution_html"))
    return [{"links": links}] if links else []


def entry_claims(entry: dict, *, kind: str, layer: str = "", title: str = "", source: str = "", vintage=None, base: str | None = None,
                 image_name: str | None = None) -> list[Claim]:
    """What a library entry says of its holders: its publisher, and each holder its licence's wording names."""
    src, lic = entry.get("source") or {}, entry.get("license") or {}
    text = lic.get("attribution_text")
    needs = _needs(lic.get("class")) if lic.get("class") else bool(text)
    needs = needs or bool(text and _tiles(entry))          # a provider's tiles carry its credit, public-domain imagery (NASA GIBS, USGS) too
    label, words = P.label_of(_no_notices(text))
    publisher = str(src.get("publisher") or "").strip()
    if not (publisher or words or image_name):
        return []
    blocks = _blocks(entry)
    pieces = P.split_wording(words) if not blocks or len(P.cuts(str(blocks[0].get("corner") or ""))) > 1 or not _tiles(entry) else [words]
    held = P.leading(words)
    pub = P.leading(publisher, entry.get("id")) or (held if held and (not held.get("base") or not publisher) else None)
    if pub and pub.get("maker") and held and not held.get("maker"):
        pub = held                                         # an extract or a history service hands on another holder's data under its terms
    given = plain(source)
    product = P.product_of(pub, given, src.get("product"), words) if pub else _clean_product(src.get("product"))
    name = pub["name"] if pub else (publisher or image_name or words)
    first = Claim(party=P.id_of(pub, name), name=name, kind=kind, layer=layer, title=title, source=given, product=product, vintage=_v(vintage),
                  label=label, licence=None if licence_words(words) else licence_words(lic.get("name") or lic.get("spdx")), required=needs,
                  short_name=src.get("short"), entry=entry.get("id"), block=blocks[0] if blocks else None,
                  block_of="tiles" if _tiles(entry) else "entry", base=base)
    out = [first]
    for i, piece in enumerate(pieces):
        ph = P.leading(piece)
        mine = i == 0 and (ph is None or ph is pub or len(pieces) == 1) or (ph is not None and ph is pub)
        if not needs:
            if mine:
                first.courtesy = piece
            continue
        if mine:
            first.wording = "; ".join(x for x in (first.wording, piece) if x)
            continue
        if ph.get("maker") and not re.match(r"^\W*(?:powered by|©)", piece, re.I) and "©" not in piece[:2]:
            (next((c for c in out if (P.by_key("osm") or {}).get("name") == c.name), first)).via = piece
            continue
        out.append(Claim(party=P.id_of(ph), name=ph["name"], kind=kind, layer=layer, title=title, wording=piece, required=True,
                         entry=entry.get("id"), base=base))
    if needs and first.wording and lic.get("attribution_short"):
        first.short_wording = P.label_of(lic["attribution_short"])[1].rstrip(".")
    out = [c for c in out if c.wording or c.courtesy or not needs or c is first]
    for b in blocks[1:]:
        t = P.label_of(b.get("corner") or b.get("text"))[1].rstrip(".")
        if t and not any(said_in(t, c.wording or c.name) for c in out):
            ph = P.leading(t)
            out.append(Claim(party=P.id_of(ph, t), name=ph["name"] if ph else t, kind=kind, layer=layer, title=title, wording=t, required=True,
                             entry=entry.get("id"), block=b, base=base))
    return out


def _tiles(entry: dict) -> bool:
    return str(entry.get("id") or "").startswith("ref.basemap-provider.") or (entry.get("delivery") or {}).get("mode") == "tiles"


def _no_notices(text) -> str:
    """A credit without the notice sentences an API's terms add to it: a source note carries those as lines of their own (notices)."""
    import terms_register
    t = str(text or "")
    for n in terms_register.api_notices(t):
        t = t.replace(n, " ")
    return re.sub(r"\s+", " ", t).strip()


def _v(vintage) -> str | None:
    return None if vintage in (None, "", False) else str(vintage)


def record_claims(prov: dict, entry: dict | None, *, kind: str, layer: str = "", title: str = "", base: str | None = None, file_layer: bool = False) -> list[Claim]:
    """What a layer's (or a joined table's) own record says of its holders: its declared publisher, each holder its source names, and each
    holder its credit names."""
    p, entry = prov or {}, entry or {}
    decl = p.get("publisher")
    decl = {"name": decl} if isinstance(decl, str) else (decl or {})
    lic = p.get("license") or (entry.get("license") or {}).get("class")
    source, vintage = plain(p.get("source")), _v(p.get("vintage"))
    if str(vintage or "").lower() == "live" and file_layer:
        vintage = None
    made_from = p.get("derived_from")
    ids = [str(x) for x in ([made_from] if isinstance(made_from, str) else made_from or []) if str(x).startswith("ref.")]
    if entry.get("id") and not p.get("attribution") and not decl:
        return _made_from(entry_claims(entry, kind=kind, layer=layer, title=title, source=source, vintage=vintage, base=base), ids, _needs(lic),
                          p.get("credit_as_read"), kind=kind, layer=layer, title=title, base=base)
    # ---- the sources it names
    out: list[Claim] = []
    # the licence of the library entry the data came through holds, whatever the layer's own record calls it: as the terms register reads it
    needs = _needs(lic) or bool(entry.get("id") and p.get("attribution") and _needs((entry.get("license") or {}).get("class")))
    lic_w = _named_licence(p.get("license")) or licence_words((entry.get("license") or {}).get("name"))
    known = P.leading(str((entry.get("source") or {}).get("publisher") or ""), entry.get("id")) if entry.get("id") else None

    def claim(pub, name, **kw) -> Claim:
        c = Claim(party=P.id_of(pub, name), name=name, kind=kind, layer=layer, title=title, vintage=vintage, licence=lic_w, required=needs, base=base,
                  entry=entry.get("id"), **kw)
        out.append(c)
        return c
    if decl.get("name"):
        pub = P.leading(decl["name"], entry.get("id"))
        held = P.by_key(str(made_from)) if isinstance(made_from, str) else None
        what = decl.get("product") or p.get("derived_what")
        if held:                                           # worked out by a service from a holder's data: filed under the holder
            claim(held, held["name"], source=source, via=f"{what or 'derived'} by {decl['name']}")
        else:
            claim(pub, pub["name"] if pub else str(decl["name"]), source=source, product=decl.get("product") or P.product_of(pub, source, decl["name"]))
    else:
        held = P.by_key(str(made_from)) if isinstance(made_from, str) else None
        for piece in ([source] if entry.get("id") else P.parts(source)) or ([""] if entry.get("id") else []):
            pubs = P.named(piece)
            osm = next((x for x in pubs if x.get("base")), None)
            pub = known or osm if osm and P.own_words(piece, osm) else known or next((x for x in pubs if not x.get("maker")), None) or (pubs[0] if pubs else None)
            if held and pub is not held:
                claim(held, held["name"], source=piece, via=f"{p.get('derived_what') or 'derived'} by {pub['name'] if pub else piece}")
                continue
            via = P.own_words(piece, pub) if pub and pub.get("base") else None
            claim(pub, pub["name"] if pub else (piece or str((entry.get("source") or {}).get("publisher") or "")), source=piece, via=via,
                  product=P.product_of(pub, piece, (entry.get("source") or {}).get("product")))
    if not out and p.get("attribution"):
        a = P.label_of(p["attribution"])[1].rstrip(".")
        pub = P.leading(a)
        claim(pub, pub["name"] if pub else a)
    if not out:
        return []
    # ---- the words its licence asks for, each with the holder it names
    raw = p.get("attribution") or (entry.get("license") or {}).get("attribution_text")
    if not raw and _needs_wording(p.get("license")):
        raw = p.get("license")                             # the licence line of a handed-over file is itself the credit ("Powered by Geoapify")
    label, words = P.label_of(_no_notices(raw))
    el = entry.get("license") or {}
    pieces = _pieces(words, out)
    for piece in pieces:
        ph = P.leading(piece)
        if entry.get("id") and ph is None and not needs and _another(piece, el, out):
            out.append(Claim(party=P.id_of(None, piece), name=piece, kind=kind, layer=layer, title=title, source=piece, base=base))
            continue                                       # a library layer whose own credit names other data (a client's table joined to counties)
        c = _owner(piece, ph, out)
        if c is None:
            if ph is None or not needs:
                continue
            if ph.get("maker") and not re.match(r"^\W*(?:powered by|©)", piece, re.I) and any((P.by_key("osm") or {}).get("name") == x.name for x in out):
                next(x for x in out if x.name == P.by_key("osm")["name"]).via = piece
                continue
            c = claim(ph, ph["name"], source="")
            c.licence = None                               # the record's one licence is its own source's: this holder is known from the credit alone
        if not needs:
            c.courtesy = c.courtesy or piece
            continue
        c.wording = "; ".join(dict.fromkeys(x for x in (c.wording, piece) if x))
        c.label = c.label or label
        if licence_words(words):
            c.licence = None                               # the wording states its licence, for the holders it names together
        if el.get("attribution_short") and P.norm(piece) == P.norm(P.label_of(el.get("attribution_text"))[1]):
            c.short_wording = P.label_of(el["attribution_short"])[1].rstrip(".")
    out = _made_from(out, ids, needs, p.get("credit_as_read"), kind=kind, layer=layer, title=title, base=base)
    if p.get("show_vintage") and vintage:                  # the person asked for it on the one-line credit too
        for c in out:
            c.product = f"{c.product} {vintage}" if c.product else c.product
    if entry.get("id"):
        out[0].short_name, blocks = (entry.get("source") or {}).get("short"), _blocks(entry)
        out[0].block = blocks[0] if blocks else None
    own = p.get("credit")
    for i, b in enumerate([own, *[x for x in own.get("extra") or [] if isinstance(x, dict)]] if isinstance(own, dict) else own if isinstance(own, list) else []):
        if not isinstance(b, dict):
            continue
        t = P.label_of(b.get("corner") or b.get("text"))[1].rstrip(".")
        ph = P.leading(t)
        c = out[0] if i == 0 else next((x for x in out if ph and x.party == P.id_of(ph)), None) or claim(ph, ph["name"] if ph else t, wording=t)
        c.block, c.block_of, c.required = b, "own", bool(b.get("required_on_map", True))
        c.wording = c.wording or t or None
    return out


def _made_from(out: list[Claim], ids: list[str], needs: bool, as_read: dict | None = None, **where) -> list[Claim]:
    """The library entries a layer was made from beside its own source (a step's or an op's inputs, the boundaries a table was joined to): the
    layer owes their credits, named in its source or not. `as_read` holds the notice of the part that was read, where the read gave one: it stands
    in place of the library's, which cannot know the product and the day."""
    for eid in ids:
        e = _entry(eid)
        if e and (as_read or {}).get(eid):
            e = {**e, "license": {**(e.get("license") or {}), "attribution_text": as_read[eid]}}
        for c in entry_claims(e, **where):
            own = [x for x in out if x.party == c.party]
            mine = own[0] if own else None
            if mine is None:
                out.append(c)
                continue
            if c.product and not any(said_in(c.product, f"{x.source or ''} {x.product or ''}") for x in own):
                out.append(replace(c, wording=None, required=mine.required))     # another product of the same holder: the boundaries under a table
            if c.required and needs:
                mine.licence = mine.licence or c.licence
                if not mine.wording:
                    mine.wording, mine.short_wording, mine.label = c.wording, c.short_wording, mine.label or c.label
    return out


def _needs_wording(licence) -> bool:
    """Whether a file's stated licence is the credit it asks for, not a licence's name."""
    t = str(licence or "")
    return len(t) > 12 and licences.name_in(t) is None and bool(re.search(r"©|\bpowered by\b|\bcontains\b|\bcourtesy\b|\bcopyright\b", t, re.I))


def _pieces(words: str, claims_: list[Claim]) -> list[str]:
    ps = P.split_wording(words)
    if len(ps) == 1 and len(claims_) > 1:                  # a derived layer's credits joined: each to its own source where the words tell
        cut = P.cuts(words)
        if len(cut) > 1:
            return [P.bare(x.strip()) for x in cut]
    return ps


def _owner(piece: str, ph: dict | None, claims_: list[Claim]) -> Claim | None:
    """The claim a credit's words belong to: its holder's; one whose source shares its telling words; the only claim, or the first, for a
    credit that names nobody."""
    if ph is not None:
        c = next((x for x in claims_ if x.party == P.id_of(ph)), None)
        if c is not None:
            return c
        if any(not x.party.startswith("p:") and said_in(ph["name"], x.source or x.name) for x in claims_):
            return next(x for x in claims_ if not x.party.startswith("p:") and said_in(ph["name"], x.source or x.name))
        return None if any(x.party.startswith("p:") for x in claims_) else claims_[0]
    stop = {"copyright", "database", "right", "open", "licence", "license", "cc", "4", "0"}
    aw = _words(piece) - stop
    score = [len(aw & (_words(x.source or x.name) - stop)) for x in claims_]
    if max(score) > 0:
        return claims_[score.index(max(score))]
    return claims_[0]


def _another(piece: str, licence: dict, claims_: list[Claim]) -> bool:
    """Whether a credit written on a library layer names other data: it shares no word with the entry's own credit, its licence or its source."""
    own = " ".join(str(licence.get(k) or "") for k in ("attribution_text", "attribution_short", "name")) + " public domain credit "
    mine = _words(piece)
    return bool(mine) and not mine & _words(own + " ".join(f"{x.name} {x.source or ''} {x.product or ''}" for x in claims_))


def claims(plan) -> list[Claim]:
    """Every claim of what a print of this plan draws."""
    import provenance as pv
    note = ((getattr(plan, "spec", None) or {}).get("elements") or {}).get("source_note") or {}
    out: list[Claim] = []
    layers = [l for l in pv.all_layers(plan) if pv.credited(l)]
    for l in layers:
        if l.role != "context":
            out += _of_layer(l, "data", pv)
    out += [c for l in layers for c in _of_tables(l)]
    ground, relief = [], []
    for b in list(getattr(plan, "basemap", None) or []):
        (relief if b.get("kind") == "hillshade" else ground).append((b, "relief" if b.get("kind") == "hillshade" else "basemap"))
    for b in list(getattr(plan, "detail_basemap", None) or []):
        ground.append((b, "relief" if b.get("kind") == "hillshade" else "detail"))
    for b, kind in ground + relief:
        out += _of_ground(b, kind)
    out += [c for l in layers if l.role == "context" for c in _of_layer(l, "context", pv)]
    for e in getattr(plan, "_name_entries", None) or []:
        out += entry_claims(e, kind="names", layer="names") if isinstance(e, dict) else []
    out += [Claim(**c) for c in note.get("_claims") or [] if isinstance(c, dict)]
    return out


def _of_layer(l, kind: str, pv) -> list[Claim]:
    return record_claims(getattr(l, "provenance", None) or {}, getattr(l, "entry", None), kind=kind, layer=str(getattr(l, "id", "") or ""),
                         title=str(getattr(l, "title", "") or ""), file_layer=pv.is_file_layer(l))


def _of_tables(l) -> list[Claim]:
    """A table joined to a layer is a source of the numbers drawn."""
    out = []
    for t in (getattr(l, "provenance", None) or {}).get("tables") or []:
        if isinstance(t, dict) and (t.get("source") or t.get("attribution")):
            out += record_claims(t, _entry(t["library_entry"]) if t.get("library_entry") else {}, kind="table", layer=str(getattr(l, "id", "") or ""),
                                 title=str(getattr(l, "title", "") or ""))
    return out


def _of_ground(b: dict, kind: str, layer: str | None = None) -> list[Claim]:
    layer = layer or f"basemap:{b.get('kind')}"
    out = entry_claims(b.get("entry") or {}, kind=kind, layer=layer, image_name=(b.get("record") or {}).get("source_name"))
    for x in b.get("extra_entries") or []:                 # a relief mosaicked from several elevation models credits each one the window used
        out += entry_claims(x, kind=kind, layer=layer)
    return out


# ------------------------------------------------------------------------------------------------------------- rows
def merge(claims_: list) -> list[Row]:
    """One row a holder, from claims in any order. A row's `covers` names the holders its wording also credits (see fold)."""
    cl = [Claim(**c) if isinstance(c, dict) else c for c in claims_]
    cl = sorted(cl, key=lambda c: _ORDER.get(c.kind, 9))
    rows: list[Row] = []
    for c in cl:
        if not (c.name or c.wording):
            continue
        r = next((x for x in rows if x.party == c.party), None) or next((x for x in rows if _same(x, c)), None)
        if r is None:
            r = Row(party=c.party, name=c.name, pub=_pub(c.party))
            rows.append(r)
        _add(r, c)
    for r in rows:
        r.wordings = [w for i, w in enumerate(r.wordings) if not any((said_in(w, o) and (not said_in(o, w) or j < i)) for j, o in enumerate(r.wordings) if j != i)]
        r.covers = {P.id_of(p) for w in r.wordings for p in P.named(w) if p.get("base")} - {r.party}
    return rows


def _pub(party: str) -> dict | None:
    return P.by_key(party[2:]) if party.startswith("p:") else None


def _same(r: Row, c: Claim) -> bool:
    """Two unregistered sources that are one: the same words, or one's words all in the other's."""
    if r.party.startswith("p:") and c.party.startswith("p:"):
        return False
    a, b = c.wording or c.name, "; ".join(r.wordings) or r.name
    if min(len(_words(a)), len(_words(b))) < 2:
        return P.norm(a) == P.norm(b)
    return said_in(a, b) or said_in(b, a)


def _add(r: Row, c: Claim) -> None:
    if c.party.startswith("p:") and not r.party.startswith("p:"):
        r.party, r.pub = c.party, _pub(c.party)
        r.name = c.name
    elif not r.party.startswith("p:") and not c.party.startswith("p:") and len(c.name) > len(r.name) and said_in(r.name, c.name):
        r.name = c.name                                    # the fuller of two that say the same
    use = {"kind": c.kind, "layer": c.layer, "title": c.title, "source": c.source, "product": _own_product(c, r), "vintage": c.vintage, "entry": c.entry,
           "base": c.base, "via": c.via, "wording": c.wording}
    r.uses.append({k: v for k, v in use.items() if v not in (None, "")})
    if c.wording and c.wording not in r.wordings:
        r.wordings.append(c.wording)
        if c.short_wording:
            r.shorts[c.wording] = c.short_wording
    if c.via and not any(said_in(c.via, v) for v in r.vias):
        r.vias = [v for v in r.vias if not said_in(v, c.via)] + [c.via]
    r.required = r.required or c.required
    r.licence = r.licence or (c.licence if c.required else None)
    r.label = r.label or c.label
    r.courtesy = r.courtesy or c.courtesy
    r.short_name = r.short_name or c.short_name
    if c.block and (c.block_of, c.block) not in r.blocks:
        r.blocks.append((c.block_of, c.block))
        r.blocks.sort(key=lambda x: ("own", "tiles", "entry").index(x[0]))


_ONLY_A_KIND = re.compile(r"(?:data|dataset|data set|feed|file|layer|service)?s?", re.I)


def past_wording(name: str, wording: str) -> str | None:
    """What a source's own words add to the wording they begin with: "2024 edition" of "Roads of Kenya, 2024 edition" credited "Roads of Kenya", and
    nothing of a feed credited by its name ("Transit times from the agency GTFS (Transit times from the agency GTFS feed)")."""
    head = wording.strip(" .;,")
    if not re.match(re.escape(head) + r"\b", name, re.I):
        return name
    rest = name[len(head):].strip(" .;,:-()")
    return None if _ONLY_A_KIND.fullmatch(rest) else rest


_PRODUCT = re.compile(r"^((?:[A-Z][\w'\u2019-]*\s+){2,}?)((?:[a-z][\w-]*\s*)*)(?:\((\d[^()]*)\))?$")


def past_product(text: str, wording: str) -> str:
    """What a source's words add to a wording that names the same product: "Spectrum Management System site data extract (2026-12-01)" beside
    "..., Spectrum Management System data" is "2026-12-01"."""
    m = _PRODUCT.match(text)
    return (m[3] or "") if m and m[1].strip().lower() in wording.lower() else text


def _own_product(c: Claim, r: Row) -> str | None:
    p = c.product
    if p is None and c.wording and not c.party.startswith("p:") and c.name and not said_in(c.name, c.wording):
        p = past_wording(c.name, c.wording)           # a wording that replaces a source's own words keeps them as what is drawn from it
    return None if p and _FILE_NAME.search(str(p)) else p


def fold(rows: list[Row], covered: bool = True) -> list[Row]:
    """The rows with each holder that another row's wording credits put into that row, its makers and products with it ("© MapTiler
    © OpenStreetMap contributors" beside a layer from OpenStreetMap). Only a holder others build on is credited so in passing: "Meta and CIESIN"
    beside CIESIN's own grids stays two credits. A row that knows nothing but a name another holder's name says goes there too: "HeiGIT" beside
    "openrouteservice by HeiGIT". `covered` False leaves the first kind standing: a page's corner tells it from the layers and the background
    that are on."""
    def told_by(r, x) -> bool:
        return covered and r.party in x.covers or (not r.wordings and not any(u.get("source") or u.get("product") for u in r.uses) and said_in(r.name, x.name))
    rows, out = [replace(r, uses=list(r.uses), vias=list(r.vias)) for r in rows], []
    for r in rows:
        o = next((x for x in rows if x is not r and told_by(r, x)), None)
        if o is None:
            out.append(r)
            continue
        o.uses += [{**u, "through": r.name} for u in r.uses]
        o.vias += [v for v in r.vias if v not in o.vias]
        o.required = o.required or r.required
    # a source's words that name another credited holder are not this one's product: Geoapify's drive times stood in the brackets of OpenStreetMap
    for r in out:
        others = [x.name for x in out if x is not r and x.party.startswith("p:")]
        if r.wordings:
            cut = [{k: _without(u.get(k), others) for k in ("source", "product") if u.get(k)} for u in r.uses]
            r.uses = [{**u, **c, **({"shared": True} if "" in c.values() else {})} for u, c in zip(r.uses, cut, strict=True)]
            r.vias = [w for v in r.vias if (w := _without(v, others))]
    return out


def _without(text, others: list[str]) -> str:
    """A source's words less the parts that name a holder credited by its own row: "drive times by openrouteservice, HeiGIT and Geoapify" beside
    "Powered by Geoapify" is "drive times by openrouteservice and HeiGIT". "" where nothing else is said. Words that open with such a holder and go on
    to one that has no row of its own stay whole: no holder is lost."""
    text = str(text)
    if not any(said_in(n, text) for n in others):
        return text
    parts = [p for p in re.split(r",\s+(?:and\s+)?|\s+and\s+", text) if p.strip()]
    kept = [p for p in parts if not any(said_in(n, p) for n in others)]
    if not kept:
        return ""
    if kept[0] != parts[0]:
        return text if P.named(" ".join(kept)) else ""
    return kept[0] if len(kept) == 1 else ", ".join(kept[:-1]) + " and " + kept[-1]


def ledger(plan) -> list[Row]:
    return fold(merge(claims(plan)))


def of_layer(plan, l) -> list[Row]:
    """One layer's holders: its own record's and its joined tables'."""
    import provenance as pv
    return fold(merge(_of_layer(l, "data", pv) + _of_tables(l)))


def page_claims(plan, defs: list[dict], bases: list[tuple], records: list[dict], names: list[dict] = (), terrain: bool = False) -> list[Claim]:
    """Every claim of what a web page of this plan draws. `defs` are the page's layers; `bases` its tile and file backgrounds as (id, library
    entry); `records` the entries of the bundled background; `names` the entries of its place names; `terrain` whether the page stands on its
    elevation model in 3D, which owes its credit with no relief drawn over it. A layer the reader can switch on counts,
    a layer only a print element draws (the detail inset) does not."""
    import provenance as pv
    by_id = {str(l.id): l for l in plan.layers}
    out: list[Claim] = []
    for d in defs:
        did = str(d["id"])
        if d.get("kind") == "image" and d.get("role") == "hillshade":
            l = by_id.get(str(d.get("alias") or did))
            prov = (l.provenance if l is not None else None) or {}
            if prov.get("attribution") or prov.get("credit"):
                out += record_claims(prov, None, kind="relief", layer=did)
            else:
                out += [c for b in getattr(plan, "basemap", None) or [] if b.get("kind") == "hillshade" for c in _of_ground(b, "relief", layer=did)]
            continue
        l = by_id.get(did)
        if l is None:
            if d.get("kind") == "live" and d.get("credit"):
                out += record_claims({"source": d["credit"], "attribution": d["credit"]}, None, kind="live", layer=did, title=str(d.get("title") or ""))
            continue
        p = l.provenance or {}
        if p.get("credit") is False and not (p.get("attribution") and _needs(p.get("license"))):
            continue
        out += _of_layer(l, "context" if l.role == "context" else "data", pv) + _of_tables(l)
    for l in getattr(plan, "helpers", None) or []:           # dots counted from a table of locations that is not drawn itself: the table is a source of the page too
        if pv.credited(l):
            out += _of_layer(l, "data", pv) + _of_tables(l)
    if terrain and not any(c.kind == "relief" for c in out):
        out += [c for b in getattr(plan, "basemap", None) or [] if b.get("kind") == "hillshade" for c in _of_ground(b, "relief", layer="terrain")]
    for bid, e in bases:
        out += entry_claims(e or {}, kind="basemap", base=str(bid))
    for e in records:
        out += entry_claims(e or {}, kind="basemap", base="bundled")
    for e in names:
        out += entry_claims(e or {}, kind="names")
    return out


def notices(plan) -> list[str]:
    """The lines a source note carries beside its sources: an API's notice, an as-of date, how a measure was made; each once."""
    import provenance as pv
    out: list[str] = []
    for n in pv.api_notice_lines(plan) + pv.as_of_notes(plan) + pv.method_notes(plan):
        n = str(n).strip().rstrip(".") + "."
        if n not in out:
            out.append(n)
    return out


def public(rows: list[Row]) -> list[dict]:
    """The rows as data, for the display record."""
    out = []
    for r in rows:
        d = {"holder": r.name, "id": r.party, "required": r.required, "wording": list(r.wordings), "short": [x for x in [r.short_name, *r.shorts.values()] if x], "licence": r.licence, "products": r.products, "made_by": list(r.vias),
             "layers": r.layers, "kinds": r.kinds, "vintage": list(dict.fromkeys(str(u["vintage"]) for u in r.uses if u.get("vintage"))),
             "sources": list(dict.fromkeys(u["source"] for u in r.uses if u.get("source")))}
        out.append({k: v for k, v in d.items() if v not in (None, [], "")})
    return out
