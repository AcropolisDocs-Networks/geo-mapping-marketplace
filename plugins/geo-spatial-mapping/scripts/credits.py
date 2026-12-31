#!/usr/bin/env python3
"""credits: the source note of a map, written from the credit ledger (0.19.0; 5.27.0: display/credits.py holds the ledger).

    elements:
      source_note:
        style: consolidated     # one line, each holder once (default on slide and social templates)
        style: detailed         # a line a part of the map (default on print templates): Source / Basemap / Elevation / Context
        label: Sources          # the one line's lead word

Both styles print the same rows (display.credits.ledger): a holder stands once, with the products used from it. They differ in what is said of
each one:

  one line   the wording its licence asks for, or its name; the products by their short names in brackets; no vintages (they are in the
             provenance record) unless the layer sets provenance.show_vintage
  detailed   the wording, or the source as the layer gives it, with its vintage; further products after it. A holder used for the data and for
             the ground stands on the first line it belongs to

`consolidated(plan, short=True)` takes the library entries' short forms (source.short, license.attribution_short), for a footer the full line
will not fit; `bare=True` also leaves out products where no licence asks for them. A required wording is printed as written in all of them.
The page's corner and About tab (webmap_frame.py) and the videos' footers read the same rows through `one`, `full` and `corner`.
"""
from __future__ import annotations

import re
from dataclasses import replace

from display import credits as ledger_
from display import parties as P

FILE_NAME = re.compile(r"[\w\- .]+\.(?:tiff?|gpkg|geojson|json|csv|tsv|xlsx?|shp|zip|parquet|kml|kmz|gpx|nc|grib2?|pmtiles|fgb)", re.I)
LONG_WORDING = 160         # after a wording this long the products add nothing a reader can find
OWN_GROUND = ("basemap:", "context-")      # the layers the plugin puts under every map itself: the ground, and its roads, rivers and towns
SECTIONS = (("Source", ("data", "table")), ("Basemap", ("basemap", "detail")), ("Relief", ("relief",)), ("Context", ("context", "names", "live")))


def _said(x, head: str) -> bool:
    return ledger_.said_in(x, head)


def head_of(r, short: bool = False) -> str:
    """What stands for the holder: its licence's wording as written, else its name; its licence's name after it where nothing says it."""
    if r.wordings:
        head = "; ".join(dict.fromkeys((r.shorts.get(w) or w) if short else w for w in r.wordings))
    else:
        head = (r.short_name if short and r.short_name else r.name)
    if r.required and r.licence and not (r.pub or {}).get("base") and not _said(r.licence, head) and not re.search(r"\blicen[cs]e\b|\blicence\b", head, re.I):
        head = _licensed(head, r.licence)
    return head


def _licensed(head: str, licence: str) -> str:
    """A holder's words and its licence; where the words go on after their first sentence (a no-endorsement line), the licence stands with the first."""
    m = re.match(r"(.{12,}?[a-z)])(\. [A-Z].+)$", head, re.S)
    return f"{m[1]}, {licence}{m[2]}" if m else f"{head}, {licence}"


def _more_than(head: str, x: str) -> str:
    """What `x` says that the head it follows has not said: a file's own source line often opens with the publisher's required words, less a
    mark or two, and "Speedtest® by Ookla® ... Maps, CC BY-NC 4.0 (Speedtest by Ookla ... Maps, Q3 2026)" said the source twice."""
    def bare(s):
        return re.sub(r"[®™©\u2120]", "", str(s or ""))
    first, told = bare(head).split(",")[0].strip(), bare(x)
    if len(first) < 12 or not told.lower().startswith(first.lower()) or told[len(first):len(first) + 1].isalnum():
        return x
    return told[len(first):].strip(" ,;:.-")


def _with(head: str, inner: list[str], *, inline: bool = False) -> str:
    """A head and what follows it: in brackets, after a comma where the head ends in a bracket of its own."""
    inner = [x for x in (_more_than(head, x) for x in inner) if x]
    if not inner:
        return head
    if inline and len(inner) == 1:
        return f"{head} {inner[0]}"
    return f"{head}, {', '.join(inner)}" if head.endswith(")") else f"{head} ({', '.join(inner)})"


