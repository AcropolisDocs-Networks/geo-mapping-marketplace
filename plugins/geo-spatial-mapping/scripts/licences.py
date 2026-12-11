#!/usr/bin/env python3
"""licences: one reading of a licence word, name or text, for every check that asks what a licence allows (5.24.0).

    licences.py classify "CC BY-NC 4.0"            the reading, as JSON
    licences.py entry ref.boundary.world.country.ne50   a library entry's own terms and the licence text a file from it carries

5.24.0 (spec one-contract W7; audit R-05, PAR-10): five lists of licence words disagreed (two OPEN_LICENSES, four NO_CREDIT_NEEDED, two
SHARE_ALIKE with different members), so the same source passed one door and failed another: about 70 open library entries were refused
by the data package through the file door and passed through the ref door, and a CC BY layer was withheld from a page's download and
shipped in the data package. Every check now asks this module.

    classify(text)       -> {class, credit_needed, redistribute, commercial, spdx, stated, terms}
    for_entry(lic, ack)  -> the same reading for a library entry's `license` block: its class and its own flags decide, never its prose
    entry_licence(lic)   -> the licence text a file from the entry carries (data add, data derive)
    entry_terms(entry)   -> {license, attribution, license_url, library_entry}: what both doors write into a layer's provenance
    package_gate(text, entry_lic, ack) -> {ok, share_alike, why}: may this layer's data be handed on in a deliverable
    layer_gate(text, entry) -> the same for a planned layer and its whole entry (the data package and a page's download ask it)
    ack_for(entry)       -> the person's licence answer for an entry that asks one (licence_ack), or None
    OPEN, NO_CREDIT_NEEDED, SHARE_ALIKE, NON_COMMERCIAL, NO_DERIVATIVES, NO_REDISTRIBUTION: named sets, each a question put to classify
    library_class(text)  -> the library's own class word for a catalog's licence string (public-domain, open, attribution, share-alike,
                            restricted, licensed)

Classes (one per text; the most restrictive term a text states wins):

    open               no condition on use beyond a credit (the Open Government Licence, Licence Ouverte, "no use limitations");
                       `credit_needed` is false only for the public domain, US government works, CC0 and the PDDL
    attribution        open, a credit is required (CC BY, ODC-By)
    share-alike        open, a credit is required and data passed on keeps the licence (ODbL, CC BY-SA, GPL)
    non-commercial     not for commercial use (CC BY-NC, with or without SA or ND)
    no-derivatives     may not be changed (CC BY-ND)
    no-redistribution  the data may not be passed on (said in words, or the library's class `restricted`: use limited by terms)
    licensed           a paid or contract licence, or copyright with all rights kept
    unknown            no licence is stated (`stated` false), or the text is one this module cannot read (`stated` true)

`redistribute` answers "may the data itself be carried in a deliverable that is handed on" (a page's download, a data package, a
GeoPackage export); `commercial` answers "may a commercial deliverable use it". Both are false wherever the text does not say yes.
Not legal advice: a reading of words, conservative where the words are not clear. Standard library only.
"""
from __future__ import annotations

import re

CLASSES = ("open", "attribution", "share-alike", "non-commercial", "no-derivatives", "no-redistribution", "licensed", "unknown")
# the library's own class words (tags.yaml license_class) and the two the telecom pipelines and a person's own source write
LIBRARY_CLASSES = ("public-domain", "open", "attribution", "share-alike", "restricted", "licensed")
# most restrictive last: the class of several licences joined with ";" (a derived layer's inputs) is the last one any part reaches
_RANK = {c: i for i, c in enumerate(("open", "attribution", "share-alike", "no-derivatives", "non-commercial", "no-redistribution", "licensed", "unknown"))}
# what gmap.py and the tools write when nothing is stated; each is "no licence stated", never a licence
UNSTATED = ("", "none", "null", "unknown", "n/a", "not stated", "notspecified", "license not specified", "licence not specified", "as its sources",
            "see the source", "terms not stated by the publisher", "terms not stated", "no licence stated", "no license stated")

