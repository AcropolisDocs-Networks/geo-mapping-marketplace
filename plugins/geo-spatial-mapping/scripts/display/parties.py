"""display.parties: who a text names (5.27.0; library/publishers.yaml is the registry).

A source ("US Census Bureau, ACS 2020-2024, table B28002"), a licence's wording ("© Overture Maps Foundation; © OpenStreetMap contributors
(ODbL 1.0)") and a library entry's publisher all name holders in their own words. Three places read them, each with its own cut of the text:
the footer took a holder's name out of the middle of a sentence and left the rest with an open bracket, or filed one agency's data under
another; the page's corner kept the first name alone. This module is the one reader:

    leading(text)        the holder a text names first
    named(text)          every holder it names, in the order it names them
    parts(text)          the text cut into one piece a holder, never inside brackets; words that name no holder stay with the piece before them
    split_wording(text)  the same for a credit's wording: cut only where every piece names a holder
    label_of(text)       ("Elevation", "produced using ..."): a credit's lead label and its words
    own_words(text, pub) what a text says of itself round the mention of a base holder: "Walk times: Valhalla (FOSSGIS) on OpenStreetMap"
"""
from __future__ import annotations

import fnmatch
import functools
import re

JOINS = r"(?:on|from|via|with|using|by|and|over|of|after|in|courtesy)"
# the words a credit's label is made of ("Elevation:", "Land cover:", "Public transport data:"); a holder's own name before a colon
# ("US Census Bureau: ACS 5-year") is not one
LABEL = re.compile(r"^\s*((?:data\s+)?sources?|data|elevation(?: data)?|bathymetry|relief|imagery|climate|names|places|addresses|boundaries|"
                   r"historical boundaries|land cover|forest change|population|night lights|basemap|context|watersheds|geocoding|"
                   r"ancient world data|mobile coverage|wireless data network|public toilets|(?:public )?trans(?:it|port) data|fuente)\s*:\s*", re.I)


@functools.lru_cache(maxsize=1)
def registry() -> tuple:
    import gmap_common as gc
    p = gc.plugin_root() / "library" / "publishers.yaml"
    rows = list((gc.load_yaml(p) or {}).get("publishers") or []) if p.is_file() else []
    return tuple(rows)


@functools.lru_cache(maxsize=1)
def _patterns() -> tuple:
    """One pattern a match substring: it begins a word, and a short one ("REMA", "FCC") ends one too."""
    out = []
    for i, pub in enumerate(registry()):
        for m in pub.get("match") or []:
            m = str(m)
            left = r"(?<![A-Za-z0-9])" if m[:1].isalnum() else ""
            right = r"(?![A-Za-z0-9])" if len(m) <= 4 and m[-1:].isalnum() else ""
            out.append((i, re.compile(left + re.escape(m) + right, re.I)))
    return tuple(out)


def mentions(text) -> list[tuple[int, int, dict]]:
    """[(start, end, holder)]: the first mention of each holder a text names, in the order they stand. Where two begin together, or one lies
    inside the other, the longer one is meant ("NASA SEDAC" is CIESIN's, not NASA's); touching mentions of one holder are one
    ("U.S. Census" and "Census Bureau")."""
    t = str(text or "")
    spans = sorted(((m.start(), m.end(), i) for i, rx in _patterns() for m in rx.finditer(t)), key=lambda s: (s[0], -s[1]))
    kept: list[list[int]] = []
    for a, b, i in spans:
        if kept and b <= kept[-1][1]:
            continue
        if kept and a < kept[-1][1]:
            if i == kept[-1][2]:
                kept[-1][1] = b
            continue
        kept.append([a, b, i])
    out, seen = [], set()
    for a, b, i in kept:
        if i not in seen:
            seen.add(i)
            out.append((a, b, registry()[i]))
    return out


def named(text) -> list[dict]:
    return [p for _a, _b, p in mentions(text)]


def leading(text, entry_id: str | None = None) -> dict | None:
    """The holder a library entry belongs to (`ids`), else the one the text names first."""
    if entry_id:
        for pub in registry():
            if any(fnmatch.fnmatch(str(entry_id), g) for g in pub.get("ids") or []):
                return pub
    got = mentions(text)
    return got[0][2] if got else None


def by_key(key: str) -> dict | None:
    return next((p for p in registry() if p.get("key") == key or p.get("name") == key), None)


def id_of(pub: dict | None, name: str = "") -> str:
    """The holder's id: its registry name, or the words it stands under."""
    return "p:" + str(pub.get("key") or pub["name"]) if pub else "n:" + norm(name)


def norm(x) -> str:
    return re.sub(r"[^\w]+", " ", str(x or "").lower().replace("©", " "), flags=re.UNICODE).strip()