_PLAIN_START = re.compile(r"(?:Drive|Driving|Walk|Walking|Cycling|Bike|Travel|Transit|Routes?|Isochrones?|Distances?|Times?|Counts?|Areas?)\b[^A-Z]")


def _makers(r, head: str, brief: bool = False) -> list[str]:
    """Who worked a holder's data up, each named once: where the wording or an earlier line names the maker, only its product follows (nothing on the
    one-line credit)."""
    out: list[str] = []
    for v in r.vias:
        at = next((m for m in P.mentions(v) if m[0] == 0 and m[2] is not r.pub), None)
        if at and any(p is at[2] for x in [head, *out] for p in P.named(x)):
            v = "" if brief else v[at[1]:].strip(" ,;:")
        if out == [] and _PLAIN_START.match(v):                   # "drive times by openrouteservice" follows on in the brackets; Valhalla is a name
            v = v[0].lower() + v[1:]
        if v and not _said(v, head) and not any(_said(v, y) for y in out):
            out.append(v)
    return out


def _derived(r) -> bool:
    """A row made from several library entries (a layer derived from two parents): its own name joins theirs, and its wording names each."""
    return len({u["entry"] for u in r.uses if u.get("entry")}) > 1


def one(r, short: bool = False, bare: bool = False) -> str:
    """A holder on the one-line credit: "U.S. Census Bureau (American Community Survey, TIGER/Line)"."""
    head = head_of(r, short=short or bare)
    if bare:
        return head
    inner: list[str] = []
    for u in r.uses:
        x = u.get("product")
        if x and r.wordings and _derived(r) and x.strip() == str(r.name).strip():
            continue                                       # 5.32.3 (62-23): a derived layer's parents, as one long name, beside the wording that credits them
        if x and not _said(x, head) and not any(_said(x, y) for y in inner):
            inner = [y for y in inner if not _said(y, x)] + [x]
    inner += _makers(r, head, brief=True)
    if len(inner) == 1 and not r.wordings and inner[0].lower().startswith(head.lower() + " "):       # "GEBCO 2026 Grid" says GEBCO
        return inner[0]
    return _with(head, inner, inline=bool((r.pub or {}).get("inline")) and not r.wordings)


