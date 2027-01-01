"""webmap_key: the key of a web page as HTML, from the blocks display.key builds and with the swatches legend_draw draws.

    block_html(b, t)               one layer's key in the Legend tab or the floating key
    minikey_html(blocks, ...)      the small key over the map on a phone
    layer_swatch(b, t)             a layer's sign in the Layers tab: its symbol, or a strip of its classes
    export_legend(blocks, t)       the same key as data for the picture a reader saves, each swatch as its own SVG
    present(layers, ...)           which periods of a time slider hold each category, so the page greys the others
    totals_html, totals_of         the count of each data layer, side by side, when the message compares them

Every swatch is legend_draw.swatch_svg at the page's scale, so the page, the phone key, the saved picture and the print map show one sign for
one mark.
"""
from __future__ import annotations

import html
import json
import re

import cartogram as cg
import legend as lg
import legend_draw as ld
import limits
from display.symbols import PX_PER_MM

LISTS = ("classes", "categories", "polygons", "points", "lines", "proportional")
IN_LEGEND = "Key in Legend"                          # a key too large for a phone's corner, named there
PHONE_ROWS, PHONE_ROWS_ALL, PHONE_CLASSES = (int(limits.get(k)) for k in ("phone_key_rows", "phone_key_rows_all", "phone_key_classes"))
LABEL_CHARS, TITLE_CHARS = int(limits.get("phone_key_label_chars")), int(limits.get("phone_key_title_chars"))
NOTE_CHARS = int(limits.get("phone_key_note_chars"))
PART_ONLY = re.compile(r"\bonly\b|^No data for\b", re.I)          # a note on what the layer leaves out: without it blank land reads as land with none
RAMP_STEPS = int(limits.get("phone_ramp_steps_min"))   # a scale of fewer steps keeps its rows on the phone
STRIP_CLASSES = int(limits.get("layer_strip_classes"))
ZOOM_NOTE = "Shown when you zoom in."
COMPARE_WORDS = re.compile(r"\b(while|whereas|than|compared?|comparison|versus|vs\.?|against|outnumber\w*|twice|half as)\b", re.I)


def esc(s) -> str:
    return html.escape(str(s if s is not None else ""), quote=True)


# ------------------------------------------------------------------------------------------------------------- swatches
def swatch(b: dict, it: dict, t: dict) -> str:
    if b["kind"] == "swatches":                      # a map service's own picture of its symbol
        dim = float(it.get("opacity") or 1.0) * float(b.get("key_opacity") or 1.0)
        return f'<img class="gm-sw-img" alt="" src="{it["href"]}"' + (f' style="opacity:{dim:g}"' if dim < 1 else "") + ">"
    return ld.swatch_svg(b, it, t, PX_PER_MM)


