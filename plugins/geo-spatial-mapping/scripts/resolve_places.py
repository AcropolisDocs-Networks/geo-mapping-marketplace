#!/usr/bin/env python3
"""resolve_places: which place a name means (specification 5.5, RS-3 and RS-4), from the bundled gazetteer.

    find("Georgia")                                       not sure: the country and the US state, each with what to write instead
    find("Georgia", around="Tbilisi and the Caucasus")    the country
    find("Paris, Texas")   find("Mount Fuji, Japan")      the place, held to what follows the comma
    mentions("depots in Kenya and Uganda")                the places a sentence names

Every answer is a dict: `sure`, the place (`kind`, `name`, `cc`, `a1`, `code`, `lon`, `lat`, `label`), its `confidence` (its share of the claim
against the next place of the name), `also` (the other places that answer to the name) and, when it is not sure, `near`: the three nearest.
A spelling nobody has is never taken for one somebody has: it is a miss with the three nearest names.

The gazetteer is data/gazetteer.tsv (written by tools/make_gazetteer.py), data/gazetteer-more.yaml (kept by hand) and the named regions of
data/regions.yaml with the person's own. What a kind of place weighs is data/place-kinds.yaml, the limits are in data/limits.yaml.
Standard library and PyYAML only; it reaches no network.
"""
from __future__ import annotations

import functools
import math
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import limits  # noqa: E402
from resolve_text import alike, name_key as fold, words  # noqa: E402

DATA = HERE.parent / "data"
US_STYLE = re.compile(r"^[A-Za-z]{2}$")
ISO2, ISO31662, FIPS5 = re.compile(r"^[A-Z]{2}$"), re.compile(r"^[A-Z]{2}-[A-Z0-9]{1,3}$"), re.compile(r"^\d{5}$")
ARTICLE = re.compile(r"^(the|la|le|les|el|los|las|die|der|das)\s+")


@dataclass(slots=True)
class Place:
    kind: str
    name: str
    cc: str = ""
    a1: str = ""
    code: str = ""
    lon: float | None = None
    lat: float | None = None
    people: float = 0.0
    others: tuple = ()
    km2: float = 0.0
    members: tuple = ()
    origin: str = "gazetteer"
    codes: tuple = field(default=())


# ---------------------------------------------------------------------------------------------------------------- the gazetteer
@functools.lru_cache(maxsize=1)
def kinds() -> dict:
    import yaml
    return yaml.safe_load((DATA / "place-kinds.yaml").read_text(encoding="utf-8"))["kinds"]


@functools.lru_cache(maxsize=1)
def continents() -> dict:
    import yaml
    return yaml.safe_load((DATA / "continents.yaml").read_text(encoding="utf-8"))


def _people(kind: str, size: str) -> float:
    n = int(size or 0)
    if n > 0:
        return n * 1000.0
    scale = kinds()[kind].get("people")
    return float(scale[min(-n, len(scale) - 1)]) if scale else 1000.0


def _rows() -> list[Place]:
    import yaml
    out: list[Place] = []
    kind = cc = a1 = ""
    more = yaml.safe_load((DATA / "gazetteer-more.yaml").read_text(encoding="utf-8")) or {}
    added = more.get("names") or {}
    names: dict = {}
    for line in (DATA / "gazetteer.tsv").read_text(encoding="utf-8").splitlines():
        if line.startswith("@"):
            kind, cc, a1 = (("" if v == "-" else v) for v in line[1:].split("\t"))
            names = added.get(kind) or {}
            continue
        if line.startswith("#"):
            continue
        f = line.split("\t") + [""] * 6
        others = tuple(f[5].split("|")) if f[5] else ()
        if names:
            others += tuple(names.get(f[1]) or names.get(f[0]) or ())
        out.append(Place(kind, f[0], cc, a1, f[1], float(f[2]) if f[2] else None, float(f[3]) if f[3] else None, _people(kind, f[4]), others, float(f[6] or 0)))
    for cc, areas in (more.get("areas") or {}).items():
        out += [Place("admin1", str(n), cc, "", code, people=0.0) for code, n in areas.items()]
    for r in more.get("places") or []:
        out.append(Place(r["kind"], r["name"], r.get("cc", ""), r.get("a1", ""), str(r.get("code", "")), r.get("lon"), r.get("lat"), float(r.get("people", 1000)), tuple(r.get("names") or ())))
    return out