def full(r, uses: list | None = None, sheet: bool = False) -> str:
    """A holder in full: its wording, or its source as the layer gives it with its vintage, then what else is drawn from it (of `uses` alone,
    where a line is about some of them: then with the makers and the wordings of those). On a `sheet` the map's own ground goes by its product's
    name: the files it was drawn from ("Rivers + Lake Centerlines, 10m (5.1.2)") tell a reader nothing and cost the map a line."""
    import provenance as pv
    if uses is not None:
        made, said = [u["via"] for u in uses if u.get("via")], [u["wording"] for u in uses if u.get("wording")]
        # 5.32.3 (62-23): the wording of a derived layer is its parents' credits and no use carries it; filtered out, the page's
        # "Data:" line wrote the derived source's own long name after it ("(Unwired Labs (OpenCelliD project), ... Constrained)")
        keep = [w for w in r.wordings if any(_said(s, w) for s in said)] or (
            list(r.wordings) if not said and not any(u.get("wording") for u in r.uses) else [])
        r = replace(r, uses=list(uses), vias=[v for v in r.vias if any(_said(m, v) for m in made)], wordings=keep)
    told, ids = [], {}
    for u in r.uses:
        if u.get("shared") and r.wordings:                 # words that name another credited holder too: each stands by its own wording
            continue
        # what a library entry calls its product is a catalogue's words ("10 m, the whole world"): beside a wording it stands by its short name
        own = sheet and str(u.get("layer") or "").startswith(OWN_GROUND)
        s = (u.get("product") if u.get("entry") and (own or r.wordings or not u.get("source")) else u.get("source")) or ""
        if s and r.wordings and _derived(r) and s.strip() == str(r.name).strip() and not u.get("vintage"):
            continue                                       # 5.32.3 (62-23): the holder's own name (a derived layer's parents) beside the wording that credits them
        t = pv.source_item(s, P.after_name(u.get("vintage"), r.pub)) if s else ""        # "Natural Earth 5.1.2" beside its holder's name is "5.1.2"
        if t and t not in told:
            told.append(t)
            ids[t] = u.get("entry") or None
    vias = _makers(r, head_of(r))
    if r.wordings or not told:
        head = head_of(r)
    else:
        # the source's own words lead where they name the holder; OpenStreetMap is always credited in its own form
        lead = next((x for x in told if P.leading(x, ids[x]) is r.pub and P.says(x, r.pub) and not r.vias and not r.pub.get("base")), None) if r.pub else told[0]
        head = lead or head_of(r)
        if lead:
            told.remove(lead)
            if r.pub and P.says(own := P.beside(lead, r.pub), r.pub):
                head = own
        if lead and r.required and r.licence and not (r.pub or {}).get("base") and not _said(r.licence, head):
            head = f"{head}, {r.licence}"
    rest: list[str] = []
    for x in told if len(head) <= LONG_WORDING else []:
        w = "" if FILE_NAME.fullmatch(x) else P.beside(P.unwrapped(P.after_name(x, r.pub), head), r.pub) if r.pub else x      # a file's name tells a reader nothing
        for said in r.wordings:
            w = ledger_.past_product(ledger_.past_wording(w, said) or "", said)
        if not w or r.wordings and pv.restated_in(P.label_of(w)[1], head) or _said(w, head) or any(_said(w, y) for y in [*rest, *vias]) or any(_said(v, x) for v in vias):
            continue
        rest = [y for y in rest if not _said(y, w)] + [w]
    if r.wordings or vias:
        return _with(head, [*rest, *vias])
    if len(rest) == 1 and (r.pub or {}).get("inline") and rest[0] in r.products:
        return f"{head} {rest[0]}"
    return ", ".join([head, *rest])


def corner(r) -> str:
    """A holder's form for a page's corner: the person's own words or a tile provider's, the registry's, an entry's, else its credit where that
    is short, else its name and licence. The full words are behind the corner's button, in the About tab and on a saved picture."""
    given = {whose: str(b.get("corner") or b.get("text") or "") for whose, b in reversed(r.blocks)}
    for x in (given.get("own"), given.get("tiles"), (r.pub or {}).get("corner"), given.get("entry")):
        if x:
            return P.label_of(x)[1].rstrip(".") if x is not given.get("own") else x.strip().rstrip(".")
    h = head_of(r)
    if len(h) <= ledger_.CORNER_MAX:
        return h
    if len("; ".join(r.wordings).split("; ")) > 1 and _derived(r):
        # 5.32.3 (62-23): a derived layer (its uses come from several library entries) has a wording that names each parent ("Cell data © OpenCelliD contributors, CC BY-SA 4.0 (...);
        # Population: WorldPop (...), ..., CC BY 4.0"); the corner gave the derived source's own long name instead. Each part without its
        # licence and its bracketed words, which stay behind the button
        parts = [re.sub(r"\s*\([^()]*(?:\([^()]*\)[^()]*)*\)", "", x).strip(" ,.") for x in "; ".join(r.wordings).split("; ")]
        lic_re = re.compile(r"^(?:CC[ -]BY|ODbL|OGL|CC0|Public domain)", re.I)

        def _short(x):                                     # its first words and its licence: "Population: WorldPop, CC BY 4.0"
            bits = [b.strip() for b in x.split(",")]
            return ", ".join([bits[0], *[b for b in bits[1:] if lic_re.match(b)]])
        for form in (parts, [_short(x) for x in parts]):
            c = "; ".join(dict.fromkeys(x for x in form if x))
            if c and len(c) <= ledger_.CORNER_MAX:
                return c
    lic = r.licence or next((x for x in map(ledger_.licence_words, r.wordings) if x), None)
    return f"{r.name}, {lic}" if lic else r.name


def brief(r) -> str:
    """A holder's name alone, for a corner with no room ("© OSM"): the block's or the registry's short form."""
    given = next((b["short"] for _, b in r.blocks if b.get("short")), None)
    return str(given or (r.pub or {}).get("short") or r.short_name or r.name)


