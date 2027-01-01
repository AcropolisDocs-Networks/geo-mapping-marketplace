"""names: which names a map carries, decided once for the sheet, the page, the phone and the video (5.29.0).

Each output used to choose its own: the sheet knew a name was said twice only when both spellings were alike to the letter, the page named
the junk rows of a gazetteer, and both filled the margins with towns the map is not about while its own capital gave way to a symbol. The
choices are here:

  key, same_place    when two names are one place ("Gustavo A. Madero" and "Gustavo Adolfo Madero", "Paris 13 Gobelins" and "Paris 13e
                     Arrondissement", "София" and "СОФИЯ")
  junk               a row of a gazetteer that is a code or a letter and not a name
  Subject            the area the map is about, and whether a place lies in it
  outside_cap        how many names of places outside it a view may carry
  must               the places a view may not leave out: a capital, the largest towns of the subject
  town_tier          the rank of a town by its people
  ashore             a town of the coast stands on the land that is drawn
  ink                the ink and the halo a name takes on the ground it stands on

Nothing here draws: map_render, webmap and the video read it.
"""
from __future__ import annotations

import math
import re
import unicodedata

import colorlib
import geom as gk
import limits
import numpy as np
import shapely

SUBJECT_REACH = limits.get("subject_reach_share")
SUBJECT_WHOLE = limits.get("subject_whole_view")
OUTSIDE_SHARE = limits.get("names_outside_share")
OUTSIDE_MIN = int(limits.get("names_outside_min"))
MUST = int(limits.get("names_must"))
COAST_MM, COAST_KM = limits.get("names_coast_mm"), limits.get("names_coast_km")
CAPITALS_MAX = int(limits.get("capitals_named_countries_max"))   # a map of so many countries names the capital of each
FEW_SEATS = int(limits.get("seats_named_states_max"))   # a map of so many states or regions names their seats

FOLD = str.maketrans({"ø": "o", "Ø": "o", "ł": "l", "Ł": "l", "đ": "d", "Đ": "d", "ð": "d", "Ð": "d", "þ": "th", "Þ": "th", "ß": "ss", "æ": "ae", "Æ": "ae",
                      "œ": "oe", "Œ": "oe", "ı": "i", "ħ": "h", "’": " ", "'": " ", "`": " ", "ʻ": "", "ʼ": ""})

# Cyrillic letters as the Latin alphabets beside them write them, their marks set aside, so "Пећ" and "Peć" compare as one name
CYRILLIC = str.maketrans("абвгдезиклмнопрстуфхцчшжјћђыэі", "abvgdeziklmnoprstufhccszjcdyei")
CYRILLIC.update(str.maketrans({"љ": "lj", "њ": "nj", "џ": "dz", "ю": "ju", "я": "ja", "щ": "st", "ъ": "a", "ь": ""}))

# Words that say what kind of place it is, not which: a name with one more of them is the same place
SHARE_WORDS = frozenset("most much all half part parts some rest north south east west northern southern eastern western edge centre center".split())      # "Most of Texas" says Texas
KIND_WORDS = frozenset("""
    subzone zone planning area district ward quarter neighbourhood neighborhood precinct estate borough city town village municipality
    municipio municipality municipal ciudad delegacion alcaldia colonia barrio villa comuna comune commune ville arrondissement arr quartier faubourg
    stadt stadtteil bezirk gemeinde kreis stadsdeel gemeente kommune kommun kunta obec grad oblast raion rayon okrug prefecture ken shi ku
    county parish state province region metropolitan metro greater administrative sector secteur sector
""".split())
# Joining words, dropped when two names are compared
SMALL_WORDS = frozenset("the of de del della delle di da do dos das du des la le les el los las en the and y et und van der den het l d s a".split())
_CODE = re.compile(r"^(?:[A-Z]{1,3}[ .-]?)?\d[\d .\-/]*[A-Z]?$|^(?:ct|bg|tract|block|zone|area|sector|secteur|sec|lot|unit|parcel|plot|phase|section)\.?\s+(?:[A-Z]|[\dIVX]+[A-Za-z]?)$", re.IGNORECASE)
_GROUNDS = re.compile(r"\b(?:medical cent(?:er|re)|healthcare system|campus|university)$|^university of\b", re.IGNORECASE)
_ROOM = int(limits.get("name_letters_min"))   # a name in a script with letters is at least this long, or it is one of the short names that exist
SHORT_NAMES = frozenset({"a", "y", "i", "o", "bo", "ii", "au", "uz", "ae", "li", "lo", "ur", "is", "ede", "as", "os", "by", "ry", "gy", "hof", "goa"})


def key(name) -> str:
    """A name for comparing: case, accents, punctuation and spacing set aside, in any script ("Bremerton" and "BREMERTON", "София" and
    "СОФИЯ", "Tiranë" and "TIRANE")."""
    t = unicodedata.normalize("NFKD", str(name).translate(FOLD))
    t = "".join(ch for ch in t if not unicodedata.combining(ch)).casefold().translate(CYRILLIC)
    parts = [re.sub(r"[\W_]+", " ", p).strip() for p in t.split("/")]          # a place's name in two languages stays two names
    return " / ".join(p for p in parts if p)


def bare(name) -> str:
    """A name without what tells it from its namesakes: "Wick (Highland)" is Wick."""
    return re.sub(r"(?<=\S)\s*\([^()]*\)\s*$", "", str(name))


def words(name) -> list[str]:
    """The words of a name that say which place it is: no kind words, no joining words, an ordinal as its number ("13e" is "13")."""
    ws = [WRITTEN_OUT.get(w) or re.sub(r"^(\d+)(?:st|nd|rd|th|e|er|eme|ere|o|a|º|ª)$", r"\1", w) for w in key(name).split()]
    keep = [w for w in ws if w not in KIND_WORDS and w not in SMALL_WORDS]
    return keep or [w for w in ws if w not in SMALL_WORDS] or ws