@functools.lru_cache(maxsize=1)
def _shipped_regions() -> list[dict]:
    import gmap_common as gc
    rows = []
    for r in gc.load_yaml(DATA / "regions.yaml") or []:
        grouped = [c for m in r.get("members") or [] if isinstance(m, dict) and "m49" in m for c in sub_region(m["m49"])]
        rows.append({**r, "members": [m for m in r.get("members") or [] if not (isinstance(m, dict) and "m49" in m)] + grouped, "grouped": grouped})
    return rows


def wider_than(countries) -> set[str]:
    """The shipped named regions (folded names) that hold all of `countries` and another beside them: a map of one of their parts lies inside
    each, so none of their names is a name on it."""
    own = {str(c).upper() for c in countries or []}
    rows = [(r["name"], {str(m).upper() for m in r["members"] if isinstance(m, str) and "-" not in m}) for r in _shipped_regions()] if own else []
    return {fold(n) for n, held in rows if own < held}


def named_regions(base: Path | None = None) -> list[dict]:
    """The shipped named regions and the person's own (<base>/.geo-mapping/regions.yaml); the person's win on a name clash. A member that is a
    sub-region of the UN's M49 list is its countries."""
    import gmap_common as gc
    rows, own = _shipped_regions(), []
    for d in [base / gc.WORKDIR_NAME if base else None, gc.workdir()]:
        p = d / "regions.yaml" if d else None
        if p and p.is_file():
            try:
                own += [dict(r, origin="yours") for r in gc.load_yaml(p) or []]
            except Exception:  # noqa: BLE001 - a file of theirs that does not read adds nothing
                pass
    have = {fold(r["name"]) for r in own}
    return own + [r for r in rows if fold(r["name"]) not in have]


@functools.lru_cache(maxsize=1)
def countries() -> dict:
    import gmap_common as gc
    return gc.load_yaml(DATA / "countries.yaml")["countries"]


def sub_region(name: str) -> tuple[str, ...]:
    """The countries of a sub-region of the UN's M49 list, by data/countries.yaml."""
    return tuple(sorted(cc for cc, c in countries().items() if c.get("sub_region") == name))


