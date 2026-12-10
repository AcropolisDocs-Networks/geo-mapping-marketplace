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
import compose_rules  # noqa: E402
import policy  # noqa: E402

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
    s = re.sub(r"[^a-z0-9]+", "-", str(text).lower()).strip("-")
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


def step_reads(st: dict, intent: str | None) -> tuple[list[str], str | None]:
    """A step's pages to read: a list, or by intent (`all` plus the intent's own; `when` is a line about pages for particular cases)."""
    rd = st.get("read") or []
    if isinstance(rd, list):
        return rd, None
    pages = list(rd.get("all") or []) + [p for p in (rd.get(intent) or []) if p not in (rd.get("all") or [])] if intent else \
        list(dict.fromkeys(p for k, v in rd.items() if k != "when" for p in v or []))
    return pages, rd.get("when")


def rules_lines(step: str, limit: int = 40, full: bool = True) -> list[str]:
    """A step's rules in at most `limit` lines: what it is for, the command, the rules, the pages to read. Not `full`: the command only."""
    st = (steps_doc().get("steps") or {}).get(step)
    if not st:
        return [f"no step '{step}' (the steps: {', '.join(steps_doc().get('order') or [])})"]
    L = [f"Step: {step}. {st.get('says')}", f"  {st.get('command')}"]
    if not full:
        return L + [f"  (its rules were printed earlier in this job: gmap.py rules {step})"]
    L += [f"  - {r}" for r in st.get("rules") or []]
    pages, when = step_reads(st, ((_JOB.get("brief") or {}).get("intent")))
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


def next_lines(step: str) -> list[str]:
    """The next step's lines: in full the first time the job reaches it, then the command alone (audit B2: 42% of the road's printed
    output was rules printed again)."""
    shown = _JOB.setdefault("rules_shown", []) if _JOB else []
    full = step not in shown
    if _JOB and full:
        shown.append(step)
        try:
            save(_JOB)
        except Exception:  # noqa: BLE001
            pass
    return ["", "Next"] + rules_lines(step, full=full) + ([f'  (gmap.py is: python3 "{HERE / "gmap.py"}")'] if full else [])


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
        cannot = ["OpenStreetMap by query (Overpass, ohsome)", "any source that needs one of the person's keys (NASA Earthdata, OpenCelliD, openrouteservice, a tile provider)",
                  "the person's own files, until they are attached or their folder is connected"]
    line = {"cloud": "the cloud workspace", "cowork-vm": "the session's own machine beside the connected folders"}.get(pl, "the person's own computer" if pl.startswith("host") else pl)
    return {"place": pl, "says": line, "computer": computer, "cloud": cloud, "cannot_reach": cannot}


def where_lines(w: dict) -> list[str]:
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
    return {"set": key, "value": value, "words": words}


ASK_ALIASES = {"basemap": "basemap.provider", "engine": "webmap.engine"}
STYLE_LOOKS = ("auto", "classic", "focus", "clean", "network", "terrain", "surface", "bold", "dark")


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
            return yaml.safe_load(v)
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
            code = str(reg["admin"][0] if isinstance(reg["admin"], list) else reg["admin"])
            return _library_term(code, code.split("-")[0])
        if brief.get("bbox"):
            import geo_locale as gl
            x0, y0, x1, y1 = brief["bbox"]
            a1 = gl.admin1_at((x0 + x1) / 2, (y0 + y1) / 2) or {}
            code = str(a1.get("iso_3166_2") or "") if (x1 - x0) < 8 else ""      # a box inside one state or province takes its sources too
            return _library_term(code, gl.country_at((x0 + x1) / 2, (y0 + y1) / 2))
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
        return _library_term(*(list(r.admin1 or [])[:1] + list(r.countries or [])[:1]))
    except Exception:  # noqa: BLE001 - the sheet then lists every source of the theme
        return None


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
        raise JobError(f"the region '{text}' is not one the build can draw ({ex.rule}): {ex}. Or frame the map with --bbox W,S,E,N "
                       "(and --place NAME for its title)") from None
    except ImportError:
        return None
    rec = r.record()
    rec["frame_bounds"] = [round(v, 5) for v in r.frame_bounds]
    return {k: rec[k] for k in ("name", "definition", "countries", "admin1", "bounds", "frame_bounds")}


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
    return {"data": keep, "replaced": {"at": now(), "created": old.get("created"), "data_kept": len(keep)}}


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
    if job.get("spec"):
        L.append("  compose again to carry the words into the MapSpec (its design choices are kept): gmap.py compose")
    out(L)
    return gc.EXIT_OK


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
    if not (a.region or a.bbox):
        raise JobError('a brief needs the place: --region "<name or admin codes>" or --bbox W,S,E,N')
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
    if a.region:
        import recipe
        brief["region"] = recipe.region_block(a.region)
        brief["region_resolved"] = resolve_region(brief["region"], a.region)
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
        brief["style_pack"] = a.style_pack
    if a.need:
        brief["needs_named"] = list(a.need)                 # 5.19.1: the first named need is the subject; compose draws it as a layer
    asks = [parse_ask(x) for x in a.ask or []]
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
    jid = job_id_for(a.id, brief)
    if (job_dir(jid) / "job.json").is_file() and not a.replace:
        raise JobError(f"a job '{jid}' is already here: gmap.py status shows it; --update changes its words and keeps its choices, "
                       "--replace starts it again, --id names another")
    kept = kept_on_replace(jid) if a.replace else {}
    w = where(a.computer)
    job = {"id": jid, "created": now(), "plugin_version": _version(), "step": "brief", "where": w, "brief": brief, "asks": asks, "needs": needs,
           "unknown_needs": unknown, "files": [{"path": f} for f in a.file or []], "data": [], "drafts": [], "builds": [], "enrich": [], "log": []}
    job["geography"] = geography_of(brief)
    if kept.get("data"):                                  # 5.20.0: --replace keeps the files and registered steps already made
        job["data"] = kept["data"]
        job["replaced"] = kept["replaced"]
    if a.keys is not None:
        job["keys_ready"] = sorted({k.strip().lower() for k in a.keys.split(",") if k.strip()})
    log(job, "brief", "the brief was written")
    _use(job)
    save(job)
    L = [f"Job {jid}: {idoc.get('says')}", f"  message: {brief['message']}", f"  for: {brief['outcome']} ({brief['audience']} audience) on {brief['template']}"]
    rr = brief.get("region_resolved")
    if rr:
        L.append(f"  region: {rr['name']} ({rr['definition']})")
    elif a.region:
        L.append("  region: not looked up here (the map packages are not installed: map-doctor); the build resolves it")
    if idoc.get("sets"):
        L.append("  the intent sets: " + ", ".join(f"{k}={policy._show(v)}" for k, v in idoc["sets"].items()))
    if idoc.get("note"):
        L.append(f"  note: {idoc['note']}")
    L += [f"  asked: {x['set']}={policy._show(x['value'])}  (\"{x['words']}\")" for x in asks] or ([] if chosen else ["  asked: nothing that departs from a default"])
    if chosen:
        L.append("  chosen in the brief: " + ", ".join(f"{k}={v}" for k, v in chosen.items()))
    if kept.get("data"):
        L.append(f"  kept from the job it replaces: {len(kept['data'])} data item(s) ("
                 + ", ".join(sorted({d['door'] for d in kept['data']})) + "); a need's source is chosen again on the sheet")
    L.append("  needs: " + (", ".join(x["theme"] for x in needs) or "none named (the person's own data, or name one with --need)"))
    left = [c["theme"] for c in cond if not c["taken"] and c["theme"] not in [x["theme"] for x in needs]]
    if left and not a.no_usual:
        L.append(f"  not needs here: {', '.join(left)} (the brief names nothing they are for; gmap.py need add <theme> takes one)")
    if unknown:
        L.append("  not a theme of the library: " + ", ".join(unknown) + " (gmap.py sources asks the open data catalogs for them)")
    L += where_lines(w)
    if job.get("keys_ready") is not None:
        L.append("  keys ready: " + (", ".join(job["keys_ready"]) or "none"))
    elif w["computer"] == "linked":
        L.append("  keys: not said. Call the credentials_status tool once and pass the ready ones (--keys a,b), so the sheet says which keyed sources can be used now")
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
    pref = themes.prefer_for(need["theme"], need.get("asked_as"), job["brief"].get("message")) if need else []
    return themes.rank(cands, ents, job.get("geography"), themes.tier_of_span(km), job.get("keys_ready"), linked, prefer=pref,
                       countries=job_countries(job) if bb else None)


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
        s = themes.show(n["theme"], geo, aud, tdoc, all_places=getattr(a, "all", False) or len(job_countries(job)) > 1)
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
    have = {n["theme"] for n in job["needs"]} | {e["theme"] for e in job.get("enrich") or [] if e.get("answer")}
    more = [t for t in idoc.get("enrich") or [] if t not in have][:5]
    if more:
        L += ["", "Also available here (accept or decline each; declining is fine, silence is not)"]
        for t in more:
            s = themes.show(t, geo, aud, tdoc)
            if not any(e["theme"] == t for e in job["enrich"]):
                job["enrich"].append({"theme": t, "answer": None, "sources": len(s["candidates"])})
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


OPEN_CLASSES = ("public-domain", "open", "attribution", "share-alike")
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
    open_terms = r.get("license_class") in OPEN_CLASSES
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
    if a.asked:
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


def derived_source(label: str, sources) -> str:
    """5.21.7 (run day 8, items 22 and 24): "Derived (flow_lines) from Derived (hospitals) from OpenStreetMap" read as a chain of the session's
    own steps; the credit is the first-hand sources, each once: "Derived (flow_lines) from OpenStreetMap"."""
    firsts = []
    for src in sources:
        txt = str(src or "")
        while True:
            m = re.match(r"^Derived \([^)]*\) from (.+)$", txt)
            if not m:
                break
            txt = m.group(1)
        for part in re.split(r" and (?=[A-Z0-9©])", txt):
            if part and part not in firsts:
                firsts.append(part)
    return f"Derived ({label}) from " + " and ".join(firsts) if firsts else f"Derived ({label})"


