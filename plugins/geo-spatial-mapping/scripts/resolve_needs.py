#!/usr/bin/env python3
"""resolve_needs: which theme a need's words mean, and which of its sources come first for a frame (specification 5.5, RS-1, RS-2 and RS-4).

    need("households with no internet")                  broadband
    need("median age by ZIP code", country="US")          income-demographics, asked for by the ZIP code area
    need("petrol stations")                               not sure: the three nearest themes, never the railway's stations
    asked_in("Hail and tornadoes hit Oklahoma in May")    the themes a whole sentence speaks of
    tagged(entry)   fits(entry, frame)                    what a library entry's tags say of it, and whether it can serve a frame (capability.fits)
    rank(candidates, entries, frame, asked)               a theme's sources in the order to take them, each with its score and why

How a need is read. Its words are folded and stemmed, the places and the unit ("by county") are taken out, and each word weighs what it is
worth: a rare word much, a word of measure or size little (`modifiers` in library/themes.yaml). A theme's claim is the share of that weight its
own phrases cover; a word nobody knows weighs most, so a need the library does not hold is left open. Words of the past ("old", "medieval")
turn a thing into the theme that holds it as it was (`past_of`).

The index is data/resolver-index.json, written when the package is built; where it is missing or older than the library it is made in memory.
Standard library and PyYAML only; no model and no network.
"""
from __future__ import annotations

import fnmatch
import functools
import hashlib
import json
import math
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import capability  # noqa: E402
import route_health  # noqa: E402
from resolve_text import alike, fold, tokens, words, years  # noqa: E402

THEMES_FILE = HERE.parent / "library" / "themes.yaml"
INDEX_FILE = HERE.parent / "data" / "resolver-index.json"
INDEX_SCHEMA = "resolver-index/1"
# the words that say a shape, not a subject, and the kind of layer each names
KIND_WORDS = {"area": "area", "zone": "area", "boundary": "area", "extent": "area", "polygon": "area", "line": "line", "route": "line", "track": "line", "network": "line",
              "site": "point", "point": "point", "location": "point", "place": "point", "station": "point"}
LIGHT = {"area", "zone", "boundary", "line", "site", "point", "location", "place", "extent", "network", "polygon", "track"}
ENDINGS = (("ing", ""), ("ing", "e"), ("ed", ""), ("ed", "e"), ("al", ""), ("ment", ""), ("ation", "e"), ("ation", ""), ("graph", ""), ("graphy", ""))
TIERS = ("world", "national", "regional", "state", "metro", "local")


# ---------------------------------------------------------------------------------------------------------------- the index
def _phrases(name: str, th: dict) -> dict[str, list]:
    """The phrases of one theme as stemmed words, by how much they say: its own words, the words of its kinds, the words of its line."""
    own = {tuple(words(w)) for w in [name.replace("-", " "), *(th.get("words") or [])]}
    of_kind = {tuple(words(w)) for g in th.get("prefer") or [] for w in g.get("words") or []}
    groups = {"own": own - {()}, "kind": of_kind - own - {()}, "says": {(w,) for w in tokens(str(th.get("says") or ""))} - own - of_kind}
    return {k: [list(ph) for ph in sorted(v)] for k, v in groups.items()}


def digest(themes_file: Path | None = None) -> str:
    """What the index is made from: the themes file and the library's entry files, by name, size and content of the themes."""
    p = Path(themes_file or THEMES_FILE)
    h = hashlib.sha256(p.read_bytes())
    for f in sorted((p.parent / "entries").rglob("*.yaml")):
        h.update(f"{f.relative_to(p.parent)}:{f.stat().st_size}".encode())
    return h.hexdigest()[:16]


