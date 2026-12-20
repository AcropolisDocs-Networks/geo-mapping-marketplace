#!/usr/bin/env python3
"""intent_needs: the data needs an intent brings to a brief (5.22.0).

An intent file (data/intents/<name>.yaml) names `needs` (always taken), `needs_if` (a theme taken only when the brief's own words name it:
the message, the title and the needs the person named) and `needs_default` (taken when no `needs_if` theme was). A bike-shed brief under
the access intent was given a roads need and a protected-land need (WDPA, restricted) that a router does not use (run day 6, item 18); a
power grid map under the network intent was given a roads need (run days 4 and 5); an imagery map takes land cover, a satellite picture or
night lights by what the brief says (run day 7, item 19). Standard library only.
"""
from __future__ import annotations

import re


def _text(*parts) -> str:
    return " " + re.sub(r"[^a-z0-9]+", " ", " ".join(str(p or "") for p in parts).lower()).strip() + " "


def names(words: list, text: str) -> str | None:
    """The first of `words` found whole in `text` (as _text spells it), else None."""
    for w in words or []:
        w_ = " " + re.sub(r"[^a-z0-9]+", " ", str(w).lower()).strip() + " "
        if w_.strip() and w_ in text:
            return str(w)
    return None


def needs_for(idoc: dict, *words) -> tuple[list[str], list[dict]]:
    """(the intent's needs for a brief whose words are `words`, what was decided for each conditional need: [{theme, taken, why}])."""
    text = _text(*words)
    out = [str(t) for t in idoc.get("needs") or []]
    said = []
    for theme, ws in (idoc.get("needs_if") or {}).items():
        hit = names(list(ws or []), text)
        if hit:
            if theme not in out:
                out.append(str(theme))
            said.append({"theme": str(theme), "taken": True, "why": f"the brief says '{hit}'"})
        else:
            said.append({"theme": str(theme), "taken": False, "why": "the brief names nothing it is for"})
    for theme, before in (idoc.get("needs_if_year_before") or {}).items():     # 5.23.3 (run day 9, item 26): "in 1500", "323 BC"
        yr = next((int(m.group(1)) for m in re.finditer(r" (?:in|by|from|to|until|till|before|after|since|circa|c|around|about|year) (\d{3,4})(?= (?!(?:m|mm|cm|km|km2|mi|ft|in|kg|t|tons|percent|per|times|days|hours|minutes|min|mph|kph|kmh|degrees|c|f|mb|gb|kw|mw|"
                                                         r"years|people|sites|homes|towns|stations|stops) ))", text)  # 5.25.13 (59-3): "about 215 mm" read as the year 215
                   if int(m.group(1)) < int(before)), None)
        bc = re.search(r" \d{1,4} (bc|bce) ", text)
        if (yr is not None or bc) and theme not in out:
            out.append(str(theme))
            said = [s for s in said if s["theme"] != theme]
            said.append({"theme": str(theme), "taken": True, "why": f"the brief names the year {yr if yr is not None else bc.group(0).strip()}"})
    if (idoc.get("needs_if") or idoc.get("needs_if_year_before")) and not any(s["taken"] for s in said):
        for theme in idoc.get("needs_default") or []:
            if theme not in out:
                out.append(str(theme))
                said.append({"theme": str(theme), "taken": True, "why": "the intent's default: the brief names no other kind"})
    return out, said