def _entry_credit(eid: str) -> tuple[str, str]:
    """5.22.0: (source, licence) for a library entry, as `data add` records a file fetched from it."""
    e = _entry(eid) or {"id": eid}
    return f"{(e.get('source') or {}).get('publisher') or ''}: {e.get('title') or eid}".strip(": "), _license_text(e) if e.get("license") else "see the source"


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
    return lambda q: table.get(q)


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
    if cands is None:
        raise JobError("run gmap.py sources first: a source is taken from the sheet, with the others in view")
    c = next((x for x in cands if x["id"] == a.entry or x["id"] == "ref." + a.entry), None)
    if c is None:
        raise JobError(f"'{a.entry}' is not on the sheet for {n['theme']} (the sheet: {', '.join(x['id'] for x in cands) or 'empty'})")
    if not c["audience_ok"]:
        raise JobError(f"{c['id']} is not for this map's audience: {c['audience_note']}", EXIT_PERSON)
    if not a.why or len(a.why.strip()) < 3:
        raise JobError('say why in one phrase: --why "the fullest count in the window"')
    n.update(chosen=c["id"], why=a.why.strip(), status="chosen", not_taken=[x["id"] for x in cands if x["id"] != c["id"]], needs_computer=bool(c.get("needs_computer")))
    log(job, "sources", f"{n['theme']}: took {c['id']}", why=a.why.strip(), seen=len(cands))
    save(job)
    L = [f"{n['theme']}: {c['id']} taken ({a.why.strip()}); {len(cands) - 1} other source(s) seen and not taken"]
    if n["needs_computer"] and job["where"]["cloud"] and job["where"]["computer"] != "linked":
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
    if themes_ == ["offers"]:
        job = load(a.job)
        answered = {e["theme"] for e in job.get("enrich") or [] if e.get("answer")} | {n["theme"] for n in job["needs"]}
        idoc = policy.intent_doc(job["brief"]["intent"]) or {}
        themes_ = list(dict.fromkeys([e["theme"] for e in job.get("enrich") or [] if not e.get("answer")]
                                     + [t for t in (idoc.get("enrich") or [])[:5] if t not in answered]))   # before sources, the intent's offers
        if not themes_:
            out(["no 'also available here' line is waiting for an answer"])
            return gc.EXIT_OK
    if a.op == "decline" and not a.why:
        raise JobError('declining needs one phrase: --why "the map is about the towers only"')
    for t in themes_:
        rc = _need_one(a, t)
        if rc != gc.EXIT_OK:
            return rc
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
        if not any(n["theme"] == name for n in job["needs"]):
            job["needs"].append({"theme": name, "asked_as": a.theme, "status": "open", "added": True})   # 5.20.0: counted by the road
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
        other = SERVES_BOTH.get(n["theme"])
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


def variant_for(e: dict, brief: dict) -> str | None:
    """5.2.0: the state, county or country code a per-area library source needs (delivery.variant_key), read from the brief's place:
    statefp from the state the map is in, county from the county under the window's centre, iso3 from the country under it."""
    key = str((e.get("delivery") or {}).get("variant_key") or "")
    if not key:
        return None
    try:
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


LICENSE_NAMES = ((r"\bODbL\b|Open Data(?:base)? Licen[cs]e", "ODbL-1.0"), (r"CC[\s-]?BY[\s-]?SA[\s-]?(\d\.\d)", "CC-BY-SA-{0}"),
                 (r"CC[\s-]?BY[\s-]?NC[\s-]?(\d\.\d)", "CC-BY-NC-{0}"), (r"CC[\s-]?BY[\s-]?(\d\.\d)", "CC-BY-{0}"), (r"\bCC0\b", "CC0-1.0"),
                 (r"Licence Ouverte|Open Licence(?: 2\.0)? \(Etalab\)|Etalab", "Licence Ouverte 2.0"),
                 (r"Open Government Licen[cs]e", "OGL-UK-3.0"), (r"\bGPL[\s-]?(\d\.\d)|GNU General Public Licen[cs]e", "GPL-3.0"),   # 5.23.2: historical-basemaps
                 (r"public domain", "Public domain"))


def _license_text(e: dict) -> str:
    """The licence a file from this entry carries. 5.20.0 (run day 2, items 4 and 6): the licence's own name, read from the entry's credit
    and note (ODbL-1.0 for OpenStreetMap), not its class: an Overpass file was written `license: share-alike`."""
    lic = e.get("license") or {}
    if lic.get("name") or lic.get("spdx"):
        return str(lic.get("name") or lic.get("spdx"))
    text = " ".join(str(lic.get(k) or "") for k in ("attribution_text", "note"))
    for pat, name in LICENSE_NAMES:
        m = re.search(pat, text, re.I)
        if m:
            return name.format(*m.groups())
    return str(lic.get("class") or "see the source")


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


def _kind_of_file(path: Path, layer: str | None = None) -> str | None:
    if path.suffix.lower() in (".tif", ".tiff", ".vrt"):
        return "raster"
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
        elif n.get("needs_computer"):
            tool = next((t for w, t in TOOL_FOR if w in n["chosen"]), "ref_fetch")
            tags_ = ""
            if tool.startswith("osm_fetch"):                # 5.20.0 (run day 2, item 4): the theme's own tags (places-names: natural=peak, natural=glacier)
                try:
                    import themes
                    tg = themes.osm_tags(n["theme"])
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
                         ', where: "<a condition on its columns>"}); '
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
        elif _is_service_tool(n["chosen"]):
            # 5.21.5 (run day 6 TODO, item 18): a router or a geocoder is a tool that makes data, not a layer: "the Valhalla router was drawn
            # as a library layer"
            plan.append({"need": n["theme"], "how": "tool", "says": f"{e.get('title') or n['chosen']} is a service that makes data (travel-time "
                         "areas, routes, points from addresses), not a layer: run its tool (isochrone, geocode), then gmap.py data add "
                         f"{n['theme']} --file <its output>"})
        else:
            plan.append({"need": n["theme"], "how": "ref", "says": f"drawn as a library layer (source: {{type: ref, id: {n['chosen']}}}); " + ("gmap.py draft fetches it once and keeps it" if mode == "fetch" else "read for the map's window when the map is drawn" if mode == "service" else "it ships with the plugin" if mode == "bundled" else "read when the map is drawn")})
    return plan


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
    if a.op == "add":
        n = _need(job, a.name)
        p = Path(a.file).expanduser()
        if not p.is_file():
            raise JobError(f"{a.file} is not a file here")
        e = _entry(n["chosen"]) if n.get("chosen") else None
        own_words = bool(a.source and a.license)
        if e is None and not own_words:
            raise JobError(f"no source was taken for {n['theme']} (gmap.py choose): a fetched file is recorded against its library entry; "
                           "a file from elsewhere comes in with --source and --license, as the person or its publisher gives them")
        if (a.source or a.license) and not own_words:
            raise JobError("--source and --license go together: give both, as the person or the file's publisher states them (never invent them)", EXIT_PERSON)
        # 5.20.2 (run day 4, item 11): a file that is not the chosen entry's own (a county's addresses under the OpenAddresses need) was
        # recorded as the entry ("OpenAddresses ... Public domain") and the page credited the wrong source and licence. Its own words win.
        prov = ({"source": a.source, "license": a.license, "retrieved_at": dt.date.today().isoformat()} if own_words else
                {"source": f"{(e.get('source') or {}).get('publisher') or ''}: {e.get('title')}".strip(": "), "license": _license_text(e),
                 "retrieved_at": dt.date.today().isoformat(),
                 # 5.23.2 (run day 9, item 26): the entry's own credit goes with the file, so the terms register finds the wording it asks
                 # for ("attribution: person to confirm" on historical-basemaps although the entry states it)
                 **({"attribution": str((e.get("license") or {}).get("attribution_text"))} if (e.get("license") or {}).get("attribution_text") else {})})
        item = {"name": add_name(a, n, p), "need": n["theme"], "door": ("the person's file" if own_words else
                ("data tool" if a.tool or n.get("needs_computer") else "library fetch")), "tool": a.tool, "ref": None if own_words else n["chosen"],
                "path": str(p.resolve()), "layer": a.layer, "sha256": sha256(p), "bytes": p.stat().st_size,
                "kind": _kind_of_file(p, a.layer) or (_kind_of_entry(e) if e else None), "provenance": prov, "at": now()}
        if own_words:
            _serve_need(job, n["theme"], item["name"])
    elif a.op == "file":
        p = Path(a.path).expanduser()
        if not p.is_file():
            raise JobError(f"{a.path} is not a file here")
        if not (a.source and a.license):
            raise JobError("the person's file needs --source and --license, as they gave them (ask; never invent them)", EXIT_PERSON)
        given = p
        p = _raster_out_of_zip(p)                          # 5.21.4 (run day 7, item 20): GPW's GeoTIFF arrives zipped
        item = {"name": name, "door": "the person's file", "path": str(p.resolve()), **({"given_path": str(given.resolve())} if given != p else {}), "layer": a.layer, "sha256": sha256(p), "bytes": p.stat().st_size,
                "kind": _kind_of_file(p, a.layer), "provenance": {"source": a.source, "license": a.license, "retrieved_at": dt.date.today().isoformat()}, "at": now()}
        if any(n["theme"] == name or n.get("asked_as") == name for n in job["needs"]):
            item["need"] = _serve_need(job, name, name)    # 5.20.1 (run day 3, item 7): the person's file named after a need is its layer
    elif a.op == "derive":
        import geo_analyze
        params = {}
        for kv in a.param or []:
            if "=" not in kv:
                raise JobError(f"--param is key=value (got {kv})")
            k, v = kv.split("=", 1)
            params[k] = _value(v)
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
        parents, ents_ = compose_rules.parents_of(job, [a.src, a.other], entry_of_cached=_entry_of_cached(job))
        lic = merged_licence([d["provenance"]["license"] for d in parents] + [_entry_credit(x)[1] for x in ents_]) or "as its sources"
        # 5.20.0 (run day 2, item 4): each parent source named once ("from OpenStreetMap ... and OpenStreetMap ..." said one source twice)
        src = (derived_source(a.do, [d["provenance"]["source"] for d in parents] + [_entry_credit(x)[0] for x in ents_]) if (parents or ents_)
               else f"Derived ({a.do}) from {Path(a.src).name}")
        p = Path(a.out)
        # 5.11.0 (eval HON-4): the op's record (its method note: "walk times ... modelled, not timed") goes into the layer's
        # provenance, with its parents' ops, so the source note says how the measure was made wherever the file is drawn
        ops_rec = [o for d in parents for o in ((d.get("provenance") or {}).get("ops") or [])]
        pr = rep.get("provenance") or {}
        if pr:
            ops_rec.append({k: pr[k] for k in ("op", "method_note") if pr.get(k)})
        prov = {"source": src, "license": lic, "retrieved_at": dt.date.today().isoformat()}
        if any(o.get("method_note") for o in ops_rec):
            prov["ops"] = [o for o in ops_rec if o]
        item = {"name": name, "door": "op", "op": a.do, "params": params, "inputs": [str(Path(a.src).resolve())] + ([str(Path(a.other).resolve())] if a.other else []),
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
        libs = sorted({m for m in re.findall(r"^\s*(?:import|from)\s+([A-Za-z_][A-Za-z0-9_]*)", body, re.M) if m in GEO_LIBS})
        before = {str(p): sha256(p) for p in ins}
        # 5.5.0: the contract. The script gets its inputs and outputs as JSON lists in GMAP_STEP_IN, GMAP_STEP_OUT and
        # GMAP_STEP_SIDECAR (absolute paths, in the order given), so it needs no hard-coded path; anything after -- is passed on as is.
        env = {**os.environ, "GMAP_STEP_IN": json.dumps([str(p.resolve()) for p in ins]), "GMAP_STEP_OUT": json.dumps([str(p.resolve()) for p in outs]),
               "GMAP_STEP_SIDECAR": json.dumps([str(p.resolve()) for p in sidecars]), "GMAP_JOB": job["id"]}
        rc = subprocess.run([sys.executable, str(sp), *(a.rest or [])], capture_output=True, text=True, env=env)
        tail = (rc.stdout or "")[-1200:] + (("\n" + rc.stderr[-1200:]) if rc.returncode else "")
        if rc.returncode != 0:
            print(tail)
            print(STEP_CONTRACT)                            # 5.15.0 (R5): the contract under the script's own error
            raise JobError(f"the step's script ended with exit {rc.returncode}; nothing was registered", gc.EXIT_RUNTIME)
        missing = [str(p) for p in outs + sidecars if not p.is_file()]
        if missing:
            raise JobError(f"the step did not write {', '.join(missing)}; nothing was registered")
        parents, ents_ = compose_rules.parents_of(job, ins, entry_of_cached=_entry_of_cached(job))     # 5.22.0: through lineage too
        lic = merged_licence([d["provenance"]["license"] for d in parents] + [_entry_credit(x)[1] for x in ents_]) or (a.license or "as its sources")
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
        common = {"door": "registered step", "step": name, "script": sp.name, "script_sha256": sha256(sp), "libraries": libs,
                  "inputs": [{"path": str(q.resolve()), "sha256": before[str(q)]} for q in ins], "candidate_op": True}
        for k, p in enumerate(outs):
            kind = _kind_of_file(p)
            stems_ = [slug(q.stem, 24) for q in outs]       # 5.17.0: named after the file, not the output's index
            st_ = stems_[k] if stems_.count(stems_[k]) == 1 else f"{stems_[k]}-{k + 1}"
            nm = name if len(outs) == 1 else f"{name}-{st_}"
            prov = {"source": (o_src[k] if k < len(o_src) and o_src[k] else src), "license": (o_lic[k] if k < len(o_lic) and o_lic[k] else lic),
                    "retrieved_at": dt.date.today().isoformat()}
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
        for p in sidecars:
            items.append({"name": f"{name}-{slug(p.stem, 20)}", **common, "path": str(p.resolve()), "sha256": sha256(p), "bytes": p.stat().st_size, "kind": None,
                          "sidecar": True, "draw": False, "provenance": {"source": src, "license": lic, "retrieved_at": dt.date.today().isoformat()}, "at": now()})
        job["data"] = [d for d in job["data"] if d["name"] not in {i["name"] for i in items}] + items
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
             "  " + (tail.strip().splitlines()[-1][:200] if tail.strip() else "")] + next_lines("compose"))
        return gc.EXIT_OK
    else:
        raise JobError("data: plan | add | file | derive | step")
    items = split_layers(item)
    job["data"] = [d for d in job["data"] if d["name"] not in {i["name"] for i in items}] + items
    for it in items:
        log(job, "data", f"{it['door']}: {it['name']}")
    again = refresh_derived(job)
    save(job)
    out([f"in hand: {it['name']} ({it['door']}), {it.get('kind') or 'kind not read'}"
         + (f", layer {it['layer']}, {it['features']:,} feature(s)" if it.get("features") is not None else f", {it.get('bytes', 0):,} bytes")
         for it in items] + again + next_lines("compose"))
    return gc.EXIT_OK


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
        d.pop("auto_provenance", None)
        said.append(f"  {d['name']}: source and licence from its inputs now ({lic})")
    return said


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
STEP_CONTRACT = ("the step contract: GMAP_STEP_IN, GMAP_STEP_OUT and GMAP_STEP_SIDECAR are each a JSON list of absolute paths, in the order given: "
                 'ins = json.loads(os.environ["GMAP_STEP_IN"]); outs = json.loads(os.environ["GMAP_STEP_OUT"])')
