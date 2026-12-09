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
    if idoc.get("needs_if") and not any(s["taken"] for s in said):
        for theme in idoc.get("needs_default") or []:
            if theme not in out:
                out.append(str(theme))
                said.append({"theme": str(theme), "taken": True, "why": "the intent's default: the brief names no other kind"})
    return out, said