class Gazetteer:
    """Every place by every spelling of its names; built once a process (about a fifth of a second)."""

    def __init__(self, base: Path | None = None):
        self.places = _rows()
        by_code = {p.code: p for p in self.places if p.kind in ("country", "admin1")}
        land = continents()
        self.places.append(Place("world", "World", others=tuple(land["world"]["names"]), people=8e9))
        self.places += [Place("continent", c["name"], others=tuple(c.get("names") or ()), people=1e9) for c in land["continents"]]
        for r in named_regions(base):
            mem = [(m.get("in") if isinstance(m, dict) else m) for m in r.get("members") or []]
            at = [by_code[str(m)] for m in mem if str(m) in by_code]
            ccs = {str(m).split("-")[0] for m in mem}
            w = sum(p.people for p in at) or 1.0
            self.places.append(Place("region", r["name"], next(iter(ccs)) if len(ccs) == 1 else "", "", str((r.get("codes") or [""])[0]),
                                     sum((p.lon or 0) * p.people for p in at) / w if at else None, sum((p.lat or 0) * p.people for p in at) / w if at else None,
                                     max(w, 1e5) * (100 if r.get("origin") == "yours" else 1), tuple(r.get("aliases") or ()), members=tuple(map(str, mem)),
                                     origin=str(r.get("origin") or "regions"), codes=tuple(str(c).upper() for c in r.get("codes") or ())))
        self.by_name: dict[str, list[int]] = {}
        self.by_first: dict[str, list[int]] = {}               # a metropolitan area by the first city of its title
        self.by_bare: dict[str, list[int]] = {}                # a sea by its name without its sea word
        self.by_code: dict[str, int] = {}
        sea_words = set(kinds()["sea"]["words"])
        for i, p in enumerate(self.places):
            for n in {fold(p.name), *(fold(o) for o in p.others)}:
                if n:
                    self.by_name.setdefault(n, []).append(i)
            if p.kind == "metro":
                towns = re.split(r"[-/]", p.name.split(",")[0])
                for n in range(2, len(towns)):               # "Dallas-Fort Worth" for the area whose title goes on to Arlington
                    self.by_name.setdefault(fold("-".join(towns[:n])), []).append(i)
                self.by_first.setdefault(fold(towns[0]), []).append(i)
            if p.kind == "sea":
                bare = " ".join(w for w in fold(p.name).split() if w not in sea_words)
                if len(bare) > 3 and bare != fold(p.name):
                    self.by_bare.setdefault(bare, []).append(i)
            for c in ({p.code, *p.codes} if p.kind in ("country", "admin1", "county", "metro", "region") else ()):
                # an area drawn in several rows (a state and its far islands) is its largest
                if c and (c not in self.by_code or p.km2 > self.places[self.by_code[c]].km2):
                    self.by_code[c] = i

    def named(self, key: str) -> list[Place]:
        return [self.places[i] for i in self.by_name.get(key, ())]


@functools.lru_cache(maxsize=4)
def _gazetteer(base: str | None, _stamp: tuple) -> Gazetteer:
    return Gazetteer(Path(base) if base else None)


def gazetteer(base: Path | None = None) -> Gazetteer:
    """The gazetteer, read again only when the person's own region file changed."""
    import gmap_common as gc
    stamp = []
    for d in (base / gc.WORKDIR_NAME if base else None, gc.workdir()):
        try:
            stamp.append((str(d), (d / "regions.yaml").stat().st_mtime_ns) if d else None)
        except OSError:
            stamp.append(None)
    return _gazetteer(str(base) if base else None, tuple(stamp))


# ---------------------------------------------------------------------------------------------------------------- one name, read
def _limit(name: str) -> float:
    return limits.get(name)


def _km(a: Place, b: Place) -> float:
    if a.lon is None or b.lon is None:
        return math.inf
    dx = (abs(a.lon - b.lon) if abs(a.lon - b.lon) < 180 else 360 - abs(a.lon - b.lon)) * math.cos(math.radians((a.lat + b.lat) / 2))
    return 111.2 * math.hypot(dx, a.lat - b.lat)


def _kind_readings(key: str) -> list[tuple[str, frozenset]]:
    """The name without a word that says its kind, and the kinds that word names: "boston metro area" is boston, a metropolitan area."""
    out: dict[str, set] = {}
    for kind, k in kinds().items():
        for w in map(fold, k.get("words") or ()):
            if key.endswith(" " + w):
                out.setdefault(key[: -len(w) - 1], set()).add(kind)
            if key.startswith(w + " "):
                rest = key[len(w) + 1:]
                out.setdefault(rest[3:] if rest.startswith("of ") else rest, set()).add(kind)
    # the longest kind word first ("metro area" before "area")
    return [(n, frozenset(s)) for n, s in sorted(out.items(), key=lambda kv: len(kv[0])) if n]


