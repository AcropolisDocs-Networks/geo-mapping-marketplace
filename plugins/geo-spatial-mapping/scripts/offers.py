"""offers: the sources a job is offered for a need, best first (specification 5.5 and 5.8, FF-3 and FF-4; class `source-choice`).

    frame_of(job)                    what the map shows, as a source is held against it: {geography, tier, bbox, countries}
    sheet(job, need)                 the theme's sources (themes.show) that can serve the map's frame, ranked, with `left_out`:
                                     [{id, title, why}] for those that cannot
    rank(job, need, candidates)      the same for a list of candidates: (the ones to offer, the ones left out)
    further(job, themes)             the intent's other themes to accept or decline, each with its sheet: only those with a source here
    unit_source(job, need)           the boundary a need's unit is drawn by ("by ZIP code"), from the country's profile
    coverage(entry_id, box)          the part of the map's land a source covers, 0 to 1; None where the entry does not say
    count(entry_id, box)             how many features a service holds in the box; None when it cannot be asked from here

What cannot serve the frame is left out first (resolve_needs.fits: another place, no data in this window, a window wider than one read takes);
the rest is in the resolver's order (resolve.sources: the need's words, the place, the scale; a part of the frame and a route that failed its
last check count against a source). With none left the list is shown as it is, each with the reason it `cannot`.
"""
from __future__ import annotations

import os

import brief_needs
import brief_place
import capability
import resolve
import resolve_needs
import themes


def _entries(ids) -> dict:
    import ref_library as rl
    want = set(ids)
    return {e["id"]: e for e in rl.all_entries("all") if e.get("id") in want}


def frame_of(job: dict) -> dict:
    box = brief_place.window_of(job)
    return {"geography": job.get("geography"), "tier": resolve_needs.tier_of_span(capability.metres_across(box) / 1000.0) if box else None, "bbox": box,
            "countries": brief_place.countries_of(job) if box else [], "named_lands": _named_lands(job)}


def coverage(entry_id: str, box, countries=()) -> float | None:
    c = capability.of(_entries([entry_id]).get(entry_id))
    return round(capability.share(c, box, on="land", countries=countries), 3) if box and c.declared else None


def count(entry_id: str, box) -> int | None:
    """One count request for a service entry with a shipped profile (the plugin's own door)."""
    if os.environ.get("GMAP_OFFLINE") == "1" or not box:
        return None
    try:
        import service_tools as st
        dl = (_entries([entry_id]).get(entry_id) or {}).get("delivery") or {}
        if dl.get("mode") != "service" or not dl.get("profile") or not dl.get("layer"):
            return None
        r = st.hits(profile=str(dl["profile"]), layer=str(dl["layer"]), protocol=str(dl.get("protocol") or "arcgis"), bbox=",".join(str(v) for v in box))
        return int(r["count"]) if r.get("ok") and r.get("count") is not None else None
    except Exception:  # noqa: BLE001 - a count is a help, never a reason to stop
        return None


def _surface(entry_id: str) -> str | None:
    """What an elevation source's heights are of, as its record says: an offer never calls a surface model bare earth."""
    import terrain_fetch as tf
    src = tf.source_for_entry(entry_id)
    return tf.surface_of(src) if src else None


def rank(job: dict, need: dict | None, cands: list[dict]) -> tuple[list[dict], list[dict]]:
    """(the candidates that can serve the map, best first; the ones left out, each with why)"""
    cands = [{**c, "surface": s} if (s := _surface(c["id"])) else c for c in cands]
    where = job.get("where") or {}
    theme = (need or {}).get("of") or (need or {}).get("theme")
    got = resolve.sources(theme, [need.get("asked_as"), (job.get("brief") or {}).get("message")] if need else [], cands, _entries(c["id"] for c in cands), frame_of(job),
                          area=(unit_source(job, need) or {}).get("id") if need else None, keys_ready=job.get("keys_ready"),
                          computer_linked=where.get("computer") == "linked" or not where.get("cloud"))
    keep = [c for c in got if not c.get("cannot")]
    return (keep, [{"id": c["id"], "title": c.get("title"), "why": c["cannot"]} for c in got if c.get("cannot")]) if keep else (got, [])


def _named_lands(job: dict) -> list[str]:
    """The countries a map of several is about, when its region names them; a box that merely touches a neighbour is not about it."""
    b = job.get("brief") or {}
    got = (b.get("region_resolved") or {}).get("countries") or []
    return list(got) if len(got) > 1 and not b.get("bbox") else []


def sheet(job: dict, need: dict, *, all_places: bool = False) -> dict:
    lands = _named_lands(job)
    s = themes.show(need.get("of") or need["theme"], job.get("geography"), (job.get("brief") or {}).get("audience"), countries=lands,
                    all_places=all_places or len(brief_place.countries_of(job)) > 1, asked=need.get("asked_as"), frame=brief_place.window_of(job))
    s["candidates"], s["left_out"] = rank(job, need, s["candidates"])
    own = [c for c in s["candidates"] if c.get("one_country")]
    if own:
        s["note"] = " ".join(x for x in (s.get("note"), f"{len(own)} services of one country each ({', '.join(c['one_country'] for c in own)}): take one, bring every country's "
                                         "file with gmap.py data file, and join them into one layer with a registered step (gmap.py data step --serves this need).") if x)
    return s


def unit_source(job: dict, need: dict) -> dict | None:
    """{unit, says, id, title}; None when the need names no unit."""
    import country_profile
    where = brief_needs.where_of(job.get("brief") or {})
    u = next((x for x in country_profile.units(where["cc"], where["areas"]) if x["unit"] == need.get("unit")), None) if need.get("unit") else None
    if u is None or u["boundary"] == "bundled":
        return None
    e = _entries([u["boundary"]]).get(u["boundary"])
    return {"unit": u["unit"], "says": u["says"], "id": e["id"], "title": e.get("title")} if e else None


FURTHER = slice(5)                            # the questions one sheet asks


def further(job: dict, names) -> dict[str, dict]:
    """{theme: its sheet} for the first themes of the intent the job does not need and has not answered. The cut comes before the answered ones are
    left out, so an answer brings no new question up; a theme with no source that can serve the map, or that suits another kind of place, is nothing
    to decide on."""
    have = {n.get("theme") for n in job.get("needs") or []}
    asked = {n.get("theme") for n in job.get("needs") or [] if not n.get("added")}      # an offer that was taken keeps its place in the cut too
    answered = {e["theme"] for e in job.get("enrich") or [] if e.get("answer")}
    where, out = brief_needs.where_of(job.get("brief") or {}), {}
    for t in [x for x in names or [] if x not in asked][FURTHER]:
        s = sheet(job, {"theme": t}) if t not in answered | have and brief_needs.suits(t, where) else None
        if s and s["candidates"] and not all(c.get("cannot") for c in s["candidates"]):
            out[t] = s
    return out