RIVER_WORDS = re.compile(r"(?i)\b(?:rivers?|creek|brook|bayou|fork|canal|channel|wash|slough|arroyo|run|branch|rio|río|fleuve|rivi[eè]re|kill|aqueduct|strait)\b")
SAYS_RIVER = ("US", "CA", "AU", "NZ", "ZA")        # where a river's name is said with the word after it


def river_name(name: str, lon: float, lat: float) -> str:
    """A river as a point label says it: "Green River", not "Green", which reads as a town or a colour (5.29.0, first pass 47-41, 70-32). A sheet
    writes the name along the river itself, which says what it is."""
    import geo_locale
    if RIVER_WORDS.search(name) or geo_locale.country_at(lon, lat) not in SAYS_RIVER:
        return name
    return f"{name} River"


def _spelt(ws: list) -> str:
    """Words with a letter and the two letters it is also written as read alike: Århus and Aarhus, Köln and Koeln."""
    return re.sub(r"([aou])e|aa", lambda m: m.group(1) or "a", "".join(ws))


def areas_named(plan) -> int:
    """How many of the data's areas the map names (`labels` on a layer of areas)."""
    import map_plan as mp
    by = {str(lb.get("layer")): lb for lb in (getattr(plan, "spec", None) or {}).get("labels") or [] if isinstance(lb, dict)}
    return sum(int(mp.label_rows(by[l.id], l.gdf, l.id).sum()) for l in getattr(plan, "layers", None) or [] if l.kind == "polygon" and l.id in by and l.gdf is not None)


def by_town(areas, names, size):
    """The queue of areas for a name's room, as numbers, the largest first: the areas named for a large town they hold, by its people, and then the others by
    `size` (on a phone Odense and Aalborg gave way to Assens and to islands of a few thousand people)."""
    import geom as gk
    import map_plan as mp
    import numpy as np
    import shapely
    size = np.asarray(size, dtype=float)
    if not len(size) or areas.crs is None or all(str(n).strip().isdigit() for n in names):
        return size
    try:
        towns = mp.load_ref_layer(mp.NAMES_REFS["places"])[0]
        towns = towns[towns["pop_max"] >= TOWN_PEOPLE]
        shapes = gk.valid(np.asarray(gk.degrees(areas).geometry.values, dtype=object))
        at, held = shapely.STRtree(towns.geometry.values).query(shapes, predicate="intersects")
    except Exception:  # noqa: BLE001 - the queue by size serves
        return size
    people = np.zeros(len(size))
    for i, k in zip(at.tolist(), held.tolist(), strict=True):
        row = towns.iloc[k]
        if key(names[i]) in variants(row) or same_place(names[i], row["name"]):
            people[i] = max(people[i], float(row["pop_max"]))
    return np.where(people > 0, float(np.nanmax(np.abs(size))) + 1.0 + people, size)


def _area_and_its_city(area, city) -> bool:
    """KANSAS and Kansas City, QUÉBEC and Québec City: an area is written in capitals on the map, and the city beside it bears its name."""
    a, c = str(area).strip(), str(city).strip()
    return a.isupper() and not c.isupper() and c.casefold() == f"{a} city".casefold()


def same_place(a, b) -> bool:
    """Whether two names say one place, for two points close together: the same words whatever the kind words round them, an initial for a
    given name, or a numbered district written with and without its own name. "North Vancouver" is not "Vancouver", and "South Tucson"
    is not "Tucson". A place written in two languages ("Pejë / Peć") is the place of either name."""
    a, b = bare(a), bare(b)
    if "/" in f"{a}{b}":
        pa, pb = ([x for x in str(n).split("/") if x.strip()] for n in (a, b))
        return any(same_place(x, y) for x in pa for y in pb)
    wa, wb = words(a), words(b)
    if not wa or not wb or _area_and_its_city(a, b) or _area_and_its_city(b, a):
        return False
    if wa == wb or "".join(wa) == "".join(wb) or _spelt(wa) == _spelt(wb):
        return True
    if abs(len(wa) - len(wb)) == 1 and max(wa, wb, key=len)[:-1] == min(wa, wb, key=len) and max(wa, wb, key=len)[-1] in STOP_WORDS:
        return True                                       # "Tempe Junction" with Tempe's own people beside "Tempe"
    for qa, qb in ((wa, wb), (key(a).split(), key(b).split())):     # "Gustavo A. Madero": the A is an initial there, and not a joining word
        if len(qa) == len(qb) > 1 and all(x == y or (min(len(x), len(y)) == 1 and x[0] == y[0]) for x, y in zip(qa, qb, strict=True)):
            return any(len(x) > 1 and x == y and x not in KIND_WORDS and x not in SMALL_WORDS for x, y in zip(qa, qb, strict=True))
    na, nb = [w for w in wa if w.isdigit()], [w for w in wb if w.isdigit()]
    if na and na == nb:                                   # "Paris 13 Gobelins", "Paris 13": one numbered district
        short, long_ = sorted((wa, wb), key=len)
        return len(short) > 1 and short == long_[:len(short)]
    return False


def said_longer(name: str, placed: dict, area) -> str:
    """The name of `placed` ({name: [(x, y)]}) that says the same place inside `area`, or `name`: WESTMINSTER stood over "City of Westminster"."""
    import shapely
    if name in placed:
        return name
    return next((k for k, at in placed.items() if same_place(k, name) and any(area.contains(shapely.Point(q)) for q in at)), name)


WRITTEN_OUT = {"st": "saint", "ste": "sainte", "mt": "mount", "ft": "fort"}   # St. George and Saint George are one town
STOP_WORDS = frozenset("junction station siding halt depot".split())   # the railway's word after a town's own name
LAND_WORDS = frozenset("""highlands uplands lowlands mountains hills fells moors alps range plateau desert peninsula islands island coast valley basin delta
    bay gulf strait sound sea ocean lake lakes mount cape river trench glacier forest canyon""".split())
