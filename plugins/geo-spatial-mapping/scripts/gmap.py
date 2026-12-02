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
    return (s[:n].rstrip("-")) or "map"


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
    return json.loads(p.read_text(encoding="utf-8"))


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


def rules_lines(step: str, limit: int = 40) -> list[str]:
    """A step's rules in at most `limit` lines: what it is for, the command, the rules, the pages to read."""
    st = (steps_doc().get("steps") or {}).get(step)
    if not st:
        return [f"no step '{step}' (the steps: {', '.join(steps_doc().get('order') or [])})"]
    L = [f"Step: {step}. {st.get('says')}", f"  {st.get('command')}"]
    L += [f"  - {r}" for r in st.get("rules") or []]
    if st.get("read"):
        L.append("  read when a rule names it: " + ", ".join(st["read"]) + '   (python3 "$GMAP_ROOT/scripts/modules.py" read <page>)')
    return L[:limit]


def next_lines(step: str) -> list[str]:
    return ["", "Next"] + rules_lines(step) + [f'  (gmap.py is: python3 "{HERE / "gmap.py"}")']


def out(lines) -> None:
    print("\n".join(str(x) for x in lines))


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
    return {"set": key, "value": value, "words": words}


ASK_ALIASES = {"basemap": "basemap.provider", "engine": "webmap.engine"}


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
    return v.strip('"').strip("'")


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
        r = region_mod.resolve(reg)
        return _library_term(*(list(r.admin1 or [])[:1] + list(r.countries or [])[:1]))
    except Exception:  # noqa: BLE001 - the sheet then lists every source of the theme
        return None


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


def cmd_brief(a) -> int:
    import themes
    if not a.message or len(a.message.split()) < 4:
        raise JobError('a brief needs --message "<one full sentence: what should the reader take from this map?>"')
    idoc = policy.intent_doc(a.intent)
    if not idoc:
        raise JobError(f"--intent is one of: {', '.join(d.get('intent') for d in policy.intents())} (gmap.py intents)")
    if not (a.region or a.bbox):
        raise JobError('a brief needs the place: --region "<name or admin codes>" or --bbox W,S,E,N')
    brief: dict = {"message": a.message.strip(), "intent": a.intent, "outcome": a.outcome or idoc.get("outcome"), "audience": a.audience, "template": a.template}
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
    tdoc = themes.load()
    needs, unknown = [], []
    for n in list(a.need or []) + [t for t in idoc.get("needs") or [] if not a.no_usual]:
        name = n if n in (tdoc.get("themes") or {}) else (themes.find(n, tdoc)[:1] or [(None, 0)])[0][0]
        if not name:
            unknown.append(n)                             # 5.1.0: no library theme: the need stands in the person's words, and the catalogs are asked for it
            if slug(n, 32) not in [x["theme"] for x in needs]:
                needs.append({"theme": slug(n, 32), "asked_as": n, "status": "open", "free": True})
        elif name not in [x["theme"] for x in needs]:
            needs.append({"theme": name, "asked_as": n, "status": "open"})
    jid = slug(a.id or brief.get("title") or brief["message"])
    if (job_dir(jid) / "job.json").is_file() and not a.replace:
        raise JobError(f"a job '{jid}' is already here: gmap.py status shows it; --replace starts it again, --id names another")
    w = where(a.computer)
    job = {"id": jid, "created": now(), "plugin_version": _version(), "step": "brief", "where": w, "brief": brief, "asks": asks, "needs": needs,
           "unknown_needs": unknown, "files": [{"path": f} for f in a.file or []], "data": [], "drafts": [], "builds": [], "enrich": [], "log": []}
    job["geography"] = geography_of(brief)
    if a.keys is not None:
        job["keys_ready"] = sorted({k.strip().lower() for k in a.keys.split(",") if k.strip()})
    log(job, "brief", "the brief was written")
    save(job)
    L = [f"Job {jid}: {idoc.get('says')}", f"  message: {brief['message']}", f"  for: {brief['outcome']} ({brief['audience']} audience) on {brief['template']}"]
    if idoc.get("sets"):
        L.append("  the intent sets: " + ", ".join(f"{k}={policy._show(v)}" for k, v in idoc["sets"].items()))
    if idoc.get("note"):
        L.append(f"  note: {idoc['note']}")
    L += [f"  asked: {x['set']}={policy._show(x['value'])}  (\"{x['words']}\")" for x in asks] or ["  asked: nothing that departs from a default"]
    L.append("  needs: " + (", ".join(x["theme"] for x in needs) or "none named (the person's own data, or name one with --need)"))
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
    try:
        import region as region_mod
        return list(region_mod.resolve(job["brief"]["region"]).bounds)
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
        s = themes.show(n["theme"], geo, aud, tdoc)
        if a.count and s.get("compare"):
            for c in s["candidates"]:
                c["count_in_window"] = count_in_window(c["id"], bbox)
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
            cnt = f"  count here: {c['count_in_window']:,}" if c.get("count_in_window") is not None else ""
            keyed = ""
            if c["key"]:
                ready = job.get("keys_ready")
                keyed = f", key {c['key']}" + ("" if ready is None else " (ready)" if str(c["key"]).lower() in ready else " (not registered: map-credentials add " + str(c["key"]) + ")")
            L.append(f"  {i}. {c['id']}  [{c['license']}, {c['delivery']}{keyed}]  from: {c['fetch_from']}{cnt}{flag}")
            L.append(f"     {c['title']}")
        if not s["candidates"]:
            L.append("  the library has no source for this here: geo-find-data looks in the catalogues; or ask the person for a file")
        if s.get("gap"):
            L.append(f"  not in the library yet: {s['gap']}")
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
    if job.get("files"):
        L += ["", "The person's files: " + ", ".join(f["path"] for f in job["files"]) + "  (gmap.py data file NAME --path F --source ... --license ...)"]
    log(job, "sources", "the source sheet was made", counted=bool(a.count))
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