def product_of(pub: dict | None, *texts) -> str | None:
    if not pub or pub.get("products") == "none":
        return None
    blob = " ".join(str(x) for x in texts if x)
    for rule in pub.get("products") or []:
        m = str(rule.get("match", ""))
        if m and re.search(r"(?<![A-Za-z0-9])" + re.escape(m) + r"(?![A-Za-z0-9])", blob, re.IGNORECASE):
            return rule.get("product")
    return None


# ------------------------------------------------------------------------------------------------------------- cutting a text
def cuts(text: str, seps: str = r";|\||·") -> list[str]:
    """A text at its separators, never inside brackets ("Valhalla (FOSSGIS public server; OpenStreetMap data)" is one piece)."""
    out, cur, depth, i = [], "", 0, 0
    rx = re.compile(seps)
    while i < len(text):
        ch = text[i]
        if ch in "([":
            depth += 1
        elif ch in ")]":
            depth = max(0, depth - 1)
        m = rx.match(text, i) if depth == 0 else None
        if m and m.end() > i:
            out.append(cur)
            cur, i = "", m.end()
            continue
        cur += ch
        i += 1
    out.append(cur)
    return [x.strip() for x in out if x.strip()]


def _holders(text: str) -> list[dict]:
    return [p for p in named(text) if not p.get("maker")]


_PROPER = re.compile(r"^\W*(?:The\s+)?[A-Z][A-Za-z.&'\u2019-]+(?:\s+(?:(?:of|the|for|and|de|du|des|la)\s+){0,2}[A-Z][A-Za-z.&'\u2019-]+)+")


def names_someone(text) -> bool:
    """Whether a piece of a source names a holder: one the registry knows, or a proper name of two words or more ("National Park Service")."""
    return bool(named(text)) or bool(_PROPER.match(str(text or "")))


def parts(text) -> list[str]:
    """A source sentence as one piece a holder. It is cut at ";", at " and " where the words on both sides name holders of their own or begin
    with the same holder's name again, and at a comma that another holder's name and product follow ("OS Open Built Up Areas (Ordnance
    Survey), Overture Maps divisions, release 2026-11-18.0"). A piece that names no holder ("read 22 December") stays with the piece before it."""
    t = re.sub(r"\s+", " ", str(text or "")).strip().rstrip(".")
    if not t:
        return []
    pieces: list[str] = []
    for semi in cuts(t, r";"):
        joined: list[str] = []
        for x in cuts(semi, r"\sand\s(?=[A-Z0-9©]|drive |walk |bike |transit )"):
            last = _holders(joined[-1]) if joined else []
            here = _holders(x)
            own = here and (here[0] not in last or _own_maker(x)) and (last or _PROPER.match(joined[-1] if joined else ""))
            own = own or (_own_maker(x) and re.match(r"(?:drive|walk|bike|transit) ", x) and last)      # "... and drive times by openrouteservice"
            again = here and joined and _led_by(x, here[0]) and _led_by(joined[-1], here[0])
            if joined and (not (own or again) or _one_name(joined[-1], x)):
                joined[-1] += " and " + x
            else:
                joined.append(x)
        for x in joined:
            pieces += _listed(x)
    out: list[str] = []
    for x in (p for p in pieces if re.search(r"\w", p)):
        if out and not names_someone(x):
            out[-1] += "; " + x
        else:
            out.append(x)
    return out


def _one_name(a: str, b: str) -> bool:
    """Whether "a and b" is one holder's name, told by the initials in brackets behind it: "Canadian Radio-television and Telecommunications
    Commission (CRTC)" is not a "Canadian Radio-television" and a commission."""
    m = re.match(r"\s*([^()]*?)\s*\(([A-Z]{3,8})\)", b)
    if not m:
        return False
    heads = lambda t: "".join(w[0] for w in re.findall(r"[^\W\d_][\w'\u2019]*", t) if w[0].isupper())      # noqa: E731
    return heads(m[1]) != m[2] and (heads(a) + heads(m[1])).endswith(m[2])


def _led_by(x: str, pub: dict) -> bool:
    """Whether a text begins with a holder's own name ("US Census Bureau, 2020 voting districts")."""
    hit = next(iter(mentions(x)), None)
    return hit is not None and hit[2] is pub and not re.search(r"\w", x[:hit[0]]) and _is_name(x[hit[0]:hit[1]], pub)


def _listed(x: str) -> list[str]:
    """A piece cut at the commas where another holder begins with a product of its own; a name in a run of names ("NASA, USGS") is not cut."""
    out: list[str] = []
    bits = cuts(x, r",\s")
    for i, b in enumerate(bits):
        lead = next(iter(_holders(b)), None) if out else None
        if lead and not lead.get("maker") and lead not in _holders(out[-1]) and _holders(out[-1]) and _led_by(b, lead) and len(_rest_words(", ".join(bits[i:]), lead)) > 1:
            out.append(b)
        elif out:
            out[-1] += ", " + b
        else:
            out.append(b)
    return out


