#!/usr/bin/env python3
"""text_lint: the words on the map (0.21.0; the map-text module, owner decisions 2026-11-08).

The title names the subject; the subtitle adds the one thing a reader needs next; every other fact goes to the element that owns it (spec §3).
MAP-TEXT-001 to 013 never block a build or a deliverable (D3): each is a WARN or INFO with the text it found and one suggested fix, and every
WARN is listed in the chat build summary (`summary_lines`). Supplied text is drawn as written; only the title the plugin makes up when the
MapSpec gives none is tidied (`tidy_title`). The older rule for a title over 90 characters (retired) is superseded by MAP-TEXT-001.
"""
from __future__ import annotations

import re
from datetime import date
import limits  # noqa: E402

REPEATS, REPEATS_SHARE = limits.get("subtitle_repeats_min"), limits.get("subtitle_repeats_share")

FILLER = ("a map showing", "a map of", "map showing", "map of", "overview of", "an overview of", "analysis of", "an analysis of", "sample", "draft")
METHOD_WORDS = ("buffer", "buffered", "isochrone", "isochrones", "kernel", "voronoi", "hexbin", "kriging", "idw", "interpolated", "interpolation",
                "heatmap", "geocoded", "spatial join")
SOURCE_WORDS = ("census bureau", "us census", "u.s. census", "usgs", "openstreetmap", "osm", "natural earth", "tiger/line", "overture", "fcc",
                "noaa", "esri", "mapbox", "carto", "valhalla", "openrouteservice")
NARRATION = (" over ", "shown ", " shown", "showing ", "colored by", "coloured by", "symbolized", "symbolised", "drawn ", "by census tract",
             "every building", " layer", "layered")
SERIES = (r"#\w+", r"\b\d+\s*-?\s*days?\s*\w*\s*challenge\b", r"\bday\s*0?\d{1,2}\b", r"\bmap produced\b", r"\breport\s+\d+\b")
MONTHS = "january|february|march|april|may|june|july|august|september|october|november|december"
MONTHS_SHORT = "jan|feb|mar|apr|jun|jul|aug|sep|sept|oct|nov|dec"
YEAR = r"(19|20)\d\d"                     # no counted braces: the edition build reads doubled braces as template fields
DATE_RX = re.compile(r"\b" + YEAR + r"\b|\bQ[1-4]\b|\b(" + MONTHS + "|" + MONTHS_SHORT + r")\.?\s+" + YEAR + r"\b|\b\d\d?/\d\d(\d\d)?\b", re.I)
# 5.10.0: a change's span in a title ("Since 1984", "1984 to 2025", "1984-2025") and a subtitle that is only a series line
CHANGE_RX = re.compile(r"\b(since|from|after|before)\s+" + YEAR + r"\b(\s*(to|until|-|–|—)\s*" + YEAR + r"\b)?|\b" + YEAR + r"\s*(to|until|-|–|—)\s*" + YEAR + r"\b", re.I)
SERIES_LINE_RX = re.compile(r"\s*#\w+(\s*[-–—·:|]\s*(day\s*)?\d+)?(\s*[-–—·:|]\s*[^#]+)?\s*", re.I)
MINOR = {"a", "an", "the", "and", "but", "or", "nor", "for", "so", "yet", "at", "by", "in", "of", "on", "to", "up", "as", "off", "per", "via"}
LOOSE = {"from", "with", "into", "over", "onto", "near", "upon"}   # four-letter prepositions: lower case when written (the spec's own "from Link"),
                                                                   # capitalized is accepted too (AP capitalizes words of four letters or more)
STOP = MINOR | LOOSE | {"is", "are", "was", "were", "be", "has", "have", "its", "it", "this", "that", "than", "within", "most", "more", "less", "all",
                "each", "per", "who", "which", "what", "where", "live", "lives"}
TITLE_WARN, TITLE_INFO, SUB_WARN, SUB_INFO = 60, 45, 80, 60
# names a sentence-case subtitle keeps capitalized (MAP-TEXT-010 counts the other capitals): US states, Canadian provinces, months, days
NAMES = {w for n in ("Alabama Alaska Arizona Arkansas California Colorado Connecticut Delaware Florida Georgia Hawaii Idaho Illinois Indiana "
                     "Iowa Kansas Kentucky Louisiana Maine Maryland Massachusetts Michigan Minnesota Mississippi Missouri Montana Nebraska Nevada "
                     "New Hampshire Jersey Mexico York North South Carolina Dakota Ohio Oklahoma Oregon Pennsylvania Rhode Island Tennessee Texas "
                     "Utah Vermont Virginia Washington West Wisconsin Wyoming District Columbia Puerto Rico Alberta British Manitoba Brunswick "
                     "Newfoundland Labrador Nova Scotia Ontario Prince Edward Quebec Saskatchewan Yukon Nunavut Northwest Territories "
                     "January February March April May June July August September October November December "
                     "Monday Tuesday Wednesday Thursday Friday Saturday Sunday",) for w in n.split()}


DOUBLED = re.compile(r"\b([a-z][a-z'’-]*(?:\s+[a-z][a-z'’-]*){0,3})\s+\1\b")     # 5.25.7: a phrase said twice in a row (lower case: Walla Walla is a name)