_NC = re.compile(r"\bnon[- ]?commercial\b|\bby[- ]nc\b|\bnc[- ](?:sa|nd)\b|/by-nc")
_ND = re.compile(r"\bno[- ]?deriv|\bby[- ]nd\b|\bby[- ]nc[- ]nd\b|/by-nd|/by-nc-nd")
_NR = re.compile(r"\bno[- ]redistribution\b|\bnot (?:to )?(?:be )?(?:redistributed|passed on|shared)\b|\bredistribution (?:is )?(?:not (?:permitted|allowed)|prohibited|forbidden)\b"
                 r"|\binternal use\b|\bfor internal\b")
_INTERNAL = re.compile(r"\binternal use\b|\bfor internal\b")
_US_GOV = re.compile(r"17\s*u\.?\s*s\.?\s*c\.?\s*(?:§\s*)?(?:105|403)\b|work of the u\.s\. government|works of the united states government")
_PD = re.compile(r"publicdomain|\bpublic[- ]domain\b|\bcc0\b|\bcc[- ]zero\b|\bpddl\b|\bus-pd\b|\busgov\b|dl-de/zero")
_SA = re.compile(r"\bodbl\b|open database licen[cs]e|share[- ]?alike|\bby[- ]sa\b|/by-sa|\bsa/|\bgpl\b|gnu general public")
_BY = re.compile(r"creativecommons\.org/licenses/by|\bcc[- ]by\b|\bodc[- ]by\b|\battribution\b|dl-de/by")
_OPEN = re.compile(r"opendefinition|open data commons|open government licen[cs]e|\bogl\b|licence ouverte|\betalab\b|no access (?:and|or) use limitations"
                   r"|no use limitations|no restrictions")
_LICENSED = re.compile(r"proprietary|copyright|©|all rights|licen[cs]e agreement|\blicensed\b|\bsubscription\b|commercial licen[cs]e")

# 5.24.0 (audit R-04): a licence's name as a credit line states it, in SPDX spelling. Read from a credit, never from a note about a
# publisher's other products.
NAMES = ((r"\bODbL\b|Open Database Licen[cs]e", "ODbL-1.0"), (r"CC[\s-]?BY[\s-]?NC[\s-]?SA[\s-]?(\d\.\d)", "CC-BY-NC-SA-{0}"),
         (r"CC[\s-]?BY[\s-]?NC[\s-]?ND[\s-]?(\d\.\d)", "CC-BY-NC-ND-{0}"), (r"CC[\s-]?BY[\s-]?SA[\s-]?(\d\.\d)", "CC-BY-SA-{0}"),
         (r"CC[\s-]?BY[\s-]?NC[\s-]?(\d\.\d)", "CC-BY-NC-{0}"), (r"CC[\s-]?BY[\s-]?ND[\s-]?(\d\.\d)", "CC-BY-ND-{0}"),
         (r"CC[\s-]?BY[\s-]?(\d\.\d)", "CC-BY-{0}"), (r"\bCC0\b", "CC0-1.0"),
         (r"Licence Ouverte|Open Licence(?: 2\.0)? \(Etalab\)|Etalab", "Licence Ouverte 2.0"),
         (r"Open Government Licen[cs]e|\bOGL(?:-UK)?\b", "OGL-UK-3.0"), (r"\bGPL[\s-]?(\d\.\d)|GNU General Public Licen[cs]e", "GPL-3.0"),   # 5.23.2: historical-basemaps
         (r"\bODC[\s-]?By\b", "ODC-By-1.0"), (r"\bPDDL\b", "PDDL-1.0"), (r"public domain", "Public domain"))


def name_in(text) -> str | None:
    """The licence a line of text names, in SPDX spelling ("Data CC BY 4.0, GeoNames" -> CC-BY-4.0), or None."""
    for pat, name in NAMES:
        m = re.search(pat, str(text or ""), re.I)
        if m:
            return name.format(*m.groups())
    return None


