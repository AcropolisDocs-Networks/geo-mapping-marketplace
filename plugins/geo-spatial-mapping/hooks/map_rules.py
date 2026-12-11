#!/usr/bin/env python3
"""Map rules digest (4.2.0): the standing rules, put in front of the session when a map is asked for, once a session.

Called by the `UserPromptSubmit` hook (hooks/credentials_reminder.py, the one entry for that event). The rules a map must keep were
written in the map-create skill and its modules, and a session read them in pieces: a test map's first map was drawn dark with no ask, though
"dark only when the person asks" stood in the reference and in the schema. When the person's message asks for a map, this adds the ten
lines of data/policy.yaml's `digest` to the model's context, so the rules arrive with the request and not after a search for them.

5.24.0 (spec one-contract W3; audits REC-17, BLD-20): the rules were given for "make a map" and not for the other deliverables, which keep
the same rules: an atlas, a video (time-lapse, camera tour, flythrough, events), slides, an export, a sheet, a story page or carousel, a
restyle. Each is asked for in its own words (ASKS), and the digest then ends with one line per kind asked for (at most three): the kind's
words and the road's command for it, both from the registry (data/deliverables.yaml, through hooks/hook_registry.py), read only when the
digest is given.

It acts once a session (the plugin's own hook log remembers it: a line `{"e": "digest"}`, never the message), prints nothing for any other
message, never blocks and reaches no network.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MAX_KIND_LINES = 3

# A request for a map, not the word map in passing ("map these columns", "a map function"): a making verb near the noun, a map of or for
# something, a map kind by name, a map series or series, or one of this plugin's own commands (5.24.0: map-export and map-run too, and an
# export of a video; the other kinds are asked for in their own words, ASKS below).
MAP_REQUEST = re.compile(
    r"(?:\b(?:make|build|create|draw|design|render|generate|produce|update|redo|rebuild|restyle|export|plot)\b[^.?!\n]{0,60}\bmaps?\b)"
    r"|(?:\bmaps?\s+(?:of|for|showing|that\s+shows?)\b)"
    r"|(?:\b(?:choropleth|isochrone|walkshed|viewshed|hexbin|heat\s?map|web\s?map|story\s?map|locator\s+map|site\s+map|coverage\s+map|transit\s+map"
    r"|cartogram)s?\b)"
    r"|(?:\bmap\s?(?:challenge|series)\b|\bmap\s+a\s+day\b)"
    r"|(?:\bexport\b[^.?!\n]{0,60}\b(?:video|mp4|gif|animation)\b)"
    r"|(?:/geo-spatial-mapping:(?:make|web|map-create|webmap-create|map-story|map-atlas|map-restyle|map-export|map-run|isochrone-map"
    r"|terrain-analysis))",
    re.I)

# 5.24.0 (W3; REC-17, BLD-20): how a person asks for each kind of deliverable other than the print map, by the registry's kind name. The
# words and the command each line says are the registry's; tests/test_release_5240_hooks.py holds every registry kind to an entry here.
ASKS = {
    "web": r"\binteractive\s+(?:web\s?)?(?:map|page)s?\b|\bweb\s?pages?\b",
    "cube": r"\bspace[\s-]?time\s+cubes?\b",
    "sheet": r"\bcomparison\s+sheets?\b|\bside[\s-]by[\s-]side\s+maps?\b|\bdiptych\b",
    "atlas": r"\batlas(?:es)?\b|\bsmall\s+multiples\b|\bone\s+map\s+(?:per|for\s+each)\b",
    "polyhedral": r"\bpolyhedral\b|\bdymaxion\b",
    "video.timelapse": r"\btime[\s-]?lapses?\b",
    "video.tour": r"\bcamera\s+tours?\b|\btour\s+videos?\b",
    "video.events": r"\bevents?\s+(?:video|animation)s?\b|\banimate\s+the\s+events\b",
    "video.heat": r"\bheat\s?(?:map\s+)?(?:video|animation)s?\b",
    "video.flythrough": r"\bfly[\s-]?(?:through|over)s?\b",
    "video.story": r"\bstory\s+videos?\b",
    "video.pen": r"\bpen\s+drawings?\b|\bdrawn\s+as\s+you\s+watch\b",
    "slides": r"\b(?:make|build|create|turn|put|add|export)\b[^.?!\n]{0,60}\bslides?\b|\bslide\s+decks?\b|\bpowerpoint\b|\bpptx\b",
    "story.page": r"\bstory\s?(?:map|page)s?\b|\btell\s+(?:the|a)\s+story\b|\bstory\s+in\s+\w+\s+beats\b",
    "story.carousel": r"\bcarousels?\b",
    "story.panels": r"\bpanel\s+sheets?\b|\bstory\s+panels?\b",
    "export.picture": r"\bexport\b[^.?!\n]{0,60}\b(?:pdf|png|svg|dpi|poster|print|template|size)\b|\b\d{2,4}\s?dpi\b",
    "export.data": r"\b(?:export|package|hand\s+over)\b[^.?!\n]{0,60}\b(?:kmz|geopackage|gpkg|pmtiles|qgis|geopdf|data\s+package)\b"
                   r"|\bdata\s+(?:export|package)\b",
}
ASKS_RX = {k: re.compile(v, re.I) for k, v in ASKS.items()}
RESTYLE = re.compile(r"\brestyle\b|\brecolou?r\b|/geo-spatial-mapping:map-restyle\b", re.I)


def kinds_asked(text: str) -> list[str]:
    """The registry kinds the message asks for, in the order of ASKS (the print map is the digest itself and is never listed)."""
    return [k for k, rx in ASKS_RX.items() if rx.search(text or "")]


def wanted(text: str) -> bool:
    return bool(text) and bool(MAP_REQUEST.search(text) or RESTYLE.search(text) or kinds_asked(text))


def _a(words: str) -> str:
    return ("An " if words[:1].lower() in "aeiou" else "A ") + words


def kind_lines(text: str, cwd=None) -> list[str]:
    """One line per kind the message asks for: its words and the road's command, from the registry. [] when it asks for a plain map."""
    asked = kinds_asked(text)
    out: list[str] = []
    if asked:
        try:
            import sys
            here = str(Path(__file__).resolve().parent)
            if here not in sys.path:
                sys.path.insert(0, here)
            import hook_registry
            d = hook_registry.deliver(cwd)
            for name in asked:
                k = d.kinds().get(name)
                if k is None:
                    continue
                cmd = hook_registry.road_command(name, k)
                graded = d.applies(name, "grade")
                if k.get("road") == "make":
                    how = "made from the job's built map with" if k.get("command") else "made by its pipeline from the job's map and recorded with"
                    tail = f"then gmap.py grade --of {name} and review" if graded else "then gmap.py review"
                    out.append(f"- {_a(str(k.get('words') or name))} keeps the same rules: {how} {cmd}, {tail}.")
                else:
                    out.append(f"- {_a(str(k.get('words') or name))} keeps the same rules and road, built with {cmd}, then gmap.py grade and review.")
        except Exception:                                # noqa: BLE001 - no registry here: the rules alone still go out
            out = []
    if RESTYLE.search(text or ""):
        out.append("- A restyle keeps the same rules: on the road, gmap.py set KEY=VALUE --asked \"the person's words\", then gmap.py build "
                   "and gmap.py grade (map_restyle.py is for a map off the road).")
    return out[:MAX_KIND_LINES]