def _f(fid: str, sev: str, message: str, text: str, suggest: str, element: str) -> dict:
    return {"id": fid, "severity": sev, "message": message, "detail": {"element": element, "text": text[:200], "suggest": suggest}}


def _words(s: str) -> list[str]:
    return re.findall(r"[A-Za-z0-9][A-Za-z0-9'’%.-]*", s or "")


def _stem(w: str) -> str:
    for suf in ("ing", "ed", "s"):
        if w.endswith(suf) and len(w) - len(suf) >= 3:
            return w[: -len(suf)]
    return w


def _content_seq(s: str) -> list[tuple[str, bool, str]]:
    """The content words of a phrase in order, stemmed (walk, walks, walking are one word), each with whether it modifies the next word
    (followed directly by another content word with no stop word or comma between: "public" in "public hotspots")."""
    toks = re.findall(r"[A-Za-z0-9][A-Za-z0-9'’%.-]*|[,;·|:()]", s or "")
    seq: list[tuple[str, bool, str]] = []
    prev_content = False
    for tok in toks:
        lw = tok.lower().strip(".'’")
        content = not (lw in STOP or len(lw) < 3 or re.fullmatch(r"[\d.,%-]+", lw) or not lw[:1].isalnum())
        if content and prev_content and seq:
            seq[-1] = (seq[-1][0], True, seq[-1][2])
        if content:
            seq.append((_stem(lw), False, lw))
        prev_content = content
    return seq


def repeated_words(title: str, subtitle: str) -> list[str]:
    """Content words the subtitle repeats from the title (MAP-TEXT-006). A word both use only as a modifier ("Public Wi-Fi Clusters" and
    "public hotspots") is not counted: the repetition the rule is after is the subject or the measure said twice."""
    ts, ss = _content_seq(title), _content_seq(subtitle)
    sub_mod: dict[str, bool] = {}
    said: dict[str, str] = {}
    for w, m, orig in ss:
        sub_mod[w] = sub_mod.get(w, True) and m
        said.setdefault(w, orig)
    out = []
    for w, m, _orig in ts:
        if w in sub_mod and not (m and sub_mod[w]) and said[w] not in out:
            out.append(said[w])
    return out


def ap_title_case(s: str) -> str:
    """AP-style Title Case: every word capitalized but short articles, conjunctions and prepositions (unless first or last); words with digits,
    acronyms and words already mixed-case (iPhone, LinkNYC) are kept as written."""
    ws = s.split()
    out = []
    for i, w in enumerate(ws):
        core = re.sub(r"^[^A-Za-z0-9]+|[^A-Za-z0-9]+$", "", w)
        after_break = i > 0 and (ws[i - 1] in ("-", "–", "—") or ws[i - 1].endswith(":"))     # a word after a dash or colon starts again
        if not core or any(c.isdigit() for c in core) or (core.isupper() and len(core) > 1) or (any(c.isupper() for c in core[1:])):
            out.append(w)
        elif core.lower() in MINOR | LOOSE and 0 < i < len(ws) - 1 and not after_break:
            out.append(w.replace(core, core.lower()))
        else:                                             # each part of a hyphenated word: Drive-Test, Phone-Only, Up-to-Date
            parts = core.split("-")
            # 5.23.0 (fixkeys 1): the last part is capitalized too ("Built-Up", as AP writes it); "Up-to-Date" is unchanged
            parts = [pt[:1].upper() + pt[1:] if j in (0, len(parts) - 1) or pt.lower() not in MINOR else pt.lower() for j, pt in enumerate(parts)]
            out.append(w.replace(core, "-".join(parts)))
    return " ".join(out)


def is_title_case(s: str) -> bool:
    want, got = ap_title_case(s).split(), s.split()
    return all(a == b or (a.lower() in LOOSE and a.lower() == b.lower()) for a, b in zip(want, got, strict=True))


def sentence_case_off(s: str) -> bool:
    """True when a subtitle looks Title Cased: three or more words after the first start with a capital and are not acronyms or names with digits."""
    ws = _words(s)[1:]
    caps = [w for w in ws if w[:1].isupper() and not w.isupper() and not any(c.isdigit() for c in w) and w.lower() not in MINOR
            and w.strip(".,") not in NAMES]
    return len(caps) >= 3 and len(caps) >= 0.6 * max(1, len([w for w in ws if w.lower() not in MINOR]))


PLACE_PREPS = {"from", "to", "in", "at", "near", "across", "around", "along", "through", "between", "into", "beyond", "outside", "via",
               "toward", "towards", "of", "on"}
BREAKS = PLACE_PREPS | {"down", "up", "over", "under", "above", "below", "past", "off", "and", "or", "by", "with", "for", "every", "some", "any",
                        "many", "few", "other", "several", "both", "our", "their", "your", "these", "those"}