def _one(cls: str, *, credit: bool = True, redistribute: bool = False, commercial: bool = False, spdx: str | None = None, stated: bool = True,
         terms: tuple = ()) -> dict:
    return {"class": cls, "credit_needed": credit, "redistribute": redistribute, "commercial": commercial, "spdx": spdx, "stated": stated,
            "terms": tuple(terms)}


_WORDS = {
    "public-domain": lambda: _one("open", credit=False, redistribute=True, commercial=True),
    "open": lambda: _one("open", redistribute=True, commercial=True),
    "attribution": lambda: _one("attribution", redistribute=True, commercial=True),
    "share-alike": lambda: _one("share-alike", redistribute=True, commercial=True, terms=("share-alike",)),
    "open-share-alike": lambda: _one("share-alike", redistribute=True, commercial=True, terms=("share-alike",)),
    # the library's `restricted` is "use limited by terms": which terms is not in the word, so nothing is assumed allowed
    "restricted": lambda: _one("no-redistribution"),
    "internal": lambda: _one("no-redistribution"),
    "licensed": lambda: _one("licensed"),
    "client-proprietary": lambda: _one("licensed"),
    "proprietary": lambda: _one("licensed"),
}


def _spdx(text: str, cls: str) -> str | None:
    n = name_in(text)
    return None if n in (None, "Public domain") else n


def _read(t: str) -> dict:
    if t in UNSTATED:
        return _one("unknown", stated=False)
    if t in _WORDS:
        return _WORDS[t]()
    nc, nd, nr, sa = bool(_NC.search(t)), bool(_ND.search(t)), bool(_NR.search(t)), bool(_SA.search(t))
    terms = tuple(k for k, v in (("non-commercial", nc), ("no-derivatives", nd), ("no-redistribution", nr), ("share-alike", sa)) if v)
    if nr:
        return _one("no-redistribution", commercial=not (nc or _INTERNAL.search(t)), spdx=_spdx(t, "nr"), terms=terms)
    if nc:
        return _one("non-commercial", spdx=_spdx(t, "nc"), terms=terms)
    if nd:
        return _one("no-derivatives", commercial=True, spdx=_spdx(t, "nd"), terms=terms)
    if _PD.search(t) or _US_GOV.search(t):
        return _one("open", credit=False, redistribute=True, commercial=True, spdx=_spdx(t, "pd"))
    if sa:
        return _one("share-alike", redistribute=True, commercial=True, spdx=_spdx(t, "sa"), terms=terms)
    if _BY.search(t):
        return _one("attribution", redistribute=True, commercial=True, spdx=_spdx(t, "by"))
    if _OPEN.search(t):
        return _one("open", redistribute=True, commercial=True, spdx=_spdx(t, "open"))
    if _LICENSED.search(t):
        return _one("licensed")
    return _one("unknown")


def classify(name_or_text) -> dict:
    """What a licence class word, name, SPDX id, address or sentence allows:

        {class: open|attribution|share-alike|non-commercial|no-derivatives|no-redistribution|licensed|unknown,
         credit_needed: bool, redistribute: bool, commercial: bool, spdx: str|None,
         stated: bool            false when no licence is stated at all (empty, "unknown", "as its sources", "see the source")
         terms: (str, ...)}      the limiting terms the text itself states, of non-commercial, no-derivatives, no-redistribution, share-alike

    Several licences joined with ";" (the inputs of a derived layer) read as the most restrictive of them. A text this module cannot
    read is `unknown` and allows nothing, as a catalog's uninterpreted licence always has."""
    if isinstance(name_or_text, dict):                       # a library entry's licence block: its class and flags
        return for_entry(name_or_text)
    t = re.sub(r"\s+", " ", str(name_or_text if name_or_text is not None else "")).strip().lower().replace("_", "-")
    parts = [p.strip() for p in t.split(";") if p.strip()] if ";" in t else [t]
    if len(parts) <= 1:
        return _read(parts[0] if parts else "")
    rs = [_read(p) for p in parts]
    worst = max(rs, key=lambda r: _RANK[r["class"]])
    return {"class": worst["class"], "credit_needed": any(r["credit_needed"] for r in rs), "redistribute": all(r["redistribute"] for r in rs),
            "commercial": all(r["commercial"] for r in rs), "spdx": None, "stated": all(r["stated"] for r in rs),
            "terms": tuple(dict.fromkeys(x for r in rs for x in r["terms"]))}