def layer_swatch(b: dict | None, t: dict) -> str:
    """A layer's sign beside its name: the symbol of a layer of one symbol, a strip of the colours of a classed layer or a ramp."""
    rows = (b or {}).get("items") or []
    items = [it for it in rows if not it.get("nodata") and not it.get("extra") and not it.get("dot")] or rows[:1]
    if b and b["kind"] in LISTS and (len(items) == 1 or b["kind"] == "proportional" and items):
        return ld.swatch_svg(b, items[-1] if b["kind"] != "proportional" else items[len(items) // 2], t, PX_PER_MM, cls="gm-lsw")
    cells = [{"fill": c} for c in (b or {}).get("stops") or []] or items
    cells = [c for c in cells if str(c.get("fill") or c.get("stroke") or "").startswith("#")]
    if len(cells) > STRIP_CLASSES:
        cells = [cells[round(i * (len(cells) - 1) / (STRIP_CLASSES - 1))] for i in range(STRIP_CLASSES)]
    return ld.strip_svg(b, cells, t, PX_PER_MM, cls="gm-lsw")


def cell_strength(cell: dict) -> str:
    return f";opacity:{float(cell['opacity']):g}" if cell.get("opacity") else ""


def bivariate_html(b: dict, t: dict) -> str:
    """The grid of a layer of two values: the vertical value up, the horizontal one to the right, each cell named by its two classes."""
    n = int(b["n"])
    cells, items = b["cells"], b.get("items") or []
    rows = []
    for j in reversed(range(n)):
        for i in range(n):
            k = j * n + i
            lab = items[k]["label"] if k < len(items) else ""
            rows.append(f'<span class="gm-bv-c" style="background:{cells[j][i]["fill"]}{cell_strength(cells[j][i])}" title="{esc(lab)}"></span>')
    x, y = b.get("x") or {}, b.get("y") or {}
    xt, yt = list(x.get("ticks") or []), list(y.get("ticks") or [])
    out = (f'<div class="gm-bv" role="img" aria-label="Bivariate key: {esc(x.get("title") or "x")} increases to the right, {esc(y.get("title") or "y")} '
           f'increases upward, {n} classes each">'
           f'<div class="gm-bv-yt">&uarr; {esc(y.get("title") or "")}</div>'
           f'<div class="gm-bv-body"><div class="gm-bv-yl"><span>{esc(yt[-1] if yt else "")}</span><span>{esc(yt[0] if yt else "")}</span></div>'
           f'<div class="gm-bv-g" style="grid-template-columns:repeat({n},18px)">{"".join(rows)}</div></div>'
           f'<div class="gm-bv-xl"><span>{esc(xt[0] if xt else "")}</span><span>{esc(xt[-1] if xt else "")}</span></div>'
           f'<div class="gm-bv-xt">{esc(x.get("title") or "")} &rarr;</div></div>')
    nd = b.get("nodata")
    if nd:
        out += f'<ul><li>{swatch({"kind": "classes", "layer": b.get("layer")}, nd, t)}<span class="gm-lb">{esc(nd["label"])}</span></li></ul>'
    return out


# ------------------------------------------------------------------------------------------------------------- the Legend tab
def ramp_bar(b: dict) -> str:
    """The bar of a scale without steps, in the Legend tab and in a phone's small key."""
    stops, full = b["stops"], b.get("alpha_full_at")
    grad = ",".join(f"{c} {100 * i / (len(stops) - 1):.1f}%" for i, c in enumerate(stops))
    op = float(b.get("opacity", 1.0)) * float(b.get("key_opacity", 1.0) or 1.0)
    fade = f";-webkit-mask-image:linear-gradient(to right,transparent,black {100 * float(full):.0f}%);mask-image:linear-gradient(to right,transparent,black {100 * float(full):.0f}%)" if full else ""
    return f'<div class="gm-ramp-bar" style="background:linear-gradient(to right,{grad});opacity:{op:g}{fade}"></div>'


def block_html(b: dict, t: dict) -> str:
    title = f'<h3>{esc(b["title"])}</h3>' if b.get("title") else ""
    said = str(b.get("note") or "")
    if b.get("zoomed"):                              # page.js writes the line that fits the zoom; it shows only while the layer is out of range
        said = said[len(ZOOM_NOTE):].strip() if said.startswith(ZOOM_NOTE) else said
    note = f'<p class="gm-note">{esc(said)}</p>' if said else ""
    if b.get("zoomed"):
        note = f'<p class="gm-note gm-zoomnote">{ZOOM_NOTE}</p>{note}'
    cont = ' data-continues="1"' if b.get("continues") else ""      # drawn close under the block it continues
    turns = " gm-turns" if b.get("zoomed") and title else ""        # folded to its title while the page's zoom leaves the layer out
    head = f'<section class="gm-lg{turns}" data-legend-for="{esc(b["layer"])}"{cont}>{title}'
    if b["kind"] == "ramp":
        labs = "".join(f'<span class="gm-ramp-lb" style="left:{100 * float(it["pos"]):.1f}%">{esc(it["label"])}</span>' for it in b["items"])
        return (head + f'<div class="gm-ramp" role="img" aria-label="{esc(b.get("title") or "")}: {esc(b["items"][0]["label"])} to {esc(b["items"][-1]["label"])}">'
                f'{ramp_bar(b)}<div class="gm-ramp-lbs">{labs}</div></div>{note}</section>')
    if b["kind"] == "image":                         # the service's own legend picture
        imgs = "".join(f'<img class="gm-lg-img" alt="Legend from the service" src="{it["href"]}">' for it in b["items"])
        return head + imgs + note + "</section>"
    if b["kind"] == "bivariate" and b.get("cells"):
        grid, dim = bivariate_html(b, t), float(b.get("key_opacity", 1.0) or 1.0)
        return head + (f'<div style="opacity:{dim:g}">{grid}</div>' if dim < 1 else grid) + note + "</section>"
    if b.get("same_as"):                             # two layers of one set of classes: the second keeps its title and its eye
        return f'{head}<p class="gm-note">Same colors as {esc(b["same_as"])}.</p>{note}</section>'
    mode = lg.counts_mode(b)
    most = max((int(it.get("count") or 0) for it in b["items"]), default=0) or 1

    def count(it):
        if not mode or it.get("count") is None:
            return ""
        bar = f'<span class="gm-ct-bar" style="width:{round(36 * int(it["count"]) / most)}px"></span>' if mode == "bars" else ""
        return f'<span class="gm-ct">{bar}{esc(lg.count_text(it))}</span>'
    heads = lg.group_heading_at(b)
    rows = "".join((f'<li class="gm-lg-group">{esc(heads[i])}</li>' if i in heads else "") + f'<li>{swatch(b, it, t)}<span class="gm-lb">{esc(it["label"])}</span>{count(it)}</li>'
                   for i, it in enumerate(b["items"]))
    return f'{head}<ul>{rows}</ul>{note}</section>'


# ------------------------------------------------------------------------------------------------------------- the phone key
def cut_label(s: str, most: int = LABEL_CHARS) -> str:
    """A label that is cut ends at a word."""
    if len(s) <= most:
        return s
    cut = s[:most - 1]
    sp = cut.rfind(" ")
    return (cut[:sp] if sp > most // 2 else cut).rstrip(" ,;:-") + "\u2026"


def _large(b: dict) -> str:
    """The one row of a key that is no list: a scale as its bar, named at its ends; a picture or a key of two measures by where it is."""
    ends = [str(it["label"]) for it in b.get("items") or [] if isinstance(it, dict) and it.get("label")]
    if b.get("kind") != "ramp" or not b.get("stops") or not ends:
        return f'<li data-mk><span>{IN_LEGEND}</span></li>'
    return (f'<li data-mk class="gm-mk-ramp">{ramp_bar(b)}<span class="gm-mk-ends"><span>{esc(cut_label(ends[0]))}</span>'
            + (f'<span>{esc(cut_label(ends[-1]))}</span>' if len(ends) > 1 else "") + "</span></li>")


CLUSTERED = "A circle with a number is a group of nearby points"


def clustered_note(b: dict, mix: str) -> str:
    """A key block's note with what a numbered circle is."""
    return (f"{b['note']} " if b.get("note") else "") + CLUSTERED + "; zoom in or click it to see them." + mix


def in_small_key(note) -> bool:
    """Whether a layer's note belongs in a phone's small key too: what its sizes show, or, in a few words, what it leaves out."""
    return cg.is_size_note(note) or bool(PART_ONLY.search(str(note or ""))) and len(str(note)) <= NOTE_CHARS


def minikey_html(blocks, totals: dict | None, defs: list | None, t: dict) -> str:
    """The keys of the data layers, small, in the map's corner on a phone while the sheet is at its peek and the Legend tab hidden under it:
    every layer's block with all its rows, two layers of the same classes and colours as one block under both names. Which blocks and how many
    rows show is the page's to say as the reader and the chapters switch layers (page.js, miniKey): at most PHONE_ROWS rows, the first
    layer's classes never cut up to PHONE_CLASSES, two short sets whole up to PHONE_ROWS_ALL, a row for each layer, the rest counted.
    5.29.0 (issues 28-49, 64-53): a scale that does not fit is a strip of all its steps, so the highest class is never the one left out. With no
    script there is no peek and no small key. A key that is no list (a scale without steps, a picture, two measures) has one row (_large)."""
    joined: list = []
    for b in blocks or []:
        if not isinstance(b, dict):
            continue
        if b.get("kind") not in LISTS:
            if b.get("layer") and b.get("title"):
                joined.append(([b], None, None))
            continue
        items = [it for it in b.get("items") or [] if isinstance(it, dict) and it.get("label")]
        if not items:
            continue
        sig = json.dumps([{k: v for k, v in it.items() if k not in ("count", "n")} for it in items], sort_keys=True, default=str)
        same = next((j for j in joined if j[2] == sig and len(items) > 1 and b.get("title") and j[0][0].get("title") and b.get("kind") == j[0][0].get("kind")), None)
        if same:
            same[0].append(b)
        else:
            joined.append(([b], items, sig))
    if not joined:
        return ""
    joined.sort(key=lambda j: j[1] is None and j[0][0].get("kind") != "ramp")      # what only names its place comes after the keys that are read here
    by_id = {str(d.get("id")): d for d in defs or []}

    def count(b) -> str:
        n = (totals or {}).get(b.get("layer"))
        return f' <span class="gm-mk-n">{n:,}</span>' if n is not None else ""

    parts = []
    for bs, items, _ in joined:
        b = bs[0]
        if items is None:
            parts.append(f'<div data-kind="{esc(str(b["kind"]))}"><p class="gm-mk-t" data-mk-layer="{esc(str(b["layer"]))}">{esc(cut_label(str(b["title"]), TITLE_CHARS))}</p><ul>{_large(b)}</ul></div>')
            continue
        one = len(items) == 1 and (not b.get("title") or str(items[0].get("label")) == str(b.get("title")))
        late = '<span class="gm-mk-z" hidden> (zoom in)</span>' if one and (by_id.get(str(b.get("layer"))) or {}).get("zoomRange") else ""
        rows = "".join(f'<li data-mk>{swatch(b, it, t)}<span>{esc(cut_label(str(it["label"])))}{late}</span>{count(b) if one else ""}</li>' for it in items)
        if len(items) > 1:
            rows += '<li class="gm-mk-more" hidden><span></span></li>'
        steps = [it for it in items if not it.get("nodata") and not it.get("extra") and not it.get("dot")]
        if b.get("kind") == "classes" and len(steps) >= RAMP_STEPS:         # a scale with no room for its rows: every step side by side, named at its ends
            strip = ld.strip_svg(b, steps, t, PX_PER_MM, cls="gm-mk-strip").replace("<svg ", '<svg preserveAspectRatio="none" ', 1)
            rows += (f'<li class="gm-mk-ramp" hidden>{strip}'
                     f'<span class="gm-mk-ends"><span>{esc(cut_label(str(steps[0]["label"])))}</span><span>{esc(cut_label(str(steps[-1]["label"])))}</span></span></li>')
        ids = "" if any(x.get("title") for x in bs) and not one else f' data-mk-layer="{esc(str(b.get("layer") or ""))}"'
        heads = "".join(f'<p class="gm-mk-t" data-mk-layer="{esc(str(x.get("layer") or ""))}">{esc(cut_label(str(x["title"]), TITLE_CHARS))}{count(x)}</p>' for x in bs if x.get("title")) if not ids else ""
        size = "".join(f'<p class="gm-mk-s">{esc(str(x["note"]))}</p>' for x in bs if in_small_key(x.get("note")))
        if any(CLUSTERED in str(x.get("note") or "") for x in bs):
            size += '<p class="gm-mk-s" data-mk-near>A number counts nearby points</p>'
        parts.append(f'<div data-kind="{esc(str(b["kind"]))}">{heads}<ul{ids}>{rows}</ul>{size}</div>')
    return (f'<div class="gm-minikey" aria-hidden="true" data-rows="{PHONE_ROWS}" data-classes="{PHONE_CLASSES}" data-all="{PHONE_ROWS_ALL}">'
            + "".join(parts) + "</div>\n")


# ------------------------------------------------------------------------------------------------------------- totals
def present(layers, collections: dict, timed) -> dict:
    """{layer: {class index: the periods that hold it}} of the layers a time slider steps through. A category that is not on the map at a
    period keeps its row, greyed; a numeric scale keeps all its steps, as on a sheet."""
    out = {}
    for l in layers:
        if l.id not in timed or getattr(l.cls, "kind", "") != "categorical":
            continue
        at: dict = {str(i): set() for i in range(l.cls.k)}
        of = {str(name): str(i) for i, name in enumerate(l.cls.labels)}
        for f in (collections.get(l.id) or {}).get("features") or []:
            p = f["properties"]
            if str(p.get("_k")) in of and p.get("_t", -1) >= 0:
                at[of[str(p["_k"])]].add(int(p["_t"]))
        out[l.id] = {i: sorted(v) for i, v in at.items()}
    return out


def totals_of(plan, defs, counts: dict, spec) -> dict:
    """{layer id: count} when the page shows totals (totals_html), else {}."""
    if not totals_html(plan, defs, counts, spec):
        return {}
    return {d["id"]: int(counts[d["id"]]) for d in defs if isinstance(d, dict) and d.get("id") in counts and not d.get("context")}


def totals_html(plan, defs, counts: dict, spec) -> str:
    """`webmap.totals: auto` (on when two or more data layers are drawn and the message compares them) heads the Legend tab with each layer's
    count; true always, false never. On auto only point and line layers are totalled: a count of the areas a choropleth shades means nothing
    to the reader. `counts` is {layer id: features on the page}."""
    asked = (spec.get("webmap") or {}).get("totals", "auto")
    if asked is False:
        return ""
    kinds = ("point", "polygon", "line") if asked is True else ("point", "line")
    data = [d for d in defs if isinstance(d, dict) and not d.get("context") and d.get("kind") in kinds
            and d.get("id") in counts and d.get("role") not in ("hillshade", "contour", "raster")]
    if not data or (len(data) < 2 and asked is not True):
        return ""
    if asked is not True and not COMPARE_WORDS.search(str(spec.get("message") or "")):
        return ""
    if asked is not True and len({int(counts[d["id"]]) for d in data}) == 1:
        return ""                                    # the same places twice, coloured by two fields: one number under two names
    cells = []
    for d in data:
        nm = d.get("name") or d.get("title") or d["id"]
        # 5.29.0 (first pass 68-14): 861 over "Departures, 8 in the morning" was read as departures; it is the places they are counted at
        if d.get("valued"):
            nm = f"{'lines' if d.get('kind') == 'line' else 'places'}: {nm}"
        cells.append(f'<div class="gm-tot"><span class="gm-tot-n">{int(counts[d["id"]]):,}</span><span class="gm-tot-l">{esc(str(nm))}</span></div>')
    return f'<div class="gm-totals" role="group" aria-label="Totals">{"".join(cells)}</div>'


# ------------------------------------------------------------------------------------------------------------- the saved picture
def export_legend(blocks: list[dict], t: dict) -> list[dict]:
    """The key as plain data for the picture a reader saves: each row its label and its swatch, a small SVG with its size in CSS pixels."""
    out = []
    for b in blocks:
        kind, items = b["kind"], []
        if not b.get("same_as"):
            for it in b.get("items") or []:
                row = {k: it[k] for k in ("label", "pos", "href") if it.get(k) is not None}
                if kind in LISTS:
                    w, h = ld.swatch_size(b, it)
                    row.update(sw=ld.swatch_svg(b, it, t, PX_PER_MM, ns=True), w=round(w * PX_PER_MM, 1), h=round(h * PX_PER_MM, 1))
                items.append(row)
        row = {"layer": b.get("layer"), "title": b.get("title"), "kind": kind, "items": items, "stops": b.get("stops"), "note": b.get("note")}
        if b.get("same_as"):
            row["same_as"] = b["same_as"]
        op = float(b.get("opacity") or 1.0) * float(b.get("key_opacity") or 1.0)
        if op < 1 and kind not in LISTS:
            row["opacity"] = round(op, 3)
        if kind == "bivariate" and b.get("cells"):   # the grid, not the list of its cells
            row.update(n=int(b["n"]), cells=[[c["fill"] for c in r] for r in b["cells"]], x_title=(b.get("x") or {}).get("title"),
                       y_title=(b.get("y") or {}).get("title"), nodata=(b.get("nodata") or {}).get("fill"), nodata_label=(b.get("nodata") or {}).get("label"))
        out.append(row)
    return out