_RUN = re.compile(r"\b[A-Z][\w'’-]*(?:\s+(?:of\s+(?:the\s+)?)?[A-Z][\w'’-]*)+")
_OPENERS = frozenset("the a an of in on at from to across along over under through around beyond near past most all both each its their".split())


def said_lands(text, told="") -> list[str]:
    """The stretches of land and water a sentence names by their kind ("the Scottish Highlands", "the Lake District"), but for those `told`
    (a title) says as well."""
    out = []
    for run in _RUN.findall(str(text or "")):
        head, of, tail = run.partition(" of ")
        ws = (run if key(head).split()[-1:] and key(head).split()[-1] in LAND_WORDS else tail or head).split() if of else run.split()
        while ws and ws[0].casefold() in _OPENERS:
            ws = ws[1:]
        name = re.sub(r"['’]s$", "", " ".join(ws))
        if len(ws) > 1 and LAND_WORDS & {key(ws[0]), key(name.split()[-1])} and key(name) not in key(told) and name not in out:
            out.append(name)
    return out


def _outlines(lines) -> bool:
    """Whether a layer of lines is the edges of areas: most of its lines end where they begin."""
    import shapely
    parts = shapely.get_parts(shapely.line_merge(lines.geometry.to_numpy()))
    closed = shapely.is_closed(parts)
    return bool(closed.sum() > (~closed).sum())


def _larger_places(said: list):
    """(the names of `said` that a country or a state of the United States has, {name: outline} of the world's states and provinces that have one)."""
    import geo_locale
    import map_plan as mp
    import map_render as mr
    lands = {key(n) for n in set(mr.country_names()) | set(geo_locale.state_names())}
    units, held = {}, set(said)
    try:
        g = mp.load_ref_layer(mp.NAMES_REFS["admin1_world"])[0]
        for c in ("name", "name_en"):
            if c in g.columns:
                units |= {key(n): shape for n, shape in zip(g[c], g.geometry, strict=True) if isinstance(n, str) and n in held and shape is not None}
    except Exception:  # noqa: BLE001 - no outlines here: the countries and the American states serve
        pass
    return {n for n in said if key(n) in lands}, units


def _one_place(rows) -> bool:
    """Whether areas of one name are one place: its parts, or its area in one year and the next; not the 30 counties called Washington."""
    g = rows.geometry
    if len(rows) < 2 or len(rows.drop(columns=g.name).astype(str).drop_duplicates()) == 1:
        return True
    return bool(g.intersects(g.iloc[int(np.argmax(g.area.to_numpy()))]).all())


AREA_KINDS = "County|Parish|Borough|District|Municipality"


def _areas_meant(gdf, col: str, said: list, told: str) -> list:
    """Of the names a sentence says, those that mean an area of this layer. A name of several areas means none of them, and the name of a
    country, a state or a province means that, but where the sentence says otherwise ("Washington County"), the area is the state itself
    (Berlin) or the layer's areas are states ("Washington" named 30 counties)."""
    if not said:
        return said
    own = list(dict.fromkeys(gdf[col].dropna().astype(str)))
    lands, units = _larger_places(own)
    if len({key(n) for n in own if n in lands or key(n) in units}) * 2 > len(own):
        return said
    out = []
    for n in said:
        rows = gdf[gdf[col].astype(str) == n]
        by_kind = re.search(rf"\b{re.escape(n)} (?:{AREA_KINDS})\b", told)
        if n in lands and not by_kind or not _one_place(rows):
            continue
        unit = units.get(key(n))
        if unit is not None and not by_kind:
            here = shapely.union_all(gk.valid(np.asarray(gk.degrees(rows).geometry.values, dtype=object)))
            if shapely.intersection(here, shapely.make_valid(unit)).area * 2 < unit.area:
                continue                                   # the municipality of Utrecht is not its province
        out.append(n)
    return out


def label_what_is_said(plan) -> None:
    """A river, a road or an area of the map's own layers that the title or the message says by its name is labelled, where its layer is not
    (the Dender, in the message and the subtitle, had no name on the map)."""
    from chart_symbols import name_column
    from display import past
    spec = plan.spec or {}
    block = (spec.get("elements") or {}).get("title")
    told = " ".join([str(spec.get("message") or ""), *(str(v) for v in (block.values() if isinstance(block, dict) else [block or ""]))])
    labelled = {str(lb.get("layer")) for lb in spec.get("labels") or [] if isinstance(lb, dict)}
    for l in plan.layers:
        if l.id in labelled or l.kind not in ("line", "polygon") or l.gdf is None or len(l.gdf) < (2 if l.kind == "polygon" else 1) or l.role in ("contour", "labels"):
            continue
        if l.kind == "polygon" and getattr(l, "emphasis", "primary") == "background":
            continue                                       # the ground's countries and states have the map's own names: AUSTRALIA beside "Japan"
        if l.kind == "line" and _outlines(l.gdf):
            continue                                       # areas drawn by their edges: "Boston" along its own border; the map names the town itself
        col = name_column(l.gdf)
        if col and past.realms(plan, l):                   # the message named the Ottomans, and no other realm had a name
            spec.setdefault("labels", []).append({"layer": l.id, "field": col})
            plan.notes.append(f"layer '{l.id}': its realms are named where they have room, for today's countries are left out (labels: on this layer replaces it)")
            continue
        said = [n for n in dict.fromkeys(l.gdf[col].dropna().astype(str)) if n[:1].isupper() and len(n) >= SAID_NAME_LETTERS and re.search(rf"\b{re.escape(n)}\b", told)] if col else []
        if l.kind == "polygon":
            said = _areas_meant(l.gdf, col, said, told)
        if 0 < len(said) <= SAID_NAMES_MAX:
            spec.setdefault("labels", []).append({"layer": l.id, "field": col, "where": {col: said}})
            plan.notes.append(f"layer '{l.id}': {', '.join(said)} named on the map, as the title or the message names it (labels: on this layer replaces it)")