def _effective(lic: dict | None, ack: dict | None) -> dict:
    out = dict(lic or {})
    if ack:
        try:
            import licence_ack as la
            out = la.effective(out, ack)
        except Exception:  # noqa: BLE001 - without the acknowledgment reader the entry's own flags stand
            pass
    return out


def for_entry(lic: dict | None, ack: dict | None = None) -> dict:
    """The reading of a library entry's `license` block: its class word, then its own flags (`redistribute_ok`, `commercial_ok`), then
    the uses the person acknowledged for their own licence (licence_ack). Never its note or credit: prose says what a publisher's other
    products carry (audit R-04). A class the entry does not state reads as unknown."""
    lic = _effective(lic, ack)
    out = dict(classify(lic.get("class")))
    uses = set((lic.get("acknowledged") or {}).get("uses") or [])
    if lic.get("redistribute_ok") is False and "redistribution" not in uses:
        if out["redistribute"]:
            out["class"] = "no-redistribution"
        out["redistribute"] = False
        out["terms"] = tuple(dict.fromkeys((*out["terms"], "no-redistribution")))
    elif "redistribution" in uses:
        out["redistribute"] = True                          # the person's own licence covers passing the data on (audit R-16)
    if lic.get("commercial_ok") is False and "commercial" not in uses:
        if out["commercial"] and out["class"] in ("open", "attribution", "share-alike"):
            out["class"] = "non-commercial"
        out["commercial"] = False
        out["terms"] = tuple(dict.fromkeys((*out["terms"], "non-commercial")))
    elif lic.get("commercial_ok") is True or "commercial" in uses:
        out["commercial"] = True
    out["spdx"] = str(lic.get("spdx")) if lic.get("spdx") else None
    return out


def same_terms(a: dict, b: dict) -> bool:
    """Whether two readings allow the same things (open and attribution differ only in name)."""
    fam = lambda c: "open" if c in ("open", "attribution") else c      # noqa: E731
    return (fam(a["class"]) == fam(b["class"]) and a["credit_needed"] == b["credit_needed"] and a["redistribute"] == b["redistribute"]
            and a["commercial"] == b["commercial"])


def entry_licence(lic: dict | None) -> str:
    """The licence text a file fetched from a library entry carries. The entry's `spdx` or `name` when it states one; else the licence
    its credit line names (ODbL-1.0 for "© OpenStreetMap contributors (ODbL)") when that licence allows exactly what the entry's class
    and flags allow; else the class word, with the entry's own limits said in words ("attribution; no redistribution").

    5.24.0 (audit R-04): the name was the first pattern found in the credit and the note, so a licensed entry became CC-BY-SA-4.0 (its
    note says its public maps are), a no-redistribution one ODbL-1.0 and a non-commercial one CC-BY-4.0, and the text then passed the
    lists that read it. The note is never read; a name is kept only when it agrees with the entry's own fields."""
    lic = lic or {}
    if lic.get("spdx") or lic.get("name"):
        return str(lic.get("spdx") or lic.get("name"))
    cls = str(lic.get("class") or "").strip()
    if not cls:
        return "unknown"
    own = for_entry(lic)
    named = name_in(lic.get("attribution_text"))
    if named and same_terms(classify(named), own):
        return named
    said = [w for w, hit in (("no redistribution", lic.get("redistribute_ok") is False and classify(cls)["redistribute"]),
                             ("non-commercial", lic.get("commercial_ok") is False and classify(cls)["commercial"])) if hit]
    return "; ".join([cls, *said])