def build_index(doc: dict | None = None, entries: list[dict] | None = None) -> dict:
    """The words of every theme and entry, with how rare each word is among them."""
    if doc is None:
        import yaml
        doc = yaml.safe_load(THEMES_FILE.read_text(encoding="utf-8")) or {}
    if entries is None:
        import ref_library as rl
        entries = rl.all_entries("shipped")
    th = {n: _phrases(n, t) for n, t in (doc.get("themes") or {}).items()}
    ents = {}
    for e in entries:
        eid = str(e.get("id") or "")
        if e.get("status") != "active" or not eid.startswith("ref.") or re.match(r"^ref\.(map-type|template|palette|symbol-set|style)\.", eid):
            continue
        src = e.get("source") or {}
        text = " ".join(str(x) for x in (e.get("summary"), src.get("publisher"), src.get("product"), *((e.get("tags") or {}).get("domain") or [])) if x)
        ents[eid] = {"title": sorted(set(tokens(e.get("title") or ""))), "text": sorted(set(tokens(text))), "geography": tagged(e)["geography"]}
    df: dict[str, int] = {}
    docs = [{w for ph in t.values() for p in ph for w in p} for t in th.values()] + [set(e["title"]) | set(e["text"]) for e in ents.values()]
    for d in docs:
        for w in d:
            df[w] = df.get(w, 0) + 1
    n = len(docs)
    return {"schema": INDEX_SCHEMA, "digest": digest(), "documents": n, "themes": th, "entries": ents,
            "weight": {w: round(math.log((n + 1) / (c + 0.5)), 3) for w, c in sorted(df.items())}}


def write_index(root: Path) -> Path:
    """The index of the package at `root`, written when it is built (tools/build_edition.py)."""
    out = Path(root) / "data" / INDEX_FILE.name
    out.write_text(json.dumps(build_index(), ensure_ascii=False, separators=(",", ":"), sort_keys=True), encoding="utf-8")
    return out


@functools.lru_cache(maxsize=2)
def _index(stamp: str) -> dict:
    try:
        d = json.loads(INDEX_FILE.read_text(encoding="utf-8"))
        if d.get("schema") == INDEX_SCHEMA and d.get("digest") == stamp:
            return d
    except (OSError, ValueError):
        pass
    return build_index()


@functools.lru_cache(maxsize=1)
def _doc() -> dict:
    import yaml
    return yaml.safe_load(THEMES_FILE.read_text(encoding="utf-8")) or {}


def index() -> dict:
    return _index(digest())


@functools.lru_cache(maxsize=1)
def _modifiers() -> dict[str, frozenset]:
    """The words of `modifiers` in the themes file: `light` ones say how much or how many, `past` ones that a thing is asked for as it was."""
    m = _doc().get("modifiers") or {}
    return {k: frozenset(w for x in v for w in words(x)) for k, v in m.items()}


# ---------------------------------------------------------------------------------------------------------------- reading a need
@functools.lru_cache(maxsize=2)
def _subject_words(stamp: str) -> frozenset:
    return frozenset(tuple(ph) for t in _index(stamp)["themes"].values() for ph in t["own"] if len(ph) == 1)


def subject_words() -> frozenset:
    """The single words that are a theme's own ("rivers", "lakes"): what a map is of, not where it is."""
    return _subject_words(digest())


def _limit(name: str) -> float:
    import limits
    return limits.get(name)


def _known(w: str, weight: dict) -> str:
    """A word as the index spells it: itself, its plain form ("walking" is "walk"), or the one spelling nearest to it (a slip of a letter)."""
    if w in weight or not w.isascii() or w in LIGHT or any(w in m for m in _modifiers().values()):
        return w
    for end, plain in ENDINGS:
        if w.endswith(end) and len(w) - len(end) > 2 and w[: -len(end)] + plain in weight and w[: -len(end)] + plain not in _modifiers().get("light", ()):     # a rating is no rate
            return w[: -len(end)] + plain
    if len(w) >= 6:
        best = max(((alike(w, k), k) for k in weight if k[:1] == w[:1] and abs(len(k) - len(w)) <= 2), default=(0.0, w))
        if best[0] >= _limit("word_slip_alike"):
            return best[1]
    return w


def _weigh(w: str, idx: dict) -> float:
    unknown = math.log((idx["documents"] + 1) / 0.5)
    base = idx["weight"].get(w, unknown)
    return base * (0.25 if w in LIGHT or w in _modifiers().get("light", ()) else 1.0)