def unwrapped(text: str, head: str) -> str:
    """A product's words out of the bracket they begin with: "(Overpass, base 2026-12-01)" is "Overpass, base 2026-12-01"; a bracket that only
    repeats the holder goes ("(Meta Data for Good and CIESIN), general population")."""
    t = str(text or "").strip()
    if not t.startswith("("):
        return t
    j = _close(t, 0)
    inner, rest = t[1:j].strip(), t[j + 1:].strip(" ,;.")
    if not rest:
        return inner
    have = set(_bare(head).split())
    return rest if set(_bare(inner).split()) <= have else f"{inner}, {rest}"


def beside(text: str, pub: dict | None) -> str:
    """A product's words without its holder's name in their brackets, where they stand beside that name: "Rivers, 10m (Natural Earth 5.1.2)" is
    "Rivers, 10m (5.1.2)", and "World land, 50m (Natural Earth)" is "World land, 50m"."""
    if not pub or pub.get("maker"):
        return text
    said = {_bare(x) for x in (pub.get("name"), pub.get("short"), *(pub.get("aka") or [])) if x}

    def left(m) -> str:
        inner = m[2].strip()
        rest = "" if _bare(inner) in said else after_name(inner, pub)
        return m[0] if rest == inner else f"{m[1]}({rest})" if rest else ""
    return re.sub(r"(\s*)\(([^()]*)\)", left, str(text or "")).strip()


def _own_maker(x: str) -> bool:
    return any(p.get("maker") for p in named(x))


SENTENCE = r"\.\s+(?=(?i:(?:adapted|based|derived|contains|includes|with|powered\s+by)\b)|[A-Z][\w ,\-]{1,48}:\s)|(?<=\b(?:19|20)\d\d)\.\s+(?=[A-Z])"        # "... (ODbL). Heights: Copernicus DEM"
WHAT = r"[A-Z][\w ,\-]{1,48}:\s+(\S.*)"        # what a holder gave, in front of it, where a wording lists several


def bare(piece: str) -> str:
    """A piece of a joined credit without what it was given for: "stations: © OpenStreetMap contributors" is "© OpenStreetMap contributors"."""
    m = re.match(WHAT, piece, re.I)
    return m[1] if m and not named(piece[:m.start(1)]) and leading(m[1]) else piece


def split_wording(text) -> list[str]:
    """A credit's wording as its holders' own credits, each word for word. It is cut only where every piece names a holder: "© Overture Maps
    Foundation; © OpenStreetMap contributors (ODbL 1.0)" is two credits, "Contains OS data ...; contains Royal Mail data ..." is one."""
    t = "; ".join(x for x in cuts(str(text or "").strip().rstrip("."), ";") if re.search(r"\w", x)) if ";" in str(text or "") else str(text or "").strip().rstrip(".")
    ps = []
    for p in cuts(t):                                      # "... data (licence). Adapted from Statistics Canada, ..." credits a second holder
        said = cuts(p, SENTENCE)
        held = [leading(x) for x in said]
        if len(said) > 1 and all(held) and len({id(h) for h in held}) == len(held):
            ps += [bare(x) for x in said]
        else:
            ps.append(p)
    if len(ps) > 1 and all(named(p) for p in ps):
        out: list[str] = []
        for p in ps:
            if out and leading(p) is leading(out[-1]):
                out[-1] += "; " + p
            else:
                out.append(p)
        return out
    return [t] if t else []


def label_of(text) -> tuple[str | None, str]:
    """A credit's lead label and the words after it: ("Elevation", "Copernicus DEM ..."); (None, the text) where it has none."""
    t = str(text or "").strip()
    lab = None
    while True:
        m = LABEL.match(t)
        if not m or not t[m.end():].strip():
            return lab, t
        w = re.sub(r"\s+", " ", m.group(1)).strip()
        lab = lab or (w[:1].upper() + w[1:].lower())
        t = t[m.end():].strip()


def balanced(text: str) -> bool:
    depth = 0
    for ch in text:
        depth += ch in "(["
        depth -= ch in ")]"
        if depth < 0:
            return False
    return depth == 0


