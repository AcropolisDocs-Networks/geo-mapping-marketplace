"""display.decisions: what the build read or left out in place of what was asked, each with its reason (specification 5.1 and 5.8, FF-2).

    {status, asked, served, why, part, layer}

    status    fallback: another source than the one asked for was read; the map credits the one read (MAP-INV-903)
              degraded: the map does not draw what was asked for; `served` is null
    asked     {source, title, holders}: a library entry's id, or the words of the ask
    served    the same of what was read
    part      relief | ground | layer

A reader that replaces a source says it in its record (`fallback_from`, `fallback_why`), and the part drawn from that record carries it here:

    read_from(layer, record)        a layer credited to what was read for it
    replaced(plan)                  the rows of what this plan draws, read from the records of its grounds and layers
    missing(plan, part, why, ...)   a part asked for and not drawn (`plan.decisions`); False when it was said before
    of_plan(plan)                   both, for the display record
    ground(plan, notes, tiles)      the ground a print asked for and did not get
    pairs(plan)                     [{layer, part, asked, served}] of every source a MapSpec names and the build read: what MAP-INV-903 compares
    words(row)                      one line for the build's summary and the ledger
"""
from __future__ import annotations

import gmap_common as gc

from display import credits as ledger


def _entry(eid) -> dict:
    import ref_library as rl
    return next((e for e in rl.all_entries("all") if e.get("id") == eid), {}) if str(eid or "").startswith(("ref.", "user.")) else {}


def source(eid) -> dict:
    """A source as a row names it: its id, its title and the holders its credit names (their ids in the ledger)."""
    e = _entry(eid)
    out = {"source": str(eid), "title": e.get("title"), "holders": list(dict.fromkeys(c.party for c in ledger.entry_claims(e, kind="data") if c.name)) if e else []}
    return {k: v for k, v in out.items() if v}


def served_entry(rec: dict | None) -> dict | None:
    """The library entry a read came from (of a mosaic: its first source)."""
    ids = [(rec or {}).get("entry"), *(s.get("entry") for s in _sources(rec))]
    return next((e for e in (_entry(i) for i in ids if i) if e), None)


def _sources(rec: dict | None) -> list[dict]:
    return [s for s in (rec or {}).get("sources") or [] if isinstance(s, dict) and s.get("entry")]


def read_from(l, rec: dict | None) -> None:
    """A layer is credited to what was read for it: to the source served where another was asked for (the words its MapSpec holds are then those of
    a source that is not on the map), and to every other source of a mosaic beside its own, in the words of the read (`credit_as_read`): a
    notice names the product and the day, which the library's own wording cannot know."""
    prov = dict(l.spec.get("provenance") or {})
    if (rec or {}).get("fallback_from"):
        l.entry, prov = served_entry(rec) or l.entry, {}
        l.raster = {**(l.raster or {}), "fallback_from": rec["fallback_from"], "fallback_why": rec.get("fallback_why")}
    others = {s["entry"]: s.get("attribution") for s in _sources(rec) if s["entry"] != (l.entry or {}).get("id")}
    if others and not isinstance(prov.get("derived_from"), str):
        prov["derived_from"] = list(dict.fromkeys([*(prov.get("derived_from") or []), *others]))
        prov["credit_as_read"] = {k: v for k, v in others.items() if v}
    if prov != (l.spec.get("provenance") or {}):
        l.spec = {**l.spec, "provenance": prov}


def _drawn(plan):
    """(part, the layer's id, the record of the read, [the ids of what it was read from]) of everything on the map that came from a source."""
    for b in [*(getattr(plan, "basemap", None) or []), *(getattr(plan, "detail_basemap", None) or [])]:
        rec = b.get("record") or {}
        read = {**rec, **(rec.get("terrain") or {})}
        yield ("relief" if b.get("kind") == "hillshade" else "ground", str(b.get("layer_id") or b.get("kind")), read,
               [e.get("id") for e in (b.get("entry") or {}, *(b.get("extra_entries") or [])) if e.get("id")])
    for l in getattr(plan, "layers", None) or []:
        prov = getattr(l, "provenance", None) or {}
        read = {**(getattr(l, "raster", None) or {}), **prov}
        yield "layer", str(l.id), read, [x for x in (prov.get("library_ref"), (getattr(l, "entry", None) or {}).get("id")) if x][:1]