def _inside(phrase, have: list[str]) -> bool:
    """Whether a phrase stands in a run of words: its words in their order, with at most one other word between two of them."""
    at = -1
    for i, w in enumerate(phrase):
        nxt = next((j for j in range(at + 1, len(have)) if have[j] == w and (i == 0 or j - at <= 2)), None)
        if nxt is None and i == 0:
            return False
        if nxt is None:
            rest = have[have.index(phrase[0]) + 1:] if phrase[0] in have else []
            return bool(rest) and phrase[0] in rest and _inside(phrase, rest)
        at = nxt
    return True


def _claims(q: list[str], idx: dict) -> dict[str, dict]:
    """{theme: {share, exact, longest}}: the share of the words' weight each theme's phrases cover."""
    total = sum(_weigh(w, idx) for w in q) or 1.0
    out = {}
    for name, groups in idx["themes"].items():
        got: dict[str, float] = {}
        longest, exact = 0, False
        for group, worth in (("own", 1.0), ("kind", 1.0), ("says", 0.6)):
            for ph in groups[group]:
                if not _inside(ph, q) or all(w in LIGHT for w in ph) and len(q) > len(ph):
                    continue
                exact = exact or (group != "says" and list(ph) == q)
                longest = max(longest, len(ph) if group != "says" else 0)
                for w in ph:
                    got[w] = max(got.get(w, 0.0), worth)
        if got:
            out[name] = {"share": sum(_weigh(w, idx) * got.get(w, 0.0) for w in q) / total, "exact": exact, "longest": longest}
    return out


def _entry_claims(q: list[str], idx: dict, doc: dict, land: str | None = None) -> dict[str, float]:
    """What the entries' own titles add: a need whose words are a source's title speaks for the theme that source is in. With `land`, the sources
    that hold it ("world" the worldwide ones)."""
    total = sum(_weigh(w, idx) for w in q) or 1.0
    best: dict[str, float] = {}
    share = _limit("entry_title_share")
    for eid, e in idx["entries"].items():
        if land and not ("world" in e["geography"] if land == "world" else covers(e, land)):
            continue
        title, text = set(e["title"]), set(e["text"])
        s = sum(_weigh(w, idx) * (1.0 if w in title else 0.4 if w in text else 0.0) for w in q) / total
        if s >= share:
            best[eid] = s
    out: dict[str, float] = {}
    for name, th in (doc.get("themes") or {}).items():
        s = max((v for eid, v in best.items() if any(fnmatch.fnmatchcase(eid[4:], str(p)) for p in th.get("entries") or [])), default=0.0)
        if s:
            out[name] = s
    return out


def unit_of(text: str, country: str | None = None, areas=()) -> tuple[str | None, str]:
    """The unit values are asked by ("by county", "per ZIP code") from the country's profile, and the text without it."""
    import country_profile
    m = re.search(r"\b(?:by|per|for each|in each|for every|in every|at the)\s+(.+)$", str(text), re.I)
    if not m:
        return None, str(text)
    said = words(m.group(1))
    for u in country_profile.units(country, areas):
        for w in u["words"]:
            ph = words(w)
            if said[:len(ph)] == ph:
                rest = str(text)[: m.start()] + " " + " ".join(fold(m.group(1)).split()[len(ph):])
                return u["unit"], " ".join(rest.split())
    return None, str(text)


def unit_named(text: str, country: str | None = None, areas=()) -> str | None:
    """The unit whose own areas are what is asked for: "ZIP code areas", "metro area boundaries", "communes"."""
    import country_profile
    said = words(text)
    return next((u["unit"] for u in country_profile.units(country, areas) for w in u["words"] if _inside(words(w), said)), None)


def _content(text: str, idx: dict, places: bool = True, whole: bool = False) -> tuple[list[str], bool]:
    """The words of a need that say what it is of, and whether they speak of the past. What follows a colon only details it, but in a sentence
    (`whole`) every word counts."""
    t = str(text)
    if ":" in t and not whole and len(t.split(":", 1)[0].split()) <= 5:
        t = t.split(":", 1)[0]
    if places:
        import resolve_places as rp
        named = rp.mentions(t)
        for m in named:
            if fold(m["asked"]) != fold(t):
                t = re.sub(r"(?:\b(?:in|of|for|across|near|around|round)\s+(?:the\s+)?)?" + re.escape(m["asked"]), " ", t)
    past = _modifiers().get("past", frozenset())
    said_years = years(t)
    q = [w for w in tokens(t) if not re.fullmatch(r"1\d{3}|20\d{2}", w)]
    q = ["without" if w in _modifiers().get("without", ()) else _known(w, idx["weight"]) for w in q]
    q = [w for i, w in enumerate(q) if w not in q[:i]]
    return q, any(w in past for w in q) or any(y < _limit("past_year") for y in said_years)