def register_mark(values) -> str:
    """The letter a register puts after its names for its own use, with its space (" A" for SMHI's automatic stations: "Nattavaara A"), or "": the same
    single capital at the end of many of them, and most often with no other name that differs by it alone."""
    held = [str(v).strip() for v in values if isinstance(v, str)]
    ends = [m.group(1) for v in held if (m := _REGISTER.search(v))]
    if not ends:
        return ""
    top = max(set(ends), key=ends.count)
    if ends.count(top) < REGISTER_MIN or ends.count(top) < REGISTER_SHARE * len(held) or ends.count(top) < 0.8 * len(ends):
        return ""
    return f" {top}"


def own_word(name) -> str:
    """A stretch of land by its own word alone: "Kamchatka" of the Kamchatka Peninsula."""
    return " ".join(w for w in str(name).split() if key(w) not in LAND_WORDS and key(w) not in SMALL_WORDS)


_REGISTER = re.compile(r"\w{3,}.* ([A-Z])$")
REGISTER_MIN = int(limits.get("register_mark_names_min"))
REGISTER_SHARE = limits.get("register_mark_share_min")
DIRECTIONS = frozenset("north south east west northern southern eastern western central upper lower great new old".split())   # no name by themselves


def region_said(name, text, taken=frozenset()) -> bool:
    """Whether a sentence names a stretch of land by its own word alone ("off Kamchatka", of the Kamchatka Peninsula), and that word is the name
    of nothing in `taken` (a country, a state: Alaska is not the Alaska Peninsula)."""
    bare = key(own_word(name))
    if not set(bare.split()) - DIRECTIONS:
        return False                                       # "North America's west coast" named the North Island "North"
    return bool(bare) and bare != key(name) and bare not in taken and re.search(rf"\b{re.escape(bare)}\b", key(text)) is not None


def junk(name) -> bool:
    """A gazetteer row that is not a name a reader knows: a single letter, a code ("Ct 0003", "SECTEUR R"), a bare number, a name with no
    capital in a script that has them, the grounds of a hospital or a university ("White River Junction VA Medical Center")."""
    s = str(name or "").strip()
    letters = [ch for ch in s if ch.isalpha()]
    if not letters or _CODE.match(s) or _GROUNDS.search(s):
        return True
    if ord(max(letters)) < 0x2000 and len(letters) < _ROOM and s.casefold() not in SHORT_NAMES:
        return True
    return len(letters) == 1 or (s.lower() == s and s.upper() != s)


_NUMBERED = re.compile(r"^(\S.*?)[ -]\d{1,3}(?:er|e|\.)?\b")


_MIDDLE = re.compile(r"^(\S.*) (?:Center|Centre|Downtown|Town)$")
_SIDE = re.compile(r"^(?:North|South|East|West|Upper|Lower|New) (\S.*)$")


def part_of(name, towns: set, pop: float | None = None) -> bool:
    """Whether a place is a part of a town that is named itself: a numbered one ("Paris 16 Passy" beside Paris) or, where its people are given and
    few, its middle ("Framingham Center" beside Framingham). Its sides are left alone: South Tucson is a town of its own. `towns`: the keys of the names on offer."""
    m = _NUMBERED.match(str(name)) or (pop is None or town_tier(pop) == "village") and _MIDDLE.match(str(name))
    return bool(m) and key(m.group(1)) in towns


def state_namesake(name, pop, lon: float, lat: float) -> bool:
    """A small town called as another state is (Florida, New York; Wyoming, Delaware) on a map of the United States: beside a story told by states
    its name reads as the state. A city of its own weight keeps its name (Kansas City is no namesake; New York is one with eight million)."""
    from tnm import _ABBR as STATES
    return key(name) in {key(s) for s in STATES} and -170.0 < float(lon) < -65.0 and 24.0 < float(lat) < 72.0 and float(pop or 0) < limits.get("namesake_town_people")


def beside_itself(items: list, near: float) -> list:
    """The names of `items` ({text, x, y, priority}) that only say a side of a town named within `near` and wanted more: South Peabody beside Peabody.
    Apart on a map drawn large enough, both are places to name."""
    at = {}
    for c in items:
        at.setdefault(key(c.text), []).append(c)
    out = []
    for c in items:
        m = _SIDE.match(str(c.text))
        if m and any(o.priority >= c.priority and math.hypot(o.x - c.x, o.y - c.y) <= near for o in at.get(key(m.group(1)), ())):
            out.append(c)
    return out


def variants(row) -> set[str]:
    """Every spelling a gazetteer row gives its place, as keys: a data label in one of them has said the place."""
    out = set()
    for c in getattr(row, "index", row):
        if str(c).lower().startswith("name") and isinstance(row[c], str):
            out |= {key(v) for v in re.split(r"[|;]", row[c]) if v.strip()}
    return out - {""}


def once(items: list, near: float, *, name=lambda i: i["name"], at=lambda i: (i["x"], i["y"]), scale: float = 1.0) -> tuple[list, int]:
    """One name a place: `items` in the order they are wanted, less those that say a place already kept within `near` (`scale` shrinks the
    first coordinate: degrees of longitude). -> (kept, how many were left out)."""
    kept, grid, gone = [], {}, 0
    cell = max(near, 1e-9)
    for it in items:
        x, y = at(it)
        x = x * scale
        gx, gy = math.floor(x / cell), math.floor(y / cell)
        close = (q for i in (-1, 0, 1) for j in (-1, 0, 1) for q in grid.get((gx + i, gy + j), ()))
        if any(math.hypot(qx - x, qy - y) <= near and same_place(qn, name(it)) for qx, qy, qn in close):
            gone += 1
            continue
        grid.setdefault((gx, gy), []).append((x, y, name(it)))
        kept.append(it)
    return kept, gone