def sentence_case(s: str) -> str:
    """A suggested sentence-case subtitle: the first word as written; a later word that is only capitalized (Public, Hotspots) is lowered;
    acronyms, mixed-case names (LinkNYC, Wi-Fi), words with digits and the NAMES are kept. 5.21.4 (run day 6, items 16, 18): a capitalized
    word right after a place preposition, and the capitalized words that run on from it, read as a place name and are kept ("from Edinburgh
    Castle down to Holyrood", not "from edinburgh castle down to holyrood"); an all-caps line is read as Title Case first."""
    if all_caps(s):
        s = " ".join(w if any(c.isdigit() for c in w) else w[:1] + w[1:].lower() for w in s.split(" "))
    ws = s.split(" ")
    out = ws[:1]
    in_name = False
    after_prep = (re.sub(r"[^a-z]", "", ws[0].lower()) in PLACE_PREPS) if ws else False
    for w in ws[1:]:
        core = re.sub(r"^[^A-Za-z0-9]+|[^A-Za-z0-9]+$", "", w)
        low = core.lower()
        simple = core[:1].isupper() and core[1:].islower() and core.isalpha()
        if simple and low not in BREAKS and low not in STOP and (after_prep or in_name):
            out.append(w)                                 # a place name: kept as written
            in_name, after_prep = True, False
        else:
            out.append(w.replace(core, low) if simple and core not in NAMES else w)
            in_name = False
            after_prep = low in PLACE_PREPS or (after_prep and low in ("the", "a", "an"))    # "in the Valais"
    return " ".join(out)


def all_caps(s: str) -> bool:
    letters = [w for w in _words(s) if len(w) >= 4 and w.isalpha()]
    return len(letters) >= 2 and all(w.isupper() for w in letters)


def _first_idea(s: str) -> str:
    return re.split(r"\s[-–—]\s|:\s|\s\(", s, maxsplit=1)[0].strip()


def shorter(t: str) -> str:
    """How to shorten a title that is too long: the shorter title where one can be made, else what to do. A suggestion that repeats the title helps nobody."""
    for cand in (tidy_title(t), ap_title_case(re.split(r"\s+and\s+", _first_idea(t), maxsplit=1, flags=re.I)[0])):
        if cand.lower() != t.lower().rstrip(".") and len(cand) <= TITLE_WARN and len(_words(cand)) >= 2:
            return f"shorten to the subject: \"{cand}\""
    return "name the subject alone and move the rest to the subtitle"


def one_idea(t: str) -> str:
    """The advice for a title of two ideas: the first of them, or, where cutting leaves the title as it is, what to do."""
    first = _first_idea(t)
    if first.lower() == t.lower():
        first = re.split(r"\s+and\s+", t, maxsplit=1, flags=re.I)[0].strip()
    return f"keep one: \"{ap_title_case(first)}\"; the rest goes to the subtitle" if first.lower() != t.lower() else "keep one of the two; the other goes to the subtitle"


def strip_filler(s: str) -> str:
    t = s.strip()
    changed = True
    while changed:
        changed = False
        for f in sorted(FILLER, key=len, reverse=True):
            if t.lower().startswith(f + " ") or t.lower() == f:
                t = t[len(f):].strip(" :,-")
                changed = True
    return t


DANGLING = {"a", "an", "the", "and", "or", "but", "across", "with", "in", "of", "for", "from", "to", "at", "by", "on", "over", "under", "into",
            "through", "per", "than", "as", "where", "that", "which", "who", "is", "are"}
# 5.23.0 (cold reads of the golden jobs, fixkeys 1): words a title cannot end on, since each leads into what follows: the DANGLING words, the
# place prepositions, determiners and quantifiers ("in a Few"), and adverbs that qualify what comes next ("Its Tonnage Mostly")
LEADING = DANGLING | PLACE_PREPS | {"toward", "towards", "around", "along", "between", "beyond", "via", "during", "about", "against", "among",
                                   "few", "many", "most", "some", "several", "each", "every", "all", "both", "any", "no", "its", "their", "our",
                                   "your", "his", "her", "this", "these", "those", "mostly", "mainly", "largely", "chiefly", "partly", "only",
                                   "almost", "nearly", "and", "or", "nor", "so", "yet", "while", "when", "whose", "was", "were", "be", "has", "have"}
ARTICLES = {"a", "an", "the", "its", "their", "our", "your", "his", "her", "this", "these", "those", "each", "every", "few", "many", "some",
            "several", "all", "both"}
PHRASE_PREPS = PLACE_PREPS | {"during", "with", "for", "by", "over", "under", "past", "within", "without", "beside", "behind", "against",
                              "among", "toward", "towards", "around", "along", "below", "above"}
QUANTIFIERS = {"most", "some", "all", "each", "many", "few", "none", "one", "part", "share", "much", "half", "majority", "rest", "two", "three",
               "four", "five", "any", "both", "several", "much"}
# verbs a map's message is often built on: a phrase ends before one ("of the Synthetic Districts | Live in ...")
VERBS = set(("live lives lived rise rises rose fall falls fell travel travels travelled traveled carry carries carried come comes came "
                     "peak peaks peaked climb climbs climbed cover covers covered distribute distributes distributed reach reaches reached grow "
                     "grows grew spread spreads sit sits sat stand stands stood cluster clusters clustered run runs ran lie lies lay show shows "
                     "showed drop drops dropped gain gains gained lose loses lost move moves moved serve serves served cross crosses crossed "
                     "follow follows followed outnumber outnumbers outpace outpaces lead leads led lag lags lagged trail trails trailed "
                     "dominate dominates dominated is are was were has have had go goes went flow flows flowed head heads headed").split())