def _need(job: dict, name: str) -> dict:
    for n in job["needs"]:
        if n["theme"] == name or n.get("asked_as") == name:
            return n
    raise JobError(f"no need '{name}' in this job (needs: {', '.join(n['theme'] for n in job['needs']) or 'none'})")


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
    import themes
    job = load(a.job)
    tdoc = themes.load()
    name = a.theme if a.theme in (tdoc.get("themes") or {}) else (themes.find(a.theme, tdoc)[:1] or [(None, 0)])[0][0]
    if not name and a.op == "add":                       # 5.1.0: a need in the person's words; the catalogs are asked for it
        if slug(a.theme, 32) not in [n["theme"] for n in job["needs"]]:
            job["needs"].append({"theme": slug(a.theme, 32), "asked_as": a.theme, "status": "open", "free": True})
        log(job, "sources", f"need added: {a.theme}")
        save(job)
        out([f"need added: {a.theme} (not a theme of the library). gmap.py sources asks the open data catalogs for it."])
        return gc.EXIT_OK
    if not name:
        raise JobError(f"no theme '{a.theme}' (python3 scripts/themes.py list)")
    e = next((x for x in job["enrich"] if x["theme"] == name), None)
    if a.op == "add":
        if not any(n["theme"] == name for n in job["needs"]):
            job["needs"].append({"theme": name, "asked_as": a.theme, "status": "open"})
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
            ("black-marble", "earthdata_nightlights"), ("fcc-bdc", "fcc_bdc_coverage"), ("acs5", "census_query"), ("router", "isochrone"))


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


def _license_text(e: dict) -> str:
    lic = e.get("license") or {}
    return str(lic.get("name") or lic.get("class") or "see the source")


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