def entry_terms(entry: dict | None) -> dict:
    """What a layer's provenance takes from a library entry, whichever door the data came through (a `ref` layer the build fetches, or
    a file brought in with `gmap.py data add`): the licence text, the credit its licence block states, and the entry's id under
    `library_entry`, which is the key the build reads to attach the entry to a file layer (so MAP-REF-004, MAP-LIC-018 and the
    redistribution gate run for it; audit R-01)."""
    e = entry or {}
    lic = e.get("license") or {}
    out = {"license": entry_licence(lic) if lic else "unknown"}
    if lic.get("attribution_text"):
        out["attribution"] = str(lic["attribution_text"])
    if lic.get("url"):
        out["license_url"] = str(lic["url"])
    if e.get("id"):
        out["library_entry"] = str(e["id"])
    return out


def _sa(r: dict | None) -> bool:
    return bool(r) and (r["class"] == "share-alike" or "share-alike" in r["terms"])


def package_gate(text, entry_lic: dict | None = None, ack: dict | None = None) -> dict:
    """May a layer's data be carried in a deliverable that is handed on (the data package, a page's download)?

        {ok, share_alike, why}

    With no library entry, the licence text of the layer's record decides. With one, the entry decides, by its own class and flags; a
    restricted or licensed entry is carried only when the person's acknowledged licence covers redistribution (audit R-16). The text
    then refuses only for a limit the entry does not state itself (a licence typed over a `ref` layer), so a `ref` layer (text = the
    class word) and a file from the same entry (text = `entry_licence`, which says the entry's own limits in words) get one answer."""
    c = classify(text)
    ent = for_entry(entry_lic, ack) if entry_lic else None
    sa = _sa(c) or _sa(ent)
    if ent is not None:
        acked = "redistribution" in set((_effective(entry_lic, ack).get("acknowledged") or {}).get("uses") or [])
        if acked:
            return {"ok": True, "share_alike": sa, "why": "the person's own licence covers passing the data on (the licence pop-up's answer)"}
        if not ent["redistribute"]:
            return {"ok": False, "share_alike": sa, "why": f"its source's licence ({ent['class']}) does not allow the data to be passed on"}
        extra = [t for t in c["terms"] if t not in ent["terms"] and t != "share-alike"]
        if extra or (c["class"] == "licensed" and ent["class"] != "licensed"):
            return {"ok": False, "share_alike": sa, "why": f"its licence reads as {c['class']}"}
        return {"ok": True, "share_alike": sa, "why": ""}
    if not c["redistribute"]:
        return {"ok": False, "share_alike": sa, "why": "no licence is stated" if not c["stated"] else f"its licence reads as {c['class']}"}
    return {"ok": True, "share_alike": sa, "why": ""}


def ack_for(entry: dict | None) -> dict | None:
    """The person's licence answer for a library entry that asks one (licence_ack), or None."""
    try:
        import licence_ack as la
        req = la.required(entry) if entry else None
        if not req or req.get("per_variant"):
            return None
        return la.current(str(entry.get("id")))
    except Exception:  # noqa: BLE001 - no answer can be read: the entry's own flags stand
        return None


def layer_gate(text, entry: dict | None) -> dict:
    """package_gate for a planned layer: its record's licence text and its library entry (the whole entry, whose acknowledgment is looked
    up). The data package and a page's download both ask this, so a layer is handed on by both or by neither (audit PAR-10)."""
    lic = (entry or {}).get("license") if entry else None
    return package_gate(text, lic if (entry and isinstance(lic, dict)) else ({} if entry else None), ack_for(entry) if entry else None)


def library_class(text) -> str:
    """The library's class word for a licence string a catalog states (catalog_search.license_class_of): public-domain, open,
    attribution, share-alike, licensed, or restricted for everything that limits use or cannot be read.

    5.24.0 (audit R-08): CC BY-NC, BY-NC-SA and BY-ND read as attribution or share-alike, because "by" and "sa" were tested first, so
    `gmap.py take` took them without the person's word."""
    c = classify(text)
    if c["class"] == "open":
        return "open" if c["credit_needed"] else "public-domain"
    return c["class"] if c["class"] in ("attribution", "share-alike", "licensed") else "restricted"