# --------------------------------------------------------------------------------------------------------------- what the map is about
class Subject:
    """The area a map is about, in degrees: the region the request names, else the ground its own data stands on. `share`: how much of the
    view it takes; None for a map whose view is all subject (a world map, a map cut to its data)."""

    def __init__(self, shape, view):
        self.shape = shape
        self.view = view
        self.home: tuple | None = None                     # (the region's countries, the name of its only state), where the region is made of them
        shapely.prepare(shape)

    def holds(self, lon: float, lat: float) -> bool:
        return bool(self.shape.intersects(shapely.Point(float(lon), float(lat))))

    def holds_all(self, lons, lats):
        return shapely.intersects_xy(self.shape, lons, lats)


def subject(plan, view) -> Subject | None:
    """The map's subject inside `view` (west, south, east, north), or None when the subject fills it: then no place is outside."""
    box = shapely.box(*view)
    reg = getattr(plan, "region", None)
    shape = None
    if reg is not None and getattr(reg, "geometry", None) is not None and not _is_box(plan) and str(getattr(reg, "name", "") or "") != "World":
        shape = shapely.make_valid(shapely.simplify(reg.geometry, max(box.area, 1e-9) ** 0.5 / 400))
    if shape is None:
        shape = _data_ground(plan, box)
    if shape is None or shape.is_empty:
        return None
    reach = max(view[2] - view[0], view[3] - view[1]) * SUBJECT_REACH
    shape = gk.widened(shape, reach)
    part = shape.intersection(box)
    if part.is_empty or part.area >= SUBJECT_WHOLE * box.area:
        return None
    about = Subject(shape, tuple(view))
    about.home = home(plan)
    return about


def home(plan) -> tuple[set, str | None]:
    """(the countries a map is about, the name of its only state): the region's, else those its own areas lie in."""
    reg = getattr(plan, "region", None)
    if reg is None or not getattr(reg, "countries", None):
        return _countries_of_areas(plan), None
    one = len(list(getattr(reg, "admin1", None) or [])) == 1 and len(getattr(reg, "members", None) or []) == 1
    return {str(c).upper() for c in reg.countries}, str(reg.name) if one else None