def _kind_of_file(path: Path, layer: str | None = None) -> str | None:
    if path.suffix.lower() in (".tif", ".tiff", ".vrt"):
        return "raster"
    pk = _parquet_kind(path)
    if pk:
        return pk
    try:
        import pyogrio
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
        return f"not read as geodata ({type(ex).__name__})"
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
            linked = job["where"]["computer"] == "linked" or not job["where"]["cloud"]
            plan.append({"need": n["theme"], "how": "computer", "tool": tool, "blocked": not linked,
                         "says": (f"fetch on the person's computer with the data tool {tool} (work_folder = the connected folder), then: gmap.py data add {n['theme']} --file <the file it wrote>"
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
        if e is None:
            raise JobError(f"no source was taken for {n['theme']} (gmap.py choose): a fetched file is recorded against its library entry")
        item = {"name": slug(n["theme"], 32), "need": n["theme"], "door": "data tool" if a.tool or n.get("needs_computer") else "library fetch", "tool": a.tool, "ref": n["chosen"],
                "path": str(p.resolve()), "layer": a.layer, "sha256": sha256(p), "bytes": p.stat().st_size, "kind": _kind_of_file(p, a.layer) or _kind_of_entry(e),
                "provenance": {"source": f"{(e.get('source') or {}).get('publisher') or ''}: {e.get('title')}".strip(": "), "license": _license_text(e),
                               "retrieved_at": dt.date.today().isoformat()}, "at": now()}
    elif a.op == "file":
        p = Path(a.path).expanduser()
        if not p.is_file():
            raise JobError(f"{a.path} is not a file here")
        if not (a.source and a.license):
            raise JobError("the person's file needs --source and --license, as they gave them (ask; never invent them)", EXIT_PERSON)
        item = {"name": name, "door": "the person's file", "path": str(p.resolve()), "layer": a.layer, "sha256": sha256(p), "bytes": p.stat().st_size,
                "kind": _kind_of_file(p, a.layer), "provenance": {"source": a.source, "license": a.license, "retrieved_at": dt.date.today().isoformat()}, "at": now()}
    elif a.op == "derive":
        import geo_analyze
        params = {}
        for kv in a.param or []:
            if "=" not in kv:
                raise JobError(f"--param is key=value (got {kv})")
            k, v = kv.split("=", 1)
            params[k] = _value(v)
        try:
            rep = geo_analyze.analyze(a.do, a.src, a.out, other=a.other, layer=a.layer, other_layer=a.other_layer, params=params, overwrite=True, strict=not a.no_strict)
        except Exception as ex:  # noqa: BLE001 - the op's own message is the answer
            raise JobError(f"the op {a.do} did not run: {str(ex).splitlines()[0][:300]}", getattr(ex, "code", gc.EXIT_USAGE)) from None
        parents = [d for d in job["data"] if d.get("path") and Path(d["path"]).resolve() in (Path(a.src).resolve(), Path(a.other).resolve() if a.other else None)]
        lic = "; ".join(sorted({d["provenance"]["license"] for d in parents})) or "as its sources"
        src = "Derived (" + a.do + ") from " + (" and ".join(d["provenance"]["source"] for d in parents) or Path(a.src).name)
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
        parents = [d for d in job["data"] if d.get("path") and Path(d["path"]).resolve() in [p.resolve() for p in ins]]
        lic = "; ".join(sorted({d["provenance"]["license"] for d in parents})) or (a.license or "as its sources")
        src = a.source or ("Derived (" + name + ") from " + (" and ".join(d["provenance"]["source"] for d in parents) or ", ".join(p.name for p in ins) or "the session's own script"))
        items, said = [], []
        o_src, o_lic = list(a.out_source or []), list(a.out_license or [])
        common = {"door": "registered step", "script": sp.name, "script_sha256": sha256(sp), "libraries": libs,
                  "inputs": [{"path": str(q.resolve()), "sha256": before[str(q)]} for q in ins], "candidate_op": True}
        for k, p in enumerate(outs):
            kind = _kind_of_file(p)
            stems_ = [slug(q.stem, 24) for q in outs]       # 5.17.0: named after the file, not the output's index
            st_ = stems_[k] if stems_.count(stems_[k]) == 1 else f"{stems_[k]}-{k + 1}"
            nm = name if len(outs) == 1 else f"{name}-{st_}"
            prov = {"source": (o_src[k] if k < len(o_src) and o_src[k] else src), "license": (o_lic[k] if k < len(o_lic) and o_lic[k] else lic),
                    "retrieved_at": dt.date.today().isoformat()}
            item = {"name": nm, **common, "path": str(p.resolve()), "sha256": sha256(p), "bytes": p.stat().st_size, "kind": kind, "provenance": prov, "at": now(),
                    "layer_id": (st_ if len(outs) > 1 else slug(name, 24)).replace("-", "_")}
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
        log(job, "data", f"registered step {name}", libraries=libs, outputs=len(outs), sidecars=sum(1 for i in items if i.get("sidecar")))
        save(job)
        drawn = [i for i in items if not i.get("sidecar")]
        out([f"registered step '{name}': {sp.name} ({', '.join(libs) or 'no geodata library'}) wrote {len(drawn)} layer file(s) and "
             f"{len(items) - len(drawn)} sidecar(s); listed as a candidate op", *said,
             "  " + (tail.strip().splitlines()[-1][:200] if tail.strip() else "")] + next_lines("compose"))
        return gc.EXIT_OK
    else:
        raise JobError("data: plan | add | file | derive | step")
    items = split_layers(item)
    job["data"] = [d for d in job["data"] if d["name"] not in {i["name"] for i in items}] + items
    for it in items:
        log(job, "data", f"{it['door']}: {it['name']}")
    save(job)
    out([f"in hand: {it['name']} ({it['door']}), {it.get('kind') or 'kind not read'}"
         + (f", layer {it['layer']}, {it['features']:,} feature(s)" if it.get("features") is not None else f", {it.get('bytes', 0):,} bytes")
         for it in items] + next_lines("compose"))
    return gc.EXIT_OK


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
    layers = []
    roles = idoc.get("roles") or {}
    used = set()
    for n in job["needs"]:
        if n.get("status") != "chosen":
            continue
        d = next((x for x in job["data"] if x.get("need") == n["theme"]), None)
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
        own = drawn_by_map(n["chosen"]) if (d is None or d.get("ref") == n["chosen"]) else None
        if own and n.get("asked_as") and n.get("asked_as") == (job["brief"].get("needs_named") or [None])[0]:
            own = None                                      # 5.19.1 (run day 2, item 6): the subject the person named is a layer (the rivers of a rivers map)
        if own:                                             # 5.15.0 (R4): the ground, the context pack or the names draw this already
            serve_by_map(spec, n, own)
            if d:
                used.add(d["name"])
            continue
        if d is not None and _is_input_of_later(job, d):
            used.add(d["name"])                             # 5.11.0: the fetched file fed a step or an op; its result is drawn
            continue
        e = _entry(n["chosen"]) or {}
        kind = (d or {}).get("kind") or _kind_of_entry(e)
        lid = slug(n["theme"], 24).replace("-", "_")
        ly = {"id": lid, "source": _source_of(d, spec_dir) if d else {"type": "ref", "id": n["chosen"]}, "role": roles.get(kind) or ROLE_OF.get(kind) or "points"}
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
        kind = d.get("kind")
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
        layers.append(ly)
    spec["layers"] = layers
    return spec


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


def _is_input_of_later(job: dict, d: dict) -> bool:
    """Whether another data item of the job (a step or an op) read this one's file."""
    if not d.get("path"):
        return False
    rp = str(Path(d["path"]).resolve())
    for x in job["data"]:
        if x is d:
            continue
        for i in x.get("inputs") or []:
            ip = i.get("path") if isinstance(i, dict) else i
            if ip and (ip == d["path"] or str(Path(ip).resolve()) == rp):
                return True
    return False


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
    for part in path.split("."):
        props = node.get("properties") if isinstance(node, dict) else None
        if props and part in props:
            node = props[part]
            continue
        if isinstance(node, dict) and (node.get("additionalProperties") not in (None, False) or node.get("patternProperties")):
            return True
        if isinstance(node, dict) and any(k in node for k in ("anyOf", "oneOf")):
            return any(isinstance(o, dict) and ((o.get("properties") or {}).get(part) is not None or o.get("additionalProperties") not in (None, False))
                       for o in node.get("anyOf") or node.get("oneOf") or [])
        return False
    return True


def _source_of(d: dict, spec_dir: Path) -> dict:
    p = Path(d["path"])
    try:
        rel = os.path.relpath(p, spec_dir)
    except ValueError:
        rel = str(p)
    s = {"type": "file", "path": rel if not rel.startswith("..") else str(p)}
    if d.get("layer"):
        s["layer"] = d["layer"]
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
        raise JobError(f"answer each 'also available here' line first: {', '.join(waiting)} (gmap.py need add <theme> | gmap.py need decline <theme> --why ...)")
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
        except Exception:  # noqa: BLE001 - an unreadable old MapSpec is written over
            pass
    served = spec.pop("_served_by_map", [])
    if not spec["layers"]:
        raise JobError("the job has no data yet: gmap.py data plan says how each source comes in; gmap.py data file brings the person's own", EXIT_PERSON)
    write_spec(path, spec)
    job["spec"] = str(path.resolve())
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
    out(L + rules_lines("compose") + next_lines("draft"))
    return gc.EXIT_OK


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
    if not isinstance(spec, dict) or not spec.get("layers"):
        raise JobError(f"{path.name} has no layers: it is not a MapSpec")
    job["spec"] = str(path.resolve())
    job.setdefault("adopted", []).append({"at": now(), "spec": job["spec"]})
    log(job, "compose", f"a MapSpec written by hand was adopted: {path.name}", layers=len(spec["layers"]))
    save(job)
    dev = policy.deviations(policy._norm_keys(spec))
    L = [f"MapSpec adopted: {path}  ({len(spec['layers'])} layer(s): " + ", ".join(f"{ly.get('id')} as {ly.get('role')}" for ly in spec["layers"] if isinstance(ly, dict)) + ")",
         f"  {dev['line']}"] + lint_lines(path)
    out(L + rules_lines("compose") + next_lines("draft"))
    return gc.EXIT_OK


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
        if "=" not in kv:
            raise JobError(f"set takes KEY=VALUE (got {kv})")
        key, raw = kv.split("=", 1)
        key, val = key.strip(), _value(raw.strip())
        d = None if a.layer else by_key.get(key)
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
        if not a.layer and key.startswith("elements.") and key.count(".") >= 2:
            spec["elements"].setdefault(key.split(".")[1], {}).setdefault("on", True)
    write_spec(path, spec)
    log(job, "compose", "the MapSpec was changed", keys=[kv.split("=", 1)[0] for kv in a.pairs], asked=bool(a.asked))
    save(job)
    out(L + [f"  {policy.deviations(spec)['line']}"])
    return gc.EXIT_OK


# ---------------------------------------------------------------------------------------------------------------- draft, cold read, build
def prepare_data(job: dict, ground: bool = True) -> tuple[list[str], bool]:
    """5.0.1: the fetches a map needs before its plan can be made, done by the road itself: every library layer the MapSpec uses that is
    fetched on demand, and the detailed ground for its window (once a MapSpec; nothing is fetched twice). 5.0.0 said the build would fetch
    them and the build stopped instead. -> (lines to print, ok). A library layer that cannot be fetched stops the step; the ground never does."""
    if os.environ.get("GMAP_OFFLINE") == "1":
        return [], True
    spec = Path(job["spec"])
    sha = sha256(spec)
    if (job.get("prepared") or {}).get("sha") == sha:
        return [], True
    import copy
    doc = copy.deepcopy(policy._norm_keys(gc.load_mapspec(spec)))
    try:
        policy.apply_intent(doc)
    except Exception:  # noqa: BLE001
        pass
    bare = str(policy.lookup(doc, "basemap.bundled") or "") == "none" or str(policy.lookup(doc, "basemap.provider") or "") == "none"
    cmd = [sys.executable, str(HERE / "ground_detail.py"), "prepare", "--spec", str(spec)] + (["--layers-only"] if (bare or not ground) else [])
    rc = subprocess.run(cmd, capture_output=True, text=True, cwd=str(spec.parent))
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
    elif rc.returncode != 0 and not bad:
        tail = (rc.stderr or "").strip().splitlines()[-1:] or ["no reason given"]
        if "library layer" in tail[0] or rc.returncode == gc.EXIT_REFUSED and "fetched on demand" in tail[0]:
            bad = [{"error": tail[0]}]
            L.append(tail[0][:300])
        else:
            L.append(f"The detailed ground was not prepared ({tail[0][:200]}); the bundled ground is drawn")
    ok = not bad
    if ok:
        job["prepared"] = {"sha": sha, "at": now(), "layers": [x.get("entry") for x in got], "ground": res.get("provider")}
    else:
        L.append("STOP: a library layer of this map could not be fetched from here. Say which one and why; choose another source only on the person's word.")
    return L, ok


def _run_build(job: dict, extra: list[str]) -> tuple[int, dict | None, str]:
    """The plugin's own build as a person would run it (token, lint, build), with the standing rules enforced. -> (exit, result, digest)."""
    spec = Path(job["spec"])
    out_dir = spec.parent / "out"
    env = {**os.environ, "GMAP_POLICY": "enforce", "GMAP_JOB": job["id"], "GMAP_DRAFT_SVG": str(job_dir(job["id"]) / "draft.svg")}
    tok = subprocess.run([sys.executable, str(HERE / "env_probe.py"), "--begin-build", "--spec", str(spec), "--value"], capture_output=True, text=True, env=env, cwd=str(spec.parent))
    if tok.stdout.strip():
        env["GMAP_BUILD_TOKEN"] = tok.stdout.strip().splitlines()[-1]
    rc = subprocess.run([sys.executable, str(HERE / "build_map.py"), "--spec", str(spec), "--out", str(out_dir), "--digest", *extra], capture_output=True, text=True, env=env,
                        cwd=str(spec.parent))
    digest = rc.stdout.strip()
    m = re.search(r"^result file: (.+)$", digest, re.M)
    res = None
    if m:
        try:
            res = json.loads(Path(m.group(1) if Path(m.group(1)).is_absolute() else spec.parent / m.group(1)).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            res = None
    if res is None and rc.returncode != gc.EXIT_OK:
        # 5.5.0: a build that stopped before its result file always says why. On a lint stop the MapSpec's findings are printed,
        # BLOCK first (a draft used to exit 3 and print nothing), then the tail of what the build itself said.
        extra_lines = lint_lines(spec) if rc.returncode == gc.EXIT_LINT else []
        tail = (rc.stderr or "").strip()[-1500:]
        digest = "\n".join(x for x in [digest, *extra_lines, tail] if x).strip() or f"the build stopped (exit {rc.returncode}) and said nothing"
    return rc.returncode, res, digest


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


def readings(picture: Path, svg: Path | None, off: set) -> list[str]:
    """The draft's measurements as plain lines (the twelve the plugin already makes from a picture and its SVG). They are measurements,
    never grades: no score is given and none is read."""
    import map_evaluate as me
    m, _fs = me.measure(picture, svg if svg and svg.is_file() else None)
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


def cmd_draft(a) -> int:
    job = load(a.job)
    if not job.get("spec"):
        raise JobError("there is no MapSpec yet: gmap.py compose writes it")
    pl, ok = prepare_data(job, ground=not a.no_ground)
    if not ok:
        save(job)
        out(pl)
        return gc.EXIT_SERVICE
    code, res, digest = _run_build(job, ["--draft"])
    L = pl + [digest]
    rec = {"at": now(), "exit": code, "blocked": bool((res or {}).get("blocked"))}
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
            rl = readings(pic, job_dir(job["id"]) / "draft.svg", off)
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
    pl, ok = prepare_data(job)
    if not ok:
        save(job)
        out(pl)
        return gc.EXIT_SERVICE
    code, res, digest = _run_build(job, ["--formats", a.formats] + (["--strict"] if a.strict else []) + (["--px", a.px] if getattr(a, "px", None) else []))
    L = pl + [digest]
    if cold_is_stale(job):           # 5.5.0: said, not refused; the evaluation stays observe only
        L += ["", "WARN the cold read is stale: it read an earlier draft. gmap.py draft --cold makes a packet for the latest picture."]
    rec = {"at": now(), "exit": code, "formats": a.formats}
    if res is not None:
        dev = res.get("deviations") or {}
        rec.update(files=res.get("files") or [], blocked=bool(res.get("blocked")), deviations=dev.get("counts"), reverted=[r["key"] for r in dev.get("reverted") or []],
                   stem=res.get("stem"), not_applicable=(res.get("not_applicable") or {}).get("count", 0))
        note_usage(job)
    job["builds"].append(rec)
    log(job, "build", "the map was built", blocked=rec.get("blocked"))
    save(job)
    if res is not None and not res.get("blocked"):
        L += [""] + road_lines(road_of(job))
    out(L + next_lines("review"))
    return code


# ---------------------------------------------------------------------------------------------------------------- the road, usage
def road_of(job: dict) -> dict:
    """How this map was made, from the job's own record (the road rubric's measures for one map)."""
    data = job.get("data") or []
    refs = [n for n in job["needs"] if n.get("status") == "chosen" and not any(d.get("need") == n["theme"] for d in data)]
    doors = [d["door"] for d in data] + ["library layer"] * len(refs)
    steps = [d for d in data if d["door"] == "registered step"]
    last = (job.get("builds") or [{}])[-1]
    dev = last.get("deviations") or {}
    seen = sum(len(n.get("candidates") or []) for n in job["needs"])
    used = sorted({n["chosen"] for n in job["needs"] if n.get("chosen")})
    enrich = job.get("enrich") or []
    return {"job": job["id"], "layers": len(doors), "through_the_door": len(doors), "by_door": {k: doors.count(k) for k in sorted(set(doors))},
            "registered_steps": [{"name": d["name"], "libraries": d.get("libraries") or []} for d in steps],
            "sources_seen": seen, "sources_taken": used, "needs": len(job["needs"]), "enrichment": {"offered": len(enrich), "accepted": sum(1 for e in enrich if e.get("answer") == "accepted"),
                                                                                             "declined": sum(1 for e in enrich if e.get("answer") == "declined")},
            "deviations": dev or None, "put_back": last.get("reverted") or [], "cold_read": (job.get("cold_read") or {}).get("made"),
            "drafts": len(job.get("drafts") or []), "builds": len(job.get("builds") or [])}


def road_lines(r: dict) -> list[str]:
    d = r.get("deviations") or {}
    L = [f"Road (job {r['job']})",
         f"  layers through the plugin's door: {r['through_the_door']} of {r['layers']}  (" + ", ".join(f"{k}: {v}" for k, v in r["by_door"].items()) + ")",
         f"  sources seen {r['sources_seen']}, taken {len(r['sources_taken'])} for {r['needs']} need(s); also offered {r['enrichment']['offered']} "
         f"(accepted {r['enrichment']['accepted']}, declined {r['enrichment']['declined']})",
         "  deviations from the defaults: " + (f"asked {d.get('asked', 0)}, intent {d.get('intent', 0)}, unexplained {d.get('unexplained', 0)}" if d else "not known yet")
         + (f"; put back: {', '.join(r['put_back'])}" if r["put_back"] else ""),
         f"  registered steps (candidate ops): {len(r['registered_steps'])}" + (": " + ", ".join(s["name"] for s in r["registered_steps"]) if r["registered_steps"] else ""),
         "  cold read: " + {True: "made", False: "not made (no fresh agent here)", None: "not made yet"}[r["cold_read"]]]
    return L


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
    jobs[job["id"]] = {"at": now(), "taken": sorted({n["chosen"] for n in job["needs"] if n.get("chosen")}),
                       "seen": sorted({c["id"] for n in job["needs"] for c in n.get("candidates") or []})}
    p.write_text(json.dumps(doc, indent=1), encoding="utf-8")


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
    out(L)
    return gc.EXIT_OK


def cmd_review(a) -> int:
    job = load(a.job)
    r = road_of(job)
    job["road"] = r
    log(job, "review", "the road was measured")
    save(job)
    L = road_lines(r)
    if not job.get("builds"):
        L.append("  no finished build yet: gmap.py build")
    out(L + ["", "The picture is graded by the map trace, by agents that did not make it: /map-trace", "  (a grade never changes the map in hand)"])
    return gc.EXIT_OK


def cmd_status(a) -> int:
    job = load(a.job)
    order = steps_doc().get("order") or []
    at = job.get("step", "brief")
    nxt = order[min(order.index(at) + 1, len(order) - 1)] if at in order else "sources"
    L = [f"Job {job['id']} is at: {at}", f"  message: {job['brief']['message']}", f"  intent {job['brief']['intent']}, for {job['brief']['outcome']}",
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
    s = job_arg(sub.add_parser("sources"))
    s.add_argument("--count", action="store_true")
    s.add_argument("--search", action="store_true", help="5.1.0: also ask the open data catalogs for each need (your own portals, the state's, the country's, the world's)")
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
    n.add_argument("theme")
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
    ad = job_arg(sub.add_parser("adopt", help="register a MapSpec written by hand with the job (instead of compose)"))
    ad.add_argument("spec")
    cm = job_arg(sub.add_parser("compose"))
    cm.add_argument("--out")
    cm.add_argument("--replace", action="store_true")
    st = job_arg(sub.add_parser("set"))
    st.add_argument("pairs", nargs="+")
    st.add_argument("--layer")
    st.add_argument("--asked")
    dr = job_arg(sub.add_parser("draft"))
    dr.add_argument("--no-cold", action="store_true")
    dr.add_argument("--no-ground", action="store_true", help="5.0.1: fetch the map's library layers and leave the detailed ground for later")
    dr.add_argument("--cold", action="store_true", help="ask for a cold read again (the frame or the emphasis changed)")
    co = job_arg(sub.add_parser("cold"))
    co.add_argument("--answer")
    co.add_argument("--text")
    co.add_argument("--none", action="store_true")
    bu = job_arg(sub.add_parser("build"))
    bu.add_argument("--formats", default="svg,pdf,png")
    bu.add_argument("--strict", action="store_true")
    bu.add_argument("--px", help="5.11.0 (J12): the PNG at a multiple of the template's size, e.g. 2x")
    job_arg(sub.add_parser("review"))
    job_arg(sub.add_parser("status"))
    job_arg(sub.add_parser("usage"))
    r = sub.add_parser("rules")
    r.add_argument("step")
    sub.add_parser("intents")
    return ap


def main(argv=None) -> int:
    gc.utf8_console() if hasattr(gc, "utf8_console") else None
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
                "cold": cmd_cold, "build": cmd_build, "review": cmd_review, "status": cmd_status, "usage": cmd_usage}[a.cmd](a)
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