def need(text: str, *, country: str | None = None, areas=(), places: bool = True) -> dict:
    """What a need's words mean: {sure, theme, confidence, unit, past, also} or, under the limit, {sure: False, near: [three nearest]}."""
    idx, doc = index(), _doc()
    asked = " ".join(str(text or "").split())

    def taken(theme: str, confidence: float = 1.0, unit: str | None = None, past: bool = False, also=()) -> dict:
        if unit is None and theme.startswith("boundaries-") and not past:
            unit = unit_named(asked, country, areas)
        return {"sure": True, "asked": asked, "theme": theme, "confidence": confidence, "unit": unit, "past": past, "also": list(also), "near": []}
    if asked in idx["themes"]:
        return {**taken(asked), "unit": None}
    own = [n for n, g in idx["themes"].items() if words(asked) in g["own"]]
    exact = own[0] if len(own) == 1 else None
    if exact and not set(words(asked)) & _modifiers().get("past", frozenset()):
        return taken(exact)
    unit, rest = unit_of(asked, country, areas)
    q, past = _content(rest, idx, places)
    if not q and unit:
        q, past = _content(asked, idx, places)
    claims = _claims(q, idx)
    turned = _past_theme(q, past, claims, idx, doc)
    if turned:
        claims[turned[0]] = {"share": turned[1], "exact": True, "longest": 9}
    for name, s in _entry_claims(q, idx, doc).items():
        # a source's title speaks for its theme a little less than the theme's own words do
        c = claims.setdefault(name, {"share": 0.0, "exact": False, "longest": 0})
        c["share"] = max(c["share"], 0.75 * s)
    # of two themes that hold the words, the one whose sources there are named so: urban areas are a census unit in one country, ground elsewhere
    here = _entry_claims(q, idx, doc, (country or "world").lower())
    order = sorted(claims.items(), key=lambda kv: (-round(kv[1]["share"], 2), not kv[1]["exact"], -round(here.get(kv[0], 0.0), 1), -kv[1]["longest"], list(idx["themes"]).index(kv[0])))
    near = [{"theme": n, "says": (doc["themes"].get(n) or {}).get("says"), "confidence": round(c["share"], 3)} for n, c in order[:4]]
    if not order or order[0][1]["share"] < _limit("need_confidence"):
        return {"sure": False, "asked": asked, "confidence": near[0]["confidence"] if near else 0.0, "unit": unit, "past": past, "near": near[:3], "also": [],
                "why": "no theme of the library covers these words" if near else "none of these words is in the library"}
    return taken(order[0][0], near[0]["confidence"], unit, past, [x for x in near[1:] if x["confidence"] >= _limit("need_confidence")])


def _past_theme(q: list[str], past: bool, claims: dict, idx: dict, doc: dict) -> tuple[str, float] | None:
    """The theme that holds a thing as it was: "historical streetcar lines" is rail as it was, a need of the past features, not today's lines. A
    place and a past year with nothing named ("Europe in 1914") is the theme that says so (`past_alone`): the borders of that year."""
    if not past:
        return None
    marks = _modifiers().get("past", frozenset())
    thing = [w for w in q if w not in marks]
    if not thing:
        return next(((t, 1.0) for t, th in doc["themes"].items() if th.get("past_alone")), None)
    now = _claims(thing, idx)
    if not now:
        return None
    name, c = max(now.items(), key=lambda kv: (round(kv[1]["share"], 2), kv[1]["exact"], kv[1]["longest"]))
    if (doc["themes"].get(name) or {}).get("past_of"):
        return name, max(c["share"], claims.get(name, {}).get("share", 0.0))
    for t, th in doc["themes"].items():
        if name in (th.get("past_of") or ()):
            return t, c["share"]
    return None