def _raw(g: Gazetteer, text: str) -> tuple[list[Place], str]:
    """Every place that answers to one name as it is written, and how the name was read."""
    t = str(text).strip()
    if ISO31662.match(t.upper()) or FIPS5.match(t) or ISO2.match(t):
        t = t.upper()
        i = g.by_code.get(t)
        if i is not None:
            return [g.places[i]], "code"
        import admin1_now
        i = g.by_code.get(admin1_now.now_code(t))
        if i is not None:
            return [g.places[i]], "code"
    key = fold(t)
    bare = ARTICLE.sub("", key)
    for k in dict.fromkeys((key, bare)):
        hit = g.named(k)
        if ISO2.match(t):
            # two capitals are a code or an abbreviation ("UK"), never a town of two letters
            hit = [p for p in hit if t in (p.name, *p.others)]
        if hit:
            return hit, "name"
    if ISO2.match(t):
        ends = [p for p in g.places if p.kind == "admin1" and p.code.endswith("-" + t)]
        if ends:
            return ends, "code"
    for name, allowed in _kind_readings(bare):
        hit = [p for p in g.named(name) if p.kind in allowed]
        if "metro" in allowed:
            hit += [g.places[i] for i in g.by_first.get(name, ())]
            # the towns beside the areas the tables hold: "Greater Manchester" is not New Hampshire's for want of a row of its own
            hit = [p for p in hit if p.kind == "metro"] + [p for p in g.named(name) if p.kind == "city"]
        if hit:
            return hit, "metro" if "metro" in allowed else "kind"
    hit = [g.places[i] for i in g.by_bare.get(bare, ())]
    return (hit, "sea") if len(hit) == 1 else ([], "")


@dataclass
class Scope:
    """What a qualifier or a neighbour in the ask says about where a place is."""
    cc: str = ""
    a1: str = ""
    at: Place | None = None
    members: tuple = ()

    def holds(self, p: Place) -> bool:
        if self.a1:
            return p.a1 == self.a1 or p.code == self.a1 or (p.kind == "metro" and self.a1.split("-")[-1] in re.split(r"[^A-Z]+", p.name.rsplit(",", 1)[-1])) or self._near(p, 150)
        if self.cc:
            return p.cc == self.cc or (not p.cc and p.kind in ("lake", "peak", "physical", "sea", "undersea"))
        if self.members:
            return p.cc in self.members or p.a1 in self.members or p.code in self.members
        return self._near(p, 60)

    def _near(self, p: Place, km: float) -> bool:
        return self.at is not None and p.kind in ("lake", "peak", "physical", "city", "district") and not (p.a1 and self.a1 and p.a1 != self.a1) and _km(self.at, p) <= km


def scopes(qualifier: str, g: Gazetteer | None = None) -> list[Scope]:
    """Every fair reading of what follows a comma: a country, a first-level area (by its name or the letters of its code), a region or a city."""
    g, q = g or gazetteer(), qualifier.strip()
    if "," in q and not g.named(fold(q)):                # "Tanzania, United Republic of" is one name
        # "Tempe, Arizona, USA": every part has to hold, so the narrowest one that agrees with the rest is the scope
        parts = [scopes(p, g) for p in q.split(",") if p.strip()]
        first = [s for s in (parts[0] if parts else []) if all(any(not o.cc or o.cc == s.cc for o in ss) for ss in parts[1:])]
        return first
    out = []
    if US_STYLE.match(q) or ISO31662.match(q.upper()):
        u = q.upper()
        hit = g.by_code.get(u)
        if hit is not None:
            p = g.places[hit]
            out.append(Scope(cc=p.code) if p.kind == "country" else Scope(cc=p.cc, a1=p.code, at=p))
        out += [Scope(cc=p.cc, a1=p.code, at=p) for p in g.places if p.kind == "admin1" and p.code.split("-")[-1] == u and len(u) == 2 and "-" not in u]
    hits, how = _raw(g, q)
    for p in sorted(hits, key=lambda p: -_claim(p)):
        if p.kind == "country":
            out.append(Scope(cc=p.code))
        elif p.kind == "admin1":
            out.append(Scope(cc=p.cc, a1=p.code, at=p))
        elif p.kind == "region":
            out.append(Scope(members=p.members))
        elif p.kind == "city":
            out.append(Scope(at=p))
    return out