TITLE_KEEP_MAX = 90          # a made title this long or shorter is kept whole (wrapped on the sheet) when no phrase can go cleanly


def _bare(w: str) -> str:
    return re.sub(r"^[^A-Za-z0-9]+|[^A-Za-z0-9]+$", "", w).lower()


def ends_complete(s: str) -> bool:
    """True when a title ends on a finished phrase: not on a word that leads into more (LEADING), and its last noun phrase is short and opened
    by an article or a preposition ("from the West of Town", "the Land with 5G"). "Most of the Synthetic Depot's Tonnage Travels" and "The
    People of the Synthetic Districts Live" end on a verb whose complement was cut: more than two words after the last article."""
    ws = [w for w in s.split() if _bare(w)]
    if not ws or _bare(ws[-1]) in LEADING:
        return False
    run = 0
    for w in reversed(ws):
        b = _bare(w)
        if b in ARTICLES or b in PHRASE_PREPS:
            return run <= 2
        if b in LEADING or b in MINOR:
            return run <= 2
        run += 1
    return run <= 3                                       # a short title with no article ("Sites by Band" has one; "Coverage Gaps" is whole)


def _phrases(ws: list[str]) -> list[tuple[int, int]]:
    """(start, end) word spans of the prepositional phrases in a title: a preposition up to the next one or the end. An 'of' phrase right
    after a quantifier ("Most of the Tonnage") is the head's own, never a phrase to drop."""
    starts = [i for i, w in enumerate(ws) if i > 0 and _bare(w) in PHRASE_PREPS
              and not (_bare(w) == "of" and _bare(ws[i - 1]) in QUANTIFIERS)]
    out = []
    for j, st in enumerate(starts):
        en = starts[j + 1] if j + 1 < len(starts) else len(ws)
        en = next((k for k in range(st + 2, en) if _bare(ws[k]) in VERBS), en)     # the phrase ends where the clause's verb starts
        out.append((st, en))
    return out


def _before_phrase(t: str) -> str:
    """The title without the words that lead into more at its end (MAP-TEXT-013's suggestion)."""
    ws = t.split()
    k = len(ws)
    while k > 1 and _bare(ws[k - 1]) in LEADING:
        k -= 1
    return " ".join(ws[:k]).rstrip(",;:-– ")


def shorten_title(s: str, limit: int = TITLE_WARN) -> str:
    """5.23.0 (cold reads of the golden jobs, fixkeys 1): a made title longer than `limit` loses whole phrases, never a cut word: the last
    prepositional phrase first, then the one before it, and so on, the first whose removal fits and leaves a finished phrase (ends_complete)
    wins ("Temperatures at the Synthetic Stations Rise Toward the South of Town" -> "... Rise Toward the South"). When none fits, the title
    up to TITLE_KEEP_MAX characters is kept whole (the sheet wraps it; MAP-TEXT-001 asks for a shorter one); a longer one is cut at the
    last phrase boundary that ends complete. 5.21 cut at 60 characters and dropped the dangling words, which left "... Tonnage Travels",
    "... Live in a Few" and "... Tonnage Mostly"."""
    if len(s) <= limit:
        return s
    ws = s.split()
    spans = _phrases(ws)
    for st, en in reversed(spans):
        cand = " ".join(ws[:st] + ws[en:]).rstrip(",;:-– ")
        if len(cand) <= limit and ends_complete(cand):
            return cand
    if len(s) <= TITLE_KEEP_MAX:
        return s
    for st, _en in reversed(spans):                       # the longest head that ends complete within the keep limit
        cand = " ".join(ws[:st]).rstrip(",;:-– ")
        if len(cand) <= TITLE_KEEP_MAX and ends_complete(cand):
            return cand
    cut = s[:TITLE_KEEP_MAX].rsplit(" ", 1)[0].rstrip(",;:-– ")
    while True:                                           # the last resort: never end on a word that leads into what was cut
        head, _, last = cut.rpartition(" ")
        if head and _bare(last) in LEADING:
            cut = head.rstrip(",;:-– ")
        else:
            return cut


# 5.23.0 (cold reads, fixkeys 1): a year-like number is a date only where it reads as one: after a time preposition ("during 2024", "in Q3
# 2026"), at the end of the message, or with a month. "The 1900 band" is a frequency band, not a year, and 5.21 dropped it ("The Band Carries").
TIME_PREPS = r"(?:in|during|as of|since|for|by|of|from|through|throughout|until|till|before|after|around|circa|c\.)"