def _countries_of_areas(plan) -> set:
    """The countries the areas of a map lie in, where the request names no region: the counties of the south of California are American, and Tijuana, a
    mile past them, was named as one of their towns. Empty where the map shows points or lines as well: those go where they go, and the lakes of the
    Amazon's rivers, or two disputed areas of the Balkans, are not what such a map is about."""
    import geo_locale
    if (kept := getattr(plan, "_area_countries", None)) is None:
        kept = set()
        data = [l for l in getattr(plan, "layers", None) or [] if l.role not in ("context", "contour", "hillshade", "labels") and getattr(l, "emphasis", "primary") != "background"
                and getattr(l, "gdf", None) is not None and len(l.gdf) and l.gdf.crs is not None]
        for l in data if all(l.kind == "polygon" for l in data) else []:
            g = l.gdf.iloc[::max(1, len(l.gdf) // limits.get("area_country_samples"))]
            at = gk.measure(g[~(g.geometry.isna() | g.geometry.is_empty)].representative_point().to_frame("geometry"), "EPSG:4326").geometry
            kept |= {geo_locale.country_at(p.x, p.y) for p in at} - {None}
        plan._area_countries = kept
    return kept


def _is_box(plan) -> bool:
    import map_focus
    return map_focus.is_bare_box(plan)


def _data_ground(plan, box):
    """The ground the map's own data stands on inside the view: its areas themselves, a hull round its points and lines."""
    out = []
    for l in getattr(plan, "layers", None) or []:
        g = getattr(l, "gdf", None)
        if g is None or not len(g) or l.role in ("context", "contour", "hillshade", "labels") or getattr(l, "emphasis", "primary") == "background" or g.crs is None:
            continue
        w = gk.measure(g, "EPSG:4326").geometry.values
        hl = getattr(l, "highlight", None)
        w = [q for q in w if q is not None and not q.is_empty][:20000]
        if not w or hl is not None and not len(hl):
            continue
        whole = shapely.union_all([shapely.box(*q.bounds) for q in w]) if len(w) > 400 and l.kind == "polygon" else None
        hull = whole if whole is not None else shapely.union_all(shapely.make_valid(w)) if l.kind == "polygon" else _hull(
            shapely.get_coordinates(w)[::max(1, len(w) // 5000)], getattr(plan, "crs", None))
        hull = shapely.make_valid(hull).intersection(box)
        if not hull.is_empty:
            out.append(hull)
    return shapely.union_all(out) if out else None


def _hull(xy, crs):
    """The hull of points in degrees as the map's own middle sees them: cables from Japan to California span the Pacific and not the rest of
    the world. A hull across 180 degrees comes back in its two parts."""
    from shapely import affinity
    xy = np.asarray(xy, dtype=float)
    try:
        mid = float(gk.projection(crs).lon0) if crs is not None else 0.0
    except Exception:  # noqa: BLE001 - a projection that says no middle: Greenwich
        mid = 0.0
    x = (xy[:, 0] - mid + 180.0) % 360.0 - 180.0
    if np.ptp(x) >= np.ptp(xy[:, 0]):
        return shapely.convex_hull(shapely.multipoints(xy))
    hull = affinity.translate(shapely.convex_hull(shapely.multipoints(np.column_stack([x, xy[:, 1]]))), xoff=mid)
    world = shapely.box(-180, -90, 180, 90)
    return shapely.union_all([affinity.translate(hull, xoff=k).intersection(world) for k in (-360.0, 0.0, 360.0)])


def beside_the_subject(about: Subject | None, at) -> bool:
    """Whether a name at `at` (lon, lat) stands outside the map's subject: it is then as quiet as the towns there. Ireland was the darkest
    name on a map of Great Britain."""
    return about is not None and at is not None and not about.holds(*at)


def home_of(about: Subject | None, at) -> bool | None:
    """Whether a name belongs to the map's subject by the ground it names, wherever its letters fell: an island group's stands on the sea.
    None where the map has no subject of its own or the name no ground."""
    return None if about is None or at is None else bool(about.holds(*at))


def of_the_kinds(towns: list, places: str) -> list:
    """A page's towns [(x, y, name, people, capital ...)] under `places: major` or `capitals`: the sheet's meaning of the two words, no small town
    however near the page is."""
    if places not in ("major", "capitals"):
        return towns
    return [w for w in towns if w[4] or places == "major" and town_tier(float(w[3] or 0)) == "city"]


def _mp_country(code: str) -> str:
    import map_plan as mp
    return mp.country_name(code, {"language": "en"})


def across_the_border(sel, home):
    """Which places lie in another country than the map's region, or in another state than its only one, by the gazetteer's own word: a drawn border is a
    simplified one, and Agua Prieta in Mexico stood inside Arizona's. `home`: (the region's countries, the name of its only state or None)."""
    out = np.zeros(len(sel), dtype=bool)
    if not home or not home[0] or "iso_a2" not in sel.columns:
        return out
    iso = sel["iso_a2"].fillna("").astype(str).str.strip().str.upper()
    known = ~iso.isin(["", "NAN", "NONE", "-99"])
    out |= (known & ~iso.isin(home[0])).to_numpy()
    if not known.all():                                    # a town of GeoNames or one looked up comes without its country: by where it stands
        import geo_locale
        at = gk.measure(sel[~known.to_numpy()], "EPSG:4326").geometry
        # ...or by the country's name where it has no code of its own in the table: Kosovo's capital was written as one of Italy's
        own = {key(_mp_country(c)) for c in home[0]}
        said = sel["adm0name"].fillna("").astype(str)[~known.to_numpy()] if "adm0name" in sel.columns else [""] * len(at)
        out[~known.to_numpy()] = [bool(n) and key(n) not in own if n else geo_locale.country_at(p.x, p.y) not in home[0] | {None} for n, p in zip(said, at, strict=True)]
    if home[1] and "adm1name" in sel.columns:
        state = sel["adm1name"].fillna("").astype(str).map(key)
        if (state == key(home[1])).any():               # the gazetteer writes the state's name as the region does
            out |= (known & (state != "") & (state != key(home[1]))).to_numpy()
    return out


def outside_cap(inside: int) -> int:
    """How many names of places outside the subject a view may carry beside `inside` names of places in it."""
    return max(OUTSIDE_MIN, int(round(inside * OUTSIDE_SHARE / (1.0 - OUTSIDE_SHARE))))


def must(rows: list, inside, *, pop, capital, seat=lambda r: False, n: int = MUST) -> set[int]:
    """The places a view may not leave out, as positions in `rows`: its largest towns (`n`) and a capital inside the subject; the seat of a
    state or a region (`seat`) too, on a map of one or two of them and not on a map of a country with fifty. On a map of more countries than
    CAPITALS_MAX the capitals have no such call: nineteen of them took the room of the trenches the map was about."""
    mine = [i for i, r in enumerate(rows) if inside(r)]
    top = sorted(mine, key=lambda i: -float(pop(rows[i]) or 0))[:n]
    seats, heads = {i for i in mine if seat(rows[i])}, {i for i in mine if capital(rows[i])}
    return {i for i in top if float(pop(rows[i]) or 0) > 0} | (heads if len(heads) <= CAPITALS_MAX else set()) | (seats if len(seats) <= FEW_SEATS else set())


def town_tier(pop: float) -> str:
    return "city" if pop >= 1_000_000 else "town" if pop >= 50_000 else "village"


# --------------------------------------------------------------------------------------------------------------- how a name reads
def ink(ground: str | None, own: str, t: dict, *, base: str | None = None) -> tuple[str, str, float]:
    """(ink, halo, how much wider the halo) for a name whose own colour is `own` on `ground` (a class colour as drawn, a pixel of a picture;
    None: the map's plain land, `base`). The name keeps its own colour where that reads; else it takes the label ink; on a ground so dark
    that the label ink itself does not stand out, it turns light with a halo of the label ink, as the labels of the areas do."""
    base = base or t["land"]
    if ground is None:
        return own, base, 1.0
    want, seen = limits.get("text_contrast_min"), limits.get("graphic_contrast_min")
    if colorlib.contrast(own, ground) >= want:
        return own, t["background"], 1.0
    if colorlib.contrast(t["label"], ground) >= want:
        return t["label"], t["background"], 1.0
    if colorlib.contrast(t["label"], ground) >= seen:
        return t["label"], t["background"], 1.6
    return t["background"], t["label"], 1.2


def one_quiet_ink(grounds, own: str, t: dict) -> str:
    """One ink for the quiet names of the map's subject: their own, or the label ink for all of them where the fill under one takes it. Those with
    letters over the sea stayed grey beside black ones on the fill, as if they lay in another land."""
    return t["label"] if any(ink(g, own, t)[0] != own for g in grounds if g) else own


def one_ink(grounds, t: dict) -> str | None:
    """The one ink for the labels of a layer over all its fills as drawn: the dark one where it can be read on every fill, else the light one,
    else None (no single ink reads: each label takes its own). Numbers dark on some districts and white on others read as two kinds of district
    (first pass 47-40)."""
    seen = {g for g in grounds if g}
    for col in (t["label"], t["background"]):
        if seen and all(colorlib.contrast(col, g) >= limits.get("graphic_contrast_min") for g in seen):
            return col
    return None


def ashore(plan, x, y, reach: float):
    """Places on the coast stand on the land that is drawn: a point the drawn ground has in the sea, by no more than `reach` (the units of the
    map), goes to the nearest shore. A gazetteer's point is right for its own scale; on a closer or a coarser ground it can lie in the harbour.
    -> (x, y, how many moved); a point farther out (an island the ground leaves out) stays where it is."""
    x, y = np.array(x, dtype=float), np.array(y, dtype=float)
    land = next((b["gdf"] for b in plan.basemap or [] if b.get("kind") == "land" and b.get("gdf") is not None and len(b["gdf"])), None)
    if land is None or not len(x) or not reach > 0:
        return x, y, 0
    parts = shapely.get_parts(land.geometry.values)
    tree, pts = shapely.STRtree(parts), shapely.points(x, y)
    fine = np.isfinite(x) & np.isfinite(y)
    wet = fine.copy()
    wet[tree.query(pts, predicate="intersects")[0]] = False
    moved = 0
    for i in np.flatnonzero(wet):
        near = tree.query(pts[i], predicate="dwithin", distance=reach)
        if not len(near):
            continue
        shore = min((shapely.shortest_line(parts[k], pts[i]) for k in near), key=lambda ln: ln.length)
        (ax, ay), _ = shapely.get_coordinates(shore)
        x[i], y[i], moved = ax, ay, moved + 1
    return x, y, moved


def local_towns(window, *, top: int, taken: set | None = None, first=None, seats: set | None = None) -> tuple[list, dict | None, str | None]:
    """([(lon, lat, name, people, capital)], the library's entry, why none) for the towns of a window from GeoNames, the most people first,
    when its file is on this computer; a build never downloads it. Those `first(lon, lat)` holds come before the rest; `seats` is given the
    names of the seats of districts among them."""
    import map_plan as mp
    import map_render as mr
    import pandas as pd
    import ref_fetch
    for eid in mr.GEONAMES_TOWNS:
        try:
            e = ref_fetch.find_entry(eid)
            if ref_fetch.cached_path(e) is None:
                continue
            g, e = mp.load_ref_layer(eid)
        except Exception:  # noqa: BLE001 - not here: the next, or none
            continue
        g = gk.measure(g, "EPSG:4326")
        g = g.cx[window[0]:window[2], window[1]:window[3]]
        if not len(g) or "name" not in g.columns:
            continue
        pop = pd.to_numeric(g["population"], errors="coerce").fillna(0) if "population" in g.columns else pd.Series(0, index=g.index)
        g = g.assign(_pop=pop).sort_values("_pop", ascending=False)
        if first is not None:
            own = np.fromiter((p is not None and not p.is_empty and bool(first(p.x, p.y)) for p in g.geometry), bool, len(g))
            g = pd.concat([g[own], g[~own]])
        out, seen = [], set(taken or ())
        whole = {key(n) for n in g["name"].astype(str)}
        kinds = g["feature_code"].astype(str) if "feature_code" in g.columns else pd.Series("", index=g.index)
        for nm, p, geom, kind in zip(g["name"].astype(str), g["_pop"], g.geometry, kinds, strict=True):
            nm = re.sub(r"\s*\([^()]*\)\s*$", "", nm) or nm      # "Puerto Escondido (Tepeolulco Puerto Escondido)": the second says it again
            k = key(nm)
            if k in seen or geom is None or geom.is_empty or junk(nm) or kind in ("PPLX", "PPLQ", "PPLH", "PPLW") or part_of(nm, whole, float(p)):
                continue                                 # a section of a town, an abandoned one: not a town
            seen.add(k)
            out.append((float(geom.x), float(geom.y), nm, int(p), kind in ("PPLC", "PPLA")))
            if seats is not None and kind == "PPLA2":
                seats.add(nm)
            if len(out) >= top:
                break
        return out, e, None
    return [], None, ("town names past the bundled places need GeoNames' towns on this computer: "
                      f"ref_fetch.py fetch {mr.GEONAMES_TOWNS[0]}, then build the map again")


# --------------------------------------------------------------------------------------------------------------- a page's names
def _page_ashore(plan, places: list) -> int:
    """`ashore` for a page's towns, whose points are longitude and latitude."""
    import geopandas as gpd
    if not places or not plan.basemap:
        return 0
    on_map = gk.measure(gpd.GeoSeries(shapely.points([f["geometry"]["coordinates"][:2] for f in places]), crs="EPSG:4326").to_frame("geometry"), plan.crs)
    metre = 1.0 if on_map.crs.is_projected else 1 / (1000.0 * gk.KM_PER_DEG_LON)
    old = shapely.get_coordinates(on_map.geometry.values)
    if len(old) != len(places):
        return 0
    x, y, n = ashore(plan, old[:, 0], old[:, 1], COAST_KM * 1000.0 * metre)
    if n:
        back = shapely.get_coordinates(gk.degrees(gpd.GeoSeries(shapely.points(x, y), crs=on_map.crs).to_frame("geometry")).geometry.values)
        for f, moved, ll in zip(places, (x != old[:, 0]) | (y != old[:, 1]), back, strict=True):
            if moved:
                f["geometry"]["coordinates"] = [round(float(v), 5) for v in ll]
    return n


def page_names(plan, feats: list, view, fit: float, about, said: list, areas: list | None = None) -> tuple[list, dict]:
    """The names of a page (GeoJSON points, the most wanted first), after the choices the sheet makes: no junk rows, one name a place, none a
    data label already gives (`said`: [(key, lon, lat)]), the places of the subject first at the opening view with its capital and largest
    towns always there (`must`), and those outside it few and quiet (`out`) until the page is zoomed. -> (the names, what was left out)."""
    stats: dict = {}
    w, h = view[2] - view[0], view[3] - view[1]
    k = math.cos(math.radians(max(-80.0, min(80.0, (view[1] + view[3]) / 2))))
    near = max(0.02, 0.06 * max(w * k, h))
    at = lambda f: tuple(f["geometry"]["coordinates"][:2])                      # noqa: E731
    text = lambda f: f["properties"]["name"]                                    # noqa: E731
    n0 = len(feats)
    feats = [f for f in feats if f["properties"]["kind"] not in ("place", "hood") or not junk(text(f))]
    towns = {key(text(f)) for f in feats if f["properties"]["kind"] == "place"}
    feats = [f for f in feats if f["properties"]["kind"] != "place" or not part_of(text(f), towns)]
    stats["not_a_name"] = n0 - len(feats)
    if said:
        n1 = len(feats)
        feats = [f for f in feats if f["properties"]["kind"] not in ("place", "hood")
                 or not any(math.hypot((x - at(f)[0]) * k, y - at(f)[1]) <= near and same_place(key_, text(f)) for key_, x, y in said)]
        stats["said_by_data"] = n1 - len(feats)
    order = {"place": 0, "hood": 1}
    towns = sorted((f for f in feats if f["properties"]["kind"] in order), key=lambda f: (order[f["properties"]["kind"]], -f["properties"]["prio"]))
    kept, twice = once(towns, near, name=text, at=at, scale=k)
    # quarters of one name across a city, with nothing to tell them apart: the first of them
    seen, single = set(), []
    for f in kept:
        q = key(text(f))
        if f["properties"]["kind"] == "hood" and q in seen:
            twice += 1
            continue
        seen.add(q)
        single.append(f)
    stats["said_twice"] = twice
    ids = {id(f) for f in single}
    feats = [f for f in feats if f["properties"]["kind"] not in order or id(f) in ids]
    places = [f for f in feats if f["properties"]["kind"] == "place" and view[0] <= at(f)[0] <= view[2] and view[1] <= at(f)[1] <= view[3]]
    stats["ashore"] = _page_ashore(plan, places)
    inside = (lambda f: True) if about is None else (lambda f: "abroad" not in f["properties"] and about.holds(*at(f)))
    for i in must(places, inside, pop=lambda f: f["properties"].get("pop") or 0, capital=lambda f: f["properties"]["tier"] == "capital",
                  seat=lambda f: bool(f["properties"].get("cap"))):
        places[i]["properties"].update(must=1, min_zoom=min(places[i]["properties"]["min_zoom"], max(0.0, float(fit) - 2.0)))
    for f in feats:                                         # a seat outside the subject, or one that stands first already, is a town like the others
        if "seat" in f["properties"] and ("must" in f["properties"] or not inside(f)):
            f["properties"].pop("seat")
    here = sorted((f for f in places if inside(f)), key=lambda f: -float(f["properties"].get("pop") or 0))[:OPEN_TOWNS]
    for f in here:                                         # a page of one county opened with two towns: its largest few are there from the first view
        f["properties"]["min_zoom"] = min(f["properties"]["min_zoom"], max(0.0, round(float(fit) - 0.1, 1)))
    if len(here) >= OPEN_TOWNS:                            # Nanterre and Saint-Denis gave way to Les Roches and Tête de Girafe
        for f in feats:
            if f["properties"]["kind"] == "hood" and not f["properties"].get("asis"):
                f["properties"]["min_zoom"] = round(max(f["properties"]["min_zoom"], float(fit) + HOODS_AFTER), 1)
    if about is not None:
        at_open = [f for f in feats if f["properties"]["kind"] in order and f["properties"]["min_zoom"] <= fit and "must" not in f["properties"]]
        cap = outside_cap(sum(1 for f in at_open if inside(f)) + sum("must" in f["properties"] for f in places))
        away = [f for f in feats if f["properties"]["kind"] in order and not inside(f)]
        for i, f in enumerate(sorted(away, key=lambda f: -f["properties"]["prio"])):
            f["properties"]["out"] = 1
            f["properties"]["prio"] = f["properties"]["prio"] / 1e3
            if i >= cap:
                f["properties"]["min_zoom"] = max(f["properties"]["min_zoom"], round(float(fit) + OUTSIDE_ZOOM, 1))
        stats["outside"] = len(away)
        for f in feats:                                    # a page about Canada opened with the Ohio and the Missouri: they come as it is zoomed
            if f["properties"]["kind"] in ("river", "lake") and not inside(f):
                f["properties"].update(out=1, prio=f["properties"]["prio"] / 1e3, min_zoom=max(f["properties"]["min_zoom"], round(float(fit) + OUTSIDE_ZOOM, 1)))
    elif view[2] > view[0]:                                # with no subject told, the frame of the data is one: the rest of a wide screen is quieter
        for f in feats:
            if f["properties"]["kind"] in ("river", "lake") and not (view[0] <= at(f)[0] <= view[2] and view[1] <= at(f)[1] <= view[3]):
                f["properties"]["min_zoom"] = max(f["properties"]["min_zoom"], round(float(fit) + OUTSIDE_ZOOM, 1))
    if areas and len(areas) >= limits.get("quarters_give_way_names_min"):
        import shapely                                     # where the data's own areas carry their names, the towns and units inside them wait for a closer view
        held = shapely.STRtree(areas)
        wide = w * k >= KEEP_TOWNS_DEG                # a page wider than a city keeps its largest towns: without them the reader knows no part of it
        for f in feats:
            p = f["properties"]
            if wide and "must" in p:
                continue
            if p["kind"] in ("place", "admin") and p["tier"] != "capital" and p["min_zoom"] <= fit + HOODS_AFTER and len(held.query(shapely.Point(at(f)), predicate="intersects")):
                p["min_zoom"] = round(float(fit) + HOODS_AFTER, 1)
                p.pop("must", None)
                stats["in_named_areas"] = stats.get("in_named_areas", 0) + 1
    for f in feats:
        for own in ("pop", "cap", "abroad"):
            f["properties"].pop(own, None)
    return feats, {a: b for a, b in stats.items() if b}


SAID_NAMES_MAX = int(limits.get("said_names_of_a_layer_max"))   # a layer of which a message says more names than this is labelled by the person
SAID_NAME_LETTERS = int(limits.get("said_name_letters_min"))   # a shorter name in a sentence may be a word of it
TOWN_PEOPLE = limits.get("area_named_for_town_people_min")   # a town of so many people puts the area named for it before the larger ones
OPEN_TOWNS = int(limits.get("page_open_towns_max"))   # so many of the subject's towns may show at the opening view, where they have room
KEEP_TOWNS_DEG = limits.get("page_areas_keep_towns_deg")   # a page this wide shows more than one city: its largest towns stay named among named areas
HOODS_AFTER = limits.get("page_quarters_after_zooms")   # where so many towns are named, their quarters wait this many zoom levels past the opening
OUTSIDE_ZOOM = limits.get("page_outside_after_zooms")   # a place outside the subject waits this many zoom levels past the opening, but for the few allowed