def digest_text(text: str | None = None, cwd=None) -> str | None:
    try:
        import yaml
        doc = yaml.safe_load((ROOT / "data" / "policy.yaml").read_text(encoding="utf-8")) or {}
    except Exception:                                    # noqa: BLE001 - no PyYAML or no file: say nothing
        return None
    lines = [str(x) for x in (doc.get("digest") or [])][:12]
    if not lines:
        return None
    return "\n".join(lines + kind_lines(text or "", cwd))


def already(event: dict) -> bool:
    """True when this session's hook log already holds a digest line."""
    try:
        import hook_log
        p = hook_log.log_path(str(event.get("session_id") or ""), event.get("cwd"))
        if p is None or not p.is_file():
            return False
        with open(p, encoding="utf-8") as fh:
            return any('"e":"digest"' in ln for ln in fh)
    except Exception:                                    # noqa: BLE001
        return False


def decide(event: dict) -> str | None:
    """The digest to add for this message, or None. Records that it was given."""
    prompt = str(event.get("prompt") or "")
    if not wanted(prompt) or already(event):
        return None
    text = digest_text(prompt, event.get("cwd"))
    if not text:
        return None
    try:
        import hook_log
        hook_log.append(event, {"e": "digest"})
    except Exception:                                    # noqa: BLE001
        pass
    return text


if __name__ == "__main__":                               # a check by hand: echo '{"prompt": "make a map of Tempe"}' | python3 map_rules.py
    import sys
    try:
        ev = json.loads(sys.stdin.read() or "{}")
    except ValueError:
        ev = {}
    print(decide(ev if isinstance(ev, dict) else {}) or "")