def strip_dates(s: str) -> str:
    s = re.sub(r"\b" + TIME_PREPS + r"\s+(?:the\s+)?(?:year\s+|end\s+of\s+|summer\s+of\s+|winter\s+of\s+)?(?:" + DATE_RX.pattern + r")", "", s, flags=re.I)
    s = re.sub(r"\b(" + MONTHS + "|" + MONTHS_SHORT + r")\.?\s+" + YEAR + r"\b|\bQ[1-4]\s+" + YEAR + r"\b|\b\d\d?/\d\d(\d\d)?\b", "", s, flags=re.I)
    s = re.sub(r"[,;:\s-]*(?:" + DATE_RX.pattern + r")\s*$", "", s, flags=re.I)      # a date that ends the message ("..., Q3 2026")
    s = re.sub(r"^\s*(?:" + DATE_RX.pattern + r")\s*[,:–-]\s*", "", s, flags=re.I)  # a date that opens it ("2024: ...")
    return s


def date_mentions(s: str) -> list[str]:
    """5.23.0 (fixkeys 1): the dates a text holds where they read as dates: a year after a time preposition, at the end or the start, a month
    or quarter with its year, a slash date. "The 1900 Band" holds none (MAP-TEXT-004 flagged it as a year)."""
    out = []
    for m in DATE_RX.finditer(s or ""):
        txt = m.group(0)
        if not re.fullmatch(YEAR, txt):
            out.append(txt)
            continue
        before = (s[:m.start()] or "").rstrip().lower()
        after = (s[m.end():] or "").strip()
        if re.search(r"\b" + TIME_PREPS + r"(\s+the)?(\s+year)?$", before) or not after or re.match(r"^[,;:)\-–—]|^(to|until|and|-)\b", after) \
                or not before or re.search(r"[(,;:\-–—]$", before) or re.search(r"\b\d{4}\s*(to|until|-|–|—)$", before):
            out.append(txt)
    return out


def tidy_title(message: str) -> str:
    """The title the plugin makes when the MapSpec gives none (spec §10, the part a script can do): the message's first sentence, cut at a dash,
    colon or parenthesis, filler, dates and hashtags stripped, Title Case, no trailing period, at most 60 characters by whole phrases
    (shorten_title). The map-create skill writes a subject-led title itself (§7) and the script uses this only when it does not."""
    s = (message or "").split(". ")[0].strip().rstrip(".")
    s = strip_filler(_first_idea(s))
    s = re.sub(r"#\w+", "", s)
    s = strip_dates(s)
    s = re.sub(r"\s+(in|of|for|from|during|as of|by)\s*(,|$)", r"\2", re.sub(r"\s{2,}", " ", s)).strip(" ,;:-–")
    s = ap_title_case(s[:1].upper() + s[1:] if s else s)
    return shorten_title(s)


def title_text(spec: dict) -> str:
    """The title drawn on the map: the MapSpec's text as written, or the tidied first sentence of the message (§10)."""
    el = (spec.get("elements") or {}).get("title") or {}
    return str(el.get("text") or tidy_title(str(spec.get("message") or spec.get("id") or "")) or spec.get("id") or "")


def two_ideas(title: str) -> str | None:
    if re.search(r"\s[-–—]\s", title):
        return "a dash"
    if ":" in title:
        return "a colon"
    if "(" in title:
        return "a parenthesis"
    # 5.21.7 (run day 8, item 23): "Magnitude 6 and Above", "Ages 65 and Over" are one range, not two clauses
    if re.search(r"\b\d[\d,.]*\s+and\s+(above|over|up|older|more|higher|greater|below|under|less|younger|lower|after|before)\b", title, re.I):
        return None
    parts = re.split(r"\s+and\s+", title, flags=re.I)
    if len(parts) == 2 and re.match(r"(its|their|his|her|our|the)\b", parts[1], re.I) and not re.search(r"\b\w+s\s+(the|in|to|from|over|than)\b", parts[1][4:], re.I):
        return None                                        # "Nine Districts and Their Voting Precincts": a thing and its parts, one subject
    if len(parts) == 2 and all(len(_words(p)) >= 3 for p in parts):
        return "'and' between two clauses"
    return None


def facts(s: str) -> set[str]:
    """Checkable facts in a piece of text: numbers with a unit or %, years, quarters, month-and-year."""
    out = set()
    for m in re.finditer(r"\b\d[\d,.]*\s?(%|percent|min|minutes?|mi|km|sq mi|dBm|k)\b|\b\d[\d,.]*%", s or "", re.I):
        out.add(re.sub(r"\s+", "", m.group(0).lower()).replace("percent", "%").replace("minutes", "min").replace("minute", "min"))
    for m in DATE_RX.finditer(s or ""):
        out.add(m.group(0).lower())
    return out


COUNT_WORDS = re.compile(r"\b(how many|number of|count of|counts?)\b", re.I)


def which_how_many(title: str, said: str) -> str | None:
    """5.24.3 (run day 12, i035.77): a title that asks "Which ..." over a map of how many (a count of networks a place gets): the page said
    "Which 4G Networks Reach Each Part of France" and showed how many. -> the finding's words, or None."""
    if re.match(r"\s*which\b", title or "", re.I) and COUNT_WORDS.search(said or "") and not COUNT_WORDS.search(title):
        return "the title asks which, while the map shows how many (its message or key is a count)"
    return None


PAGE_WORDS = re.compile(r"\b(swipe|slider|click|clicks|tap|taps|toggle|toggles|hover|drag|pop-?ups?|zoom in|zoom out|scroll)\b", re.I)