ROLE_OF = {"point": "points", "line": "lines", "polygon": "polygons", "raster": "raster"}
STEP_ROLES = {"points", "lines", "polygons", "raster", "choropleth", "proportional", "context", "hillshade", "heat"}


def compose_spec(job: dict, spec_dir: Path) -> dict:
    refresh_derived(job)
    b = job["brief"]
    idoc = policy.intent_doc(b["intent"])
    spec: dict = {"mapspec_version": 1, "id": job["id"], "template": b["template"], "intent": b["intent"], "outcome": b["outcome"], "audience": b["audience"], "message": b["message"]}
    if b.get("region"):
        spec["region"] = b["region"]
    if b.get("bbox"):
        spec["extent"] = {"mode": "bbox", "bbox": b["bbox"]}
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
            policy._set(spec, "terrain.on", True)
            policy._set(spec, "terrain.source", d["path"] if d else rs_name)
            if d:
                used.add(d["name"])
                if d.get("ref"):                         # 5.5.0: the file is the library entry's, and is credited to it
                    policy._set(spec, "terrain.entry", d["ref"])
                if d.get("provenance") and d.get("door") != "library fetch":
                    policy._set(spec, "terrain.provenance", d["provenance"])
            continue
        if d is None and n.get("needs_computer"):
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
        if role_ == "hillshade" and kind == "raster" and not _is_elevation(n["chosen"]):
            # 5.21.3 (run day 7, item 19): the terrain intent shades its rasters, but a raster that is not an elevation surface (ESA WorldCover's
            # classes, a forest-loss grid) is drawn as itself, under the relief; it was composed as role: hillshade
            role_ = "raster"
        ly = {"id": lid, "source": _source_of(d, spec_dir) if d else {"type": "ref", "id": n["chosen"]}, "role": role_}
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
        if _is_input_of_later(job, d):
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
                               "columns it recognises); name its columns (geo-inspect says what it holds) or bring it as a table to join", EXIT_PERSON)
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
    for x in compose_rules.carry_join_provenance(job, layers, spec_dir):     # 5.22.0 (run day 7, item 17)
        log(job, "compose", x)
    spec["layers"] = layers
    return spec


def _message_names(job: dict, n: dict) -> bool:
    """5.22.0 (run days 4 and 5, items 13 and 15): whether the brief's message names what a water need is (a river, a lake): then it is the
    map's subject, drawn as a layer, not faintly in the context pack."""
    if n.get("theme") != "water":
        return False
    import intent_needs
    msg = intent_needs._text(job["brief"].get("message"), job["brief"].get("title"))
    return intent_needs.names(["river", "rivers", "stream", "streams", "creek", "lake", "lakes", "canal", "canals", "reservoir", "estuary", "delta"], msg) is not None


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
            if (cached and str(Path(ip).resolve()) == cached) or (len(tail) >= 4 and tail in Path(ip).stem.lower()):
                return True
    # 5.22.0 (run day 8, item 22; run day 4, items 10 and 11): a result made from the entry through a converted file, or credited to its
    # publisher (the towns derived from GeoNames are the places), stands for it; the library places were drawn beside the derived towns
    e_ = _entry(eid) or {"id": eid}
    hit = compose_rules.derived_from_entry(job, n, e_, _kind_of_entry(e_), cached)
    if hit is not None:
        log(job, "compose", f"{n['theme']}: {hit['name']} was made from {eid}; the library layer is not drawn beside it")
        return True
    return False


STAT_LEVELS = (("block-group", "block group"), ("tract", "tract"), ("county", "county"), ("state", "state"))
STAT_TOOLS = ("census_query", "fcc_bdc")


def _level_of(eid: str) -> str | None:
    return next((lv for k, lv in STAT_LEVELS if f".{k}." in f"{eid}."), None)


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
        m = e.get("measure") if isinstance(e.get("measure"), dict) else None
        tool = (e.get("delivery") or {}).get("tool")
        if e.get("type") != "statistic" or not m or tool not in STAT_TOOLS:
            continue
        pairs = [str(x) for x in e.get("pairs_with") or []]
        bnd = next((x for x in out if x is not ly and (x.get("source") or {}).get("type") == "ref"
                    and _level_of(str((x.get("source") or {}).get("id"))) and (str(x["source"]["id"]) in pairs or str(x["source"]["id"]).startswith("ref.boundary.us."))), None)
        if bnd is None:
            pid = next((x for x in pairs if ".county." in x), pairs[0] if pairs else None)
            if not pid:
                continue
            bnd = {"id": "areas", "source": {"type": "ref", "id": pid}}
            out.insert(out.index(ly), bnd)
        level = _level_of(str(bnd["source"]["id"])) or "county"
        st = _job_state(job)
        if tool == "census_query":
            import census_query as cq
            params = {"level": level, **({"in": f"state:{cq.fips(st)}"} if st else {})}
        else:
            params = {"geography": level, **({"state": st} if st else {})}
        table = ly["_table_file"] if ly.get("_table_file") else {"library": e["id"], "params": params}
        if m.get("derive") and isinstance(table, dict):
            table["derive"] = dict(m["derive"])
        if st and "where" not in bnd["source"]:
            import census_query as cq
            bnd["source"]["where"] = f"STATEFP = '{cq.fips(st)}'"                # the state's own areas, not the country's
        unit = str(m.get("unit") or "")
        bnd.update({"name": m["label"], "role": "choropleth", "value_field": m["field"],
                    "join": {"table": table, "left": "GEOID", "right": str(m.get("key") or "GEOID"), "columns": [m["field"]]},
                    "classification": {"method": "auto"},
                    "legend": {"title": m["label"] + (f" ({unit})" if unit and unit not in ("share",) else "")}})
        if ly.get("_table_file") and ly.get("provenance"):
            bnd["join"]["provenance"] = ly["provenance"]     # 5.20.0: the table in hand is credited as it came in
        out.remove(ly)
        log(job, "compose", f"{e['id']} joined to {bnd['source']['id']} at {level} level: {m['field']} drawn as a choropleth, classes auto")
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
        spec.setdefault("names", {})["on"] = True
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