def asked_in(message: str, n: int = 3) -> list[dict]:
    """The themes a whole sentence speaks of, in the order it names them: a phrase of a theme that is rare enough to say something on its own.
    A sentence is mostly words of its own, so the share it covers says nothing; the weight of the phrase does."""
    idx, doc = index(), _doc()
    q, past = _content(message, idx, whole=True)
    out = {}
    for name, groups in idx["themes"].items():
        for ph in (*groups["own"], *groups["kind"]):
            solid = [w for w in ph if w not in LIGHT]
            if not solid or not _inside(ph, q):
                continue
            w = sum(_weigh(x, idx) for x in ph)
            if w >= _limit("message_phrase_weight"):
                at = min(q.index(x) for x in ph)
                if name not in out or w > out[name]["weight"]:
                    out[name] = {"theme": name, "weight": round(w, 2), "at": min(at, out.get(name, {}).get("at", at)), "words": " ".join(ph)}
    if past:
        for t, th in doc["themes"].items():
            of = [x for x in out if x in (th.get("past_of") or ())]
            for x in of:
                row = out.pop(x)
                if t not in out or row["weight"] > out[t]["weight"]:
                    out[t] = {**row, "theme": t}
    # a phrase inside a longer one of another theme says nothing of its own ("railway station" is no weather station)
    keep = [r for r in out.values() if not any(o is not r and set(r["words"].split()) < set(o["words"].split()) for o in out.values())]
    return sorted(keep, key=lambda r: r["at"])[:n]


# ---------------------------------------------------------------------------------------------------------------- what a source covers
def tagged(e: dict) -> dict:
    """What an entry's tags say of it: `geography` (the vocabulary's terms), `scale` (map tiers) and `kind` (point, line, area, surface, table), None
    where they do not. Where in a place it has data, how fine and how wide a read is capability.of's."""
    tags, dl = e.get("tags") or {}, e.get("delivery") or {}
    geos = [str(g).lower() for g in tags.get("geography") or []]
    if not geos and str(e.get("type") or "") == "basemap-provider":
        geos = ["world"]                                  # a tile service with no place tag serves the world
    geometry = str(dl.get("geometry") or "").lower()
    kind = next((k for k, ws in (("point", ("point",)), ("line", ("line",)), ("area", ("polygon", "area")), ("surface", ("raster", "grid"))) if any(w in geometry for w in ws)), None)
    if kind is None and (str(e.get("type") or "") in ("statistic", "crosswalk")):
        kind = "table"
    return {"geography": geos, "scale": [str(s).lower() for s in tags.get("scale") or []], "kind": kind}


@functools.lru_cache(maxsize=1)
def _places_known() -> tuple[dict, dict]:
    """The library's vocabulary, and its places with what each lies in."""
    import library_lint as ll
    import ref_library as rl
    import ref_select as rs
    tags, _types = ll.load_vocab(rl.shipped_lib())
    return tags, rs.regions(tags)


@functools.lru_cache(maxsize=512)
def library_term(*codes) -> str | None:
    """The first of these codes the library's vocabulary of places knows (us-az, then us; gb is its uk), as its own term."""
    try:
        import library_lint as ll
        tags = _places_known()[0]
    except Exception:  # noqa: BLE001 - no vocabulary here: the code itself
        return next((str(c).lower() for c in codes if c), None)
    return next((t for c in codes if c for t in [ll.resolve_tag(tags, "geography", str(c).lower())] if t), None)


def covers(cap: dict, geography: str | None) -> bool:
    """Whether a source covers a place, by the library's own vocabulary of places."""
    if not geography:
        return True
    try:
        import ref_select as rs
        return rs.geo_cover(cap["geography"], library_term(geography) or geography.lower(), _places_known()[1]) is not None
    except Exception:  # noqa: BLE001 - without the vocabulary, a plain prefix test
        g = geography.lower()
        return any(x == "world" or g == x or g.startswith(x + "-") for x in cap["geography"])


def fits(entry: dict | None, frame: dict):
    """capability.Fit of a source and what the map shows, before a word is compared: its place by its tags, then the window by what it declares."""
    if entry is None:
        return capability.Fit(True, 1.0)
    lands = [str(c).lower() for c in frame.get("named_lands") or ()]
    if frame.get("geography") and not covers(tagged(entry), frame["geography"]) and not (len(lands) > 1 and any(covers(tagged(entry), c) for c in lands)):
        return capability.Fit(False, 0.0, f"does not cover {frame['geography']}")
    return capability.fits(entry, frame.get("bbox"), frame.get("countries") or ())


