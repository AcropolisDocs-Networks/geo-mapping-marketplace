#!/usr/bin/env python3
"""resolve_text: how the resolver reads words: one spelling of a name or a need, its stems, and how alike two spellings are.

    fold("Île-de-France")        "ile de france": case, accents and punctuation aside; letters of other scripts are kept as they are
    tokens("the wind farms of")  ["wind", "farm"]: the words that carry meaning, each as its stem
    alike("edinborough", "edinburgh")   0 to 1 by the letter triples the two share

Standard library only, so the index can be read wherever Python runs.
"""
from __future__ import annotations

import functools
import re
import unicodedata

# words that say nothing about what a need is of or which place a name is
EMPTY = frozenset("""a an and any are around as at be been both but by can could did do does each every for from had has have here how i in into is it its just let map maps
me most much my near nearest next no not of off on one onto or our out over own per please show showing shown some such than that the their them then there these they this
those through to up us use used using want was we were what when where which while who whose will with within would you your data dataset layer layers file files list lists all more many
location locations point points site sites area areas line lines zone zones place places boundary boundaries""".split())
# the shape words of EMPTY say a kind, not a subject: the resolver reads them on their own (resolve_needs.KIND_WORDS)
PLAIN_EMPTY = EMPTY - frozenset("location locations point points site sites area areas line lines zone zones place places boundary boundaries no not".split())
IRREGULAR = {"people": "person", "children": "child", "men": "man", "women": "woman", "feet": "foot", "quays": "quay", "metres": "metre", "meters": "metre", "meter": "metre", "centers": "centre", "center": "centre",
             "gas": "gas", "bus": "bus", "buses": "bus", "census": "census", "atlas": "atlas", "canvas": "canvas", "fibre": "fiber", "licences": "licence", "license": "licence",
             "licenses": "licence", "colour": "color", "harbour": "harbor", "harbours": "harbor", "neighbourhood": "neighborhood", "neighbourhoods": "neighborhood", "programme": "program"}


@functools.lru_cache(maxsize=200_000)
def fold(text: str) -> str:
    """One spelling of a name: lower case, no accents, words parted by single spaces. Letters outside the Latin script are kept."""
    if str(text).isascii():
        return " ".join(re.sub(r"[^a-z0-9]+", " ", str(text).lower().replace("'", "").replace(".", "")).split())
    out = []
    for ch in unicodedata.normalize("NFKD", str(text)):
        if ch.isascii():
            out.append(ch.lower() if ch.isalnum() else ("" if ch in "'." else " "))
        elif unicodedata.category(ch)[0] == "M":
            # an accent on a Latin letter goes; the vowel signs of other scripts are part of the word
            out.append("" if (not out or not out[-1] or out[-1][-1].isascii()) else ch)
        elif unicodedata.category(ch)[0] in "LN":
            out.append(LETTERS.get(ch.lower(), ch.lower()))
        elif ch in "\u2018\u2019\u02bb\u02bc\u02bf\u02be":
            out.append("")
        else:
            out.append(" ")
    return " ".join("".join(out).split())


@functools.lru_cache(maxsize=200_000)
def name_key(text: str) -> str:
    """fold() for a place's name: Saint as St, so "Saint Louis" and "St. Louis" are one."""
    return re.sub(r"\bsaint(e?)\b", r"st\1", fold(text))


LETTERS = {"ø": "o", "ł": "l", "đ": "d", "ð": "d", "þ": "th", "ß": "ss", "æ": "ae", "œ": "oe", "ı": "i", "ħ": "h", "ə": "a", "ŋ": "n"}


def stem(word: str) -> str:
    """A word without its plural: "municipalities" is "municipality", "boxes" is "box", "glass" stays."""
    w = IRREGULAR.get(word, word)
    if w != word or len(w) < 4 or not w.endswith("s") or w.endswith(("ss", "us", "is")):
        return w
    if w.endswith("ies") and len(w) > 4:
        return w[:-3] + "y"
    if w.endswith(("ches", "shes", "sses", "xes", "zes")):
        return w[:-2]
    return w[:-1]


def words(text: str) -> list[str]:
    """Every word of a text, folded and stemmed, in order."""
    return [IRREGULAR.get(stem(w), stem(w)) for w in fold(text).split()]


def tokens(text: str) -> list[str]:
    """The words that carry meaning, folded and stemmed, in order; the words of shape ("areas", "lines") among them."""
    return [w for w in words(text) if w not in PLAIN_EMPTY]


def trigrams(text: str) -> frozenset:
    t = f"  {text} "
    return frozenset(t[i:i + 3] for i in range(len(t) - 2))


def alike(a: str, b: str) -> float:
    """How alike two folded spellings are, 0 to 1: twice the shared letter triples over all of them."""
    x, y = trigrams(a), trigrams(b)
    return 2 * len(x & y) / (len(x) + len(y)) if x and y else 0.0


def years(text: str) -> list[int]:
    """The years a text names, 1000 to 2099, in order ("1300 to 1700"; a count such as "2,000 towers" is not one)."""
    return [int(m) for m in re.findall(r"(?<![\d,.])(1\d{3}|20\d{2})(?!\d|,\d|\.\d|%|\s*(?:km|m|ft|miles|mi|people|sites|towers)\b)", str(text))]