_SCHEMA_CACHE: dict = {}


def _schema_has(path: str) -> bool:
    """5.11.0: whether the MapSpec schema has a field at this dotted path (an object that allows any key counts as having it)."""
    if "schema" not in _SCHEMA_CACHE:
        try:
            _SCHEMA_CACHE["schema"] = json.loads((gc.plugin_root() / "schemas" / "mapspec.schema.json").read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001 - no schema here: write the key, as before
            _SCHEMA_CACHE["schema"] = None
    node = _SCHEMA_CACHE["schema"]
    if node is None:
        return True
    parts = path.split(".")
    if parts[0] == "layers" and len(parts) > 1 and parts[1] in _layer_keys_outside_schema():
        return True                                  # 5.21.3: value_field, symbol, title, popup ... (the lint's own list)
    root = node
    for depth, part in enumerate(parts):
        layer_root = False
        if isinstance(node, dict) and node.get("type") == "array" and isinstance(node.get("items"), dict):
            node = node["items"]                     # 5.21.2: layers.<key> is a field of each layer
            layer_root = True
        props = node.get("properties") if isinstance(node, dict) else None
        if props and part in props:
            node = props[part]
            continue
        # 5.21.3 (run day 7, item 19): an object that does not close itself (no additionalProperties: false) takes any key, as JSON Schema reads
        # it: layer legend.title, classification.breaks and .reverse were called "not a layer setting" though the build reads them. The
        # MapSpec's top level and a layer's own top level stay closed (the lint's lists decide those)
        opened = node.get("additionalProperties") is not False if (node is not root and not layer_root) else node.get("additionalProperties") not in (None, False)
        if isinstance(node, dict) and (opened or node.get("patternProperties")):
            return True
        if isinstance(node, dict) and any(k in node for k in ("anyOf", "oneOf")):
            return any(isinstance(o, dict) and ((o.get("properties") or {}).get(part) is not None or o.get("additionalProperties") not in (None, False))
                       for o in node.get("anyOf") or node.get("oneOf") or [])
        return False
    return True


def _is_elevation(entry_id: str) -> bool:
    """5.21.3: whether a library entry is an elevation surface (map_raster.is_dem_entry asks the terrain registry)."""
    try:
        import map_raster
        return bool(map_raster.is_dem_entry(str(entry_id)))
    except Exception:  # noqa: BLE001 - without the registry, judge by the entry id
        return ".dem." in str(entry_id) or ".relief." in str(entry_id) or "bathymetry" in str(entry_id)


def _layer_keys_outside_schema() -> set:
    """5.21.3: the layer keys the code reads that the schema does not list (lints/mapspec_lint.py LAYER_KEYS_OUTSIDE_SCHEMA)."""
    if "layer_keys" not in _SCHEMA_CACHE:
        keys: set = set()
        try:
            src = (gc.plugin_root() / "lints" / "mapspec_lint.py").read_text(encoding="utf-8")
            m = re.search(r"LAYER_KEYS_OUTSIDE_SCHEMA = (\{[^}]*\})", re.sub(r"#[^\n]*", "", src))
            if m:
                import ast
                keys = set(ast.literal_eval(m.group(1)))
        except Exception:  # noqa: BLE001 - without the lint here, value_field and symbol are still known
            keys = {"symbol", "value_field", "title", "provenance", "popup", "popup_fields"}
        _SCHEMA_CACHE["layer_keys"] = keys
    return _SCHEMA_CACHE["layer_keys"]


def _unknown_element(key: str) -> bool:
    """5.21.2: `elements.<name>...` with a name the build does not know (elements.subtitle: MAP-SPEC-004 only at draft)."""
    if not key.startswith("elements.") or key.count(".") < 1:
        return False
    try:
        import mapspec_lint as ml
    except Exception:  # noqa: BLE001 - no lint here: say nothing
        return False
    return key.split(".")[1] not in ml.ELEMENTS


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


def write_spec(path: Path, spec: dict) -> None:
    import yaml
    path.write_text(yaml.safe_dump(spec, sort_keys=False, allow_unicode=True, width=160), encoding="utf-8")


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
    spec = compose_spec(job, path.resolve().parent)
    if path.is_file() and job.get("spec") == str(path.resolve()):      # composing again keeps the design choices already made (gmap.py set)
        try:
            old = policy._norm_keys(gc.load_mapspec(path))
            old_layers = {ly.get("id"): ly for ly in old.get("layers") or [] if isinstance(ly, dict)}
            spec["layers"] = [{**old_layers.get(ly["id"], {}), **{k: v for k, v in ly.items() if k in ("id", "source", "provenance") or ly["id"] not in old_layers}} for ly in spec["layers"]]
            for k, v in old.items():
                if k not in spec and k not in ("layers", "asks", "terrain"):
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
        except Exception:  # noqa: BLE001 - an unreadable old MapSpec is written over
            pass
    compose_rules.carry_join_provenance(job, spec["layers"], path.resolve().parent)    # 5.22.0: a join kept from the old MapSpec too
    served = spec.pop("_served_by_map", [])
    if not spec["layers"]:
        raise JobError("the job has no data yet: gmap.py data plan says how each source comes in; gmap.py data file brings the person's own", EXIT_PERSON)
    write_spec(path, spec)
    job["spec"] = str(path.resolve())
    keep_composed(job, path)
    log(job, "compose", f"the MapSpec was written: {path.name}", layers=len(spec["layers"]))
    save(job)
    dev = policy.deviations(policy._norm_keys(spec))
    L = [f"MapSpec written: {path}  ({len(spec['layers'])} layer(s): " + ", ".join(f"{ly['id']} as {ly['role']}" for ly in spec["layers"]) + ")", f"  {dev['line']}",
         *([] if (spec.get("elements") or {}).get("title", {}).get("text") else
           ['  no title was given: the message would be drawn as the title, and cut if it is long. Write one (map-text): gmap.py set elements.title.text="..."']),
         "  not written, so the builder decides: theme, look, positions, names, context, ground, locator, scale bar, north arrow",
         *[f"  {x}" for x in served]]
    for ly in spec["layers"]:                             # 5.3.0: satellite imagery is a picture of one time; the person says which
        src = ly.get("source") or {}
        st = ((_entry(str(src.get("id"))) or {}).get("delivery") or {}).get("stac") if src.get("type") == "ref" else None
        if st and st.get("cloud_property") and not src.get("dates"):
            L.append(f"  layer {ly['id']} is satellite imagery and has no dates yet. Ask the person which season or year, then: "
                     f"gmap.py set source.dates=2024-06-01/2024-09-30 --layer {ly['id']}   (source.product: true-color | false-color | ndvi)")
    out(L + _once("compose") + next_lines("draft"))
    return gc.EXIT_OK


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
    if isinstance(spec, dict) and "sheet_version" in spec:
        # 5.20.0 (run day 2, platform item 2): a SheetSpec is adopted too, and gmap.py build builds it as a sheet with every panel's rules enforced
        if not spec.get("panels"):
            raise JobError(f"{path.name} is a SheetSpec with no panels")
        job["spec"] = str(path.resolve())
        job.setdefault("adopted", []).append({"at": now(), "spec": job["spec"], "kind": "sheet"})
        log(job, "compose", f"a SheetSpec was adopted: {path.name}", panels=len(spec["panels"]))
        save(job)
        out([f"SheetSpec adopted: {path}  ({len(spec['panels'])} panel(s)); gmap.py build builds it as a sheet, the standing rules enforced on every panel"]
            + next_lines("draft"))
        return gc.EXIT_OK
    if not isinstance(spec, dict) or not spec.get("layers"):
        raise JobError(f"{path.name} has no layers: it is not a MapSpec")
    job["spec"] = str(path.resolve())
    keep_composed(job, path)
    job.setdefault("adopted", []).append({"at": now(), "spec": job["spec"]})
    log(job, "compose", f"a MapSpec written by hand was adopted: {path.name}", layers=len(spec["layers"]))
    save(job)
    dev = policy.deviations(policy._norm_keys(spec))
    L = [f"MapSpec adopted: {path}  ({len(spec['layers'])} layer(s): " + ", ".join(f"{ly.get('id')} as {ly.get('role')}" for ly in spec["layers"] if isinstance(ly, dict)) + ")",
         f"  {dev['line']}"] + lint_lines(path)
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


def cmd_set(a) -> int:
    job = load(a.job)
    if not job.get("spec"):
        raise JobError("there is no MapSpec yet: gmap.py compose writes it")
    path = Path(job["spec"])
    spec = policy._norm_keys(gc.load_mapspec(path))
    pol = policy.load()
    by_key = {k: d for d in pol.get("defaults") or [] for k in d["keys"]}
    isets = policy.intent_sets(spec)
    L = []
    target = spec
    if a.layer:
        target = next((ly for ly in spec.get("layers") or [] if ly.get("id") == a.layer), None)
        if target is None:
            raise JobError(f"no layer '{a.layer}' (layers: {', '.join(ly.get('id') for ly in spec.get('layers') or [])})")
    for kv in a.pairs:
        if getattr(a, "unset", False):
            # 5.23.2 (run day 9, item 27): a key written by mistake could not be taken out ({"__delete__": true} was written as a value)
            key = kv.split("=", 1)[0].strip()
            if _unset_path(target, key):
                L.append(f"{(a.layer + '.') if a.layer else ''}{key}: taken out")
                if not a.layer:
                    job["set_keys"] = [k for k in job.get("set_keys") or [] if k != key]
            else:
                L.append(f"  note: {(a.layer + '.') if a.layer else ''}{key} is not in the MapSpec")
            continue
        if "=" not in kv:
            raise JobError(f"set takes KEY=VALUE (got {kv})")
        key, raw = kv.split("=", 1)
        key, val = key.strip(), _value(raw.strip())
        d = None if a.layer else by_key.get(key)
        # 5.21.2 (run day 6, item 16): `set legend_label=... --layer x` and `set elements.subtitle.text=...` were written and taken without a
        # word, then ignored by the build (MAP-SPEC-011 / MAP-SPEC-004 only at draft); say it here, where the key was typed
        if not _schema_has(f"layers.{key}" if a.layer else key) or (not a.layer and _unknown_element(key)):
            L.append(f"  note: '{key}' is not a {'layer setting' if a.layer else 'MapSpec field'}, so the build ignores it (gmap.py check; "
                     f"mapspec-reference names the fields{': the subtitle is elements.title.subtitle' if 'subtitle' in key else ''})")
        if getattr(a, "repair", None):                    # 5.20.0 (the quality contract): a repair of a map below the floor
            full = f"layers.{a.layer}.{key}" if a.layer else key
            lever = f"layers.{key}" if a.layer else key
            allowed = set(job.get("quality", {}).get("levers") or [])
            if allowed and lever not in allowed and full not in allowed:
                raise JobError(f"{lever} is not a lever of the criteria below the floor ({', '.join(sorted(allowed))}): gmap.py grade lists them")
            why = policy.held(lever, spec, job["brief"].get("supplied") or [])
            if why:
                raise JobError(f"{lever} is held ({why}); a repair never changes what the person asked for or wrote", EXIT_PERSON)
            reps = spec.setdefault("repairs", [])
            reps[:] = [r for r in reps if r.get("set") != full] + [{"set": full, "criterion": a.repair.strip().upper()}]
            job.setdefault("quality", {}).setdefault("pending", []).append({"criterion": a.repair.strip().upper(), "lever": full, "value": val, "at": now()})
            L.append(f"{full} = {policy._show(val) if not isinstance(val, (dict, list)) else json.dumps(val)}  (repair of {a.repair.strip().upper()})")
            policy._set(target, key, val)
            continue
        if d is not None and not policy._same(val, d.get("value"), d.get("same") or []) and not (key in isets and policy._same(val, isets[key], [])):
            if not a.asked:
                raise JobError(f"{key} is a standing default ({d['says']}). Change it only on the person's word: gmap.py set {key}={raw} --asked \"<their words>\"", EXIT_PERSON)
            asks = spec.setdefault("asks", [])
            if isinstance(asks, list):
                asks[:] = [x for x in asks if not (isinstance(x, dict) and x.get("set") == key)] + [{"set": key, "words": a.asked.strip()}]
            job["asks"] = [x for x in job.get("asks") or [] if x["set"] != key] + [{"set": key, "value": val, "words": a.asked.strip()}]
            L.append(f"{key} = {policy._show(val)}  (asked: \"{a.asked.strip()}\")")
        else:
            L.append(f"{(a.layer + '.') if a.layer else ''}{key} = {policy._show(val) if not isinstance(val, (dict, list)) else json.dumps(val)}")
        policy._set(target, key, val)
        if not a.layer:                                   # 5.21.5 (run day 6 TODO, items 16, 18): kept when compose runs again
            job["set_keys"] = [k for k in job.get("set_keys") or [] if k != key] + [key]
        if not a.layer and key.startswith("elements.") and key.count(".") >= 2:
            spec["elements"].setdefault(key.split(".")[1], {}).setdefault("on", True)
    for x in compose_rules.carry_join_provenance(job, spec.get("layers") or [], path.resolve().parent):
        L.append(f"  {x}")                                 # 5.22.0 (run day 7, item 17): a join set to a file of the job credits it
    write_spec(path, spec)
    log(job, "compose", "the MapSpec was changed", keys=[kv.split("=", 1)[0] for kv in a.pairs], asked=bool(a.asked))
    save(job)
    out(L + [f"  {policy.deviations(spec)['line']}"])
    return gc.EXIT_OK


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
BUILD_KINDS = ("map", "web", "sheet", "atlas")
KIND_FORMATS = {"map": "svg,pdf,png", "web": "html", "sheet": "svg,pdf,png", "atlas": "pdf"}
KIND_WORDS = {"map": "print map", "web": "web page", "sheet": "comparison sheet", "atlas": "atlas"}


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


def _run_atlas(spec: Path, out_dir: Path, env: dict, formats: str, atlas_args: list[str]) -> tuple[int, dict | None, str]:
    """An atlas on the road: atlas.py build with the rules enforced on every page (build_map.build -> policy.on_build in enforce mode)."""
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
    rev = [f for f in fs if f.get("id") == "MAP-POL-001"]
    dl = doc.get("deliverable")
    files = [str(dl)] if isinstance(dl, str) else ([str(x) for x in (dl or {}).get("files") or []] if isinstance(dl, dict) else [])
    res = {"kind": "atlas", "blocked": not doc.get("ok"), "files": files, "findings": fs, "stem": spec.stem,
           "deviations": {"counts": {"unexplained": len(rev)}, "reverted": [{"key": (f.get("detail") or {}).get("key"), "line": f.get("message")} for f in rev],
                          "line": f"deviations put back to the default over the atlas pages: {len(rev)}"}}
    n = {s_: sum(1 for f in fs if f.get("severity") == s_) for s_ in ("BLOCK", "WARN", "INFO")}
    lines = [f"{'BLOCKED' if res['blocked'] else 'built'}: atlas of {spec.name}", *[f"file: {x}" for x in files[:6]], res["deviations"]["line"],
             f"findings: {n['BLOCK']} BLOCK, {n['WARN']} WARN, {n['INFO']} INFO",
             # 5.23.2 (run day 9, item 26): the digest said "1 BLOCK" and not which; the BLOCK is the next thing the person needs
             *[f"  {f.get('id')} BLOCK: {str(f.get('message') or '')[:300]}" for f in fs if f.get("severity") == "BLOCK"]]
    return rc.returncode, res, "\n".join(lines)


def _run_build(job: dict, extra: list[str], kind: str = "map", atlas_args: list[str] | None = None) -> tuple[int, dict | None, str]:
    """The plugin's own build as a person would run it (token, lint, build), with the standing rules enforced. -> (exit, result, digest).
    5.20.0: `kind` map, web and sheet run build_map (a SheetSpec is a sheet; a page is --formats html); atlas runs atlas.py build."""
    spec = Path(job["spec"])
    out_dir = spec.parent / "out"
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
        if isinstance(tbl, str) and not (base / tbl).exists():
            out.append({"id": "MAP-JOIN-001", "severity": "BLOCK", "message": f"layer '{lid}': join table {tbl} is not there", "fix": "the table's right path"})
        if ly.get("role") == "choropleth" and not ly.get("value_field"):
            out.append({"id": "MAP-SPEC-003", "severity": "BLOCK", "message": f"layer '{lid}': a choropleth needs value_field", "fix": f"gmap.py set value_field=<column> --layer {lid}"})
    for ln in policy.deviations(policy._norm_keys(spec))["unexplained_lines"]:
        out.append({"id": "MAP-POL-001", "severity": "WARN", "message": ln, "fix": "drawn at its default; if the person asked for it: gmap.py set KEY=VALUE --asked \"their words\""})
    return out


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


def lint_lines(spec: Path) -> list[str]:
    """The MapSpec's own findings as lines, BLOCK first (5.5.0)."""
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


def reading_flags(v: dict) -> list[str]:
    flags = []
    for k, (op, lim) in READING_LIMITS.items():
        x = v.get(k)
        if isinstance(x, (int, float)) and not (x >= lim if op == ">=" else x <= lim):
            flags.append(f"{k} {x} (should be {op} {lim})")
    return flags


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


def cold_packet(job: dict, pictures: list[Path]) -> dict | None:
    """The cold read's prompt for a fresh agent: the pictures and five questions, and nothing about what the map is meant to say."""
    try:
        import shutil

        import map_evaluate as me
        n = len(job.get("drafts") or []) + 1
        od = job_dir(job["id"]) / "cold" / f"draft-{n}"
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


def atlas_args_of(job: dict, a) -> list[str]:
    """5.22.0: an atlas's --by, --layer and --field from this command, else the ones the job kept from the last draft or build."""
    got = [x for k, v in (("--by", getattr(a, "by", None)), ("--layer", getattr(a, "atlas_layer", None)), ("--field", getattr(a, "field", None)))
           if v for x in (k, v)]
    if got and getattr(a, "contact_sheet", False):          # 5.23.4 (run day 10, item 30): the contact sheet from the road, not only the pipeline
        got.append("--contact-sheet")
    if got:
        job["atlas_args"] = got
    return list(job.get("atlas_args") or [])


def _draft_atlas(job: dict, atlas_args: list[str]) -> tuple[int, dict | None, str]:
    """5.22.0 (run day 8 TODO): an atlas's draft is its first pages as pictures (atlas.py plan, then build --values of the first
    ATLAS_DRAFT_PAGES, PNG) in out/draft-atlas, not the print map's draft of the whole MapSpec."""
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
    code, res, digest = _run_atlas(spec, spec.parent / "out" / "draft-atlas", env, "png", args)
    return code, res, f"atlas draft: the first {ATLAS_DRAFT_PAGES} page(s) as pictures\n" + digest


def cmd_draft(a) -> int:
    job = load(a.job)
    if not job.get("spec"):
        raise JobError("there is no MapSpec yet: gmap.py compose writes it")
    kind = build_kind(job, getattr(a, "as_kind", None))
    # 5.22.0 (run day 8 TODO): a sheet or an atlas job drafted the print map; a sheet is drafted as itself (its panels fetch their own layers),
    # an atlas as its first pages, a page as the page
    pl, ok = prepare_data(job, ground=not a.no_ground) if kind in ("map", "web", "atlas") else ([], True)
    if not ok:
        save(job)
        out(pl)
        return gc.EXIT_SERVICE
    if kind == "atlas":
        code, res, digest = _draft_atlas(job, atlas_args_of(job, a))
    elif kind == "sheet":
        code, res, digest = _run_build(job, ["--formats", "png"], kind="sheet")
    elif kind == "web":
        code, res, digest = _run_build(job, ["--formats", "html"], kind="web")
    else:
        code, res, digest = _run_build(job, ["--draft"])
    L = pl + ([f"Drafted as {'an' if KIND_WORDS[kind][0] in 'aeiou' else 'a'} {KIND_WORDS[kind]}"] if kind != "map" else []) + [digest]
    rec = {"at": now(), "exit": code, "blocked": bool((res or {}).get("blocked")), **({"kind": kind} if kind != "map" else {})}
    if res is None:
        job["drafts"].append(rec)
        save(job)
        out(L)
        return code or gc.EXIT_RUNTIME
    rec["deviations"] = (res.get("deviations") or {}).get("counts")
    rec["reverted"] = [r["key"] for r in (res.get("deviations") or {}).get("reverted") or []]
    files = [Path(f) for f in res.get("files") or []]
    pic = next((f for f in files if f.name.endswith("_draft.png")), None) or next((f for f in files if f.suffix == ".png" and "_mute" not in f.name), None)
    mute = next((f for f in files if f.name.endswith("_mute.png")), None)
    if pic is None:
        stem = res.get("stem")
        cand = sorted((Path(job["spec"]).parent / "out").glob(f"{stem}*_draft.png")) if stem else []
        pic = cand[-1] if cand else None
        mute = mute or next(iter(sorted((Path(job["spec"]).parent / "out").glob(f"{stem}*_mute.png"))), None) if stem else mute
    if pic is not None and pic.is_file():
        off = policy.applicability(policy._norm_keys(gc.load_mapspec(Path(job["spec"]))))["readings_off"]
        try:
            mm = measure_picture(pic, job_dir(job["id"]) / "draft.svg")
            rl = readings(pic, None, off, mm)
            vals = reading_values(mm)
            rec["readings"] = {"values": vals, "flags": reading_flags(vals)}
            if rec["readings"]["flags"]:
                rl.append("  past its line: " + "; ".join(rec["readings"]["flags"]))
        except Exception as ex:  # noqa: BLE001 - readings are a help
            rl = [f"  the readings could not be made ({type(ex).__name__})"]
        L += ["", "Readings (measurements of this draft, not grades)"] + (rl or ["  none could be made from this picture"])
        rec["picture"] = str(pic)
        rec["picture_sha"] = sha = picture_sha(pic)
        L += ["", f"Look at: {pic}" + (f"  and  {mute}" if mute else "")]
        # 5.5.0 (E-01): the cold read is made on the draft about to be built. A new picture gets a new packet; a cold read of an
        # earlier picture is marked stale (it used to be made once, on draft 1, and never again).
        prev = last_cold_packet(job)
        changed = bool(prev and prev.get("picture_sha") != sha)
        if changed and (job.get("cold_read") or {}).get("made"):
            job["cold_read"]["stale"] = True
            L += ["", "The cold read came back for an earlier draft; this picture has changed since, so that read is stale."]
        if (not a.no_cold and (prev is None or changed)) or a.cold:
            pk = cold_packet(job, [p for p in (pic, mute) if p is not None and p.is_file()][:1])
            if pk:
                rec["cold_asked"] = True
                rec["cold"] = pk
                L += ["", "Cold read (on the draft you mean to build): start a NEW agent with exactly this, and nothing else:",
                      f'  "Read the file {pk["prompt"]} and follow its instructions exactly. Do nothing else."',
                      "  Never answer it yourself and never tell that agent what the map is about. Then:",
                      f'  gmap.py cold --answer "{pk["answer"]}"',
                      "  With no way to start a fresh agent here, say so: gmap.py cold --none"]
    job["drafts"].append(rec)
    log(job, "draft", "a draft was built", blocked=rec["blocked"])
    history_line(job, "draft", rec)
    save(job)
    out(L + next_lines("build"))
    return code


def cmd_cold(a) -> int:
    job = load(a.job)
    msg = spec_message(job)
    if a.none:
        job["cold_read"] = {"made": False, "why": "no fresh agent could be started in this session", "at": now()}
        log(job, "draft", "no cold read was made")
        save(job)
        out(["no cold read made (recorded). The map trace's graded read, after the map is finished, still gives one."])
        return gc.EXIT_OK
    said = a.text
    if a.answer:
        try:
            doc = json.loads(Path(a.answer).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise JobError(f"{a.answer} is not there yet or is not JSON: the fresh agent writes it") from None
        said = next((str(doc[k]) for k in ("telling", "tells", "says", "message", "q1", "1") if isinstance(doc, dict) and doc.get(k)), None) or \
            (str(next(iter(doc.values()))) if isinstance(doc, dict) and doc else None)
        outcome = doc.get("outcome") if isinstance(doc, dict) else None
    else:
        outcome = None
    if not said:
        raise JobError('give the reader\'s answer: --answer FILE (the agent\'s JSON) or --text "what they said the map tells"')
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
    out(L + next_lines("build"))
    return gc.EXIT_OK


def cmd_build(a) -> int:
    job = load(a.job)
    if not job.get("spec"):
        raise JobError("there is no MapSpec yet: gmap.py compose writes it")
    kind = build_kind(job, getattr(a, "as_kind", None))          # 5.20.0 (run day 2, platform item 2)
    a.formats = getattr(a, "formats", None) or KIND_FORMATS[kind]
    pl, ok = prepare_data(job) if kind != "sheet" else ([], True)      # a sheet's panels fetch their own layers when they are planned
    if not ok:
        save(job)
        out(pl)
        return gc.EXIT_SERVICE
    atlas_args = atlas_args_of(job, a)                     # 5.22.0: kept from the draft when the build names none
    code, res, digest = _run_build(job, ["--formats", a.formats] + (["--strict"] if a.strict else []) + (["--px", a.px] if getattr(a, "px", None) else []),
                                   kind=kind, atlas_args=atlas_args)
    L = pl + ([f"Built as {'an' if KIND_WORDS[kind][0] in 'aeiou' else 'a'} {KIND_WORDS[kind]} on the road (the standing rules enforced)"] if kind != "map" else []) + [digest]
    if cold_is_stale(job):           # 5.5.0: said, not refused; the evaluation stays observe only
        L += ["", "WARN the cold read is stale: it read an earlier draft. gmap.py draft --cold makes a packet for the latest picture."]
    rec = {"at": now(), "exit": code, "formats": a.formats, "kind": kind}
    if res is not None:
        dev = res.get("deviations") or {}
        rec.update(files=res.get("files") or [], blocked=bool(res.get("blocked")), deviations=dev.get("counts"), reverted=[r["key"] for r in dev.get("reverted") or []],
                   stem=res.get("stem"), not_applicable=(res.get("not_applicable") or {}).get("count", 0))
        rec["changed_since_compose"] = spec_changes(job)[:60] if kind != "atlas" else []
        if rec["changed_since_compose"]:
            L += ["", f"Changed by hand since compose ({len(rec['changed_since_compose'])}): " + ", ".join(rec["changed_since_compose"][:12])
                  + (" ..." if len(rec["changed_since_compose"]) > 12 else "")]
        note_usage(job)
        # 5.20.0 (audit C1): the final map is measured as the draft was, and the readings go in the job and the result file
        png = next((Path(f) for f in rec["files"] if str(f).lower().endswith(".png") and "_draft" not in str(f) and "_mute" not in str(f)), None)
        if png is not None and png.is_file():
            try:
                svg = next((Path(f) for f in rec["files"] if str(f).lower().endswith(".svg")), None)
                vals = reading_values(measure_picture(png, svg))
                rec["readings"] = {"values": vals, "flags": reading_flags(vals), "picture": str(png)}
                if rec["readings"]["flags"]:
                    L += ["", "Readings of the finished map past their line: " + "; ".join(rec["readings"]["flags"])]
                rp = res.get("_result_path")
                if rp and Path(rp).is_file():
                    doc = json.loads(Path(rp).read_text(encoding="utf-8"))
                    doc["readings"] = rec["readings"]
                    # 5.20.0 (audit C2): a reading past its line is a finding of the map, WARN (never a BLOCK: the lines are not calibrated yet)
                    doc["findings"] = [f for f in doc.get("findings") or [] if not str(f.get("id", "")).startswith("MAP-READ-")] + [
                        {"id": "MAP-READ-001", "severity": "WARN", "message": f"a reading of the finished map is past its line: {fl}"} for fl in rec["readings"]["flags"]]
                    Path(rp).write_text(json.dumps(doc, indent=2, default=str), encoding="utf-8")
            except Exception as ex:  # noqa: BLE001 - readings are a help
                rec["readings"] = {"error": type(ex).__name__}
    job["builds"].append(rec)
    log(job, "build", "the map was built", blocked=rec.get("blocked"))
    history_line(job, "build", rec)
    save(job)
    if res is not None and not res.get("blocked"):
        L += [""] + road_lines(road_of(job))
    if res is None or res.get("blocked") or code not in (0, None):
        # 5.20.1 (run day 3, item 7): a build that stopped is fixed and built again; the grade step comes after a finished map
        out(L + ["", "Next", "Fix the MapSpec for the finding above (a BLOCK is a rule the map breaks), then: gmap.py build"])
        return code
    out(L + next_lines("grade"))
    return code


# ---------------------------------------------------------------------------------------------------------------- 5.20.0: the grade gate
def _q(job: dict) -> dict:
    q = job.setdefault("quality", {})
    for k, v in (("runs", []), ("repairs", []), ("pending", []), ("backlog", [])):
        q.setdefault(k, v)
    return q


def _gate_files(job: dict) -> tuple[list[str], str | None]:
    """The latest unblocked build's picture and its SVG, and the picture's hash (a gate run belongs to one picture)."""
    b = next((x for x in reversed(job.get("builds") or []) if not x.get("blocked") and x.get("exit") in (0, None) and x.get("files") and x.get("kind") != "video"), None)
    if b is None:
        return [], None
    fs = [str(f) for f in b["files"] if Path(f).suffix.lower() in (".png", ".svg") and Path(f).is_file()]
    png = next((f for f in fs if f.lower().endswith(".png")), None)
    if not fs:
        # 5.21.7 (run day 8, items 22-24): a page build was never graded ("no finished, unblocked build"); the page is graded from its
        # default views at desktop and phone size, as map-evaluate takes them
        fs = [str(f) for f in b["files"] if Path(f).suffix.lower() in (".html", ".htm") and Path(f).is_file()][:1]
        return fs, picture_sha(Path(fs[0])) if fs else None
    return fs, picture_sha(Path(png)) if png else None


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


def cmd_grade(a) -> int:
    """The quality gate before hand-over (owner decisions, 2026-12-02): fresh agents grade the finished map; below the floor it is
    repaired through the levers no ask holds, at most twice, then ships, with a statement when the floor is still not met."""
    import map_evaluate as me
    job = load(a.job)
    q = _q(job)
    files, sha = _gate_files(job)
    if not files:
        raise JobError("there is no finished, unblocked build to grade: gmap.py build first")
    if a.none:
        q.update(stop="not graded: no fresh agent could be started in this session", graded=False, at=now())
        log(job, "grade", "no graded read was made")
        save(job)
        out(["not graded (recorded): this session cannot start a fresh agent. Say so when the map is handed over; the map trace grades it later."])
        return gc.EXIT_OK
    run = next((r for r in q["runs"] if r.get("picture_sha") == sha), None)
    L: list[str] = []
    if run is None:
        if q.get("stop") and q["runs"]:
            L.append("this picture is new since the map was graded; it is graded again")
            q.pop("stop", None)
        try:
            g = me.gate_start(job["id"], files, len(q["runs"]) + 1)
        except Exception as ex:  # noqa: BLE001 - the evaluator's own refusal (MAP-EVAL-009: no Chromium) is the answer; anything else is raised
            if getattr(ex, "fid", None) != "MAP-EVAL-009":
                raise
            raise JobError(f"{ex.fid}: {ex}") from None
        run = {"run": g["run"], "picture_sha": sha, "build": len(job.get("builds") or []), "at": now(), "state": "reads"}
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
    if v["state"] in ("reads", "more"):
        if v["state"] == "more":
            run["first_read"] = v["first_read"]
            L.append(f"First graded read: Effectiveness {v['first_read']['effectiveness']}, Craft {v['first_read']['craft']}. {v['why']}.")
        L += ["", "Reads to make. Each by a NEW agent, given exactly this and nothing else (never answer one yourself, never say what the map is about):"]
        for p in v["pending"][:3]:
            L.append(f'  {p["read"]}: "Read the file {p["prompt"]} and follow its instructions exactly. Do nothing else."')
            L.append(f'     then: gmap.py grade --save {p["read"]} --answer "{p["answer"]}"')
        if len(v["pending"]) > 3:
            L.append(f"  ... {len(v['pending']) - 3} more after these")
        L.append("  The graded reads are written once the cold read is saved. With no way to start a fresh agent here: gmap.py grade --none")
        save(job)
        out(L)
        return gc.EXIT_OK
    # graded
    summary = {k: v.get(k) for k in ("effectiveness", "craft", "works", "caps", "reads", "floor_met", "target_met", "rubric_version")}
    run.update(summary)
    if q.get("first_run") is None:
        q["first_run"] = dict(summary, first_read=v.get("first_read"))
    prev = next((r for r in reversed(q["runs"][:-1]) if r.get("state") == "graded"), None) if len(q["runs"]) > 1 else None
    if prev and q["pending"]:
        lo_prev = min(x for x in (prev.get("effectiveness"), prev.get("craft")) if x is not None)
        lo_now = min(x for x in (v.get("effectiveness"), v.get("craft")) if x is not None)
        for r in q["pending"]:
            q["repairs"].append({**r, "gain": round(lo_now - lo_prev, 2), "run": run["run"]})
        q["pending"] = []
    q["shipped"] = summary
    L += ["The map against the quality floor:"] + _verdict_lines(v)
    repairs_done = len({r["run"] for r in q["repairs"]})
    if v["floor_met"]:
        q["stop"] = "floor met"
        q["levers"] = []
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
            q["statement"] = exhausted_statement(v, plan, stop)
            L += ["", "Exhausted. The map ships with this statement (say it when you hand the map over):", "  " + q["statement"]]
        else:
            q["levers"] = sorted({f for p in plan for f in p["free"]})
            q.pop("stop", None)
            L += ["", f"Below the floor: repair it before it ships (pass {repairs_done + 1} of at most {v['max_repairs']}). Change only these levers, "
                  "each with the criterion it is for, then build and grade again:"]
            for p in plan:
                if not p["free"]:
                    continue
                L.append(f"  {p['criterion']} {p['name']} ({p['score']}): " + ", ".join(p["free"]))
                for r_ in p.get("repairs")[:2]:
                    L.append(f"     a reader's repair note: {r_['text']}")
            L += ["  gmap.py set <key>=<value> [--layer <id>] --repair <criterion>   then   gmap.py build   then   gmap.py grade",
                  "  Never change a key an ask holds. A new picture gets new fresh reads; the agent that builds never grades."]
    # the result file carries the verdict, so the hand-off check and the person see it
    try:
        b = (job.get("builds") or [])[run["build"] - 1]
        rp = next((Path(f).with_name(Path(f).name.split(".")[0] + ".result.json") for f in b.get("files") or [] if str(f).endswith(".png")), None)
        if rp and rp.is_file():
            doc = json.loads(rp.read_text(encoding="utf-8"))
            doc["quality"] = {"first_run": q.get("first_run"), "shipped": q.get("shipped"), "stop": q.get("stop"), "statement": q.get("statement"),
                              "repairs": q.get("repairs"), "graded_reads": sum(int(r.get("reads") or 0) for r in q["runs"])}
            rp.write_text(json.dumps(doc, indent=2, default=str), encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass
    log(job, "grade", "the map was graded", floor_met=v["floor_met"])
    history_line(job, "grade", {"at": now(), "exit": 0, "blocked": False, "quality": {"first_run": q.get("first_run"), "shipped": q.get("shipped"),
                                                                                       "stop": q.get("stop"), "repairs": len(q["repairs"])}})
    save(job)
    out(L + ([] if q.get("levers") else next_lines("review")))
    return gc.EXIT_OK


# ---------------------------------------------------------------------------------------------------------------- the road, usage
def road_of(job: dict) -> dict:
    """How this map was made, from the job's own record (the road rubric's measures for one map)."""
    data = job.get("data") or []
    refs = [n for n in job["needs"] if n.get("status") == "chosen" and not any(d.get("need") == n["theme"] for d in data)]
    doors = [d["door"] for d in data] + ["library layer"] * len(refs)
    steps = [d for d in data if d["door"] == "registered step"]
    last = (job.get("builds") or [{}])[-1]
    printed = next((b for b in reversed(job.get("builds") or []) if b.get("kind") != "video"), {})
    dev = last.get("deviations") or {}
    seen = sum(len(n.get("candidates") or []) for n in job["needs"])
    used = sorted({n["chosen"] for n in job["needs"] if n.get("chosen")})
    enrich = job.get("enrich") or []
    offered = {e["theme"] for e in enrich}
    added = [n["theme"] for n in job["needs"] if n.get("added") and n["theme"] not in offered]
    # 5.20.0 (run day 1, items 1-3): the asks the build does not count (the sheet, the audience, an ask with no default behind it) are the
    # person's too: "asked 0" was printed for a job whose template and audience were asked
    brief_asked = sorted(set((job["brief"].get("chosen") or {}).keys()) | {x["set"] for x in job.get("asks") or [] if policy.default_of(x["set"]) is None})
    return {"job": job["id"], "layers": len(doors), "through_the_door": len(doors), "by_door": {k: doors.count(k) for k in sorted(set(doors))},
            "asked_in_brief": brief_asked, "needs_added": added, "videos": len([b for b in job.get("builds") or [] if b.get("kind") == "video"]),
            "registered_steps": [{"name": d["name"], "libraries": d.get("libraries") or []} for d in steps],
            "sources_seen": seen, "sources_taken": used, "needs": len(job["needs"]), "enrichment": {"offered": len(enrich), "accepted": sum(1 for e in enrich if e.get("answer") == "accepted") + len(added),
                                                                                             "declined": sum(1 for e in enrich if e.get("answer") == "declined")},
            "deviations": dev or None, "put_back": last.get("reverted") or [], "cold_read": (job.get("cold_read") or {}).get("made"),
            "drafts": len(job.get("drafts") or []), "builds": len(job.get("builds") or []),
            # 5.20.0 (audit C4): a draft that BLOCKed is a retry, counted apart from the drafts that could be looked at
            "drafts_blocked": sum(1 for d in job.get("drafts") or [] if d.get("blocked") or d.get("exit") not in (0, None)),
            "builds_blocked": sum(1 for b in job.get("builds") or [] if b.get("blocked") or b.get("exit") not in (0, None)),
            "readings_final": (printed.get("readings") or {}).get("values"),
            "readings_flags": (printed.get("readings") or {}).get("flags") or [],
            "changed_since_compose": len(printed.get("changed_since_compose") or []),
            # 5.20.0 (the quality contract): first-run and shipped numbers, the repairs and why the loop stopped
            "quality": {k: (job.get("quality") or {}).get(k) for k in ("first_run", "shipped", "repairs", "stop", "statement")} if job.get("quality") else None}


def road_lines(r: dict) -> list[str]:
    d = r.get("deviations") or {}
    L = [f"Road (job {r['job']})",
         f"  layers through the plugin's door: {r['through_the_door']} of {r['layers']}  (" + ", ".join(f"{k}: {v}" for k, v in r["by_door"].items()) + ")",
         f"  sources seen {r['sources_seen']}, taken {len(r['sources_taken'])} for {r['needs']} need(s); also offered {r['enrichment']['offered']} "
         f"(accepted {r['enrichment']['accepted']}, declined {r['enrichment']['declined']})"
         + (f"; needs added after the brief: {', '.join(r['needs_added'])}" if r.get("needs_added") else ""),
         "  deviations from the defaults: " + (f"asked {d.get('asked', 0) + len(r.get('asked_in_brief') or [])}, intent {d.get('intent', 0)}, "
                                               f"unexplained {d.get('unexplained', 0)}" if d else "not known yet")
         + (f" (asked in the brief: {', '.join(r['asked_in_brief'])})" if d and r.get("asked_in_brief") else "")
         + (f"; put back: {', '.join(r['put_back'])}" if r["put_back"] else ""),
         f"  registered steps (candidate ops): {len(r['registered_steps'])}" + (": " + ", ".join(s["name"] for s in r["registered_steps"]) if r["registered_steps"] else ""),
         "  cold read: " + {True: "made", False: "not made (no fresh agent here)", None: "not made yet"}[r["cold_read"]],
         f"  drafts: {r['drafts']} ({r.get('drafts_blocked', 0)} stopped by a BLOCK); builds: {r['builds']} ({r.get('builds_blocked', 0)} stopped)"
         + (f", of them {r['videos']} video(s) made from the MapSpec" if r.get("videos") else "")]
    if r.get("readings_flags"):
        L.append("  readings past their line: " + "; ".join(r["readings_flags"]))
    if r.get("changed_since_compose"):
        L.append(f"  MapSpec keys changed by hand after compose: {r['changed_since_compose']}")
    q = r.get("quality") or {}
    if q.get("first_run"):
        fr, sh = q["first_run"], q.get("shipped") or {}
        L.append(f"  quality: first run Effectiveness {fr.get('effectiveness')} / Craft {fr.get('craft')}; shipped {sh.get('effectiveness')} / {sh.get('craft')}"
                 f" after {len({x['run'] for x in q.get('repairs') or []})} repair pass(es); stopped: {q.get('stop') or 'not yet'}")
        if q.get("statement"):
            L.append(f"  statement: {q['statement']}")
    elif q.get("stop"):
        L.append(f"  quality: {q['stop']}")
    else:
        L.append("  quality: not graded yet (gmap.py grade)")
    return L


def history_line(job: dict, kind: str, rec: dict) -> None:
    """5.20.0 (audit C6): one line per draft or build in <workdir>/builds.jsonl, so maps can be compared across jobs and sessions."""
    try:
        row = {"at": rec.get("at") or now(), "job": job["id"], "kind": kind, "intent": job["brief"].get("intent"), "geography": job.get("geography"),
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


def record_videos(job: dict, files: list[Path] | None = None, tool: str | None = None) -> list[str]:
    """5.20.0 (run day 1, items 1-3): a video made from the job's MapSpec by another tool (an atlas rollout, a views tour, an events video)
    is a build of the job: recorded with its files and the MapSpec's deviations from the defaults. Video jobs said "no finished build" and
    their deviations were never counted. With no files given, the videos in the MapSpec's out/ folder written since the job began."""
    if not job.get("spec"):
        return []
    spec_p = Path(job["spec"])
    have = {str(f) for b in job.get("builds") or [] for f in b.get("files") or []}
    if files is None:
        try:
            t0 = dt.datetime.fromisoformat(job["created"]).timestamp()
        except (KeyError, ValueError):
            t0 = 0.0
        try:
            files = sorted(p for p in (spec_p.parent / "out").rglob("*") if p.suffix.lower() in VIDEO_EXT and p.stat().st_mtime >= t0 and ".frames" not in p.parts)
        except OSError:
            files = []
    new = [p.resolve() for p in files if p.is_file() and str(p.resolve()) not in have]
    if not new:
        return []
    try:
        dev = policy.deviations(policy._norm_keys(gc.load_mapspec(spec_p)))
    except Exception:  # noqa: BLE001
        dev = {"counts": None, "items": []}
    rec = {"at": now(), "exit": 0, "kind": "video", "tool": tool, "files": [str(p) for p in new], "blocked": False, "deviations": dev.get("counts"),
           "reverted": [], "formats": ",".join(sorted({p.suffix.lstrip(".") for p in new}))}
    job["builds"].append(rec)
    log(job, "build", f"{len(new)} video file(s) made from the MapSpec recorded", tool=tool)
    history_line(job, "video", rec)
    return [f"  recorded as a build of the job (a video made from its MapSpec): {rel(p)}" for p in new]


def cmd_record(a) -> int:
    job = load(a.job)
    files = [Path(f).expanduser() for f in a.files]
    missing = [str(f) for f in files if not f.is_file()]
    if missing:
        raise JobError(f"not a file here: {', '.join(missing)}")
    L = record_videos(job, files, a.tool)
    save(job)
    out(L or ["already recorded"])
    return gc.EXIT_OK


def cmd_review(a) -> int:
    job = load(a.job)
    found = record_videos(job)
    r = road_of(job)
    job["road"] = r
    log(job, "review", "the road was measured")
    save(job)
    L = found + road_lines(r)
    if not job.get("builds"):
        L.append("  no finished build yet: gmap.py build (a video made from the MapSpec: gmap.py record FILE)")
    out(L + ["", "The map trace (/map-trace) reads the whole session afterwards; the quality numbers above are the grade step's, made by fresh agents before hand-over."])
    return gc.EXIT_OK


def cmd_status(a) -> int:
    job = load(a.job)
    order = steps_doc().get("order") or []
    at = job.get("step", "brief")
    nxt = order[min(order.index(at) + 1, len(order) - 1)] if at in order else "sources"
    msg = spec_message(job)                               # 5.20.0 (run day 2, item 6): the message the map now carries (an adopted MapSpec's)
    L = [f"Job {job['id']} is at: {at}", f"  message: {msg}" + ("" if msg == job["brief"]["message"] else "  (the MapSpec's; the brief said: "
                                                                 + job["brief"]["message"] + ")"), f"  intent {job['brief']['intent']}, for {job['brief']['outcome']}",
         "  needs: " + (", ".join(f"{n['theme']} ({n.get('chosen') or 'open'})" for n in job["needs"]) or "none"),
         f"  data in hand: {', '.join(d['name'] + ' (' + d['door'] + ')' for d in job['data']) or 'none'}", f"  MapSpec: {job.get('spec') or 'not written'}",
         f"  drafts {len(job['drafts'])}, builds {len(job['builds'])}"]
    out(L + next_lines(nxt))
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
    b.add_argument("--region")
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
    n = job_arg(sub.add_parser("need"))
    n.add_argument("op", choices=["add", "decline"])
    n.add_argument("theme", nargs="+", help="one or more themes; 5.20.0: 'offers' is every 'also available here' line not yet answered")
    n.add_argument("--why")
    d = job_arg(sub.add_parser("data"))
    d.add_argument("op", choices=["plan", "add", "file", "derive", "step"])
    d.add_argument("name", nargs="?")
    d.add_argument("--file")
    d.add_argument("--path")
    d.add_argument("--layer")
    d.add_argument("--tool")
    d.add_argument("--source")
    d.add_argument("--license")
    d.add_argument("--op", dest="do")
    d.add_argument("--in", dest="src_many", nargs="+")
    d.add_argument("--other")
    d.add_argument("--other-layer")
    d.add_argument("--out", dest="out_many", nargs="+", help="FILE[:role] ... (a step's drawn outputs; role: points, lines, polygons, raster, ...)")
    d.add_argument("--sidecar", nargs="+", help="a step's outputs that are not drawn (stats JSON, CSV)")
    d.add_argument("--out-source", nargs="+", help="each --out file's own source, in order (else the step's --source)")
    d.add_argument("--out-license", nargs="+", help="each --out file's own licence, in order")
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
    ck = job_arg(sub.add_parser("check"))
    ck.add_argument("--spec", help="a MapSpec file (default: the job's)")
    gr = job_arg(sub.add_parser("grade"))
    gr.add_argument("--save", help="the read's id, as grade printed it (output:cold, output:graded-1)")
    gr.add_argument("--answer", help="the fresh agent's JSON file")
    gr.add_argument("--none", action="store_true", help="no fresh agent can be started in this session: recorded, and said at hand-over")
    dr = job_arg(sub.add_parser("draft"))
    dr.add_argument("--no-cold", action="store_true")
    dr.add_argument("--no-ground", action="store_true", help="5.0.1: fetch the map's library layers and leave the detailed ground for later")
    dr.add_argument("--cold", action="store_true", help="ask for a cold read again (the frame or the emphasis changed)")
    dr.add_argument("--as", dest="as_kind", choices=list(BUILD_KINDS), help="5.22.0: what to draft (default: the brief's --kind, else what the MapSpec is)")
    dr.add_argument("--by", help="an atlas: one map per field value, time, admin1, admin2, regions or h3 (atlas.py --by)")
    dr.add_argument("--atlas-layer", help="an atlas: the layer it divides by (atlas.py --layer)")
    dr.add_argument("--field", help="an atlas: the field it divides by (atlas.py --field)")
    co = job_arg(sub.add_parser("cold"))
    co.add_argument("--answer")
    co.add_argument("--text")
    co.add_argument("--none", action="store_true")
    bu = job_arg(sub.add_parser("build"))
    bu.add_argument("--formats", help="default by kind: svg,pdf,png for a map or a sheet, html for a page, pdf for an atlas")
    bu.add_argument("--as", dest="as_kind", choices=list(BUILD_KINDS), help="5.20.0: what to build (default: the brief's --kind, else what the MapSpec is)")
    bu.add_argument("--by", help="an atlas: one map per field value, time, admin1, admin2, regions or h3 (atlas.py --by)")
    bu.add_argument("--atlas-layer", help="an atlas: the layer it divides by (atlas.py --layer)")
    bu.add_argument("--field", help="an atlas: the field it divides by (atlas.py --field)")
    bu.add_argument("--contact-sheet", action="store_true", help="5.23.4: an atlas: every map on one sheet with one shared legend")
    bu.add_argument("--strict", action="store_true")
    bu.add_argument("--px", help="5.11.0 (J12): the PNG at a multiple of the template's size, e.g. 2x")
    rc_ = job_arg(sub.add_parser("record", help="5.20.0: a video (or another output) made from the job's MapSpec by another tool, as a build of the job"))
    rc_.add_argument("files", nargs="+")
    rc_.add_argument("--tool", help="the tool that made it (atlas, views_anim, events_anim, flythrough, map_export)")
    job_arg(sub.add_parser("review"))
    job_arg(sub.add_parser("status"))
    job_arg(sub.add_parser("usage"))
    r = sub.add_parser("rules")
    r.add_argument("step")
    sub.add_parser("intents")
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
        if a.cmd == "intents":
            out(f"{d.get('intent'):<11} for: {d.get('outcome'):<9} {d.get('says')}" for d in policy.intents())
            return gc.EXIT_OK
        if a.cmd == "data":
            if a.op != "plan" and not a.name:
                raise JobError("data add|file|derive|step need a name")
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
        return {"brief": cmd_brief, "sources": cmd_sources, "choose": cmd_choose, "take": cmd_take, "need": cmd_need, "data": cmd_data, "compose": cmd_compose, "adopt": cmd_adopt, "set": cmd_set, "draft": cmd_draft,
                "cold": cmd_cold, "build": cmd_build, "grade": cmd_grade, "check": cmd_check, "review": cmd_review, "status": cmd_status, "usage": cmd_usage,
                "record": cmd_record}[a.cmd](a)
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