def country_of(text: str) -> str | None:
    """The country a name or a code says ("Japan", "JP", "UK"), else the one its first-level area is in ("US-WA", "Washington state"); None for
    letters that are an area of several countries (OR) and of none by themselves."""
    said = scopes(text)
    lands = {s.cc for s in said if s.cc and not s.a1} or {s.cc for s in said if s.cc}
    return next(iter(lands)) if len(lands) == 1 else None


def _claim(p: Place) -> float:
    """How strongly a kind of place of this size answers to its name when nothing else is said."""
    return max(p.people, 1.0) * float(kinds()[p.kind].get("weight", 1))


def _outranks(a: Place, b: Place) -> bool:
    """A country, a continent or a constituent country is never outranked by a town or a county of its name."""
    return kinds()[a.kind]["tier"] <= 2 and kinds()[b.kind]["tier"] >= 4 and b.kind not in ("sea", "physical")


def _one_place(a: Place, b: Place) -> bool:
    """Whether two rows are the same place under two kinds: a city and the area it lies in, a state and the island it is."""
    if a.kind == b.kind == "admin1" or a.kind == b.kind == "country":
        return a.code == b.code
    if a.a1 and a.a1 == b.code or b.a1 and b.a1 == a.code:
        return True
    if {a.kind, b.kind} == {"city", "county"} and a.a1 == b.a1:
        return fold(a.name) == fold(b.name)              # a city that is its own county (Carson City)
    if {a.kind, b.kind} == {"city", "admin1"} and a.cc == b.cc and None in (a.lon, b.lon):
        return fold(a.name) == fold(b.name)              # an area known by name alone and the town it is called after (Nyeri)
    if {a.kind, b.kind} == {"metro", "city"}:
        towns, _, states = (a if a.kind == "metro" else b).name.partition(", ")
        c = b if a.kind == "metro" else a                # the Census names an area after its towns and their states
        return c.a1.split("-")[-1] in states.split("-") and fold(c.name) in map(fold, towns.split("-"))
    if "country" in (a.kind, b.kind) and a.cc and a.cc == b.cc:
        return True
    if a.kind == b.kind:
        return a.kind == "region" and a.name == b.name or _km(a, b) < 40
    if "physical" in (a.kind, b.kind) and {a.kind, b.kind} & {"country", "region", "admin1"}:
        return _km(a, b) < 1500                          # the Balkans as countries and as a peninsula, Alaska as a state and as a land
    if a.kind == "region" and b.kind == "admin1" or b.kind == "region" and a.kind == "admin1":
        r, d = (a, b) if a.kind == "region" else (b, a)
        return d.code in r.members
    return _km(a, b) < 250 and (not a.cc or not b.cc or a.cc == b.cc)


def _settle(hits: list[Place], asked: str = "") -> list[tuple[Place, float, list[Place]]]:
    """The hits as places: rows of one place are one, each with its claim and the rows behind it, the strongest claim first."""
    groups: list[list[Place]] = []
    for p in sorted(hits, key=_claim, reverse=True):
        home = next((gr for gr in groups if any(_one_place(p, q) for q in gr)), None)
        (home.append(p) if home is not None else groups.append([p]))
    key = ARTICLE.sub("", fold(asked))

    def claim(p: Place) -> float:
        # a name the place carries only as another name of its own ("Isla Wellington") speaks for it less than one it is called by
        return _claim(p) * (1.0 if not key or fold(p.name) == key or p.kind in ("country", "region") else _limit("place_other_name"))
    out = [(top, claim(top) if top.kind == "city" else max(map(claim, gr)), gr) for gr in groups for top in [_pick(gr)]]
    return sorted(out, key=lambda t: -t[1])