def without(text: str, pub: dict) -> str:
    """A text with the mention of a holder taken out as a whole: the joining words before it, "contributors" or "data" after it, and the
    piece of a bracket that names nothing else. What is left always has its brackets closed; the text comes back whole when it would not."""
    t = str(text)
    for a, b, p in mentions(t):
        if p is not pub:
            continue
        i = t.rfind("(", 0, a)
        if i >= 0 and t.find(")", i) >= b - 1 and t.count("(", i, a) - t.count(")", i, a) == 1:        # inside a bracket: its own piece goes
            j = _close(t, i)
            inner = [x for x in cuts(t[i + 1:j], r";|,") if not (pub in named(x) and len(_rest_words(x, pub)) < 2)]
            left = (t[:i].rstrip() + (f" ({', '.join(inner)})" if inner else "") + t[j + 1:]).strip()
        else:
            head = re.sub(r"[\s(,;:©\-]*(?:\b" + JOINS + r"\b[\s(,;:©\-]*)*$", "", t[:a], flags=re.I)
            tail = re.sub(r"^\s*(?:contributors|data)\b", "", t[b:], flags=re.I)
            tail = re.sub(r"^[\s,;.]+", " ", tail)
            left = (head + tail).strip()
        left = re.sub(r"\s{2,}", " ", left).strip(" ,;.")
        return left if balanced(left) else t
    return t


def _close(t: str, i: int) -> int:
    depth = 0
    for j in range(i, len(t)):
        depth += t[j] == "("
        depth -= t[j] == ")"
        if depth == 0:
            return j
    return len(t) - 1


def _rest_words(x: str, pub: dict) -> list[str]:
    """The words of a piece beside the holder's own mention, joining words and "data" aside."""
    for a, b, p in mentions(x):
        if p is pub:
            x = x[:a] + " " + x[b:]
            break
    return [w for w in re.findall(r"[A-Za-z]{2,}", x) if not re.fullmatch(JOINS + r"|data|contributors|the", w, re.I)]


def own_words(text, pub: dict) -> str | None:
    """What a source says of itself when it names a base holder after its own words ("Walk times: Valhalla (FOSSGIS) on OpenStreetMap"
    gives "walk times by Valhalla (FOSSGIS)"): the maker of a result, which rides along in the holder's credit. None when the source
    begins with the holder, or its own words name no maker ("Points of interest from OpenStreetMap")."""
    t = str(text or "").strip().rstrip(".")
    hit = next((s for s in mentions(t) if s[2] is pub), None)
    if hit is None:
        return None
    head = re.sub(r"[\s(,;:©\-]*(?:\b" + JOINS + r"\b[\s(,;:©\-]*)*$", "", t[:hit[0]], flags=re.I).strip()
    if len(re.findall(r"[A-Za-z]{2,}", head)) < 2 and not _own_maker(head):
        return None
    if not re.search(r"\s[A-Z][A-Za-z]", head) and not _own_maker(head):
        return None
    words = without(t, pub)
    m = re.match(r"^([^:()]{2,40}):\s*(.+)$", words)
    if m:
        words = f"{m.group(1).strip().lower()} by {m.group(2).strip()}"
    return words or None


def _bare(x) -> str:
    return re.sub(r"[^\w]+", " ", re.sub(r"[.\u00a9]", "", str(x or "").lower())).strip()


def _is_name(words: str, pub: dict) -> bool:
    """Whether a mention is the holder's own name, not the name of something it makes ("TIGER", "OS Open")."""
    w = _bare(words)
    return bool(w) and any(f" {w} " in f" {_bare(f)} " for f in [pub.get("name"), *(pub.get("aka") or [])])


def says(text, pub: dict) -> bool:
    """Whether a text gives the holder's name, not only a product's or a survey's by which it is known ("Census 2020 block populations")."""
    t = f" {_bare(text)} "
    return any(f" {_bare(f)} " in t for f in [pub.get("name"), pub.get("short"), *(pub.get("aka") or [])] if f and _bare(f))


def after_name(text, pub: dict | None) -> str:
    """A source without its holder's name in front: "US Census Bureau, ACS 2020-2024 (table B28002)" gives "ACS 2020-2024 (table B28002)".
    The text comes back whole where the name does not lead it, or where the words that name the holder are its product's
    ("TIGER/Line Shapefiles 2025", "GEBCO 2026 Grid")."""
    t = str(text or "").strip().rstrip(".")
    hit = next((s for s in mentions(t) if s[2] is pub), None) if pub and not pub.get("maker") else None
    if hit is None or re.search(r"\w", re.sub(r"\bthe\b", "", t[:hit[0]], flags=re.I)) or not _is_name(t[hit[0]:hit[1]], pub):
        return t
    if any(re.match(re.escape(str(r.get("match") or "")) + r"(?![A-Za-z0-9])", t[hit[0]:], re.I) for r in (pub.get("products") or []) if isinstance(r, dict)):
        return t
    tail = re.sub(r"^\s*(?:contributors|data)\b", "", t[hit[1]:], flags=re.I)
    if tail[:1].isalnum():                                 # the mention is the front of a longer word
        return t
    rest = re.sub(r"^[\s,;:.\-]+", "", tail)
    return rest if balanced(rest) else t