def strip_page_words(text: str | None) -> tuple[str | None, list[str]]:
    """5.25.12 (run 19, issue 56-19): the clauses of a title or subtitle that speak of the web page ('click a tract for income'), taken out
    for a video or a print map. Clauses split at ';', ',', ' - ' and sentence ends. -> (the text without them, the clauses taken out)."""
    if not text or not PAGE_WORDS.search(str(text)):
        return text, []
    parts = re.split(r"(\s*;\s*|,\s*|\s+[-\u2013\u2014]\s+|(?<=[.!?])\s+)", str(text))
    keep, gone, seps = [], [], []
    for i in range(0, len(parts), 2):
        cl = parts[i]
        sep = parts[i + 1] if i + 1 < len(parts) else ""
        if PAGE_WORDS.search(cl):
            gone.append(cl.strip(" .;,"))
        else:
            keep.append(cl)
            seps.append(sep)
    out = "".join(k + (seps[j] if j < len(keep) - 1 else "") for j, k in enumerate(keep)).strip(" ;,-\u2013\u2014")
    return (out or None), gone


def page_words(title: str | None, subtitle: str | None) -> list[dict]:
    """5.24.4 (run 11, item 33.14): a video made from a web job's MapSpec carried the page's subtitle ("... under a swipe"), which a video
    never shows. MAP-TEXT-015 (WARN) names the words a video or a print map cannot do."""
    out = []
    for el, txt in (("title", title), ("subtitle", subtitle)):
        hits = sorted({m.group(0).lower() for m in PAGE_WORDS.finditer(str(txt or ""))})
        if hits:
            out.append(_f("MAP-TEXT-015", "WARN", f"the {el} speaks of the web page ({', '.join(repr(h) for h in hits)}), which a video does not have",
                          str(txt), f"write the {el} for the video: gmap.py set elements.title.{'text' if el == 'title' else 'subtitle'}=\"...\" on its job",
                          el))
    return out


EVENT = r"\b(?:week|weekend|season|night|storm|hurricane|summer|winter|spring|autumn|fall|flood|floods|fires|quake|earthquake|election|elections|games|cup|festival|outage)\s+(?:of\s+|in\s+)?"   # an event a year tells from the others of its name
PAST_YEARS = int(limits.get("title_past_years_min"))   # a year this far back in a title is the map's subject