def asked(rows_) -> list[str]:
    """What the licences ask to be on the map: each holder's wording, or its name and licence where a licence asks for a credit and gives no
    words. A source whose licence nobody stated is credited, but no licence asks for it."""
    return [head_of(r) for r in rows_ if r.required and (r.wordings or r.licence)]


# ------------------------------------------------------------------------------------------------------------- the source note
def rows(plan) -> list:
    return ledger_.ledger(plan)


def together(plans: list, label: str = "Sources") -> str:
    """The one line of a sheet of several maps: each holder once over all of them, and each notice."""
    rs = ledger_.fold(ledger_.merge([c for p in plans for c in ledger_.claims(p)]))
    if not rs:
        return ""
    return consolidated(None, label, of=rs, notices=list(dict.fromkeys(n for p in plans for n in ledger_.notices(p))))[0]


def consolidated(plan, label: str = "Sources", short: bool = False, bare: bool = False, of: list | None = None, notices: list | None = None) -> tuple[str, dict]:
    """(the one line, {organizations, printed}): each holder once, then the notices. `of` gives the rows and `notices` the notices
    where they are not the print's own (a web page's, a sheet's)."""
    rs = rows(plan) if of is None else of
    printed = [one(r, short=short, bare=bare).rstrip(".") for r in rs]
    body = "; ".join(printed)
    for n in ledger_.notices(plan) if notices is None else notices:
        if P.norm(n) not in P.norm(body):
            body = (body + ". " if body else "") + n.rstrip(".")
    if of is None and (held := contours(plan)):
        body = (body + ". " if body else "") + "Contours " + held[0].removeprefix("contours ")
    return (f"{label}: " if label else "") + body + ".", {"organizations": [r.name for r in rs], "printed": printed}


def contours(plan) -> list[str]:
    """How far apart the map's contour lines are, in words: said with the sources, however short these are printed."""
    import provenance as pv
    every = sorted({float(((l.provenance or {}).get("contours") or {}).get("interval_m") or 0) for l in pv.all_layers(plan) if l.role == "contour"} - {0.0})
    return [f"contours every {c:g} m" for c in every]


def _lands_of(rows_) -> str | None:
    """Whose land the map draws where that holder is credited above for its data, for the Basemap line. The credit itself stays word for word as its
    licence asks for it, and a tail on it ("..., Geoapify, also for the land") read as the land of the last holder it names."""
    own = [r.name.removeprefix("© ").removesuffix(" contributors") for r in rows_]
    return f"land of {' and '.join(dict.fromkeys(own))}" if own else None


def detailed(plan) -> list[str]:
    """The source note as a line a part of the map, then the notices."""
    import provenance as pv
    lines: list[str] = []
    left = rows(plan)
    lines_of_height = contours(plan)
    above: list = []
    for label, kinds in SECTIONS:
        mine = [r for r in left if any(k in kinds for k in r.kinds)]
        left = [r for r in left if r not in mine]
        said = [pv.short_credit(full(r, sheet=True)).rstrip(".") for r in mine]
        if label != "Basemap":
            above += [r for r in mine if any(str(u.get("layer") or "") == "basemap:land" for u in r.uses)]
        elif lands := _lands_of(above):                     # the land drawn from a source that is credited above for its data: named here, its credit not twice
            said.append(lands if said else lands[0].upper() + lands[1:])
        if label == "Relief":
            if not said and not lines_of_height:
                continue
            lab = next((r.label for r in mine if r.label), None) or ("Elevation" if said else None)
            text = "; ".join([*said, *lines_of_height])
            lines.append((f"{lab}: {text}" if lab else text[:1].upper() + text[1:]) + ".")
        elif said:
            lines.append(f"{label}: " + "; ".join(said) + ".")
    shown = P.norm(" ".join(lines))
    return lines + [n for n in ledger_.notices(plan) if P.norm(n) not in shown]


def has_short_forms(plan) -> bool:
    return any(r.short_name or r.shorts for r in rows(plan))
