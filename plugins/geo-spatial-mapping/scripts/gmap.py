#!/usr/bin/env python3
"""gmap: one road to a map (5.0.0). Every map takes the same steps, and each step hands over the rules for the next.

    gmap.py brief   --region "Tempe, Arizona" | --bbox W,S,E,N [--place NAME]  --message "..."  --intent site-map
                    [--need "cell towers" ...] [--ask "theme=dark | make it dark, like a circuit board" ...]
                    [--outcome explain] [--audience external] [--template square-social] [--title T --subtitle S --tagline G]
                    [--computer linked|none] [--id ID]
    gmap.py sources [--count]                      every source that could serve each need, and what else is available here
    gmap.py sources --search                       5.1.0: also what the open data catalogs hold for each need (candidates c1, c2 ...)
    gmap.py choose  NEED ENTRY_ID --why "..."      take one source for a need (the others are recorded as seen and not taken)
    gmap.py take    NEED cN --confirm-host HOST    5.1.0: a catalog find through the plugin's door, with a record [--layer N] [--asked "their words"]
    gmap.py need    add|decline THEME [--why "..."]
    gmap.py data    plan | add NEED --file F | file NAME --path F --source S --license L | derive NAME --op OP --in F --out F [--param k=v]
                    | step NAME --script S [--in F ...] --out F [...] [-- ARGS]
    gmap.py compose [--out map.yaml]               the MapSpec from the defaults, the intent, the brief, the asks and the data
    gmap.py set     KEY=VALUE [...] [--layer ID] [--asked "their words"]
    gmap.py draft                                  lint, the small pictures, the readings and the cold-read packet
    gmap.py cold    --answer FILE | --text "..."   what a fresh reader said the map tells, beside the message
    gmap.py build   [--formats svg,pdf,png]        the finished files; unexplained deviations are drawn at their default and said
    gmap.py review                                 how the map was made, in numbers (the road rubric)
    gmap.py record  FILE ... [--tool T]            5.20.0: a video made from the job's MapSpec by another tool, as a build of the job
    gmap.py status | rules STEP | intents | usage

A job is one map. Its record is `<work>/.geo-mapping/jobs/<id>/job.json`: the brief, the asks, the sources seen and taken for each need,
every data item with how it came in (a library entry, a data tool, an op, a registered step, the person's file), the drafts, the builds.
The MapSpec stays the build's input and can be edited by hand; the build compares it with the standing defaults (data/policy.yaml) either
way. A build run by gmap enforces them: a default changed with no ask and no intent is drawn at its default and said in one line.

Nothing here fetches from the network except `sources --count` (one count request for a service entry, through the plugin's own door) and
the build's plan step. Exit 0 done; 2 a request it cannot carry out as given; 3 the build was blocked; 4 stopped for the person
(a source needs their computer, or a need has no source); 5 a library layer of the map could not be fetched.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import subprocess
import sys
import urllib.parse
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT / "lints"))

import gmap_common as gc  # noqa: E402
import compose_ask  # noqa: E402
import compose_rules  # noqa: E402
import policy  # noqa: E402
import spec_gate  # noqa: E402

STEPS_FILE = ROOT / "data" / "steps.yaml"
EXIT_PERSON = gc.EXIT_REFUSED
CLOUD_PLACES = ("cloud",)
GEO_LIBS = ("geopandas", "shapely", "pyproj", "rasterio", "fiona", "pyogrio", "scipy", "numpy", "pandas", "h3", "duckdb", "laspy", "pyarrow", "networkx", "sklearn")
PICTURE_EXT = (".png", ".svg", ".pdf", ".html")


class JobError(Exception):
    def __init__(self, msg: str, code: int = gc.EXIT_USAGE):
        super().__init__(msg)
        self.code = code


# ---------------------------------------------------------------------------------------------------------------- the job record
def now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def slug(text: str, n: int = 48) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", gc.ascii_fold(text)).strip("-")
    if len(s) > n and s[n] != "-" and "-" in s[n // 2:n]:
        # 5.23.3 (run day 9, item 26): cut at a word, never inside one ("the-ottoman-tide-across-the-mediterranea")
        return s[:n].rsplit("-", 1)[0] or "map"
    return (s[:n].rstrip("-")) or "map"


def job_id_for(given: str | None, brief: dict) -> str:
    """5.20.0 (audit A11): a job is named for what it is: --id when given, else the title, else the place and intent with a short hash of the
    message. The message slug alone made ids like 'most-of-arizona-s-counties-earn-less-than-the-st', long and hard to tell apart."""
    if given:
        return slug(given)
    if brief.get("title"):
        return slug(brief["title"], 40)
    reg = brief.get("region") or {}
    place = reg.get("place") or reg.get("admin") or brief.get("place_name") or "area"
    if isinstance(place, list):
        place = "-".join(place[:2])
    h = hashlib.sha1(brief["message"].encode("utf-8")).hexdigest()[:4]
    return f"{slug(place, 24)}-{slug(brief.get('intent') or 'map', 16)}-{h}"


def jobs_root(create: bool = False) -> Path:
    p = gc.workdir(create=create) / "jobs"
    if create:
        p.mkdir(parents=True, exist_ok=True)
    return p


def job_dir(jid: str) -> Path:
    return jobs_root() / jid


def current_id() -> str | None:
    env = os.environ.get("GMAP_JOB")
    if env:
        return env
    p = jobs_root() / "current.txt"
    try:
        return p.read_text(encoding="utf-8").strip() or None
    except OSError:
        return None


def load(jid: str | None = None) -> dict:
    jid = jid or current_id()
    if not jid:
        raise JobError("no map job is open here: start one with gmap.py brief (gmap.py rules brief says what it needs)")
    p = job_dir(jid) / "job.json"
    if not p.is_file():
        raise JobError(f"no job '{jid}' in {jobs_root()}")
    job = json.loads(p.read_text(encoding="utf-8"))
    _use(job)
    return job


def _use(job: dict) -> None:
    global _JOB
    _JOB = job


def save(job: dict) -> None:
    d = job_dir(job["id"])
    d.mkdir(parents=True, exist_ok=True)
    job["updated"] = now()
    (d / "job.json").write_text(json.dumps(job, indent=1, ensure_ascii=False, default=str), encoding="utf-8")
    (jobs_root(create=True) / "current.txt").write_text(job["id"], encoding="utf-8")


def log(job: dict, step: str, what: str, **more) -> None:
    job.setdefault("log", []).append({"at": now(), "step": step, "what": what, **more})
    order = steps_doc().get("order") or []
    if step in order and order.index(step) >= order.index(job.get("step", order[0])) if job.get("step") in order else True:
        job["step"] = step


def sha256(path: Path) -> str | None:
    try:
        h = hashlib.sha256()
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return None


def steps_doc() -> dict:
    import yaml
    try:
        return yaml.safe_load(STEPS_FILE.read_text(encoding="utf-8")) or {}
    except OSError:
        return {}


_JOB: dict = {}           # 5.20.0 (audit B2, B5): the job this command works on, for the rules it prints


def step_reads(st: dict, intent: str | None, kind: str | None = None) -> tuple[list[str], str | None]:
    """A step's pages to read: a list, or by intent (`all` plus the intent's own; `when` is a line about pages for particular cases).
    5.24.0 (spec one-contract W2, W9; audits PS-17, REC-17): and by the deliverable's kind, from the step's `kinds:` (beside `read:`, as
    data/steps.yaml writes it; a `kinds:` inside `read:` is read too): the kind's list (or its family's: video, story, slides, export) takes
    the place of the general list, and the intent's own pages are added. With neither intent nor kind: every page named."""
    rd = st.get("read") or []
    by_kind = st.get("kinds") if isinstance(st.get("kinds"), dict) else {}
    if isinstance(rd, dict) and isinstance(rd.get("kinds"), dict):
        by_kind = {**rd["kinds"], **by_kind}
    own = (by_kind.get(kind) or by_kind.get(kind_group(kind)) or by_kind.get(str(kind).split(".")[0])) if kind else None
    if isinstance(rd, list):
        return (list(own) if own else list(rd)), None
    if not intent and not kind:
        pages = [p for k, v in rd.items() if k not in ("when", "kinds") and isinstance(v, list) for p in v] + [p for v in by_kind.values() for p in v or []]
        return list(dict.fromkeys(pages)), rd.get("when")
    base = list(own) if own else list(rd.get("all") or [])
    pages = base + ([p for p in (rd.get(intent) or []) if p not in base] if intent else [])
    return list(dict.fromkeys(pages)), rd.get("when")


def kind_group(kind: str | None) -> str | None:
    """The name a kind is read under in steps.yaml `kinds:`: web (a page, a cube), atlas, sheet, video (every video kind), story (a story
    output), slides, export."""
    k = str(kind or "")
    return ("web" if k in ("web", "cube") else "video" if k.startswith("video") else "story" if k.startswith("story") else
            "export" if k.startswith("export") else k or None)


# a step steps.yaml does not have yet (the `make` step), so its lines are never "no step"
_STEP_FALLBACK = {"make": {"says": "A deliverable made from the job's map (a video, slides, a story output, an export), with the job's rules enforced, "
                                   "recorded in the job with its kind.",
                           "command": "gmap.py make <kind> [--out DIR] [--files FILE ...] [-- <builder arguments>]",
                           "rules": ["The builder runs with the job's rules enforced; its deviations and findings are in its record. Never run the "
                                     "builder by hand for a job's map.",
                                     "A file made elsewhere from the job's map comes in with gmap.py record FILE --kind KIND.",
                                     "Grade it with gmap.py grade --of <kind>; a data export is not a picture and is not graded."]}}


def _job_kind() -> str | None:
    try:
        return build_kind(_JOB) if _JOB.get("spec") or (_JOB.get("brief") or {}).get("kind") else None
    except Exception:  # noqa: BLE001
        return None


def rules_lines(step: str, limit: int = 40, full: bool = True, kind: str | None = None) -> list[str]:
    """A step's rules in at most `limit` lines: what it is for, the command, the rules, the pages to read. Not `full`: the command only.
    5.24.0 (spec one-contract W2; audit RM-12): the command is the kind's (a page is built as html, an atlas with --as atlas, a made
    deliverable is graded with --of); the kind is the job's when none is given."""
    st = (steps_doc().get("steps") or {}).get(step) or _STEP_FALLBACK.get(step)
    if not st:
        return [f"no step '{step}' (the steps: {', '.join(steps_doc().get('order') or [])})"]
    kind = kind or _job_kind()
    L = [f"Step: {step}. {st.get('says')}", f"  {(_kind_command(step, kind) if kind else None) or st.get('command')}"]
    if not full:
        return L + [f"  (its rules were printed earlier in this job: gmap.py rules {step})"]
    L += [f"  - {r}" for r in st.get("rules") or []]
    pages, when = step_reads(st, ((_JOB.get("brief") or {}).get("intent")), kind)
    if pages:
        L.append("  read when a rule names it: " + ", ".join(pages) + '   (python3 "$GMAP_ROOT/scripts/modules.py" read <page>)')
    if when:
        L.append(f"  also: {when}")
    return L[:limit]


def _once(step: str) -> list[str]:
    """A step's own rules, printed in full once per job."""
    shown = _JOB.setdefault("rules_shown", []) if _JOB else []
    if step in shown:
        return []
    if _JOB:
        shown.append(step)
    return rules_lines(step)


def next_lines(step: str, kind: str | None = None) -> list[str]:
    """The next step's lines: in full the first time the job reaches it, then the command alone (audit B2: 42% of the road's printed
    output was rules printed again). 5.24.0: `kind`, the deliverable the step is for (its command; default the job's)."""
    shown = _JOB.setdefault("rules_shown", []) if _JOB else []
    full = step not in shown
    if _JOB and full:
        shown.append(step)
        try:
            save(_JOB)
        except Exception:  # noqa: BLE001
            pass
    return ["", "Next"] + rules_lines(step, full=full, kind=kind) + ([f'  (gmap.py is: python3 "{HERE / "gmap.py"}")'] if full else [])


_OUT_BYTES = [0]


def rel(p) -> str:
    """5.20.0 (audit B3): a path under the working folder is printed relative to it (absolute paths were 13% of the road's output)."""
    try:
        return str(Path(p).resolve().relative_to(Path.cwd().resolve()))
    except (ValueError, OSError):
        return str(p)


def out(lines) -> None:
    text = "\n".join(str(x) for x in lines)
    try:
        here = str(Path.cwd().resolve()) + os.sep
        # a fresh agent's prompt and its answer file stay absolute: the agent may start in another folder
        text = "\n".join(ln if ("Read the file" in ln or "--answer" in ln) else ln.replace(here, "") for ln in text.split("\n"))
    except OSError:
        pass
    print(text)
    _OUT_BYTES[0] += len(text.encode("utf-8")) + 1       # 5.20.0 (audit C3): what the road printed, in the ledger line
    gc.ledger_note(stdout_bytes=_OUT_BYTES[0])


# ---------------------------------------------------------------------------------------------------------------- where the session runs
def where(computer: str | None = None) -> dict:
    """The place this process runs and what it reaches (data/execution-routes.yaml), in words for the brief."""
    try:
        import env_probe
        pl = env_probe.place()
    except Exception:  # noqa: BLE001
        pl = "unknown"
    computer = (computer or os.environ.get("GMAP_COMPUTER") or "unknown").lower()
    cloud = pl in CLOUD_PLACES
    cannot = []
    if cloud:
        # 5.25.13 (run 20, issue 58-2): Overpass was listed as out of reach without asking; overpass-api.de answered from this workspace.
        # The host is tried once (a few seconds, never under tests) and the clause is kept only when it does not answer
        try:
            import themes
            osm_off = themes.cloud_unreachable("overpass-api.de", untried=True)
        except Exception:  # noqa: BLE001
            osm_off = True
        cannot = (["OpenStreetMap by query (Overpass, ohsome)"] if osm_off else []) + ["any source that needs one of the person's keys (NASA Earthdata, OpenCelliD, openrouteservice, a tile provider)",
                  "the person's own files, until they are attached or their folder is connected"]
    line = {"cloud": "the cloud workspace", "cowork-vm": "the session's own machine beside the connected folders"}.get(pl, "the person's own computer" if pl.startswith("host") else pl)
    return {"place": pl, "says": line, "computer": computer, "cloud": cloud, "cannot_reach": cannot}


def where_lines(w: dict, files=None) -> list[str]:
    # 5.24.3 (run day 12, i034.4): a brief that named the person's files (--file) and can read them said in the same breath that their files
    # were "not reachable from here"; the clause is dropped when every named file is readable, and names the ones that are not
    files = [str(f) for f in files or []]
    if files and w.get("cannot_reach"):
        missing = [f for f in files if not Path(f).expanduser().is_file()]
        w = dict(w, cannot_reach=[c for c in w["cannot_reach"] if not c.startswith("the person's own files")]
                 + ([f"the person's files not found here: {', '.join(missing)}"] if missing else []))
    L = [f"Runs in: {w['says']}" + {"linked": "; the person's computer is linked (its data tools hold the keys)",
                                    "none": "; no computer is linked"}.get(w["computer"], "; whether a computer is linked was not said (--computer linked|none)")]
    if w["cannot_reach"]:
        L.append("  not reachable from here: " + "; ".join(w["cannot_reach"]))
        if w["computer"] != "linked":
            L.append("  a source that needs them stops the job with a request to link the computer; it is never swapped for another silently")
    return L


# ---------------------------------------------------------------------------------------------------------------- brief
def parse_ask(text: str) -> dict:
    """'theme=dark | make it dark, like a circuit board' -> {set, value, words}."""
    if "|" not in text or "=" not in text.split("|", 1)[0]:
        raise JobError("an ask is written KEY=VALUE | the person's words, the key and value before the bar, as "
                       f"--ask \"theme=dark | make it dark\" (got: {text[:60]}); an ask that sets nothing the MapSpec has "
                       "is written note=<a word> | the person's words")
    left, words = text.split("|", 1)
    key, value = left.split("=", 1)
    words = words.strip().strip('"').strip("'").strip()
    if len(words) < 2:
        raise JobError("an ask needs the person's own words after the bar")
    key, value = key.strip(), _value(value.strip())
    # 5.18.0: "basemap=esri" and "engine=leaflet" name an object's main field; written as given, compose put a string where the MapSpec
    # takes an object (MAP-SPEC-001, and basemap_tiles failed on it) or kept the engine only as words
    if key in ASK_ALIASES and not isinstance(value, bool):
        key = ASK_ALIASES[key]
    # 5.21.2 (run day 6, item 16): "style=classical" names the style pack (or, for a look word, the look); written as given, compose put a
    # string where the MapSpec takes an object (MAP-SPEC-001 BLOCK on the first draft)
    if key == "style" and isinstance(value, str):
        key = "style.look" if value.strip().lower() in STYLE_LOOKS else "style.pack"
    if key in ("extent", "clip", "extent.bbox") and isinstance(value, str):
        # 5.25.17 (run 24, item 71): "extent=60S | clipped at 60°S" was kept as words the MapSpec cannot hold, and the draft was the first to say so
        box = parallel_box(value)
        if box is None:
            raise JobError(f"extent={value}: write the box as extent.bbox=[W,S,E,N], or the parallel a polar map stops at (extent=60S, extent=66.5N)")
        key, value = "extent.bbox", box
    if key == "template" and isinstance(value, str) and not value.lower().startswith("custom:"):
        value = known_template(value)                      # 5.25.17 (run 24, issue 72-10): refused here with the list, as --template is, not at the draft
    return {"set": key, "value": value, "words": words}


def parallel_box(text: str) -> list | None:
    """5.25.17: "60S", "66.5 N", "south of 60°S": the lon/lat box from that parallel to its pole; four numbers: that box; else None."""
    nums = re.findall(r"-?\d+(?:\.\d+)?", text)
    if len(nums) == 4:
        return [float(n) for n in nums]
    m = re.search(r"(\d+(?:\.\d+)?)\s*°?\s*([NS])(?:orth|outh)?\b", text, re.I)
    if not m or len(nums) != 1 or not 0 < float(m[1]) < 90:
        return None
    lat = float(m[1])
    return [-180.0, -90.0, 180.0, -lat] if m[2].upper() == "S" else [-180.0, lat, 180.0, 90.0]


# 5.25.15 (run 22, item 64): "sheet=arch-d-portrait" is the template; it was kept as words and the map stayed on letter-landscape
ASK_ALIASES = {"basemap": "basemap.provider", "engine": "webmap.engine", "sheet": "template", "sheet_size": "template", "paper": "template",
               "page": "template", "size": "template"}
STYLE_LOOKS = ("auto", "classic", "focus", "clean", "network", "terrain", "surface", "bold", "dark")


def _bool_keys(o):
    """5.25.2 (run 15, i044.11): YAML reads the key `on` as a boolean, so `set 'elements.section={on: true, ...}'` wrote a key true: true and the
    element's switch was lost. A boolean key is the word it was written as: on (True) or off (False)."""
    if isinstance(o, dict):
        return {("on" if k is True else "off" if k is False else k): _bool_keys(v) for k, v in o.items()}
    if isinstance(o, list):
        return [_bool_keys(x) for x in o]
    return o


def _value(v: str):
    low = v.lower()
    if low in ("true", "on", "yes"):
        return True
    if low in ("false", "off", "no"):
        return False
    try:
        return int(v)
    except ValueError:
        pass
    try:
        return float(v)
    except ValueError:
        pass
    if v.startswith("[") or v.startswith("{"):
        try:
            import yaml
            return _bool_keys(yaml.safe_load(v))
        except Exception:  # noqa: BLE001
            return v
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":       # 5.21.1 (item 13): only a value wrapped in one pair of quotes loses them;
        return v[1:-1]                                     # "VOLT_CLASS <> 'NOT AVAILABLE'" kept its closing quote stripped, a broken where
    return v


def _library_term(*codes) -> str | None:
    """The first of these codes the library's geography vocabulary knows (us-az, then us), as its own term."""
    try:
        import library_lint as ll
        import ref_library as rl
        tags, _ = ll.load_vocab(rl.shipped_lib())
    except Exception:  # noqa: BLE001
        return next((str(c).lower() for c in codes if c), None)
    for c in codes:
        t = ll.resolve_tag(tags, "geography", str(c).lower()) if c else None
        if t:
            return t
    return None


def geography_of(brief: dict) -> str | None:
    """The library's geography term for the brief's place (us-az, us, de): the admin code named, the state or province under a small box's
    centre, the state or country a place name ends with; else the country. None lists every source of a theme."""
    reg = brief.get("region") if isinstance(brief.get("region"), dict) else {}
    try:
        if reg.get("admin"):
            codes = [str(c) for c in (reg["admin"] if isinstance(reg["admin"], list) else [reg["admin"]])]
            lands = list(dict.fromkeys(c.split("-")[0] for c in codes))
            if len(lands) > 1:
                return _common_term([_library_term(c) for c in lands])
            return _library_term(codes[0], lands[0]) if len(codes) == 1 else _library_term(lands[0])
        if brief.get("bbox"):
            import geo_locale as gl
            x0, y0, x1, y1 = brief["bbox"]
            a1 = gl.admin1_at((x0 + x1) / 2, (y0 + y1) / 2) or {}
            code = str(a1.get("iso_3166_2") or "") if (x1 - x0) < 8 else ""      # a box inside one state or province takes its sources too
            try:
                # 5.25.6 (run 13, item 39): an Alps window took the country under its centre (Italy) or the world; a box across borders
                # takes what its countries share (europe)
                import region as region_mod
                cs = list(region_mod.resolve({"bbox": [x0, y0, x1, y1]}).countries or [])
            except Exception:  # noqa: BLE001
                cs = []
            if len(cs) > 1 and not _box_mostly_one(region_mod, [x0, y0, x1, y1], cs):
                return _common_term([_library_term(c) for c in cs])
            here = _library_term(code, gl.country_at((x0 + x1) / 2, (y0 + y1) / 2))
            if here is None:                              # 5.25.16 (run 23, item 69): the box's middle is open sea: the land it holds, else the world
                return _library_term(cs[0]) or "world" if len(cs) == 1 else "world"
            return here
    except Exception:  # noqa: BLE001
        pass
    text = str(reg.get("place") or "")
    try:
        import region as region_mod
        tail = text.split(",")[-1].strip()
        sc = region_mod.us_state_code(tail) if tail else None
        code = ("US-" + sc) if sc else (region_mod.admin_by_name(tail) if tail else None)
        if code:
            return _library_term(code, code.split("-")[0])
    except Exception:  # noqa: BLE001 - a name two areas share, or no such area
        pass
    try:
        import region as region_mod
        cont = region_mod.continent_of(text) if text else None
        if cont:                                          # 5.20.0: a continent's own term (europe, north-america), else the world's
            return _library_term(slug(cont)) or "world"
        r = region_mod.resolve(reg)
        if len(r.countries or []) > 1:                    # 5.20.0: a region across borders takes what its countries share, not the first
            return _common_term([_library_term(c) for c in r.countries])
        # 5.25.15 (run 22, item 64): a region of several states or districts takes its country's sources; Great Britain took Aberdeen's
        # (gb-abd, its first district), so no national source of the United Kingdom was on the sheet
        a1 = list(r.admin1 or [])
        return _library_term(*((a1 if len(a1) == 1 else []) + list(r.countries or [])[:1]))
    except Exception:  # noqa: BLE001 - the sheet then lists every source of the theme
        return None


BOX_ONE_COUNTRY = 0.6       # 5.25.6: a box with this share of its land in one country takes that country (the lower 48 touch Canada and Mexico)


def _box_mostly_one(region_mod, box: list, codes: list) -> bool:
    """True when one country holds BOX_ONE_COUNTRY of the box's land (the US in a box over the lower 48), so the box is not across borders."""
    try:
        from shapely.geometry import box as _box
        cs = region_mod._basemap(region_mod.COUNTRIES)
        cs = cs[cs["ISO_A2_EH"].isin(codes)]
        b = _box(*[float(v) for v in box])
        areas = [float(g.intersection(b).area) for g in cs.geometry.values if g is not None]
        return bool(areas) and max(areas) >= BOX_ONE_COUNTRY * sum(areas)
    except Exception:  # noqa: BLE001
        return False


def _common_term(terms: list) -> str:
    """5.20.0: the narrowest geography term every one of these lies in (us and ca -> north-america); a country the vocabulary does not
    know, or none in common, is the world."""
    try:
        import library_lint as ll
        import ref_library as rl
        vals = ll.load_vocab(rl.shipped_lib())[0]["facets"]["geography"]["values"]
    except Exception:  # noqa: BLE001
        return "world"

    def chain(t):
        out_ = []
        while t:
            out_.append(t)
            t = (vals.get(t) or {}).get("parent") or (t.split("-")[0] if "-" in t and t.split("-")[0] in vals else None)
        return out_
    if not terms or any(t is None for t in terms):
        return "world"
    chains = [chain(t) for t in terms]
    return next((t for t in chains[0] if all(t in c for c in chains[1:])), "world")


def geography_again(brief: dict) -> tuple[str | None, str]:
    """5.11.0: the geography once more, and why there is none: a place the resolver does not know, or a package missing
    here (the brief can run before map-doctor has installed the map packages, and the lookup's import error was swallowed)."""
    missing = []
    for mod in ("geopandas", "pyproj", "shapely"):
        try:
            __import__(mod)
        except Exception:  # noqa: BLE001
            missing.append(mod)
    if missing:
        return None, f"{', '.join(missing)} not installed here (map-doctor --fix installs it), so the place could not be looked up"
    g = geography_of(brief)
    if g:
        return g, ""
    return None, "the place's state or country was not recognised (name it, as 'Tempe, Arizona', or give region.admin)"


def resolve_region(block: dict, text: str) -> dict | None:
    """5.20.0 (run day 2, items 4 and 6): the brief resolves the region the build will, with the same resolver, and stops on one it cannot.
    "Mont Blanc massif" and "South America" passed the brief (every source of every country listed) and stopped the build (MAP-REG-001).
    -> the region's record (name, definition, bounds, countries), or None when the map packages are not here to look it up (said later)."""
    try:
        import region as region_mod
    except Exception:  # noqa: BLE001 - no geodata packages yet (map-doctor installs them): the sheet says why there is no geography
        return None
    try:
        r = region_mod.resolve(block)
    except region_mod.RegionError as ex:
        # 5.24.0 (spec one-contract W7; audit R-15): with GMAP_OFFLINE=1 the town lookup downloaded two library files (53 MB); it reads only
        # the cache now, and a place it could not look up for that reason says so
        miss = _place_files_missing() if os.environ.get("GMAP_OFFLINE") == "1" else []
        off = (f" GMAP_OFFLINE is set and the town lookup's files ({', '.join(miss)}) are not in the cache, so nothing was downloaded: run "
               "the brief with the network allowed to look the place up." if miss else "")
        raise JobError(f"the region '{text}' is not one the build can draw ({ex.rule}): {ex}.{off} Or frame the map with --bbox W,S,E,N "
                       "(and --place NAME for its title)") from None
    except ImportError:
        return None
    rec = r.record()
    rec["frame_bounds"] = [round(v, 5) for v in r.frame_bounds]
    return {k: rec[k] for k in ("name", "definition", "countries", "admin1", "bounds", "frame_bounds")}


def _place_files_missing() -> list[str]:
    """5.24.0 (audit R-15): the library files a place lookup would fetch (town outlines, the gazetteer) that are not in the cache."""
    out = []
    try:
        import ref_fetch
        import region as region_mod
        for eid in [getattr(region_mod, "US_PLACE_ENTRY", None), *list(getattr(region_mod, "TOWN_IDS", []) or [])]:
            if eid and ref_fetch.cached_path(ref_fetch.find_entry(eid)) is None:
                out.append(str(eid))
    except Exception:  # noqa: BLE001 - nothing to say when the library cannot be read
        return []
    return out


BRIEF_DEFAULTS = {"template": "letter-landscape", "audience": "external"}


def kept_on_replace(jid: str) -> dict:
    """5.20.0 (run day 1, items 1-3): `brief --replace` started the job again from nothing, and its registered steps (and the files the person
    brought, the ops run) were forgotten. They are kept: each data item whose file is still there, with how it came in."""
    p = job_dir(jid) / "job.json"
    try:
        old = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    keep = [d for d in old.get("data") or [] if not d.get("path") or Path(d["path"]).exists()]
    for d in keep:
        if d.get("need") and d.get("door") in ("library fetch", "data tool", "catalog download", "service capture"):
            d["need_before"] = d.pop("need")             # a fetched file's need is taken again on the new sheet; the file stays in hand
    tm = old.get("timing") if isinstance(old.get("timing"), dict) and not old["timing"].get("actual_s") else None
    # 5.25.0 (adoption D1): a brief written again is the same map for the person: the time they were given still runs
    return {"data": keep, "replaced": {"at": now(), "created": old.get("created"), "data_kept": len(keep)}, **({"timing": tm} if tm else {})}


def brief_update(a) -> int:
    """5.21.7 (run day 8, items 22 and 24): `brief --update` changes the open job's words (message, title, subtitle, tagline) and keeps its
    choices, data and MapSpec; --replace started the job again and compose then refused the job's own map.yaml."""
    job = load(getattr(a, "job", None) or getattr(a, "id", None))
    b = job["brief"]
    changed = []
    if a.message:
        if len(a.message.split()) < 4:
            raise JobError('--message is one full sentence: what should the reader take from this map?')
        b["message"] = a.message.strip()
        changed.append("message")
    sup = set(b.get("supplied") or [])
    for k in ("title", "subtitle", "tagline"):
        mine, theirs = getattr(a, k, None), getattr(a, f"{k}_supplied", None)
        if theirs:
            b[k] = theirs
            sup.add(k)
            changed.append(k)
        elif mine:
            b[k] = mine
            sup.discard(k)
            changed.append(k)
    if not changed:
        raise JobError("brief --update changes the message, title, subtitle or tagline: give one of --message, --title, --subtitle, --tagline")
    b["supplied"] = sorted(sup)
    log(job, "brief", "the brief's " + ", ".join(changed) + " changed (--update)")
    save(job)
    L = [f"Job {job['id']}: the brief's {', '.join(changed)} changed; its choices, data and MapSpec are kept", f"  message: {b['message']}"]
    # 5.24.3 (run day 12, i034.8): the next draft kept the old subtitle without a word (the words reached the MapSpec only on another
    # compose); a MapSpec that exists is written now, its design choices untouched
    sp = Path(job["spec"]) if job.get("spec") else None
    if sp is not None and sp.is_file():
        try:
            spec = gc.load_mapspec(sp)
            if "message" in changed:                       # 5.27.0 (first pass 19-30): the page's About tab kept the old message
                spec["message"] = b["message"]
            el = spec.setdefault("elements", {}).setdefault("title", {"on": True})
            for k, key in (("title", "text"), ("subtitle", "subtitle"), ("tagline", "tagline")):
                if k in changed:
                    el[key] = b[k]
            sup_ts = [x for x in b["supplied"] if x in ("title", "subtitle")]
            if sup_ts:
                el["supplied"] = True if set(sup_ts) == {"title", "subtitle"} else sup_ts
            else:
                el.pop("supplied", None)
            write_spec(sp, spec)
            L.append("  the MapSpec's " + ", ".join(k for k in changed if k != "message") + " written (its design choices are kept)"
                     if [k for k in changed if k != "message"] else "  the message is the brief's; the MapSpec's words are unchanged")
        except Exception as ex:  # noqa: BLE001 - said, and compose carries the words instead
            L.append(f"  the MapSpec was not changed ({str(ex)[:120]}): gmap.py compose carries the words into it")
    out(L)
    return gc.EXIT_OK


def file_extent(files: list) -> dict:
    """5.25.0 (adoption C2): the place of a map asked for from a file alone: the file's extent in degrees, read (geo-inspect's reader) before
    anything is planned, with what is in it in one line."""
    f = Path(str(files[0])).expanduser()
    if not f.is_file():
        raise JobError(f"--file {f} is not there; give the place with --region or --bbox")
    try:
        import geopandas as gpd
        pts = csv_points(f)
        if f.suffix.lower() in CSV_SUFFIXES:
            if not pts:
                raise JobError(f"{f.name} has no latitude and longitude (or WKT) columns; give the place with --region or --bbox")
            import pandas as pd
            df = pd.read_csv(f, sep=None, engine="python", encoding="utf-8-sig")
            if pts.get("wkt"):
                gdf = gpd.GeoDataFrame(df, geometry=gpd.GeoSeries.from_wkt(df[pts["wkt"]]), crs=pts.get("crs"))
            else:
                gdf = gpd.GeoDataFrame(df, geometry=gpd.points_from_xy(df[pts["x"]], df[pts["y"]]), crs=pts.get("crs") or "EPSG:4326")
        else:
            gdf = gpd.read_file(f)
    except JobError:
        raise
    except ImportError:
        raise JobError("the map packages are not installed here, so the file's extent cannot be read: give the place with --region or --bbox "
                       "(map-doctor installs them)") from None
    except Exception as ex:  # noqa: BLE001
        raise JobError(f"{f.name} could not be read ({type(ex).__name__}): run geo-inspect on it, or give the place with --region or --bbox") from None
    if gdf.crs is not None and str(gdf.crs).upper() not in ("EPSG:4326", "OGC:CRS84"):
        gdf = gdf.to_crs(4326)
    w_, s_, e_, n_ = (float(v) for v in gdf.total_bounds)
    if gdf.crs is None and max(abs(w_), abs(e_)) > 180:
        raise JobError(f"{f.name} has projected coordinates and no CRS; give the place with --region or --bbox (geo-inspect says more)")
    if not all(map(lambda v: v == v, (w_, s_, e_, n_))) or e_ < w_ or n_ < s_:
        raise JobError(f"{f.name} has no geometry with an extent; give the place with --region or --bbox")
    pad = max((e_ - w_), (n_ - s_)) * 0.05 or 0.01        # a little room around the data, and a single point gets a small box
    bb = [round(max(-180.0, w_ - pad), 5), round(max(-90.0, s_ - pad), 5), round(min(180.0, e_ + pad), 5), round(min(90.0, n_ + pad), 5)]
    geoms = sorted({str(t) for t in gdf.geom_type.dropna().unique()})
    fields = [c for c in gdf.columns if c != "geometry"]
    return {"name": f.stem.replace("_", " ").replace("-", " "), "file": str(f), "bbox": bb, "bbox_text": ",".join(str(v) for v in bb),
            "summary": f"{len(gdf)} {('/'.join(geoms) or 'feature').lower()} feature(s); fields: {', '.join(map(str, fields[:8]))}"
                       + (" ..." if len(fields) > 8 else "")}


TEMPLATE_WORDS = {"slide": "16x9-slide", "16x9": "16x9-slide", "letter": "letter-landscape", "tabloid": "tabloid-landscape", "a4": "a4-landscape",
                  "a3": "a3-landscape", "square": "square-social", "portrait": "letter-portrait", "landscape": "letter-landscape"}


def known_template(name: str | None) -> str | None:
    """5.25.16 (run 23, item 69): `--template slide` was kept as written and the draft stopped on a sheet that does not exist; the plain word
    takes its template, and a name that is none is refused here with the list."""
    if not name:
        return name
    have = sorted(p.stem for p in (gc.plugin_root() / "templates").glob("*.yaml"))
    n = TEMPLATE_WORDS.get(str(name).strip().lower(), str(name).strip())
    if have and n not in have and not Path(n).suffix:
        raise JobError(f"no template '{name}'; the templates are {', '.join(have)}")
    return n


def cmd_brief(a) -> int:
    import themes
    if getattr(a, "update", False):
        return brief_update(a)
    if not a.message or len(a.message.split()) < 4:
        raise JobError('a brief needs --message "<one full sentence: what should the reader take from this map?>"')
    if getattr(a, "map_type", None):
        import map_types                                   # 5.23.0 (map-types spec section 5): the map type is planned from its library entry
        if not map_types.known(a.map_type):
            raise JobError(f"--map-type is one of: {', '.join(map_types.TYPES)}")
        a.intent = a.intent or map_types.intent_of(a.map_type)
    idoc = policy.intent_doc(a.intent)
    if not idoc:
        raise JobError(f"--intent is one of: {', '.join(d.get('intent') for d in policy.intents())} (gmap.py intents)")
    regions_ = [r for r in (a.region if isinstance(a.region, list) else [a.region] if a.region else []) if str(r).strip()]
    a.region = regions_[0] if regions_ else None
    from_file = None
    if not (a.region or a.bbox or a.file) and (a.place or "").strip():
        # 5.25.7 (run 16, 48-26): --place alone was accepted and then refused as "a brief needs the place"; a place named on its own is the
        # region to frame (the gazetteer resolves it, and says so when it cannot)
        a.region = a.place.strip()
        regions_ = [a.region]
    if not (a.region or a.bbox) and a.file:
        from_file = file_extent(a.file)                  # 5.25.0 (adoption C2): the person's own file is read first and frames the map
        a.bbox, a.place = from_file["bbox_text"], a.place or from_file["name"]
    if not (a.region or a.bbox):
        raise JobError('a brief needs the place: --region "<name or admin codes>", --bbox W,S,E,N, or --file with the data to map')
    a.template = known_template(a.template)
    brief: dict = {"message": a.message.strip(), "intent": a.intent, "outcome": a.outcome or idoc.get("outcome"), "audience": a.audience, "template": a.template}
    if getattr(a, "kind", None):
        brief["kind"] = a.kind                            # 5.20.0 (run day 2, platform item 2): a page, a sheet or a series is built on the road too
    if getattr(a, "map_type", None):
        brief["map_type"] = map_types.entry_id(a.map_type)
    if a.bbox:
        try:
            brief["bbox"] = [float(v) for v in a.bbox.replace(";", ",").split(",")]
            assert len(brief["bbox"]) == 4
        except (ValueError, AssertionError):
            raise JobError("--bbox is W,S,E,N in degrees") from None
        if a.place:
            brief["place_name"] = a.place
    if len(regions_) > 1:
        # 5.24.3 (run day 12, i035.46): a comparison of places (France, Germany, Australia) is one panel a place on a sheet; one --region could
        # name only one of them. The first frames the job's MapSpec; compose writes a SheetSpec with a panel for each
        if len(regions_) > 6:
            raise JobError("a sheet holds at most six panels: give at most six --region")
        brief["regions"] = list(regions_)
    if a.region:
        import recipe
        if a.place and a.place.strip() != a.region:
            brief["place_name"] = a.place.strip()           # 5.25.7 (run 16, 48-26): the person's name for the place is kept beside the region
        brief["region"] = recipe.region_block(a.region)
        try:
            brief["region_resolved"] = resolve_region(brief["region"], a.region)
        except JobError as ex:
            # 5.24.3 (run day 12, i034.3): "Santorini, Greece" with --bbox was refused (MAP-REG-001: an island the gazetteer lacks) though the
            # box already framed the map; with a box the region name is only the place's name, so it becomes --place and the box frames it
            if not brief.get("bbox"):
                raise
            brief.pop("region", None)
            brief.setdefault("place_name", a.region)
            brief["region_note"] = (f"'{a.region}' is not a region the build can draw ({str(ex).split(':', 1)[-1].strip()[:160]}); "
                                    "the map is framed by --bbox and the name is its place name")
    # 5.5.0: --title is text the model wrote (checked by map-text); --title-supplied is the person's own words (left as given)
    supplied = []
    for k in ("title", "subtitle", "tagline"):
        mine, theirs = getattr(a, k), getattr(a, f"{k}_supplied", None)
        if theirs:
            brief[k] = theirs
            supplied.append(k)
        elif mine:
            brief[k] = mine
    brief["supplied"] = supplied
    if a.style_pack:
        a.style_pack = spec_gate.settle("style.pack", a.style_pack)
        wrong_ = spec_gate.refusal("style.pack", a.style_pack)      # 5.27.0 (IN-2): a pack that is none was found at the draft
        if wrong_:
            raise JobError(f"--style-pack: {wrong_}")
        brief["style_pack"] = a.style_pack
    if a.need:
        brief["needs_named"] = list(a.need)                 # 5.19.1: the first named need is the subject; compose draws it as a layer
    asks = [parse_ask(x) for x in a.ask or []]
    # 5.27.0 (IN-2): what a MapSpec cannot hold is refused here, in the words `set` and the draft use; it was kept as words that set nothing,
    # or found only when compose or the draft read it
    for x in asks:
        if x["set"] != "note" and not x["set"].startswith(("source.", "walk_")):
            x["value"] = spec_gate.settle(x["set"], x["value"])
            refused = spec_gate.refusal(x["set"], x["value"])
            if refused:
                raise JobError(f"--ask \"{x['set']}=...\": {refused}. An ask that sets nothing the MapSpec has is note=<a word> | the person's words")
    for x in asks:
        # 5.21.5 (run day 6 TODO, item 16): `--ask template=a4-portrait` left the brief "on letter-landscape"; the sheet, audience and
        # outcome an ask sets are the brief's own
        if x.get("set") in ("template", "audience", "outcome") and x.get("value") not in (None, ""):
            brief[x["set"]] = str(x["value"])
            setattr(a, x["set"], str(x["value"]))
    # 5.20.0 (run day 2, item 6): a style pack named in the brief is the person's ask, as `--ask style.pack=...` would be; it was "not asked
    # for; drawn as default" until asks: was written by hand
    if a.style_pack and not any(x["set"] == "style.pack" for x in asks):
        asks.append({"set": "style.pack", "value": a.style_pack, "words": f"the {a.style_pack} style pack, named in the brief (--style-pack)"})
    # 5.20.0 (run day 1, items 1-3): the sheet, the audience and the outcome the person named are choices of theirs; the road counted "asked 0"
    chosen = {k: v for k, v, dflt in (("template", a.template, BRIEF_DEFAULTS["template"]), ("audience", a.audience, BRIEF_DEFAULTS["audience"]),
                                       ("outcome", a.outcome, idoc.get("outcome"))) if v and v != dflt}
    if chosen:
        brief["chosen"] = chosen
    tdoc = themes.load()
    needs, unknown = [], []
    # 5.22.0 (run day 6, item 18; run days 4 and 5; run day 7, item 19): an intent's conditional needs are taken when the brief's words name them
    import intent_needs
    usual, cond = intent_needs.needs_for(idoc, a.message, a.title, getattr(a, "title_supplied", None), *(a.need or []))
    for n in list(a.need or []) + [t for t in usual if not a.no_usual]:
        name = n if n in (tdoc.get("themes") or {}) else (themes.find(n, tdoc)[:1] or [(None, 0)])[0][0]
        if not name:
            unknown.append(n)                             # 5.1.0: no library theme: the need stands in the person's words, and the catalogs are asked for it
            if slug(n, 32) not in [x["theme"] for x in needs]:
                needs.append({"theme": slug(n, 32), "asked_as": n, "status": "open", "free": True})
        elif name not in [x["theme"] for x in needs]:
            needs.append({"theme": name, "asked_as": n, "status": "open"})
        elif n in (a.need or []) and slug(n, 32) != name and not any(x.get("asked_as") == n for x in needs) \
                and any(x["theme"] == name and x.get("asked_as") in (a.need or []) for x in needs):
            # 5.24.4 (run 11, item 32.6): --need streams --need watersheds: two of the person's words for one theme are two needs
            # 5.25.6 (run 14, item 40): ... when the second word names another kind of the theme (its prefer group); "light rail lines" and
            # "rail lines" are one need, said once
            first = next(x for x in needs if x["theme"] == name)
            if themes.prefer_for(name, n, doc=tdoc) == themes.prefer_for(name, first.get("asked_as"), doc=tdoc):
                first.setdefault("also_asked_as", []).append(n)
                continue
            key = f"{name}-{slug(n, 24)}"
            if key not in [x["theme"] for x in needs]:
                needs.append({"theme": key, "of": name, "asked_as": n, "status": "open"})
    jid = job_id_for(a.id, brief)
    if (job_dir(jid) / "job.json").is_file() and not a.replace:
        raise JobError(f"a job '{jid}' is already here: gmap.py status shows it; --update changes its words and keeps its choices, "
                       "--replace starts it again, --id names another")
    kept = kept_on_replace(jid) if a.replace else {}
    w = where(a.computer)
    job = {"id": jid, "id_given": bool(a.id), "created": now(), "plugin_version": _version(), "step": "brief", "where": w, "brief": brief, "asks": asks, "needs": needs,
           "unknown_needs": unknown, "files": [{"path": f} for f in a.file or []], "data": [], "drafts": [], "builds": [], "enrich": [], "log": []}
    job["geography"] = geography_of(brief)
    if kept.get("data"):                                  # 5.20.0: --replace keeps the files and registered steps already made
        job["data"] = kept["data"]
        job["replaced"] = kept["replaced"]
    if a.keys is not None:
        job["keys_ready"] = sorted({k.strip().lower() for k in a.keys.split(",") if k.strip()})
    if from_file:
        job["place_from_file"] = from_file
    # 5.25.0 (adoption A2, D1): a fresh workspace starts its map packages now, in the background, and the map gets a ready-by time
    import first_map
    import road_clock
    pk = first_map.start_packages()
    if kept.get("timing"):
        job["timing"] = kept["timing"]                    # --replace keeps the clock the person was given
    else:
        road_clock.start(job, kind=str(brief.get("kind") or "map"), needs=max(1, len(needs)), packages=bool(pk))
    log(job, "brief", "the brief was written")
    _use(job)
    save(job)
    # 5.24.2 (run 11, item 33.3): a web brief with intent comparison read "Two to six maps on one sheet ... A SheetSpec" on letter-landscape;
    # a page compares by a swipe or side by side, and it has no paper size
    web_ = str(getattr(a, "kind", None) or "") == "web"
    says_ = ("Maps to be read against each other on one web page: a swipe between two, or side by side" if web_ and idoc.get("intent") == "comparison"
             else idoc.get("says"))
    L = [f"Job {jid}: {says_}", f"  message: {brief['message']}",
         f"  for: {brief['outcome']} ({brief['audience']} audience) " + ("as a web page" if web_ else f"on {brief['template']}")]
    rr = brief.get("region_resolved")
    if rr:
        # 5.25.17 (run 24, item 70): a brief with its own --bbox read "the town of Charleston, grown by 10 km", the frame it does not use
        box_ = brief.get("bbox")
        L.append(f"  region: {rr['name']} " + (f"(framed by your box, {', '.join(f'{v:g}' for v in box_)})" if box_ else f"({rr['definition']})"))
    elif a.region and not brief.get("region_note"):
        # 5.24.5 (run 13, items 37 and 39): said with geopandas installed, beside the region note that gave the real reason (the gazetteer
        # could not name the place); the packages are named only when they are missing
        import importlib.util as _iu
        why_ = "the map packages are not installed: map-doctor" if _iu.find_spec("geopandas") is None else "the gazetteer could not be read here"
        L.append(f"  region: not looked up here ({why_}); the build resolves it")
    if idoc.get("sets"):
        L.append("  the intent sets: " + ", ".join(f"{k}={policy._show(v)}" for k, v in idoc["sets"].items()))
    if idoc.get("note") and not (web_ and "SheetSpec" in str(idoc["note"])):
        L.append(f"  note: {idoc['note']}")
    L += [f"  asked: {x['set']}={policy._show(x['value'])}  (\"{x['words']}\")" for x in asks] or ([] if chosen else ["  asked: nothing that departs from a default"])
    if chosen:
        L.append("  chosen in the brief: " + ", ".join(f"{k}={v}" for k, v in chosen.items()))
    if brief.get("region_note"):
        L.append("  region: " + brief["region_note"])
    if kept.get("data"):
        L.append(f"  kept from the job it replaces: {len(kept['data'])} data item(s) ("
                 + ", ".join(sorted({d['door'] for d in kept['data']})) + "); a need's source is chosen again on the sheet")
    L.append("  needs: " + (", ".join(x["theme"] for x in needs) or "none named (the person's own data, or name one with --need)"))
    left = [c["theme"] for c in cond if not c["taken"] and c["theme"] not in [x["theme"] for x in needs]]
    if left and not a.no_usual:
        L.append(f"  not needs here: {', '.join(left)} (the brief names nothing they are for; gmap.py need add <theme> takes one)")
    if unknown:
        L.append("  not a theme of the library: " + ", ".join(unknown) + " (gmap.py sources asks the open data catalogs for them)")
    if from_file:
        L.append(f"  place: the extent of {from_file['name']} ({from_file['summary']}); --region names a gazetteer region instead, with its locator")
    L += where_lines(w, a.file or [])
    L += first_map.package_lines(pk) + first_map.settings_line(w)
    L += road_clock.brief_lines(job["timing"])
    if job.get("keys_ready") is not None:
        L.append("  keys ready: " + (", ".join(job["keys_ready"]) or "none"))
    elif w["computer"] == "linked":
        L.append("  keys: not said. Call the credentials_status tool once and pass the ready ones (--keys a,b), so the sheet says which keyed sources can be used now")
    L += first_map.hello_lines(w)
    out(L + next_lines("sources"))
    return gc.EXIT_OK


# ---------------------------------------------------------------------------------------------------------------- sources
def window_of(job: dict):
    b = job["brief"].get("bbox")
    if b:
        return b
    rr = job["brief"].get("region_resolved") or {}
    if rr.get("bounds"):                                  # 5.20.0: the brief resolved it once
        return list(rr["bounds"])
    try:
        import region as region_mod
        return list(region_mod.resolve(job["brief"]["region"]).bounds)
    except Exception:  # noqa: BLE001
        return None


def rank_candidates(job: dict, cands: list[dict], need: dict | None = None) -> list[dict]:
    """5.20.0 (audit A6): the sheet's candidates best first (themes.rank by place, scale, reach and audience), after leaving out an elevation
    model whose coverage does not reach the window (ArcticDEM, 60 N and north, was offered for the Alps)."""
    import themes
    bb = window_of(job)
    if bb:
        try:
            import terrain_fetch as tf
            keep = []
            for c in cands:
                sid = tf.source_for_entry(c["id"])
                if sid and tf.coverage_share(sid, tuple(bb)) <= 0:
                    continue
                keep.append(c)
            cands = keep
        except Exception:  # noqa: BLE001 - the list as it was
            pass
    km = None
    if bb:
        try:
            from pyproj import Geod
            gd = Geod(ellps="WGS84")
            km = max(gd.inv(bb[0], (bb[1] + bb[3]) / 2, bb[2], (bb[1] + bb[3]) / 2)[2], gd.inv(bb[0], bb[1], bb[0], bb[3])[2]) / 1000
        except Exception:  # noqa: BLE001
            km = None
    ents = {}
    try:
        import ref_library as rl
        ids = {c["id"] for c in cands}
        ents = {e["id"]: e for e in rl.all_entries("all") if e.get("id") in ids}
    except Exception:  # noqa: BLE001
        pass
    linked = (job.get("where") or {}).get("computer") == "linked" or not (job.get("where") or {}).get("cloud")
    # 5.22.0 (run day 4, items 10 and 11): the need's own words pick the kind (towns, summits, rivers), and a source that covers only some of
    # the window's countries goes down the sheet
    pref = themes.prefer_for(need.get("of") or need["theme"], need.get("asked_as"), job["brief"].get("message")) if need else []
    apart = themes.apart_for(need.get("of") or need["theme"], need.get("asked_as"), job["brief"].get("message")) if need and pref else []
    return themes.rank(cands, ents, job.get("geography"), themes.tier_of_span(km), job.get("keys_ready"), linked, prefer=pref,
                       countries=job_countries(job) if bb else None, apart=apart)


def job_countries(job: dict) -> list[str]:
    """5.20.0: the countries the map's window touches (the brief's region, else its box), worked out once. A window across a border lists
    every boundary source, not one country's own (the Mont Blanc massif is French and Italian)."""
    if "countries" not in job:
        rr = job["brief"].get("region_resolved") or {}
        cs = rr.get("countries")
        if cs is None and job["brief"].get("bbox"):
            try:
                import region as region_mod
                cs = region_mod.resolve({"bbox": job["brief"]["bbox"]}).countries
            except Exception:  # noqa: BLE001
                cs = None
        job["countries"] = list(cs or [])
    return job["countries"]


def coverage_in_window(entry_id: str, bbox) -> float | None:
    """5.20.0 (run day 2, item 4): what share of the window an elevation model covers (0 to 1), from its coverage shape; None for an entry
    that is not one. `sources --count` counted nothing for elevation: a grid has no features to count, but it has a footprint."""
    if not bbox:
        return None
    try:
        import terrain_fetch as tf
        sid = tf.source_for_entry(entry_id)
        return round(float(tf.coverage_share(sid, tuple(bbox))), 3) if sid else None
    except Exception:  # noqa: BLE001
        return None


def count_in_window(entry_id: str, bbox) -> int | None:
    """One count request for a service entry with a shipped profile (the plugin's own door); None when it cannot be asked from here."""
    if os.environ.get("GMAP_OFFLINE") == "1" or not bbox:
        return None
    try:
        import ref_library as rl
        import service_tools as st
        e = next((x for x in rl.all_entries("all") if x.get("id") == entry_id), None)
        dl = (e or {}).get("delivery") or {}
        if dl.get("mode") != "service" or not dl.get("profile") or not dl.get("layer"):
            return None
        r = st.hits(profile=str(dl["profile"]), layer=str(dl["layer"]), protocol=str(dl.get("protocol") or "arcgis"), bbox=",".join(str(v) for v in bbox))
        return int(r["count"]) if r.get("ok") and r.get("count") is not None else None
    except Exception:  # noqa: BLE001 - a count is a help, never a reason to stop
        return None


def cmd_sources(a) -> int:
    import themes
    job = load(a.job)
    tdoc = themes.load()
    geo = job.get("geography")
    why_none = ""
    if not geo:                                           # 5.11.0: the brief may have run before the map packages were here
        geo, why_none = geography_again(job["brief"])
        if geo:
            job["geography"] = geo
            log(job, "sources", f"geography worked out again: {geo}")
            save(job)
    aud = job["brief"].get("audience")
    bbox = window_of(job) if a.count else None
    L = [f"Sources for job {job['id']}" + (f" (library geography {geo})" if geo else
         f" (no geography found for the place{': ' + why_none if why_none else ''}: every source of each theme is listed)")]
    for n in job["needs"]:
        if n.get("free"):                                 # 5.1.0: a need the library has no theme for: the catalogs are its sheet
            n["candidates"], n["compare"] = [], False
            L += ["", f"Need: {n['asked_as']}  (not a theme of the library)" + (f"  taken: {n['chosen']}" if n.get("chosen") else "")]
            L += catalog_lines(job, n, {})
            continue
        s = themes.show(n.get("of") or n["theme"], geo, aud, tdoc, all_places=getattr(a, "all", False) or len(job_countries(job)) > 1,
                        asked=n.get("asked_as"))
        s["candidates"] = rank_candidates(job, s["candidates"], n)  # 5.20.0 (audit A6): best first, the first one the default
        if a.count:                                       # 5.20.0 (run day 2, item 4): every candidate, counted or said why not
            for c in s["candidates"]:
                c["coverage_in_window"] = coverage_in_window(c["id"], bbox)
                c["count_in_window"] = None if c["coverage_in_window"] is not None else count_in_window(c["id"], bbox)
        n["candidates"] = s["candidates"]
        n["compare"] = s["compare"]
        L += ["", f"Need: {n['theme']}  ({s['says']})" + (f"  taken: {n['chosen']}" if n.get("chosen") else "")]
        if s.get("note"):
            L.append(f"  note: {s['note']}")
        if s["compare"]:
            L.append("  compare before choosing: count each in the map's window" + ("" if a.count else " (gmap.py sources --count asks the service entries)"))
        for i, c in enumerate(s["candidates"], 1):
            needs_pc = bool(c.get("needs_computer"))
            flag = ("" if c["audience_ok"] else f"  NOT FOR THIS AUDIENCE: {c['audience_note']}") + \
                   ("  NEEDS THE COMPUTER" if needs_pc and job["where"]["cloud"] and job["where"]["computer"] != "linked" else "")
            cnt = f"  count here: {c['count_in_window']:,}" if c.get("count_in_window") is not None else \
                f"  covers {round(100 * c['coverage_in_window'])}% of the window" if c.get("coverage_in_window") is not None else ""
            keyed = ""
            if c["key"]:
                ready = job.get("keys_ready")
                # 5.23.2 (run day 9, item 25): a key that is registered but rejected (fcc-bdc) was called "not registered"
                keyed = f", key {c['key']}" + ("" if ready is None else " (ready)" if str(c["key"]).lower() in ready else " (not ready: map-credentials status says whether it is missing or rejected; add " + str(c["key"]) + " or rotate it)")
            dflt = "  DEFAULT" if i == 1 and c.get("score", 0) > 0 and c["audience_ok"] else ""
            L.append(f"  {i}. {c['id']}  [{c['license']}, {c['delivery']}{keyed}]  from: {c['fetch_from']}{cnt}{flag}{dflt}")
            L.append(f"     {c['title']}" + (f"  ({c['why']})" if c.get("why") else ""))
        if not s["candidates"]:
            L.append("  the library has no source for this here: geo-find-data looks in the catalogues; or ask the person for a file")
        nc = [c for c in s["candidates"] if a.count and c.get("count_in_window") is None and c.get("coverage_in_window") is None]
        if nc:                                            # 5.20.0: said once, not left blank
            svc = sum(1 for c in nc if c["delivery"] == "service")
            L.append(f"  not counted: {len(nc)} of {len(s['candidates'])}" + (f" ({svc} service(s) answer a count request only with the network: GMAP_OFFLINE is set)"
                     if svc and os.environ.get("GMAP_OFFLINE") == "1" else "") + "; a file or a bundled source is counted when it is read")
        if s.get("gap"):
            L.append(f"  not in the library yet: {s['gap']}")
        if s.get("folded"):                               # 5.20.0 (run day 2, item 5): world sources of a place that has its own
            L.append(f"  not listed: {len(s['folded'])} worldwide source(s) ({', '.join(x.rsplit('.', 2)[-2] + '.' + x.rsplit('.', 1)[-1] for x in s['folded'][:4])}"
                     + (" ..." if len(s["folded"]) > 4 else "") + f"); {geo} has its own. gmap.py sources --all lists them")
        if a.search:
            L += catalog_lines(job, n, s)
    idoc = policy.intent_doc(job["brief"]["intent"])
    have = {n["theme"] for n in job["needs"]}
    answered_ = {e["theme"] for e in job.get("enrich") or [] if e.get("answer")}
    # 5.25.10 (run day 18, issue 53-11): the five offers are the intent's first five the job does not need; answered ones are left out after
    # the cut, not before it, so declining them no longer brought the next offers (places-names) up and blocked compose again
    more = [t for t in [t for t in idoc.get("enrich") or [] if t not in have][:5] if t not in answered_]
    if more:
        L += ["", "Also available here (accept or decline each; declining is fine, silence is not)"]
        for t in more:
            s = themes.show(t, geo, aud, tdoc)
            if not any(e["theme"] == t for e in job["enrich"]):
                job["enrich"].append({"theme": t, "answer": None, "sources": len(s["candidates"])})
                blanket = job.get("offers_answer") or {}
                if blanket.get("answer") == "declined":
                    # 5.25.10 (run day 18, issue 53-11): `need decline offers` answers the offers that come up later too, with its reason
                    job["enrich"][-1].update(answer="declined", why=blanket.get("why"))
                    L.append(f"  {t}: {s['says']}: declined with the earlier offers ({blanket.get('why')})")
                    continue
            L.append(f"  {t}: {s['says']} ({len(s['candidates'])} source(s) here)   gmap.py need add {t}  |  gmap.py need decline {t} --why \"...\"")
        if len(more) > 1:
            L.append(f"  (several at once: gmap.py need add {' '.join(more[:2])}  |  gmap.py need decline offers --why \"...\" answers every line here)")
    if job.get("files"):
        L += ["", "The person's files: " + ", ".join(f["path"] for f in job["files"]) + "  (gmap.py data file NAME --path F --source ... --license ...)"]
    log(job, "sources", "the source sheet was made", counted=bool(a.count))
    if getattr(a, "take_defaults", False):                # 5.20.0 (audit A6): every open need takes the sheet's default, said with why
        took = []
        for n in job["needs"]:
            c0 = (n.get("candidates") or [None])[0]
            if n.get("status") in ("chosen", "declined", "served") or not c0 or c0.get("score", 0) <= 0 or not c0.get("audience_ok", True):
                continue
            why = f"the sheet's default: {c0.get('why') or 'first by place and scale'}"
            n.update(chosen=c0["id"], why=why, status="chosen", not_taken=[x["id"] for x in n["candidates"][1:]], needs_computer=bool(c0.get("needs_computer")),
                     by_default=True)
            log(job, "sources", f"{n['theme']}: took {c0['id']} (default)", why=why, seen=len(n["candidates"]))
            took.append(f"  {n['theme']}: {c0['id']} taken ({why})")
        L += ["", "Defaults taken:"] + (took or ["  none: every need is chosen, declined, or has no default here"])
    save(job)
    out(L + ["", 'Take one for each need: gmap.py choose <need> <entry id> --why "<one phrase>"'] + next_lines("data"))
    return gc.EXIT_OK


# 5.24.0 (spec one-contract W7; audit R-05, R-08): the open classes are licences.py's; the gate below reads the find's own licence text
import licences  # noqa: E402

OPEN_CLASSES = licences.OPEN_CLASSES
TAKE_FORMATS = ("GeoJSON", "GeoPackage", "Shapefile", "Shapefile (zip)", "KML", "FlatGeobuf")
TAKE_MAX_BYTES = 150_000_000


def _use_of(r: dict) -> str:
    """How a catalog find could come into the map, in a phrase (the assessment a person reads before saying yes)."""
    if r.get("marking") in ("subscriber", "premium") or r.get("requester_pays"):
        return "not fetched: " + (r.get("note") or "marked by its catalog")
    svc = str(r.get("service_url") or "")
    if re.search(r"/(FeatureServer|MapServer)(/\d+)?/?$", svc):
        return "a service layer, read for the map's window"
    if any(d.get("format") in TAKE_FORMATS for d in r.get("downloads") or []):
        return "a file, downloaded once"
    if r.get("reader"):
        return "a cloud bucket: " + r["reader"]
    if svc:
        return "a service: explore it first (geo-service-query)"
    return "its page has to be read first (no map format named by the catalog)"


def catalog_lines(job: dict, n: dict, sheet: dict) -> list[str]:
    """5.1.0: what the open data catalogs hold for this need, beside the library's sheet: the person's own portals, the state's, the
    country's and the world's (catalog_search auto). Candidates to assess, never tested sources: each line says who publishes it, its
    terms as the catalog states them and how it would come in. Nothing is fetched here."""
    import catalog_search as cs
    words = str(n.get("asked_as") or n["theme"]).replace("-", " ")
    b = job["brief"]
    try:
        place_text = str((b.get("region") or {}).get("place") or "") if isinstance(b.get("region"), dict) else str(b.get("place_name") or "")
        res = cs.search(words, "auto", window_of(job), 5, geography=job.get("geography"), region=place_text or None,
                        place=place_text.split(",")[0].strip() or None)
    except ModuleNotFoundError as ex:                 # 5.11.0 (J20): the missing package named, and the one fix
        return [f"  the catalogs were not searched: the package {ex.name or str(ex)} is not installed here. Run map-doctor "
                f"(doctor.py --fix --quick) once, then sources --search again"]
    except Exception as ex:  # noqa: BLE001 - the library's sheet stands on its own
        return [f"  the catalogs were not searched ({type(ex).__name__}: {str(ex)[:120]})"]
    if res.get("not_asked"):
        # 5.24.0 (spec one-contract W7; audit R-15): a plain `gmap.py sources` asked nine public catalogs with GMAP_OFFLINE=1 set; the
        # search asks none offline (catalog_search.search) and the sheet says so
        n["found"] = []
        return [f"  the open data catalogs were not asked for \"{words}\" ({len(res['not_asked'])} not asked: {', '.join(res['not_asked'][:9])}): "
                "GMAP_OFFLINE is set (run gmap.py sources --search with the network allowed, or bring a file: gmap.py data file)"]
    rows = [r for r in res.get("results") or [] if r.get("source") != "library"]
    for k, v in list((res.get("per_source") or {}).items()):     # 5.11.0 (J20): one catalog that failed for a missing package says which
        err = str(v.get("error") or "")
        m = re.search(r"No module named '([^']+)'", err)
        if m:
            v["error"] = f"{m.group(1)} not installed: run map-doctor"
    asked = [k for k in res.get("sources") or [] if k != "library"]
    failed = [f"{k} ({v.get('error', '')[:60]})" for k, v in (res.get("per_source") or {}).items() if v.get("error")]
    found = []
    L = [f"  in the open data catalogs for \"{words}\" ({len(asked)} asked: {', '.join(asked)}): {len(rows)} candidate(s); each is a find to assess, not a tested source"]
    for i, r in enumerate(rows[:12], 1):
        lic_class, _why = cs.license_class_of(r.get("license"))
        host = urllib.parse.urlsplit(str(r.get("service_url") or next((d.get("url") for d in r.get("downloads") or []), "") or r.get("access_url") or "")).hostname
        rec = {"n": f"c{i}", "source": r.get("source"), "catalog": r.get("catalog") or r.get("source"), "id": r.get("id"), "title": r.get("title"), "publisher": r.get("publisher"),
               "license": r.get("license"), "license_class": lic_class if r.get("license") else None, "formats": r.get("formats"), "service_url": r.get("service_url"),
               "downloads": r.get("downloads") or [], "access_url": r.get("access_url"), "updated": r.get("updated"), "marking": r.get("marking"), "host": host, "use": _use_of(r),
               "scope": r.get("scope")}
        found.append(rec)
        terms = (f"{rec['license_class']}: " + str(r["license"])[:70]) if r.get("license") else "terms not stated"
        L.append(f"    {rec['n']}. [{rec['source']}] {r.get('title')}  ({r.get('publisher') or 'publisher not stated'}; {', '.join((r.get('formats') or [])[:3]) or 'format not stated'}; "
                 f"updated {r.get('updated') or '?'})")
        L.append(f"        terms: {terms}   use: {rec['use']}" + (f"   host: {host}" if host else ""))
    if failed:
        L.append("    not searched: " + "; ".join(failed))
    if rows:
        L.append(f"    take one: gmap.py take {n['theme']} c<N> --confirm-host <its host, typed back by the person> [--layer N] [--asked \"<their words>\" when its terms are not open]")
    n["found"] = found
    return L


def cmd_take(a) -> int:
    """5.1.0: a catalog find through the plugin's door: a service layer read for the map's window, or a file downloaded once, with a record
    (who publishes it, its terms as stated, where it came from, the bytes' hash). The host is typed back by the person; a find whose terms are
    not open, or not stated, comes in only on the person's word."""
    job = load(a.job)
    n = _need(job, a.need)
    r = next((x for x in n.get("found") or [] if x["n"] == a.pick), None)
    if r is None:
        raise JobError(f"no candidate {a.pick} for {n['theme']}: gmap.py sources --search lists them (c1, c2 ...)")
    if r.get("marking") in ("subscriber", "premium"):
        raise JobError(f"{a.pick} is {r['marking']} content of its catalog: shown, never fetched", EXIT_PERSON)
    aud = job["brief"].get("audience")
    # 5.24.0 (audit R-08): CC BY-NC, BY-NC-SA and BY-ND were classed open (the catalog door tested "by" and "sa" first), so they came in
    # without the person's word; the terms are read by the one classifier, from the text the catalog states
    open_terms = bool(r.get("license")) and licences.is_open(r.get("license")) and r.get("license_class") in OPEN_CLASSES
    if not open_terms and not a.asked:
        raise JobError(f"the terms of {a.pick} are " + (f"'{str(r['license'])[:100]}' ({r['license_class']})" if r.get("license") else "not stated by its catalog")
                       + f", and this map is for an {aud} audience. Show the person the dataset's page ({r.get('access_url')}) and take it only on their word: "
                       f"--asked \"<their words>\"", EXIT_PERSON)
    svc = str(r.get("service_url") or "")
    m = re.search(r"^(.*?/(?:FeatureServer|MapServer))(?:/(\d+))?/?$", svc)
    dl = next((d for d in r.get("downloads") or [] if d.get("format") in TAKE_FORMATS and d.get("url")), None)
    target = svc if m else (dl or {}).get("url")
    if not target:
        raise JobError(f"{a.pick} names no layer or file a map can read ({r['use']}). Open its page, or add its address as a source of your own (source_add).", EXIT_PERSON)
    host = (urllib.parse.urlsplit(target).hostname or "").lower()
    if (a.confirm_host or "").strip().lower() != host:
        raise JobError(f"ask the person to type the host back before it is asked anything: --confirm-host {host}", EXIT_PERSON)
    bbox = window_of(job)
    name = slug(n["theme"], 32)
    dest = job_dir(job["id"]) / "data"
    dest.mkdir(parents=True, exist_ok=True)
    if m:
        import service_tools as st
        with gc.outputs_in(dest):
            lyr = str(a.layer if a.layer is not None else (m.group(2) or "0"))
            res = st.fetch_features(url=f"{m.group(1)}/{lyr}", bbox=",".join(f"{v:g}" for v in bbox) if bbox else "", confirm_host=host)      # the address names the layer
        path = Path(str(res.get("result") or ""))
        if not res.get("ok") or not path.is_file():
            msg = "; ".join(f.get("message", "") for f in res.get("findings") or [])[:300] or str(res.get("error") or res.get("ask") or "no file was written")[:300]
            raise JobError(f"the layer was not read: {msg}", gc.EXIT_SERVICE)
        door, count = "service capture", res.get("features")
        if r.get("license") and res.get("record"):
            # 5.21.5 (run day 6 TODO, item 17): the catalog showed NOAA's terms and the capture then said "the service declares no license";
            # the terms the catalog states are written into the capture record, with where they were read
            try:
                rp_ = Path(str(res["record"]))
                cap_ = json.loads(rp_.read_text(encoding="utf-8"))
                lic_ = cap_.setdefault("license", {}) if isinstance(cap_.get("license", {}), dict) else {}
                if not any(lic_.get(k) for k in ("abstract", "fees", "access_constraints", "copyright")):
                    lic_["access_constraints"] = str(r["license"])[:400]
                    lic_["from_catalog"] = {"catalog": r.get("catalog"), "page": r.get("access_url"), "class": r.get("license_class")}
                    if str(lic_.get("profile_default") or "").lower() in ("", "unknown"):
                        lic_["profile_default"] = str(r.get("license_class") or "stated in the catalog")
                    cap_["license"] = lic_
                    rp_.write_text(json.dumps(cap_, indent=2, default=str), encoding="utf-8")
            except (OSError, ValueError):
                pass
    elif r.get("source") == "socrata" and "/" in str(r.get("id") or ""):
        door, count, path = _take_socrata(r, dest, name)
    else:
        import catalog_search as cs
        ext = {"GeoJSON": ".geojson", "GeoPackage": ".gpkg", "KML": ".kml", "FlatGeobuf": ".fgb"}.get(dl["format"], ".zip")
        path = dest / f"{name}{ext}"
        try:
            resp = cs.oh.SafeHTTP(limits={"timeout_s": 120, "max_bytes": TAKE_MAX_BYTES}).get(target, None, expect="any", max_bytes=TAKE_MAX_BYTES)
        except cs.oh.ServiceError as ex:
            raise JobError(f"the file was not downloaded: {str(ex)[:300]}", gc.EXIT_SERVICE) from None
        path.write_bytes(resp.content)
        door, count = "catalog download", None
    kind = _kind_of_file(path)
    if kind is None:
        raise JobError(f"{path.name} was fetched and is not a layer the plugin reads (run geo-inspect on it): {path}", gc.EXIT_SERVICE)
    terms = str(r["license"])[:200] if r.get("license") else "Terms not stated by the publisher"
    item = {"name": name, "need": n["theme"], "door": door, "path": str(path.resolve()), "sha256": sha256(path), "bytes": path.stat().st_size, "kind": kind,
            "catalog": {"source": r["source"], "id": r.get("id"), "page": r.get("access_url"), "address": target, "host": host, "updated": r.get("updated")},
            "provenance": {"source": f"{r.get('publisher') or r.get('catalog')}: {r.get('title')}"[:200], "license": terms, "retrieved_at": dt.date.today().isoformat()}, "at": now()}
    # 5.24.0 (audit R-11, R-12): the catalog page, the capture and why this find was taken stayed in job.json; they go with the layer, so the
    # provenance sidecar and the methods note say where it came from
    pv_ = item["provenance"]
    if r.get("access_url"):
        pv_["catalog_page"] = str(r["access_url"])
        pv_["url"] = str(r["access_url"])
    if door == "service capture":
        try:
            pv_["capture_id"] = str(json.loads(Path(str(res.get("record"))).read_text(encoding="utf-8"))["id"])
        except (OSError, ValueError, KeyError, TypeError):
            pass
    pv_["chosen_because"] = (a.why or f"found in {r['catalog']}").strip()
    seen_ = [c["id"] for c in n.get("candidates") or []] + [str(x.get("id") or x["n"]) for x in n.get("found") or [] if x["n"] != a.pick]
    if seen_:
        pv_["also_considered"] = seen_[:40]
    if a.asked:
        pv_["asked"] = a.asked.strip()                    # the person's word for terms that are not open (audit R-07): kept with the layer
        item["asked"] = a.asked.strip()
        job["asks"] = [x for x in job.get("asks") or [] if x.get("set") != f"source.{name}"] + [{"set": f"source.{name}", "value": r.get("id"), "words": a.asked.strip()}]
    job["data"] = [d for d in job["data"] if d["name"] != name] + [item]
    n.update(chosen=f"catalog:{r['source']}/{r.get('id')}", why=(a.why or f"found in {r['catalog']}").strip(), status="chosen",
             not_taken=[c["id"] for c in n.get("candidates") or []] + [x["n"] for x in n.get("found") or [] if x["n"] != a.pick], needs_computer=False)
    log(job, "data", f"{door}: {name} from {r['source']}", host=host)
    save(job)
    out([f"in hand: {name} ({door} from {r['catalog']}), {kind}" + (f", {count} feature(s)" if count else "") + f", {item['bytes']:,} bytes",
         f"  source line: {item['provenance']['source']}", f"  terms: {terms}" + ("" if open_terms else f"  (taken on the person's word: \"{a.asked.strip()}\")"),
         "  Inspect it before it is mapped (geo-inspect), and say what it covers: a catalog find is tested once, not vouched for."] + next_lines("compose"))
    return gc.EXIT_OK


def _take_socrata(r: dict, dest: Path, name: str):
    """5.20.2 (run day 4, item 11): a Socrata find came in as one request with $limit=50000, so Boulder County's 139,812 addresses arrived as
    50,000 with nothing said. It is read through the plugin's own Socrata client now, page by page up to its cap (500,000 rows), and a
    capped read is said in the output line. Returns (door, count, path)."""
    import socrata
    dom, ds = str(r["id"]).split("/", 1)
    try:
        df, rec = socrata.fetch(dom, ds, {"limit": str(socrata.MAX_ROWS)}, fmt="geojson")
    except socrata.SocrataError as ex:
        raise JobError(f"the dataset was not read: {str(ex)[:300]}", gc.EXIT_SERVICE) from None
    if not hasattr(df, "geometry") or not len(df):
        raise JobError(f"{dom}/{ds} answered with no geometry (it may hold coordinates as plain columns: socrata.py query names them)", gc.EXIT_SERVICE)
    path = dest / f"{name}.geojson"
    df.to_file(path, driver="GeoJSON")
    count = int(rec.get("rows") or len(df))
    if rec.get("capped"):
        out([f"  capped: the read stopped at {count:,} rows, the plugin's limit for one dataset; filter it (socrata.py run with where=) for the rest"])
    return "catalog download", count, path


def _need(job: dict, name: str) -> dict:
    for n in job["needs"]:
        if n["theme"] == name or n.get("asked_as") == name:
            return n
    raise JobError(f"no need '{name}' in this job (needs: {', '.join(n['theme'] for n in job['needs']) or 'none'})")


def step_libraries(body: str) -> list[str]:
    """The geodata libraries a step's script imports. 5.24.3 (run day 12, i034.15): "import json, os, geopandas as gpd" recorded none (only
    the first name of an import line was read); every name of an import line counts, and a dotted one by its package."""
    found = set()
    for m in re.finditer(r"^\s*import\s+([^\n#;]+)", body, re.M):
        for part in m.group(1).split(","):
            nm = part.strip().split(" as ")[0].strip().split(".")[0]
            if nm:
                found.add(nm)
    for m in re.finditer(r"^\s*from\s+([A-Za-z_][A-Za-z0-9_.]*)\s+import", body, re.M):
        found.add(m.group(1).split(".")[0])
    return sorted(n for n in found if n in GEO_LIBS)


def derived_source(label: str, sources) -> str:
    """5.21.7 (run day 8, items 22 and 24): "Derived (flow_lines) from Derived (hospitals) from OpenStreetMap" read as a chain of the session's
    own steps; the credit is the first-hand sources, each once: "Derived (flow_lines) from OpenStreetMap"."""
    firsts = []
    keys: list[str] = []
    for src in sources:
        txt = str(src or "")
        while True:
            m = re.match(r"^Derived \([^)]*\) from (.+)$", txt)
            if not m:
                break
            txt = m.group(1)
        for part in re.split(r" and (?=[A-Z0-9©])", txt):
            # 5.25.7 (run 16, item 48.13): one source said twice, once as its record wrote it and once as the library entry names it
            # ("Ordnance Survey: OS Open Built Up Areas" and "... (2026-10)"); the same words, case and a trailing note aside, are one source
            k = re.sub(r"\s*\([^()]*\)\s*$", "", part).strip().lower().rstrip(".")
            if not part or part in firsts:
                continue
            # 5.25.13 (run 20, issue 60-30): "OpenHistoricalMap" and "OpenHistoricalMap: OpenHistoricalMap administrative boundaries as of a
            # date" (the record's publisher and the library entry's credit) are one source too: a part that is the other's publisher before ':'
            same = next((i for i, k0 in enumerate(keys) if k0 == k or k.split(":", 1)[0].strip() == k0 or k0.split(":", 1)[0].strip() == k), None)
            if same is not None:
                if len(part) > len(firsts[same]):
                    firsts[same] = part                  # the fuller wording is kept
                continue
            firsts.append(part)
            keys.append(k)
    if label == "append" and len(firsts) == 1:
        # 5.25.13 (run 20, issue 58-21): files of one source put together are that source; "Derived (append) from Transit times from the
        # agency's GTFS feed" kept the feed's own credit beside it, so the note named the feed twice
        return firsts[0]
    return f"Derived ({label}) from " + " and ".join(firsts) if firsts else f"Derived ({label})"


def _entry_credit(eid: str) -> tuple[str, str]:
    """5.22.0: (source, licence) for a library entry, as `data add` records a file fetched from it. 5.24.0 (audit R-07): an entry with
    no licence block says "unknown", which every check reads as no licence stated ("see the source" passed them as a licence)."""
    e = _entry(eid) or {"id": eid}
    import ref_fetch
    return ref_fetch.source_words(e), _license_text(e) if e.get("license") else "unknown"


def _entry_of_cached(job: dict):
    """5.22.0: a function from a normalised path to the library entry (of the job's chosen needs) whose cached file it is, else None."""
    table = {}
    try:
        import ref_fetch
        for n in job.get("needs") or []:
            if n.get("chosen"):
                try:
                    cp = ref_fetch.cached_path(ref_fetch.find_entry(n["chosen"]))
                except Exception:  # noqa: BLE001
                    cp = None
                if cp:
                    table[compose_rules.norm(cp)] = str(n["chosen"])
    except Exception:  # noqa: BLE001
        pass
    def _rec_entry(q):
        # 5.25.2 (run 15, i044.6): a window read by raster_fetch (cog_<hash>.tif) has its record beside it naming the library entry; a step that
        # mosaicked two reads was credited "from cog_31a20de073b2.tif, cog_571e7299f25e.tif"
        try:
            rp = Path(str(q)).with_suffix(".json")
            if rp.is_file():
                e = json.loads(rp.read_text(encoding="utf-8")).get("entry")
                if isinstance(e, str) and e.startswith("ref."):
                    return e
        except Exception:  # noqa: BLE001 - not a record: the file is credited by its name
            return None
        return None
    return lambda q: table.get(q) or _rec_entry(q)


def merged_licence(lics) -> str:
    """5.21.7: the licences of several inputs, each once ("ODbL 1.0; ODbL 1.0; CC BY 4.0" was printed with a licence twice)."""
    out = []
    for x in lics:
        for part in str(x or "").split(";"):
            part = part.strip()
            if part and part not in out:
                out.append(part)
    return "; ".join(sorted(out))


def _serve_need(job: dict, need: str, by: str) -> str:
    """5.20.1 (run day 3, item 7): a registered step, an op or the person's file that is a need's layer serves it, so compose does not stop on
    it ('no source is taken'); a need that is not a theme of the library had no other way to close. A chosen need keeps its choice."""
    n = _need(job, need)
    if n.get("status") not in ("chosen", "declined"):
        n.update(status="served", served_by=by)
    return n["theme"]


def cmd_choose(a) -> int:
    job = load(a.job)
    n = _need(job, a.need)
    cands = n.get("candidates")
    if cands is None and not n.get("free") and any(x.get("candidates") is not None for x in job["needs"]):
        # 5.25.6 (run 14, item 40): a need added after the sheet was made had no sheet, and choose asked for `sources` again. Its own
        # sheet is made here, ranked as the sheet ranks it, and the source is taken from it with the others in view
        import themes
        sh = themes.show(n.get("of") or n["theme"], job.get("geography"), job["brief"].get("audience"), themes.load(),
                         all_places=len(job_countries(job)) > 1, asked=n.get("asked_as"))
        cands = n["candidates"] = rank_candidates(job, sh["candidates"], n)
        n["compare"] = sh["compare"]
    if cands is None:
        raise JobError("run gmap.py sources first: a source is taken from the sheet, with the others in view")
    c = next((x for x in cands if x["id"] == a.entry or x["id"] == "ref." + a.entry), None)
    if c is None and n.get("theme"):
        # 5.25.10 (run day 18, issue 52-3): a worldwide entry that `sources --all` listed was refused when the sheet had been made
        # without --all; the wider sheet is read here and the entry joins this need's sheet, ranked as the sheet ranks it
        import themes
        try:
            wide = themes.show(n.get("of") or n["theme"], job.get("geography"), job["brief"].get("audience"), themes.load(), all_places=True)
            extra = [x for x in wide["candidates"] if x["id"] in (a.entry, "ref." + a.entry) and x["id"] not in {y["id"] for y in cands}]
        except Exception:  # noqa: BLE001 - the plain refusal below says what the sheet holds
            extra = []
        if extra:
            cands = n["candidates"] = rank_candidates(job, list(cands) + extra, n)
            c = next((x for x in cands if x["id"] == extra[0]["id"]), None)
    if c is None:
        raise JobError(f"'{a.entry}' is not on the sheet for {n['theme']} (the sheet: {', '.join(x['id'] for x in cands) or 'empty'})")
    if not c["audience_ok"]:
        raise JobError(f"{c['id']} is not for this map's audience: {c['audience_note']}", EXIT_PERSON)
    if not a.why or len(a.why.strip()) < 3:
        raise JobError('say why in one phrase: --why "the fullest count in the window"')
    n.update(chosen=c["id"], why=a.why.strip(), status="chosen", not_taken=[x["id"] for x in cands if x["id"] != c["id"]], needs_computer=bool(c.get("needs_computer")))
    if getattr(a, "where", None):
        # 5.24.2 (run day 10, item 28): the condition the data plan asks for on a bulk source ("FCode = 80012", the hospitals of the
        # structures file) is kept with the need and written into the layer's source by compose; it was typed into the read and lost
        n["where"] = str(a.where).strip()
    log(job, "sources", f"{n['theme']}: took {c['id']}", why=a.why.strip(), seen=len(cands))
    save(job)
    L = [f"{n['theme']}: {c['id']} taken ({a.why.strip()}); {len(cands) - 1} other source(s) seen and not taken"]
    mine = compose_ask.handed_file(job, c["id"])
    if mine:
        L += [f"  the person handed this source over: gmap.py data add {n['theme']} --file {mine}"]
    if n["needs_computer"] and job["where"]["cloud"] and job["where"]["computer"] != "linked" and not mine:
        L += ["  STOP: this source is fetched on the person's computer and none is linked. Ask the person to link it (or to choose another source).",
              "  Do not swap it for another yourself: gmap.py choose again only on their word."]
        out(L)
        return EXIT_PERSON
    open_ = [x["theme"] for x in job["needs"] if x.get("status") not in ("chosen", "declined")]     # 5.11.0
    out(L + ([f"  still to choose: {', '.join(open_)}"] if open_ else next_lines("data")))
    return gc.EXIT_OK


def cmd_need(a) -> int:
    """5.20.0 (audit): several themes in one call, or 'offers' for every unanswered 'also available here' line; one --why covers them."""
    themes_ = list(a.theme) if isinstance(a.theme, list) else [a.theme]
    if "offers" in themes_ and len(themes_) > 1:          # 5.25.16: `need decline roads offers` read 'offers' as a theme's name
        named = [t for t in themes_ if t != "offers"]
        for part in (named, ["offers"]):
            rc = cmd_need(argparse.Namespace(**{**vars(a), "theme": part}))
            if rc != gc.EXIT_OK:
                return rc
        return gc.EXIT_OK
    if themes_ == ["offers"]:
        job = load(a.job)
        answered = {e["theme"] for e in job.get("enrich") or [] if e.get("answer")} | {n["theme"] for n in job["needs"]}
        idoc = policy.intent_doc(job["brief"]["intent"]) or {}
        themes_ = list(dict.fromkeys([e["theme"] for e in job.get("enrich") or [] if not e.get("answer")]
                                     + [t for t in [t for t in idoc.get("enrich") or [] if t not in {n["theme"] for n in job["needs"]}][:5]
                                        if t not in answered]))   # before sources, the intent's offers (the five `sources` shows)
        if not themes_:
            out(["no 'also available here' line is waiting for an answer"])
            return gc.EXIT_OK
    if a.op == "decline" and not a.why:
        raise JobError('declining needs one phrase: --why "the map is about the towers only"')
    offers = list(a.theme) == ["offers"] if isinstance(a.theme, list) else a.theme == "offers"
    for t in themes_:
        rc = _need_one(a, t)
        if rc != gc.EXIT_OK:
            return rc
    if offers:
        # 5.24.3 (run day 12, i034.26): `need decline offers` answered the first line and left water and places-names waiting in one job: an
        # offer whose theme the lookup read as another name was answered under that name. Every line the call named is answered here
        job = load(a.job)
        left = [e for e in job.get("enrich") or [] if not e.get("answer") and e["theme"] in themes_]
        for e in left:
            e.update(answer="declined" if a.op == "decline" else "accepted", **({"why": a.why.strip()} if a.op == "decline" and a.why else {}))
        if a.op == "decline" and a.why:
            job["offers_answer"] = {"answer": "declined", "why": a.why.strip()}
        if left or a.op == "decline":
            save(job)
    return gc.EXIT_OK


def _need_one(a, theme: str) -> int:
    import themes
    a = argparse.Namespace(**{**vars(a), "theme": theme})
    job = load(a.job)
    tdoc = themes.load()
    name = a.theme if a.theme in (tdoc.get("themes") or {}) else (themes.find(a.theme, tdoc)[:1] or [(None, 0)])[0][0]
    if not name and a.op == "add":                       # 5.1.0: a need in the person's words; the catalogs are asked for it
        if slug(a.theme, 32) not in [n["theme"] for n in job["needs"]]:
            job["needs"].append({"theme": slug(a.theme, 32), "asked_as": a.theme, "status": "open", "free": True, "added": True})
        log(job, "sources", f"need added: {a.theme}")
        save(job)
        out([f"need added: {a.theme} (not a theme of the library). gmap.py sources asks the open data catalogs for it."])
        return gc.EXIT_OK
    if not name and a.op == "decline":                   # 5.20.1 (run day 3, item 7): a need in the person's words can be declined too
        free = next((n for n in job["needs"] if n.get("free") and (n["theme"] == slug(a.theme, 32) or n.get("asked_as") == a.theme)), None)
        if free is not None:
            if not a.why:
                raise JobError('declining needs one phrase: --why "the map is about the towers only"')
            free.update(status="declined", why=a.why.strip())
            log(job, "sources", f"declined: {free['theme']}", why=a.why.strip())
            save(job)
            out([f"declined: {free['theme']} ({a.why.strip()})"])
            return gc.EXIT_OK
    if not name:
        raise JobError(f"no theme '{a.theme}' (python3 scripts/themes.py list)")
    e = next((x for x in job["enrich"] if x["theme"] == name), None)
    if a.op == "add":
        have = next((n for n in job["needs"] if n["theme"] == name), None)
        if have is None:
            job["needs"].append({"theme": name, "asked_as": a.theme, "status": "open", "added": True})   # 5.20.0: counted by the road
        elif a.theme not in (name, have.get("asked_as")) and slug(a.theme, 32) != name:
            # 5.24.4 (run 11, item 32.6): `need add streams watersheds` both read as 'water' and the second was lost, so NHD, WBD and TIGER
            # could not all be taken for one map. A second word for a theme already needed is a need of its own, taken from the same sheet
            key = f"{name}-{slug(a.theme, 24)}"
            if not any(n["theme"] == key for n in job["needs"]):
                job["needs"].append({"theme": key, "of": name, "asked_as": a.theme, "status": "open", "added": True})
                if e:
                    e["answer"] = "accepted"
                log(job, "sources", f"need added: {key} (a second '{name}' need)")
                save(job)
                out([f"need added: {key}, a second '{name}' need in your words ('{a.theme}'); gmap.py sources lists the {name} sheet for it, and "
                     f"gmap.py choose {key} <entry> takes its own source"])
                return gc.EXIT_OK
        if e:
            e["answer"] = "accepted"
        log(job, "sources", f"need added: {name}")
        save(job)
        out([f"need added: {name}. gmap.py sources lists its sources."])
        return gc.EXIT_OK
    if not a.why:
        raise JobError('declining needs one phrase: --why "the map is about the towers only"')
    if e is None:
        e = {"theme": name, "answer": None}
        job["enrich"].append(e)
    e.update(answer="declined", why=a.why.strip())
    # 5.5.0: a need the brief or the intent added is declined too; compose used to stop on it ("no source is taken for")
    for n in job["needs"]:
        if n["theme"] == name and n.get("status") != "chosen":
            n.update(status="declined", why=a.why.strip())
        elif n["theme"] == name:
            # 5.24.5 (run 13, item 39): a need declined after its source was chosen (Sentinel-2 that could not be read) kept the choice,
            # and compose still wrote its layer onto the map. The later word wins: the choice is dropped
            n.pop("chosen", None)
            n.update(status="declined", why=a.why.strip(), declined_after_choice=True)
    _one_choice_serves(job)
    log(job, "sources", f"declined: {name}", why=a.why.strip())
    save(job)
    out([f"declined: {name} ({a.why.strip()})"])
    return gc.EXIT_OK


SERVES_BOTH = {"elevation": "bathymetry", "bathymetry": "elevation"}


def _one_choice_serves(job: dict) -> list[str]:
    """5.5.0: an entry on both sheets (GEBCO holds land and sea floor) chosen for one need serves the other, which is then not open."""
    said = []
    try:
        import themes
        tdoc = themes.load()
    except Exception:  # noqa: BLE001
        return said
    for n in job["needs"]:
        other = SERVES_BOTH.get(n.get("of") or n["theme"])
        if n.get("status") != "chosen" or not other:
            continue
        o = next((x for x in job["needs"] if x["theme"] == other and x.get("status") not in ("chosen", "declined")), None)
        ents = [str(x) for x in ((tdoc.get("themes") or {}).get(other) or {}).get("entries") or []]
        if o and str(n.get("chosen") or "").removeprefix("ref.") in ents:
            o.update(status="served", served_by=n["chosen"])
            said.append(f"{other}: served by {n['chosen']} (chosen for {n['theme']})")
    return said


# ---------------------------------------------------------------------------------------------------------------- data
TOOL_FOR = (("overpass", "osm_fetch"), ("geofabrik", "osm_fetch (extract=auto)"), ("ohsome", "osm_history"), ("opencellid", "coverage_fetch (adapter=opencellid)"), ("earthdata", "earthdata_search then earthdata_fetch"),
            ("black-marble", "earthdata_nightlights"), ("fcc-bdc-summary", "fcc_bdc_fetch (summary=true, geography=county, state=<XX>)"),
            ("fcc-bdc", "fcc_bdc_coverage"), ("acs5", "census_query"), ("router", "isochrone"),
            ("wikidata", "wikidata_fetch"))                 # 5.20.0 (run day 2, item 3)


def _entry(eid: str) -> dict | None:
    import ref_library as rl
    return next((x for x in rl.all_entries("all") if x.get("id") == eid), None)


def plan_tool(e: dict | None, entry_id: str) -> str:
    """5.24.0 (audit R-14): the data tool a source comes in by, from the entry's own `delivery.tool` (ref_fetch.TOOL_ROUTES). TOOL_FOR's
    words, found by a part of the entry's id, are kept where they name the same tool with its parameters (osm_fetch (extract=auto))."""
    import ref_fetch
    rt = ref_fetch.tool_route(e)
    hint = next((t for w, t in TOOL_FOR if w in str(entry_id)), None)
    if rt is None:
        return hint or "ref_fetch"
    if hint and hint.split("_")[0] == str(rt["tool"]).split("_")[0]:
        return hint
    return str(rt["tool"])


def tool_only(e: dict | None) -> dict | None:
    """The route of an entry the build's own fetch step does not run (its `delivery.tool` is run by the person's data server), else None."""
    import ref_fetch
    rt = ref_fetch.tool_route(e)
    return rt if rt and not rt["by_build"] and rt["name"] not in ("hist_fetch", "wikidata_fetch") else None


def variant_for(e: dict, brief: dict) -> str | None:
    """5.2.0: the state, county or country code a per-area library source needs (delivery.variant_key), read from the brief's place:
    statefp from the state the map is in, county from the county under the window's centre, iso3 from the country under it."""
    key = str((e.get("delivery") or {}).get("variant_key") or "")
    if not key:
        return None
    try:
        if key == "statefp" and re.fullmatch(r"us-[a-z]{2}", str(brief.get("region") or "").strip().lower()):
            import census_query as cq
            return cq.fips(str(brief["region"]).strip()[-2:])      # 5.25.16: the state the brief names, not the one under its box's middle
        bb = brief.get("bbox")
        if not bb:
            import region as region_mod
            r = region_mod.resolve(brief.get("region") if isinstance(brief.get("region"), dict) else {"place": str(brief.get("region") or "")})
            bb = list(r.geometry.bounds)
        cx, cy = (bb[0] + bb[2]) / 2, (bb[1] + bb[3]) / 2
        if key == "iso3":
            import raster_fetch as rf
            lvl = (e.get("delivery") or {}).get("default_level")
            return rf.worldpop_iso3(bb)[0].lower() + (f"-{lvl}" if lvl else "")
        import geopandas as gpd
        from shapely.geometry import Point
        name = "us_states_cb.parquet" if key == "statefp" else "us_counties_cb.parquet"
        g = gpd.read_parquet(gc.plugin_root() / "assets" / "basemaps" / name)
        pt = gpd.GeoSeries([Point(cx, cy)], crs="EPSG:4326").to_crs(g.crs).iloc[0] if g.crs is not None else Point(cx, cy)
        hit = g[g.geometry.contains(pt)]
        if not len(hit):
            return None
        row = hit.iloc[0]
        return str(row["STATEFP"]) if key == "statefp" else str(row.get("GEOID") or (str(row["STATEFP"]) + str(row["COUNTYFP"])))
    except Exception:  # noqa: BLE001 - no code found: the layer is written without one and the fetch says which is needed
        return None


LICENSE_NAMES = licences.NAMES                           # 5.24.0: the patterns live with the classifier (licences.py)


def _license_text(e: dict) -> str:
    """The licence a file from this entry carries (licences.entry_licence). 5.20.0 (run day 2, items 4 and 6): the licence's own name
    (ODbL-1.0 for OpenStreetMap), not its class: an Overpass file was written `license: share-alike`.
    5.24.0 (spec one-contract W7; audit R-04): the name was the first pattern found in the entry's credit and note, so a licensed entry
    was written CC-BY-SA-4.0, a no-redistribution one ODbL-1.0 and a non-commercial one CC-BY-4.0. The note is never read; a name in the
    credit is kept only when it allows exactly what the entry's own class and flags allow, else the class is written."""
    lic = e.get("license") or {}
    return licences.entry_licence(lic) if lic else "unknown"


def _is_service_tool(entry_id) -> bool:
    """5.21.5: a library entry for a service that makes data (a router, a geocoder), never drawn itself."""
    i = str(entry_id or "")
    return "public-service." in i and any(w in i for w in (".router.", ".geocod", ".isochrone"))


def _kind_of_entry(e: dict) -> str | None:
    dl = e.get("delivery") or {}
    if dl.get("mode") == "bundled" and str(dl.get("path") or "").lower().endswith(".parquet"):
        bk = _parquet_kind(gc.plugin_root() / str(dl["path"]))       # 5.15.0 (R4): the shipped file says its own geometry
        if bk:
            return bk
    k = str(dl.get("layer_kind") or dl.get("geometry") or "").lower()
    if not k and (".boundary." in str(e.get("id")) or str(e.get("type")) == "boundary"):
        k = "polygon"
    for word, kind in (("point", "point"), ("line", "line"), ("polygon", "polygon"), ("raster", "raster"), ("grid", "raster")):
        if word in k:
            return kind
    if dl.get("cog") or dl.get("raster") or dl.get("stac") or "geotiff" in str(dl.get("format") or "").lower() or ".population.ghsl" in str(e.get("id")) or ".population.hrsl" in str(e.get("id")):
        return "raster"                                   # 5.2.0: a library raster is drawn as a raster layer
    if ".building." in str(e.get("id")) or "footprint" in str(e.get("title") or "").lower():
        return "polygon"                                  # 5.11.0: footprints are areas, whatever level they are tagged
    # 5.22.0 (run days 4 and 5, items 13 and 15): the first geometry the entry's levels name decides; TeleGeography's cables (levels line,
    # site: the cables and their landing points) were composed as role: points
    for lv_ in ((e.get("tags") or {}).get("level") or []):
        k_ = {"line": "line", "site": "point", "point": "point", "polygon": "polygon", "area": "polygon"}.get(str(lv_).lower())
        if k_:
            return k_
    lv = " ".join(str(x) for x in ((e.get("tags") or {}).get("level") or []))
    if "site" in lv:
        return "point"
    t = str(e.get("id"))
    # 5.24.2 (run 11, item 32.5): TIGER area water (level: water, no geometry named) was composed as role: points; an entry that says it is
    # an area, a watershed or a lake is polygons, a linear or a stream one lines
    tt = (t + " " + str(e.get("title") or "")).lower()
    if re.search(r"water-area|area water|\bareas?\b|watershed|\blakes?\b|\bwbd\b|parcels?|footprints?", tt):
        return "polygon"
    if re.search(r"linear|flowline|streams?|rivers?|\bnhd\b", tt):
        return "line"
    return "raster" if ".terrain." in t else "polygon" if ".boundary" in t else "line" if (".road" in t or ".rail" in t) else None


def _parquet_kind(path: Path) -> str | None:
    """5.11.0: a GeoParquet file's kind from its own `geo` metadata (geometry_types), whatever its name says."""
    try:
        with open(path, "rb") as fh:
            if fh.read(4) != b"PAR1":
                return None
        import pyarrow.parquet as pq
        meta = pq.read_schema(str(path)).metadata or {}
        geo = json.loads((meta.get(b"geo") or b"{}").decode("utf-8"))
        col = (geo.get("columns") or {}).get(geo.get("primary_column") or "geometry") or {}
        types = {str(t).lower().replace("multi", "").replace(" z", "") for t in col.get("geometry_types") or []}
        if not types:
            import geopandas as gpd
            types = {str(t).lower().replace("multi", "") for t in gpd.read_parquet(str(path)).geometry.geom_type.dropna().unique()[:5]}
        kinds = {("line" if "line" in t else t) for t in types}
        g = next(iter(kinds)) if len(kinds) == 1 else ""
        return "point" if "point" in g else "line" if "line" in g else "polygon" if "polygon" in g else None
    except Exception:  # noqa: BLE001
        return None


CSV_SUFFIXES = (".csv", ".tsv", ".txt")


def csv_points(path: Path) -> dict | None:
    """5.20.0 (audit A2): the point columns of a table file: {x, y} for longitude and latitude, {wkt} for a WKT column, else None. pyogrio
    reads a CSV as a table with no geometry, so a lat/lon site list was skipped by compose and the map built without its subject."""
    if Path(path).suffix.lower() not in CSV_SUFFIXES:
        return None
    try:
        import csv
        import geo_io
        with open(path, newline="", encoding="utf-8-sig") as fh:
            sample = fh.read(65536)
        dialect = csv.Sniffer().sniff(sample.splitlines()[0] if sample else ",", delimiters=",;\t|")
        header = next(csv.reader([sample.splitlines()[0]], dialect)) if sample else []
        cols = geo_io.detect_csv_columns([h.strip() for h in header])
    except Exception:  # noqa: BLE001 - no point columns: not a point table
        return None
    if cols.get("mode") == "latlon":
        projected = str(cols["lon"]).strip().lower() in geo_io.PROJECTED_NAMES   # x/y or easting/northing: the CRS is read from the values
        return {"x": cols["lon"], "y": cols["lat"], **({} if projected else {"crs": "EPSG:4326"})}
    if cols.get("mode") == "wkt":
        return {"wkt": cols["wkt"], "crs": "EPSG:4326"}
    return None


def _raster_out_of_zip(p: Path) -> Path:
    """5.21.4 (run day 7, item 20): a zip that holds one GeoTIFF and no vector data (GPW v4's downloads, an elevation tile) is unpacked beside
    itself once and the GeoTIFF is the file; it was "kind not read" and compose stopped. Any other zip is left to geo_io as before."""
    import zipfile
    if p.suffix.lower() != ".zip":
        return p
    try:
        with zipfile.ZipFile(p) as z:
            names = [n for n in z.namelist() if not n.endswith("/")]
            tifs = [n for n in names if n.lower().endswith((".tif", ".tiff"))]
            vec = [n for n in names if n.lower().endswith((".shp", ".gpkg", ".geojson", ".json", ".kml", ".csv", ".parquet", ".fgb", ".gpx"))]
            if len(tifs) != 1 or vec:
                return p
            dst = p.parent / Path(tifs[0]).name
            info = z.getinfo(tifs[0])
            if not (dst.is_file() and dst.stat().st_size == info.file_size):
                import shutil
                with z.open(tifs[0]) as src, open(dst, "wb") as out_:
                    shutil.copyfileobj(src, out_)
            return dst
    except (zipfile.BadZipFile, OSError):
        return p


def _gtfs_kind(path: Path, layer: str | None) -> str | None:
    """5.25.1 (run 14 item 41): a GTFS zip's layer has its own geometry: routes and shapes are lines, stations, stops and entrances points.
    Before, every layer of the zip was recorded as points and compose drew the métro lines as dots."""
    if path.suffix.lower() != ".zip":
        return None
    try:
        import gtfs
        if not gtfs.is_gtfs(path):
            return None
        kind, _ = gtfs.parse_layer(layer)
    except Exception:  # noqa: BLE001
        return None
    return "line" if kind in ("routes", "shapes") else "point"


def _kind_of_file(path: Path, layer: str | None = None) -> str | None:
    if path.suffix.lower() in (".tif", ".tiff", ".vrt"):
        return "raster"
    gk = _gtfs_kind(path, layer)
    if gk:
        return gk
    pts = csv_points(path)
    if pts:
        return "point" if pts.get("x") else _wkt_kind(path, pts["wkt"])
    pk = _parquet_kind(path)
    if pk:
        return pk
    try:
        import warnings

        import pyogrio
        with warnings.catch_warnings():                   # 5.20.0: a file of several layers is split into one item a layer (split_layers)
            warnings.simplefilter("ignore", UserWarning)
            info = pyogrio.read_info(str(path), layer=layer) if layer else pyogrio.read_info(str(path))
        g = str(info.get("geometry_type") or "").lower()
        if not any(w in g for w in ("point", "line", "polygon")) and info.get("geometry_type") is not None:
            # 5.10.0: a file that mixes Polygon and MultiPolygon (or points and multipoints) reports the type Unknown;
            # its kind is read from the features themselves
            kinds = {("line" if "line" in t else t) for t in _sample_types(path, layer)}
            g = next(iter(kinds)) if len(kinds) == 1 else ""             # points and polygons in one file are two layers, not one
        return "point" if "point" in g else "line" if "line" in g else "polygon" if "polygon" in g else None
    except Exception:  # noqa: BLE001
        return None


def _wkt_kind(path: Path, col: str) -> str | None:
    try:
        import pandas as pd
        from shapely import wkt as sw
        v = pd.read_csv(path, usecols=[col], nrows=200)[col].dropna()
        kinds = {sw.loads(str(x)).geom_type.lower().replace("multi", "") for x in v}
        k = next(iter(kinds)) if len(kinds) == 1 else None
        return {"linestring": "line"}.get(k, k) if k else None
    except Exception:  # noqa: BLE001
        return None


def _sample_types(path: Path, layer: str | None = None, n: int = 2000) -> set[str]:
    """The geometry types of a file's first features, lower case, with Multi folded in ('polygon' for Polygon and MultiPolygon)."""
    import pyogrio
    try:
        df = pyogrio.read_dataframe(str(path), layer=layer, max_features=n, columns=[]) if layer else pyogrio.read_dataframe(str(path), max_features=n, columns=[])
    except Exception:  # noqa: BLE001
        return set()
    return {str(t).lower().replace("multi", "") for t in df.geometry.geom_type.dropna().unique()}


def _why_no_geometry(path: Path) -> str:
    """5.10.0: why a step's output is kept as a sidecar, in words: a table, a file of mixed kinds, or one that could not be read."""
    if path.suffix.lower() in (".json",) and not path.read_text(encoding="utf-8", errors="replace").lstrip().startswith(("{\"type\"", "{ \"type\"")):
        return "not geodata (a JSON document)"
    try:
        import pyogrio
        info = pyogrio.read_info(str(path))
    except Exception as ex:  # noqa: BLE001
        # 5.21.5 (run day 5 TODO, item 13): a GeoPackage on a connected folder left SQLite's hot journal beside it and could not be read;
        # the reason is said with the way round it
        msg = str(ex).splitlines()[0][:160] if str(ex) else ""
        journal = path.with_name(path.name + "-journal").exists() or path.with_name(path.name + "-wal").exists()
        if path.suffix.lower() == ".gpkg" and (journal or re.search(r"locked|journal|disk I/O|readonly|unable to open", msg, re.I)):
            return ("not read as geodata: SQLite could not open the GeoPackage on this folder (a connected folder does not take SQLite's "
                    "locks" + (", and its journal file was left beside it" if journal else "") + "); write the step's output as GeoJSON, or "
                    "write the GeoPackage in a local temporary folder and copy it in")
        return f"not read as geodata ({type(ex).__name__}{': ' + msg if msg else ''})"
    if info.get("geometry_type") is None:
        return "a table with no geometry column"
    kinds = _sample_types(path)
    if len(kinds) > 1:
        return f"its features mix {', '.join(sorted(kinds))}; write one kind a file"
    if not kinds:
        return "its features have no geometry"
    return f"geometry type {info.get('geometry_type')} is not a point, line or polygon"


def relief_source(entry_id: str | None) -> str | None:
    """The builder's own name for an elevation entry (terrain.source), when the entry is one the relief fetches itself."""
    if not entry_id:
        return None
    try:
        import dem_sources as ds
        import terrain_fetch as tf
        table = {tf.THREEDEP_ENTRY: "3dep", tf.COP_ENTRY: "copernicus", tf.TERRARIUM_ENTRY: "terrarium", **{v["entry"]: k for k, v in ds.INFO.items()}}
    except Exception:  # noqa: BLE001
        table = {}
    return table.get(entry_id)


def data_plan(job: dict) -> list[dict]:
    """How each chosen source comes in: by the build itself (a `ref` layer), by a data tool on the person's computer, or as a file to bring."""
    plan = []
    for n in job["needs"]:
        if n.get("status") == "declined":
            plan.append({"need": n["theme"], "how": "declined", "says": f"declined ({n.get('why') or 'no reason given'})"})
            continue
        if n.get("status") == "served":
            plan.append({"need": n["theme"], "how": "served", "says": f"served by {n.get('served_by')}"})
            continue
        if n.get("status") != "chosen":
            plan.append({"need": n["theme"], "how": "open", "says": "no source taken yet (gmap.py choose)"})
            continue
        e = _entry(n["chosen"]) or {}
        mode = str((e.get("delivery") or {}).get("mode") or "-")
        got = next((d for d in job["data"] if d.get("need") == n["theme"]), None)
        if got:
            plan.append({"need": n["theme"], "how": "done", "says": f"in hand as '{got['name']}' ({got['door']})"})
        elif relief_source(n["chosen"]) and not (n.get("needs_computer") and job["where"]["cloud"] and job["where"]["computer"] != "linked"):
            plan.append({"need": n["theme"], "how": "relief", "says": f"the ground's shape, fetched by the build for the map's window (terrain: {{on: true, source: {relief_source(n['chosen'])}}}); "
                         "for a profile, a line of sight or a viewshed, the terrain tools fetch the same model (terrain.py)"})
        elif compose_ask.handed_file(job, n["chosen"]):
            f_ = compose_ask.handed_file(job, n["chosen"])
            plan.append({"need": n["theme"], "how": "bring", "says": f"the person handed this source over: gmap.py data add {n['theme']} --file {f_}"})
        elif n.get("needs_computer"):
            tool = plan_tool(e, n["chosen"])
            tags_ = ""
            if tool.startswith("osm_fetch"):                # 5.20.0 (run day 2, item 4): the theme's own tags (places-names: natural=peak, natural=glacier)
                try:
                    import themes
                    tg = themes.osm_tags(n.get("of") or n["theme"], asked=n.get("asked_as"))
                except Exception:  # noqa: BLE001
                    tg = []
                tags_ = f", tags={';'.join(tg)}" if tg else ""
            linked = job["where"]["computer"] == "linked" or not job["where"]["cloud"]
            plan.append({"need": n["theme"], "how": "computer", "tool": tool, "blocked": not linked, **({"tags": tags_[7:]} if tags_ else {}),
                         "says": (f"fetch on the person's computer with the data tool {tool} (work_folder = the connected folder{tags_}), then: gmap.py data add {n['theme']} --file <the file it wrote>"
                                  if linked else f"needs the person's computer (data tool {tool}) and none is linked: ask the person to link it")})
        elif mode == "user-supplied":
            plan.append({"need": n["theme"], "how": "bring", "says": f"a file the person brings ({(e.get('delivery') or {}).get('format') or 'see the entry'}), then: gmap.py data add {n['theme']} --file <file>"})
        elif (e.get("delivery") or {}).get("stac"):           # 5.3.0: imagery, read for the window by the build; the plan is the cost line
            st = e["delivery"]["stac"]
            b = job["brief"].get("bbox")
            box = ",".join(f"{float(v):g}" for v in b) if b else "W,S,E,N"
            plan.append({"need": n["theme"], "how": "imagery", "says": f"a picture read for the map's window by the draft (source: {{type: ref, id: {n['chosen']}"
                         + (", dates: START/END" if st.get("cloud_property") else "") + "}); before it, the scenes and what the read would cost: "
                         f'python3 "$GMAP_ROOT/scripts/imagery.py" plan {n["chosen"]} --bounds={box}' + (" --dates 2024-06-01/2024-09-30" if st.get("cloud_property") else "")})
        elif isinstance((e.get("delivery") or {}).get("cog"), dict) and not isinstance((e.get("delivery") or {}).get("window"), dict):
            # 5.5.0: a cloud-optimized raster is read by raster_fetch.py, not window_read.py (which said "no delivery.window block")
            b = job["brief"].get("bbox")
            box = ",".join(f"{float(v):g}" for v in b) if b else "W,S,E,N"
            plan.append({"need": n["theme"], "how": "raster", "says": f"a raster read for the map's window by byte range: "
                         f'python3 "$GMAP_ROOT/scripts/raster_fetch.py" {n["chosen"]} --bounds={box} --plan  (the cost first; for an analysis step '
                         "--res METRES or --max-px N reads finer than the map needs, within the byte budget)"})
        elif isinstance((e.get("delivery") or {}).get("window"), dict):   # 5.4.0: a bulk source read for the map's window; the plan is the cost line
            w = e["delivery"]["window"]
            b = job["brief"].get("bbox")
            box = ",".join(f"{float(v):g}" for v in b) if b else "W,S,E,N"
            lay = f", layer: {w['layer']}" if len(w.get("layers") or []) > 1 else ""
            plan.append({"need": n["theme"], "how": "window", "says": f"read for the map's window by the draft and kept (source: {{type: ref, id: {n['chosen']}{lay}"
                         + (f', where: "{n["where"]}"' if n.get("where") else ', where: "<a condition on its columns>"') + "}); "
                         + ("" if n.get("where") else f'keep the condition with the need: gmap.py choose {n["theme"]} {n["chosen"]} --why "..." --where "<condition>"; ')
                         + (f"its layers: {', '.join(w['layers'])}; " if lay else "")
                         + ("what the read would download, before it: " + f'python3 "$GMAP_ROOT/scripts/window_read.py" plan {n["chosen"]} --bbox={box}'
                            if w.get("reader") != "overture" else "an Overture read says its cost in the build notes (the entry caps it)")})
        elif (e.get("delivery") or {}).get("tool") == "hist_fetch":      # 5.16.0: OpenHistoricalMap is read for one date, then added as a file
            b = job["brief"].get("bbox")
            box = ",".join(f"{float(v):g}" for v in b) if b else "W,S,E,N"
            what = ("--features highway,building,natural,man_made,railway" if e.get("type") == "context" else "--admin-level 4")
            plan.append({"need": n["theme"], "how": "historical", "says": f"read for one date with the data tool hist_fetch: "
                         f'python3 "$GMAP_ROOT/scripts/hist_fetch.py" fetch --as-of YYYY-MM-DD --bbox={box} {what} --out data/{slug(n["theme"], 32)}.gpkg'
                         f" (plan first: the same with `plan`), then: gmap.py data add {n['theme']} --file data/{slug(n['theme'], 32)}.gpkg"})
        elif (e.get("delivery") or {}).get("tool") == "wikidata_fetch":
            # 5.20.0 (run day 2, item 3): Wikidata had no route (user-supplied), so its items came in as a registered step; now a data tool
            f_ = f"data/{slug(n['theme'], 32)}.gpkg"
            plan.append({"need": n["theme"], "how": "wikidata", "tool": "wikidata_fetch",
                         "says": f"read by a SPARQL query (points from P625) with the data tool wikidata_fetch, or here: "
                         f'python3 "$GMAP_ROOT/scripts/wikidata.py" fetch --query-file Q.rq --out {f_} (plan first: the same with `plan`), '
                         f"then: gmap.py data add {n['theme']} --file {f_} --tool wikidata_fetch"})
        elif tool_only(e):
            # 5.24.0 (spec one-contract W7; audit R-14): an entry whose own delivery.tool is one the build does not run (ERA5 through
            # cds_retrieve, GPW through earthdata) was said to be "drawn as a library layer; gmap.py draft fetches it", which the fetcher refuses
            rt = tool_only(e)
            plan.append({"need": n["theme"], "how": "tool", "tool": plan_tool(e, n["chosen"]),
                         "says": f"fetched with the data tool {plan_tool(e, n['chosen'])} (in the cloud: {rt['cli']}; the plan first, it says the cost), "
                                 f"then: gmap.py data add {n['theme']} --file <the file it wrote>"})
        elif _is_service_tool(n["chosen"]):
            # 5.21.5 (run day 6 TODO, item 18): a router or a geocoder is a tool that makes data, not a layer: "the Valhalla router was drawn
            # as a library layer"
            plan.append({"need": n["theme"], "how": "tool", "says": f"{e.get('title') or n['chosen']} is a service that makes data (travel-time "
                         "areas, routes, points from addresses), not a layer: run its tool (isochrone, geocode), then gmap.py data add "
                         f"{n['theme']} --file <its output>"})
        else:
            plan.append({"need": n["theme"], "how": "ref", "says": f"drawn as a library layer (source: {{type: ref, id: {n['chosen']}}}); " + ("gmap.py draft fetches it once and keeps it" if mode == "fetch" else "read for the map's window when the map is drawn" if mode == "service" else "it ships with the plugin" if mode == "bundled" else "read when the map is drawn")})
    return plan


def parent_attributions(parents: list, ents) -> str | None:
    """5.24.2 (run 10, item 28.19): the credits a derived layer's inputs carry (openrouteservice's HeiGIT and OSM line, a CC BY table),
    once each, so a page or a print map drawing only the derived layer still gives them. Public-domain parents need none."""
    import licences
    import terms_register
    out: list[str] = []
    for d in parents or []:
        pv_ = d.get("provenance") or {}
        a = str(pv_.get("attribution") or "").strip()
        if str(pv_.get("license") or "").strip().lower() in licences.NO_CREDIT_NEEDED:
            a = " ".join(terms_register.api_notices(a))    # a public-domain input asks no credit, but an API's own notice stays with what is made from it
        if a and a.rstrip(".") not in out:
            out.append(a.rstrip("."))
    for eid in ents or []:
        e = _entry(eid) or {}
        lic_ = e.get("license") or {}
        a = str((lic_.get("attribution_text") if isinstance(lic_, dict) else "") or "").strip()
        cls = str((lic_.get("class") if isinstance(lic_, dict) else "") or "").strip().lower()
        if a and cls not in licences.NO_CREDIT_NEEDED and a.rstrip(".") not in out:
            out.append(a.rstrip("."))
    return "; ".join(out) or None


def _tool_source(name, entry: dict | None) -> str | None:
    """A fetch tool's own word for its source ("gebco") as its publisher's name and product, from the library entry it read. 5.25.16 (run 23,
    item 69): the map's Source line said "gebco (GEBCO_2026)" beside the publisher's own credit."""
    s = (entry or {}).get("source") or {}
    if not name or not s.get("product") or not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", str(name)):
        return name
    import ref_fetch
    return ref_fetch.source_words(entry)


def derived_from(parents: list, ents) -> list[str]:
    """5.24.0 (audit R-01): the library entries an op's or a step's inputs came from, so a layer derived from a restricted source is
    still checked against the audience at build (provenance.validate), as the source itself is."""
    ids = [str((d.get("provenance") or {}).get("library_entry") or d.get("ref") or "") for d in parents]
    ids += [x for d in parents for x in ((d.get("provenance") or {}).get("derived_from") or [])]
    return sorted({str(x) for x in ids + [str(x) for x in ents or []] if x and str(x).startswith("ref.")})


def parents_vintage(parents: list, ents) -> str | None:
    """5.27.0 (first pass 70-25): the time a derived file speaks of is its parents' ("as of 1900", "1996 to 2025"), where all of them state the
    same one; a filtered layer lost it, and its credit named no year."""
    import ref_fetch
    said = {str(v) for v in [(d.get("provenance") or {}).get("vintage") for d in parents] + [ref_fetch.vintage_of(_entry(x) or {}) for x in ents or []]}
    return said.pop() if len(said) == 1 and not said & {"None", "live"} else None


def record_from_job(job: dict, p: Path) -> dict | None:
    """5.24.2 (run 11, items 31.10 and 31.11): a file made outside the job's steps from a file the job already holds (a GPX geo_convert wrote
    from a registered step's output) has no record of its own; its lineage leads to that job item, whose provenance it carries. A record
    shape as fetch_record.read gives it, or None."""
    try:
        import lineage
        anc = set(lineage.ancestors(str(p)))
    except Exception:  # noqa: BLE001
        return None
    if not anc:
        return None
    for d in reversed(job.get("data") or []):
        try:
            if lineage.norm(d.get("path") or "") not in anc:
                continue
        except Exception:  # noqa: BLE001
            continue
        pv = d.get("provenance") or {}
        if pv.get("source") and pv.get("license"):
            return {"source": pv["source"], "license": pv["license"], "attribution": pv.get("attribution"), "retrieved_at": pv.get("retrieved_at"),
                    "entry": pv.get("library_entry"), "tool": "geo_convert", "record": None, "shape": "job lineage", "from_item": d.get("name"),
                    "method_note": pv.get("method_note")}
    return None


def given_day(text: str) -> str:
    """--retrieved as an ISO date."""
    try:
        day = dt.date.fromisoformat(str(text).strip())
    except ValueError as ex:
        raise JobError(f"--retrieved {text}: write the day as YYYY-MM-DD") from ex
    if day > dt.date.today() + dt.timedelta(days=1):
        raise JobError(f"--retrieved {text} is after today ({dt.date.today().isoformat()})")
    return day.isoformat()


def _today() -> str:
    return (os.environ.get("GMAP_FIXED_DATE") or dt.date.today().isoformat())[:10]


def data_day(retrieved: str | None, parents: list) -> str:
    """The day a derived file's data were fetched: the person's word, else the latest of its inputs' own days, else today. The step is worked
    out today, its data are as old as what it was made from (first pass 4-44, 67-46)."""
    days = [str((d.get("provenance") or {}).get("retrieved_at") or "")[:10] for d in parents or []]
    return given_day(retrieved) if retrieved else max([x for x in days if x] or [_today()])


def add_provenance(n: dict | None, p: Path, e: dict | None, rec: dict | None, source: str | None, licence: str | None, tool: str | None,
                   typed: bool = True, credit: str | None = None, retrieved: str | None = None) -> tuple[dict, str | None, list[str]]:
    """What a file brought into a job carries: (its provenance, the library entry it is recorded against, MAP-SRC-015 sentences).

    5.24.0 (spec one-contract W7; audit R-01, R-04, R-06, R-09, R-11, R-12). In order: the words the person typed (`source`, `licence`);
    the record its tool wrote beside it (fetch_record.read: `rec`); the need's chosen entry (`e`). A record that names a library entry
    decides which entry the file is; licence and credit are the entry's own fields (licences.entry_terms), and the entry's id stays with
    the layer as `library_entry` (with `library_ref` and `library_rev`), so the build checks it exactly as a `ref` layer. `retrieved_at`
    is the day the bytes were fetched: the record's day, else the day the file was written; never the day it was added. What was typed
    against the record is a sentence for MAP-SRC-015. The capture id, the catalog page, why the source was chosen and the sources seen
    and not taken go with the layer too."""
    import fetch_record
    rec = rec or {}
    said: list[str] = []
    try:
        day = rec.get("retrieved_at") or dt.date.fromtimestamp(p.stat().st_mtime).isoformat()
    except OSError:
        day = _today()
    if retrieved:                                        # 5.27.0: the day the person gives; it had no way in, and the day of the run was recorded
        day = given_day(retrieved)
    rec_e = _entry(rec["entry"]) if rec.get("entry") else None
    ent = None
    if source and licence:                               # the person's or the publisher's own words
        prov = {"source": source, "license": licence, "retrieved_at": day}
        if typed:
            dis = fetch_record.disagreement(rec, source, licence)
            if dis:
                said.append(f"{p.name}: {dis}; recorded as typed. If the record is right, add the file again without --source and --license")
                prov["disagrees"] = dis
        if rec.get("attribution"):
            prov["attribution"] = rec["attribution"]
        if not typed and rec_e:
            ent = rec_e
    else:
        # the record's own entry, else the need's chosen entry when the record names none (the tool was run for it)
        rec_states = bool(rec.get("source") and rec.get("license") and licences.stated(rec["license"]))
        ent = rec_e or (None if (rec_states and e is not None and not _record_fits(rec, e)) else e)
        if rec_e is not None and e is not None and rec_e.get("id") != e.get("id"):
            said.append(f"{p.name}: its own record says it is {rec.get('source') or rec_e.get('title')} ({rec_e['id']}), not the source taken for "
                        f"{(n or {}).get('theme')} ({e['id']}); recorded as its record says. If this file is the need's layer, take the source it "
                        f"came from: gmap.py choose {(n or {}).get('theme')} {rec_e['id']} --why \"...\"")
        elif ent is None and e is not None:
            said.append(f"{p.name}: its own record says {rec.get('source')} under '{rec.get('license')}', which is not what the source taken for "
                        f"{(n or {}).get('theme')} ({e['id']}) allows; recorded as its record says")
        terms = licences.entry_terms(ent) if ent else {}
        own = licences.for_entry((ent or {}).get("license")) if ent else None
        lic_ = rec.get("license") if (rec.get("license") and (own is None or licences.same_terms(licences.classify(rec["license"]), own))) else terms.get("license")
        import ref_fetch
        src_ = _tool_source(rec.get("source"), ent) or (ref_fetch.source_words(ent) if ent else None)
        prov = {"source": src_, "license": lic_ or "unknown", "retrieved_at": day}
        # 5.23.2 (run day 9, item 26): the entry's own credit goes with the file, so the terms register finds the wording it asks
        # for ("attribution: person to confirm" on historical-basemaps although the entry states it)
        att = terms.get("attribution") or rec.get("attribution")
        if str(rec.get("attribution") or "").lower().startswith("contains modified"):
            att = rec["attribution"]          # 5.25.13 (run 20, issue 59-5): a modified product says so, as its licence asks
        if att:
            prov["attribution"] = str(att)
    if ent is not None:
        prov.update(library_entry=ent["id"], library_ref=ent["id"], library_rev=ent.get("rev"))
    behind = [x for x in fetch_record.entries_behind(p) if x != (ent or {}).get("id")]
    if behind:                                           # 5.27.0: the boundaries a table was joined to are a source of the map too
        prov["derived_from"] = behind
    for k_rec, k in (("capture_id", "capture_id"), ("catalog_page", "catalog_page"), ("source_url", "url"), ("license_url", "license_url"), ("vintage", "vintage"),
                     ("method_note", "method_note")):      # 5.24.2 (run 10, item 30.9): a fetch's caveat goes with the layer
        if rec.get(k_rec) and k not in prov:
            prov[k] = rec[k_rec]
    _vintage_credit(prov)
    if credit:                                           # 5.27.0: the credit line as the person or the publisher words it
        prov["attribution"] = str(credit)
    if not retrieved and not rec.get("retrieved_at"):
        print(f"  {p.name}: recorded as retrieved on {day}, the day the file was written here; --retrieved YYYY-MM-DD records the day it was fetched")
    if tool and rec.get("tool") and str(tool).split()[0].replace("-", "_") not in str(rec["tool"]) and str(rec["tool"]) not in str(tool):
        said.append(f"{p.name}: --tool says {tool} and its own record was written by {rec['tool']}; the record's tool is kept")
    if n and n.get("why") and ent is not None and ent.get("id") == n.get("chosen"):
        prov["chosen_because"] = str(n["why"])
        if n.get("not_taken"):
            prov["also_considered"] = [str(x) for x in n["not_taken"]][:40]
    return prov, (ent or {}).get("id"), said


def _record_fits(rec: dict, e: dict) -> bool:
    """Whether a fetch record that names no library entry can be the chosen entry's own data: it was read through the entry's profile, or
    its licence allows what the entry's does."""
    dl = e.get("delivery") or {}
    if rec.get("profile") and dl.get("profile") and str(rec["profile"]) == str(dl["profile"]):
        return True
    # 5.25.10 (run day 18, 52-10): a capture of the entry's own service layer (IGN ADMIN EXPRESS read with ogc_fetch_features) is the entry's
    # data: its licence is the entry's (Licence Ouverte 2.0), not the service's access-constraints text
    url = str((e.get("source") or {}).get("url") or "")
    if rec.get("host") and rec.get("layer") and url:
        import urllib.parse as up
        if (up.urlsplit(url).hostname or "").lower() == str(rec["host"]).lower() and str(rec["layer"]).lower() in url.lower():
            return True
    return licences.same_terms(licences.classify(rec.get("license")), licences.for_entry(e.get("license")))


def cmd_data(a) -> int:
    job = load(a.job)
    if a.op == "plan":
        plan = data_plan(job)
        job["data_plan"] = plan
        log(job, "data", "the data plan was made")
        save(job)
        L = [f"Data for job {job['id']}"] + [f"  {p['need']}: {p['says']}" for p in plan]
        for d in job["data"]:
            L.append(f"  in hand: {d['name']} ({d['door']}) {d.get('path') or d.get('ref') or ''}")
        if any(p.get("blocked") for p in plan):
            out(L + ["", "STOP: a source needs the person's computer. Ask them to link it; do not replace the source yourself."])
            return EXIT_PERSON
        out(L + next_lines("compose"))
        return gc.EXIT_OK
    name = slug(a.name, 32)
    if a.op == "keep":
        # 5.24.3 (run day 12, i034.7): an input a later op or step read is drawn beside what was made from it
        it = next((d for d in job["data"] if d["name"] in (a.name, name)), None)
        if it is None:
            raise JobError(f"no data item '{a.name}' (in hand: {', '.join(d['name'] for d in job['data']) or 'none'})")
        it["draw"] = True
        log(job, "data", f"{it['name']} is kept on the map beside what was made from it")
        save(job)
        out([f"{it['name']}: kept on the map (compose draws it beside the layers made from it)"] + next_lines("compose"))
        return gc.EXIT_OK
    if a.op == "drop":
        # 5.25.1 (run 14 item 41): a layer brought in and not wanted (the whole GTFS zip beside its three layers) had no way off the job:
        # compose put it back. drop takes the data item off the job and its layer out of the job's MapSpec
        it = next((d for d in job["data"] if d["name"] in (a.name, name)), None)
        if it is None:
            # 5.25.12 (run 19, issue 55-11): a library layer compose wrote for a need with no data in hand could not be dropped; the need is
            # declined (compose leaves it out from now on) and its layer taken out of the MapSpec
            n_ = next((n for n in job["needs"] if a.name in (n["theme"], slug(n["theme"], 24).replace("-", "_"), n.get("chosen"))), None)
            if n_ is None:
                raise JobError(f"no data item or need '{a.name}' (in hand: {', '.join(d['name'] for d in job['data']) or 'none'}; needs: "
                               f"{', '.join(n['theme'] for n in job['needs']) or 'none'})")
            n_["status"], n_["why"] = "declined", (getattr(a, "why", None) or "dropped from the map")
            job.setdefault("dropped", []).append({"name": n_["theme"], "at": now(), "need": True})
            gone = False
            sp = Path(job["spec"]) if job.get("spec") else None
            if sp is not None and sp.is_file():
                import yaml
                doc = yaml.safe_load(sp.read_text(encoding="utf-8")) or {}
                ids = {n_["theme"], slug(n_["theme"], 24).replace("-", "_")}
                keep = [ly for ly in doc.get("layers") or [] if str(ly.get("id")) not in ids
                        and (ly.get("source") or {}).get("id") != n_.get("chosen")]
                if len(keep) != len(doc.get("layers") or []):
                    doc["layers"] = keep
                    sp.write_text(yaml.safe_dump(doc, sort_keys=False, allow_unicode=True), encoding="utf-8")
                    gone = True
            log(job, "data", f"need {n_['theme']} was declined (data drop)" + (" and its layer taken out of the MapSpec" if gone else ""))
            save(job)
            out([f"{n_['theme']}: declined, no data was in hand" + (" (its layer is out of the MapSpec too)" if gone else "")] + next_lines("compose"))
            return gc.EXIT_OK
        # 5.25.2 (run 15, i044.10): a dropped item another layer was made from stays on the job as an undrawn record, so the credit of what is
        # made from it later still names its sources ("Derived (filter) from towers_comm.gpkg" once the towers it filtered were dropped)
        if it.get("path") and any(it["path"] in [x.get("path") if isinstance(x, dict) else x for x in (d.get("inputs") or [])]
                                  for d in job["data"] if d is not it):
            it.update(draw=False, sidecar=True, dropped=True)
            it.pop("need", None)
        else:
            job["data"] = [d for d in job["data"] if d is not it]
        job.setdefault("dropped", []).append({"name": it["name"], "at": now(), **({"why": a.why} if getattr(a, "why", None) else {})})
        gone = False
        sp = Path(job["spec"]) if job.get("spec") else None
        if sp is not None and sp.is_file():
            import yaml
            doc = yaml.safe_load(sp.read_text(encoding="utf-8")) or {}
            lid = it["name"].replace("-", "_")
            keep = [ly for ly in doc.get("layers") or [] if str(ly.get("id")) not in (it["name"], lid)]
            if len(keep) != len(doc.get("layers") or []):
                doc["layers"] = keep
                sp.write_text(yaml.safe_dump(doc, sort_keys=False, allow_unicode=True), encoding="utf-8")
                gone = True
        log(job, "data", f"{it['name']} was dropped from the job" + (" and its layer from the MapSpec" if gone else ""))
        save(job)
        out([f"{it['name']}: dropped" + (" (its layer is out of the MapSpec too)" if gone else "")] + next_lines("compose"))
        return gc.EXIT_OK
    if a.op == "add":
        n = _need(job, a.name)
        p = Path(a.file).expanduser()
        if not p.is_file():
            raise JobError(f"{a.file} is not a file here")
        e = _entry(n["chosen"]) if n.get("chosen") else None
        own_words = bool(a.source and a.license)
        # 5.24.0 (spec one-contract W7; audit R-01, R-04, R-06, R-09): the file's own fetch record is read first (fetch_record), the library
        # entry it came from stays with the layer (provenance.library_entry, which the build reads to run MAP-REF-004, MAP-LIC-018 and the
        # redistribution gate), and the licence is the entry's own, never a guess from its prose
        import fetch_record
        rec = fetch_record.read(p)
        if not (rec and rec.get("source") and rec.get("license")):
            rec = record_from_job(job, p) or rec          # 5.24.2 (run 11, item 31.10): made from this job's own file
        if e is None and not own_words and not (rec and rec.get("source") and rec.get("license")):
            raise JobError(f"no source was taken for {n['theme']} (gmap.py choose): a fetched file is recorded against its library entry or the "
                           "record its tool wrote beside it; a file from elsewhere comes in with --source and --license, as the person or its "
                           "publisher gives them")
        if (a.source or a.license) and not own_words:
            raise JobError("--source and --license go together: give both, as the person or the file's publisher states them (never invent them)", EXIT_PERSON)
        # 5.20.2 (run day 4, item 11): a file that is not the chosen entry's own (a county's addresses under the OpenAddresses need) was
        # recorded as the entry ("OpenAddresses ... Public domain") and the page credited the wrong source and licence. Its own words win.
        prov, ref_id, said = add_provenance(n, p, e, rec, a.source if own_words else None, a.license if own_words else None, a.tool,
                                           credit=a.credit, retrieved=a.retrieved)
        if ref_id and not rec and not own_words:
            print(f"  {p.name}: recorded with the words of {ref_id} (its source, licence and credit). If this copy is something else, such as a "
                  "sample or another year, add it again with --source and --license")
        tool = a.tool or (rec or {}).get("tool")
        # 5.25.12 (run 19, issue 57-25): a capture a data tool wrote (its .capture.json beside it) came in through the door even when its
        # source and licence were typed; it was counted 'outside the door'
        item = {"name": add_name(a, n, p), "need": n["theme"], "door": ("the person's file" if own_words and not (rec or {}).get("tool") else
                ("data tool" if tool or n.get("needs_computer") else "library fetch")), "tool": tool, "ref": ref_id,
                "path": str(p.resolve()), "layer": a.layer, "sha256": sha256(p), "bytes": p.stat().st_size,
                "kind": _kind_of_file(p, a.layer) or (_kind_of_entry(e) if e else None), "provenance": prov, "at": now()}
        if rec and rec.get("record"):
            item["record"] = rec["record"]
        if said:
            item["findings"] = [{"id": "MAP-SRC-015", "severity": "WARN", "message": x} for x in said]
            print("\n".join(f"  WARN MAP-SRC-015: {x}" for x in said))
        if own_words or ref_id != n.get("chosen"):
            _serve_need(job, n["theme"], item["name"])
    elif a.op == "file":
        p = Path(a.path).expanduser()
        if not p.is_file():
            raise JobError(f"{a.path} is not a file here")
        # 5.24.0 (audit R-06, R-09): a record its tool wrote beside the file fills what was not typed, and gives the day it was fetched;
        # what is typed against the record is said (MAP-SRC-015)
        import fetch_record
        rec = fetch_record.read(p)
        if not (rec and rec.get("source") and rec.get("license")):
            rec = record_from_job(job, p) or rec          # 5.24.2 (run 11, item 31.10)
        src_, lic_ = a.source or (rec or {}).get("source"), a.license or (rec or {}).get("license")
        if not (src_ and lic_):
            raise JobError("the person's file needs --source and --license, as they gave them (ask; never invent them)", EXIT_PERSON)
        given = p
        p = _raster_out_of_zip(p)                          # 5.21.4 (run day 7, item 20): GPW's GeoTIFF arrives zipped
        prov, _ref, said = add_provenance(None, given, None, rec, src_, lic_, None, typed=bool(a.source and a.license), credit=a.credit, retrieved=a.retrieved)
        item = {"name": name, "door": "the person's file", "path": str(p.resolve()), **({"given_path": str(given.resolve())} if given != p else {}), "layer": a.layer, "sha256": sha256(p), "bytes": p.stat().st_size,
                "kind": _kind_of_file(p, a.layer), "provenance": prov, "at": now()}
        if said:
            item["findings"] = [{"id": "MAP-SRC-015", "severity": "WARN", "message": x} for x in said]
            print("\n".join(f"  WARN MAP-SRC-015: {x}" for x in said))
        if getattr(a, "serves", None):
            # 5.24.5 (run 13, item 39): --serves was taken and ignored for the person's file (compose then stopped: "no source is taken")
            item["need"] = _serve_need(job, a.serves, name)
        elif any(n["theme"] == name or n.get("asked_as") == name for n in job["needs"]):
            item["need"] = _serve_need(job, name, name)    # 5.20.1 (run day 3, item 7): the person's file named after a need is its layer
    elif a.op == "derive":
        import geo_analyze
        params = {}
        for kv in a.param or []:
            if kv.strip().startswith("{"):
                # 5.25.10 (run day 18, issue 52-6): --param '{"by": "GID_2", "agg": {"GID_5": "count"}}' gives the op's parameters at once
                try:
                    obj = json.loads(kv)
                except ValueError as ex:
                    raise JobError(f"--param holds JSON that does not read: {ex}") from None
                if not isinstance(obj, dict):
                    raise JobError("--param JSON is an object of the op's parameters")
                params.update(obj)
                continue
            if "=" not in kv:
                raise JobError(f"--param is key=value or a JSON object (got {kv})")
            k, v = kv.split("=", 1)
            # 5.25.2 (run 15, i044.5): heights.a_m=30 is the op's heights: {a_m: 30}; it was kept as a key "heights.a_m" and ignored
            *head, last = k.strip().split(".")
            tgt = params
            for h in head:
                tgt = tgt.setdefault(h, {}) if isinstance(tgt.get(h, {}), dict) else tgt
            tgt[last] = _value(v)
        # 5.20.0 (run day 1, items 1-3): the second layer is --other for every op; --param layer=FILE (or other=, mask=) naming a file is
        # read as --other, so `clip` takes the same words as the ops that name their second layer by --param
        for k in ("other", "mask", "layer"):
            v = params.get(k)
            if a.other is None and isinstance(v, str) and Path(v).expanduser().is_file():
                a.other = str(Path(v).expanduser())
                params.pop(k)
        try:
            rep = geo_analyze.analyze(a.do, a.src, a.out, other=a.other, layer=a.layer, other_layer=a.other_layer, params=params, overwrite=True, strict=not a.no_strict)
        except Exception as ex:  # noqa: BLE001 - the op's own message is the answer
            msg = str(ex).splitlines()[0][:300]
            if "needs --other" in msg:
                msg += " (gmap.py data derive NAME --op OP --in FILE --other FILE, or --param layer=FILE)"
            raise JobError(f"the op {a.do} did not run: {msg}", getattr(ex, "code", gc.EXIT_USAGE)) from None
        if rep.get("blocked") and not a.no_strict:
            # 5.21.6 (run day 8, item 22): a strict op whose output a check blocks (a GeoNames date column read back as a datetime) said only
            # "Operation not permitted" when the folder would not let the file be deleted; the BLOCK itself is the answer
            why = "; ".join(f"{f['id']}: {f['message']}" for f in rep.get("findings") or [] if f.get("severity") == "BLOCK")[:400]
            left = f" (the blocked file is still there, the folder does not allow deleting: {', '.join(rep['kept_blocked'])})" if rep.get("kept_blocked") else ""
            raise JobError(f"the op {a.do} wrote a file a check blocks, so it was not registered: {why}{left}; fix the input or pass --no-strict", gc.EXIT_LINT)
        # 5.22.0 (run day 4, items 10 and 11; run day 3, items 7 to 9): the inputs' records are found through the files they were converted from
        # (lineage.py) and the library entries they were read from; "Derived (count_in) from bg_boulder.gpkg", "as its sources" before
        # 5.24.3 (run day 12, i034.6): a terrain op's DEM is an input too; "Derived (viewshed) from OpenStreetMap" left out the elevation
        # model the visible ground was worked out on (OpenTopography's Copernicus DEM); the DEM's own record joins the parents
        dem_in = [str(params.get("dem"))] if params.get("dem") and str(params.get("dem")) != "auto" and Path(str(params.get("dem"))).expanduser().is_file() else []
        # 5.25.7 (run 16, item 48.9): append's files are inputs too
        app_in = []
        if a.do == "append":
            import glob as _glob
            for x in (params.get("files") if isinstance(params.get("files"), list) else str(params.get("files") or "").split(",")):
                x = str(x).strip()
                if x:
                    app_in += sorted(_glob.glob(str(Path(x).expanduser()))) if any(c in x for c in "*?[") else [str(Path(x).expanduser())]
            if app_in:
                params["files"] = app_in
        parents, ents_ = compose_rules.parents_of(job, [a.src, a.other] + dem_in + app_in, entry_of_cached=_entry_of_cached(job))
        # 5.25.7 (run 16, item 48.12): an input not in hand (never added to the job, read from no library entry) was taken without a word, and
        # the layer was credited to the other input alone; the source note now names it as unrecorded, and the op says how to record it
        unrec = []
        if not (getattr(a, "source", None) and not (parents or ents_)):
            unknown = [x for x in [a.src, a.other] + app_in if x and not any(compose_rules.parents_of(job, [x], entry_of_cached=_entry_of_cached(job)))]
            unrec = [f"an unrecorded file ({Path(x).name})" for x in unknown]
            if unknown:
                print(f"gmap: {', '.join(Path(x).name for x in unknown)} {'is' if len(unknown) == 1 else 'are'} not in hand (no record of where "
                      f"{'it' if len(unknown) == 1 else 'they'} came from); the source note says so. Add {'it' if len(unknown) == 1 else 'each'} "
                      "with gmap.py data add NEED --file FILE (or data file) and derive again to credit its source", file=sys.stderr)
        lic = getattr(a, "license", None) or merged_licence([d["provenance"]["license"] for d in parents] + [_entry_credit(x)[1] for x in ents_]) or "as its sources"
        from_ = derived_from(parents, ents_)
        # 5.20.0 (run day 2, item 4): each parent source named once ("from OpenStreetMap ... and OpenStreetMap ..." said one source twice)
        src = (derived_source(a.do, [d["provenance"]["source"] for d in parents] + [_entry_credit(x)[0] for x in ents_] + unrec) if (parents or ents_)
               else f"Derived ({a.do}) from {Path(a.src).name}")
        src = getattr(a, "source", None) or src            # 5.27.0 (first pass 70-41): derive took --source and dropped it
        p = Path(a.out)
        # 5.11.0 (eval HON-4): the op's record (its method note: "walk times ... modelled, not timed") goes into the layer's
        # provenance, with its parents' ops, so the source note says how the measure was made wherever the file is drawn
        ops_rec = [o for d in parents for o in ((d.get("provenance") or {}).get("ops") or [])]
        pr = rep.get("provenance") or {}
        # 5.24.0 (spec one-contract W7; audit R-10): the op, its parameters and its inputs stayed in job.json and only a method note reached
        # the layer, so the methods note never said the 200 m of a buffer; the whole step is the layer's record now
        ops_rec.append({"op": a.do, "params": dict(params), "rows_in": rep.get("features_in"), "rows_out": rep.get("features_out"),
                        "inputs": [Path(x).name for x in (a.src, a.other, *app_in) if x],
                        **({"note": str((rep.get("notes") or [""])[0])[:300]} if rep.get("notes") else {}),
                        **({"method_note": pr["method_note"]} if pr.get("method_note") else {})})
        prov = {"source": src, "license": lic, "retrieved_at": data_day(a.retrieved, parents), "ops": [o for o in ops_rec if o]}
        if from_:
            prov["derived_from"] = from_
        when = None if getattr(a, "source", None) else parents_vintage(parents, ents_)
        if when:
            prov["vintage"] = when
        att_ = a.credit or parent_attributions(parents, ents_)
        if att_:
            prov["attribution"] = att_
        item = {"name": name, "door": "op", "op": a.do, "params": params, "inputs": [str(Path(a.src).resolve())] + ([str(Path(a.other).resolve())] if a.other else [])
                + [str(Path(x).resolve()) for x in app_in],     # 5.25.13 (run 20, issue 58-20): append's files are replaced too
                "path": str(p.resolve()), "sha256": sha256(p), "bytes": p.stat().st_size if p.is_file() else 0, "kind": _kind_of_file(p),
                "provenance": prov, "report": {k: rep.get(k) for k in ("features_in", "features_out", "notes") if k in rep},
                "at": now()}
        if not parents and not ents_:
            item["auto_provenance"] = True                  # 5.20.0: worked out again when its inputs are registered
        if getattr(a, "serves", None):
            item["need"] = _serve_need(job, a.serves, name)
    elif a.op == "step":
        sp = Path(a.script).expanduser()
        if not sp.is_file():
            raise JobError(f"{a.script} is not a file here")
        ins = [Path(x) for x in a.src_many or []]
        outs, out_roles = [], []
        for x in a.out_many or []:                          # 5.5.0: --out FILE[:role]; a Windows drive letter is never a role
            head, sep, role = str(x).rpartition(":")
            if sep and role in STEP_ROLES and head:
                outs.append(Path(head))
                out_roles.append(role)
            else:
                outs.append(Path(x))
                out_roles.append(None)
        sidecars = [Path(x) for x in a.sidecar or []]
        if not outs and not sidecars:
            raise JobError("a registered step names what it writes: --out FILE[:role] [FILE ...] (drawn) and --sidecar FILE (not drawn)")
        body = sp.read_text(encoding="utf-8", errors="replace")
        libs = step_libraries(body)
        before = {str(p): sha256(p) for p in ins}
        # 5.5.0: the contract. The script gets its inputs and outputs as JSON lists in GMAP_STEP_IN, GMAP_STEP_OUT and
        # GMAP_STEP_SIDECAR (absolute paths, in the order given), so it needs no hard-coded path; anything after -- is passed on as is.
        env = {**os.environ, "GMAP_STEP_IN": json.dumps([str(p.resolve()) for p in ins]), "GMAP_STEP_OUT": json.dumps([str(p.resolve()) for p in outs]),
               "GMAP_STEP_SIDECAR": json.dumps([str(p.resolve()) for p in sidecars]), "GMAP_JOB": job["id"]}
        # 5.24.1 (run day 11, item 31): what the step writes is cleared first, so a GeoPackage left half-written by a failed run (SQLite on a
        # mounted folder: 'no such table: gpkg_contents') never stops the next run; a failed run's outputs are cleared again
        stale = [p for p in outs + sidecars if p.is_file() and str(p.resolve()) not in {str(i.resolve()) for i in ins}]
        for p in stale:
            for q in (p, p.with_name(p.name + "-journal"), p.with_name(p.name + "-wal"), p.with_name(p.name + "-shm")):
                try:
                    q.unlink()
                except OSError:
                    pass
        rc = subprocess.run([sys.executable, str(sp), *(a.rest or [])], capture_output=True, text=True, env=env)
        tail = (rc.stdout or "")[-STEP_SAID_CHARS:] + (("\n" + rc.stderr[-1200:]) if rc.returncode else "")
        if rc.returncode != 0:
            for p in outs + sidecars:
                if str(p.resolve()) in {str(i.resolve()) for i in ins}:
                    continue
                for q in (p, p.with_name(p.name + "-journal")):
                    try:
                        q.unlink()
                    except OSError:
                        pass
            print(STEP_CONTRACT)                            # 5.15.0 (R5): the contract under the script's own error
            # 5.25.7 (run 16, 48-27): the script's traceback came before the contract and the refusal named only the exit; the error's
            # last lines now close the output and the refusal names the exception itself
            err_lines = [x for x in (rc.stderr or "").strip().splitlines() if x.strip()]
            print("The script said:\n" + (tail.strip() or "(nothing)"), file=sys.stderr)
            why = err_lines[-1].strip()[:300] if err_lines else ""
            raise JobError(f"the step's script ended with exit {rc.returncode}" + (f" ({why})" if why else "") + "; nothing was registered",
                           gc.EXIT_RUNTIME)
        missing = [str(p) for p in outs + sidecars if not p.is_file()]
        if missing:
            raise JobError(f"the step did not write {', '.join(missing)}; nothing was registered")
        parents, ents_ = compose_rules.parents_of(job, ins, entry_of_cached=_entry_of_cached(job))     # 5.22.0: through lineage too
        # 5.25.17 (run 24, item 70): --source ref.x.y names a library entry; it was printed as the source, id and all, under "as its sources"
        if re.fullmatch(r"ref\.[a-z0-9_.-]+", str(a.source or "").strip()) and _entry(a.source.strip()):
            ents_ = [*ents_, *([a.source.strip()] if a.source.strip() not in ents_ else [])]
            a.source = None
        lic = a.license or merged_licence([d["provenance"]["license"] for d in parents] + [_entry_credit(x)[1] for x in ents_]) or "as its sources"
        when = parents_vintage(parents, ents_)
        if ents_ and not parents:
            parents = [{"provenance": {"source": _entry_credit(x)[0], "license": _entry_credit(x)[1]}} for x in ents_]
        src = a.source or (derived_source(name, [d["provenance"]["source"] for d in parents]) if parents else
                           ("Derived (" + name + ") from " + (", ".join(p.name for p in ins) or "the session's own script")))
        # 5.21.7 (run day 8, item 22): a step with no registered inputs that serves a need is made from that need's library entry (it fetched
        # it itself); its credit is the entry's, not "the session's own script, as its sources"
        if not parents and not a.source and not a.license and getattr(a, "serves", None):
            try:
                n_ = _need(job, a.serves)
                e_ = _entry(str(n_.get("chosen") or "")) if n_.get("chosen") else None
            except JobError:
                e_ = None
            if e_:
                pub_ = (e_.get("source") or {}).get("publisher") or e_.get("title") or e_["id"]
                src = f"Derived ({name}) from {pub_}"
                lic_ = e_.get("license") or {}
                lic = (lic_.get("id") or lic_.get("name") or lic) if isinstance(lic_, dict) else (str(lic_) or lic)
        items, said = [], []
        o_src, o_lic = list(a.out_source or []), list(a.out_license or [])
        # 5.24.5 (run 13, item 39): one --out-source / --out-license for a step with several outputs named only the first; the others read
        # "Derived (...) from <every input>" under "as its sources". One value now stands for every output
        if len(outs) > 1:
            o_src = o_src * len(outs) if len(o_src) == 1 else o_src
            o_lic = o_lic * len(outs) if len(o_lic) == 1 else o_lic
        # 5.24.0 (audit R-10): a registered step's record (its script by hash, its libraries, its inputs by hash) goes with each layer it wrote
        step_op = {"op": f"step:{name}", "params": {"script": sp.name, "libraries": libs}, "script_sha256": sha256(sp),
                   "inputs": [{"file": q.name, "sha256": before[str(q)]} for q in ins]}
        from_ = derived_from(parents, ents_)
        common = {"door": "registered step", "step": name, "script": sp.name, "script_sha256": sha256(sp), "libraries": libs,
                  "inputs": [{"path": str(q.resolve()), "sha256": before[str(q)]} for q in ins], "candidate_op": True}
        for k, p in enumerate(outs):
            kind = _kind_of_file(p)
            stems_ = [slug(q.stem, 24) for q in outs]       # 5.17.0: named after the file, not the output's index
            st_ = stems_[k] if stems_.count(stems_[k]) == 1 else f"{stems_[k]}-{k + 1}"
            nm = name if len(outs) == 1 else f"{name}-{st_}"
            prov = {"source": (o_src[k] if k < len(o_src) and o_src[k] else src), "license": (o_lic[k] if k < len(o_lic) and o_lic[k] else lic),
                    "retrieved_at": data_day(a.retrieved, parents),
                    "ops": [o for d in parents for o in ((d.get("provenance") or {}).get("ops") or [])] + [dict(step_op)],
                    **({"derived_from": from_} if from_ else {})}
            if when and not a.source and not (k < len(o_src) and o_src[k]):
                prov["vintage"] = when
            if a.credit:
                prov["attribution"] = a.credit
            elif parent_attributions(parents, ents_) and not (k < len(o_src) and o_src[k]):
                prov["attribution"] = parent_attributions(parents, ents_)
            item = {"name": nm, **common, "path": str(p.resolve()), "sha256": sha256(p), "bytes": p.stat().st_size, "kind": kind, "provenance": prov, "at": now(),
                    "layer_id": (st_ if len(outs) > 1 else slug(name, 24)).replace("-", "_"), "step_name": name}
            if not parents and not a.license and not (k < len(o_lic) and o_lic[k]):
                item["auto_provenance"] = True              # 5.20.0 (run day 2, item 6): its inputs may be registered after it
            if getattr(a, "serves", None) and k == 0:
                item["need"] = _serve_need(job, a.serves, name)    # 5.20.0 (run day 1, item 1): the step's result is the need's layer
            if out_roles[k]:
                item["role"] = out_roles[k]
            if kind is None:                                # not geodata (a stats JSON, a CSV with no geometry): kept beside the map, never a layer
                item.update(sidecar=True, draw=False)
                said.append(f"  {p.name}: kept as a sidecar, not drawn: {_why_no_geometry(p)}")
            items.append(item)
        for j, p in enumerate(sidecars):
            # 5.25.2 (run 15, i044.6): --out-source/--out-license name the sidecars too, after the drawn outputs (a step with only a sidecar
            # took no source of its own, and a terrain op that read it credited the step's input file names)
            k = len(outs) + j
            s_src = o_src[k] if k < len(o_src) and o_src[k] else (o_src[0] if not outs and len(o_src) == 1 else src)
            s_lic = o_lic[k] if k < len(o_lic) and o_lic[k] else (o_lic[0] if not outs and len(o_lic) == 1 else lic)
            items.append({"name": f"{name}-{slug(p.stem, 20)}", **common, "path": str(p.resolve()), "sha256": sha256(p), "bytes": p.stat().st_size, "kind": None,
                          "sidecar": True, "draw": False, "provenance": {"source": s_src, "license": s_lic, "retrieved_at": data_day(a.retrieved, parents),
                                                                         "ops": [dict(step_op)]}, "at": now()})
        # 5.25.13 (run 20, issue 59-12): a step run again with one more output was named differently (division-rain, then
        # division-rain-division-rain) and its first file was drawn twice; an earlier run of the same step that wrote a file it writes again is replaced
        new_paths = {i["path"] for i in items}
        job["data"] = [d for d in job["data"] if d["name"] not in {i["name"] for i in items}
                       and not (d.get("door") == "registered step" and (d.get("step_name") or d.get("step")) == name and d.get("path") in new_paths)] + items
        said += refresh_derived(job)
        log(job, "data", f"registered step {name}", libraries=libs, outputs=len(outs), sidecars=sum(1 for i in items if i.get("sidecar")))
        save(job)
        drawn = [i for i in items if not i.get("sidecar")]
        try:                                                # 5.20.0 (run day 2, item 7): a step that recurs becomes an op; say when it already is one
            import geo_ops
            k_ = step_key(name, sp.name)
            if k_ in geo_ops.OPS:
                said.append(f"  the op '{k_}' does this as a plugin step: gmap.py data derive {name} --op {k_} --in ... --out ... (geo_analyze.py ops lists its parameters)")
        except Exception:  # noqa: BLE001
            pass
        out([f"registered step '{name}':{sp.name} ({', '.join(libs) or 'no geodata library'}) wrote {len(drawn)} layer file(s) and "
             f"{len(items) - len(drawn)} sidecar(s); listed as a candidate op", *said,
             # 5.25.15 (run 22, item 64): all the script printed, to STEP_SAID_LINES lines; its last line alone hid the counts it checked
             *step_said(tail)] + next_lines("compose"))
        return gc.EXIT_OK
    else:
        raise JobError("data: plan | add | file | derive | step")
    renamed = unique_name(job, item)
    items = split_layers(item)
    job["data"] = [d for d in job["data"] if d["name"] not in {i["name"] for i in items}] + items
    if renamed:
        print(f"  {renamed}")
    for it in items:
        log(job, "data", f"{it['door']}: {it['name']}")
    again = refresh_derived(job)
    save(job)
    out([f"in hand: {it['name']} ({it['door']}), {it.get('kind') or 'kind not read'}"
         + (f", layer {it['layer']}, {it['features']:,} feature(s)" if it.get("features") is not None else f", {it.get('bytes', 0):,} bytes")
         for it in items] + again + next_lines("compose"))
    return gc.EXIT_OK


def unique_name(job: dict, item: dict) -> str | None:
    """5.24.3 (run day 12, i036.31): a file named like a layer already in hand from another file (two library files, disputed-areas and
    disputed-lines, both shortened to ref-boundary-world-disputed) replaced the first one without a word. The same file again replaces its
    layer, as before; another file gets the name with -2, -3 ... and the line that says so. -> that line, or None."""
    nm = item.get("name")
    if not nm or not item.get("path"):
        return None
    same = [d for d in job.get("data") or [] if d.get("name") == nm]
    if not same or any(str(d.get("path")) == str(item["path"]) or str(d.get("given_path")) == str(item.get("given_path") or item["path"]) for d in same):
        return None
    names = {d.get("name") for d in job.get("data") or []}
    k = 2
    while f"{nm[:29]}-{k}" in names:
        k += 1
    item["name"] = f"{nm[:29]}-{k}"
    return (f"a layer called {nm} is already in hand from {Path(str(same[0]['path'])).name}; this file is {item['name']} "
            f"(give --as NAME to name it)")


GENERIC_STEMS = {"data", "out", "output", "result", "results", "export", "download", "features", "layer", "file", "tmp", "temp", "fetch", "query",
                 "overpass", "osm", "extract"}


def add_name(a, n: dict, p: Path) -> str:
    """5.20.0 (run day 2, items 4 and 6): a fetched file is named --as NAME, else after the file (data/peaks.gpkg is `peaks`), else after the
    need. Named after the need, the summits came out as a layer called `water` (Overpass is offered under water)."""
    if getattr(a, "as_name", None):
        return slug(a.as_name, 32)
    st = slug(p.stem, 32)
    return n["theme"] if st in GENERIC_STEMS or st == slug(n["theme"], 32) or len(st) < 3 else st


def refresh_derived(job: dict) -> list[str]:
    """5.20.0 (run day 2, item 6): an op's or a step's output whose inputs were registered after it (data step before data add) said
    "license: as its sources". Its source and licence are worked out again from its inputs' records once they are in the job."""
    said = []
    for d in job["data"]:
        if not d.get("auto_provenance"):
            continue
        ins = [str(i.get("path") if isinstance(i, dict) else i) for i in d.get("inputs") or [] if (i.get("path") if isinstance(i, dict) else i)]
        # 5.22.0 (run day 3, items 7 to 9): a step that rewrote the person's file in place was its own parent by path and stayed "as its
        # sources"; the parents are found by every item's path (not the last one with it), through lineage, and in the library
        parents, ents_ = compose_rules.parents_of(job, ins, exclude=d, entry_of_cached=_entry_of_cached(job))
        if not parents and not ents_:
            continue
        pv = d.setdefault("provenance", {})
        lic = merged_licence([x["provenance"]["license"] for x in parents] + [_entry_credit(x)[1] for x in ents_])
        label = d.get("op") or d.get("step_name") or d["name"]
        pv["license"] = lic
        pv["source"] = derived_source(label, [x["provenance"]["source"] for x in parents] + [_entry_credit(x)[0] for x in ents_])
        pv["retrieved_at"] = data_day(None, parents)
        if parents_vintage(parents, ents_):
            pv.setdefault("vintage", parents_vintage(parents, ents_))
        d.pop("auto_provenance", None)
        said.append(f"  {d['name']}: source and licence from its inputs now ({lic})")
    return said


NEED_KIND = {"roads": "line", "rail": "line", "railways": "line", "rivers": "line", "transit-lines": "line", "cycleways": "line",
             "trails": "line", "power-lines": "line", "pipelines": "line", "coastline": "line"}


def split_layers(item: dict) -> list[dict]:
    """5.17.0: a GeoPackage (or another multi-layer file) given with no --layer and holding several layers is one data item per layer,
    each with its own kind and feature count (`<name>-<layer>`); a 3-layer file of points, lines and polygons was recorded as one
    "point" item, with pyogrio's "more than one layer" warning. A single-layer file, or one given with --layer, stays one item."""
    if item.get("layer") or not item.get("path"):
        return [item]
    try:
        import pyogrio
        found = [str(x[0]) for x in pyogrio.list_layers(item["path"])]
    except Exception:  # noqa: BLE001 - not a multi-layer source: as before
        return [item]
    if len(found) < 2:
        return [item]
    kinds = {lyr: _kind_of_file(Path(item["path"]), lyr) for lyr in found}
    want = NEED_KIND.get(str(item.get("need") or "").lower())
    if want and sum(1 for k in kinds.values() if k == want) >= 1:
        # 5.25.9 (run 17, item 51, issue bc): an OpenStreetMap fetch for roads (points, lines, polygons) became three layers, the stray points
        # first and drawn; a need whose things are lines (or points, or areas) keeps the layers of that kind, and the rest are said
        kept = [lyr for lyr in found if kinds[lyr] == want]
        left = [lyr for lyr in found if lyr not in kept]
        if left:
            print(f"  {item['name']}: kept the {want} layer(s) {', '.join(kept)} for the need '{item['need']}'; left out {', '.join(left)} "
                  f"(gmap.py data add {item['need']} --file {item['path']} --layer <name> takes one of them)", file=sys.stderr)
        found = kept
        if len(found) == 1:
            return [dict(item, layer=found[0], kind=want)]
    out = []
    for lyr in found:
        it = dict(item, name=f"{item['name']}-{slug(lyr, 20)}", layer=lyr)
        it["kind"] = _kind_of_file(Path(item["path"]), lyr) or item.get("kind")
        try:
            import pyogrio
            it["features"] = int(pyogrio.read_info(item["path"], layer=lyr).get("features") or 0)
        except Exception:  # noqa: BLE001
            it["features"] = None
        out.append(it)
    return out


# ---------------------------------------------------------------------------------------------------------------- compose and set
STEP_SAID_LINES, STEP_SAID_CHARS = 12, 3000      # 5.25.15: how much of a registered step's own words are printed back


def step_said(tail: str) -> list[str]:
    """What a registered step printed, as lines for the report: its last STEP_SAID_LINES, each at most 200 characters."""
    ls = [x.rstrip()[:200] for x in str(tail or "").splitlines() if x.strip()]
    more = [f"  ({len(ls) - STEP_SAID_LINES} earlier line(s) not shown)"] if len(ls) > STEP_SAID_LINES else []
    return more + ["  " + x for x in ls[-STEP_SAID_LINES:]]


STEP_CONTRACT = ("the step contract: GMAP_STEP_IN, GMAP_STEP_OUT and GMAP_STEP_SIDECAR are each a JSON list of absolute paths, in the order given: "
                 'ins = json.loads(os.environ["GMAP_STEP_IN"]); outs = json.loads(os.environ["GMAP_STEP_OUT"])')
ROLE_OF = {"point": "points", "line": "lines", "polygon": "polygons", "raster": "raster"}
BUILDING_WORDS = re.compile(r"\bbuilding(s)?\b|footprints?\b|\.building\b", re.I)
STEP_ROLES = {"points", "lines", "polygons", "raster", "choropleth", "proportional", "context", "hillshade", "heat"}


PORTRAIT_BELOW = 0.95     # 5.25.6: a box narrower than this (width over height, on the ground) goes on the portrait form of the sheet


def sheet_for_box(template: str, bbox, chosen) -> str | None:
    """5.25.6 (run 13 item 37): a square or tall box on the default landscape sheet left wide empty margins either side of the data. When
    the person named no sheet, the portrait form of the same paper is used. -> the template, or None to keep the one given."""
    import math
    if chosen or not str(template or "").endswith("-landscape"):
        return None
    try:
        w, s_, e, n = (float(v) for v in bbox[:4])
    except (TypeError, ValueError, IndexError):
        return None
    if n <= s_ or e <= w:
        return None
    aspect = (e - w) * math.cos(math.radians((n + s_) / 2)) / (n - s_)
    if aspect >= PORTRAIT_BELOW:
        return None
    turned = str(template)[: -len("-landscape")] + "-portrait"
    return turned if (gc.plugin_root() / "templates" / f"{turned}.yaml").is_file() else None


def spec_id(job: dict) -> str:
    """5.25.7 (run 16, issue 47-19): the MapSpec's id, which names the map's files and page. When the title changed after the brief (brief
    --update) the job keeps its folder, and the map is named for the title it carries (5.25.6 named them "...-under-nine" for a map of seven
    districts). A job named with --id, or made before 5.25.7, keeps its id."""
    b = job.get("brief") or {}
    if job.get("id_given") is False and b.get("title") and job_id_for(None, b) != job["id"]:
        return job_id_for(None, b)
    return job["id"]


def compose_spec(job: dict, spec_dir: Path) -> dict:
    refresh_derived(job)
    b = job["brief"]
    idoc = policy.intent_doc(b["intent"])
    sid = spec_id(job)
    spec: dict = {"mapspec_version": 1, "id": sid, "template": b["template"], "intent": b["intent"], "outcome": b["outcome"], "audience": b["audience"], "message": b["message"]}
    if b.get("region"):
        spec["region"] = b["region"]
    if b.get("bbox"):
        spec["extent"] = {"mode": "bbox", "bbox": b["bbox"]}
        turned = sheet_for_box(spec["template"], b["bbox"], (b.get("chosen") or {}).get("template"))
        if turned:
            spec["template"] = turned
        if b.get("place_name"):
            spec["extent"]["place"] = b["place_name"]
            spec["extent"].pop("place")                    # the name is for the title; the box frames the map
    if b.get("style_pack"):
        spec["style"] = {"pack": b["style_pack"]}
    title: dict = {"on": True}
    for k, key in (("title", "text"), ("subtitle", "subtitle"), ("tagline", "tagline")):
        if b.get(k):
            title[key] = b[k]
    if b.get("supplied"):
        sup = [x for x in b["supplied"] if x in ("title", "subtitle")]
        if sup:
            title["supplied"] = True if set(sup) == {"title", "subtitle"} else sup
    spec["elements"] = {"title": title, "legend": {"on": True}}
    asks = []
    for x in job.get("asks") or []:
        if not _schema_has(x["set"]):
            # 5.11.0: an ask the MapSpec has no field for (walk_bands, a note) is kept with the person's words only;
            # written as a root key it made the schema refuse the whole MapSpec (MAP-SPEC-001)
            asks.append({"set": x["set"], "words": x["words"]})
            continue
        policy._set(spec, x["set"], x["value"])
        if x["set"].startswith("elements.") and x["set"].count(".") >= 2:
            el = spec["elements"].setdefault(x["set"].split(".")[1], {})
            el.setdefault("on", True)
        asks.append({"set": x["set"], "words": x["words"]})
    if asks:
        spec["asks"] = asks
    if (idoc.get("sets") or {}).get("elements.legend.on") is False and "elements.legend.on" not in [x["set"] for x in asks]:
        spec["elements"].pop("legend", None)             # the intent turns it off; nothing is written and the intent's value applies
    dec_el = next((n for n in job["needs"] if n["theme"] == "elevation" and n.get("status") == "declined"), None)
    if dec_el is not None and (idoc.get("sets") or {}).get("terrain.on") and "terrain.on" not in [x["set"] for x in asks]:
        # 5.21.5 (run day 3 TODO, item 9): declining the elevation need left the terrain intent's relief on; the person's decline is their
        # ask for no relief, in their words
        policy._set(spec, "terrain.on", False)
        asks.append({"set": "terrain.on", "words": f"declined the elevation need: {dec_el.get('why') or 'no relief'}"})
        spec["asks"] = asks
    layers = []
    terrain_only: list[dict] = []
    sea_floor: list[dict] = []
    roles = idoc.get("roles") or {}
    used = set()
    for n in job["needs"]:
        if n.get("status") != "chosen":
            continue
        # 5.22.0 (run day 7, item 17): a step's table kept as a sidecar ("not drawn") was taken as the need's layer and drawn as points; a
        # drawable item of the need comes first, and a sidecar alone is a table, never a layer
        d = next((x for x in job["data"] if x.get("need") == n["theme"] and not x.get("sidecar")), None) or \
            next((x for x in job["data"] if x.get("need") == n["theme"]), None)
        if d is not None and d.get("sidecar") and not (_entry(n["chosen"]) or {}).get("measure"):
            used.add(d["name"])
            log(job, "compose", f"{n['theme']}: {d['name']} is a table kept beside the map (a sidecar), not a layer; join it to a layer to draw it")
            continue
        rs_name = relief_source(n["chosen"])
        if rs_name or (d and d.get("kind") == "raster" and n["theme"] == "elevation"):      # an elevation model is the map's relief, not a layer
            terrain_only.append({"source": {"type": "file", "path": _source_of(d, spec_dir)["path"]} if d else {"type": "ref", "id": n["chosen"]},
                                 **({"provenance": d["provenance"]} if d and d.get("provenance") else {})})
            policy._set(spec, "terrain.on", True)
            policy._set(spec, "terrain.source", d["path"] if d else rs_name)
            if d:
                used.add(d["name"])
                if d.get("ref"):                         # 5.5.0: the file is the library entry's, and is credited to it
                    policy._set(spec, "terrain.entry", d["ref"])
                if d.get("provenance") and d.get("door") != "library fetch":
                    policy._set(spec, "terrain.provenance", d["provenance"])
            if n["theme"] == "bathymetry":
                # 5.25.16 (run 23, item 69): a map of the sea floor was composed as grey relief with the water laid over it: the depth it was
                # asked for was nowhere on the map. The depth grid is a layer, and the relief takes in the sea floor
                policy._set(spec, "terrain.bathymetry", True)
                sea_floor.append({"id": "depth", "name": "Depth and height", "role": "raster", "source": dict(terrain_only[-1]["source"]),
                                  "raster": {"ramp": "hypsometric", "unit": "m"}, "legend": {"title": "Depth and Height"},
                                  **({"provenance": d["provenance"]} if d and d.get("provenance") else {}),
                                  "why": "compose: a map of the sea floor draws its depths, over the relief"})
                log(job, "compose", "bathymetry: the depth grid is drawn as a layer (role raster, hypsometric) over the sea floor's relief")
            continue
        if d is None and n.get("needs_computer"):
            continue
        if d is None and str(((_entry(n["chosen"]) or {}).get("delivery") or {}).get("mode")) == "user-supplied":
            # 5.25.12 (run 19, issue 55-11): a source the person brings, with no file brought, was written as a points layer the build could
            # not read; it waits for its file (gmap.py data add NEED --file)
            log(job, "compose", f"{n['theme']}: {n['chosen']} is a file the person brings and none is in hand; no layer is written for it")
            continue
        if d is None and _replaced_by_step(job, n):
            continue                                        # 5.20.0 (run day 1, item 1): a step's result is the need's layer, not the raw entry
        if d is None and _is_service_tool(n["chosen"]):
            log(job, "compose", f"{n['theme']}: {n['chosen']} is a service that makes data, not a layer; its output is drawn when added")
            continue                                        # 5.21.5 (run day 3 TODO, item 8): a REST router entry was written as a points layer
        own = drawn_by_map(n["chosen"]) if (d is None or d.get("ref") == n["chosen"]) else None
        if own and n.get("asked_as") and n.get("asked_as") in (job["brief"].get("needs_named") or []):
            # 5.19.1 (run day 2, item 6): the subject the person named is a layer (the rivers of a rivers map); 5.22.0 (run days 4 and 5, items
            # 13 and 15): every need the person named, not only the first (the chosen countries need was dropped)
            own = None
        elif own and _message_names(job, n):
            own = None                                      # 5.22.0: the river the message is about is drawn, not faint in the context (the Columbia)
        if own:                                             # 5.15.0 (R4): the ground, the context pack or the names draw this already
            serve_by_map(spec, n, own)
            if d:
                used.add(d["name"])
            continue
        # 5.21.7 (run day 8, item 22): a step's or an op's result declared as the need's layer (--serves) is drawn even when a later step
        # reads it too (the hospitals that the flow lines were drawn to were left off the map)
        if d is not None and not (d.get("door") in ("registered step", "op") and d.get("need")) and _is_input_of_later(job, d):
            used.add(d["name"])                             # 5.11.0: the fetched file fed a step or an op; its result is drawn
            _say_replaced(job, d)
            continue
        e = _entry(n["chosen"]) or {}
        if d is not None and not d.get("kind") and e.get("type") == "statistic" and isinstance(e.get("measure"), dict):
            # 5.20.0 (run day 2, item 5): the statistic fetched on the person's computer is a table: it is joined to its boundary (below),
            # never drawn as points
            layers.append({"id": slug(d["name"], 24).replace("-", "_"), "source": {"type": "ref", "id": n["chosen"]}, "provenance": d["provenance"],
                           "_table_file": _source_of(d, spec_dir)["path"]})
            used.add(d["name"])
            continue
        kind = (d or {}).get("kind") or _kind_of_entry(e)
        # 5.20.0 (run day 2, items 4 and 6): a layer is named after its data (peaks), not the need it was taken under (water)
        lid = slug((d.get("layer_id") or d["name"]) if d else n["theme"], 24).replace("-", "_")
        if lid in {x["id"] for x in layers}:
            lid = slug(n["theme"], 24).replace("-", "_")
        role_ = roles.get(kind) or ROLE_OF.get(kind) or "points"
        if kind == "polygon" and role_ == "polygons" and BUILDING_WORDS.search(" ".join(str(x or "") for x in (n.get("theme"), n.get("chosen"), e.get("title")))):
            # 5.25.11 (run 18, item 53 issue 3): a buildings need was written as role: polygons with the expansion of role: buildings
            # beside it; it is written as the person would write it
            role_ = "buildings"
        if role_ == "hillshade" and kind == "raster" and not _is_elevation(n["chosen"]):
            # 5.21.3 (run day 7, item 19): the terrain intent shades its rasters, but a raster that is not an elevation surface (ESA WorldCover's
            # classes, a forest-loss grid) is drawn as itself, under the relief; it was composed as role: hillshade
            role_ = "raster"
        ly = {"id": lid, "source": _source_of(d, spec_dir) if d else {"type": "ref", "id": n["chosen"]}, "role": role_}
        if not d and n.get("where"):
            ly["source"]["where"] = n["where"]              # 5.24.2 (run day 10, item 28): the data plan's condition, kept
        if d and compose_rules.count_style(d):
            ly.update(compose_rules.count_style(d))       # 5.22.0 (run day 4, items 10 and 11): a count over areas is a choropleth of its count
        if not d:
            v = variant_for(e, b)
            if v:
                ly["source"]["variant"] = v                  # 5.2.0: a source published one file a state, county or country names the map's own
        if d:
            ly["provenance"] = d["provenance"]
            used.add(d["name"])
        layers.append(ly)
    for d in job["data"]:
        if d["name"] in used or d.get("draw") is False:
            continue
        if d.get("path") and not d.get("ref") and not Path(d["path"]).is_file():
            # 5.24.5 (run 13, item 39): a file that was registered and then removed (the step wrote it again under another name) was still
            # written as a layer, and the build then failed on a missing file
            log(job, "compose", f"{d['name']}: its file {Path(d['path']).name} is gone; not drawn (gmap.py data registers it again)")
            continue
        if _is_input_of_later(job, d) and d["name"] not in (job.get("layer_sets") or {}) and d.get("draw") is not True:
            # 5.24.3 (run day 12, i034.7): an input the person styled (`set ... --layer` on it) or kept (`data keep`) stays on the map beside
            # the layer made from it; the light's whole viewshed was dropped once it was clipped to land, and its symbol choices with it
            if d.get("kind") and not d.get("sidecar"):
                _say_replaced(job, d)
            continue                                        # an input of a later step: the result is drawn, not the input
        twin = compose_rules.same_file_as_step(job, d)
        if twin is not None:
            # 5.22.0 (run day 3, items 7 to 9): the person's file that a step wrote again is drawn once, as the step's output
            log(job, "compose", f"{d['name']}: the same file as {twin['name']}'s output; drawn once, as {twin['name']}")
            continue
        kind = d.get("kind")
        if kind is None and not d.get("sidecar") and d.get("door") == "the person's file":
            pts = csv_points(Path(d["path"])) if d.get("path") else None
            kind = d["kind"] = ("point" if pts and pts.get("x") else _kind_of_file(Path(d["path"]))) if d.get("path") else None
            if kind is None:                                # 5.20.0 (audit A2): the person's own file is never left out in silence
                raise JobError(f"{Path(d['path']).name}: compose cannot place this file on the map (no geometry, and no longitude/latitude or WKT "
                               "columns it recognises). A table is joined to its areas: add the need its areas or its measure belong to and take the source "
                               f"(gmap.py need add THEME; gmap.py sources; gmap.py choose NEED ENTRY), then bring the table to that need: gmap.py data add NEED "
                               f"--file {Path(d['path']).name} (needs now: {', '.join(n['theme'] for n in job['needs']) or 'none'}). A table of places has its "
                               f"columns named: gmap.py data drop {d['name']}, then bring it with columns called longitude and latitude", EXIT_PERSON)
        if d.get("sidecar") or kind is None:                # 5.5.0: a file with no geometry is never a layer
            continue
        if d.get("door") == "registered step":              # its role is what it is (raster, not the intent's hillshade), unless the step said
            role = d.get("role") or ROLE_OF.get(kind) or "polygons"
        else:
            role = roles.get(kind) or ROLE_OF.get(kind) or "polygons"
        lid_ = (d.get("layer_id") or d["name"]).replace("-", "_")          # 5.17.0: a step's layer is named after its file
        taken_ = {x["id"] for x in layers}
        if lid_ in taken_:
            lid_ = d["name"].replace("-", "_")
        ly = {"id": lid_, "source": _source_of(d, spec_dir), "role": role, "provenance": d["provenance"]}
        access_style(ly, d, b)
        if compose_rules.count_style(d) and not d.get("role"):
            ly.update(compose_rules.count_style(d))       # 5.22.0 (run day 4, items 10 and 11): the derived counts were plain polygons
        layers.append(ly)
    import map_types
    for x in map_types.compose(job, layers, spec_dir):     # 5.23.0 (map-types spec section 5): the brief's map type, from its entry
        log(job, "compose", x)
    layers = plan_statistic_joins(job, spec, layers)
    for ly in [x for x in layers if x.get("_table_file")]:     # a table with no boundary to join to is not a layer
        layers.remove(ly)
        log(job, "compose", f"{ly['id']}: a table with no boundary to join it to; not drawn")
    no_value_choropleth(job, layers)
    isochrone_layers(job, layers, spec_dir)
    holder_categories(job, layers, spec_dir)
    text_categories(job, layers, spec_dir)
    compose_ask.named_number(job, layers, spec_dir)
    compose_ask.asked_category(job, layers, spec_dir)
    compose_ask.state_only(job, layers)
    compose_ask.crowded_points(job, layers, spec_dir)
    compose_ask.only_layer_leads(job, layers)
    for x in compose_rules.carry_join_provenance(job, layers, spec_dir):     # 5.22.0 (run day 7, item 17)
        log(job, "compose", x)
    # 5.24.2 (run day 10, item 28): a class count, method or palette compose itself wrote for the data (the isochrone bands as ordered
    # classes, a count as a choropleth) carried no why:, so the build put it back to auto and said "yours to choose"; the rule that wrote it
    # is now its reason
    for d in policy.layer_deviations({"layers": layers}, policy.load(), {}):
        ly = next((x for x in layers if x.get("id") == d.get("layer")), None)
        if ly is not None and d["box"] == "unexplained" and not str(ly.get("why") or "").strip():
            ly["why"] = f"compose: chosen for this data by the plugin's compose rules ({d['key'].split('.', 2)[-1]})"
    # 5.25.15 (run 22, item 64): named summits added to a map of the ground took the ground's place: the elevation it was asked for was no longer
    # drawn, only a grey relief under twelve dots. Points beside a lone elevation need, on a terrain map, are notes on it
    notes_only = (bool(layers) and str(spec.get("intent") or "") == "terrain" and all(x.get("role") == "points" for x in layers)
                  and [n["theme"] for n in job["needs"] if n.get("status") == "chosen"] == ["elevation"])
    layers[:0] = sea_floor[:1]
    # 5.25.17 (run 24, item 71): "climbs from the ice shelves to a plateau more than 3,000 metres high" was drawn as grey relief with no heights
    # to read, because the map had other layers too: a message about height draws the heights
    heights = bool(terrain_only) and compose_rules.says_height(job.get("brief") or {})
    if terrain_only and not sea_floor and (not layers or notes_only or heights):
        # 5.24.2 (run 10, item 30.11): a map of the ground alone (Hobart under the mountain) had nothing to compose ("no data yet") once its
        # elevation model became the relief; the model is drawn as the map's subject too, its heights tinted over the relief
        t0 = terrain_only[0]
        layers.insert(0, {"id": "elevation", "title": "Elevation", "role": "raster", "source": dict(t0["source"]),
                       "raster": {"ramp": "hypsometric"}, **({"provenance": t0["provenance"]} if t0.get("provenance") else {}),
                       "why": "compose: a map of the ground alone draws its elevation model as the subject, over the relief"})
        log(job, "compose", ("points beside" if notes_only else "the message is about height:" if len(layers) > 1 else "no data layer:") + " the elevation model is drawn as the map's subject (role raster, hypsometric), over the relief")
    spec["layers"] = layers
    slider_field(job, spec, spec_dir)
    widths_asked(job, spec, spec_dir)
    detail_inset(job, spec)
    meridian_asked(job, spec)
    finer_on_zoom(job, spec, spec_dir)
    # 5.24.2 (run 11, item 33.4): a swipe asked in the brief ("under a swipe") was recorded and compose wrote no webmap.compare, so the page
    # drew both layers stacked; with two data layers the first listed goes on the left and the second on the right
    words_ = " ".join(str(x.get("words") or "") for x in job.get("asks") or []) + " " + str((job.get("brief") or {}).get("message") or "")
    if (re.search(r"\bswipe\b", words_, re.I) and not (spec.get("webmap") or {}).get("compare")):
        data_ = [x for x in layers if x.get("role") not in ("context", "hillshade", "contour")]
        if len(data_) == 1:
            data_ = two_sides(job, layers, data_[0], spec_dir) or data_
        if len(data_) == 2:
            for x in spec.get("asks") or []:              # 5.27.0: the ask was done and compose still said it was not
                if isinstance(x, dict) and not _schema_has(str(x.get("set"))) and re.search(r"\bswipe\b", str(x.get("words")), re.I):
                    x["set"] = "webmap.compare"
            spec.setdefault("webmap", {})["compare"] = {"left": [data_[0]["id"]], "right": [data_[1]["id"]]}
            log(job, "compose", f"the swipe asked for: webmap.compare puts {data_[0]['id']} on the left and {data_[1]['id']} on the right")
        else:
            log(job, "compose", f"a swipe was asked for but the map has {len(data_)} data layers; name the sides with gmap.py set webmap.compare=...")
    return spec


def two_sides(job: dict, layers: list[dict], ly: dict, spec_dir: Path) -> list[dict] | None:
    """5.27.0 (first pass 68-23): a swipe asked of one layer that holds the same measure for two years (n_2020, n_2026) is the layer twice,
    one year each; compose made one layer and left both sides to the reader."""
    df = _columns_of(ly, spec_dir)
    pair = compose_rules.year_pair(df) if df is not None and not ly.get("value_field") else None
    if not pair:
        return None
    (y0, c0), (y1, c1) = pair
    base = str(ly["id"])
    second = {**json.loads(json.dumps(ly, default=str)), "id": f"{base}_{y1}"}
    area = str(ly.get("role")) in ("polygons", "choropleth")
    for x, y, c in ((ly, y0, c0), (second, y1, c1)):
        x.update(value_field=c, title=str(y), why=f"compose: the swipe the brief asks for, {c} beside its other year")
        if area:
            x["role"] = "choropleth"
        elif x.get("role") == "points":
            x["role"] = "proportional"
    layers.insert(layers.index(ly) + 1, second)
    log(job, "compose", f"layer {base} holds the same measure for {y0} and {y1} ({c0}, {c1}): drawn as two layers, one for each side of the swipe")
    return [ly, second]


def detail_inset(job: dict, spec: dict) -> None:
    """5.27.0 (first pass 47-27): a detail of a named place asked for in the brief is elements.detail over that place's own bounds, when the
    place is found and is a small part of the map; else compose says what was not done."""
    if (spec.get("elements") or {}).get("detail"):
        return
    name = compose_rules.detail_named(compose_rules.brief_words(job))
    if not name:
        return
    win = window_of(job)
    try:
        import recipe
        got = resolve_region(recipe.region_block(name), name) or {}
        bb = [float(v) for v in got.get("frame_bounds") or got.get("bounds") or []]
    except Exception:  # noqa: BLE001 - a place the gazetteer does not know: the person's box says it
        bb = []
    if len(bb) != 4 or (win and not (win[0] <= (bb[0] + bb[2]) / 2 <= win[2] and win[1] <= (bb[1] + bb[3]) / 2 <= win[3])) \
            or (win and (bb[2] - bb[0]) > 0.6 * (win[2] - win[0])):
        log(job, "compose", f"the detail of {name} the brief asks for is not drawn: its bounds were not found inside this map. Give them: gmap.py set "
                            f"elements.detail='{{\"on\": true, \"bbox\": [W, S, E, N], \"title\": \"{name}\"}}' --asked \"a detail of {name}\"")
        return
    spec.setdefault("elements", {})["detail"] = {"on": True, "bbox": [round(v, 4) for v in bb], "title": name}
    for x in spec.get("asks") or []:
        if isinstance(x, dict) and not _schema_has(str(x.get("set"))) and compose_rules.detail_named(x.get("words")):
            x["set"] = "elements.detail"
    log(job, "compose", f"a detail inset of {name} ({', '.join(f'{v:.2f}' for v in bb)}), as the brief asks (elements.detail)")


def finer_on_zoom(job: dict, spec: dict, spec_dir: Path) -> None:
    """5.27.0 (first pass 67-26): "finer areas as I zoom in" is zoom_range on the area layers, coarse to fine by how many areas each holds;
    with one area layer compose says which file is still needed."""
    wish = compose_rules.finer_wish(compose_rules.brief_words(job))
    areas = [ly for ly in spec.get("layers") or [] if ly.get("role") in ("choropleth", "polygons")]
    if not wish or not areas or any(ly.get("zoom_range") for ly in areas):
        return
    sized = sorted(((len(df), k) for k, ly in enumerate(areas) if (df := _columns_of(ly, spec_dir)) is not None))
    win = window_of(job)
    if len(sized) < 2 or not win or len({n for n, _k in sized}) < len(sized):
        log(job, "compose", f"\"{wish}\" needs two or more area layers, coarse and fine, and the map has {len(sized)} it can tell apart: bring the other one in "
                            "(gmap.py data file ...) and compose again, or set zoom_range={max: Z} and zoom_range={min: Z} on the layers yourself")
        return
    at = compose_rules.handover_zooms(float(win[2]) - float(win[0]), len(sized))
    for i, (_n, k) in enumerate(sized):
        areas[k]["zoom_range"] = {**({"min": at[i - 1]} if i else {}), **({"max": at[i]} if i < len(at) else {})}
    log(job, "compose", f"\"{wish}\": " + ", then ".join(f"{areas[k]['id']} ({n:,} areas)" for n, k in sized) + f", handing over at page zoom {', '.join(f'{z:g}' for z in at)} "
                        "(zoom_range works on a page; a print map of this MapSpec draws them all)")


def meridian_asked(job: dict, spec: dict) -> None:
    """5.27.0 (first pass 15-17): "centred on the Pacific" or "centred on 150 E" is crs.center_lon; it was kept as words that set nothing."""
    crs = spec.get("crs") or {}
    lon = compose_rules.meridian_wish(compose_rules.brief_words(job))
    if lon is None or crs.get("center_lon") is not None or crs.get("display") not in (None, "auto"):
        return
    spec["crs"] = {**crs, "center_lon": lon}
    for x in spec.get("asks") or []:
        if isinstance(x, dict) and not _schema_has(str(x.get("set"))) and compose_rules.meridian_wish(x.get("words")) is not None:
            x["set"] = "crs.center_lon"
    log(job, "compose", f"the map is centred on the meridian {lon:g}, as the brief asks (crs.center_lon)")


def _columns_of(ly: dict, spec_dir: Path):
    """A file layer's table without its shapes (a DataFrame), or None when compose cannot read it here."""
    src = ly.get("source") or {}
    if src.get("type") != "file" or not src.get("path"):
        return None
    p = Path(src["path"])
    p = p if p.is_absolute() else (spec_dir / p)
    try:
        import geopandas as gpd
        return gpd.read_file(p, **({"layer": src["layer"]} if src.get("layer") else {}), ignore_geometry=True)
    except Exception:  # noqa: BLE001 - a file compose cannot read here is left as it is
        return None


def widths_asked(job: dict, spec: dict, spec_dir: Path) -> None:
    """5.27.0 (first pass 6-11): lines asked for wider where there is more follow the one column that says how much; else compose says so."""
    wish = compose_rules.width_wish(compose_rules.brief_words(job))
    lines_ = [x for x in spec.get("layers") or [] if isinstance(x, dict) and x.get("role") == "lines"]
    if not wish or not lines_ or any(x.get("value_field") or (x.get("symbol") or {}).get("graduated") for x in lines_):
        return
    found = [(ly, cols) for ly in lines_ if (df := _columns_of(ly, spec_dir)) is not None and (cols := compose_rules.width_columns(df))]
    if len(found) == 1 and len(found[0][1]) == 1:
        ly, (col,) = found[0]
        ly.update(value_field=col, symbol={**(ly.get("symbol") or {}), "graduated": True}, why=f"compose: the brief asks for {wish}; the width follows {col}")
        ly.setdefault("legend", {}).setdefault("title", col.replace("_", " ").capitalize())
        log(job, "compose", f"layer {ly['id']}: \"{wish}\": the lines' width follows its column {col} (symbol.graduated)")
        return
    log(job, "compose", f"\"{wish}\" is not done yet: name the column the width follows: gmap.py set value_field=COLUMN symbol.graduated=true --layer {lines_[0]['id']}"
        + (f" (columns that could be it: {'; '.join(ly['id'] + ': ' + ', '.join(c) for ly, c in found)})" if found else ""))


def slider_field(job: dict, spec: dict, spec_dir: Path) -> None:
    """5.27.0 (first pass 26-46): a time slider asked in the brief was composed with webmap.time and no time_field, though the file has a
    year column: the page drew five years on top of each other. The one column of dates, years or periods is the layer's time_field; two
    or more are named for the person to pick from."""
    tm = (spec.get("webmap") or {}).get("time")
    layers = [x for x in spec.get("layers") or [] if isinstance(x, dict)]
    if not tm or (isinstance(tm, dict) and tm.get("field")) or any(x.get("time_field") for x in layers):
        return
    seen = []
    for ly in layers:
        df = None if ly.get("role") in ("raster", "hillshade", "contour") else _columns_of(ly, spec_dir)
        if df is None:
            continue
        fld, cands = compose_rules.time_field_of(df)
        seen += [f"{ly['id']}: {', '.join(cands)}"] if cands else []
        if fld:
            ly["time_field"] = fld
            log(job, "compose", f"layer {ly['id']}: the time slider runs on its column {fld} ({df[fld].dropna().astype(str).nunique()} periods)")
    if not any(x.get("time_field") for x in layers):
        log(job, "compose", "a time slider was asked for and no layer has a time_field yet, so the page would draw every period at once: gmap.py set time_field=COLUMN --layer LAYER"
            + (f" (columns that could be one: {'; '.join(seen)})" if seen else " (no column of dates, years or periods was found)"))


def _message_names(job: dict, n: dict) -> bool:
    """5.22.0 (run days 4 and 5, items 13 and 15): whether the brief's message names what a water need is (a river, a lake): then it is the
    map's subject, drawn as a layer, not faintly in the context pack."""
    if n.get("theme") != "water":
        return False
    import intent_needs
    msg = intent_needs._text(job["brief"].get("message"), job["brief"].get("title"))
    return intent_needs.names(["river", "rivers", "stream", "streams", "creek", "lake", "lakes", "canal", "canals", "reservoir", "estuary", "delta"], msg) is not None


TEXT_CLASSES_MAX = 12


HOLDER_TOOLS = ("hist_fetch",)
# 5.27.0 (first pass 26-27): the person's own realms file is one too. A file says it holds who held which ground by its columns (the
# historical-basemaps files carry SUBJECTO and BORDERPRECISION), wherever it came from; the holder's name is the first of HOLDER_NAMES it has
HOLDER_SIGNS = {"subjecto", "borderprecision", "holder", "realm", "polity", "ruler", "sovereign", "suzerain"}
HOLDER_NAMES = ("name_en", "holder", "realm", "polity", "ruler", "sovereign", "name")


ISO_MODE_WORDS = {"walk": "Walk", "foot": "Walk", "pedestrian": "Walk", "bike": "Bike", "bicycle": "Bike", "cycle": "Bike",
                  "transit": "Public transport", "public_transport": "Public transport", "car": "Car", "drive": "Car", "auto": "Car"}
ISO_OPACITY = 0.4            # 5.25.13 (run 20, 58-10): each mode's reach, see-through so the others show under it
ISO_OPACITY_STEPS = (0.4, 0.45, 0.5, 0.55, 0.6)
ISO_MODES_APART_DE = 16.0    # two modes' see-through fills at least this far apart (MAP-CART-016 asks 15)


def _iso_file(ly: dict, spec_dir: Path):
    src = ly.get("source") or {}
    if ly.get("role") not in ("polygons", None) or src.get("type") != "file" or not src.get("path"):
        return None
    p = Path(src["path"])
    p = p if p.is_absolute() else (spec_dir / p)
    try:
        import geopandas as gpd
        g = gpd.read_file(p, layer=src.get("layer")) if src.get("layer") else gpd.read_file(p)
    except Exception:  # noqa: BLE001 - a file compose cannot read here is left as it is
        return None
    if not {"minutes", "band"} <= set(g.columns) or not len(g) or g.crs is None:
        return None
    return g


def _iso_fills(n: int) -> tuple[list[str], float]:
    """The brand's categorical and status tokens for n modes, and the see-through opacity they are drawn at: the set whose mixes over the
    land stand furthest from each other under colour-vision simulation (MAP-CART-016's test) and from the water (58-14), at the lowest
    opacity from ISO_OPACITY up that keeps them ISO_MODES_APART_DE apart. Token names; with no edition tokens, the first n at ISO_OPACITY."""
    import itertools
    try:
        import colorlib as cl
        import style_dict as sd
        t = sd.brand_tokens() or {}
        land, water = t.get("land"), t.get("water")
        cand = [(f"@brand.categorical.{i}", c) for i, c in enumerate(t.get("categorical") or [])]
        cand += [(f"@brand.status.{k}", c) for k, c in (t.get("status") or {}).items() if isinstance(c, str)]
        if not (len(cand) >= n and land and water) or n > 5:
            raise ValueError("no tokens")
        best: tuple = (-1.0, [], ISO_OPACITY)
        for op in ISO_OPACITY_STEPS:
            for combo in itertools.combinations(cand, n):
                mixed = [cl.mix(land, c, op) for _n, c in combo]
                apart = min([cl.cvd_min_delta_e(x, y) for x, y in itertools.combinations(mixed, 2)] + [cl.delta_e(x, water) for x in mixed])
                if apart > best[0]:
                    best = (apart, [nm for nm, _c in combo], op)
            if best[0] >= ISO_MODES_APART_DE:
                break
        return best[1], best[2]
    except Exception:  # noqa: BLE001
        return [f"@brand.categorical.{i}" for i in range(n)], ISO_OPACITY


ISO_BANDS_OPACITY = 0.8      # 5.25.16: one travel-time layer over the ground, its bands told apart


def _wants_panels(job: dict) -> bool:
    b = job.get("brief") or {}
    return b.get("kind") == "sheet" or b.get("outcome") == "compare"


def _departures_apart(job: dict, layers: list[dict], iso: list) -> list:
    """5.27.0 (first pass 68-1): two files of one mode, each leaving at its own hour, were taken for two modes: laid over each other with the
    same words in the key. On a sheet each hour is a panel (the first is the MapSpec's layer, compose_sheet makes the others); on one map the
    key says the hour. -> the isochrone layers that stay in the MapSpec."""
    one = {}
    for x in iso:
        g = x[2]
        t = {str(v) for v in g["depart"].dropna()} if "depart" in g.columns else set()
        if len(t) == 1:
            one.setdefault(str(g["mode"].iloc[0]).lower() if "mode" in g.columns else "", []).append((next(iter(t)), x))
    for rows in one.values():
        if len({t for t, _ in rows}) < 2 or len({t for t, _ in rows}) != len(rows):
            continue
        said = compose_rules.hours_said(compose_rules.brief_words(job))
        rows.sort(key=lambda r: (said.index(compose_rules.hour_of(r[0])) if compose_rules.hour_of(r[0]) in said else len(said), r[0]))
        if _wants_panels(job) and len(rows) <= 6 and len(rows) == len(iso):
            keep = rows[0][1][1]
            job["departs"] = {"layer": keep["id"], "times": [t for t, _ in rows],
                              "sources": {t: {"source": dict(x[1]["source"]), "provenance": x[1].get("provenance")} for t, x in rows}}
            gone = [x[1] for _, x in rows[1:]]
            layers[:] = [ly for ly in layers if not any(ly is y for y in gone)]
            log(job, "compose", f"{len(rows)} files of one mode, one departure hour each ({', '.join(t for t, _ in rows)}): one panel an hour, "
                                f"the first drawn from {keep['id']}")
            return [rows[0][1]]
        for t, x in rows:
            mode = ISO_MODE_WORDS.get(str(x[2]["mode"].iloc[0]).lower(), "") if "mode" in x[2].columns else ""
            x[1].setdefault("legend", {}).setdefault("title", f"{mode or 'Reach'} leaving at {t}, within {max(float(m) for m in x[2]['minutes']):g} min")
    return iso


def isochrone_layers(job: dict, layers: list[dict], spec_dir: Path) -> None:
    """5.25.13 (run 20, issues 58-10, 58-11, 58-16): an access map of three modes' isochrones (walk, bike and public transport, each in
    10, 20 and 30 minute bands) was composed as unfilled outlines, one key row per layer, the walk drawn under the larger areas; it took hand
    set symbols. Layers of isochrone.py's bands (columns minutes and band) are now drawn largest reach first (smaller areas on top). One such
    layer is classed by its bands in order. Several are compared: each mode filled in its own brand colour, see-through, its band edges
    drawn in the same colour, and the key says how the overlaps read. A layer the person styled (classification, value_field or a fill)
    keeps its own drawing; only the order is set."""
    iso = []
    for i, ly in enumerate(layers):
        g = _iso_file(ly, spec_dir)
        if g is not None:
            try:
                area = float(g.to_crs(6933).geometry.area.sum())
            except Exception:  # noqa: BLE001
                area = 0.0
            iso.append((i, ly, g, area))
    if not iso:
        return
    slots = [i for i, *_ in iso]
    by_area = sorted(iso, key=lambda x: -x[3])
    if [x[1]["id"] for x in by_area] != [x[1]["id"] for x in iso]:
        for slot, x in zip(slots, by_area, strict=True):
            layers[slot] = x[1]
        log(job, "compose", "isochrone layers drawn largest reach first, so the smaller areas lie on top: " + ", ".join(x[1]["id"] for x in by_area))
    # 5.25.16 (run 23, item 68): a file of several departure times (isochrone.py --depart 08:00,23:00) was drawn with every time on top of the
    # others; one map shows one time, and compose_sheet makes the other panels
    job.pop("departs", None)
    by_area = _departures_apart(job, layers, by_area)
    said = compose_rules.hours_said(compose_rules.brief_words(job))
    for _, ly, g, _a in by_area:
        times = sorted({str(x) for x in g["depart"].dropna()}) if "depart" in g.columns else []
        if len(times) < 2 or ly.get("filter"):
            continue
        # 5.27.0 (first pass 68-2): the hours the person named are the ones shown; of 24 the first, midnight, was drawn, and only the log said so
        named = [t for h in said for t in times if compose_rules.hour_of(t) == h]
        show = named or times
        ly["filter"] = {"column": "depart", "in": [show[0]]}
        job["departs"] = {"layer": ly["id"], "times": show}
        log(job, "compose", f"layer {ly['id']}: {len(times)} departure times in one file; this map shows {show[0]}" +
            (f", which the brief names ({', '.join(named)})" if named else "" if 2 <= len(times) <= 6 else
             f", the first (another: gmap.py set filter=\"depart = '{times[len(times) // 3]}'\" --layer {ly['id']}; more than a sheet's 6 panels: "
             f"gmap.py make video.timelapse on an atlas by depart shows all {len(times)})"))
    styled = lambda ly: ly.get("classification") or ly.get("value_field") or (ly.get("symbol") or {}).get("fill")  # noqa: E731
    step = lambda g: (sorted({float(m) for m in g["minutes"]}) or [0.0])  # noqa: E731
    if len(by_area) == 1:
        _, ly, g, _a = by_area[0]
        if styled(ly) or g["band"].nunique() < 2:
            return
        order = list(dict.fromkeys(g.sort_values("band_index")["band"] if "band_index" in g.columns else g.sort_values("minutes")["band"]))
        # 5.25.16 (run 23, item 68): at the look's 40% the four bands were four pale tints of one another; the nearest band is the strongest
        ly["symbol"] = {"opacity": ISO_BANDS_OPACITY, "stroke": "@brand.background", "stroke_width": 0.4, **(ly.get("symbol") or {})}
        ly.update(value_field="band", classification={"method": "categorical", "order": [str(x) for x in order], "ordered": True, "strong": "first"},
                  why="compose: travel-time bands are ordered classes, nearest to farthest")
        mode = ISO_MODE_WORDS.get(str(g["mode"].iloc[0]).lower(), "") if "mode" in g.columns else ""
        ly.setdefault("legend", {}).setdefault("title", f"{mode + ' time' if mode else 'Travel time'} (min)")
        log(job, "compose", f"layer {ly['id']}: travel-time bands as ordered classes ({len(order)})")
        return
    fills, op = _iso_fills(len(by_area))
    keyed = []
    for (_, ly, g, _a), fill in zip(by_area, fills, strict=True):
        if styled(ly):
            continue
        mins = step(g)
        mode = ISO_MODE_WORDS.get(str(g["mode"].iloc[0]).lower(), str(g["mode"].iloc[0]).replace("_", " ").capitalize()) if "mode" in g.columns else str(ly["id"])
        ly["symbol"] = {"fill": fill, "opacity": op, "stroke": fill, "stroke_width": 0.6}
        ly.setdefault("legend", {}).setdefault("title", f"{mode}, within {mins[-1]:g} min")
        ly["emphasis"] = "primary"
        ly["why"] = "compose: modes compared as equals, each its own brand colour, see-through over the others"
        keyed.append((ly, mins))
    if keyed:
        top, mins = keyed[-1]
        gap = mins[1] - mins[0] if len(mins) > 1 else None
        top["legend"].setdefault("note", "Smaller areas are drawn over larger ones; where they overlap, their colours mix"
                                 + (f"; lines inside an area mark each {gap:g} minutes" if gap else ""))
        log(job, "compose", f"{len(keyed)} isochrone layers compared: one brand colour each at {op:g}, band edges as lines, "
                            "a key note on the overlaps")


def holder_categories(job: dict, layers: list[dict], spec_dir: Path) -> None:
    """5.25.13 (run 20, issue 60-8): a map of who held which ground (the reference intent's 'one colour per holder') drew the realms
    hist_fetch brought as unfilled outlines with one key row; a historical realms layer with no value of its own is drawn by its holder's
    name (name_en when the file has it, else name), one colour per realm, beside any other layer."""
    if str((job.get("brief") or {}).get("intent") or "") not in ("reference", "explore", "story"):
        return
    tool_of = {str(d.get("name") or "").replace("-", "_"): str(d.get("tool") or "") for d in job.get("data") or []}
    for ly in layers:
        if ly.get("role") not in ("polygons", "choropleth") or ly.get("value_field") or ly.get("join") or ly.get("classification"):
            continue
        fetched = tool_of.get(str(ly.get("id"))) in HOLDER_TOOLS
        src = ly.get("source") or {}
        if src.get("type") != "file" or not src.get("path"):
            continue
        p = Path(src["path"])
        p = p if p.is_absolute() else (spec_dir / p)
        try:
            import geopandas as gpd
            g = gpd.read_file(p, layer=src.get("layer")) if src.get("layer") else gpd.read_file(p)
        except Exception:  # noqa: BLE001 - a file compose cannot read here is left as it is
            continue
        by_ = {str(c).lower(): c for c in g.columns}
        if not fetched and not HOLDER_SIGNS & set(by_):
            continue
        col = next((by_[c] for c in HOLDER_NAMES if c in by_ and g[by_[c]].notna().any()), None)
        if col is None:
            continue
        k = g[col].dropna().astype(str).str.strip().nunique()
        if k < 2:
            continue
        order = list(g[col].dropna().astype(str).str.strip().value_counts().index)
        if k > TEXT_CLASSES_MAX:
            # more holders than a key can carry: those the brief names keep a colour of their own, then the largest on the ground; the rest
            # are Other (classify). Before, such a file was drawn as outlines with one key row
            told = " ".join(str((job.get("brief") or {}).get(x) or "") for x in ("message", "request")).casefold()
            order = [n for n in order if len(n) > 3 and n.casefold() in told][:TEXT_CLASSES_MAX]
            ly.update(value_field=col, classification={"method": "categorical", **({"order": order} if order else {})},
                      why=f"compose: one colour per holder, from {col} ({k} holders: " + (f"{', '.join(order)} by name, " if order else "") + "the largest, the rest as Other)")
            log(job, "compose", f"layer {ly['id']}: one colour per holder, by {col}: {k} are more than a key carries, so "
                                + (f"{', '.join(order)} (named in the brief) and " if order else "") + "the largest keep a colour and the rest are Other "
                                f"(gmap.py set classification.order=[...] --layer {ly['id']} names others)")
            continue
        ly.update(value_field=col, classification={"method": "categorical", "order": order},
                  why=f"compose: one colour per holder, from {col} ({k} realms)")
        log(job, "compose", f"layer {ly['id']}: one colour per holder, by {col} ({k} realms)")


def text_categories(job: dict, layers: list[dict], spec_dir: Path) -> None:
    """5.25.6 (run 13, item 37): a polygon layer of the person's or a step's file with no value to draw, whose one text column holds a few
    classes (land cover, zoning, status), is drawn by that column's classes. The Ely habitat polygons needed a registered step to group and
    classify them. More classes than a key can carry are said, with the group op that gathers them. Only for the map's one data layer."""
    data_ = [x for x in layers if x.get("role") not in ("context", "hillshade", "contour", "raster") and x.get("draw") is not False]
    if len(data_) != 1 or str((job.get("brief") or {}).get("intent") or "") == "choropleth":
        return                                            # a choropleth is drawn by a value the person names, not by a text column
    for ly in data_:
        if ly.get("role") not in ("polygons", "choropleth") or ly.get("value_field") or ly.get("join"):
            continue
        src = ly.get("source") or {}
        if src.get("type") != "file" or not src.get("path"):
            continue
        p = Path(src["path"])
        p = p if p.is_absolute() else (spec_dir / p)
        try:
            import geopandas as gpd
            g = gpd.read_file(p, layer=src.get("layer"), rows=20000) if src.get("layer") else gpd.read_file(p, rows=20000)
        except Exception:  # noqa: BLE001 - a file compose cannot read here is left as it is
            continue
        if g.empty:
            continue
        cands = []
        for c in g.columns:
            if c == g.geometry.name or str(g[c].dtype) not in ("object", "string", "str", "category"):
                continue
            if re.search(r"(^|_)(id|fid|uuid|guid|code|name|label|url|source|licen[cs]e|date|time)($|_)", str(c), re.I):
                continue
            vals = g[c].dropna().astype(str).str.strip()
            vals = vals[vals != ""]
            k = vals.nunique()
            if len(vals) >= 0.8 * len(g) and 2 <= k and k <= max(2, 0.5 * len(g)):
                cands.append((c, k))
        if len(cands) != 1:
            continue
        col, k = cands[0]
        if k > TEXT_CLASSES_MAX:
            log(job, "compose", f"layer {ly['id']}: its column {col} holds {k} classes, more than a key carries; gather them with the group op "
                f"(gmap.py data derive ... --op group --param field={col} ...) and draw the groups")
            continue
        order = list(g[col].dropna().astype(str).str.strip().value_counts().index)
        ly.update(role="polygons", value_field=col, classification={"method": "categorical", "order": order},
                  why=f"compose: the one text column ({col}) of the file holds {k} classes, drawn as categories")
        ly.setdefault("legend", {}).setdefault("title", col.replace("_", " ").capitalize())
        log(job, "compose", f"layer {ly['id']}: drawn by its {k} classes of {col} (categorical)")


def no_value_choropleth(job: dict, layers: list[dict]) -> None:
    """5.20.0 (run day 1, item 1): a choropleth needs a value. A boundary the intent's polygon role made a choropleth (Costa Rica's outline on
    a protected-areas map) has none; beside another layer it is drawn as context (an outline), any other polygon layer as polygons. Alone it
    stays a choropleth, and check says to name its value_field."""
    if len(layers) < 2:
        return
    for ly in layers:
        if ly.get("role") != "choropleth" or ly.get("value_field") or ly.get("join"):
            continue
        sid = str((ly.get("source") or {}).get("id") or "")
        boundary = ".boundary." in sid or sid.startswith("ref.boundary") or str(ly.get("id", "")).startswith("boundar")
        ly["role"] = "context" if boundary else "polygons"
        log(job, "compose", f"layer {ly['id']}: no value to classify, drawn as {ly['role']} (not a choropleth)")


def _replaced_by_step(job: dict, n: dict) -> bool:
    """5.20.0 (run day 1, items 1 and 2): whether a registered step or an op made this need's layer from the library entry: one declared
    with --serves NEED, or one that read the entry's own cached file (or a file named after the entry). The raw library layer was drawn
    beside the step's result before."""
    eid = str(n.get("chosen") or "")
    tail = eid.rsplit(".", 1)[-1].lower()
    cached = None
    try:
        import ref_fetch
        e = ref_fetch.find_entry(eid)
        cp = ref_fetch.cached_path(e) if e else None
        cached = str(cp.resolve()) if cp else None
    except Exception:  # noqa: BLE001
        pass
    for x in job["data"]:
        if x.get("door") not in ("registered step", "op"):
            continue
        if x.get("need") == n["theme"]:
            return True
        for i in x.get("inputs") or []:
            ip = str(i.get("path") if isinstance(i, dict) else i)
            stem = Path(ip).stem.lower()
            # 5.25.16 (run 23, item 67): a cached library file names its own entry; "cb500k" in the metro areas' file stood for the block groups
            named = stem.split("__")[0] == eid.lower() if stem.startswith("ref.") else (len(tail) >= 4 and tail in stem)
            if (cached and str(Path(ip).resolve()) == cached) or named:
                return True
    # 5.22.0 (run day 8, item 22; run day 4, items 10 and 11): a result made from the entry through a converted file, or credited to its
    # publisher (the towns derived from GeoNames are the places), stands for it; the library places were drawn beside the derived towns
    e_ = _entry(eid) or {"id": eid}
    hit = compose_rules.derived_from_entry(job, n, e_, _kind_of_entry(e_), cached)
    if hit is not None:
        log(job, "compose", f"{n['theme']}: {hit['name']} was made from {eid}; the library layer is not drawn beside it")
        return True
    return False


STAT_LEVELS = (("block-group", "block group"), ("tract", "tract"), ("county", "county"), ("state", "state"),
               ("school-unified", "school district (unified)"), ("school-elementary", "school district (elementary)"),
               ("school-secondary", "school district (secondary)"), ("cousub", "county subdivision"), ("puma", "puma"), ("zcta", "zcta"), ("cbsa", "cbsa"))
STAT_TOOLS = ("census_query", "fcc_bdc")


def _vintage_credit(prov: dict) -> None:
    """5.25.12 (run 19, 56-5): an entry's credit names its default vintage ("5-Year Estimates 2020-2024"); a table fetched for another year
    (vintage 2023) is credited with its own span, so the source line and the subtitle agree."""
    v, att = str(prov.get("vintage") or ""), prov.get("attribution")
    if not (v.isdigit() and len(v) == 4 and isinstance(att, str)):
        return

    def fix(m):
        a, b = int(m.group(1)), int(m.group(2))
        return m.group(0) if b == int(v) or not 0 < b - a < 10 else f"{int(v) - (b - a)}-{v}"
    prov["attribution"] = re.sub(r"\b((?:19|20)\d\d)\s*-\s*((?:19|20)\d\d)\b", fix, att)


GEOID_LEVEL = {2: "state", 5: "county", 11: "tract", 12: "block group"}


def _table_level(path) -> str | None:
    """5.25.12 (run 19, 56-3): the level a table in hand is at, from its GEOID width (2 state, 5 county, 11 tract, 12 block group)."""
    try:
        import table_join as tj
        t = tj.read_table(Path(path))
    except Exception:  # noqa: BLE001
        return None
    col = next((c for c in t.columns if str(c).upper() in ("GEOID", "GEO_ID")), None)
    if col is None:
        return None
    w = {len(str(x).split("US")[-1]) for x in t[col].dropna().head(200)}
    return GEOID_LEVEL.get(w.pop()) if len(w) == 1 else None


def _table_columns(path) -> list[str]:
    try:
        import table_join as tj
        return [str(c) for c in tj.read_table(Path(path)).columns]
    except Exception:  # noqa: BLE001
        return []


def _boundary_level(x: dict) -> str | None:
    """A layer's boundary level: a library boundary by its id, a file brought for one by its provenance's library entry."""
    src = x.get("source") or {}
    eid = str(src.get("id")) if src.get("type") == "ref" else str((x.get("provenance") or {}).get("library_entry") or "")
    return _level_of(eid) if eid.startswith("ref.boundary.") else None


def _level_of(eid: str) -> str | None:
    return next((lv for k, lv in STAT_LEVELS if f".{k}." in f"{eid}."), None)


GEOID20_LEVELS = ("puma", "zcta")           # 5.25.16: the boundary files of these levels name their code GEOID20
LEVEL_ORDER = ("block group", "tract", "zcta", "county subdivision", "puma", "place", "county", "cbsa", "state")     # finest first


def asked_measure(job: dict, e: dict) -> dict | None:
    """5.25.16 (run 23, item 67): the any-table ACS entry names no measure, so a "median age" need was written as a points layer with no table,
    beside the towns with no value. The need's own words name the measure (census_query.MEASURES), or nothing does."""
    import census_query as cq
    n = next((x for x in job.get("needs") or [] if x.get("chosen") == e.get("id")), None)
    words = " ".join(str(x) for x in ((n or {}).get("asked_as"), *((n or {}).get("also_asked_as") or [])) if x)
    return cq.measure_named(words) or cq.measure_named(str((job.get("brief") or {}).get("title") or ""))


def _job_state(job: dict) -> str | None:
    """The two-letter US state the map is in (us-az), from the job's library geography; None for a national or non-US map."""
    g = str(job.get("geography") or "").lower()
    return g.split("-", 1)[1].upper() if g.startswith("us-") and len(g) == 5 else None


def plan_statistic_joins(job: dict, spec: dict, layers: list[dict]) -> list[dict]:
    """5.20.0 (audit A1): a library statistic (an ACS table, the FCC BDC summary) is a table, not a layer: it is joined to the boundary it pairs
    with at that boundary's level, its measure (`measure:` in the entry) is the value drawn, the classes are chosen from the data (`auto`), and
    the legend title is the measure's name. Before, compose wrote the table as points and the boundary as a choropleth with no value, and the
    draft BLOCKed. The boundary is the one the job chose; with none chosen, the entry's first pair at county level. A US state map's boundary
    keeps that state's areas only. Says what it did in the job's log."""
    out = list(layers)
    for ly in list(out):
        src = ly.get("source") or {}
        if src.get("type") != "ref":
            continue
        e = _entry(src.get("id")) or {}
        m = compose_ask.entry_measure(job, e) if e.get("type") == "statistic" else None
        tool = (e.get("delivery") or {}).get("tool")
        if e.get("type") == "statistic" and tool == "census_query" and not m:
            m = asked_measure(job, e)
            if m is None and not ly.get("_table_file"):
                out.remove(ly)
                log(job, "compose", f"{e['id']}: any ACS table, and the need names no measure compose knows; no layer is written for it. Write the join on "
                                    "the boundary layer: join: {table: {library: " + e["id"] + ", params: {variables: B01002_001E, level: ..., in: state:NN}}, "
                                    "left: GEOID, right: GEOID, columns: [...]} and its value_field")
                continue
        if e.get("type") != "statistic" or not m or tool not in STAT_TOOLS:
            continue
        pairs = [str(x) for x in e.get("pairs_with") or []]
        # 5.25.12 (run 19, 56-3): a table in hand is joined to the boundary at its own level (tract GEOIDs to the tracts the job brought as a
        # file), not to the first library boundary (the county outline): the join matched nothing and the map drew counties
        want = _table_level(ly["_table_file"]) if ly.get("_table_file") else None
        cands = [x for x in out if x is not ly and _boundary_level(x)
                 and ((x.get("source") or {}).get("type") != "ref" or str(x["source"]["id"]) in pairs or str(x["source"]["id"]).startswith("ref.boundary.us."))]
        bnd = next((x for x in cands if want and _boundary_level(x) == want), None)
        if bnd is None:
            # 5.25.16 (run 23, item 67): with towns and metro areas both chosen the first one took the table; the finer areas are the picture
            refs = [x for x in cands if (x.get("source") or {}).get("type") == "ref"]
            bnd = min(refs, key=lambda x: LEVEL_ORDER.index(_boundary_level(x)) if _boundary_level(x) in LEVEL_ORDER else len(LEVEL_ORDER), default=None)
        if bnd is None:
            pid = next((x for x in pairs if ".county." in x), pairs[0] if pairs else None)
            if not pid:
                continue
            bnd = {"id": "areas", "source": {"type": "ref", "id": pid}}
            out.insert(out.index(ly), bnd)
        level = _boundary_level(bnd) or "county"
        st = _job_state(job)
        if tool == "census_query":
            import census_query as cq
            params = {"level": level, **({"in": f"state:{cq.fips(st)}"} if st and level not in cq.NATIONAL_LEVELS else {}),
                      **({"variables": list(m["variables"])} if m.get("variables") else {})}
        else:
            params = {"geography": level, **({"state": st} if st else {})}
        table = ly["_table_file"] if ly.get("_table_file") else {"library": e["id"], "params": params}
        if m.get("derive") and isinstance(table, dict):
            table["derive"] = dict(m["derive"])
        elif m.get("derive") and m["field"] not in _table_columns(table):
            # 5.25.12 (run 19, 56-4): the table in hand lacks the measure; it is derived from the table's own columns when the join reads
            # it (table_join.apply_spec), never named as a column the file does not hold
            table = {"path": table, "derive": dict(m["derive"])}
        if st and "where" not in bnd["source"] and bnd["source"].get("type") == "ref":
            import census_query as cq
            if level == "puma":
                bnd["source"]["where"] = f"STATEFP20 = '{cq.fips(st)}'"
            elif level not in cq.NATIONAL_LEVELS:
                bnd["source"]["where"] = f"STATEFP = '{cq.fips(st)}'"            # the state's own areas, not the country's
        unit = str(m.get("unit") or "")
        bnd.update({"name": m["label"], "role": "choropleth", "value_field": m["field"],
                    "join": {"table": table, "left": "GEOID20" if level in GEOID20_LEVELS else "GEOID", "right": str(m.get("key") or "GEOID"), "columns": [m["field"]]},
                    "classification": {"method": "auto"},
                    "legend": {"title": m["label"] + (f" ({unit})" if unit and unit not in ("share",) else "")}})
        if ly.get("_table_file") and ly.get("provenance"):
            bnd["join"]["provenance"] = ly["provenance"]     # 5.20.0: the table in hand is credited as it came in
        out.remove(ly)
        at = LEVEL_ORDER.index(level) if level in LEVEL_ORDER else -1
        for x in [y for y in out if y is not bnd and not y.get("value_field") and not y.get("join") and _boundary_level(y) in LEVEL_ORDER[at + 1:]]:
            # 5.25.16 (run 23, item 67): the metro areas chosen beside the towns were drawn under the towns' fills, where nothing of them showed
            out.remove(x)
            out.insert(out.index(bnd) + 1, x)
            words = {"cbsa": "Metro or Micro Area", "county": "County", "state": "State", "puma": "PUMA", "place": "Place"}.get(str(_boundary_level(x)), "Boundary")
            x.update({"role": "lines", "name": words, "symbol": {"color": "@brand.categorical.5", "width": 0.7}, "legend": {"title": "Boundaries", "label": words}})
        log(job, "compose", f"{e['id']} joined to {bnd['source'].get('id') or bnd['id']} at {level} level: {m['field']} drawn as a choropleth, classes auto")
    return out


def drawn_by_map(entry_id) -> str | None:
    """5.15.0 (R4): 'ground', 'context' or 'names' when the map draws this library entry by itself (map_plan.MAP_OWN_REFS), else None."""
    try:
        import map_plan as mp
    except Exception:  # noqa: BLE001
        return None
    eid = str(entry_id or "")
    return mp.MAP_OWN_REFS.get(eid if eid.startswith("ref.") else f"ref.{eid}")


def serve_by_map(spec: dict, need: dict, own: str) -> None:
    """A need the map serves by itself: no layer; the names or the context pack turned on where that is what draws it, and said."""
    import map_plan as mp
    eid = str(need["chosen"]) if str(need["chosen"]).startswith("ref.") else f"ref.{need['chosen']}"
    if own == "names":
        # 5.24.2 (run day 10, item 28): names are on by default; writing names.on: true read as the person's ask, so the plugin's names were
        # drawn again over a TomTom ground that letters its own (the 5.20.0 rule leaves them off there unless asked). The need is served by
        # the default, and a names block someone switched off is turned back on.
        if (spec.get("names") or {}).get("on") is False:
            spec["names"]["on"] = True
    elif own == "context" and not (spec.get("context") or {}).get("preset"):
        pre = mp.CONTEXT_PRESET_OF.get(eid)
        if pre:
            spec.setdefault("context", {})["preset"] = pre
            # 5.21.5 (run day 7 TODO, item 20): the preset is the source chosen for the need; unexplained, the build put it back and the
            # chosen source (Natural Earth's urban areas) was not drawn
            asks = spec.setdefault("asks", [])
            if isinstance(asks, list) and not any(isinstance(x, dict) and x.get("set") == "context.preset" for x in asks):
                asks.append({"set": "context.preset", "words": f"the source chosen for the {need['theme']} need ({eid}) is drawn by the context pack"})
    spec.setdefault("_served_by_map", []).append(f"{need['theme']}: drawn by the map's own {own} ({eid}), not as a layer")


def access_style(ly: dict, d: dict, brief: dict) -> None:
    """5.12.0 (B1): a layer made by network_nearest is drawn as an access map: its band field in minute classes on one ordered ramp (strongest
    at the far end), the network's own width (symbol.width auto), and the class the message names drawn wider (map_plan)."""
    if d.get("op") != "network_nearest" or ly.get("role") not in ("lines", None):
        return
    p = d.get("params") or {}
    field = str(p.get("field") or "walk_min")
    bands = [float(x) for x in (p.get("bands") or [5, 10, 15])]
    fmt = lambda v: f"{v:g}"  # noqa: E731
    order = [f"{fmt(lo)}-{fmt(hi)} min" for lo, hi in zip([0.0] + bands[:-1], bands)] + [f"{fmt(bands[-1])}+ min"]
    ly["role"] = "lines"
    ly["value_field"] = f"{field}_band"
    ly["classification"] = {"method": "categorical", "order": order, "ordered": True, "strong": "last"}
    ly["symbol"] = {"width": "auto"}
    ly["legend"] = {"title": "Walk to the nearest (min)" if "walk" in field else "Time to the nearest (min)"}


# 5.20.0 (run day 1, item 2): ops whose result stands beside their input (the stations and their 1 km buffers): the input is still drawn
DERIVES_NEW = {"buffer", "centroid", "representative_point", "convex_hull", "concave_hull", "voronoi", "flow_lines", "viewshed", "line_of_sight",
               "sample_along", "trace_downstream"}


def _is_input_of_later(job: dict, d: dict) -> bool:
    """Whether another data item of the job (a step or an op) read this one's file and replaces it. 5.20.0 (run day 1, item 2): an op that
    makes something new beside its input (a buffer of the Metro stations) does not; the stations were left off the map."""
    # 5.22.0 (run day 4, items 10 and 11): through the files an input was converted from (lineage.py), and a count over areas keeps the
    # points it counted (compose_rules.replaced_inputs)
    return compose_rules.is_input_of(job, d, DERIVES_NEW)


def _say_replaced(job: dict, d: dict) -> None:
    """5.27.0 (first pass, Paris and Montréal): a file in hand that compose leaves out for what was made from it is named, with the way back;
    the travel times two maps were about were left off without a word."""
    by = compose_rules.replaced_by(job, d, DERIVES_NEW) or {}
    log(job, "compose", f"{d['name']}: not drawn, because {by.get('name') or 'a later step'} was made from it and takes its place "
                        f"(gmap.py data keep {d['name']} draws both)")




def _schema_has(path: str) -> bool:
    """5.11.0: whether the build reads a MapSpec key at this dotted path (layers.<key>: a layer's own)."""
    return spec_gate.known(path)


def prune_empty(d: dict, key: str) -> None:
    """5.25.9 (run 17, item 49, issue u): after an unset, take out the blocks the key leaves empty (an empty legend: {} at the top BLOCKed)."""
    parts = key.split(".")
    for n in range(len(parts) - 1, 0, -1):
        cur = d
        for part in parts[:n - 1]:
            cur = cur.get(part) if isinstance(cur, dict) else None
        if isinstance(cur, dict) and cur.get(parts[n - 1]) == {}:
            del cur[parts[n - 1]]
        else:
            break


def _is_elevation(entry_id: str) -> bool:
    """5.21.3: whether a library entry is an elevation surface (map_raster.is_dem_entry asks the terrain registry)."""
    try:
        import map_raster
        return bool(map_raster.is_dem_entry(str(entry_id)))
    except Exception:  # noqa: BLE001 - without the registry, judge by the entry id
        return ".dem." in str(entry_id) or ".relief." in str(entry_id) or "bathymetry" in str(entry_id)


def _source_of(d: dict, spec_dir: Path) -> dict:
    p = Path(d["path"])
    try:
        rel = os.path.relpath(p, spec_dir)
    except ValueError:
        rel = str(p)
    # 5.23.4 (run day 10, item 28): a file beside the job's folder (../data.gpkg) is written relative too; an absolute path from the device
    # shell (/sessions/.../mnt/...) could not be read by the data server on the person's computer (basemap_tiles), nor by the next session
    near = not rel.startswith("..") or rel.replace("\\", "/").count("../") <= 3
    s = {"type": "file", "path": rel.replace("\\", "/") if near else str(p)}
    if d.get("layer"):
        s["layer"] = d["layer"]
    pts = csv_points(p)                                      # 5.20.0 (audit A2): a site list's own columns, as the build reads them
    if pts and pts.get("x"):
        s.update({k: pts[k] for k in ("x", "y", "crs") if pts.get(k)})
    return s


# 5.27.0 (first pass 48-36): what compose draws under what: areas, then contours, then lines, then points
DRAW_RANK = {"contour": 1, "lines": 2, "points": 3, "proportional": 3, "charts": 3, "labels": 3}


def draw_rank(ly: dict) -> int:
    return DRAW_RANK.get(str(ly.get("role") or ""), 0)


def in_draw_order(layers: list[dict], kept: list[str] | None = None) -> list[dict]:
    """The layers bottom to top. Areas go under lines and lines under points, else as given. `kept` is an order a person chose: its layers
    hold it, and a layer it does not name goes above the last one of its own kind or a lower one."""
    if not kept:
        return sorted(layers, key=draw_rank)
    done = [ly for i in kept for ly in layers if ly.get("id") == i]
    for ly in sorted((x for x in layers if x.get("id") not in kept), key=draw_rank):
        at = max((k + 1 for k, x in enumerate(done) if draw_rank(x) <= draw_rank(ly)), default=0)
        done.insert(at, ly)
    return done


def cmd_order(a) -> int:
    """gmap.py order LAYER [LAYER ...]: the draw order, bottom to top; compose keeps it. Layers left out stay under the ones named."""
    job = load(a.job)
    if not job.get("spec"):
        raise JobError("there is no MapSpec yet: gmap.py compose writes it")
    path = Path(job["spec"])
    import sheet
    if sheet.is_sheet(path):
        raise JobError("a sheet draws its panels in their own order: reorder the layers in the panel's own MapSpec")
    spec = policy._norm_keys(gc.load_mapspec(path))
    ids = [ly.get("id") for ly in spec.get("layers") or []]
    named = list(dict.fromkeys(a.layers))
    miss = [x for x in named if x not in ids]
    if miss:
        raise JobError(f"no layer {', '.join(repr(x) for x in miss)} (layers, bottom to top: {', '.join(map(str, ids))})")
    job["order"] = [i for i in ids if i not in named] + named
    spec["layers"] = [next(ly for ly in spec["layers"] if ly.get("id") == i) for i in job["order"]]
    write_spec(path, spec)
    log(job, "compose", "the draw order was set", order=job["order"])
    save(job)
    out([f"drawn bottom to top: {', '.join(job['order'])}; compose keeps this order"] + precheck_lines(path))
    return gc.EXIT_OK


def write_spec(path: Path, spec: dict) -> None:
    import yaml
    path.write_text(yaml.safe_dump(gc.denormalize_roles(spec), sort_keys=False, allow_unicode=True, width=160), encoding="utf-8")


def cmd_compose(a) -> int:
    job = load(a.job)
    _one_choice_serves(job)
    open_ = [n["theme"] for n in job["needs"] if n.get("status") not in ("chosen", "declined", "served")]
    if open_:
        raise JobError(f"no source is taken for: {', '.join(open_)} (gmap.py sources, then gmap.py choose)", EXIT_PERSON)
    waiting = [e["theme"] for e in job.get("enrich") or [] if not e.get("answer")]
    if waiting:
        raise JobError(f"answer each 'also available here' line first: {', '.join(waiting)} (gmap.py need add <theme> | gmap.py need decline <theme> [<theme> ...] --why ... | gmap.py need decline offers --why ...)")
    path = Path(a.out or job.get("spec") or "map.yaml")
    if path.exists() and not a.replace and job.get("spec") != str(path.resolve()):
        raise JobError(f"{path} is already here and is not this job's MapSpec (--out names another file, --replace writes over it)")
    n_log = len(job.get("log") or [])
    spec = compose_spec(job, path.resolve().parent)
    spec["layers"] = in_draw_order(spec["layers"])
    kept_order = job.get("order")
    if path.is_file() and job.get("spec") == str(path.resolve()):      # composing again keeps the design choices already made (gmap.py set)
        try:
            old = policy._norm_keys(gc.load_mapspec(path))
            old_layers = {ly.get("id"): ly for ly in old.get("layers") or [] if isinstance(ly, dict)}
            was = _composed_before(job)
            # 5.27.0: what compose decides about a layer already there (the zooms two area layers hand over at, once the second came in) is
            # written too, unless the file had that key before and it was taken out by hand
            said_before = (was or {}).get("keys") or {}
            spec["layers"] = [{**old_layers.get(ly["id"], {}),
                               **{k: v for k, v in ly.items() if k in ("id", "source", "provenance") or ly["id"] not in old_layers
                                  or (was is not None and k not in old_layers[ly["id"]] and k not in said_before.get(ly["id"], ()))}} for ly in spec["layers"]]
            # 5.24.2 (run day 11, item 32): a layer written into the MapSpec by hand after compose (not in what compose last wrote) and the
            # extent set by hand were dropped when `data add` was followed by compose; both stay
            new_ids = {ly["id"] for ly in spec["layers"]}
            hand = [ly for i, ly in old_layers.items() if i not in new_ids and was is not None and i not in was["layers"]]
            spec["layers"] += hand
            if not kept_order and was is not None and [i for i in old_layers if i in was["layers"]] != [i for i in was["layers"] if i in old_layers]:
                kept_order = list(old_layers)                  # 5.27.0: the layers were put in another order in the file itself
            for k, v in old.items():
                if k not in spec and k not in ("layers", "asks", "terrain"):
                    spec[k] = v
                elif k == "extent" and was is not None and v != was["extent"]:
                    spec[k] = v
            for el, v in (old.get("elements") or {}).items():
                if el not in spec["elements"]:
                    spec["elements"][el] = v
            # 5.21.5 (run day 6 TODO, items 16, 18): what `gmap.py set` changed (the title, the subtitle, the extent) is the person's or
            # the builder's choice and stays when compose runs again after `data add`
            for k in job.get("set_keys") or []:
                v = policy.lookup(old, k)
                if v is not policy._MISSING:
                    policy._set(spec, k, v)
            # 5.24.3 (run day 12, i034.7): what `gmap.py set --layer` wrote on a layer stays when compose runs again
            for ly in spec["layers"]:
                for k, v in ((job.get("layer_sets") or {}).get(ly.get("id")) or {}).items():
                    policy._set(ly, k, v)
            # 5.24.0 (spec one-contract W9; audit BLD-07, media request 5): an ask written into the MapSpec by a restyle (map_restyle.py
            # --asked) is the person's word too: composing again keeps it and its value, beside the job's own asks
            have = {x.get("set") for x in spec.get("asks") or [] if isinstance(x, dict)}
            for x in old.get("asks") or []:
                if isinstance(x, dict) and x.get("set") and x["set"] not in have:
                    v = policy.lookup(old, str(x["set"]))
                    if v is not policy._MISSING:
                        policy._set(spec, str(x["set"]), v)
                    spec.setdefault("asks", []).append(x)
        except Exception:  # noqa: BLE001 - an unreadable old MapSpec is written over
            pass
    if kept_order:
        spec["layers"] = in_draw_order(spec["layers"], kept_order)
    for lid, keys in (job.get("unsets") or {}).items():    # 5.27.0 (first pass 4-45): a key taken out with set --unset came back with the next compose
        block = spec if not lid else next((x for x in spec["layers"] if x.get("id") == lid), None)
        for k in keys if block is not None else []:
            if _unset_path(block, k):
                prune_empty(block, k)
    compose_rules.carry_join_provenance(job, spec["layers"], path.resolve().parent)    # 5.22.0: a join kept from the old MapSpec too
    served = spec.pop("_served_by_map", [])
    if not spec["layers"]:
        raise JobError("the job has no data yet: gmap.py data plan says how each source comes in; gmap.py data file brings the person's own", EXIT_PERSON)
    coverage_as_cells(job, spec)
    write_spec(path, spec)
    filled = provenance_from_job(job, spec, path.resolve().parent)
    if filled:
        import yaml
        path.write_text(yaml.safe_dump(gc.denormalize_roles(spec), sort_keys=False, allow_unicode=True), encoding="utf-8")
        served = list(served) + [f"the provenance the job recorded written into {len(filled)} file layer(s) that had none: {', '.join(filled[:6])}"]
    job["spec"] = str(path.resolve())
    keep_composed(job, path)
    # 5.27.0 (first pass, 9 maps): what compose decided (a layer left out, an hour picked, a slider without a column) stood in the job's log alone
    decided = list(dict.fromkeys(str(x.get("what")) for x in (job.get("log") or [])[n_log:] if x.get("step") == "compose"))
    log(job, "compose", f"the MapSpec was written: {path.name}", layers=len(spec["layers"]))
    save(job)
    dev = policy.deviations(policy._norm_keys(spec))
    L = [f"MapSpec written: {path}  ({len(spec['layers'])} layer(s): " + ", ".join(f"{ly['id']} as {ly['role']}" for ly in spec["layers"]) + ")", f"  {dev['line']}",
         *([] if (spec.get("elements") or {}).get("title", {}).get("text") else
           ['  no title was given: the message would be drawn as the title, and cut if it is long. Write one (map-text): gmap.py set elements.title.text="..."']),
         "  not written, so the builder decides: theme, look, positions, names, context, ground, locator, scale bar, north arrow",
         *[f"  {x}" for x in served], *[f"  decided: {x}" for x in decided], *_asks_open(spec)]
    for ly in spec["layers"]:                             # 5.3.0: satellite imagery is a picture of one time; the person says which
        src = ly.get("source") or {}
        st = ((_entry(str(src.get("id"))) or {}).get("delivery") or {}).get("stac") if src.get("type") == "ref" else None
        if st and st.get("cloud_property") and not src.get("dates"):
            L.append(f"  layer {ly['id']} is satellite imagery and has no dates yet. Ask the person which season or year, then: "
                     f"gmap.py set source.dates=2024-06-01/2024-09-30 --layer {ly['id']}   (source.product: true-color | false-color | ndvi)")
    sheet_ = compose_sheet(job, spec, path.resolve())
    if sheet_:
        # 5.27.0 (first pass 68-1): a sheet of departure hours has no brief regions; compose stopped here on a KeyError
        regs_ = job["brief"].get("regions") or []
        per = f"{len(regs_)} panels, one a place" if len(regs_) > 1 else f"{len((job.get('departs') or {}).get('times') or [])} panels, one a departure time"
        L.append(f"  comparison sheet written: {sheet_}  ({per}). Build it on the road with "
                 f"gmap.py adopt {Path(sheet_).name}, then draft --as sheet; the MapSpec above is its first panel's design")
        save(job)
    out(L + precheck_lines(path.resolve()) + _once("compose") + next_lines("draft"))
    return gc.EXIT_OK


def _asks_open(spec: dict) -> list[str]:
    """5.27.0 (first pass 47-27): the person's words no setting carries yet (`--ask "note=... | with a detail of Tucson"`): said at compose, with
    what to do, because they were kept as words and nothing said that the map does not do them."""
    return [f"  not done yet: \"{x['words']}\" is kept as words and no setting carries it. Find the setting (gmap.py settings WORD ...) and write it with "
            "gmap.py set KEY=VALUE --asked \"<their words>\"" for x in spec.get("asks") or [] if isinstance(x, dict) and not _schema_has(str(x.get("set")))]


COVERAGE_RECIPE = "carrier-choice-h3"


def _cells_entry(e: dict) -> bool:
    """A library coverage entry published as polygons and read onto the H3 grid by its adapter (Arcep, ACCC, BNetzA, the FCC's hexagons)."""
    return ".coverage." in str(e.get("id")) and str((e.get("join") or {}).get("key") or "").lower() == "h3"


def coverage_as_cells(job: dict, spec: dict) -> list[str]:
    """5.24.3 (run day 12, i035.46): a library coverage layer read onto H3 by an adapter was composed as role: points over the raw file; it is
    the coverage recipe's cells layer for the brief's place (its regulator's adapter, the count of operators, discrete classes). -> ids swapped."""
    reg = (job.get("brief") or {}).get("regions") or [(job.get("brief") or {}).get("place_name") or _region_text(job)]
    swapped = []
    for i, ly in enumerate(list(spec.get("layers") or [])):
        src = ly.get("source") or {}
        if src.get("type") != "ref" or not _cells_entry(_entry(str(src.get("id"))) or {}):
            continue
        try:
            import recipe
            made_ = recipe.make(COVERAGE_RECIPE, str(reg[0]))
        except (Exception, SystemExit):  # noqa: BLE001 - no recipe for this place: the layer stays as composed
            continue
        cells = dict(made_["spec"]["layers"][0])
        cells["id"] = ly.get("id") or cells["id"]
        spec["layers"][i] = cells
        swapped.append(cells["id"])
    return swapped


def _region_text(job: dict) -> str:
    r = (job.get("brief") or {}).get("region") or {}
    return str(r.get("place") or (r.get("admin") if isinstance(r.get("admin"), str) else ",".join(r.get("admin") or [])) or "")


def compose_sheet(job: dict, spec: dict, path: Path) -> str | None:
    """5.24.3 (run day 12, i035.46): a brief that names two to six places (--region given again for each) is a comparison sheet: one panel a
    place, each with its own frame and scale (shared.extent: each), the legend shared when every panel draws the same classes. A coverage
    layer's panel is the coverage recipe made for that place (its own regulator); any other panel is the MapSpec with its region swapped.
    -> the SheetSpec's path, or None for a brief of one place."""
    b = job.get("brief") or {}
    regs = list(b.get("regions") or [])
    dep = job.get("departs") or {}
    by_time = len(regs) < 2 and 2 <= len(dep.get("times") or []) <= 6 and (b.get("kind") == "sheet" or b.get("outcome") == "compare")
    if len(regs) < 2 and not by_time:
        return None
    import yaml
    if by_time:                                       # 5.25.16 (run 23, item 68): one panel a departure time, one frame, scale and legend
        files = dep.get("sources") or {}                  # 5.27.0 (first pass 68-1): an hour a file, not an hour a filter
        panels = [{"base": path.name, "caption": f"Leaving at {t}",
                   "override": {"layers": [{"id": dep["layer"], **({"source": {**files[t]["source"], "_replace": True}, "provenance": files[t]["provenance"]} if t in files
                                                                   else {"filter": {"column": "depart", "in": [t]}})}]}}
                  for t in dep["times"]]
        return _write_sheet(job, spec, path, panels, {"extent": "union", "scale": "same", "legend": "shared", "locator": "one", "north_arrow": "one",
                                                      "scale_bar": "one", "sources": "one"})
    import recipe
    cells = any(_cells_entry(_entry(str((ly.get("source") or {}).get("id"))) or {}) for ly in spec.get("layers") or []
                if (ly.get("source") or {}).get("type") == "ref") or any((ly.get("source") or {}).get("type") == "h3" for ly in spec.get("layers") or [])
    panels = []
    for r in regs:
        if cells:
            try:
                made_ = recipe.make(COVERAGE_RECIPE, str(r))
            except (Exception, SystemExit) as ex:  # noqa: BLE001
                raise JobError(f"the coverage panel for '{r}' could not be made: {ex}") from None
            ps = made_["spec"]
            ps["audience"] = b.get("audience") or ps.get("audience")
            pf = path.with_name(f"{path.stem}-{slug(str(r), 24)}.yaml")
            pf.write_text(yaml.safe_dump(ps, sort_keys=False, allow_unicode=True), encoding="utf-8")
            panels.append({"spec": pf.name, "caption": str(r)})
        else:
            panels.append({"base": path.name, "override": {"region": recipe.region_block(str(r))}, "caption": str(r)})
    return _write_sheet(job, spec, path, panels, {"extent": "each", "scale": "each", "legend": "shared" if cells else "each", "locator": "none",
                                                  "north_arrow": "one", "scale_bar": "each", "sources": "one"})


def _write_sheet(job: dict, spec: dict, path: Path, panels: list[dict], shared: dict) -> str:
    """The SheetSpec of these panels beside the MapSpec; -> its path, also kept on the job."""
    import yaml
    b = job.get("brief") or {}
    title = ((spec.get("elements") or {}).get("title") or {}).get("text") or b.get("title") or b.get("message")
    sheet_ = {"sheet_version": 1, "id": slug(str(spec.get("id") or job["id"]) + "-sheet", 40),
              "template": b.get("template") if str(b.get("template") or "").endswith("landscape") else "tabloid-landscape",
              "title": {"text": str(title)[:120]}, "audience": b.get("audience") or "external", "message": b.get("message"),
              "arrangement": {"gap_mm": 6, "caption": "below"},
              "shared": shared,
              "panels": panels}
    sp = path.with_name(f"{path.stem}-sheet.yaml")
    sp.write_text(yaml.safe_dump(sheet_, sort_keys=False, allow_unicode=True), encoding="utf-8")
    job["sheet"] = str(sp)
    return str(sp)


def _composed_before(job: dict) -> dict | None:
    """5.24.2: {layers: ids in draw order, extent: block, keys: each layer's own} of the MapSpec as compose last wrote it, or None when there is no copy."""
    try:
        c = gc.load_yaml(job_dir(job["id"]) / "composed.yaml") or {}
    except Exception:  # noqa: BLE001
        return None
    ls = [ly for ly in c.get("layers") or [] if isinstance(ly, dict)]
    return {"layers": [ly.get("id") for ly in ls], "extent": c.get("extent"), "keys": {ly.get("id"): set(ly) for ly in ls}}


def keep_composed(job: dict, path: Path) -> None:
    """5.20.0 (audit C5): the MapSpec as compose (or adopt) left it, so each build can say what the session changed by hand since."""
    try:
        (job_dir(job["id"]) / "composed.yaml").write_text(Path(path).read_text(encoding="utf-8"), encoding="utf-8")
    except OSError:
        pass


def _flat(obj, pre: str = "") -> dict:
    if isinstance(obj, dict):
        out_: dict = {}
        for k, v in obj.items():
            out_.update(_flat(v, f"{pre}.{k}" if pre else str(k)))
        return out_
    if isinstance(obj, list) and obj and all(isinstance(x, dict) and x.get("id") for x in obj):
        out_ = {}
        for x in obj:
            out_.update(_flat({k: v for k, v in x.items() if k != "id"}, f"{pre}[{x['id']}]"))
        return out_
    return {pre: obj}


def spec_changes(job: dict) -> list[str]:
    """The keys of the MapSpec that differ from the composed one: what the session set, added or removed after compose."""
    p = job_dir(job["id"]) / "composed.yaml"
    if not p.is_file() or not job.get("spec"):
        return []
    try:
        a_, b_ = _flat(gc.load_mapspec(p) or {}), _flat(gc.load_mapspec(Path(job["spec"])) or {})
    except Exception:  # noqa: BLE001
        return []
    a_ = {k: v for k, v in a_.items() if not k.startswith(("repairs", "asks"))}     # the record of why, not a change of the map
    b_ = {k: v for k, v in b_.items() if not k.startswith(("repairs", "asks"))}
    ch = [f"~{k}" for k in sorted(a_.keys() & b_.keys()) if a_[k] != b_[k]]
    ch += [f"+{k}" for k in sorted(b_.keys() - a_.keys())] + [f"-{k}" for k in sorted(a_.keys() - b_.keys())]
    return ch


def _served_by_adopted(job: dict, spec: dict, base: Path) -> list[str]:
    """5.24.0 (audit R-20): the open needs an adopted MapSpec draws itself are served by it: a `ref` layer whose entry is on the need's
    theme, or a file layer the job registered for the need."""
    said = []
    try:
        import themes
        tdoc = themes.load()
    except Exception:  # noqa: BLE001
        tdoc = {}
    layers = [ly for ly in spec.get("layers") or [] if isinstance(ly, dict)]
    for pn in spec.get("panels") or []:                    # a SheetSpec: its panels' own MapSpecs
        try:
            sub = gc.load_mapspec(base / str(pn.get("spec"))) if isinstance(pn, dict) and pn.get("spec") else None
            layers += [ly for ly in (sub or {}).get("layers") or [] if isinstance(ly, dict)]
        except Exception:  # noqa: BLE001 - a panel that cannot be read serves nothing
            continue
    refs = {str((ly.get("source") or {}).get("id") or "").removeprefix("ref."): ly.get("id") for ly in layers if (ly.get("source") or {}).get("type") == "ref"}
    paths = {compose_rules.norm(base / str((ly.get("source") or {}).get("path"))): ly.get("id") for ly in layers
             if (ly.get("source") or {}).get("type") == "file" and (ly.get("source") or {}).get("path")}
    for n in job["needs"]:
        if n.get("status") in ("chosen", "declined", "served"):
            continue
        ents = [str(x).removeprefix("ref.") for x in ((tdoc.get("themes") or {}).get(n.get("of") or n["theme"]) or {}).get("entries") or []]
        hit = next((lid for eid, lid in refs.items() if eid in ents), None)
        if hit is None:
            hit = next((paths[compose_rules.norm(d["path"])] for d in job.get("data") or []
                        if d.get("need") == n["theme"] and d.get("path") and compose_rules.norm(d["path"]) in paths), None)
        if hit is not None:
            n.update(status="served", served_by=f"the adopted MapSpec's layer {hit}")
            said.append(f"{n['theme']}: served by the adopted MapSpec's layer {hit}")
    return said


def provenance_from_job(job: dict, spec: dict, base: Path) -> list[str]:
    """5.24.3 (run day 12, i036.42): a file layer of an adopted MapSpec with no provenance takes the one the job recorded for that file (a
    registered step's output carries its source and licence); a MapSpec edited by hand and adopted lost them and BLOCKed with MAP-LIC-001.
    -> the layer ids filled."""
    by = {}
    for d in job.get("data") or []:
        if d.get("path") and (d.get("provenance") or {}).get("source") and (d.get("provenance") or {}).get("license"):
            by[compose_rules.norm(d["path"])] = d["provenance"]
    out = []
    for ly in spec.get("layers") or []:
        if not isinstance(ly, dict) or ly.get("provenance"):
            continue
        src = ly.get("source") or {}
        if src.get("type") != "file" or not src.get("path"):
            continue
        p = Path(str(src["path"]))
        pv = by.get(compose_rules.norm(p if p.is_absolute() else base / p))
        if pv:
            ly["provenance"] = json.loads(json.dumps(pv))
            out.append(str(ly.get("id")))
    return out


def _typed_layers(job: dict, spec: dict, base: Path) -> list[str]:
    """5.24.0 (audit R-20): the file layers of an adopted MapSpec that no step of the job registered, said once: their source and licence
    are as typed in the MapSpec, not a record the road made."""
    have = {compose_rules.norm(d["path"]) for d in job.get("data") or [] if d.get("path")}
    typed = [str(ly.get("id")) for ly in spec.get("layers") or [] if isinstance(ly, dict) and (ly.get("source") or {}).get("type") == "file"
             and (ly.get("source") or {}).get("path") and compose_rules.norm(base / str(ly["source"]["path"])) not in have]
    if not typed:
        return []
    return [f"  {len(typed)} file layer(s) no step of this job registered ({', '.join(typed[:6])}{' ...' if len(typed) > 6 else ''}): their source and "
            "licence are as typed in the MapSpec (gmap.py data file NAME --path F records one with the job)"]


def cmd_adopt(a) -> int:
    """5.5.0: a MapSpec written by hand is registered with the job as it is (compose would write over it); its deviations from the
    standing rules are computed and said, like compose's."""
    job = load(a.job)
    path = Path(a.spec).expanduser()
    if not path.is_file():
        raise JobError(f"{a.spec} is not a file here")
    try:
        spec = gc.load_mapspec(path)
    except Exception as ex:  # noqa: BLE001
        raise JobError(f"{path.name} could not be read as a MapSpec: {str(ex)[:200]}") from None
    # 5.24.0 (spec one-contract W7; audit R-20): compose refuses while a need is open or an offer is unanswered and adopt had neither
    # test, so a hand-written MapSpec skipped the sources step ("sources seen 0"). The same rule holds here. A need the adopted MapSpec
    # itself draws (a `ref` layer from the need's theme, or a file the job registered for it) is served by it.
    _one_choice_serves(job)
    said_served = _served_by_adopted(job, spec if isinstance(spec, dict) else {}, path.resolve().parent)
    open_ = [n["theme"] for n in job["needs"] if n.get("status") not in ("chosen", "declined", "served")]
    if open_:
        raise JobError(f"no source is taken for: {', '.join(open_)} (gmap.py sources, then gmap.py choose; or, when this MapSpec does not need "
                       f"it: gmap.py need decline {' '.join(open_)} --why \"...\")", EXIT_PERSON)
    waiting = [e["theme"] for e in job.get("enrich") or [] if not e.get("answer")]
    if waiting:
        raise JobError(f"answer each 'also available here' line first: {', '.join(waiting)} (gmap.py need add <theme> | gmap.py need decline <theme> [<theme> ...] --why ... | gmap.py need decline offers --why ...)")
    if isinstance(spec, dict) and "sheet_version" in spec:
        # 5.20.0 (run day 2, platform item 2): a SheetSpec is adopted too, and gmap.py build builds it as a sheet with every panel's rules enforced
        if not spec.get("panels"):
            raise JobError(f"{path.name} is a SheetSpec with no panels")
        carried = carry_brief_to_sheet(job, path, spec)
        job["spec"] = str(path.resolve())
        job.setdefault("adopted", []).append({"at": now(), "spec": job["spec"], "kind": "sheet"})
        log(job, "compose", f"a SheetSpec was adopted: {path.name}", panels=len(spec["panels"]))
        save(job)
        out([f"SheetSpec adopted: {path}  ({len(spec['panels'])} panel(s)); gmap.py build builds it as a sheet, the standing rules enforced on every panel"]
            + ([f"  the brief's {' and '.join(carried)} written into it (it stated none)"] if carried else []) + next_lines("draft"))
        return gc.EXIT_OK
    if not isinstance(spec, dict) or not spec.get("layers"):
        if isinstance(spec, dict) and (spec.get("terrain") or {}).get("on"):
            # 5.24.2 (run 10, item 30.11): a map of the ground alone says how to write it
            raise JobError(f"{path.name} has no layers: a map of the ground alone draws its elevation as its one layer (layers: [{{id: elevation, "
                           "role: raster, raster: {ref: <DEM entry> or path: dem.tif, ramp: hypsometric}}]) over terrain: {on: true}; or gmap.py "
                           "compose writes it from the job's elevation source")
        raise JobError(f"{path.name} has no layers: it is not a MapSpec")
    filled = provenance_from_job(job, spec, path.resolve().parent)
    if filled:
        import yaml
        path.write_text(yaml.safe_dump(gc.denormalize_roles(spec), sort_keys=False, allow_unicode=True), encoding="utf-8")
        said_served = said_served + [f"the provenance the job recorded written into {len(filled)} file layer(s) that had none: {', '.join(filled[:6])}"]
    job["spec"] = str(path.resolve())
    keep_composed(job, path)
    job.setdefault("adopted", []).append({"at": now(), "spec": job["spec"]})
    log(job, "compose", f"a MapSpec written by hand was adopted: {path.name}", layers=len(spec["layers"]))
    save(job)
    dev = policy.deviations(policy._norm_keys(spec))
    L = [f"MapSpec adopted: {path}  ({len(spec['layers'])} layer(s): " + ", ".join(f"{ly.get('id')} as {ly.get('role')}" for ly in spec["layers"] if isinstance(ly, dict)) + ")",
         f"  {dev['line']}"] + [f"  {x}" for x in said_served] + _typed_layers(job, spec, path.resolve().parent) + lint_lines(path)
    # 5.20.0 (run day 2, item 6): adopting is compose's step done by hand; compose's own rules ("Step: compose") are not printed as next
    shown = _JOB.setdefault("rules_shown", [])
    if "compose" not in shown:
        shown.append("compose")
    out(L + next_lines("draft"))
    return gc.EXIT_OK


def _unset_path(d: dict, key: str) -> bool:
    """5.23.2: take KEY (dotted) out of a MapSpec block; True when it was there."""
    parts = key.split(".")
    cur = d
    for part in parts[:-1]:
        if not isinstance(cur, dict) or part not in cur:
            return False
        cur = cur[part]
    if isinstance(cur, dict) and parts[-1] in cur:
        del cur[parts[-1]]
        return True
    return False


_SQL_TERM = re.compile(r"""^\s*"?([A-Za-z_][\w:.-]*)"?\s*(=|==|!=|<>|>=|<=|>|<|\bin\b|\bnot in\b)\s*(.+?)\s*$""", re.I)


def _sql_value(t: str):
    t = t.strip()
    if len(t) >= 2 and t[0] == t[-1] and t[0] in "'\"":
        return t[1:-1]
    try:
        f = float(t)
        return int(f) if f.is_integer() and "." not in t else f
    except ValueError:
        return t


def sql_filter(text: str) -> list[dict]:
    """5.25.6 (run 14, item 38): a layer filter typed as a condition ("mode = 'RER'", "type in ('subway', 'tram')", "ele >= 4000",
    terms joined by AND) as the `filter:` list the MapSpec holds. OR, NOT, LIKE and != are refused with the form to use."""
    terms = re.split(r"\s+and\s+", text.strip(), flags=re.I)
    out: list[dict] = []
    for t in terms:
        if re.search(r"\s(or|like)\s|^\s*not\s", t, re.I):
            raise JobError(f"filter '{text}': only conditions joined by AND are read (column = value, column in (...), column >= number); for "
                           "OR on one column use in (...)")
        m = _SQL_TERM.match(t)
        if not m:
            raise JobError(f"filter '{text}': '{t}' is not a condition the filter reads (column = 'value', column in ('a', 'b'), column >= 4000)")
        col, op, rhs = m.group(1), m.group(2).lower(), m.group(3)
        if op in ("!=", "<>", "not in"):
            raise JobError(f"filter '{text}': a filter keeps rows; name the values to keep with in (...) instead of {op}")
        if op == "in":
            inner = rhs.strip()
            if not (inner.startswith("(") and inner.endswith(")")):
                raise JobError(f"filter '{text}': in takes a list in brackets: {col} in ('a', 'b')")
            vals = [_sql_value(x) for x in re.findall(r"""'[^']*'|"[^"]*"|[^,\s()]+""", inner[1:-1])]
            out.append({"column": col, "in": [str(v) for v in vals]})
        elif op in ("=", "=="):
            out.append({"column": col, "in": [str(_sql_value(rhs))]})
        else:
            v = _sql_value(rhs)
            if not isinstance(v, (int, float)):
                raise JobError(f"filter '{text}': {op} needs a number")
            key = "min" if op in (">=", ">") else "max"
            prev = next((f for f in out if f["column"] == col and "in" not in f), None)
            if prev is None:
                out.append({"column": col, key: v})
            else:
                prev[key] = v
    return out


def _tool_record_beside(base: Path, path) -> bool:
    """5.25.12 (run 19, issue 57-25): a file a data tool wrote, with its record beside it (a coverage's .capture.json), came through the door."""
    if not path:
        return False
    p = Path(str(path))
    p = p if p.is_absolute() else base / p
    try:
        import fetch_record
        return bool((fetch_record.read(p) or {}).get("tool"))
    except Exception:  # noqa: BLE001 - no record: not the tool's
        return False


def _check_written(path: Path, layer: str | None, written: list[tuple]) -> None:
    """5.27.0 (IN-5): the MapSpec is read again as the build reads it, and every value set is there; what is said to be set is set."""
    doc = policy._norm_keys(gc.load_mapspec(path))
    block = doc if not layer else next((ly for ly in doc.get("layers") or [] if ly.get("id") == layer), {})
    last = dict(written)
    lost = []
    for k, v in last.items():
        got = policy.lookup(block, k)
        if any(other != k and (other.startswith(k + ".") or k.startswith(other + ".")) for other in last) or (k == "role" and v == "buildings"):
            continue                                       # written in parts by the same call, or a word the reader expands
        if got is policy._MISSING or json.dumps(got, sort_keys=True, default=str) != json.dumps(v, sort_keys=True, default=str):
            lost.append(f"{(layer + '.') if layer else ''}{k} reads {'nothing' if got is policy._MISSING else policy._show(got)}")
    if lost:
        raise JobError(f"the MapSpec was written and does not hold what was set: {'; '.join(lost)}. Write it in {path.name} by hand; this is a fault of the plugin")


def cmd_set(a) -> int:
    job = load(a.job)
    if not job.get("spec"):
        raise JobError("there is no MapSpec yet: gmap.py compose writes it")
    path = Path(job["spec"])
    import sheet
    L = _set_on_sheet(job, a, path) if sheet.is_sheet(path) else _set_in(job, a, path)
    log(job, "compose", "the MapSpec was changed", keys=[kv.split("=", 1)[0] for kv in a.pairs], asked=bool(a.asked))
    save(job)
    out(L + precheck_lines(path))
    return gc.EXIT_OK


def _set_on_sheet(job: dict, a, path: Path) -> list[str]:
    """5.27.0 (first pass 68-22): `set` on an adopted sheet said "no layer 'reach' (layers: )". A key of the sheet itself (title.text,
    shared.legend, arrangement.columns) is written into the SheetSpec; any other key, and every key of a layer, into the MapSpecs its
    panels are drawn from."""
    import sheet
    import yaml
    doc = gc.load_yaml(path)
    own = set(json.loads((gc.plugin_root() / "schemas" / "sheetspec.schema.json").read_text(encoding="utf-8"))["properties"]) - {"panels", "asks", "sheet_version"}
    mine = [] if a.layer else [kv for kv in a.pairs if kv.split("=", 1)[0].strip().split(".")[0] in own]
    theirs = [kv for kv in a.pairs if kv not in mine]
    L = []
    if mine:
        for kv in mine:
            key, eq, raw = kv.partition("=")
            key = key.strip()
            if getattr(a, "unset", False) or not eq or raw.strip().lower() in ("null", "~"):
                L.append(f"{key}: taken out of the sheet" if _unset_path(doc, key) else f"  note: {key} is not set in this sheet")
                continue
            val = _value(raw.strip())
            policy._set(doc, key, val)
            if a.asked:
                doc["asks"] = [x for x in doc.get("asks") or [] if not (isinstance(x, dict) and x.get("set") == key)] + [{"set": key, "words": a.asked.strip()}]
            L.append(f"{key} = {policy._show(val) if not isinstance(val, (dict, list)) else json.dumps(val)}  (the sheet)" + (f"  (asked: \"{a.asked.strip()}\")" if a.asked else ""))
        new = path.with_name(path.name + ".new")
        new.write_text(yaml.safe_dump(doc, sort_keys=False, allow_unicode=True, width=160), encoding="utf-8")
        try:
            sheet.load(new)
        except sheet.SheetError as ex:
            raise JobError(f"{ex}; nothing was written") from None
        finally:
            new.unlink()
        path.write_text(yaml.safe_dump(doc, sort_keys=False, allow_unicode=True, width=160), encoding="utf-8")
    if theirs:
        files: dict[Path, list[int]] = {}
        for k, p in enumerate(doc.get("panels") or []):
            f = path.parent / str(p.get("spec") or p.get("base") or "")
            if f.is_file():
                files.setdefault(f, []).append(k + 1)
        ids = {f: [ly.get("id") for ly in gc.load_mapspec(f).get("layers") or []] for f in files}
        take = [f for f in files if not a.layer or a.layer in ids[f]]
        if not take:
            raise JobError(f"no layer '{a.layer}' in the sheet's panels (" + "; ".join(f"{f.name}: {', '.join(str(i) for i in ids[f])}" for f in files) + ")")
        for f in take:
            sub = argparse.Namespace(**{**vars(a), "pairs": theirs})
            L += [f"{f.name} (panel {', '.join(str(k) for k in files[f])}):"] + ["  " + x for x in _set_in(job, sub, f)]
        for k, p in enumerate(doc.get("panels") or []):   # what a panel changes for itself still wins there
            over = p.get("override") or {}
            block = over if not a.layer else next((ly for ly in over.get("layers") or [] if ly.get("id") == a.layer), {})
            held = [kv.split("=", 1)[0].strip() for kv in theirs if policy.lookup(block, kv.split("=", 1)[0].strip()) is not policy._MISSING]
            if held:
                L.append(f"  note: panel {k + 1} has its own {', '.join(held)} (its override in {path.name}), which it keeps")
    return L


def _set_in(job: dict, a, path: Path) -> list[str]:
    """KEY=VALUE written into one MapSpec; -> what to say."""
    spec = policy._norm_keys(gc.load_mapspec(path))
    if not a.layer:
        # 5.27.0 (first pass 5-20): `set layers.areas.source.id=...`, the name every finding and set_by use, ended in a traceback, and
        # `set areas.symbol.fill=none` was "not a MapSpec field"; both are the layer's own key
        ids = {str(ly.get("id")) for ly in spec.get("layers") or [] if isinstance(ly, dict)}
        theirs: dict[str, list[str]] = {}
        for kv in a.pairs:
            parts = kv.partition("=")[0].strip().split(".")
            head = parts[1:] if parts[0] == "layers" else parts
            if len(head) > 1 and head[0] in ids and (parts[0] == "layers" or not _schema_has(parts[0])):
                theirs.setdefault(head[0], []).append(kv.strip().split(f"{head[0]}.", 1)[1])
            elif parts[0] == "layers":
                raise JobError(f"{'.'.join(parts)}: name one layer and its key: gmap.py set KEY=VALUE --layer ID (layers: {', '.join(sorted(ids))}); nothing was written")
        if theirs:
            L = []
            for lid, pairs in theirs.items():
                L += _set_in(job, argparse.Namespace(**{**vars(a), "layer": lid, "pairs": pairs}), path)[:-1]
            rest = [kv for kv in a.pairs if (h := kv.partition("=")[0].strip().split("."))[0] != "layers" and not (h[0] in theirs and len(h) > 1 and not _schema_has(h[0]))]
            if rest:
                return L + _set_in(job, argparse.Namespace(**{**vars(a), "pairs": rest}), path)
            return L + [f"  {policy.deviations(policy._norm_keys(gc.load_mapspec(path)))['line']}"]
    L = []
    written: list[tuple] = []
    target = spec
    if a.layer:
        target = next((ly for ly in spec.get("layers") or [] if ly.get("id") == a.layer), None)
        if target is None:
            raise JobError(f"no layer '{a.layer}' (layers: {', '.join(ly.get('id') for ly in spec.get('layers') or [])})")
    for kv in a.pairs:
        # 5.25.10 (run day 18, issues 52-20 and 53-10): `set highlight=null` and `set webmap.compare=null` were refused or written as text;
        # a null value takes the key out, as --unset does
        # 5.27.0: `none` is a value where the key takes it (symbol.fill, symbol.shape, names.places): five maps asked for an outline or for
        # names without marks and were told that the key was already at its default
        k_, _, v_ = kv.partition("=")
        nulled = v_.strip().lower() in ("null", "~") or (v_.strip().lower() == "none" and "none" not in spec_gate.words(k_.strip(), bool(a.layer)))
        if getattr(a, "unset", False) or nulled:
            # 5.23.2 (run day 9, item 27): a key written by mistake could not be taken out ({"__delete__": true} was written as a value)
            key = kv.split("=", 1)[0].strip()
            if _unset_path(target, key):
                prune_empty(target, key)
                full = f"layers.{a.layer}.{key}" if a.layer else key
                spec["set_by"] = {k: v for k, v in (spec.get("set_by") or {}).items() if k != full and not k.startswith(full + ".")}
                if not spec["set_by"]:
                    spec.pop("set_by")
                L.append(f"{(a.layer + '.') if a.layer else ''}{key}: taken out")
                if not a.layer:
                    job["set_keys"] = [k for k in job.get("set_keys") or [] if k != key]
                else:
                    ((job.get("layer_sets") or {}).get(a.layer) or {}).pop(key, None)
                rows = job.setdefault("unsets", {}).setdefault(a.layer or "", [])
                rows[:] = [k for k in rows if k != key] + [key]
            elif _schema_has(key if not a.layer else f"layers.{key}"):
                # 5.25.12 (run 19, issue 55-28): a grade lever at its default (context.preset) read as a key the MapSpec does not take
                try:
                    dflt = policy.default_of(key) if not a.layer else None
                except Exception:  # noqa: BLE001
                    dflt = None
                L.append(f"  note: {(a.layer + '.') if a.layer else ''}{key} is not set in this MapSpec, so it is already at its default"
                         + (f" ({dflt})" if dflt not in (None, "") else "") + "; set it to a value to change it")
            else:
                L.append(f"  note: {(a.layer + '.') if a.layer else ''}{key} is not a MapSpec field")
            continue
        if "=" not in kv:
            raise JobError(f"set takes KEY=VALUE (got {kv})")
        key, raw = kv.split("=", 1)
        key, val = key.strip(), _value(raw.strip())
        if (key == "filter" or key.endswith(".filter")) and isinstance(val, str):
            # 5.25.6 (run 14, item 38): `set filter="mode = 'RER'"` failed the schema (MAP-SPEC-001); a simple SQL-like condition is
            # written as the filter list the build reads
            val = sql_filter(val)
        val = spec_gate.settle(key, val, layer=bool(a.layer))
        d = None if a.layer else policy.deviates(key, val, spec)     # 5.24.0 (spec one-contract W4; audits PS-02, PS-07): a page's spellings and the switches too
        # 5.27.0 (IN-2, IN-3): one gate says what a MapSpec takes, in the words every other door uses
        refused = spec_gate.refusal(key, val, layer=bool(a.layer))
        if refused and a.layer and "label" in key.lower() and spec_gate.unknown_key(key, True):
            refused += compose_ask.labels_hint(a.layer, val)
        if refused:
            raise JobError(f"{refused}; nothing was written")
        if getattr(a, "repair", None):                    # 5.20.0 (the quality contract): a repair of a map below the floor
            full = f"layers.{a.layer}.{key}" if a.layer else key
            lever = f"layers.{key}" if a.layer else key
            # 5.24.0 (spec one-contract W2; audit RUB-02, RUB-03): refused unless the last grade put the criterion below the floor and the key
            # is one of its free levers (a block lever takes its sub-keys); with no verdict every key used to pass
            _repair_check(job, a.repair, lever, full)
            why = policy.held(lever, spec, job["brief"].get("supplied") or [], value=val)
            if why:
                raise JobError(f"{lever} is held ({why}); a repair never changes what the person asked for or wrote", EXIT_PERSON)
            reps = spec.setdefault("repairs", [])
            reps[:] = [r for r in reps if r.get("set") != full] + [{"set": full, "criterion": a.repair.strip().upper()}]
            job.setdefault("quality", {}).setdefault("pending", []).append({"criterion": a.repair.strip().upper(), "lever": full, "value": val, "at": now()})
            L.append(f"{full} = {policy._show(val) if not isinstance(val, (dict, list)) else json.dumps(val)}  (repair of {a.repair.strip().upper()})")
            policy._set(target, key, val)
            continue
        if d is not None:                                  # policy.deviates already said whether this value deviates (the intent's value does not)
            if not a.asked:
                raise JobError(f"{key} is a standing default ({d['says']}). Change it only on the person's word: gmap.py set {key}={raw} --asked \"<their words>\"", EXIT_PERSON)
            asks = spec.setdefault("asks", [])
            if isinstance(asks, list):
                asks[:] = [x for x in asks if not (isinstance(x, dict) and x.get("set") == key)] + [{"set": key, "words": a.asked.strip()}]
            job["asks"] = [x for x in job.get("asks") or [] if x["set"] != key] + [{"set": key, "value": val, "words": a.asked.strip()}]
            L.append(f"{key} = {policy._show(val)}  (asked: \"{a.asked.strip()}\")")
        elif a.asked and not a.layer:
            # 5.27.0 (first pass 15-19): `set extent=... --asked "with the Pacific in the middle"` dropped the words, because the extent has no
            # standing default; the person's words are kept with whatever they were about
            asks = spec.setdefault("asks", [])
            if isinstance(asks, list):
                asks[:] = [x for x in asks if not (isinstance(x, dict) and x.get("set") == key)] + [{"set": key, "words": a.asked.strip()}]
            job["asks"] = [x for x in job.get("asks") or [] if x["set"] != key] + [{"set": key, "value": val, "words": a.asked.strip()}]
            L.append(f"{key} = {policy._show(val) if not isinstance(val, (dict, list)) else json.dumps(val)}  (asked: \"{a.asked.strip()}\")")
        elif a.asked and a.layer:
            # 5.25.14 (run 21, item 61): `set --layer L classification.method=quantile --asked "..."` dropped the person's words (a layer
            # key is never a standing default here), so the build put the layer's default back as unexplained (MAP-POL-001); the words are
            # kept under layers.<id>.<key>, the name policy.layer_deviations reads
            full = f"layers.{a.layer}.{key}"
            asks = spec.setdefault("asks", [])
            if isinstance(asks, list):
                asks[:] = [x for x in asks if not (isinstance(x, dict) and x.get("set") == full)] + [{"set": full, "words": a.asked.strip()}]
            job["asks"] = [x for x in job.get("asks") or [] if x["set"] != full] + [{"set": full, "value": val, "words": a.asked.strip()}]
            L.append(f"{a.layer}.{key} = {policy._show(val) if not isinstance(val, (dict, list)) else json.dumps(val)}  (asked: \"{a.asked.strip()}\")")
        else:
            L.append(f"{(a.layer + '.') if a.layer else ''}{key} = {policy._show(val) if not isinstance(val, (dict, list)) else json.dumps(val)}")
        if a.layer and key == "value_field" and str(target.get("why") or "").startswith("compose: the one text column") \
                and val != target.get("value_field") \
                and "classification" not in ((job.get("layer_sets") or {}).get(a.layer) or {}) \
                and (target.get("classification") or {}).get("field") in (None, target.get("value_field")):
            # 5.25.13 (run 20, issue 60-32): a classification set by hand on another field was dropped with compose's, and the atlas pages
            # drew the realms as bare outlines; only compose's own classes of the old column go
            target.pop("classification", None)            # 5.25.6: compose's text classes go with the text column they were read from
            target.pop("why", None)
            L.append(f"  {a.layer}: the categories compose read from {target.get('value_field')} were taken out with it")
        if a.layer and key == "role" and target.get("_role_asked") == "buildings" and val != "buildings":
            # 5.27.0 (first pass 19-17): the buildings role was written back over the role set here, and set said it was done
            target.pop("_role_asked")
            for k, was in (("extrude", gc.BUILDING_EXTRUDE), ("legend", {"title": "Buildings"})):
                if target.get(k) == was:
                    target.pop(k)
            if (target.get("symbol") or {}).get("fill") == gc.BUILDING_FILL:
                target["symbol"].pop("fill")
                if not target["symbol"]:
                    target.pop("symbol")
        policy._set(target, key, val)
        out_ = (job.get("unsets") or {}).get(a.layer or "") or []
        out_[:] = [k for k in out_ if k != key and not k.startswith(key + ".") and not key.startswith(k + ".")]
        written.append((key, val))
        full = f"layers.{a.layer}.{key}" if a.layer else key
        if a.layer:                                       # 5.24.3 (run day 12, i034.7): kept for the next compose
            job.setdefault("layer_sets", {}).setdefault(a.layer, {})[key] = val
        if not a.layer:                                   # 5.21.5 (run day 6 TODO, items 16, 18): kept when compose runs again
            job["set_keys"] = [k for k in job.get("set_keys") or [] if k != key] + [key]
        if not a.layer and key == "extent.bbox" and isinstance(spec.get("extent"), dict) and not spec["extent"].get("mode") \
                and (spec.get("region") or {}):
            # 5.25.9 (run 17, items 49 and 51; issues h, bi): the region's own outline won over a bbox set here, without a word
            spec["extent"]["mode"] = "bbox"
            L.append("  extent.mode = bbox (the box set here frames the map; the region still names the place)")
        if not a.layer and key.startswith("elements.") and key.count(".") >= 2:
            spec["elements"].setdefault(key.split(".")[1], {}).setdefault("on", True)
    for x in compose_rules.carry_join_provenance(job, spec.get("layers") or [], path.resolve().parent):
        L.append(f"  {x}")                                 # 5.22.0 (run day 7, item 17): a join set to a file of the job credits it
    # 5.27.0 (IN-5): a layer's default changed here had no words and no why:, so the build put it back (MAP-POL-001) and drew what nobody
    # chose; who wrote it is kept with it now. Looked at once every pair is in: a class count before role=choropleth is no default yet
    fulls = [f"layers.{a.layer}.{k}" if a.layer else k for k, _v in written]
    for i in policy.deviations(spec)["items"] if written and not a.asked else []:
        got = next((f for f in fulls if i["key"] == f or i["key"].startswith(f + ".")), None)
        if got and i["box"] in ("unexplained", "reason"):  # a layer's own reason is often compose's, about its column: it does not say who chose this
            spec.setdefault("set_by", {})[got] = "set"
    write_spec(path, spec)
    _check_written(path, a.layer, written)
    return L + [f"  {policy.deviations(spec)['line']}"]


# ---------------------------------------------------------------------------------------------------------------- draft, cold read, build
def _prefetch_admin2(job: dict) -> str | None:
    """5.21.5 (TODO, left by 5.20.0): a metro-scale map outside the United States gets a metro locator of the country's admin-2 units
    (geoBoundaries gbOpen ADM2), which the build fetched mid-build; it is fetched here, once a country, with the ground. -> a line, or None."""
    try:
        import map_render as mr
        import geo_locale as gl
        import geoboundaries as gb
        import ref_fetch as rf
        import map_plan as mp
        bb = window_of(job)
        if not bb:
            return None
        lon, lat = (bb[0] + bb[2]) / 2, (bb[1] + bb[3]) / 2
        if mr._geodesic_span_km(list(bb)) >= mr.METRO_SPAN_KM:
            return None
        iso = gl.country_at(lon, lat) if hasattr(gl, "country_at") else None
        iso3 = (gl.country(iso) or {}).get("iso3") if iso else None
        if not iso3 or iso == "US" or gb.cache_path(mr.ADMIN2_ENTRY, str(iso3), "ADM2").is_file():
            return None
        rf.fetch_by_tool(mp.library_entry(mr.ADMIN2_ENTRY), {"state": str(iso3), "level": "ADM2"})
        return f"Fetched for the locator (kept): geoBoundaries ADM2 for {iso3} (the admin-2 units round a city map)"
    except Exception as ex:  # noqa: BLE001 - the locator falls back to the admin-1 unit, as before
        return f"The locator's admin-2 units were not fetched ({str(ex).splitlines()[0][:120] if str(ex) else type(ex).__name__}); it keeps the admin-1 unit"


def _prefetch_towns(job: dict) -> str | None:
    """5.21.5 (TODO, left by 5.20.0): a web page at most webmap.LOCAL_TOWNS_MAX_DEG wide names GeoNames' towns as it is zoomed, but only from a
    file already on the computer; the road fetches GeoNames cities1000 once, with the ground, for a page job. -> a line, or None."""
    try:
        if build_kind(job) != "web":
            return None
        import webmap
        import ref_fetch
        import map_render as mr
        bb = window_of(job)
        if not bb or (bb[2] - bb[0]) > webmap.LOCAL_TOWNS_MAX_DEG:
            return None
        e = ref_fetch.find_entry(mr.GEONAMES_TOWNS[0])
        if ref_fetch.cached_path(e) is not None:
            return None
        ref_fetch.fetch_entry(mr.GEONAMES_TOWNS[0])
        return "Fetched for the page (kept): GeoNames cities1000, so the page names its towns as it is zoomed"
    except Exception as ex:  # noqa: BLE001 - the page names the bundled places only, and says so
        return f"GeoNames' towns were not fetched ({str(ex).splitlines()[0][:120] if str(ex) else type(ex).__name__}); the page names the bundled places only"


DRAFT_PREPARE_S = 90          # 5.22.0 (run day 7, item 21): what a draft gives the ground read, so the draft itself still finishes in a 170 s call


def prepare_data(job: dict, ground: bool = True) -> tuple[list[str], bool]:
    """5.0.1: the fetches a map needs before its plan can be made, done by the road itself: every library layer the MapSpec uses that is
    fetched on demand, and the detailed ground for its window (once a MapSpec; nothing is fetched twice). 5.0.0 said the build would fetch
    them and the build stopped instead. -> (lines to print, ok). A library layer that cannot be fetched stops the step; the ground never does."""
    if os.environ.get("GMAP_OFFLINE") == "1":
        return [], True
    spec = Path(job["spec"])
    sha = sha256(spec)
    if (job.get("prepared") or {}).get("sha") == sha and (job.get("prepared") or {}).get("ground_done") is not False:
        return [], True                                   # 5.22.0 (run day 7, item 21): a ground read part-way is continued, not skipped
    import copy
    doc = copy.deepcopy(policy._norm_keys(gc.load_mapspec(spec)))
    try:
        policy.apply_intent(doc)
    except Exception:  # noqa: BLE001
        pass
    bare = str(policy.lookup(doc, "basemap.bundled") or "") == "none" or str(policy.lookup(doc, "basemap.provider") or "") == "none"
    # 5.21.3 (run day 7, item 21): a tile basemap (Thunderforest, CARTO, Esri ...) is the map's ground; reading Overture's land and water for a
    # national window under it took longer than the VM's 180 s call on every draft, so the draft never ran. Only the library layers are read
    bm_ = doc.get("basemap") if isinstance(doc.get("basemap"), dict) else {}
    tiled = str(bm_.get("provider") or "").lower() not in ("", "bundled", "none", "pmtiles", "auto")
    cmd = [sys.executable, str(HERE / "ground_detail.py"), "prepare", "--spec", str(spec)] + (["--layers-only"] if (bare or tiled or not ground) else [])
    # 5.21.2 (run day 6, items 16, 18): a first draft reads the window's ground and library layers (2 to 3 minutes for a national file or new
    # Overture tiles); in a shell with a time limit (the Cowork VM's 180 s) the call was cut off with nothing printed. Say it first.
    print(f"Preparing the ground and library layers for the window (python3 {HERE / 'ground_detail.py'} prepare --spec {spec.name}; in a shell "
          "with a time limit, run that on its own first: it keeps what it reads)", file=sys.stderr, flush=True)
    # 5.22.0 (run day 7, item 21): the prepare reads for at most DRAFT_PREPARE_S, keeps what it read, and the draft builds on what is there
    env_ = {**os.environ, "GEO_MAPPING_CALL_BUDGET_S": os.environ.get("GEO_MAPPING_CALL_BUDGET_S") or str(DRAFT_PREPARE_S)}
    rc = subprocess.run(cmd, capture_output=True, text=True, cwd=str(spec.parent), env=env_)
    try:
        res = json.loads(rc.stdout) if rc.stdout.strip().startswith("{") else {}
    except ValueError:
        res = {}
    L = []
    layers = res.get("library_layers") or []
    got = [x for x in layers if x.get("status") == "fetched"]
    bad = [x for x in layers if x.get("status") == "failed"]
    if got:
        L.append("Fetched for the map (kept; not fetched again): " + ", ".join(f"{x.get('layer')} ({x.get('entry')})" for x in got))
    for x in bad:
        L.append(f"NOT fetched: {x.get('layer')} ({x.get('entry')}): {x.get('error')}")
    if res.get("provider"):
        L.append(f"Ground for the map's window: {res.get('provider')}" + (f" ({res.get('status')})" if res.get("status") else ""))
        if res.get("done") is False:                      # 5.22.0 (run day 7, item 21): said, and continued by the next draft
            fb = (res.get("fallback") or {}).get("provider") or "bundled-ne"
            L.append(f"The Overture ground is {res.get('tiles_done', 0)} of {res.get('tiles', '?')} tile(s) read (kept); this draft draws "
                     f"{'the OSM simplified land' if fb == 'global-osm-simplified' else 'the bundled ground'} meanwhile, and the next draft continues the read")
    elif rc.returncode != 0 and not bad:
        tail = (rc.stderr or "").strip().splitlines()[-1:] or ["no reason given"]
        if "library layer" in tail[0] or rc.returncode == gc.EXIT_REFUSED and "fetched on demand" in tail[0]:
            bad = [{"error": tail[0]}]
            L.append(tail[0][:300])
        else:
            L.append(f"The detailed ground was not prepared ({tail[0][:200]}); the bundled ground is drawn")
    ok = not bad
    adm2 = _prefetch_admin2(job)                          # 5.21.5 (TODO, left by 5.20.0): the metro locator's units, fetched with the ground
    if adm2:
        L.append(adm2)
    towns = _prefetch_towns(job)                          # 5.21.5 (TODO, left by 5.20.0): a local page's town names
    if towns:
        L.append(towns)
    if ok:
        job["prepared"] = {"sha": sha, "at": now(), "layers": [x.get("entry") for x in got], "ground": res.get("provider"),
                           **({"ground_done": False} if res.get("done") is False else {})}
    else:
        L.append("STOP: a library layer of this map could not be fetched from here. Say which one and why; choose another source only on the person's word.")
    return L, ok


# 5.20.0 (run day 2, platform item 2): the road for pages, sheets and series. A web page (webmap-create), a comparison sheet and an atlas gathered
# their request on the road and then built with their own tool in report mode, so their defaults were counted and never enforced. Each is now a
# `gmap.py build` of its own (--as, or the brief's --kind, or the job's MapSpec itself): the same tool runs with GMAP_POLICY=enforce, and every
# build path (build_map, webmap.build_page, each sheet panel, each atlas page) takes the rules through one call, policy.on_build.
# 5.24.0 (spec one-contract W2; audit RM-12, RM-15): the kinds, their formats and words were three literals here and in the parser; they come
# from the registry (data/deliverables.yaml) now, the same table the hooks, the evaluator and the builders read. The road builds the main kinds
# as themselves (a cube as a page, a polyhedral map as a map) and makes the others from the job's map (gmap.py make).
import deliver  # noqa: E402
from display import record as display_record  # noqa: E402

try:
    BUILD_KINDS = tuple(deliver.road_kinds())
    KIND_FORMATS = {n: ",".join(str(f) for f in deliver.kind(n).get("formats") or []) for n in BUILD_KINDS}
    KIND_WORDS = {n: deliver.words(n) for n in deliver.kinds()}
    MADE_KINDS = tuple(deliver.made_kinds())
except Exception:  # noqa: BLE001 - a registry that cannot be read leaves the road its four kinds; deliver.py kinds says what is wrong
    BUILD_KINDS = ("map", "web", "sheet", "atlas")
    KIND_FORMATS = {"map": "svg,pdf,png", "web": "html", "sheet": "svg,pdf,png", "atlas": "pdf"}
    KIND_WORDS = {"map": "print map", "web": "web page", "sheet": "comparison sheet", "atlas": "atlas"}
    MADE_KINDS = ()


def _a(words: str) -> str:
    return f"{'an' if str(words)[:1].lower() in 'aeiou' else 'a'} {words}"


def kind_words(kind: str) -> str:
    return KIND_WORDS.get(kind) or str(kind)


def _stage(kind: str, stage: str):
    try:
        return deliver.stage(kind, stage)
    except Exception:  # noqa: BLE001
        return {"na": "not in the registry"}


def _next_step(kind: str, step: str) -> str:
    """The step after this one for a kind, from the registry's `next:` (a data export goes from make to review)."""
    try:
        nx = deliver.kind(kind).get("next") or {}
    except Exception:  # noqa: BLE001
        nx = {}
    return str(nx.get(step) or {"draft": "build", "build": "grade", "grade": "review", "make": "grade"}.get(step, "review"))


def _build_command(job: dict, kind: str) -> str:
    asked = kind != build_kind(job)
    return f"gmap.py build{f' --as {kind}' if asked else ''}" + (" [-- <atlas.py options>]" if kind == "atlas" else "")


def _kind_command(step: str, kind: str | None) -> str | None:
    """The command of a step for one kind of deliverable, where it differs from the print map's line in steps.yaml (audit RM-12: a page job
    was told `gmap.py build [--formats svg,pdf,png]`, an atlas draft `gmap.py build`, which builds a print map)."""
    if not kind:
        return None
    try:
        jk = build_kind(_JOB) if _JOB.get("spec") or (_JOB.get("brief") or {}).get("kind") else "map"
    except Exception:  # noqa: BLE001
        jk = "map"
    words = kind_words(kind)
    if step == "draft" and kind in BUILD_KINDS and kind != jk:
        return f"gmap.py draft --as {kind}" + (" --by ... [-- <atlas.py options>]" if kind == "atlas" else "") + f"   ({_a(words)}, drafted as itself)"
    if step == "build" and kind in BUILD_KINDS and (kind != "map" or jk != "map"):
        fm = KIND_FORMATS.get(kind) or ""
        return (f"gmap.py build{f' --as {kind}' if kind != jk else ''}" + (" [-- <atlas.py options>]" if kind == "atlas" else "")
                + f"   ({_a(words)}: --formats {fm} by default)")
    if step == "grade" and kind in MADE_KINDS:
        return (f"gmap.py grade --of {kind}   then each read by a NEW agent and   gmap.py grade --of {kind} --save <read> --answer <file>"
                f"   (no fresh agent here: gmap.py grade --of {kind} --none)")
    if step == "make":
        return f"gmap.py make {kind if kind in MADE_KINDS else '<kind>'} [--out DIR] [--files FILE ...] [-- <builder arguments>]"
    return None


def _medium(kind: str, template: str | None = None) -> str:
    """The medium a kind is measured and graded for: the registry's, a template's for an export at a new size (slide, social, print)."""
    try:
        m = str(deliver.kind(kind).get("medium") or "print")
    except Exception:  # noqa: BLE001
        return "print"
    if m == "by-template":
        t = str(template or "")
        return "slide" if "slide" in t else "social" if "social" in t else "print"
    return m


def build_kind(job: dict, asked: str | None = None) -> str:
    """What the job builds: --as, else the brief's --kind, else what its MapSpec is (a SheetSpec is a sheet; a MapSpec whose export formats
    are html only is a page), else a print map."""
    if asked in BUILD_KINDS:
        return asked
    k = (job.get("brief") or {}).get("kind")
    if k in BUILD_KINDS:
        return k
    spec = Path(job.get("spec") or "")
    if spec.is_file():
        try:
            d = gc.load_mapspec(spec)
        except Exception:  # noqa: BLE001
            d = None
        if isinstance(d, dict):
            if "sheet_version" in d:
                return "sheet"
            fm = [str(x) for x in ((d.get("export") or {}).get("formats") or [])]
            if fm and all(x in ("html", "webmap") for x in fm):
                return "web"
            if d.get("intent") == "space-time-cube":         # 5.23.0 (map-types spec T9, D6): a cube is a page (and its video), never print
                return "web"
    return "map"


def _run_atlas(spec: Path, out_dir: Path, env: dict, formats: str, atlas_args: list[str], draft: bool = False) -> tuple[int, dict | None, str]:
    """An atlas on the road: atlas.py build with the rules enforced on every page (build_map.build -> policy.on_build in enforce mode).
    -> (exit, the atlas's record with `_result_path`, digest)."""
    # 5.23.2 (run day 9, item 26): the road owns its out folder, so a rebuild replaces the atlas an earlier (stopped) build left (MAP-RUN-004)
    rc = subprocess.run([sys.executable, str(HERE / "atlas.py"), "build", str(spec), "--out", str(out_dir), "--formats", formats, "--overwrite", *atlas_args],
                        capture_output=True, text=True, env=env, cwd=str(spec.parent))
    try:
        doc = json.loads(rc.stdout) if rc.stdout.strip().startswith("{") else None
    except ValueError:
        doc = None
    if doc is None:
        return rc.returncode, None, ((rc.stderr or "").strip()[-1500:] or f"the atlas stopped (exit {rc.returncode}) and said nothing")
    fs = doc.get("findings") or []
    dl = doc.get("deliverable")
    folder = Path(dl) if isinstance(dl, str) and dl else None
    # 5.24.0 (spec one-contract W2; audit RM-01, RM-16, REC-03, PS-21): the atlas's "file" was its folder, its stem the MapSpec's name and its
    # deviations one put-back per page; nothing could measure, grade or find it. The atlas's own record (atlas.py through deliver.finish:
    # `result_file` in its answer, or a `result file:` line) is read when there is one; else the files are listed from the folder and the road
    # writes the record itself, from the atlas's answer, and says so.
    rp = _result_file_of(rc.stdout, rc.stderr, doc, spec.parent)
    if rp is None and folder is not None and folder.is_dir():
        rp = deliver.record_path(folder / f"{folder.name}.pdf") or next(iter(sorted(folder.glob("*.result.json"))), None)
    rec_doc = deliver.read_record(rp) if rp else None
    files = [str(f) for f in (rec_doc or {}).get("files") or []] or _atlas_files(folder, dl)
    rev = [f for f in fs if f.get("id") == "MAP-POL-001"]
    keys = list(dict.fromkeys(str((f.get("detail") or {}).get("key") or f.get("message")) for f in rev))
    dev = (rec_doc or {}).get("deviations") if isinstance((rec_doc or {}).get("deviations"), dict) else None
    if dev is None:
        pages = len(rev) // max(1, len(keys))
        dev = {"counts": {"unexplained": len(keys)}, "reverted": [{"key": k, "line": next(str(f.get("message")) for f in rev
                                                                                          if str((f.get("detail") or {}).get("key") or f.get("message")) == k)} for k in keys],
               "line": f"deviations put back to the default over the atlas pages: {len(keys)}" + (f" (each on {pages} page(s))" if keys else "")}
    stem = str((rec_doc or {}).get("stem") or (folder.name if folder is not None else spec.stem))
    res = {**(rec_doc or {}), "kind": "atlas", "blocked": bool((rec_doc or {}).get("blocked", not doc.get("ok"))), "files": files,
           "findings": (rec_doc or {}).get("findings") or fs, "stem": stem, "deviations": dev}
    if folder is not None:
        res["folder"] = str(folder)
    said = []
    if rec_doc is None and folder is not None and folder.is_dir():
        res.update(spec=str(spec), draft=bool(draft), job=env.get("GMAP_JOB"), record_by="gmap.py (atlas.py wrote no result record; this one is made from its answer)")
        deliver.stamp(res, "atlas", spec_path=spec, draft=draft)
        rp = deliver.write_record(res, folder)
        said.append("the atlas wrote no result record of its own; the road wrote one from the atlas's answer")
    if rp:
        res["_result_path"] = str(rp)
    fs = res["findings"]
    n = {s_: sum(1 for f in fs if f.get("severity") == s_) for s_ in ("BLOCK", "WARN", "INFO")}
    lines = [f"{'BLOCKED' if res['blocked'] else 'built'}: atlas of {spec.name}", *[f"file: {x}" for x in ([str(folder)] if folder else files[:6])],
             str(dev.get("line") or ""), f"findings: {n['BLOCK']} BLOCK, {n['WARN']} WARN, {n['INFO']} INFO",
             # 5.23.2 (run day 9, item 26): the digest said "1 BLOCK" and not which; the BLOCK is the next thing the person needs
             *[f"  {f.get('id')} BLOCK: {str(f.get('message') or '')[:300]}" for f in fs if f.get("severity") == "BLOCK"], *said]
    if rp:
        lines.append(f"result file: {rp}")
    return rc.returncode, res, "\n".join(x for x in lines if x)


def _atlas_files(folder: Path | None, dl) -> list[str]:
    """An atlas's files when it wrote no record: its manifest's list, else the combined PDF and the page files in its folder (never the folder)."""
    if isinstance(dl, dict):
        return [str(x) for x in dl.get("files") or []]
    if folder is None or not folder.is_dir():
        return []
    try:
        man = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
        got = [str(folder / str(f.get("path"))) for f in man.get("files") or [] if isinstance(f, dict) and f.get("path")]
    except (OSError, ValueError):
        got = []
    if not got:
        got = [str(p) for p in sorted(folder.rglob("*")) if p.is_file()]
    keep = (".pdf", ".png", ".svg", ".csv", ".md", ".json")
    lead = [f for f in got if Path(f).parent == folder and Path(f).suffix.lower() == ".pdf"]
    return lead + [f for f in got if f not in lead and Path(f).suffix.lower() in keep and not f.endswith(".result.json")]


def own_record(f) -> Path | None:
    """The record of this very file: deliver.record_path's, when that record lists the file (by its path). A record found by stem in the
    folder above belongs to another file of the same name (an export written to out/export.picture would take the map's own record and
    then its grade)."""
    p = Path(str(f))
    rp = deliver.record_path(p)
    doc = deliver.read_record(rp) if rp else None
    if doc is None:
        return None
    try:
        want = p.resolve()
        for x in doc.get("files") or []:
            q = Path(str(x))
            if any(c.resolve() == want for c in ([q] if q.is_absolute() else [rp.parent / q, rp.parent.parent / q, Path.cwd() / q])):
                return rp
    except OSError:
        return None
    return rp if rp.parent == p.parent and not doc.get("files") else None


def _result_file_of(stdout: str, stderr: str, doc: dict | None, base: Path) -> Path | None:
    """The record a builder says it wrote: `result_file` in its JSON answer, else its last `result file: <path>` line (stdout, then stderr)."""
    cand = (doc or {}).get("result_file") if isinstance(doc, dict) else None
    if not cand:
        for text in (stdout or "", stderr or ""):
            m = re.findall(r"^result file: (.+?)\s*$", text, re.M)
            if m:
                cand = m[-1]
                break
    if not cand:
        return None
    p = Path(str(cand))
    p = p if p.is_absolute() else base / p
    return p if p.is_file() else None


def _run_build(job: dict, extra: list[str], kind: str = "map", atlas_args: list[str] | None = None, out_dir: Path | None = None) -> tuple[int, dict | None, str]:
    """The plugin's own build as a person would run it (token, lint, build), with the standing rules enforced. -> (exit, result, digest).
    5.20.0: `kind` map, web and sheet run build_map (a SheetSpec is a sheet; a page is --formats html); atlas runs atlas.py build.
    5.24.0: `out_dir` (default `<spec folder>/out`): a page or a sheet is drafted in a folder of its own, never over the finished files."""
    spec = Path(job["spec"])
    out_dir = out_dir or spec.parent / "out"
    env = {**os.environ, "GMAP_POLICY": "enforce", "GMAP_JOB": job["id"], "GMAP_DRAFT_SVG": str(job_dir(job["id"]) / "draft.svg")}
    if "--draft" in extra:
        env["GMAP_DRAFT_LATEST_PERIOD"] = "1"           # 5.23.3 (run day 9, item 26): a layer with a time field is drafted at one period
    tok = subprocess.run([sys.executable, str(HERE / "env_probe.py"), "--begin-build", "--spec", str(spec), "--value"], capture_output=True, text=True, env=env, cwd=str(spec.parent))
    if tok.stdout.strip():
        env["GMAP_BUILD_TOKEN"] = tok.stdout.strip().splitlines()[-1]
    if kind == "atlas":
        fmt = extra[extra.index("--formats") + 1] if "--formats" in extra else KIND_FORMATS["atlas"]
        return _run_atlas(spec, out_dir, env, fmt, list(atlas_args or []))
    rc = subprocess.run([sys.executable, str(HERE / "build_map.py"), "--spec", str(spec), "--out", str(out_dir), "--digest", *extra], capture_output=True, text=True, env=env,
                        cwd=str(spec.parent))
    digest = rc.stdout.strip()
    m = re.search(r"^result file: (.+)$", digest, re.M)
    res = None
    if m:
        rp = Path(m.group(1) if Path(m.group(1)).is_absolute() else spec.parent / m.group(1))
        try:
            res = json.loads(rp.read_text(encoding="utf-8"))
            res["_result_path"] = str(rp)
        except (OSError, ValueError):
            res = None
    if res is None and rc.returncode != gc.EXIT_OK:
        # 5.5.0: a build that stopped before its result file always says why. On a lint stop the MapSpec's findings are printed,
        # BLOCK first (a draft used to exit 3 and print nothing), then the tail of what the build itself said.
        extra_lines = lint_lines(spec) if rc.returncode == gc.EXIT_LINT else []
        tail = (rc.stderr or "").strip()[-1500:]
        digest = "\n".join(x for x in [digest, *extra_lines, tail] if x).strip() or f"the build stopped (exit {rc.returncode}) and said nothing"
    return rc.returncode, res, digest


def check_findings(spec_path: Path) -> list[dict]:
    """5.20.0 (audit B6): every problem a MapSpec has before a draft, in one pass, each with its fix: the schema and spec lint, the files
    and library entries it names, provenance for a file layer and a joined table, and the defaults it changes with no ask."""
    out: list[dict] = []
    sl = sheet_lint(spec_path)
    if sl is not None:
        return sl
    try:
        sys.path.insert(0, str(HERE.parent / "lints"))
        import mapspec_lint
        spec = gc.load_mapspec(spec_path)
        out += [dict(f, fix=f.get("fix") or "") for f in mapspec_lint.lint_spec(spec)]
    except Exception as ex:  # noqa: BLE001
        return [{"id": "MAP-SPEC-001", "severity": "BLOCK", "message": f"the MapSpec could not be read: {str(ex)[:200]}", "fix": "correct the YAML"}]
    base = spec_path.parent
    for ly in spec.get("layers") or []:
        if not isinstance(ly, dict):
            continue
        lid, src = ly.get("id"), ly.get("source") or {}
        if src.get("type") == "file" and src.get("path") and not (base / str(src["path"])).exists() and not Path(str(src["path"])).exists():
            out.append({"id": "MAP-RUN-003", "severity": "BLOCK", "message": f"layer '{lid}': {src['path']} is not there", "fix": "gmap.py data plan, or the file's right path"})
        if src.get("type") == "ref" and src.get("id") and _entry(str(src["id"])) is None:
            out.append({"id": "MAP-REF-001", "severity": "BLOCK", "message": f"layer '{lid}': no library entry {src['id']}", "fix": "take one from gmap.py sources"})
        if src.get("type") == "file" and not ly.get("provenance"):
            out.append({"id": "MAP-LIC-001", "severity": "BLOCK", "message": f"layer '{lid}': a file layer with no provenance",
                        "fix": "gmap.py data file NAME --path F --source ... --license ... (ask the person; never invent)"})
        tbl = (ly.get("join") or {}).get("table")
        tbl = tbl.get("path") if isinstance(tbl, dict) and tbl.get("path") else tbl
        if isinstance(tbl, str) and not (base / tbl).exists():
            out.append({"id": "MAP-JOIN-001", "severity": "BLOCK", "message": f"layer '{lid}': join table {tbl} is not there", "fix": "the table's right path"})
        if ly.get("role") == "choropleth" and not ly.get("value_field"):
            out.append({"id": "MAP-SPEC-003", "severity": "BLOCK", "message": f"layer '{lid}': a choropleth needs value_field", "fix": f"gmap.py set value_field=<column> --layer {lid}"})
    try:                                                    # 5.24.0 (spec one-contract W7, D3; audit R-07): no licence stated, for an external audience
        import provenance
        out += [dict(f, fix=f.get("fix") or "gmap.py data file NAME --license ... (the publisher's own words; ask the person, never invent)")
                for f in provenance.spec_licence_findings(spec)]
    except Exception:  # noqa: BLE001 - the build says it (provenance.validate)
        pass
    for ln in policy.deviations(policy._norm_keys(spec))["unexplained_lines"]:
        out.append({"id": "MAP-POL-001", "severity": "WARN", "message": ln, "fix": "drawn at its default; if the person asked for it: gmap.py set KEY=VALUE --asked \"their words\""})
    return out


def precheck_lines(spec_path: Path) -> list[str]:
    """5.25.0 (adoption B3): 2.6 drafts were measured for every build, and a draft that stops on a BLOCK has fetched its data and drawn for
    nothing (36 s at the median, minutes with the ground). After compose and each set, the BLOCKs `gmap.py check` finds are said with
    their fixes, so the MapSpec is right before the first draft is drawn. Two seconds; WARNs are left to the draft."""
    try:
        fs = [f for f in check_findings(Path(spec_path)) if f.get("severity") == "BLOCK"]
    except Exception:  # noqa: BLE001 - the draft says it
        return []
    if not fs:
        return ["  checked before the draft: nothing a draft would stop on"]
    L = [f"  checked before the draft: {len(fs)} BLOCK a draft would stop on; fix them first (each fix below), then draft"]
    for f in fs[:8]:
        L.append(f"    {f['id']}: {f['message']}" + (f"  fix: {f['fix']}" if f.get("fix") else ""))
    return L


def cmd_check(a) -> int:
    path = Path(a.spec) if a.spec else Path((load(a.job) or {}).get("spec") or "")
    if not path.is_file():
        raise JobError("there is no MapSpec to check: gmap.py compose writes it, or --spec FILE")
    fs = check_findings(path)
    order = {"BLOCK": 0, "WARN": 1, "INFO": 2}
    fs.sort(key=lambda f: order.get(f.get("severity"), 3))
    n = sum(1 for f in fs if f.get("severity") == "BLOCK")
    L = [f"{rel(path)}: {n} BLOCK, {sum(1 for f in fs if f.get('severity') == 'WARN')} WARN"]
    for f in fs:
        L.append(f"  {f['severity']} {f['id']}: {f['message']}")
        if f.get("fix"):
            L.append(f"     fix: {f['fix']}")
    if not fs:
        L.append("  nothing to fix before a draft")
    out(L)
    return gc.EXIT_LINT if n else gc.EXIT_OK


def carry_brief_to_sheet(job: dict, path: Path, spec: dict) -> list[str]:
    """5.24.3 (run day 12, i035.49): an adopted SheetSpec takes the job's audience and message when it states none, as compose writes them
    into a MapSpec (the internal audience and the brief's message were lost on the sheet). -> the keys written."""
    b = job.get("brief") or {}
    wrote = []
    if b.get("audience") and not spec.get("audience"):
        spec["audience"] = b["audience"]
        wrote.append("audience")
    msg = b.get("message")
    if msg and len(str(msg)) >= 8 and not spec.get("message"):
        spec["message"] = str(msg)
        wrote.append("message")
    if wrote:
        import yaml
        path.write_text(yaml.safe_dump(gc.denormalize_roles(spec), sort_keys=False, allow_unicode=True), encoding="utf-8")
    return wrote


def sheet_lint(spec_path: Path) -> list[dict] | None:
    """5.24.3 (run day 12, i035.49): a SheetSpec is checked against its own schema (sheet.load), not the MapSpec's: an adopted three-panel
    sheet got three MAP-SPEC-001 BLOCKs for its sheet_version, arrangement and panels. -> its findings, or None when it is not a sheet."""
    import sheet as _sh
    if not _sh.is_sheet(spec_path):
        return None
    try:
        _sh.load(spec_path)
    except _sh.SheetError as ex:
        return [{"id": "MAP-PNL-001", "severity": "BLOCK", "message": str(ex)[:300], "fix": "correct the SheetSpec (schemas/sheetspec.schema.json)"}]
    return []


def lint_lines(spec: Path) -> list[str]:
    """The MapSpec's own findings as lines, BLOCK first (5.5.0)."""
    sl = sheet_lint(spec)
    if sl is not None:
        return [f"  {f['severity']} {f['id']}: {f['message']}" for f in sl]
    try:
        sys.path.insert(0, str(HERE.parent / "lints"))
        import mapspec_lint
        fs = mapspec_lint.lint_spec(gc.load_mapspec(spec))
    except Exception as ex:  # noqa: BLE001 - the lint that cannot run is said
        return [f"the MapSpec could not be checked ({type(ex).__name__}: {str(ex)[:160]})"]
    order = {"BLOCK": 0, "WARN": 1, "INFO": 2}
    fs = sorted(fs, key=lambda f: order.get(f.get("severity"), 3))
    if not fs:
        return []
    return ["The MapSpec's findings (BLOCK first):"] + [f"  {f['severity']} {f['id']}: {f['message']}" for f in fs[:25]]


READING_NAMES = {"first_look": "where the eye lands first", "data_share": "the data's share of the picture", "smallest_text": "the smallest text", "contrast": "the weakest text contrast",
                 "clutter": "how busy the picture is", "furniture": "what the title, legend and other elements cover", "edge": "ink at the edge", "thumbnail": "the picture at feed size",
                 "legend": "the legend's colours"}


def _where_in_frame(box) -> str:
    try:
        cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
    except Exception:  # noqa: BLE001
        return "?"
    return ("upper" if cy < 33 else "lower" if cy > 67 else "middle") + " " + ("left" if cx < 33 else "right" if cx > 67 else "centre")


# 5.20.0 (audit C1): the readings are kept, not only printed. Each has a line it should stay on the right side of; a reading past it is
# flagged in the job and the result file. They stay measurements: no score is made from them.
# The contrast line is held on the key text (data labels, title, legend: audit C2); context labels such as a basemap's are measured, not flagged.
READING_LIMITS = {"min_pt": (">=", 6.0), "key_min_contrast": (">=", 3.0), "furniture_cover": ("<=", 0.05), "legend_de_deutan": (">=", 10.0)}


def reading_values(m: dict) -> dict:
    """The readings as numbers (from map_evaluate.measure), for the job record and the result file."""
    def g(k, d):
        v = (m.get(k) or {}).get(d)
        return round(float(v), 4) if isinstance(v, (int, float)) else v
    e = (m.get("M-10") or {}).get("data_at_frame_edge") or (m.get("M-10") or {}).get("edge_ink") or {}
    top = ((m.get("M-01") or {}).get("top_regions") or [{}])[0]
    v = {"first_look_share": round(float(top.get("share") or 0), 3) if top else None, "attention_on_data": g("M-02", "attention_on_data"),
         "data_share": g("M-02", "data_share_of_weight"), "min_pt": g("M-05", "min_pt"), "below_6pt": g("M-05", "below_6pt"),
         "min_contrast": g("M-06", "min_ratio"), "key_min_contrast": g("M-06", "key_min_ratio"), "furniture_cover": g("M-09", "focus_covered_by_furniture"),
         "congestion_mean": g("M-03", "congestion_mean"), "congestion_p90": g("M-03", "congestion_p90"),
         "edge_sides": sorted(k for k, x in e.items() if isinstance(x, (int, float)) and x > 0.05),
         "thumbnail_overlap": g("M-11", "attention_iou"), "legend_de": g("M-07", "min_de_normal"), "legend_de_deutan": g("M-07", "min_de_deutan")}
    return {k: x for k, x in v.items() if x is not None}


# 5.24.0 (spec one-contract W2; audit PS-20): the reading each limited value belongs to, so a reading the outcome turns off
# (policy.applicability readings_off) is not flagged either (it was hidden from the lines and still flagged)
READING_OFF = {"min_pt": "smallest_text", "key_min_contrast": "contrast", "furniture_cover": "furniture", "legend_de_deutan": "legend"}
def reading_limits(medium: str = "print", palette_kind: str | None = None, fit_cover_pct=None) -> dict:
    """{reading: (op, line)} for a medium: the build's own lines from data/limits.yaml (limits.reading_lines, 5.24.0; audits L-13, RUB-11:
    the readings held every medium to 6 pt, 3:1 and delta E 10 while the build asked 10 pt of a slide, 4.5:1, and 5 of a ramp), else
    READING_LIMITS when an edition has no limits file. A line the file does not give keeps its value here."""
    lim = dict(READING_LIMITS)
    try:
        import limits as _limits
        got = _limits.reading_lines(medium, palette_kind=palette_kind, fit_cover_pct=fit_cover_pct)
    except Exception:  # noqa: BLE001 - no limits file in this edition: the values above
        return lim
    lim.update({k: v for k, v in (got or {}).items() if k in lim})
    return lim


def reading_lines_for(spec_path, kind: str | None = None) -> dict:
    """The lines this map's readings are held to: its medium (a page is web; else its template's kind), its legend's palette kind and its
    own extent.fit_cover_pct."""
    try:
        spec = gc.load_mapspec(Path(spec_path))
        import layout
        import limits as _limits
        tk = layout.load_template(spec.get("template") or "letter-landscape").get("kind")
        cats = any(isinstance(ly, dict) and str((ly.get("classification") or {}).get("method") or "").lower() in ("categorical", "unique", "categories")
                   for ly in spec.get("layers") or [])
        return reading_limits(_limits.medium_of(tk, kind), "categorical" if cats else None, (spec.get("extent") or {}).get("fit_cover_pct"))
    except Exception:  # noqa: BLE001 - a MapSpec that cannot be read is held to print's lines
        return reading_limits("print")


READING_DO = {
    "key_min_contrast": ("the key's text or its lightest swatches read under the line: give the lightest class more weight "
                         "(gmap.py set classification.classes=<one fewer> --layer <id>), or name darker brand colours for the low classes "
                         "(classification.colors); on a map without classes, give the pale layer a stronger colour (symbol.fill or symbol.color); then draft again"),
    "min_pt": "text is below the smallest size: fewer labels (labels: one field, or names.max) or a larger sheet (template), then draft again",
    "furniture_cover": "the legend, title or inset covers the data: move it (elements.legend.position) or let the fit make room (extent.padding_pct)",
    "legend_de_deutan": "two legend colours look alike to a red-green colour-blind reader: fewer classes, or a palette that varies in lightness",
}


def reading_actions(flags: list[str]) -> list[str]:
    """5.25.12 (run 19, issue 55-13): what moves each flagged reading (the draft said the key's lightest classes were under 3:1 and nothing
    acted on it). One line per flagged reading, in the order flagged."""
    out = []
    for fl in flags or []:
        k = str(fl).split(" ", 1)[0]
        if k in READING_DO and READING_DO[k] not in out:
            out.append(READING_DO[k])
    return out


def reading_flags(v: dict, off=None, limits: dict | None = None) -> list[str]:
    off = set(off or ())
    flags = []
    for k, (op, lim) in (limits or READING_LIMITS).items():
        if READING_OFF.get(k) in off:
            continue
        x = v.get(k)
        if isinstance(x, (int, float)) and not (x >= lim if op == ">=" else x <= lim):
            flags.append(f"{k} {x} (should be {op} {lim})")
    return flags


# the readings that need the plugin's own SVG (text size and contrast, the legend's colours, what the furniture covers, the data's weight):
# measured from a picture alone they are missing, and the readings say so (MAP-READ-002)
SVG_READINGS = ("data_share", "smallest_text", "contrast", "legend", "furniture")


def _render_for_measure(src: Path, dest: Path) -> Path | None:
    """An SVG or a PDF drawn as a PNG for measuring (an SVG-only or PDF-only build has no picture of its own). Never in the output folder."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    if src.suffix.lower() == ".svg":
        import map_export as mx                          # the exporter's own rasterizer, as the build's PNG is drawn
        text = src.read_text(encoding="utf-8", errors="replace")
        try:
            w, h = mx.svg_size_mm(text)
        except Exception:  # noqa: BLE001 - an SVG with no size is drawn at a letter page's
            w, h = 279.4, 215.9
        dpi = max(float(mx.MIN_DPI), min(300.0, 1600 / (max(w, h, 1.0) / 25.4)))
        dest.write_bytes(mx.rasterize(mx.to_pdf_bytes(text, "measure"), dpi, text))
        return dest
    if src.suffix.lower() == ".pdf":
        import pypdfium2 as pdfium
        doc = pdfium.PdfDocument(str(src))
        try:
            page = doc[0]
            w, h = page.get_size()
            page.render(scale=1600 / max(w, h)).to_pil().convert("RGB").save(dest, "PNG")
        finally:
            doc.close()
        return dest
    return None


def _main_file(files: list, stem: str | None, ext: str) -> Path | None:
    """The deliverable's own file of a type: `<stem><ext>`, else the one that is not a variant (transparent, social, draft, mute, a size)."""
    fs = [Path(str(f)) for f in files or [] if str(f).lower().endswith(ext) and Path(str(f)).is_file()]
    if stem:
        hit = next((f for f in fs if f.name == f"{stem}{ext}"), None)
        if hit is not None:
            return hit
    return next((f for f in fs if not deliver.is_variant(f)), None)


def page_shot(page: Path, dest: Path) -> tuple[Path | None, str | None]:
    """A page's default view at desktop size, as the evaluator takes it (map_evaluate.frames_for in Chromium). -> (picture, why not)."""
    try:
        import map_evaluate as me
        frames, fs = me.frames_for({"kind": "web", "main": str(page)}, dest)
        if not frames and any("could not be opened" in str(f.get("message")) for f in fs):
            frames, fs = me.frames_for({"kind": "web", "main": str(page)}, dest)      # once more: a browser that failed to start once
    except Exception as ex:  # noqa: BLE001 - no browser here is an answer, said
        return None, f"the page could not be opened in a browser here ({type(ex).__name__}: {str(ex)[:120]})"
    if not frames:
        why = "; ".join(str(f.get("message")) for f in fs) or "the browser gave no picture"
        return None, why
    return dest / frames[0]["file"], None


def picture_of(job: dict, kind: str, files: list, stem: str | None, dest: Path) -> dict:
    """The picture a deliverable is measured from, by its kind (data/deliverables.yaml `readings`): {picture, svg, partial, why, rendered}.
    A print map, a sheet and an export: their own PNG (never a variant) with their SVG; an SVG-only build drawn from the SVG; a PDF-only one
    from its first page. An atlas: its first page. A page: its default view in a browser. `partial` names what could not be measured."""
    rs = _stage(kind, "readings")
    if isinstance(rs, dict) and "na" in rs:
        return {"picture": None, "why": f"{_a(kind_words(kind))} is not measured as a picture ({rs['na']})"}
    fr = str((rs or {}).get("from") or "png")
    fs = [Path(str(f)) for f in files or []]
    if kind == "atlas" or fr == "page-png":
        pages = sorted(f for f in fs if f.is_file() and f.parent.parent.name == "maps" and f.suffix.lower() in (".png", ".pdf", ".svg"))
        first = sorted({f.parent for f in pages})[:1]
        idx = next((f for f in fs if f.name == "index.csv" and f.is_file()), None)
        try:                                                # the first page as the atlas orders them, not by name
            import csv
            with open(idx, encoding="utf-8") as fh:
                row = next(csv.DictReader(fh), None)
            if row and row.get("folder") and (idx.parent / row["folder"]).is_dir():
                first = [idx.parent / row["folder"]]
        except (TypeError, OSError, ValueError, StopIteration):
            pass
        fs = [f for f in pages if first and f.parent == first[0]] or [f for f in fs if f.suffix.lower() == ".pdf"][:1]
        stem = None
    if fr == "poster":
        vid = next((f for f in fs if f.suffix.lower() in deliver.VIDEO_EXT and f.is_file()), None)
        cands = [f for f in fs if f.suffix.lower() == ".png" and "poster" in f.name.lower()]
        if vid is not None:
            cands += sorted(p for p in vid.parent.glob(f"{vid.stem}*poster*.png"))
        pic = next((f for f in cands if f.is_file()), None)
        if pic is None:
            return {"picture": None, "why": "no poster picture beside the video to measure"}
        return {"picture": pic, "svg": None, "partial": "a video is measured from its poster frame, with no SVG of its own: " + ", ".join(SVG_READINGS)
                + " could not be measured"}
    if fr == "page-shot" or (kind in ("web", "story.page") and any(f.suffix.lower() in (".html", ".htm") for f in fs)):
        page = next((f for f in fs if f.suffix.lower() in (".html", ".htm") and f.is_file()), None)
        if page is None:
            return {"picture": None, "why": "the build has no page to open"}
        pic, why = page_shot(page, dest)
        if pic is None:
            return {"picture": None, "why": why, "page": str(page)}
        return {"picture": pic, "svg": None, "rendered": True, "partial": "a page is measured from its default view in a browser, with no SVG of "
                "its own: " + ", ".join(SVG_READINGS) + " could not be measured"}
    png, svg = _main_file(fs, stem, ".png"), _main_file(fs, stem, ".svg")
    pdf = _main_file(fs, stem, ".pdf")
    out = {"svg": svg}
    try:
        if png is not None:
            out["picture"] = png
        elif svg is not None:
            out.update(picture=_render_for_measure(svg, dest / f"{svg.stem}.png"), rendered=True)
        elif pdf is not None:
            out.update(picture=_render_for_measure(pdf, dest / f"{pdf.stem}.png"), rendered=True)
        else:
            return {"picture": None, "why": f"no picture among the files ({', '.join(f.name for f in fs[:4]) or 'none'})"}
    except Exception as ex:  # noqa: BLE001 - a file that cannot be drawn for measuring is said
        return {"picture": None, "why": f"the file could not be drawn for measuring ({type(ex).__name__}: {str(ex)[:120]})"}
    if svg is None:
        out["partial"] = f"no SVG of the {kind_words(kind)} beside its picture: " + ", ".join(SVG_READINGS) + " could not be measured"
    return out


def measure_readings(job: dict, kind: str, pic: dict, *, medium: str | None = None) -> tuple[dict, list[str]]:
    """The readings of a picture found by picture_of: -> ({values, flags, picture, partial?}, plain lines). Flags skip the readings the
    outcome turns off (PS-20) and use the medium's limits."""
    try:
        off = policy.applicability(policy._norm_keys(gc.load_mapspec(Path(job["spec"]))))["readings_off"]
    except Exception:  # noqa: BLE001 - a SheetSpec or an unreadable MapSpec turns nothing off
        off = set()
    m = measure_picture(Path(pic["picture"]), Path(pic["svg"]) if pic.get("svg") else None)
    lines = readings(Path(pic["picture"]), None, off, m)
    vals = reading_values(m)
    lines_ = reading_limits(medium) if medium else reading_lines_for(job["spec"], kind)    # 5.24.0 (L-13, RUB-11): the build's own lines
    rec = {"values": vals, "flags": reading_flags(vals, off, lines_), "picture": str(pic["picture"])}
    if pic.get("partial"):
        rec["partial"] = pic["partial"]
    return rec, lines


def _read_findings(rdg: dict) -> list[dict]:
    """MAP-READ-001 for a reading past its line (WARN, as before), MAP-READ-002 when the readings are partial for this medium (INFO)."""
    out = [deliver.finding("MAP-READ-001", "WARN", f"a reading of the finished map is past its line: {fl}") for fl in rdg.get("flags") or []]
    if rdg.get("partial"):
        out.append(deliver.finding("MAP-READ-002", "INFO", f"readings are partial for this medium: {rdg['partial']}", {"partial": rdg["partial"]}))
    return out


def _put_readings(rp, rdg: dict, draft: bool = False) -> bool:
    """The readings into a deliverable's own record, with their findings in place of earlier MAP-READ ones (a draft's record takes only
    MAP-READ-002: a draft's readings past their line are said, as before, and are not findings of the map)."""
    doc = deliver.read_record(rp) if rp else None
    if doc is None:
        return False
    new = [f for f in _read_findings(rdg) if not draft or f["id"] == "MAP-READ-002"]
    return deliver.update_record(rp, readings=rdg, findings=[f for f in doc.get("findings") or [] if not str(f.get("id", "")).startswith("MAP-READ-")] + new)


def measure_picture(picture: Path, svg: Path | None) -> dict:
    import map_evaluate as me
    m, _fs = me.measure(picture, svg if svg and svg.is_file() else None)
    return m


def readings(picture: Path, svg: Path | None, off: set, m: dict | None = None) -> list[str]:
    """The draft's measurements as plain lines (the twelve the plugin already makes from a picture and its SVG). They are measurements,
    never grades: no score is given and none is read."""
    if m is None:
        m = measure_picture(picture, svg)
    g = lambda k, d=None: (m.get(k) or {}) if d is None else (m.get(k) or {}).get(d)  # noqa: E731
    L = []
    if "first_look" not in off and g("M-01") and g("M-01").get("top_regions"):
        top = g("M-01")["top_regions"][0]
        L.append(f"  the eye lands first in the {_where_in_frame(top.get('box'))} of the picture ({round(100 * float(top.get('share') or 0))}% of the attention there)"
                 + (f"; {round(100 * float(g('M-02', 'attention_on_data')))}% of the attention is on the data, {round(100 * float(g('M-02', 'attention_on_furniture') or 0))}% on the title, legend and other elements"
                    if g("M-02", "attention_on_data") is not None else ""))
    if "data_share" not in off and g("M-02", "data_share_of_weight") is not None:
        L.append(f"  the data carries {round(100 * float(g('M-02', 'data_share_of_weight')))}% of the map's visual weight; the ground and context carry the rest")
    if "smallest_text" not in off and g("M-05", "min_pt") is not None:
        L.append(f"  the smallest text is {g('M-05', 'min_pt')} pt at printed size ({g('M-05', 'below_6pt') or 0} item(s) under 6 pt)")
    if "contrast" not in off and g("M-06", "min_ratio") is not None:
        L.append(f"  the weakest text contrast is {g('M-06', 'min_ratio')}:1 (3:1 is the floor for large text, 4.5:1 for small)")
    if "furniture" not in off and g("M-09", "focus_covered_by_furniture") is not None:
        L.append(f"  the title, legend and other elements cover {round(100 * float(g('M-09', 'focus_covered_by_furniture')), 1)}% of the map's focus (the rule allows 5%)")
    if "clutter" not in off and g("M-03", "congestion_mean") is not None:
        L.append(f"  busyness: {g('M-03', 'congestion_mean')} on average, {g('M-03', 'congestion_p90')} in the busiest tenth of the picture")
    if "edge" not in off and g("M-10"):
        e = g("M-10").get("data_at_frame_edge") or g("M-10").get("edge_ink") or {}
        big = [k for k, v in e.items() if isinstance(v, (int, float)) and v > 0.05]
        L.append("  data reaches the frame's edge on: " + (", ".join(big) if big else "no side"))
    if "thumbnail" not in off and g("M-11", "attention_iou") is not None:
        L.append(f"  at feed size the attention lands in {'the same place' if float(g('M-11', 'attention_iou')) >= 0.5 else 'a different place'} (overlap {g('M-11', 'attention_iou')})")
    if "legend" not in off and g("M-07", "swatches") and g("M-07", "swatches") > 1 and g("M-07", "min_de_deutan") is not None:
        L.append(f"  the closest two legend colours are {g('M-07', 'min_de_normal')} apart, {g('M-07', 'min_de_deutan')} for red-green colour blindness (10 reads as two colours)")
    return L


def cold_packet(job: dict, pictures: list[Path], label: str | None = None) -> dict | None:
    """The cold read's prompt for a fresh agent: the pictures and five questions, and nothing about what the map is meant to say.
    5.24.0 (audit RM-07): `label` names the folder of a made deliverable's packet (make-<kind>-<n>) beside the drafts' (draft-<n>)."""
    try:
        import shutil

        import map_evaluate as me
        n = len(job.get("drafts") or []) + 1
        od = job_dir(job["id"]) / "cold" / (label or f"draft-{n}")
        (od / "cold").mkdir(parents=True, exist_ok=True)
        (od / "reads").mkdir(parents=True, exist_ok=True)
        frames = []
        for k, p in enumerate(pictures, 1):
            dst = od / "cold" / f"frame-{k}{p.suffix.lower()}"
            shutil.copyfile(p, dst)
            frames.append({"file": dst.name, "label": "the map" if k == 1 else "the same map with its words taken off"})
        prompt = od / "cold-prompt.md"
        prompt.write_text(me.cold_prompt(od, frames), encoding="utf-8")
        return {"prompt": str(prompt), "answer": str(od / "reads" / "cold.json"), "draft": n, "picture_sha": picture_sha(pictures[0]) if pictures else None}
    except Exception:  # noqa: BLE001 - no cold read is made, and the draft says so
        return None


def picture_sha(p: Path | None) -> str | None:
    """The draft picture's hash: a cold read belongs to the picture it read (5.5.0)."""
    try:
        return hashlib.sha256(Path(p).read_bytes()).hexdigest()[:16] if p else None
    except OSError:
        return None


def last_cold_packet(job: dict) -> dict | None:
    return next((d["cold"] for d in reversed(job.get("drafts") or []) if isinstance(d.get("cold"), dict)), None)


def cold_is_stale(job: dict) -> bool:
    """True when the cold read came back for a picture other than the latest draft's (5.5.0)."""
    cr = job.get("cold_read") or {}
    if not cr.get("made"):
        return False
    last_pic = next((d.get("picture_sha") for d in reversed(job.get("drafts") or []) if d.get("picture_sha")), None)
    return bool(last_pic and cr.get("picture_sha") and cr["picture_sha"] != last_pic)


def spec_message(job: dict) -> str:
    """The message the map now carries: the MapSpec's, else the brief's (5.5.0)."""
    try:
        m = str((gc.load_mapspec(Path(job["spec"])) or {}).get("message") or "").strip() if job.get("spec") else ""
    except Exception:  # noqa: BLE001
        m = ""
    return m or job["brief"]["message"]


ATLAS_DRAFT_PAGES = 2


def _layer_time_field(job: dict, layer: str | None) -> str | None:
    """The time_field of the atlas's layer (the one named, else the only layer that has one), from the job's MapSpec."""
    try:
        spec = gc.load_mapspec(Path(job["spec"]))
    except Exception:  # noqa: BLE001 - no MapSpec to read: atlas.py says what it needs
        return None
    lys = [ly for ly in spec.get("layers") or [] if isinstance(ly, dict) and ly.get("time_field")]
    pick = [ly for ly in lys if ly.get("id") == layer] if layer else lys
    return str(pick[0]["time_field"]) if len(pick) == 1 else None


def atlas_args_of(job: dict, a) -> list[str]:
    """5.22.0: an atlas's --by, --layer and --field from this command, else the ones the job kept from the last draft or build.
    5.24.0 (spec one-contract W2; audit RM-20): and every atlas.py option after `--` on the gmap.py line (--mode focus, --values, --unit,
    --cumulative, --animate, --no-index, ...), kept the same way, so the road reaches the whole atlas and not three of its options."""
    got = [x for k, v in (("--by", getattr(a, "by", None)), ("--layer", getattr(a, "atlas_layer", None)), ("--field", getattr(a, "field", None)))
           if v for x in (k, v)]
    if got and getattr(a, "by", None) == "time" and not getattr(a, "field", None):
        # 5.25.9 (run 17, items 49 and 50; issue t): --by time stopped with MAP-ATL-001 until --field repeated the layer's own time_field
        tf_ = _layer_time_field(job, getattr(a, "atlas_layer", None))
        if tf_:
            got += ["--field", tf_]
    if got and getattr(a, "contact_sheet", False):          # 5.23.4 (run day 10, item 30): the contact sheet from the road, not only the pipeline
        got.append("--contact-sheet")
    if got:
        job["atlas_args"] = got
    rest = [str(x) for x in getattr(a, "rest", None) or []]
    if rest:
        job["atlas_more"] = rest
    return list(job.get("atlas_args") or []) + list(job.get("atlas_more") or [])


def _mark_draft_record(res: dict | None, digest: str) -> str:
    """A draft built in its own folder by a builder that has no draft mode (a page, a sheet, an atlas) writes its record under the finished
    name; it is kept as `<stem>_draft.result.json` with `draft: true`, so nothing takes it for a finished build's record (audit REC-06).
    -> the digest with the record's name as it is kept (5.27.0, first pass on three maps: it named a file that was not there)."""
    rp = Path(str((res or {}).get("_result_path") or ""))
    if not rp.name.endswith(".result.json") or rp.name.endswith("_draft.result.json") or not rp.is_file():
        return digest
    doc = deliver.read_record(rp)
    if doc is None:
        return digest
    doc["draft"] = True
    new = rp.with_name(rp.name[: -len(".result.json")] + "_draft.result.json")
    try:
        new.write_text(json.dumps(doc, indent=2, default=str), encoding="utf-8")
        rp.unlink()
        res["_result_path"] = str(new)
        res["draft"] = True
    except OSError:
        return digest
    return digest.replace(str(rp), str(new)).replace(f"result file: {rp.name}", f"result file: {new.name}")


def _draft_atlas(job: dict, atlas_args: list[str]) -> tuple[int, dict | None, str]:
    """5.22.0 (run day 8 TODO): an atlas's draft is its first pages as pictures (atlas.py plan, then build --values of the first
    ATLAS_DRAFT_PAGES, PNG) in out/draft-atlas, not the print map's draft of the whole MapSpec.
    5.24.0 (spec one-contract W2; audit RM-01): the pages are drawn as PNG and SVG, so the first page is measured with its own SVG."""
    spec = Path(job["spec"])
    env = {**os.environ, "GMAP_POLICY": "enforce", "GMAP_JOB": job["id"]}
    args = list(atlas_args)
    if "--values" not in args:
        pr = subprocess.run([sys.executable, str(HERE / "atlas.py"), "plan", str(spec), *args], capture_output=True, text=True, env=env, cwd=str(spec.parent))
        try:
            plan = json.loads(pr.stdout)
        except ValueError:
            plan = None
        if not isinstance(plan, dict) or not plan.get("ok"):
            why = "; ".join(f"{f.get('id')}: {f.get('message')}" for f in (plan or {}).get("findings") or []) or (pr.stderr or "").strip()[-600:]
            return pr.returncode or gc.EXIT_LINT, None, f"the atlas could not be planned: {why or 'atlas.py plan said nothing'}"
        vals = [str(v) for v in plan.get("values") or []][:ATLAS_DRAFT_PAGES]
        if vals:
            args += ["--values", ",".join(vals)]
    code, res, digest = _run_atlas(spec, spec.parent / "out" / "draft-atlas", env, "png,svg", args, draft=True)
    digest = _mark_draft_record(res, digest)
    return code, res, f"atlas draft: the first {ATLAS_DRAFT_PAGES} page(s) as pictures\n" + digest


def _fresh_draft_svg(job: dict) -> Path:
    """The job's draft SVG (build_map --draft, and a sheet, write it there): taken away before each draft, so a sheet's draft is never measured
    with an earlier print draft's SVG (audit RM-14)."""
    p = job_dir(job["id"]) / "draft.svg"
    try:
        p.unlink(missing_ok=True)
    except OSError:
        pass
    return p


def _packages_ready() -> list[str]:
    """5.25.0 (adoption A2): a background install the brief started is waited for (at most 150 s, inside one shell call); while it still
    runs the step says so and stops, to be run again. Nothing to say when there was no install."""
    import first_map
    st = first_map.wait_for_packages()
    if st == "still":
        return ["The map packages this workspace started installing at the brief are still installing (first_map.py packages shows the log).",
                "  Nothing is wrong: run the same step again in a moment. Tell the person in one line if it has been more than a few minutes."]
    return []


def cmd_draft(a) -> int:
    job = load(a.job)
    if not job.get("spec"):
        raise JobError("there is no MapSpec yet: gmap.py compose writes it")
    kind = build_kind(job, getattr(a, "as_kind", None))
    pk = _packages_ready()
    if pk:
        out(pk)
        return gc.EXIT_SERVICE
    # 5.22.0 (run day 8 TODO): a sheet or an atlas job drafted the print map; a sheet is drafted as itself (its panels fetch their own layers),
    # an atlas as its first pages, a page as the page
    pl, ok = prepare_data(job, ground=not a.no_ground) if kind in ("map", "web", "atlas", "sheet") else ([], True)
    if not ok:
        save(job)
        out(pl)
        return gc.EXIT_SERVICE
    if getattr(a, "rest", None) and kind != "atlas":
        pl = pl + [f"  note: what follows -- is for an atlas (atlas.py); {_a(kind_words(kind))} takes none, so it was left out"]
    draft_svg = _fresh_draft_svg(job)
    out_root = Path(job["spec"]).parent / "out"
    stand_in = None
    # 5.24.0 (spec one-contract W2; audit RM-01, RM-02, RM-14, REC-06): every main kind is drafted as itself and pictured: a page at its default
    # view in a browser (the print draft of the same MapSpec stands in when no browser can open it, and the draft says so), a sheet as PNG and
    # SVG, an atlas as its first pages. A page and a sheet are drafted in their own folder (out/draft-web, out/draft-sheet), so a draft never
    # replaces the finished files or their record.
    if kind == "atlas":
        code, res, digest = _draft_atlas(job, atlas_args_of(job, a))
    elif kind == "sheet":
        code, res, digest = _run_build(job, ["--formats", "png,svg"], kind="sheet", out_dir=out_root / "draft-sheet")
        digest = _mark_draft_record(res, digest)
    elif kind == "web":
        code, res, digest = _run_build(job, ["--formats", "html"], kind="web", out_dir=out_root / "draft-web")
        digest = _mark_draft_record(res, digest)
    else:
        code, res, digest = _run_build(job, ["--draft"])
    L = pl + ([f"Drafted as {_a(kind_words(kind))}"] if kind != "map" else []) + [digest]
    rec = {"at": now(), "exit": code, "blocked": bool((res or {}).get("blocked")), **({"kind": kind} if kind != "map" else {})}
    if res is None:
        job["drafts"].append(rec)
        save(job)
        out(L)
        return code or gc.EXIT_RUNTIME
    rec["deviations"] = (res.get("deviations") or {}).get("counts")
    rec["reverted"] = [r["key"] for r in (res.get("deviations") or {}).get("reverted") or [] if isinstance(r, dict)]
    if res.get("_result_path"):
        rec["result"] = res["_result_path"]
    files = [Path(f) for f in res.get("files") or []]
    shots = job_dir(job["id"]) / "shots" / f"draft-{len(job.get('drafts') or []) + 1}"
    mute = None
    if kind == "map":
        pic_ = next((f for f in files if f.name.endswith("_draft.png")), None) or next((f for f in files if f.suffix == ".png" and "_mute" not in f.name), None)
        mute = next((f for f in files if f.name.endswith("_mute.png")), None)
        if pic_ is None:
            stem = res.get("stem")
            cand = sorted(out_root.glob(f"{stem}*_draft.png")) if stem else []
            pic_ = cand[-1] if cand else None
            mute = mute or next(iter(sorted(out_root.glob(f"{stem}*_mute.png"))), None) if stem else mute
        pic = {"picture": pic_, "svg": draft_svg if draft_svg.is_file() else None} if pic_ is not None and pic_.is_file() else \
            {"picture": None, "why": "the draft wrote no picture"}
    else:
        pic = picture_of(job, kind, files, res.get("stem"), shots)
        if kind == "sheet" and pic.get("picture") is not None and draft_svg.is_file():
            pic["svg"] = draft_svg                          # the sheet's own SVG, written for this draft
            pic.pop("partial", None)
        if kind == "web" and pic.get("picture") is None and not res.get("blocked"):
            # no browser here: the print draft of the same MapSpec stands in for the picture, the readings and the cold read
            why = pic.get("why")
            sc, sres, _sd = _run_build(job, ["--draft", "--formats", "png"])
            sfiles = [Path(f) for f in (sres or {}).get("files") or []]
            sp = next((f for f in sfiles if f.name.endswith("_draft.png") and f.is_file()), None)
            if sp is not None:
                stand_in = why
                pic = {"picture": sp, "svg": draft_svg if draft_svg.is_file() else None,
                       "partial": f"the page could not be pictured here ({why}); these are the readings of the print draft of the same MapSpec, not of the page"}
                mute = next((f for f in sfiles if f.name.endswith("_mute.png") and f.is_file()), None)
                L += ["", f"The page could not be opened in a browser here ({why}). The print draft of the same MapSpec stands in for its picture, "
                      "its readings and its cold read; they are the map's, not the page's."]
    if pic.get("picture") is not None:
        try:
            rdg, rl = measure_readings(job, kind if not stand_in else "map", pic)
            if stand_in:
                rdg["stand_in"] = "print draft"
            rec["readings"] = rdg
            if rdg["flags"]:
                rl.append("  past its line: " + "; ".join(rdg["flags"]))
                rl += [f"  do: {d}" for d in reading_actions(rdg["flags"])]     # 5.25.12 (run 19, issue 55-13): a flag says what moves it
            if rdg.get("partial"):
                rl.append(f"  partial: {rdg['partial']}")
            if rec.get("result"):
                _put_readings(rec["result"], rdg, draft=True)
        except Exception as ex:  # noqa: BLE001 - readings are a help
            rl = [f"  the readings could not be made ({type(ex).__name__})"]
        pic_p = Path(pic["picture"])
        L += ["", "Readings (measurements of this draft, not grades)"] + (rl or ["  none could be made from this picture"])
        rec["picture"] = str(pic_p)
        rec["picture_sha"] = sha = picture_sha(pic_p)
        L += ["", f"Look at: {pic_p}" + (f"  and  {mute}" if mute else "")]
        if not any(d.get("picture") for d in job.get("drafts") or []):
            # 5.25.0 (adoption D2): the first picture goes to the person now, not only to the cold reader, with the time still to come
            import road_clock
            tm = job.get("timing") or {}
            L += [f"First picture: show {pic_p.name} to the person now, marked as a draft, and say the finished map is still due"
                  + (f" around {road_clock.clock(road_clock.parse(tm['ready_by']))} (in their own time zone)" if tm.get("ready_by") else "") + "."]
        # 5.5.0 (E-01): the cold read is made on the draft about to be built. A new picture gets a new packet; a cold read of an
        # earlier picture is marked stale (it used to be made once, on draft 1, and never again).
        prev = last_cold_packet(job)
        changed = bool(prev and prev.get("picture_sha") != sha)
        if changed and (job.get("cold_read") or {}).get("made"):
            job["cold_read"]["stale"] = True
            L += ["", "The cold read came back for an earlier draft; this picture has changed since, so that read is stale."]
        if (not a.no_cold and (prev is None or changed)) or a.cold:
            pk = cold_packet(job, [p for p in (pic_p, mute) if p is not None and p.is_file()][:1])
            if pk:
                rec["cold_asked"] = True
                rec["cold"] = pk
                L += ["", "Cold read (on the draft you mean to build): start a NEW agent with exactly this, and nothing else:",
                      f'  "Read the file {pk["prompt"]} and follow its instructions exactly. Do nothing else."',
                      "  Never answer it yourself and never tell that agent what the map is about. Then:",
                      f'  gmap.py cold --answer "{pk["answer"]}"',
                      "  With no way to start a fresh agent here, say so: gmap.py cold --none"]
    elif not rec["blocked"]:
        # 5.24.0 (audit RM-02): a draft with nothing to look at said nothing about it
        L += ["", f"No picture of this draft could be made ({pic.get('why')}): it has no readings and no cold-read packet. "
              "Look at the files themselves before you build."]
    job["drafts"].append(rec)
    log(job, "draft", "a draft was built", blocked=rec["blocked"])
    history_line(job, "draft", {**rec, "kind": kind})
    save(job)
    out(L + next_lines(_next_step(kind, "draft"), kind=kind))
    return code


def _cold_said(a) -> tuple[str | None, str | None]:
    """The reader's answer from --answer FILE (the fresh agent's JSON) or --text: (what they said the map tells, the outcome they saw)."""
    said, outcome = a.text, None
    if a.answer:
        try:
            doc = json.loads(Path(a.answer).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise JobError(f"{a.answer} is not there yet or is not JSON: the fresh agent writes it") from None
        said = next((str(doc[k]) for k in ("telling", "tells", "says", "message", "q1", "1") if isinstance(doc, dict) and doc.get(k)), None) or \
            (str(next(iter(doc.values()))) if isinstance(doc, dict) and doc else None)
        outcome = doc.get("outcome") if isinstance(doc, dict) else None
    if not said:
        raise JobError('give the reader\'s answer: --answer FILE (the agent\'s JSON) or --text "what they said the map tells"')
    return said, outcome


def _cold_of(job: dict, kind: str, a) -> int:
    """5.24.0 (spec one-contract W2; audit RM-07): the cold read of a deliverable made from the map (a video's poster, a deck's slide, a
    carousel's panels), kept on that deliverable's own entry, never in place of the map's."""
    b = next((x for x in reversed(job.get("builds") or []) if str(x.get("kind")) == kind and not _is_main(x)), None)
    if b is None:
        raise JobError(f"no {kind_words(kind)} has been made in this job: gmap.py make {kind}")
    if a.none:
        b["cold_read"] = {"made": False, "why": "no fresh agent could be started in this session", "at": now()}
        log(job, "make", f"no cold read of the {kind_words(kind)} was made", kind=kind)
        save(job)
        out([f"no cold read of the {kind_words(kind)} made (recorded). The grade step (gmap.py grade --of {kind}) still reads it cold first."])
        return gc.EXIT_OK
    if not isinstance(b.get("cold"), dict):
        raise JobError(f"the last {kind_words(kind)} has no cold-read packet (its kind has none, or no picture could be made): gmap.py grade --of {kind}")
    said, outcome = _cold_said(a)
    msg = spec_message(job)
    share = len({w for w in re.findall(r"[a-z0-9]{4,}", msg.lower())} & {w for w in re.findall(r"[a-z0-9]{4,}", said.lower())}) / \
        max(1, len({w for w in re.findall(r"[a-z0-9]{4,}", msg.lower())}))
    b["cold_read"] = {"made": True, "said": said[:600], "outcome_seen": outcome, "shared_words": round(share, 2), "at": now(),
                      "picture_sha": b["cold"].get("picture_sha"), "message": msg[:400]}
    log(job, "make", f"the cold read of the {kind_words(kind)} came back", kind=kind)
    save(job)
    L = [f"A stranger says the {kind_words(kind)} tells:", f"  {said[:400]}", "The message is:", f"  {msg}",
         f"  words of the message the stranger used: {round(100 * share)}%" + (f"; they took it to be for: {outcome}" if outcome else ""),
         f"If the two say different things, the {kind_words(kind)} is not showing the map's message: change what it shows (not the words), "
         f"then gmap.py make {kind} again."]
    out(L + next_lines(_next_step(kind, "make"), kind=kind))
    return gc.EXIT_OK


def cmd_cold(a) -> int:
    job = load(a.job)
    if getattr(a, "of", None):
        return _cold_of(job, a.of, a)
    msg = spec_message(job)
    if a.none:
        job["cold_read"] = {"made": False, "why": "no fresh agent could be started in this session", "at": now()}
        log(job, "draft", "no cold read was made")
        save(job)
        out(["no cold read made (recorded). The grade step (gmap.py grade) starts with a cold read of the finished map by a fresh agent."])
        return gc.EXIT_OK
    said, outcome = _cold_said(a)
    a_w = {w for w in re.findall(r"[a-z0-9]{4,}", msg.lower())}
    b_w = {w for w in re.findall(r"[a-z0-9]{4,}", said.lower())}
    share = len(a_w & b_w) / max(1, len(a_w))
    pk = last_cold_packet(job) or {}
    job["cold_read"] = {"made": True, "said": said[:600], "outcome_seen": outcome, "shared_words": round(share, 2), "at": now(),
                        "draft": pk.get("draft"), "picture_sha": pk.get("picture_sha"), "message": msg[:400]}
    log(job, "draft", "the cold read came back")
    save(job)
    L = ["A stranger says the map tells:", f"  {said[:400]}", "The message is:", f"  {msg}",
         f"  words of the message the stranger used: {round(100 * share)}%" + (f"; they took it to be for: {outcome}" if outcome else ""),
         "If the two say different things, the map is not showing its message: change the frame, the emphasis or the key (not the words), draft again.",
         "If they agree, build."]
    # 5.24.0 (audit RM-12): the build named next is the kind the last draft was (an atlas draft is followed by an atlas build)
    out(L + next_lines("build", kind=((job.get("drafts") or [{}])[-1] or {}).get("kind")))
    return gc.EXIT_OK


def cmd_build(a) -> int:
    job = load(a.job)
    if not job.get("spec"):
        raise JobError("there is no MapSpec yet: gmap.py compose writes it")
    kind = build_kind(job, getattr(a, "as_kind", None))          # 5.20.0 (run day 2, platform item 2)
    pk = _packages_ready()
    if pk:
        out(pk)
        return gc.EXIT_SERVICE
    a.formats = getattr(a, "formats", None) or KIND_FORMATS[kind]
    pl, ok = prepare_data(job)
    if not ok:
        save(job)
        out(pl)
        return gc.EXIT_SERVICE
    if getattr(a, "rest", None) and kind != "atlas":
        pl = pl + [f"  note: what follows -- is for an atlas (atlas.py); {_a(kind_words(kind))} takes none, so it was left out"]
    atlas_args = atlas_args_of(job, a)                     # 5.22.0: kept from the draft when the build names none
    code, res, digest = _run_build(job, ["--formats", a.formats] + (["--strict"] if a.strict else []) + (["--px", a.px] if getattr(a, "px", None) else []),
                                   kind=kind, atlas_args=atlas_args)
    L = pl + ([f"Built as {_a(kind_words(kind))} on the road (the standing rules enforced)"] if kind != "map" else []) + [digest]
    if cold_is_stale(job):           # 5.5.0: said, not refused; the grade step reads the finished map cold before it is handed over
        L += ["", "WARN the cold read is stale: it read an earlier draft. gmap.py draft --cold makes a packet for the latest picture."]
    elif not (job.get("cold_read") or {}).get("made") and (job.get("cold_read") or {}).get("made") is not False:
        # 5.25.11 (run 17, item 50 issue ao): an atlas was built with its draft's cold read never answered, and the road said so only after
        # the build. Said, not refused, at the build
        asked = any(d.get("cold_asked") for d in job.get("drafts") or [])
        L += ["", ("WARN the cold read the draft asked for has no answer yet: start the fresh agent with the draft's line, then gmap.py cold --answer "
                   "(or gmap.py cold --none when no fresh agent can be started)") if asked else
              "WARN no cold read was asked for: gmap.py draft makes the request on the picture you mean to build"]
    rec = {"at": now(), "exit": code, "formats": a.formats, "kind": kind}
    if res is not None:
        dev = res.get("deviations") or {}
        rec.update(files=res.get("files") or [], blocked=bool(res.get("blocked")), deviations=dev.get("counts"),
                   reverted=[r["key"] for r in dev.get("reverted") or [] if isinstance(r, dict)],
                   stem=res.get("stem"), not_applicable=(res.get("not_applicable") or {}).get("count", 0))
        # 5.24.0 (spec one-contract W2; audit RM-04, REC-02): the build keeps where its record is, so the grade writes its verdict there whatever
        # the files are (it was found only through a `.png` name)
        if res.get("_result_path"):
            rec["result"] = res["_result_path"]
        rec["changed_since_compose"] = spec_changes(job)[:60] if kind != "atlas" else []
        if rec["changed_since_compose"]:
            L += ["", f"Changed by hand since compose ({len(rec['changed_since_compose'])}): " + ", ".join(rec["changed_since_compose"][:12])
                  + (" ..." if len(rec["changed_since_compose"]) > 12 else "")]
        note_usage(job)
        # 5.20.0 (audit C1): the final map is measured as the draft was, and the readings go in the job and the result file.
        # 5.24.0 (spec one-contract W2; audit RM-02, RM-13, RM-17, REC-05): every kind with a picture is measured: an SVG-only or PDF-only map is
        # drawn for measuring, a page from its default view, an atlas from its first page; a PNG variant (transparent, social) is never the
        # map's picture. Readings from a picture alone are partial, and the record says which (MAP-READ-002).
        if rec["files"]:
            pic = picture_of(job, kind, rec["files"], rec.get("stem"), job_dir(job["id"]) / "shots" / f"build-{len(job.get('builds') or []) + 1}")
            if pic.get("picture") is not None:
                try:
                    rdg, _rl = measure_readings(job, kind, pic)
                    rec["readings"] = rdg
                    if rdg["flags"]:
                        L += ["", "Readings of the finished map past their line: " + "; ".join(rdg["flags"])]
                    if rdg.get("partial"):
                        L += ["", f"Readings are partial for {_a(kind_words(kind))}: {rdg['partial']}"]
                    # 5.20.0 (audit C2): a reading past its line is a finding of the map, WARN (never a BLOCK: the lines are not calibrated yet)
                    if rec.get("result") and not _put_readings(rec["result"], rdg):
                        L += [f"  (the readings could not be written into {rel(rec['result'])})"]
                except Exception as ex:  # noqa: BLE001 - readings are a help
                    rec["readings"] = {"error": type(ex).__name__}
            else:
                L += ["", f"No readings of this {kind_words(kind)}: {pic.get('why')}"]
    job["builds"].append(rec)
    log(job, "build", "the map was built", blocked=rec.get("blocked"))
    history_line(job, "build", rec)
    save(job)
    if res is not None and not res.get("blocked"):
        L += [""] + road_lines(road_of(job))
    if res is None or res.get("blocked") or code not in (0, None):
        # 5.20.1 (run day 3, item 7): a build that stopped is fixed and built again; the grade step comes after a finished map
        out(L + ["", "Next", f"Fix the MapSpec for the finding above (a BLOCK is a rule the map breaks), then: {_build_command(job, kind)}"])
        return code
    out(L + next_lines(_next_step(kind, "build"), kind=kind))
    return code


# ---------------------------------------------------------------------------------------------------------------- 5.20.0: the grade gate
def _q(job: dict, key: str | None = None) -> dict:
    """The grade's state for the job's main deliverable (job["quality"]), or for a deliverable made from it (job["quality_of"][key]): each keeps
    its own runs, verdict and repairs (5.24.0, spec one-contract W2: a graded video used to overwrite the map's verdict, RM-05)."""
    q = job.setdefault("quality", {}) if key is None else job.setdefault("quality_of", {}).setdefault(key, {})
    for k, v in (("runs", []), ("repairs", []), ("pending", []), ("backlog", [])):
        q.setdefault(k, v)
    return q


def _is_main(b: dict) -> bool:
    """A build of the job's main deliverable by gmap.py build (a print map, a page, a sheet, an atlas), never one made or recorded from it."""
    return (str(b.get("kind") or "map") in BUILD_KINDS or str(b.get("kind")) in ("cube", "polyhedral")) and not b.get("tool") \
        and b.get("via") in (None, "build")


def _usable(b: dict) -> bool:
    return b.get("blocked") is not True and b.get("exit") in (0, None) and bool(b.get("files"))


def _q_key(b: dict | None) -> str | None:
    """The key a made deliverable's grade is kept under: its kind and stem (None for the main deliverable)."""
    if not b or _is_main(b):
        return None
    stem = b.get("stem") or (Path(str((b.get("files") or ["x"])[0])).stem)
    return f"{b.get('kind')}:{stem}"


def _graded_build(job: dict, of: str | None = None) -> tuple[int | None, dict | None, str | None]:
    """The build the grade is for: the main deliverable's last finished, unblocked build (5.24.0, audit RM-05: never a video recorded after it),
    or with `of` the last made deliverable of that kind (`video.tour`, or `video` for any video) or the build that holds that file.
    -> (its 1-based index in job["builds"], the build, why there is none)."""
    builds = job.get("builds") or []
    if not of:
        for i in range(len(builds) - 1, -1, -1):
            if _is_main(builds[i]) and _usable(builds[i]):
                return i + 1, builds[i], None
        return None, None, "there is no finished, unblocked build to grade: gmap.py build first"
    try:
        kinds_ = set(deliver.kinds())
    except Exception:  # noqa: BLE001
        kinds_ = set(BUILD_KINDS)
    if of in kinds_ or any(k.startswith(of + ".") for k in kinds_):
        for i in range(len(builds) - 1, -1, -1):
            k = str(builds[i].get("kind") or "map")
            if (k == of or k.startswith(of + ".")) and _usable(builds[i]):
                return i + 1, builds[i], None
        return None, None, (f"the job has no finished {kind_words(of)} to grade: " + (f"gmap.py make {of}" if of in MADE_KINDS else
                                                                                        f"gmap.py build --as {of}" if of in BUILD_KINDS else "gmap.py make <kind>"))
    p = Path(of).expanduser()
    want = str(p.resolve()) if p.exists() else None
    for i in range(len(builds) - 1, -1, -1):
        for f in builds[i].get("files") or []:
            if (want and str(Path(str(f)).resolve()) == want) or Path(str(f)).name == p.name:
                return i + 1, builds[i], None
    if p.is_file():
        return None, None, f"{of} is not a deliverable of this job yet: gmap.py record {of} --kind <kind> records it, then grade it"
    return None, None, f"--of takes a kind ({', '.join(MADE_KINDS[:4])}, ...) or a file of the job; '{of}' is neither"


def _of_picture(of: str | None) -> Path | None:
    """5.25.13 (run 20, issue 59-10): `--of FILE` naming a picture of a build (an atlas's contact sheet) graded the build's main file (the
    atlas's pages) instead; the picture named is what is graded. None when `of` is a kind or not a picture."""
    if not of or of in MADE_KINDS or of in BUILD_KINDS:
        return None
    p = Path(of).expanduser()
    return p.resolve() if p.is_file() and p.suffix.lower() in (".png", ".svg", ".pdf") else None


def _gate_files(job: dict, of: str | None = None) -> tuple[list[str], str | None, int | None]:
    """The files the gate is handed for the build being graded, their hash and the build's index (a gate run belongs to one picture and one
    build). 5.21.7: a page (.html) is graded from its default views. 5.24.0 (spec one-contract W2; audit RUB-01, RM-13, REC-03, REC-05): by kind,
    from the registry's `grade.from`: a PNG with its SVG, an SVG alone, a PDF, one .html page, an atlas's combined PDF, a video, a carousel's
    panels; every picture has a hash (an SVG-only build hashes its SVG)."""
    idx, b, _why = _graded_build(job, of)
    if b is None:
        return [], None, None
    pic = _of_picture(of)
    fs = _picture_files(pic) if pic else _gate_pick(str(b.get("kind") or "map"), b.get("files") or [], b.get("stem"))
    return fs, _files_sha(fs), idx


def _picture_files(pic: Path) -> list[str]:
    """The picture named by --of, with its SVG beside it when it is a PNG (the readings measure the SVG)."""
    svg = pic.with_suffix(".svg")
    return [str(pic)] + ([str(svg)] if pic.suffix.lower() == ".png" and svg.is_file() else [])


def _gate_pick(kind: str, files: list, stem: str | None) -> list[str]:
    gs = _stage(kind, "grade")
    if isinstance(gs, dict) and "na" in gs:
        return []
    fr = [str(x).lower() for x in ((gs or {}).get("from") if isinstance(gs, dict) else None) or ["png", "svg", "pdf"]]
    fs: list[Path] = []
    for f in files or []:
        p = Path(str(f))
        fs += sorted(x for x in p.rglob("*") if x.is_file()) if p.is_dir() else ([p] if p.is_file() else [])
    for t in fr:
        if t in ("png", "svg"):
            if fr == ["png"] and _medium(kind) == "social":        # a carousel: its panels in order, one sequence
                got = sorted(f for f in fs if f.suffix.lower() == ".png" and not deliver.is_variant(f))
            else:
                got = [x for x in (_main_file(fs, stem, ".png") if "png" in fr else None, _main_file(fs, stem, ".svg") if "svg" in fr else None) if x]
            if got:
                return [str(x) for x in got]
        elif t == "pdf":
            pdfs = [f for f in fs if f.suffix.lower() == ".pdf" and f.parent.parent.name != "maps" and not deliver.is_variant(f)]
            pdf = (next((f for f in pdfs if f.stem == f.parent.name), None) or next(iter(pdfs), None)) if kind == "atlas" else _main_file(fs, stem, ".pdf")
            if pdf is not None:
                return [str(pdf)]
        elif t in ("html", "htm"):
            page = next((f for f in fs if f.suffix.lower() in (".html", ".htm")), None)
            if page is not None:
                return [str(page)]
        elif t in ("mp4", "video"):
            vids = [f for f in fs if f.suffix.lower() in deliver.VIDEO_EXT and "_draft" not in f.stem]
            # 5.25.7 (run 16, item 48.23): a video made only as a draft could never be graded (every *_draft file was passed over); with no
            # final cut, the draft is what is graded, and the grade says so
            vids = vids or [f for f in fs if f.suffix.lower() in deliver.VIDEO_EXT and not f.stem.endswith("_web")]
            # 5.25.13 (run 20, issue 58-24): a time-lapse made in two shapes was graded from its square cut (the first file found); the
            # landscape cut (the brief's slide) is the deliverable, the square one its social copy
            vids = sorted(vids, key=lambda f: (0 if re.search(r"_(slide|landscape|16x9)_", f.stem) else 1 if "square" not in f.stem else 2, f.name))
            vid = next((f for f in vids if f.suffix.lower() == ".mp4"), None) or next(iter(vids), None)
            if vid is not None:
                return [str(vid)]
    return []


def _files_sha(fs: list) -> str | None:
    """The hash a gate run is keyed by: the first file's (the PNG of a PNG and its SVG, an SVG alone, the PDF, the page, the video), or of a
    carousel's panels together."""
    if not fs:
        return None
    if len(fs) <= 2:
        return picture_sha(Path(fs[0]))
    return hashlib.sha256("".join(picture_sha(Path(f)) or "" for f in fs).encode()).hexdigest()[:16]


def _record_for(b: dict | None) -> Path | None:
    """A build's own result record: the path the build kept, else deliver.record_path of its files."""
    if not b:
        return None
    rp = b.get("result")
    if rp and Path(str(rp)).is_file():
        return Path(str(rp))
    for f in b.get("files") or []:
        got = own_record(f)
        if got is not None:
            return got
    return None


def _quality_block(q: dict, run: dict | None = None) -> dict:
    """The `quality` block of a result record (schemas/result.schema.json)."""
    graded = q.get("graded") is not False and bool(q.get("shipped"))
    sh = q.get("shipped") or {}
    return {"graded": graded, "why_not": None if graded else (q.get("why_not") or q.get("stop")), "floor_met": sh.get("floor_met") if graded else None,
            "first_run": q.get("first_run"), "shipped": q.get("shipped"), "stop": q.get("stop"), "statement": q.get("statement"),
            "repairs": q.get("repairs"), "graded_reads": sum(int(r.get("reads") or 0) for r in q.get("runs") or []),
            "picture_sha": (run or {}).get("picture_sha"), "rubric_version": sh.get("rubric_version")}


WHY_NOT = {"agent": "no fresh agent could be started in this session", "chromium": "the page could not be opened in a browser here (no Chromium)",
           "ffmpeg": "the video's frames could not be read here (no ffmpeg)"}


def _repair_check(job: dict, criterion: str, lever: str, full: str) -> None:
    """5.24.0 (spec one-contract W2; audit RUB-02, RUB-03): `gmap.py set ... --repair C` is a repair only when the last grade put C below the
    floor and the key is one of C's free levers (repair_plan); a lever that is a block (style, basemap, labels) takes its sub-keys. With no
    verdict, or after "floor met", every key used to pass and was counted a repair, never put back."""
    crit = str(criterion or "").strip().upper()
    qs = [q for q in [job.get("quality") or {}] + list((job.get("quality_of") or {}).values()) if isinstance(q, dict) and q.get("levers")]
    if not qs:
        raise JobError("--repair is for a map below the quality floor, and no grade of this job has named a repair (gmap.py grade names the "
                       "criteria and their levers). A default changed on the person's word: gmap.py set KEY=VALUE --asked \"<their words>\"")

    def covers(lv: str, key: str) -> bool:
        if key == lv or key.startswith(lv + "."):
            return True
        # 5.24.2 (run 10, item 29.9): a layer's key typed with its id (layers.cities.legend.nested) is the id-less lever's (layers.legend)
        ps = key.split(".")
        if len(ps) >= 3 and ps[0] == "layers" and lv.startswith("layers."):
            k2 = ".".join([ps[0]] + ps[2:])
            return k2 == lv or k2.startswith(lv + ".")
        return False
    lows = [x for q in qs for x in q.get("low") or []]
    if not lows:                                        # a verdict recorded before 5.24.0 kept the levers only
        if not any(covers(lv, k) for q in qs for lv in q["levers"] for k in (lever, full)):
            raise JobError(f"{lever} is not a lever of the criteria below the floor ({', '.join(sorted({x for q in qs for x in q['levers']}))}): gmap.py grade lists them")
        return
    hit = [x for x in lows if str(x.get("criterion")).upper() == crit]
    if not hit:
        raise JobError(f"{crit} is not a criterion below the floor in the last grade (below it: {', '.join(sorted({str(x.get('criterion')) for x in lows}))}); "
                       "a repair names the criterion it is for")
    free = [lv for x in hit for lv in x.get("free") or []]
    if not any(covers(lv, k) for lv in free for k in (lever, full)):
        hint = ""
        if any(lv.startswith("layers.") and (lv[7:] == lever or lever.startswith(lv[7:] + ".")) for lv in free):
            hint = f"; {lever} is a layer's key: gmap.py set --layer ID {lever}=VALUE --repair {crit}"
        raise JobError(f"{lever} is not a lever of {crit} ({', '.join(free) or 'none is free'}): gmap.py grade lists them{hint}")


def _verdict_lines(v: dict) -> list[str]:
    return [f"  Effectiveness {v.get('effectiveness')}, Craft {v.get('craft')} (floor {v['floor']['effectiveness']} / {v['floor']['craft']}, "
            f"target {v['target']['effectiveness']} / {v['target']['craft']}); works: {v.get('works')}; {v.get('reads')} graded read(s), rubric {v.get('rubric_version')}"] + \
           ([f"  limited by: {'; '.join(v['caps'])}"] if v.get("caps") else [])


def repair_plan(job: dict, low: list[dict]) -> list[dict]:
    """Per low criterion: the levers (policy.yaml levers by component) a repair may change, those held by an ask or by the person's text,
    the grader's repair notes, and the defaults that serve the criterion (policy `serves:`)."""
    spec = policy._norm_keys(gc.load_mapspec(Path(job["spec"])) or {})
    supplied = job["brief"].get("supplied") or []
    plan = []
    for c in low:
        lv = policy.levers(c.get("components") or [])
        free_, held_ = [], []
        for k in lv:
            why = policy.held(k, spec, supplied)
            (held_ if why else free_).append({"lever": k, **({"held": why} if why else {})})
        serving = [d["id"] for d in policy.serving(c["criterion"])]
        plan.append({**c, "free": [x["lever"] for x in free_], "held": held_, "serves": serving})
    return plan


def exhausted_statement(v: dict, plan: list[dict], why: str) -> str:
    """The plain statement a map ships with when it stays below the floor: the numbers, what holds each low criterion down, what would lift it."""
    parts = [f"This map ships below the quality floor (Effectiveness {v.get('effectiveness')}, Craft {v.get('craft')}; the floor is "
             f"{v['floor']['effectiveness']} / {v['floor']['craft']}): {why}."]
    for p in plan[:4]:
        hold = "; ".join(f"{h['lever']} ({h['held']})" for h in p["held"]) or "nothing a MapSpec key reaches"
        lift = (", ".join(p["free"][:3]) + " were tried" if p["free"] else "changing " + (p["held"][0]["lever"] if p["held"] else "the content"))
        note = f"; a reader suggested: {p['repairs'][0]['text']}" if p.get("repairs") else ""
        parts.append(f"{p['criterion']} {p['name']} scored {p['score']}: held by {hold}. What would lift it: {lift}{note}.")
    return " ".join(parts)


def _review_cold(job: dict, cr: dict):
    """The review's cold-read state. 5.24.3 (run day 12, i035.85 and i034.36): the grade step reads the finished map cold before its graded
    reads; when the draft's cold read is stale or was never made (every draft of a sheet blocked), the grade's cold read of the picture that
    shipped is the map's cold read ("grade"), not "not made yet"."""
    state = "stale" if cr.get("made") and (cr.get("stale") or cold_is_stale(job)) else cr.get("made")
    if state is True:
        return True
    q = job.get("quality") or {}
    try:
        _fs, now_sha, _i = _gate_files(job)
    except Exception:  # noqa: BLE001 - no finished build: the draft's state stands
        now_sha = None
    if any(r.get("state") not in (None, "reads") and (now_sha is None or r.get("picture_sha") == now_sha) for r in q.get("runs") or []):
        return "grade"
    return state


def cmd_grade(a) -> int:
    """The quality gate before hand-over (owner decisions, 2026-12-02): fresh agents grade the finished map; below the floor it is
    repaired through the levers no ask holds, at most twice, then ships, with a statement when the floor is still not met.
    5.24.0 (spec one-contract W2; audit RUB-01, RM-04, RM-05, RM-13, REC-02 to REC-05, RUB-18): every kind is graded from the files the registry
    names, `--of` grades a deliverable made from the map, the verdict goes into that deliverable's own record whatever its file type, and
    `--none --why` records why not for every kind."""
    import inspect

    import map_evaluate as me
    job = load(a.job)
    of = getattr(a, "of", None)
    idx, b, why_none = _graded_build(job, of)
    kind = str((b or {}).get("kind") or (of if of in MADE_KINDS or of in BUILD_KINDS else None) or build_kind(job))
    pic = _of_picture(of)
    main = (b is None and not of or (b is not None and _is_main(b))) and pic is None
    key = None if main else (f"{kind}:{pic.stem}" if pic is not None else (_q_key(b) or f"{kind}:"))
    q = _q(job, key)
    if key:
        q.update(kind=kind, stem=(b or {}).get("stem"))
    words = "map" if main and kind == "map" else kind_words(kind)
    if a.none:
        why = WHY_NOT.get(str(getattr(a, "why", None) or ""), None) or q.get("refused") or WHY_NOT["agent"]
        q.update(stop=f"not graded: {why}", graded=False, why_not=why, at=now())
        rp = _record_for(b)
        wrote = bool(rp) and deliver.update_record(rp, quality=_quality_block(q))
        log(job, "grade", "no graded read was made", kind=kind)
        history_line(job, "grade", {"at": now(), "exit": 0, "blocked": (b or {}).get("blocked"), "kind": kind, "stem": (b or {}).get("stem"),
                                    "quality": {"graded": False, "why_not": why}})
        save(job)
        L = [f"not graded (recorded): {why}. Say so when the {words} is handed over; the map trace grades it later."]
        L += [f"  written into its record: {rel(rp)}"] if wrote else (["  (no finished build yet: recorded in the job only)"] if b is None else
                                                                        ["  (it has no result record to write it into: recorded in the job only)"])
        out(L + next_lines("review", kind=kind))
        return gc.EXIT_OK
    if b is None:
        raise JobError(why_none or "there is no finished, unblocked build to grade: gmap.py build first")
    gs = _stage(kind, "grade")
    if isinstance(gs, dict) and "na" in gs:
        raise JobError(f"{_a(kind_words(kind))} is not graded ({gs['na']}); gmap.py grade --of {of or kind} --none --why agent records that it was not")
    files = _picture_files(pic) if pic is not None else _gate_pick(kind, b.get("files") or [], b.get("stem"))
    if not files:
        fr = ", ".join(str(x) for x in (gs or {}).get("from") or []) if isinstance(gs, dict) else "pictures"
        raise JobError(f"the gate cannot read any file of this {kind_words(kind)} ({', '.join(Path(str(f)).name for f in (b.get('files') or [])[:4])}; it "
                       f"reads {fr}): gmap.py grade{' --of ' + of if of else ''} --none --why agent records that it was not graded")
    sha = _files_sha(files)
    run = next((r for r in q["runs"] if r.get("picture_sha") == sha), None)
    L: list[str] = []
    if run is None:
        if q.get("stop") and q["runs"]:
            L.append(f"this picture is new since the {words} was graded; it is graded again")
            q.pop("stop", None)
        # the brief's outcome and intent reach the gate when the evaluator takes them (the evaluator's `card`, 5.24.0)
        card = {"outcome": job["brief"].get("outcome"), "intent": job["brief"].get("intent"), "message": spec_message(job), "kind": kind,
                "medium": _medium(kind, job["brief"].get("template")), **({"secondary": job["brief"]["secondary"]} if job["brief"].get("secondary") else {})}
        try:
            kw = {"card": card} if "card" in inspect.signature(me.gate_start).parameters else {}
        except (TypeError, ValueError):
            kw = {}
        try:
            g = me.gate_start(job["id"] if main else f"{job['id']}-{kind}" + (f"-{pic.stem}" if pic is not None else ""), files, len(q["runs"]) + 1, **kw)
        except Exception as ex:  # noqa: BLE001 - the evaluator's own refusal (MAP-EVAL-009: no Chromium) is the answer; anything else is raised
            if getattr(ex, "fid", None) != "MAP-EVAL-009":
                raise
            q["refused"] = f"{ex}"[:300]
            save(job)
            raise JobError(f"{ex.fid}: {ex}") from None
        run = {"run": g["run"], "picture_sha": sha, "build": idx, "kind": kind, "at": now(), "state": "reads"}
        q["runs"].append(run)
        save(job)
    if a.save:
        if not a.answer:
            raise JobError("--save READ needs --answer FILE (the fresh agent's JSON)")
        try:
            me.gate_save(run["run"], a.save, a.answer)
        except Exception as ex:  # noqa: BLE001
            raise JobError(f"the read could not be saved: {str(ex)[:300]}") from None
        L.append(f"saved {a.save}")
    v = me.gate_verdict(run["run"])
    run["state"] = v["state"]
    ofs = f" --of {of}" if of else ""
    if v["state"] in ("reads", "more"):
        if v["state"] == "more":
            run["first_read"] = v["first_read"]
            L.append(f"First graded read: Effectiveness {v['first_read']['effectiveness']}, Craft {v['first_read']['craft']}. {v['why']}.")
        L += ["", f"Reads to make. Each by a NEW agent, given exactly this and nothing else (never answer one yourself, never say what the {words} is about):"]
        for p in v["pending"]:
            # 5.25.10 (run day 18, issue 52-15): the static map's reads/ folder was missing, so the reading agent had to make it first
            try:
                Path(p["answer"]).parent.mkdir(parents=True, exist_ok=True)
            except OSError:
                pass
        for p in v["pending"][:3]:
            L.append(f'  {p["read"]}: "Read the file {p["prompt"]} and follow its instructions exactly. Do nothing else."')
            L.append(f'     then: gmap.py grade{ofs} --save {p["read"]} --answer "{p["answer"]}"')
        if len(v["pending"]) > 3:
            L.append(f"  ... {len(v['pending']) - 3} more after these")
        L.append(f"  The graded reads are written once the cold read is saved. With no way to start a fresh agent here: gmap.py grade{ofs} --none")
        save(job)
        out(L)
        return gc.EXIT_OK
    rp = _record_for(b)
    if v["state"] == "void":
        # 5.24.0 (spec one-contract W2; audit RUB-10, the evaluator's `void` verdict): no criterion was scored, so the map is not graded; it was
        # "exhausted ... held by an ask", which was not true, and the reads' findings were never shown
        why = "the reads were void (no criterion was scored)"
        q.update(stop=f"not graded: {why}", graded=False, why_not=why, at=now(), levers=[], low=[])
        if rp:
            deliver.update_record(rp, quality=_quality_block(q, run))
        L += [f"not graded: {why}. The reads say:"] + [f"  {f.get('id')} {f.get('severity')}: {str(f.get('message') or '')[:200]}" for f in (v.get("findings") or [])[:8]]
        L += ["  Start new reads (a NEW agent each), or record why it is not graded: gmap.py grade" + ofs + " --none --why agent"]
        log(job, "grade", "the reads were void", kind=kind)
        history_line(job, "grade", {"at": now(), "exit": 0, "blocked": False, "kind": kind, "stem": b.get("stem"), "quality": {"graded": False, "why_not": why}})
        save(job)
        out(L + next_lines("review", kind=kind))
        return gc.EXIT_OK
    # graded
    summary = {k: v.get(k) for k in ("effectiveness", "craft", "works", "caps", "reads", "floor_met", "target_met", "rubric_version")}
    run.update(summary)
    q["graded"] = True
    q.pop("why_not", None)
    if q.get("first_run") is None:
        q["first_run"] = dict(summary, first_read=v.get("first_read"))
    prev = next((r for r in reversed(q["runs"][:-1]) if r.get("state") == "graded"), None) if len(q["runs"]) > 1 else None
    if prev and q["pending"]:
        lo_prev = min(x for x in (prev.get("effectiveness"), prev.get("craft")) if x is not None)
        lo_now = min(x for x in (v.get("effectiveness"), v.get("craft")) if x is not None)
        for r in q["pending"]:
            q["repairs"].append({**r, "gain": round(lo_now - lo_prev, 2), "run": run["run"]})
        q["pending"] = []
    elif prev and not q["pending"] and prev.get("floor_met") is False:
        # 5.24.3 (run day 12, i036.58): a map below the floor repaired by a new MapSpec (adopted, or edited and built) and graded again was
        # recorded as "after 0 repair passes"; the new picture's grade is that repair's result
        lo_prev = min(x for x in (prev.get("effectiveness"), prev.get("craft")) if x is not None)
        lo_now = min(x for x in (v.get("effectiveness"), v.get("craft")) if x is not None)
        q["repairs"].append({"criterion": "ALL", "lever": "a new MapSpec (adopted or edited), built again", "gain": round(lo_now - lo_prev, 2),
                             "run": run["run"], "at": now()})
    q["shipped"] = summary
    L += [f"The {words} against the quality floor:"] + _verdict_lines(v)
    repairs_done = len({r["run"] for r in q["repairs"]})
    if v["floor_met"]:
        q["stop"] = "floor met"
        q["levers"] = []
        q["low"] = []
        if not v["target_met"]:
            q["backlog"] = [{"criterion": c["criterion"], "score": c["score"], "components": c["components"]} for c in v["low"]]
            L.append("  It clears the floor and ships as it is (no polishing in the session). Below the target: "
                     + ", ".join(f"{c['criterion']} {c['score']}" for c in v["low"][:6]) + " (kept for the plugin's backlog).")
        else:
            L.append("  It is above the target on both numbers and ships.")
        q.pop("statement", None)
    else:
        plan = repair_plan(job, v["low"])
        gain = None
        if prev:
            gain = round(min(v["effectiveness"] or 0, v["craft"] or 0) - min(prev.get("effectiveness") or 0, prev.get("craft") or 0), 2)
        stop = None
        if repairs_done >= v["max_repairs"]:
            stop = f"{repairs_done} repair passes were made (the most the contract allows)"
        elif gain is not None and gain < v["min_gain"]:
            stop = f"the last repair lifted the lower number by {gain} (under {v['min_gain']})"
        elif not any(p["free"] for p in plan):
            stop = "every criterion below the floor is held by an ask or by content the person supplied"
        if stop:
            q["stop"] = stop
            q["levers"] = []
            q["low"] = []
            q["statement"] = exhausted_statement(v, plan, stop)
            L += ["", f"Exhausted. The {words} ships with this statement (say it when you hand it over):", "  " + q["statement"]]
        else:
            q["levers"] = sorted({f for p in plan for f in p["free"]})
            q["low"] = [{"criterion": p["criterion"], "free": p["free"]} for p in plan]          # 5.24.0 (audit RUB-02): what --repair may name
            q.pop("stop", None)
            L += ["", f"Below the floor: repair it before it ships (pass {repairs_done + 1} of at most {v['max_repairs']}). Change only these levers, "
                  "each with the criterion it is for, then build and grade again:"]
            for p in plan:
                if not p["free"]:
                    continue
                L.append(f"  {p['criterion']} {p['name']} ({p['score']}): " + ", ".join(p["free"])
                         + (f"  (defaults that serve it: {', '.join(p['serves'][:3])})" if p.get("serves") else ""))      # 5.24.0 (RUB-20): serves: is read
                for r_ in p.get("repairs")[:2]:
                    L.append(f"     a reader's repair note: {r_['text']}")
            L += [("  gmap.py set <key>=<value> [--layer <id>] --repair <criterion>   then   gmap.py build   then   gmap.py grade" if main else
                   f"  gmap.py set <key>=<value> [--layer <id>] --repair <criterion>   then   gmap.py build, gmap.py make {kind}   then   gmap.py grade --of {kind}"),
                  "  Never change a key an ask holds. A new picture gets new fresh reads; the agent that builds never grades."]
    # 5.24.0 (spec one-contract W2; audit RM-04, REC-02): the verdict goes into the graded deliverable's own record, whatever its files are (it
    # reached the record only through a `.png` name), so the hand-off check and the person see it; and into the job (q above)
    if rp is None or not deliver.update_record(rp, quality=_quality_block(q, run)):
        L.append(f"  (the {words} has no result record to carry the verdict; it is in the job)")
    log(job, "grade", "the map was graded", floor_met=v["floor_met"], kind=kind)
    if v.get("written_now", True):      # 5.24.0 (spec one-contract W8; audits REC-13, RUB-12): a verdict read again writes no second row
        history_line(job, "grade", {"at": now(), "exit": 0, "blocked": False, "kind": kind, "stem": b.get("stem"),
                                    "quality": {"first_run": q.get("first_run"), "shipped": q.get("shipped"), "stop": q.get("stop"), "repairs": len(q["repairs"])}})
    save(job)
    out(L + ([] if q.get("levers") else next_lines("review", kind=kind)))
    return gc.EXIT_OK


# ---------------------------------------------------------------------------------------------------------------- the road, usage
def _grade_state(q: dict | None, kind: str) -> str:
    """One deliverable's grade as a phrase: graded and how, below the floor with its statement, not graded and why, or not graded yet."""
    q = q or {}
    gs = _stage(kind, "grade")
    if isinstance(gs, dict) and "na" in gs and not q:
        return f"not graded ({gs['na']})"
    if q.get("graded") is not False and q.get("shipped"):
        sh = q["shipped"]
        return (f"graded {sh.get('effectiveness')} / {sh.get('craft')}" + ("" if sh.get("floor_met") else ", below the floor (it ships with its statement)")
                + (f"; stopped: {q.get('stop')}" if q.get("stop") and q.get("stop") != "floor met" else ""))
    if q.get("stop"):
        return str(q["stop"])
    if q.get("runs"):
        return "grade started, reads to make (gmap.py grade" + ("" if kind in BUILD_KINDS else f" --of {kind}") + ")"
    return "not graded yet (gmap.py grade" + ("" if kind in BUILD_KINDS else f" --of {kind}") + ")"


def road_of(job: dict) -> dict:
    """How this map was made, from the job's own record (the road rubric's measures for one map).
    5.24.0 (spec one-contract W2; audit RM-15, REC-15): the deviations, put-backs and readings are the last build of the MAIN deliverable's
    (a video recorded after it took them over); every other deliverable is listed with its kind, files, blocked state and grade; a cold
    read of an earlier draft is "stale", not "made"."""
    data = job.get("data") or []
    refs = [n for n in job["needs"] if n.get("status") == "chosen" and not any(d.get("need") == n["theme"] for d in data)]
    doors = [d["door"] for d in data] + ["library layer"] * len(refs)
    steps = [d for d in data if d["door"] == "registered step"]
    builds = job.get("builds") or []
    # with no build of the main deliverable yet, the last deliverable made from the MapSpec stands in (a job that only made a video)
    printed = next((b for b in reversed(builds) if _is_main(b)), None) or (builds[-1] if builds else {})
    dev = printed.get("deviations") or {}
    seen = sum(len(n.get("candidates") or []) for n in job["needs"])
    used = sorted({n["chosen"] for n in job["needs"] if n.get("chosen")})
    enrich = job.get("enrich") or []
    offered = {e["theme"] for e in enrich}
    added = [n["theme"] for n in job["needs"] if n.get("added") and n["theme"] not in offered]
    # 5.20.0 (run day 1, items 1-3): the asks the build does not count (the sheet, the audience, an ask with no default behind it) are the
    # person's too: "asked 0" was printed for a job whose template and audience were asked
    brief_asked = sorted(set((job["brief"].get("chosen") or {}).keys()) | {x["set"] for x in job.get("asks") or [] if not policy.counted(x["set"])})
    made = []
    tried: list[dict] = []
    for b in builds:
        if _is_main(b):
            continue
        if not b.get("files") and b.get("exit") not in (0, None):
            # 5.25.7 (run 16, 46-7): a make that wrote nothing was listed as a deliverable with no files; it is a try that failed
            tried.append({"kind": str(b.get("kind") or "?"), "exit": b.get("exit")})
            continue
        k = str(b.get("kind") or "video")
        made.append({"kind": k, "files": [str(f) for f in b.get("files") or []], "blocked": b.get("blocked"), "via": b.get("via") or "record",
                     "grade": _grade_state((job.get("quality_of") or {}).get(_q_key(b) or ""), k if k in deliver.kinds() else "video.timelapse"),
                     # 5.24.0 (audit RM-07): its own cold read: made, said not made, asked and not answered, or none asked
                     "cold_read": (b.get("cold_read") or {}).get("made") if b.get("cold_read") else ("asked" if b.get("cold") else None)})
    cr = job.get("cold_read") or {}
    q = job.get("quality") or {}
    quality = {k: q.get(k) for k in ("first_run", "shipped", "repairs", "stop", "statement")} if job.get("quality") else None
    if quality and q.get("shipped"):
        graded_sha = next((r.get("picture_sha") for r in reversed(q.get("runs") or []) if r.get("state") == "graded"), None)
        try:
            _fs, now_sha, _i = _gate_files(job)
        except Exception:  # noqa: BLE001
            now_sha = None
        if graded_sha and now_sha and graded_sha != now_sha:
            quality["earlier_build"] = True
    out = {"job": job["id"], "main_kind": str(printed.get("kind") or build_kind(job)), "layers": len(doors), "through_the_door": len(doors),
            "by_door": {k: doors.count(k) for k in sorted(set(doors))},
            "asked_in_brief": brief_asked, "needs_added": added, "videos": len([m for m in made if m["kind"] == "video" or m["kind"].startswith("video.")]),
            "made": made,
            # 5.25.6 (run 13, item 37): one row a step, with its outputs; a step with three outputs was listed three times with its inputs
            "registered_steps": _steps_once(steps),
            "sources_seen": seen, "sources_taken": used, "needs": len(job["needs"]), "enrichment": {"offered": len(enrich), "accepted": sum(1 for e in enrich if e.get("answer") == "accepted") + len(added),
                                                                                             "declined": sum(1 for e in enrich if e.get("answer") == "declined")},
            "deviations": dev or None, "put_back": printed.get("reverted") or [],
            "cold_read": _review_cold(job, cr),
            "drafts": len(job.get("drafts") or []), "builds": len(builds),
            # 5.20.0 (audit C4): a draft that BLOCKed is a retry, counted apart from the drafts that could be looked at
            "drafts_blocked": sum(1 for d in job.get("drafts") or [] if d.get("blocked") or d.get("exit") not in (0, None)),
            "builds_blocked": sum(1 for b in builds if b.get("blocked") or b.get("exit") not in (0, None)),
            "readings_final": (printed.get("readings") or {}).get("values"),
            "readings_flags": (printed.get("readings") or {}).get("flags") or [],
            "readings_partial": (printed.get("readings") or {}).get("partial"),
            "changed_since_compose": len(printed.get("changed_since_compose") or []),
            # 5.20.0 (the quality contract): first-run and shipped numbers, the repairs and why the loop stopped
            "quality": quality,
            # 5.25.13 (run 20, issue 59-15): a job whose atlas was handed over as its contact sheet or its time-lapse read "not graded yet"
            # though that deliverable was graded; the other graded deliverables are named on the quality line
            "graded_other": {k: v["shipped"] for k, v in (job.get("quality_of") or {}).items() if isinstance(v, dict) and v.get("shipped")}}
    # 5.24.0 (audit RUB-13): a file layer the MapSpec names by hand, with no data record, came in outside the door: "N of N" counts it
    try:
        spec_ = gc.load_mapspec(Path(job["spec"])) if job.get("spec") and Path(job["spec"]).is_file() else {}
    except Exception:  # noqa: BLE001 - a MapSpec that cannot be read is gmap.py check's to say
        spec_ = {}
    held = {str(d.get("layer") or d.get("name")) for d in data}
    outside = [str(ly.get("id")) for ly in (spec_ or {}).get("layers") or [] if isinstance(ly, dict) and (ly.get("source") or {}).get("type") == "file"
               and str(ly.get("id")) not in held
               and not any(str(d.get("path") or "").endswith(str((ly.get("source") or {}).get("path") or "\0")) for d in data)
               and not _tool_record_beside(Path(job["spec"]).parent, (ly.get("source") or {}).get("path"))]
    # 5.25.7 (run 16, 46-8): a library layer the MapSpec draws that no need chose (the lakes compose added under a city map) came through the
    # door too; "1 of 1" was said of a map of 2 layers
    spec_refs = sum(1 for ly in (spec_ or {}).get("layers") or [] if isinstance(ly, dict) and (ly.get("source") or {}).get("type") == "ref")
    lib_doors = sum(1 for d_ in doors if "library" in str(d_))
    if spec_refs > lib_doors:
        doors += ["library layer"] * (spec_refs - lib_doors)
        out["through_the_door"] = len(doors)
        out["by_door"] = {k: doors.count(k) for k in sorted(set(doors))}
    out["layers"] = len(doors) + len(outside)
    out["outside_the_door"] = outside
    out["tried"] = tried
    return out


def road_lines(r: dict) -> list[str]:
    d = r.get("deviations") or {}
    L = [f"Road (job {r['job']})",
         f"  layers through the plugin's door: {r['through_the_door']} of {r['layers']}  (" + ", ".join(f"{k}: {v}" for k, v in r["by_door"].items()) + ")"
         + (f"; outside it: {', '.join(r['outside_the_door'])}" if r.get("outside_the_door") else ""),
         f"  sources seen {r['sources_seen']}, taken {len(r['sources_taken'])} for {r['needs']} need(s); also offered {r['enrichment']['offered']} "
         f"(accepted {r['enrichment']['accepted']}, declined {r['enrichment']['declined']})"
         + (f"; needs added after the brief: {', '.join(r['needs_added'])}" if r.get("needs_added") else ""),
         "  deviations from the defaults: " + (f"asked {d.get('asked', 0) + len(r.get('asked_in_brief') or [])}, intent {d.get('intent', 0)}, "
                                               + (f"repair {d['repair']}, " if d.get("repair") else "")       # 5.24.0 (audit RUB-02): repairs were not in the line
                                               + f"unexplained {d.get('unexplained', 0)}" if d else "not known yet")
         + (f" (asked in the brief: {', '.join(r['asked_in_brief'])})" if d and r.get("asked_in_brief") else "")
         + (f"; put back: {', '.join(r['put_back'])}" if r["put_back"] else ""),
         f"  registered steps (candidate ops): {len(r['registered_steps'])}" + (": " + ", ".join(s["name"] for s in r["registered_steps"]) if r["registered_steps"] else ""),
         "  cold read: " + {True: "made", False: "not made (no fresh agent here)", None: "not made yet",
                            "stale": "made, but on an earlier draft (stale): gmap.py draft --cold asks for one on the latest",
                            "grade": "made by the grade step on the finished map"}.get(r["cold_read"], str(r["cold_read"])),
         f"  drafts: {r['drafts']} ({r.get('drafts_blocked', 0)} stopped by a BLOCK); builds: {r['builds']} ({r.get('builds_blocked', 0)} stopped)"
         + (f", of them {r['videos']} video(s) made from the MapSpec" if r.get("videos") else "")
         + (f"; {len(r['made']) - r.get('videos', 0)} other deliverable(s) made from it" if len(r.get("made") or []) > r.get("videos", 0) else "")]
    if r.get("readings_flags"):
        L.append("  readings past their line: " + "; ".join(r["readings_flags"]))
    if r.get("readings_partial"):
        L.append(f"  readings partial: {r['readings_partial']}")
    if r.get("changed_since_compose"):
        L.append(f"  MapSpec keys changed by hand after compose: {r['changed_since_compose']}")
    q = r.get("quality") or {}
    if q.get("first_run"):
        fr, sh = q["first_run"], q.get("shipped") or {}
        L.append(f"  quality: first run Effectiveness {fr.get('effectiveness')} / Craft {fr.get('craft')}; shipped {sh.get('effectiveness')} / {sh.get('craft')}"
                 f" after {len({x['run'] for x in q.get('repairs') or []})} repair pass(es); stopped: {q.get('stop') or 'not yet'}")
        if q.get("statement"):
            L.append(f"  statement: {q['statement']}")
        if q.get("earlier_build"):
            L.append("  note: that grade was of an earlier build; this one is not graded yet (gmap.py grade)")
    elif q.get("stop"):
        L.append(f"  quality: {q['stop']}")
    elif r.get("graded_other"):
        L.append("  quality: the main build is not graded itself; graded from it: " + "; ".join(
            f"{k.rstrip(':')} {v.get('effectiveness')} / {v.get('craft')}" for k, v in r["graded_other"].items()))
    else:
        L.append("  quality: not graded yet (gmap.py grade)")
    # 5.24.0 (spec one-contract W2; audit RM-15, REC-04, REC-10): each deliverable made from the map, with its kind, files, checks and grade
    if r.get("tried"):
        L.append("  tried and made nothing: " + ", ".join(f"{t['kind']} (exit {t['exit']})" for t in r["tried"]) + " (not deliverables)")
    for m in r.get("made") or []:
        names = ", ".join(Path(f).name for f in m["files"][:3]) + (f" and {len(m['files']) - 3} more" if len(m["files"]) > 3 else "")
        chk = {True: "BLOCKED", False: "built clean of BLOCKs", None: "blocked or not: not known (no result record)"}.get(m.get("blocked"), str(m.get("blocked")))
        cold = {True: "; read cold", False: "; no cold read (said)", "asked": "; cold read asked, not answered (gmap.py cold --of " + m["kind"] + ")"}.get(m.get("cold_read"), "")
        L.append(f"  {kind_words(m['kind'])} ({m['kind']}): {names}; {chk}; {m['grade']}{cold}")
    return L


def history_line(job: dict, step: str, rec: dict) -> None:
    """5.20.0 (audit C6): one line per draft or build in <workdir>/builds.jsonl, so maps can be compared across jobs and sessions.
    5.24.0 (spec one-contract W2; audit RM-21): `kind` is the deliverable's kind (map, web, atlas, video.tour, ...) and `step` the road's step
    (draft, build, grade, make, record); `kind` used to hold the step."""
    try:
        kind = rec.get("kind") or (build_kind(job) if job.get("spec") else "map")
        row = {"at": rec.get("at") or now(), "job": job["id"], "step": step, "kind": kind, "intent": job["brief"].get("intent"), "geography": job.get("geography"),
               "plugin_version": _version(), "exit": rec.get("exit"), "blocked": rec.get("blocked"), "deviations": rec.get("deviations"),
               "reverted": rec.get("reverted") or [], "readings": (rec.get("readings") or {}).get("values"),
               "flags": (rec.get("readings") or {}).get("flags") or [], "stem": rec.get("stem"), "formats": rec.get("formats"),
               "changed_since_compose": len(rec.get("changed_since_compose") or []), **({"quality": rec["quality"]} if rec.get("quality") else {})}
        p = gc.workdir(create=True) / "builds.jsonl"
        with open(p, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, default=str) + "\n")
    except Exception:  # noqa: BLE001 - history is a help
        pass


def usage_path() -> Path:
    return gc.workdir(create=True) / "usage.json"


def note_usage(job: dict) -> None:
    """Which library entries each job saw and took, kept beside the jobs, so a source nobody ever takes can be found (themes.py, usage)."""
    p = usage_path()
    try:
        doc = json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}
    except ValueError:
        doc = {}
    jobs = doc.setdefault("jobs", {})
    steps = {}
    for d in job.get("data") or []:                      # 5.20.0 (run day 2, item 7): the job's registered steps by name, once each
        if d.get("door") == "registered step":
            nm = d.get("step") or d["name"]
            steps.setdefault(step_key(nm, d.get("script")), {"name": nm, "script": d.get("script"), "script_sha256": d.get("script_sha256"),
                                                         "libraries": d.get("libraries") or []})
    jobs[job["id"]] = {"at": now(), "taken": sorted({n["chosen"] for n in job["needs"] if n.get("chosen")}),
                       "seen": sorted({c["id"] for n in job["needs"] for c in n.get("candidates") or []}),
                       **({"steps": sorted(steps.values(), key=lambda s: s["name"])} if steps else {})}
    p.write_text(json.dumps(doc, indent=1), encoding="utf-8")


def _steps_once(steps: list[dict]) -> list[dict]:
    by: dict = {}
    for d in steps:
        nm = d.get("step") or d["name"]
        r = by.setdefault(nm, {"name": nm, "libraries": [], "outputs": [], "inputs": []})
        r["outputs"].append(d["name"])
        r["libraries"] = sorted(set(r["libraries"]) | set(d.get("libraries") or []))
        for i in d.get("inputs") or []:
            if i not in r["inputs"]:
                r["inputs"].append(i)
    return list(by.values())


PROMOTE_AT = 3          # 5.20.0 (run day 2, item 7): a registered step seen in this many jobs becomes an op


def step_key(name: str, script: str | None = None) -> str:
    """A registered step's name across jobs: the name the session gave it, in lower case with - and _ alike (junctions, Junctions-1 and
    junctions_1 are one step); the script's file name stands in when the name is only a number."""
    n = re.sub(r"[-_\s]+", "_", str(name or "").strip().lower())
    n = re.sub(r"_?\d+$", "", n) or re.sub(r"\.py$", "", str(script or "step").lower())
    return n


def step_tally(doc: dict) -> list[dict]:
    """5.20.0 (run day 2, item 7): the registered steps across the jobs on record, by name: [{name, jobs, scripts, libraries, promote, op}],
    commonest first. A step in PROMOTE_AT jobs or more is to become an op; `op` names the op of the same name when geo_ops already has one."""
    by: dict = {}
    for jid, j in (doc.get("jobs") or {}).items():
        for s in j.get("steps") or []:
            k = step_key(s.get("name"), s.get("script"))
            t = by.setdefault(k, {"name": k, "jobs": [], "scripts": [], "libraries": []})
            if jid not in t["jobs"]:
                t["jobs"].append(jid)
            if s.get("script") and s["script"] not in t["scripts"]:
                t["scripts"].append(s["script"])
            t["libraries"] = sorted(set(t["libraries"]) | set(s.get("libraries") or []))
    try:
        import geo_ops
        ops = set(geo_ops.OPS)
    except Exception:  # noqa: BLE001
        ops = set()
    out_ = []
    for t in by.values():
        t["promote"] = len(t["jobs"]) >= PROMOTE_AT
        t["op"] = t["name"] if t["name"] in ops else None
        out_.append(t)
    return sorted(out_, key=lambda t: (-len(t["jobs"]), t["name"]))


def promote_steps(doc: dict, tally: list[dict]) -> list[dict]:
    """The steps that reached PROMOTE_AT jobs, recorded once in usage.json under `promoted` (with the jobs and scripts that carried it), so the
    maintainer builds the op from the scripts and the next session is told to use the op instead of a step. -> the newly promoted."""
    rec = doc.setdefault("promoted", {})
    new = []
    for t in tally:
        if t["promote"] and t["name"] not in rec:
            rec[t["name"]] = {"at": now(), "jobs": list(t["jobs"]), "scripts": list(t["scripts"]), "libraries": list(t["libraries"]),
                              "op": t["op"], "status": "an op in geo_analyze" if t["op"] else "to be built as an op (geo_ops.OPS, with its docs)"}
            new.append(t)
    return new


def cmd_usage(a) -> int:
    p = usage_path()
    doc = json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {"jobs": {}}
    taken: dict = {}
    seen: dict = {}
    for j in doc["jobs"].values():
        for e in j.get("taken") or []:
            taken[e] = taken.get(e, 0) + 1
        for e in j.get("seen") or []:
            seen[e] = seen.get(e, 0) + 1
    never = sorted(e for e in seen if e not in taken)
    L = [f"{len(doc['jobs'])} job(s) on record here; {len(taken)} library entries taken, {len(never)} seen and never taken"]
    L += [f"  taken {n}x: {e}" for e, n in sorted(taken.items(), key=lambda kv: -kv[1])[:15]]
    if never:
        L.append("  seen on a sheet and never taken: " + ", ".join(never[:12]))
    tally = step_tally(doc)                               # 5.20.0 (run day 2, item 7): the registered steps by name across jobs
    if tally:
        L.append(f"  registered steps by name ({len(tally)}; one in {PROMOTE_AT} jobs becomes an op):")
        for t in tally[:15]:
            L.append(f"    {t['name']}: {len(t['jobs'])} job(s)" + (f" ({', '.join(t['scripts'][:3])})" if t["scripts"] else "")
                     + (f"  -> use the op {t['op']} (gmap.py data derive NAME --op {t['op']})" if t["op"] else "  -> PROMOTE: build it as an op" if t["promote"] else ""))
        new = promote_steps(doc, tally)
        if new:
            p.write_text(json.dumps(doc, indent=1), encoding="utf-8")
            L.append("  promoted now (recorded in usage.json, `promoted`): " + ", ".join(t["name"] for t in new))
    out(L)
    return gc.EXIT_OK


VIDEO_EXT = (".mp4", ".gif", ".webm", ".mov")


def _deliverable_rec(kind: str, files: list[Path], rp: Path | None, *, tool: str | None, via: str, exit_: int = 0, spec=None) -> dict:
    """A deliverable made from the job's map, as an entry of job["builds"]: its kind, files and record; blocked as its record says, else
    None (never "not blocked" without a record that says so: audit BLD-15). With no record, the deviations are the MapSpec's as a build
    counts them (the intent applied, audit RM-15), and the entry says so."""
    doc = deliver.read_record(rp) if rp else None
    dev = (doc or {}).get("deviations") if isinstance((doc or {}).get("deviations"), dict) else {}
    if not dev and spec:
        try:
            pol = policy.on_build(policy._norm_keys(gc.load_mapspec(Path(str(spec)))))
            dev = {"counts": (pol.get("dev") or {}).get("counts"), "reverted": [], "of": "the MapSpec (the file has no record of its own)"}
        except Exception:  # noqa: BLE001 - not known, and said as not known
            dev = {}
    rec = {"at": now(), "exit": exit_, "kind": kind, "via": via, "files": [str(p) for p in files],
           "formats": ",".join(sorted({p.suffix.lstrip(".").lower() for p in files if p.suffix})), "result": str(rp) if rp else None,
           "blocked": doc.get("blocked") if isinstance((doc or {}).get("blocked"), bool) else None,
           "deviations": dev.get("counts") if dev else None, "reverted": [r.get("key") for r in dev.get("reverted") or [] if isinstance(r, dict)] if dev else [],
           **({"deviations_of": dev["of"]} if dev.get("of") else {}),
           "stem": (doc or {}).get("stem") or deliver._stem_of(files[0].name) if files else None}
    if tool:
        rec["tool"] = tool
    if doc and isinstance(doc.get("readings"), dict):
        rec["readings"] = doc["readings"]
    return rec


def _record_lines(rec: dict) -> list[str]:
    L = [f"  recorded as a build of the job: {_a(kind_words(rec['kind']))} ({rec['kind']}) made from its MapSpec: " + ", ".join(rel(f) for f in rec["files"][:4])
         + (f" and {len(rec['files']) - 4} more" if len(rec["files"]) > 4 else "")]
    if rec.get("result") is None:
        L.append("    no result record beside it (made off the road, or its record did not travel with it): whether it is blocked is not known; say so")
    else:
        L.append(f"    its record: {rel(rec['result'])} ({'BLOCKED' if rec.get('blocked') else 'no BLOCK' if rec.get('blocked') is False else 'blocked: not said'})")
    return L


def _kind_of_tool(tool: str | None, p: Path) -> str | None:
    """The kind a file is when the tool that made it is named and it has no record: the registry's kind of that builder that writes this file
    type (views_anim and an .mp4: a camera tour)."""
    if not tool:
        return None
    name = Path(str(tool)).stem
    return next((n for n, k in deliver.kinds().items() if Path(str(k.get("builder") or "")).stem == name and not k.get("main")
                 and p.suffix.lower() in deliver.extensions(n)), None)


def record_files(job: dict, files: list[Path], kind: str | None = None, tool: str | None = None, via: str = "record") -> tuple[list[str], list[dict]]:
    """5.24.0 (spec one-contract W2; audit SK-16, BLD-15, REC-10, RM-15): files made from the job's map by another tool (or found under
    out/), recorded as deliverables of the job with their kind: the one given, else their record's, else the file type's (a deck is slides, a
    KMZ a data export), each with its record; files that share a record are one deliverable. -> (lines said, the entries added)."""
    have = {str(Path(str(f)).resolve()) for b in job.get("builds") or [] for f in b.get("files") or []}
    new = [p.resolve() for p in files if p.is_file() and str(p.resolve()) not in have]
    groups: dict = {}
    for p in new:
        rp = own_record(p)
        doc = deliver.read_record(rp) if rp else None
        k = kind or str((doc or {}).get("kind") or "") or _kind_of_tool(tool, p) or deliver.kind_of_file(p)
        if k not in deliver.kinds():
            k = deliver.kind_of_file(p)
        groups.setdefault((k, str(rp) if rp else None), []).append(p)
    L: list[str] = []
    added = []
    for (k, rp), ps in groups.items():
        rec = _deliverable_rec(k, ps, Path(rp) if rp else None, tool=tool, via=via, spec=job.get("spec"))
        job["builds"].append(rec)
        added.append(rec)
        log(job, "build", f"{len(ps)} file(s) of {_a(kind_words(k))} made from the MapSpec recorded", tool=tool, kind=k)
        history_line(job, via, rec)
        L += _record_lines(rec)
    return L, added


def record_videos(job: dict, files: list[Path] | None = None, tool: str | None = None) -> list[str]:
    """5.20.0 (run day 1, items 1-3): a video made from the job's MapSpec by another tool (an atlas rollout, a views tour, an events video)
    is a build of the job. With no files given, the videos in the MapSpec's out/ folder written since the job began (a draft video is not a
    deliverable and is left out). 5.24.0: recorded through record_files, with their kind and record."""
    if not job.get("spec"):
        return []
    spec_p = Path(job["spec"])
    if files is None:
        try:
            t0 = dt.datetime.fromisoformat(job["created"]).timestamp()
        except (KeyError, ValueError):
            t0 = 0.0
        try:
            files = sorted(p for p in (spec_p.parent / "out").rglob("*") if p.suffix.lower() in VIDEO_EXT and p.stat().st_mtime >= t0
                           and ".frames" not in p.parts and "_draft" not in p.stem)
        except OSError:
            files = []
    return record_files(job, list(files), None, tool)[0]


def cmd_record(a) -> int:
    job = load(a.job)
    if not job.get("spec"):
        raise JobError("there is no MapSpec yet: a file is recorded against a job's map (gmap.py compose or adopt first)")
    files = [Path(f).expanduser() for f in a.files]
    missing = [str(f) for f in files if not f.is_file()]
    if missing:
        raise JobError(f"not a file here: {', '.join(missing)}")
    L, added = record_files(job, files, getattr(a, "kind", None), a.tool)
    save(job)
    if not added:
        out(["already recorded"])
        return gc.EXIT_OK
    k = added[-1]["kind"]
    out(L + next_lines(_next_step(k, "make"), kind=k))
    return gc.EXIT_OK


def _make_argv(cmd: str, subs: dict, rest: list[str]) -> list[str]:
    """A registry `command:` as the argument list the road runs: {args} becomes what followed `--`; the other {names} are filled in."""
    import shlex
    toks = []
    for t in shlex.split(cmd):
        if t == "{args}":
            toks += rest
            continue
        for k, v in subs.items():
            t = t.replace("{" + k + "}", str(v))
        toks.append(t)
    return [sys.executable, str(HERE / toks[0]), *toks[1:]]


def _files_said(stdout: str, doc, base: Path, exts: tuple, since: float, out_dir: Path) -> list[Path]:
    """The files a builder made, when it wrote no record: the paths in its JSON answer and its `file:` lines, else the new files of the kind's
    types in its output folder."""
    got: list[str] = []

    def walk(x):
        if isinstance(x, str):
            got.append(x)
        elif isinstance(x, dict):
            for v in x.values():
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)
    walk(doc)
    got += re.findall(r"^\s*file: (.+?)\s*$", stdout or "", re.M)
    fs = []
    for g in got:
        p = Path(g) if Path(g).is_absolute() else base / g
        if p.suffix.lower() in exts and p.is_file() and p not in fs:
            fs.append(p)
    if not fs and out_dir.is_dir():
        fs = sorted(p for p in out_dir.rglob("*") if p.is_file() and p.suffix.lower() in exts and p.stat().st_mtime >= since - 1)
    return fs


def _video_spec(spec: Path, kind: str) -> tuple[Path, str | None]:
    """5.25.12 (run 19, issue 56-19): a job's subtitle written for its web page ('click a tract for income') was carried into its video. For a
    video, the title's and subtitle's clauses that speak of the page are left out, in a copy of the MapSpec beside it (relative paths hold).
    -> (the MapSpec the maker reads, a note or None)."""
    if not str(kind).startswith("video."):
        return spec, None
    try:
        import text_lint
        import yaml
        doc = gc.load_mapspec(spec)
        el = ((doc.get("elements") or {}).get("title") or {})
        gone = []
        for k_ in ("text", "subtitle"):
            if isinstance(el.get(k_), str):
                new, cut = text_lint.strip_page_words(el[k_])
                if cut:
                    gone += cut
                    if new:
                        el[k_] = new
                    else:
                        el.pop(k_, None)
        if not gone:
            return spec, None
        cp = spec.with_name(f".{spec.stem}.video{spec.suffix}")
        cp.write_text(yaml.safe_dump(doc, sort_keys=False, allow_unicode=True), encoding="utf-8")
        return cp, f"  the video leaves out the page's words ({'; '.join(repr(g) for g in gone)}): a video cannot be clicked"
    except Exception:  # noqa: BLE001 - the MapSpec as it is; MAP-TEXT-015 still names the words
        return spec, None


def _same_path(x, spec: Path) -> bool:
    """Whether a path given by hand is the job's MapSpec, from the shell's folder or from the MapSpec's own."""
    p = Path(str(x)).expanduser()
    return any(c.resolve() == spec.resolve() for c in ([p] if p.is_absolute() else [Path.cwd() / p, spec.parent / p]))


def cmd_make(a) -> int:
    """5.24.0 (spec one-contract W2; audit RM-06, RM-07, RM-19, BLD-06, BLD-15, REC-10): a deliverable made FROM the job's map (a video, slides,
    a story output, an export) by its builder from the registry, with the job's rules enforced (GMAP_POLICY=enforce, GMAP_JOB, GMAP_ROAD=1),
    recorded in the job with its kind and its record, so it can be graded (gmap.py grade --of KIND) and reviewed. `--files` records files a
    pipeline or another route made (a kind with no command)."""
    import time
    job = load(a.job)
    if not job.get("spec"):
        raise JobError("there is no MapSpec yet: gmap.py compose writes it, then gmap.py build")
    kind = a.kind
    k = deliver.kind(kind)
    spec = Path(job["spec"])
    # 5.27.0 (first pass 5-41): `make story.page -- map.yaml`: the road passes the job's own MapSpec, so naming it again is no second input
    rest = [x for x in getattr(a, "rest", None) or [] if not (str(x).endswith((".yaml", ".yml")) and _same_path(x, spec))]
    if a.files:
        files = [Path(f).expanduser() for f in a.files]
        missing = [str(f) for f in files if not f.is_file()]
        if missing:
            raise JobError(f"not a file here: {', '.join(missing)}")
        L, added = record_files(job, files, kind, k.get("builder"), via="make")
        save(job)
        if not added:
            out(["already recorded"])
            return gc.EXIT_OK
        out(L + next_lines(_next_step(kind, "make"), kind=kind))
        return gc.EXIT_OK
    cmd = k.get("command")
    if not cmd:
        raise JobError(f"{_a(kind_words(kind))} has no builder the road runs (it is made by a pipeline or another tool): record its files with "
                       f"gmap.py make {kind} --files FILE ...")
    mains = [b for b in job.get("builds") or [] if _is_main(b) and _usable(b)]
    last = mains[-1] if mains else {}
    bf = [Path(str(f)) for b in reversed(mains) for f in b.get("files") or []]
    svg = next((f for f in bf if f.suffix.lower() == ".svg" and f.is_file() and not deliver.is_variant(f)), None)
    page = next((f for f in bf if f.suffix.lower() in (".html", ".htm") and f.is_file()), None)
    if page is None and ("{page}" in cmd or kind == "video.story"):    # 5.27.0 (first pass 5-42): the story page made a moment ago is the page
        # 5.25.7 (run 16, item 48.22): the story page (make story.page) is a page of the job too; a flythrough refused it and asked for a
        # second build --as web
        others = [b for b in job.get("builds") or [] if _usable(b) and str(b.get("kind") or "") in ("story.page", "web", "webmap")]
        page = next((Path(str(f)) for b in reversed(others) for f in b.get("files") or []
                     if Path(str(f)).suffix.lower() in (".html", ".htm") and Path(str(f)).is_file()), None)
    tl_file = None
    if kind == "video.story" and "--timeline" not in rest:
        # 5.25.7 (run 16, item 48.20): a story video went to events_anim, which needs a timeline typed by hand, and ignored the beats' views
        # and highlights. The beats' timeline is written by story.py (camera and caption times from the beats) and the job's page is flown on it
        so = subprocess.run([sys.executable, str(HERE / "story.py"), "build", str(spec), "--outputs", "video", "--out", str(spec.parent / "out" / "story")],
                            capture_output=True, text=True, cwd=str(spec.parent))
        tls = sorted((spec.parent / "out" / "story" / "video").glob("*_timeline.yaml"), key=lambda q: q.stat().st_mtime)
        if so.returncode != 0 or not tls:
            raise JobError("gmap.py make video.story writes the timeline from the MapSpec's story: block, and story.py could not: "
                           + ((so.stderr or so.stdout or "").strip().splitlines() or ["no timeline was written"])[-1][:300], so.returncode or gc.EXIT_USAGE)
        tl_file = tls[-1]
        cmd = "flythrough.py {page} --out {out} --digest --keyframes {timeline} --timeline {timeline} {args}"
    out_dir = Path(a.out).expanduser().resolve() if a.out else spec.parent / "out" / kind
    stem = str(last.get("stem") or spec.stem)
    need = [n for n, v in (("svg", svg), ("page", page)) if "{" + n + "}" in cmd and v is None]
    if need:
        raise JobError(f"gmap.py make {kind} draws from the job's built " + ("map (its SVG): gmap.py build first" if need[0] == "svg" else
                                                                            "page: gmap.py build --as web first"))
    # 5.24.0: a story output reads the story: block of the job's own MapSpec ({spec}); only these two take their input after --
    series_ = spec.parent / "series.yaml"
    if kind == "video.timelapse" and not rest and series_.is_file():
        # 5.25.6 (run 13 item 39): three snow rasters made a time-lapse through raster_series outside the job (the trace's unmanaged build);
        # a series.yaml beside the MapSpec (frames, labels, layer) makes it on the road
        cmd = "raster_series.py {spec} --series " + str(series_) + " --out {out} --digest"
    if "{args}" in cmd and not rest and kind == "video.timelapse":
        raise JobError(f"gmap.py make {kind} -- <its input>: {cmd.split()[0]} needs " + ("the folder of an atlas built by time (or a series.yaml beside the MapSpec: frames, labels, layer)" if kind == "video.timelapse"
                                                                                       else "the timeline file (--timeline FILE)") + " after --")
    out_dir.mkdir(parents=True, exist_ok=True)
    spec_for, page_note = _video_spec(spec, kind)
    argv = _make_argv(str(cmd), {"spec": spec_for, "svg": svg or "", "page": page or "", "out": out_dir, "stem": stem, "timeline": tl_file or ""}, rest)
    env = {**os.environ, "GMAP_POLICY": "enforce", "GMAP_JOB": job["id"], "GMAP_ROAD": "1", "GMAP_MAKE_KIND": kind}
    tok = subprocess.run([sys.executable, str(HERE / "env_probe.py"), "--begin-build", "--spec", str(spec), "--value"], capture_output=True, text=True,
                         env=env, cwd=str(spec.parent))
    if tok.stdout.strip():
        env["GMAP_BUILD_TOKEN"] = tok.stdout.strip().splitlines()[-1]
    t0 = time.time()
    rc = subprocess.run(argv, capture_output=True, text=True, env=env, cwd=str(spec.parent))
    try:
        doc = json.loads(rc.stdout) if rc.stdout.strip().startswith("{") else None
    except ValueError:
        doc = None
    rp = _result_file_of(rc.stdout, rc.stderr, doc, spec.parent)
    exts = deliver.extensions(kind) or deliver.extensions()
    rec_doc = deliver.read_record(rp) if rp else None
    if rec_doc is not None:
        files = [Path(str(f)) for f in rec_doc.get("files") or [] if Path(str(f)).is_file()]
    else:
        files = _files_said(rc.stdout, doc, spec.parent, exts, t0, out_dir)
        rp = next((r for r in (own_record(f) for f in files) if r is not None), None)
    L = [f"Made {_a(kind_words(kind))} from the job's map, the standing rules enforced: {Path(argv[1]).name} " + " ".join(rel(x) for x in argv[2:])]
    if page_note:
        L.append(page_note)
    if rec_doc is not None:
        L += deliver.digest_lines(rec_doc, rp)
    elif isinstance(doc, dict):                         # the builder's JSON answer: what it found, not the whole answer
        fs_ = [f for f in doc.get("findings") or [] if isinstance(f, dict)]
        n = {s_: sum(1 for f in fs_ if f.get("severity") == s_) for s_ in ("BLOCK", "WARN", "INFO")}
        L += [f"findings: {n['BLOCK']} BLOCK, {n['WARN']} WARN, {n['INFO']} INFO"] + [f"  {f.get('id')} {f.get('severity')}: {str(f.get('message') or '')[:200]}"
                                                                                       for f in fs_ if f.get("severity") in ("BLOCK", "WARN")][:12]
        L.append(f"  {k.get('builder')} wrote no result record: its files were read from its answer and from {rel(out_dir)}")
    else:
        tail = [ln for ln in (rc.stdout or "").strip().splitlines() if ln.strip()][-20:]
        L += tail or [ln for ln in (rc.stderr or "").strip().splitlines() if ln.strip()][-12:]
        L.append(f"  {k.get('builder')} wrote no result record: its files were read from what it printed and from {rel(out_dir)}")
    if not files:
        rec = {"at": now(), "exit": rc.returncode, "kind": kind, "via": "make", "tool": k.get("builder"), "files": [], "blocked": None, "result": None}
        job["builds"].append(rec)
        history_line(job, "make", rec)
        save(job)
        err = [ln for ln in (rc.stderr or "").strip().splitlines() if ln.strip()][-8:]
        out(L + err + ["", "Next", f"Nothing was made (exit {rc.returncode}). Fix what the builder said above, then: gmap.py make {kind} -- ..."])
        return rc.returncode or gc.EXIT_RUNTIME
    rec = _deliverable_rec(kind, files, rp, tool=k.get("builder"), via="make", exit_=rc.returncode, spec=spec)
    if rec["blocked"] is None and isinstance(doc, dict) and (doc.get("blocked") is True or any(isinstance(f, dict) and f.get("severity") == "BLOCK"
                                                                                               for f in doc.get("findings") or [])):
        rec["blocked"] = True                           # a BLOCK the builder said is a BLOCK, record or not; "not blocked" needs a record
    # the readings of a made picture (a carousel, an export at a new size), as a build's: into its record
    pic = None
    if rec.get("result") and "readings" not in rec and rc.returncode in (0, None):
        pic = picture_of(job, kind, files, rec.get("stem"), job_dir(job["id"]) / "shots" / f"make-{len(job.get('builds') or []) + 1}")
        if pic.get("picture") is not None:
            try:
                rdg, _rl = measure_readings(job, kind, pic, medium=_medium(kind, (rec_doc or {}).get("template")))
                rec["readings"] = rdg
                _put_readings(rec["result"], rdg)
                if rdg["flags"]:
                    L += ["", "Readings past their line: " + "; ".join(rdg["flags"])]
            except Exception as ex:  # noqa: BLE001 - readings are a help
                rec["readings"] = {"error": type(ex).__name__}
    # 5.24.0 (spec one-contract W2; audit RM-07): the cold read the registry names for a made kind (a video's poster, a deck's slide, a
    # carousel's panels), asked of a fresh agent as a draft's is; a kind whose row says na (an export, a pen drawing) has none
    cs = _stage(kind, "cold_read")
    if not rec.get("blocked") and rc.returncode in (0, None) and not (isinstance(cs, dict) and "na" in cs):
        if pic is None:
            pic = picture_of(job, kind, files, rec.get("stem"), job_dir(job["id"]) / "shots" / f"make-{len(job.get('builds') or []) + 1}")
        if pic.get("picture") is not None and Path(str(pic["picture"])).is_file():
            pk = cold_packet(job, [Path(str(pic["picture"]))], label=f"make-{kind}-{len(job.get('builds') or []) + 1}")
            if pk:
                rec["cold"] = {**pk, "from": str((cs or {}).get("from") or "png") if isinstance(cs, dict) else "png"}
                L += ["", f"Cold read of the {kind_words(kind)}: start a NEW agent with exactly this, and nothing else:",
                      f'  "Read the file {pk["prompt"]} and follow its instructions exactly. Do nothing else."',
                      "  Never answer it yourself and never tell that agent what the map is about. Then:",
                      f'  gmap.py cold --of {kind} --answer "{pk["answer"]}"',
                      f"  With no way to start a fresh agent here, say so: gmap.py cold --of {kind} --none"]
    job["builds"].append(rec)
    log(job, "make", f"{_a(kind_words(kind))} was made from the map", kind=kind, blocked=rec.get("blocked"))
    history_line(job, "make", rec)
    save(job)
    L += [""] + _record_lines(rec)
    if rec.get("blocked") or rc.returncode not in (0, None):
        out(L + ["", "Next", f"Fix what the record says above (a BLOCK is a rule the deliverable breaks), then: gmap.py make {kind}" + (" -- ..." if rest else "")])
        return rc.returncode or gc.EXIT_LINT
    out(L + next_lines(_next_step(kind, "make"), kind=kind))
    return gc.EXIT_OK


def cmd_review(a) -> int:
    job = load(a.job)
    found = record_videos(job)
    r = road_of(job)
    job["road"] = r
    log(job, "review", "the road was measured")
    save(job)
    import first_map
    import road_clock
    L = found + road_lines(r) + road_clock.finish(job)     # 5.25.0 (adoption D4): done in N minutes (expected M), recorded
    q = job.get("quality") or {}
    if (q.get("shipped") or {}).get("floor_met"):
        L += first_map.offer_lines(job)                   # 5.25.0 (adoption A6, M-4): one offer, after a map that met the floor
    save(job)
    if not job.get("builds"):
        L.append("  no finished build yet: gmap.py build (a file made from the MapSpec by another tool: gmap.py record FILE --kind KIND)")
    # 5.24.0 (spec one-contract W2; audit SK-13): the hand-over rules are the review step's (and the grade step's); said once in the job
    out(L + ["", "The map trace (/map-trace) reads the whole session afterwards; the quality numbers above are the grade step's, made by fresh agents before hand-over."]
        + _once("review"))
    return gc.EXIT_OK


def need_state(job: dict, n: dict) -> str:
    """5.24.3 (run day 12, i034.16): status said a need was "open" when a step or a file served it, or its file was in hand, because it read
    only the choice; it says what closed it."""
    got = next((d["name"] for d in job.get("data") or [] if d.get("need") == n["theme"]), None)
    if n.get("chosen"):
        return n["chosen"] + (f", in hand as {got}" if got else "")
    if n.get("status") == "served":
        return f"served by {n.get('served_by') or got or 'a layer'}"
    if n.get("status") == "declined":
        return "declined"
    return f"in hand as {got}" if got else "open"


def cmd_show(a) -> int:
    job = load(a.job)
    rec = display_record.of_job(job.get("spec"))
    if rec is None:
        raise JobError("nothing has been drawn in this job yet: gmap.py draft or gmap.py build writes the record of what each output shows")
    print("\n".join(display_record.words(rec, a.part, a.surface)))
    return gc.EXIT_OK


def cmd_status(a) -> int:
    job = load(a.job)
    order = steps_doc().get("order") or []
    at = job.get("step", "brief")
    nxt = order[min(order.index(at) + 1, len(order) - 1)] if at in order else "sources"
    msg = spec_message(job)                               # 5.20.0 (run day 2, item 6): the message the map now carries (an adopted MapSpec's)
    kind = build_kind(job) if job.get("spec") else str((job.get("brief") or {}).get("kind") or "map")
    made = [b for b in job.get("builds") or [] if not _is_main(b)]
    L = [f"Job {job['id']} is at: {at}", f"  message: {msg}" + ("" if msg == job["brief"]["message"] else "  (the MapSpec's; the brief said: "
                                                                 + job["brief"]["message"] + ")"), f"  intent {job['brief']['intent']}, for {job['brief']['outcome']}",
         "  needs: " + (", ".join(f"{n['theme']} ({need_state(job, n)})" for n in job["needs"]) or "none"),
         f"  data in hand: {', '.join(d['name'] + ' (' + d['door'] + ')' for d in job['data']) or 'none'}", f"  MapSpec: {job.get('spec') or 'not written'}",
         f"  the deliverable: {_a(kind_words(kind))}; drafts {len(job['drafts'])}, builds {len(job['builds']) - len(made)}"
         + ("; made from it: " + ", ".join(f"{b.get('kind')}" for b in made) if made else "")]
    import road_clock                                     # 5.25.0 (adoption D1): the ready-by time against the clock, and a new one before it passes
    if getattr(a, "ready_by", None):
        L += road_clock.move_ready_by(job, a.ready_by)
        save(job)
    L += road_clock.status_lines(job)
    out(L + next_lines(nxt, kind=kind))
    return gc.EXIT_OK


def _version() -> str | None:
    try:
        return gc.build_manifest().get("version")
    except Exception:  # noqa: BLE001
        return None


# ---------------------------------------------------------------------------------------------------------------- CLI
def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0], formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    def job_arg(p):
        p.add_argument("--job", help="a job other than the open one")
        return p
    b = job_arg(sub.add_parser("brief"))
    b.add_argument("--id")
    b.add_argument("--region", action="append", help="the place; give it again for each panel of a comparison sheet (5.24.3)")
    b.add_argument("--bbox")
    b.add_argument("--place")
    b.add_argument("--message")
    b.add_argument("--intent")
    b.add_argument("--outcome", choices=["explain", "compare", "locate", "inventory", "monitor", "explore", "sequence", "evoke"])
    b.add_argument("--audience", choices=["any", "internal", "external", "regulatory"], default="external")
    b.add_argument("--template", default="letter-landscape")
    b.add_argument("--kind", choices=["map", "web", "sheet", "atlas"], help="5.20.0: what the job builds (a print map by default; a web page, a sheet or an atlas)")
    b.add_argument("--map-type", help="5.23.0: a map type of the library (chart-symbols, coxcomb, interpolated-surface, isolines, time-bands, vector-field, "
                                      "radial-flow, network-flow, flow-tree, dasymetric); compose plans it from the entry")
    b.add_argument("--need", action="append")
    b.add_argument("--no-usual", action="store_true", help="leave out the themes the intent usually needs")
    b.add_argument("--file", action="append")
    b.add_argument("--ask", action="append")
    b.add_argument("--title", help="a title Claude wrote (the map-text check reads it)")
    b.add_argument("--subtitle")
    b.add_argument("--tagline")
    b.add_argument("--title-supplied", help="the person's own title, in their words (left as given)")
    b.add_argument("--subtitle-supplied")
    b.add_argument("--tagline-supplied")
    b.add_argument("--style-pack")
    b.add_argument("--computer", choices=["linked", "none"])
    b.add_argument("--keys", help="5.1.0: the person's keys that are ready, comma-separated, as the credentials_status tool lists them (earthdata,opencellid); "
                                  "the source sheet then says which keyed sources can be used now")
    b.add_argument("--replace", action="store_true")
    b.add_argument("--update", action="store_true", help="5.21.7: change the open job's message, title, subtitle or tagline and keep its choices")
    s = job_arg(sub.add_parser("sources"))
    s.add_argument("--count", action="store_true")
    s.add_argument("--search", action="store_true", help="5.1.0: also ask the open data catalogs for each need (your own portals, the state's, the country's, the world's)")
    s.add_argument("--take-defaults", action="store_true", help="5.20.0: take the sheet's default (marked DEFAULT) for every open need, with its reason")
    s.add_argument("--all", action="store_true", help="5.20.0: list the worldwide sources of a theme that the place has its own sources for, too")
    tk = job_arg(sub.add_parser("take"))
    tk.add_argument("need")
    tk.add_argument("pick", help="a candidate from gmap.py sources --search: c1, c2 ...")
    tk.add_argument("--confirm-host", default="")
    tk.add_argument("--layer", type=int)
    tk.add_argument("--asked")
    tk.add_argument("--why")
    c = job_arg(sub.add_parser("choose"))
    c.add_argument("need")
    c.add_argument("entry")
    c.add_argument("--why")
    c.add_argument("--where", help="5.24.2: a condition on the source's columns, kept for the layer (source.where): \"FCode = 80012\"")
    n = job_arg(sub.add_parser("need"))
    n.add_argument("op", choices=["add", "decline"])
    n.add_argument("theme", nargs="+", help="one or more themes; 5.20.0: 'offers' is every 'also available here' line not yet answered")
    n.add_argument("--why")
    d = job_arg(sub.add_parser("data"))
    d.add_argument("op", choices=["plan", "add", "file", "derive", "step", "keep", "drop"], help="5.24.3: keep NAME draws a layer a later op or step read (the whole viewshed beside its clip); 5.25.1: drop NAME takes a layer off the job")
    d.add_argument("name", nargs="?")
    d.add_argument("--file")
    d.add_argument("--path")
    d.add_argument("--layer")
    d.add_argument("--tool")
    d.add_argument("--source")
    d.add_argument("--license")
    d.add_argument("--credit", help="5.27.0: the credit line as the file's publisher words it (data add, file, derive, step)")
    d.add_argument("--retrieved", metavar="YYYY-MM-DD", help="5.27.0: the day the file was fetched (default: its tool's record, else the day the file was written)")
    d.add_argument("--op", dest="do")
    # 5.25.10 (run day 18, 54-11): a repeated --in/--out/--sidecar adds to the list (a second --out had replaced the first, and the step
    # script failed on a missing output path)
    d.add_argument("--in", dest="src_many", nargs="+", action="extend")
    d.add_argument("--other")
    d.add_argument("--other-layer")
    d.add_argument("--out", dest="out_many", nargs="+", action="extend", help="FILE[:role] ... (a step's drawn outputs; role: points, lines, polygons, raster, ...)")
    d.add_argument("--sidecar", nargs="+", action="extend", help="a step's outputs that are not drawn (stats JSON, CSV)")
    d.add_argument("--out-source", nargs="+", action="extend", help="each --out file's own source, in order (else the step's --source)")
    d.add_argument("--out-license", nargs="+", action="extend", help="each --out file's own licence, in order")
    d.add_argument("--param", action="append")
    d.add_argument("--script")
    d.add_argument("--no-strict", action="store_true")
    d.add_argument("--as", dest="as_name", help="5.20.0: data add: the layer's name (default: the file's name, else the need's)")
    d.add_argument("--serves", help="5.20.0: data step/derive: the need whose layer this result is (the library entry it replaces is not drawn)")
    ad = job_arg(sub.add_parser("adopt", help="register a MapSpec written by hand with the job (instead of compose)"))
    ad.add_argument("spec")
    cm = job_arg(sub.add_parser("compose"))
    cm.add_argument("--out")
    cm.add_argument("--replace", action="store_true")
    st = job_arg(sub.add_parser("set"))
    st.add_argument("pairs", nargs="+")
    st.add_argument("--layer")
    st.add_argument("--asked")
    st.add_argument("--repair", help="5.20.0: the criterion this change repairs (a map below the quality floor; gmap.py grade names them)")
    st.add_argument("--unset", action="store_true", help="5.23.2: take the named keys out of the MapSpec (gmap.py set --unset KEY [--layer ID])")
    od = job_arg(sub.add_parser("order", help="5.27.0: the order the layers are drawn in, bottom to top (compose puts areas under lines and lines under points)"))
    od.add_argument("layers", nargs="+", metavar="LAYER", help="layer ids, bottom to top; a layer left out stays under these")
    ck = job_arg(sub.add_parser("check"))
    ck.add_argument("--spec", help="a MapSpec file (default: the job's)")
    gr = job_arg(sub.add_parser("grade"))
    gr.add_argument("--save", help="the read's id, as grade printed it (output:cold, output:graded-1)")
    gr.add_argument("--answer", help="the fresh agent's JSON file")
    gr.add_argument("--none", action="store_true", help="no fresh agent can be started in this session: recorded, and said at hand-over")
    gr.add_argument("--of", help="5.24.0: grade a deliverable made from the map: its kind (video.tour, slides, story.carousel; video for the latest "
                                 "video) or one of its files (default: the job's main deliverable, its last finished build)")
    gr.add_argument("--why", choices=sorted(WHY_NOT), help="5.24.0, with --none: why it is not graded (agent: no fresh agent here; chromium: the page "
                                                          "cannot be opened here; ffmpeg: the video's frames cannot be read here). Default: the gate's last refusal, else agent")
    dr = job_arg(sub.add_parser("draft"))
    dr.add_argument("--no-cold", action="store_true")
    dr.add_argument("--no-ground", action="store_true", help="5.0.1: fetch the map's library layers and leave the detailed ground for later")
    dr.add_argument("--cold", action="store_true", help="ask for a cold read again (the frame or the emphasis changed)")
    dr.add_argument("--as", dest="as_kind", choices=list(BUILD_KINDS), help="5.22.0: what to draft (default: the brief's --kind, else what the MapSpec is)")
    dr.add_argument("--by", help="an atlas: one map per field value, time, admin1, admin2, regions or h3 (atlas.py --by)")
    dr.add_argument("--atlas-layer", help="an atlas: the layer it divides by (atlas.py --layer)")
    dr.add_argument("--field", help="an atlas: the field it divides by (atlas.py --field)")
    dr.epilog = "5.24.0: an atlas takes every other atlas.py option after -- (gmap.py draft --as atlas --by field ... -- --mode focus --no-index)"
    co = job_arg(sub.add_parser("cold"))
    co.add_argument("--answer")
    co.add_argument("--text")
    co.add_argument("--none", action="store_true")
    co.add_argument("--of", help="5.24.0: the cold read of a deliverable made from the map (gmap.py make KIND): a video, slides, a story output")
    bu = job_arg(sub.add_parser("build"))
    bu.add_argument("--formats", help="default by kind: svg,pdf,png for a map or a sheet, html for a page, pdf for an atlas")
    bu.add_argument("--as", dest="as_kind", choices=list(BUILD_KINDS), help="5.20.0: what to build (default: the brief's --kind, else what the MapSpec is)")
    bu.add_argument("--by", help="an atlas: one map per field value, time, admin1, admin2, regions or h3 (atlas.py --by)")
    bu.add_argument("--atlas-layer", help="an atlas: the layer it divides by (atlas.py --layer)")
    bu.add_argument("--field", help="an atlas: the field it divides by (atlas.py --field)")
    bu.add_argument("--contact-sheet", action="store_true", help="5.23.4: an atlas: every map on one sheet with one shared legend")
    bu.add_argument("--strict", action="store_true")
    bu.add_argument("--px", help="5.11.0 (J12): the PNG at a multiple of the template's size, e.g. 2x")
    bu.epilog = "5.24.0: an atlas takes every other atlas.py option after -- (gmap.py build --as atlas -- --mode focus --cumulative --animate mp4)"
    mk = job_arg(sub.add_parser("make", help="5.24.0: a deliverable made from the job's map (a video, slides, a story output, an export) by its builder, "
                                              "with the job's rules enforced, recorded in the job"))
    mk.add_argument("kind", choices=list(MADE_KINDS) or None, help="what to make: " + ", ".join(MADE_KINDS))
    mk.add_argument("--out", help="the folder it is written to (default <MapSpec folder>/out/<kind>)")
    mk.add_argument("--files", nargs="+", help="record files a pipeline or another route made from the map, as this kind (a kind with no builder "
                                                "the road runs, export.data, takes only this)")
    mk.epilog = "The builder's own arguments follow -- (gmap.py make video.tour -- views.yaml --quality draft)."
    rc_ = job_arg(sub.add_parser("record", help="5.20.0: a file made from the job's MapSpec by another tool, as a deliverable of the job"))
    rc_.add_argument("files", nargs="+")
    rc_.add_argument("--kind", choices=sorted(KIND_WORDS) or None, help="5.24.0: what it is (default: its record's kind, else by file type: a video, "
                                                                     "slides for a .pptx, a data export for a KMZ or GeoPackage)")
    rc_.add_argument("--tool", help="the tool that made it (atlas, views_anim, events_anim, flythrough, map_export)")
    job_arg(sub.add_parser("review"))
    stp = job_arg(sub.add_parser("status"))
    stp.add_argument("--ready-by", help="5.25.0: the new ready-by time (ISO), after it was said to the person")
    job_arg(sub.add_parser("usage"))
    sh = job_arg(sub.add_parser("show", help="5.27.0: what each output of the job's map shows, as last drawn: its layers and its credits, in words"))
    sh.add_argument("what", choices=["display"])
    sh.add_argument("--part", choices=display_record.PARTS)
    sh.add_argument("--surface", help="one output: print.sheet, web, sheet, video.tour, atlas.3 (default: all)")
    r = sub.add_parser("rules")
    r.add_argument("step")
    sub.add_parser("intents")
    fs = sub.add_parser("settings", help="5.27.0: the settings whose name or description holds these words, and what each takes")
    fs.add_argument("words", nargs="+")
    return ap


def main(argv=None) -> int:
    gc.utf8_console() if hasattr(gc, "utf8_console") else None
    gc.note_vm_mount()                                    # 5.22.0 (run day 8, items 20, 21): the data server can then tell the connected folder
    argv = list(sys.argv[1:] if argv is None else argv)
    for i in range(len(argv) - 1, 0, -1):                 # a box that starts west of Greenwich begins with a minus sign: keep it one argument
        if argv[i - 1] == "--bbox" and re.match(r"^-\d", argv[i]):
            argv[i - 1:i + 1] = ["--bbox=" + argv[i]]
    rest = []
    if "--" in argv:                                      # data step NAME --script S ... -- the script's own arguments
        k = argv.index("--")
        argv, rest = argv[:k], argv[k + 1:]
    a = parser().parse_args(argv)
    a.rest = rest
    sub_ = " ".join(str(x) for x in [a.cmd, getattr(a, "op", None)] if x)
    gc.ledger_note(subcommand=sub_, **({"job": a.job} if getattr(a, "job", None) else {}))   # 5.20.0 (audit C3)
    try:
        if a.cmd == "rules":
            out(rules_lines(a.step))
            return gc.EXIT_OK
        if a.cmd == "settings":
            got = spec_gate.find([w for x in a.words for w in x.split()])
            out(got or [f"no setting's name or description holds {' and '.join(a.words)}; try one word, or another"])
            return gc.EXIT_OK if got else gc.EXIT_USAGE
        if a.cmd == "intents":
            out(f"{d.get('intent'):<11} for: {d.get('outcome'):<9} {d.get('says')}" for d in policy.intents())
            return gc.EXIT_OK
        if a.cmd == "data" and a.op in ("add", "file"):   # 5.27.0: `data add` takes the file as --file and `data file` as --path; either word does
            a.file = a.path = a.file or a.path
        if a.cmd == "data":
            if a.op != "plan" and not a.name:
                raise JobError("data add|file|derive|step|keep|drop need a name")
            a.src = (a.src_many or [None])[0]
            a.out = (a.out_many or [None])[0]
            if a.op == "derive" and not (a.do and a.src and a.out):
                raise JobError("data derive NAME --op OP --in FILE --out FILE [--other FILE] [--param k=v]")
            if a.op == "step" and not a.script:
                raise JobError("data step NAME --script FILE [--in F ...] --out F [...]")
            if a.op == "add" and not a.file:
                raise JobError("data add NEED --file FILE")
            if a.op == "file" and not a.path:
                raise JobError("data file NAME --path FILE --source ... --license ...")
        return {"brief": cmd_brief, "sources": cmd_sources, "choose": cmd_choose, "take": cmd_take, "need": cmd_need, "data": cmd_data, "compose": cmd_compose, "adopt": cmd_adopt, "set": cmd_set, "order": cmd_order, "draft": cmd_draft,
                "cold": cmd_cold, "build": cmd_build, "grade": cmd_grade, "check": cmd_check, "review": cmd_review, "status": cmd_status, "show": cmd_show, "usage": cmd_usage,
                "record": cmd_record, "make": cmd_make}[a.cmd](a)
    except JobError as ex:
        print(f"gmap: {ex}", file=sys.stderr)
        return ex.code
    except BrokenPipeError:                               # the reader closed the pipe (| head): the job record is already written
        try:
            sys.stdout.close()
        except Exception:  # noqa: BLE001
            pass
        return gc.EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