def _pick(group: list[Place]) -> Place:
    """The one a person means among rows of one place: the wider area, unless a city has a small area named after it; a mountain that gave an
    area its name by the larger claim."""
    order = sorted(group, key=lambda p: (kinds()[p.kind]["tier"], -_claim(p)))
    top = order[0]
    if top.kind == "admin1":
        by_name_alone = top.lon is None                  # no table here holds the area: the town it is called after is the one that is known
        city = next((p for p in order if p.kind == "city" and (by_name_alone or p.people >= _limit("place_city_people"))), None)
        if city is not None and (by_name_alone or 0 < top.km2 <= _limit("place_city_over_area_km2") or city.people > top.people):
            return city
        peak = next((p for p in order if p.kind == "peak" and _claim(p) > _claim(top) * _limit("place_lead")), None)
        if peak is not None:
            return peak
    return top


def _label(g: Gazetteer, p: Place) -> str:
    """The name a person can write to mean this one and no other."""
    if p.kind == "country":
        return p.name
    import admin1_now
    where = ""
    twins = [q for q in g.named(fold(p.name)) if q.kind == p.kind and q.cc == p.cc]
    if p.a1 and p.a1 in g.by_code and not (len(twins) == 1 and admin1_now.replaced(p.a1)):      # "Nakuru, Kenya", not in a province of before 2013
        where = g.places[g.by_code[p.a1]].name
    if p.cc and p.cc in g.by_code and p.kind != "county":
        where = f"{where}, {g.places[g.by_code[p.cc]].name}" if where else g.places[g.by_code[p.cc]].name
    return f"{p.name}, {where}" if where else p.name


TOWN_REACH_LEAST_KM = limits.get("place_town_reach_km")


def town_reach(people: float | None, most: float) -> float:
    """How far round a town's point its map reaches, in km: with the square root of its people, as built-up land grows (a town of 33,000 is
    about 5 km from its middle to its edge); `most` for a city, and where the number is not known."""
    return round(min(most, max(TOWN_REACH_LEAST_KM, 0.9 * (people / 1000.0) ** 0.5)), 1) if people else most


def _said(g: Gazetteer, p: Place, confidence: float, asked: str = "") -> dict:
    k = kinds()[p.kind]
    reach = k.get("reach_km")
    if p.kind == "city" and reach:
        reach = town_reach(p.people, float(reach))
    wide = k.get("wide") or {}
    if set(map(fold, wide.get("words") or ())) & set(fold(asked).split()):
        reach = wide["reach_km"]
    return {"kind": p.kind, "says": k["says"], "name": p.name, "cc": p.cc or (p.code if p.kind == "country" else ""), "a1": p.a1, "code": p.code, "lon": p.lon, "lat": p.lat,
            "label": _label(g, p), "people": round(p.people) if not k.get("people") else None, "confidence": round(confidence, 3), "origin": p.origin,
            **({"reach_km": float(reach.get(p.code, reach["other"]) if isinstance(reach, dict) else reach)} if reach else {})}