# ---------------------------------------------------------------------------------------------------------------- which source first
def tier_of_span(km: float | None) -> str | None:
    """The scale tier of a map from its window's longest side: world, national, regional, state, metro, local."""
    if km is None:
        return None
    return ("world" if km > 8000 else "national" if km > 2500 else "regional" if km > 1000 else "state" if km > 150 else "metro" if km > 15 else "local")


def _group(theme: str, said, doc: dict | None = None) -> dict | None:
    """The kind of a theme that a need's words name (its `prefer` group), the first words that name one deciding. A kind that holds some `years` only
    is the one meant by a year among them, and never by a year outside them."""
    th = ((doc or _doc()).get("themes") or {}).get(theme) or {}
    when = [y for w in said for y in years(str(w or ""))]
    for w in said:
        q = words(w or "")
        best = None
        for grp in th.get("prefer") or []:
            hit = max((len(ph) for x in grp.get("words") or [] for ph in [words(x)] if _inside(ph, q)), default=0)
            if when and grp.get("years"):
                hit = 9 if all(grp["years"][0] <= y <= grp["years"][1] for y in when) else 0
            if hit and (best is None or hit > best[0]):
                best = (hit, grp)
        if best:
            return best[1]
    return None


def prefer(theme: str, *said, doc: dict | None = None) -> list[str]:
    """The entry patterns of the kind the words name ("towns", the populated places); [] when they name none."""
    grp = _group(theme, said, doc)
    return [str(x) for x in (grp or {}).get("entries") or []]


def apart(theme: str, *said, doc: dict | None = None) -> list[str]:
    """The entry patterns of the theme's other kinds, when the kind the words name stands apart (a flood need is not served by earthquakes)."""
    grp = _group(theme, said, doc)
    if not grp or not grp.get("apart"):
        return []
    mine = {str(x) for x in grp.get("entries") or []}
    others = (((doc or _doc()).get("themes") or {}).get(theme) or {}).get("prefer") or []
    return sorted({str(x) for g in others if g is not grp for x in g.get("entries") or []} - mine)


def matches(eid: str, patterns: list[str]) -> bool:
    i = eid[4:] if eid.startswith("ref.") else eid
    return any(fnmatch.fnmatchcase(i, p) for p in patterns)


def _paid_only(e: dict) -> bool:
    if e.get("free") is False:
        return True
    rc = (e.get("delivery") or {}).get("requires_credential")
    return isinstance(rc, dict) and rc.get("free") is False