def lint(title: str, subtitle: str | None = None, *, tagline: str | None = None, legend_titles: list[str] | None = None,
         table_title: str | None = None, message: str | None = None) -> list[dict]:
    """MAP-TEXT findings for the map's text. Never BLOCK (D3)."""
    out: list[dict] = []
    t = (title or "").strip()
    s = (subtitle or "").strip()
    q = which_how_many(t, " ".join(x for x in [message or "", s] + list(legend_titles or []) if x))
    if q:
        out.append(_f("MAP-TEXT-014", "WARN", q, t, "ask the question the map answers: \"How Many ...\" for a count, \"Which ...\" for named groups", "title"))
    if t:
        if len(t) > TITLE_WARN:
            out.append(_f("MAP-TEXT-001", "WARN", f"the title is {len(t)} characters (limit {TITLE_WARN}, target {TITLE_INFO})", t,
                          shorter(t), "title"))
        elif len(t) > TITLE_INFO:
            out.append(_f("MAP-TEXT-001", "INFO", f"the title is {len(t)} characters (target {TITLE_INFO} or fewer)", t,
                          "cut a word or two; 3 to 7 words reads at a glance", "title"))
        why = two_ideas(t)
        if why:
            out.append(_f("MAP-TEXT-002", "WARN", f"the title joins two ideas with {why}", t,
                          one_idea(t), "title"))
        if strip_filler(t) != t:
            out.append(_f("MAP-TEXT-003", "WARN", "the title starts with filler (map of, overview of, sample, draft)", t,
                          f"\"{ap_title_case(strip_filler(t)[:1].upper() + strip_filler(t)[1:])}\"", "title"))
        low = t.lower()
        # 5.29.0 (first pass 70-43): "Charleston in 1900": a year well past is what the map is about, not the day it was made
        found = [d for d in date_mentions(t) if not (re.fullmatch(r"\d{3,4}", d.strip()) and int(d) <= date.today().year - PAST_YEARS)] + [w for w in METHOD_WORDS if re.search(rf"\b{re.escape(w)}\b", low)] \
            + [w for w in SOURCE_WORDS if re.search(rf"(?<![a-z]){re.escape(w)}(?![a-z])", low)]
        span = CHANGE_RX.search(t)
        if found and span and not [w for w in found if not DATE_RX.fullmatch(w)] and all(w.lower() in span.group(0).lower() for w in found):
            # 5.10.0: "Since 1984", "1984 to 2025": the years are the change the map shows, the title's subject, not its date
            out.append(_f("MAP-TEXT-004", "INFO", f"the title's {span.group(0)!r} is the span of the change it shows (kept)", t,
                          "fine for a change or time-lapse map; a single date still goes to the subtitle", "title"))
        elif found and all(re.search(rf"\b{re.escape(d)}\b", " ".join([message or "", s]), re.I) and re.search(EVENT + re.escape(d) + "$", t, re.I) for d in found):
            # "Christmas Week 2026", with the week in the subtitle: which week it was is the subject, not the map's date
            out.append(_f("MAP-TEXT-004", "INFO", f"the title's {found[0]!r} says which event it shows (kept)", t,
                          "fine where the map is of that event alone", "title"))
        elif found:
            out.append(_f("MAP-TEXT-004", "WARN", f"the title holds {', '.join(repr(x) for x in found[:3])} (a date, source or method word)", t,
                          "dates go to the subtitle's scope or the footer, sources to the source line, method words to the source line's method phrase",
                          "title"))
        last = _bare(t.split()[-1]) if t.split() else ""
        if last in LEADING:
            # 5.23.0 (cold reads of the golden jobs, fixkeys 1): a title that ends on a preposition, article, determiner or a word that
            # leads into more ("... Rise Toward", "... Live in a Few", "... Tonnage Mostly") reads as cut off mid-sentence
            out.append(_f("MAP-TEXT-013", "WARN", f"the title ends on {last!r}, a word that leads into more: it reads as cut off mid-sentence", t,
                          "finish the phrase, or end it before the phrase began: \"" + _before_phrase(t) + "\"", "title"))
        if all_caps(t) or t.endswith(".") or not is_title_case(t.rstrip(".")):
            out.append(_f("MAP-TEXT-010", "INFO", "the title is not in Title Case" + (" (it ends with a period)" if t.endswith(".") else ""), t,
                          f"\"{ap_title_case(t.rstrip('.').lower() if all_caps(t) else t.rstrip('.'))}\"", "title"))
    if s:
        if len(s) > SUB_WARN:
            out.append(_f("MAP-TEXT-005", "WARN", f"the subtitle is {len(s)} characters (limit {SUB_WARN}, target {SUB_INFO})", s,
                          "keep one of: the key number, the scope, or the measure", "subtitle"))
        elif len(s) > SUB_INFO:
            out.append(_f("MAP-TEXT-005", "INFO", f"the subtitle is {len(s)} characters (target {SUB_INFO} or fewer)", s, "trim it to one line", "subtitle"))
        # 5.25.7 (run 16, 46-2): "by population by population" and "names names at world scale" were drawn and only the length was
        # said; a phrase said twice in a row is named, with the text it leaves
        for el_, txt in (("title", t), ("subtitle", s)):
            dup = DOUBLED.search(txt)
            if dup:
                out.append(_f("MAP-TEXT-006", "WARN", f"the {el_} says {dup.group(1)!r} twice in a row", txt,
                              f"say it once: \"{DOUBLED.sub(lambda m: m.group(1), txt, count=1)}\"", el_))
        shared = repeated_words(t, s)
        if len(shared) < REPEATS and len(shared) < REPEATS_SHARE * len({w for w, _m, _o in _content_seq(s)}):
            shared = []                                    # one word said again ("22 hospitals" under "An Hour From a Rural Hospital") is how a subtitle is written
        if shared:
            out.append(_f("MAP-TEXT-006", "WARN", f"the subtitle repeats {', '.join(repr(w) for w in shared[:3])} from the title", s,
                          f"drop {shared[0]!r} from the subtitle, or say the next thing instead", "subtitle"))
        nar = [n.strip() for n in NARRATION if n in f" {s.lower()} "]
        # 5.25.10 (run day 18, 54-19): "over 21°" and "over 150 m" are a quantity, not a layer drawn over another
        if "over" in nar and not re.search(r"\bover\s+(?![\d\u2212\-~≈])", s.lower()):
            nar.remove("over")
        if nar:
            out.append(_f("MAP-TEXT-007", "WARN", f"the subtitle narrates the drawing ({', '.join(repr(n) for n in nar[:2])})", s,
                          "say what the colour or size measures, or leave the subtitle off; the legend shows the layers", "subtitle"))
        seps = s.count(" · ")
        if seps > 1 or "|" in s or ";" in s or " / " in s or re.search(r"\w/\w+/\w", s) or re.search(r":(\s|$)", s):
            out.append(_f("MAP-TEXT-008", "INFO", "the subtitle stacks separators (pipes, slashes, semicolons, colons or more than one ' · ')", s,
                          "one ' · ' joining scope pieces at most: \"King County · Q3 2026\"", "subtitle"))
        if sentence_case_off(s) or all_caps(s):
            out.append(_f("MAP-TEXT-010", "INFO", "the subtitle is not in sentence case", s,
                          f"\"{sentence_case(s.lower() if all_caps(s) else s)}\" (keep proper names capitalized)", "subtitle"))
    for el, txt in (("title", t), ("subtitle", s)):
        hit = [m.group(0) for rx in SERIES for m in re.finditer(rx, txt or "", re.I)]
        if hit and el == "subtitle" and SERIES_LINE_RX.fullmatch(txt or ""):
            # 5.10.0: a subtitle that is the series line and nothing else is a house
            # convention, not a series name mixed into the scope: said once as a note
            out.append(_f("MAP-TEXT-011", "INFO", "the subtitle is the series line (kept by choice; the tagline is its usual place)", txt,
                          "keep it, or move it to the tagline to free the subtitle for the scope", el))
        elif hit:
            out.append(_f("MAP-TEXT-011", "WARN", f"the {el} carries {hit[0]!r} (a series name, hashtag or production date)", txt,
                          "series names go in the tagline (\"#MapSeries · 07 · Ten-Minute Walk\"), the production date in the footer", el))
    # MAP-TEXT-009: one fact, two elements
    owners = [("legend title", x) for x in (legend_titles or []) if x] + [("data table", table_title or ""), ("tagline", tagline or "")]
    for el, txt in (("title", t), ("subtitle", s)):
        for f_ in sorted(facts(txt)):
            for oname, otext in owners:
                if f_ in facts(otext):
                    out.append(_f("MAP-TEXT-009", "WARN", f"{f_!r} appears in the {el} and the {oname}", txt,
                                  f"say it once: drop it from the {oname}", el))
                    break
        for oname, otext in owners:
            if txt and otext and txt.strip().lower() == otext.strip().lower():
                out.append(_f("MAP-TEXT-009", "WARN", f"the {oname} repeats the {el} word for word", txt, f"the {oname} names the measure and its unit", el))
    # MAP-TEXT-012: the same unit or date written two ways
    alltext = " ".join([t, s, table_title or ""] + list(legend_titles or []))      # not the tagline: a series theme is a name ("10 Minute Map")
    pairs = [(r"\bmin\b", r"\bminutes?\b", "'min' and 'minute'"), (r"\bmi\b", r"\bmiles?\b", "'mi' and 'mile'"),
             (r"\b(" + MONTHS_SHORT + r")\.?\s+" + YEAR + r"\b", r"\b(" + MONTHS + r")\s+" + YEAR + r"\b", "a short and a long month")]
    for a, b, what in pairs:
        if re.search(a, alltext, re.I) and re.search(b, alltext, re.I):
            out.append(_f("MAP-TEXT-012", "INFO", f"the map's text writes {what}", alltext[:120], "pick one form for every element (house style: min, mi, November 2026)",
                          "map text"))
    if re.search(r"\b\d{1,2}/\d{2,4}\b", alltext):
        out.append(_f("MAP-TEXT-012", "INFO", "a date is written with slashes", alltext[:120], "write 'November 2026' or 'Q3 2026', never '11/26'", "map text"))
    return out