# ---------------------------------------------------------------------------------------------------------------- the answer
def find(text: str, around: str = "", *, base: Path | None = None, kind: str | None = None) -> dict:
    """The place a name means, or "not sure" with the three nearest. `around` is the rest of the ask: other places it names decide between two
    of one name. `kind` holds the answer to one kind."""
    g = gazetteer(base)
    asked = " ".join(str(text or "").split())
    if not asked:
        return {"sure": False, "asked": asked, "confidence": 0.0, "why": "no place is named", "near": [], "also": []}
    hits, how = _raw(g, asked)
    if not hits or (how == "name" and "," in asked and all(p.kind == "metro" and "-" not in p.name for p in hits)):
        # "Fresno, CA" is the town before it is the metropolitan area the Census names after it alone
        held = _qualified(g, asked)
        hits, how = held if held[0] else (hits, how)
    if kind:
        hits = [p for p in hits if p.kind == kind]
    if not hits:
        return {"sure": False, "asked": asked, "confidence": 0.0, "why": "no place of that name is in the gazetteer", "near": nearest(asked, g), "also": []}
    told = _told(g, around, asked)
    settled = _settle(hits, asked.split(",")[0])
    scored = sorted(((p, c * told(p)) for p, c, _gr in settled), key=lambda pc: -pc[1])
    # a region that is a city's own (Greater London) is a city among cities; a land (Scotland) is not
    of_city = {id(p) for p, _c, gr in settled if p.kind == "region" and any(q.kind == "city" for q in gr)}
    first = next((p for p, _c in scored if id(p) not in of_city and any(_outranks(p, q) for q, _d in scored if q is not p) and not any(kinds()[q.kind]["tier"] <= 3 and q is not p for q, _d in scored)), None)
    if first is not None:
        scored = [(p, c) for p, c in scored if p is first or not _outranks(first, p)]
    top, claim = scored[0]
    rest = scored[1:]
    # a small town's bare name may be another town's, one under the gazetteer's smallest: it is sure with its country, beside a place near it, or
    # when a first-level area is called after it
    seat = any(p.kind == "admin1" for t, _c, gr in settled if t is top for p in gr)
    alone = how == "name" and top.kind in ("city", "district") and fold(top.name) == fold(asked) and "," not in asked and not seat
    unseen = _limit("place_unlisted_people") if alone else 0.0
    confidence = claim / (claim + max(rest[0][1] if rest else 0.0, unseen))
    also = [_said(g, p, c / (claim + c)) for p, c in rest[:5]]
    also += [_said(g, p, 0.0) for t, _c, gr in settled if t is top for p in gr if p is not top and p.kind != top.kind][:3]
    if confidence < _limit("place_confidence"):
        three = [_said(g, p, c / (claim + c) if p is not top else confidence) for p, c in scored[:3]]
        return {"sure": False, "asked": asked, "confidence": round(confidence, 3), "near": three, "also": also,
                "why": (f"{len(scored)} places answer to that name and none leads" if rest else "only a small town of that name is in the gazetteer") + ": write " + ", or ".join(f"\"{t['label']}\"" for t in three)}
    return {"sure": True, "asked": asked, **_said(g, top, confidence, asked), "metro": how == "metro" and top.kind == "city", "unsaid": how == "unsaid", "also": also, "near": []}


def _qualified(g: Gazetteer, asked: str) -> tuple[list[Place], str]:
    """A name with what it is in: "Paris, Texas", "Downtown, Portland, OR", or without the comma, "Paris Texas"."""
    parts = [p.strip() for p in asked.split(",") if p.strip()]
    tries = [(parts[0], parts[1:])] if len(parts) > 1 else [(" ".join(w[:-n]), [" ".join(w[-n:])]) for w in [asked.split()] for n in (1, 2, 3) if len(w) > n]
    for head, quals in tries:
        hits, how = _raw(g, head)
        if not hits and quals:
            # a county without its county word is one only beside its state
            hits, how = [p for p in g.named(fold(head) + " county")], "unsaid"
        told = [scopes(q, g) for q in quals]
        if not hits or not all(told):
            continue
        held = [p for p in hits if all(any(s.holds(p) for s in ss) for ss in told)]
        if held:
            exact = [p for p in held if p.cc or p.a1]
            return exact or held, how
    return [], ""


def _told(g: Gazetteer, around: str, asked: str):
    """How much the other places in the ask speak for a candidate: the same first-level area most, then the same country, then nearness."""
    said = [m for m in mentions(around, g=g) if fold(m["asked"]) != fold(asked)] if around else []
    a1s, ccs, points = set(), set(), []
    for m in said:
        if m["kind"] == "admin1":
            a1s.add(m["code"])
        if m["a1"]:
            a1s.add(m["a1"])
        if m["cc"]:
            ccs.add(m["cc"])
        if m["lon"] is not None and m["kind"] not in ("country", "continent", "world"):
            points.append(Place(m["kind"], m["name"], lon=m["lon"], lat=m["lat"]))
    here, there, by = _limit("place_same_area"), _limit("place_same_country"), _limit("place_near")

    def weight(p: Place) -> float:
        w = 1.0
        if (p.code or "-") in a1s or (p.a1 or "-") in a1s:
            w *= here
        if (p.cc or "-") in ccs:
            w *= there
        close = min((_km(p, q) for q in points), default=math.inf) / _limit("place_near_km")
        return w * (1 + (by - 1) * max(0.0, 1.0 - close))
    return weight