def replaced(plan) -> list[dict]:
    out = []
    for part, layer, rec, served in _drawn(plan):
        if rec.get("fallback_from"):
            row = {"status": "fallback", "asked": source(rec["fallback_from"]), "served": source(served[0]) if served else {"source": str(rec.get("source") or "")},
                   "why": str(rec.get("fallback_why") or "it could not serve this map"), "part": part, "layer": layer}
            if row not in out:
                out.append(row)
    return out


def missing(plan, part: str, why: str, *, asked: str | None = None, layer: str | None = None) -> bool:
    row = {"status": "degraded", "asked": source(asked or part), "served": None, "why": why, "part": part, **({"layer": layer} if layer else {})}
    if row in plan.decisions:
        return False
    plan.decisions.append(row)
    return True


def of_plan(plan) -> list[dict]:
    return replaced(plan) + list(getattr(plan, "decisions", None) or [])


def pairs(plan) -> list[dict]:
    """Of the MapSpec's layers from the library and its named elevation source: the source asked and the sources read."""
    import terrain_fetch as tf
    spec = getattr(plan, "spec", None) or {}
    asked = {str(ly.get("id")): (ly.get("source") or {}).get("id") for ly in spec.get("layers") or [] if isinstance(ly, dict) and isinstance(ly.get("source"), dict)
             and str((ly.get("source") or {}).get("id") or "").startswith(("ref.", "user."))}
    named = str((spec.get("terrain") or {}).get("source") or "auto").lower() if isinstance(spec.get("terrain"), dict) else "auto"
    if named != "auto" and named in tf.SOURCE_NAMES:
        asked["terrain"] = tf.source_info(named).get("entry")
    out = []
    for part, layer, _rec, served in _drawn(plan):
        if asked.get(layer) and served:
            out.append({"layer": layer, "part": part, "asked": asked[layer], "served": list(dict.fromkeys(served))})
    return out


def words(row: dict) -> str:
    def name(s):
        return (s or {}).get("title") or (s or {}).get("source") or "nothing"
    if row["status"] == "degraded":
        return f"{row['part']} missing: {row['why']}"
    return gc.cut(f"fallback: {row['part']} from {name(row['served'])}, not {name(row['asked'])}: {row['why']}", 260)


INSTEAD = "; drawing the bundled "                          # how every reader of a ground says it could not serve and the bundled one is drawn


def ground(plan, notes: list[str], tiles: bool) -> None:
    """The ground a print asked for (a tile basemap, a vector tile file) or its scale calls for, where the bundled one or a coarser one is drawn."""
    bm = (getattr(plan, "spec", None) or {}).get("basemap") or {}
    prov, file = str(bm.get("provider") or "none"), str(bm.get("source") or "")
    drawn = [b for b in plan.basemap if (b.get("entry") or {}).get("id")]
    why = next((n.split(INSTEAD)[0] for n in [*notes, *plan.notes] if INSTEAD in n), None)
    chosen = plan.crs_info.get("ground_provider") or {}
    late = next((k for k in chosen.get("skipped") or [] if k.get("missing") and _finer(k["provider"], chosen.get("provider"))), None)
    if tiles and prov not in ("none", "bundled") and why:
        import tile_registry
        asked = tile_registry.PROVIDER_IDS.get(prov, prov)
    elif tiles and file and why:
        asked = file.split(":", 1)[-1].replace("\\", "/").rsplit("/", 1)[-1]
    elif late and (plan.crs_info.get("ground_detail") or {}).get("missing"):
        asked, why = _provider_entry(late["provider"]), "the detailed ground of this window is not kept here yet (ground_detail.py prepare reads it)"
    else:
        return
    if drawn:
        plan.decisions.append({"status": "fallback", "asked": source(asked), "served": source(drawn[0]["entry"]["id"]), "why": why, "part": "ground"})
    else:
        missing(plan, "ground", why, asked=asked)


def _provider(pid) -> dict:
    import ground_detail
    return next((p for p in ground_detail.providers() if p.get("id") == pid), {})


def _finer(pid, other) -> bool:
    """A ground provider made for larger scales than the other: one of the same scales in its place is no loss."""
    a, b = _provider(pid).get("max_denominator"), _provider(other).get("max_denominator")
    return bool(a) and (not b or a < b)


def _provider_entry(pid: str) -> str:
    return str(((_provider(pid).get("entries") or []) + [pid])[0])