# every class word and licence name the plugin itself writes or tests; iterating a named set gives the ones that pass its question
KNOWN = ("public-domain", "public domain", "cc0", "cc0-1.0", "pddl", "open", "attribution", "cc-by", "cc-by-4.0", "cc by 4.0", "odc-by", "ogl-uk-3.0",
         "licence ouverte 2.0", "share-alike", "odbl", "odbl-1.0", "cc-by-sa", "cc-by-sa-4.0", "cc-by-sa-3.0", "cc by-sa", "cc by-sa 4.0",
         "cc by-sa 3.0", "gpl-3.0", "open-share-alike", "cc-by-nc-4.0", "cc-by-nc-sa-4.0", "cc-by-nd-4.0", "restricted",
         "licensed", "client-proprietary", "proprietary", "unknown")


class Named:
    """A named set of licences, kept as its question: `text in licences.NO_CREDIT_NEEDED` asks `classify`, so a spelling no list held
    ("CC0 1.0", "Public Domain", "ODbL 1.0") gets the same answer at every site. Iterating gives the known words that pass."""

    def __init__(self, name: str, test):
        self.name, self._test = name, test

    def __contains__(self, text) -> bool:
        return bool(self._test(classify(text)))

    def __iter__(self):
        return iter([w for w in KNOWN if w in self])

    def __repr__(self) -> str:
        return f"licences.{self.name}({', '.join(self)})"


OPEN = Named("OPEN", lambda c: c["redistribute"])                              # open, attribution, share-alike: may be handed on
NO_CREDIT_NEEDED = Named("NO_CREDIT_NEEDED", lambda c: not c["credit_needed"])   # the public domain, CC0, the PDDL
SHARE_ALIKE = Named("SHARE_ALIKE", lambda c: c["class"] == "share-alike")
NON_COMMERCIAL = Named("NON_COMMERCIAL", lambda c: "non-commercial" in c["terms"])
NO_DERIVATIVES = Named("NO_DERIVATIVES", lambda c: "no-derivatives" in c["terms"])
NO_REDISTRIBUTION = Named("NO_REDISTRIBUTION", lambda c: "no-redistribution" in c["terms"])
# the library class words that are open (gmap.py take: terms a catalog find may come in under without the person's word)
OPEN_CLASSES = tuple(w for w in LIBRARY_CLASSES if w in OPEN)


def is_open(text) -> bool:
    return text in OPEN


def credit_needed(text) -> bool:
    return text not in NO_CREDIT_NEEDED


def is_share_alike(text) -> bool:
    return text in SHARE_ALIKE


def redistributable(text, entry_lic: dict | None = None, ack: dict | None = None) -> bool:
    return package_gate(text, entry_lic, ack)["ok"]


def stated(text) -> bool:
    """Whether a licence is stated at all (audit R-07): false for an empty value and for the placeholders the road itself writes."""
    return classify(text)["stated"]


def main(argv=None) -> int:
    import argparse
    import json
    ap = argparse.ArgumentParser(description="What a licence word, name or text allows; or a library entry's own terms.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("classify", help="read one licence text")
    c.add_argument("text")
    e = sub.add_parser("entry", help="a library entry's terms and the licence text a file from it carries")
    e.add_argument("id")
    a = ap.parse_args(argv)
    if a.cmd == "classify":
        print(json.dumps(classify(a.text), indent=2))
        return 0
    import ref_library as rl
    ent = next((x for x in rl.all_entries("all") if x.get("id") == a.id), None)
    if ent is None:
        print(f"licences: no library entry {a.id}")
        return 2
    print(json.dumps({"terms": entry_terms(ent), "reading": for_entry(ent.get("license"))}, indent=2))
    return 0


if __name__ == "__main__":
    import sys
    sys.exit(main())