def rank(cands: list[dict], entries: dict, frame: dict | None = None, *, theme: str | None = None, asked=(), area: str | None = None, keys_ready=None,
         computer_linked: bool = True) -> list[dict]:
    """A theme's candidates in the order to take them, best first, each with its `score` and its `why`, and `cannot` (the reason)
    when it cannot serve the frame.

    `frame` is what the map shows: {geography, tier, countries, bbox}. A source that holds none of it goes last whatever its words.
    Then the sense: the areas the need names (`area`, a boundary's id) and the kind its words name, in the order the theme lists that kind; then
    the place (us-az before us before the world, the world first when no place is said); then the map's scale, the words of a source's own title, one
    that can be read here and now, one the audience may see, one the library marks authoritative. One that covers a part of the frame, whose cells are
    too coarse for it, or whose route failed its last check (route_health) goes down."""
    frame = frame or {}
    g, tier, countries = (frame.get("geography") or "").lower(), frame.get("tier"), frame.get("countries") or []
    said = [a for a in (asked if isinstance(asked, (list, tuple)) else [asked]) if a]
    want = prefer(theme, *said) if theme else []
    other = apart(theme, *said) if theme and want else []
    idx = index() if said else None
    q = _content(said[0], idx)[0] if said else []
    whole = sum(_weigh(w, idx) for w in q) or 1.0 if q else 1.0
    shapes = any(KIND_WORDS.get(w) == "area" for w in words(said[0])) if said else False
    held = [tagged(entries.get(str(c["id"])) or {}) for c in cands]
    fit = [fits(entries.get(str(c["id"])), frame) for c in cands]
    # the kind's own order, of the sources that are here: another country's take no place in it
    want = [x for x in want if any(f.ok and matches(str(c["id"]), [x]) for c, f in zip(cands, fit))]
    named = [str(x) for x in frame.get("named_lands") or ()]
    alone = [[cc for cc in named if covers(cap, cc.lower())] if "world" not in cap["geography"] and f.ok else [] for cap, f in zip(held, fit)]
    shared = [cc for cc in named if [cc] in alone]                    # the countries with a service of their own, when most of the map's have one
    shared = shared if len(shared) > 1 and 2 * len(shared) > len(named) else []
    out = []
    for i, c in enumerate(cands):
        eid, cap, f = str(c["id"]), held[i], fit[i]
        e = entries.get(eid) or {}
        geos, scales = cap["geography"], cap["scale"]
        sc, why = (0.0, []) if f.ok else (-20.0, [f.why])
        if g and g in geos:
            sc += 3; why.append(f"made for {g}")
        elif g and any(g.startswith(x + "-") for x in geos):
            sc += 2; why.append(f"covers {g.split('-')[0]}")
        elif "world" in geos:
            sc += 0 if g else 2; why.append("worldwide")
        if tier in TIERS and scales:
            ti, at = TIERS.index(tier), [TIERS.index(x) for x in scales if x in TIERS]
            if tier in scales:
                sc += 3 + (1 if at and max(at) > ti else 0); why.append(f"drawn for a {tier} map")
            elif at and max(at) < ti:
                sc -= 3; why.append(f"too coarse for a {tier} map")
            elif at and min(at) > ti:
                sc -= 1; why.append(f"finer than a {tier} map needs")
        if not c.get("audience_ok", True):
            sc -= 10; why.append("not for this audience")
        if c.get("key") and keys_ready is not None and str(c["key"]).lower() not in keys_ready:
            sc -= 1; why.append(f"needs the {c['key']} key")
        if c.get("needs_computer") and not computer_linked:
            sc -= 2; why.append("needs the person's computer")
        if c.get("brings_file"):
            sc -= 2; why.append("a file the person brings")
        if _paid_only(e):
            sc -= 3; why.append("paid plans only")
        if f.ok and round(100 * f.share) < 100:
            sc -= 4 * (1 - f.share); why.append(f"covers {round(100 * f.share)}% of the map")
        if f.notes:
            sc -= 3; why += f.notes
        failed = route_health.trouble(eid)
        if failed:
            sc -= 12; why.append(failed)                  # more than the kind the need names speaks for it: another of the kind is offered first
        if "authoritative" in [str(x).lower() for x in (e.get("tags") or {}).get("quality") or []]:
            sc += 0.5
        at_ = next((n for n, x in enumerate(want) if matches(eid, [x])), None)
        if eid == area:
            sc += 10; why.append("the areas the need names")
        elif at_ is not None:
            sc += 8 - min(at_, 4); why.append("the kind the need names")
        elif other and matches(eid, other):
            sc -= 8; why.append("a different kind than the need names")
        elif q and idx and eid in idx["entries"]:
            title = set(idx["entries"][eid]["title"])
            sc += 2 * sum(_weigh(w, idx) for w in q if w in title) / whole
        if shapes and cap["kind"] == "table":
            sc -= 6; why.append("a table, no areas")
        if len(countries) > 1 and geos and "world" not in geos:
            have = [cc for cc in countries if covers(cap, cc.lower())]
            if len(have) == 1 and have[0] in shared:
                sc += 3; why.append(f"{have[0]}'s own service; {', '.join(x for x in shared if x != have[0])} have theirs here too")
                c = {**c, "one_country": have[0]}
            elif len(have) < len(countries):
                sc -= 4; why.append(f"covers {', '.join(have) or 'none'} of the window's {', '.join(countries)}")
        out.append((-sc, at_ or 0, i, {**c, "score": round(sc, 1), "why": "; ".join(why), **({} if f.ok else {"cannot": f.why})}))
    return [c for *_key, c in sorted(out, key=lambda t: t[:3])]