_NUM_UNIT = re.compile(r"(?<![\w.])(-?\d[\d,]*(?:\.\d+)?)\s*(°|%|m\b|km\b|mm\b|cm\b|ft\b|mi\b)")
_SUMMARY_WORDS = ("median", "average", "mean", "typical", "half", "most")


def numbers_inside_classes(subtitle: str | None, classes: list[dict]) -> list[dict]:
    """5.25.11 (run 18, issue 54-7): MAP-TEXT-016 (INFO): a summary number in the subtitle ('a median slope of 21°') that falls inside a class,
    not on one of its edges, cannot be found on the map: the reader sees 15 to 25° and nothing at 21. `classes`: [{layer, edges, unit}]."""
    out = []
    s = str(subtitle or "")
    if not s or not classes:
        return out
    low = s.lower()
    for m in _NUM_UNIT.finditer(s):
        before = low[max(0, m.start() - 30):m.start()]
        if not any(w in before for w in _SUMMARY_WORDS):
            continue
        try:
            v = float(m.group(1).replace(",", ""))
        except ValueError:
            continue
        unit = m.group(2)
        for c in classes:
            cu = str(c.get("unit") or "")
            if cu and unit and (cu.lower() != unit.strip().lower() if cu.isalpha() and unit.strip().isalpha() else unit not in cu and cu not in unit):
                continue                              # 46 km hexagons, and classes in Mbps
            edges = [float(e) for e in c.get("edges") or []]
            if len(edges) < 3 or not (edges[0] < v < edges[-1]):
                continue
            span = edges[-1] - edges[0]
            if any(abs(v - e) <= 0.005 * span for e in edges):
                continue
            lo_ = max(e for e in edges if e < v)
            hi_ = min(e for e in edges if e > v)
            out.append(_f("MAP-TEXT-016", "INFO",
                          f"the subtitle's {m.group(0).strip()} falls inside the class {lo_:g} to {hi_:g}{unit}, not on an edge: the map cannot show where it is",
                          s, f"name a class edge in the subtitle, or put a break at {v:g} (classification.breaks) so the map shows it", "subtitle"))
            break
    return out


def summary_lines(findings: list[dict], client: bool = False) -> list[str]:
    """The chat callout (spec §11.1): every WARN (and every INFO on a client deliverable), one line each: code, what was found, one fix."""
    picked = [f for f in findings if f["id"].startswith("MAP-TEXT") and (f["severity"] == "WARN" or (client and f["severity"] == "INFO"))]
    if not picked:
        return []
    out = [f"Map text: {len(picked)} finding{'s' if len(picked) != 1 else ''} (not blocking)"]
    for f in picked:
        d = f.get("detail") or {}
        out.append(f"- {f['id']} {f['message']} -> suggest: {d.get('suggest')}")
    return out