def nearest(text: str, g: Gazetteer | None = None, n: int = 3) -> list[dict]:
    """The n places whose names are spelled most like this one, those in what follows the comma first, the better known first among equals."""
    g = g or gazetteer()
    head, _comma, qual = str(text).partition(",")
    key, inside = ARTICLE.sub("", fold(head)), scopes(qual, g) if qual.strip() else []
    if not key:
        return []
    scored, floor = [], _limit("place_name_alike")
    for name, rows in g.by_name.items():
        if abs(len(name) - len(key)) > max(3, len(key) // 2) or (name[:1] != key[:1] and name[-3:] != key[-3:]):
            continue
        s = alike(key, name)
        if s >= floor:
            p = max((g.places[i] for i in rows), key=_claim)
            scored.append((s + 0.02 * math.log10(max(_claim(p), 1)) + (0.5 if any(x.holds(p) for x in inside) else 0.0), p))
    out, seen = [], set()
    for s, p in sorted(scored, key=lambda sp: -sp[0]):
        label = _label(g, p)
        if label not in seen:
            seen.add(label)
            out.append(_said(g, p, min(s / 2, 0.5)))
        if len(out) == n:
            break
    return out


WORD = re.compile(r"[^\W_][\w'’\u02bb.-]*", re.UNICODE)


def mentions(text: str, *, g: Gazetteer | None = None, base: Path | None = None) -> list[dict]:
    """The places a sentence names, longest names first: words that begin with a capital letter (or are in a script without capitals) and are
    the name of a country, an area, a region or a city of some size. Two of one name are settled by the rest of the sentence's places. A word that
    is a theme's own is the subject, not the place of its name (Rivers and Lakes are states)."""
    from resolve_needs import subject_words
    g, subjects = g or gazetteer(base), subject_words()
    toks = [(m.group(0).strip(".'-’"), m.start(), m.end()) for m in WORD.finditer(str(text or ""))]
    out, i = [], 0
    while i < len(toks):
        hit = None
        for n in range(min(6, len(toks) - i), 0, -1):
            first = toks[i][0]
            last = toks[i + n - 1][0]
            if not first or not (first[0].isupper() or not first[0].isascii()) or not last or (n > 1 and last[0].islower() and fold(last) not in LOWER_ENDS):
                continue
            span = str(text)[toks[i][1]:toks[i + n - 1][2]].strip(" .,;")
            if "," in span or fold(span) in NOT_PLACES or n == 1 and tuple(words(span)) in subjects:
                continue
            rows = [p for p in g.named(fold(span)) if kinds()[p.kind]["tier"] <= 3 or p.kind in ("sea", "physical", "lake", "peak", "county")
                    or (p.kind == "city" and p.people >= _limit("place_city_people"))]
            if rows and (n > 1 or i > 0 or max(map(_claim, rows)) >= 1e6):
                hit = (n, _settle(rows, span)[0][0], span)
                break
        if hit:
            out.append({**_said(g, hit[1], 1.0), "asked": hit[2]})
            i += hit[0]
        else:
            i += 1
    return out


LOWER_ENDS = frozenset("metro area region county province state sea ocean basin delta peninsula islands".split())
# words that begin a sentence or a title and are also towns
NOT_PLACES = frozenset("""of in by for on at to is are or and the a an how where what who when why map maps show make most every our my we they reading mobile nice bar male best rail bus train
time population north south east west central upper lower new old great greater people age data year march may june july august monday friday sunday city town state county region district""".split())
