"""fetch_result: the one typed answer of every door that brings data (specification 5.8, FF-1 and FF-2).

    {status, asked, served, why, coverage, licence, holder, vintage, cache_key, bytes, seconds}

    status     ok         what was asked for is here
               partial    a part of it is: a bounded read that goes on with the next call, a cut at a cap, a source with no data for all of the window
               fallback   another source than the one asked for was read; `served` names it and the map credits it
               failed     nothing is here; `why` says whose fault it was and what to do
    asked      {source, ...}: the library entry, layer or query, with the arguments that chose the part (variant, level, bbox)
    served     {source, title}: what the bytes come from
    coverage   the share of the asked window it holds, 0 to 1; null when no window was asked for or it cannot be told

A door's own answer keeps its fields; the typed one stands in it under `outcome`:

    @fetch_result.door                 on a function that fetches and answers with a dict
    typed(asked, answer, ...)          the same for a caller that has the parts
    of_item(chosen, item, rec, said)   the same for a file a job takes in (gmap.py data add)

What the build itself replaces while it draws is a decision of the display record (display/decisions.py).

The holder and the licence are read by the code that writes the map's credits (display/credits.record_claims), so what a door says is what the
map prints. Requests nothing.
"""
from __future__ import annotations

import functools
import inspect
import json
import time
from pathlib import Path

STATUS = ("ok", "partial", "fallback", "failed")
KEYS = ("status", "asked", "served", "why", "coverage", "licence", "holder", "vintage", "cache_key", "bytes", "seconds")
SOURCE_ARGS = ("entry_id", "adapter", "table", "layer", "coverage", "query", "tags", "short_name", "group", "variables", "variables_", "file_id", "url", "dataset")
PART_ARGS = ("profile", "protocol", "variant", "level", "region", "within", "bbox", "conditions", "cql_filter", "as_of", "year", "options", "extract", "technology")
FILE_KEYS = ("path", "file", "result", "raster", "out")


# ---------------------------------------------------------------------------------------------------------------- the parts of an answer
def asked_of(args: dict) -> dict:
    """What a door was asked for, from its arguments: `source`, then what chose the part."""
    entry = next((args[k] for k in ("entry", "e") if isinstance(args.get(k), dict)), {})
    src = str(entry.get("id") or next((_flat(args[k]) for k in SOURCE_ARGS if args.get(k)), ""))
    return {"source": src, **{k: args[k] for k in PART_ARGS if args.get(k) not in (None, "", False, 0) and str(args[k]) != src}}


def _flat(v) -> str:
    return ";".join(str(x) for x in v) if isinstance(v, (list, tuple)) else str(v)


def _file(answer: dict) -> Path | None:
    for k in FILE_KEYS:
        v = answer.get(k)
        v = v.get("path") if isinstance(v, dict) else v
        if isinstance(v, (str, Path)) and str(v) and Path(v).is_file():
            return Path(v)
    return None


def _record(answer: dict, f: Path | None) -> dict:
    """The record of a fetch: in the answer, named by it, or beside the file."""
    for v in (answer.get("record"), answer.get("capture")):
        if isinstance(v, dict):
            return v
        if isinstance(v, str) and v.endswith(".json") and Path(v).is_file():
            return _json(Path(v))
    beside = f.with_suffix(".json") if f else None
    return _json(beside) if beside is not None and beside.is_file() else {}


def _json(p: Path) -> dict:
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return d if isinstance(d, dict) else {}


def _library(eid) -> dict:
    if not str(eid or "").startswith(("ref.", "user.")):
        return {}
    import ref_library as rl
    return next((e for e in rl.all_entries("all") if e.get("id") == eid), {})


def _credit(prov: dict, entry: dict) -> tuple[str | None, str | None]:
    """(holder, licence) as the map's credits read them."""
    from display import credits as ledger
    claims = ledger.record_claims(prov, entry or None, kind="data") if prov or entry else []
    names = list(dict.fromkeys(c.name for c in claims if c.name))
    lic = next((c.licence for c in claims if c.licence), None) or prov.get("license") or (entry.get("license") or {}).get("name") or (entry.get("license") or {}).get("class")
    return "; ".join(names) or None, (lic.get("name") or lic.get("class") or lic.get("profile_default")) if isinstance(lic, dict) else lic


def _why_failed(answer: dict) -> str:
    fs = [f for f in answer.get("findings") or [] if isinstance(f, dict)]
    first = next((f for f in fs if f.get("severity") == "BLOCK"), fs[0] if fs else {})
    return str(first.get("message") or answer.get("error") or "nothing was fetched")


def _cut(answer: dict, rec: dict) -> str | None:
    """Why an answer is a part of what was asked for, or None."""
    for d in (answer, rec):
        if d.get("done") is False:
            return str(d.get("next") or "the read is bounded; the next call goes on")
        if d.get("partial") or d.get("truncated") or d.get("capped"):
            v = next(d[k] for k in ("partial", "truncated", "capped") if d.get(k))
            return v if isinstance(v, str) else "the answer was cut at its cap"
        if d.get("sample"):
            return "a sample: fewer features than the source holds for this window were asked for"
    return None


def _share(asked: dict, answer: dict, rec: dict, f: Path | None) -> float | None:
    if isinstance(answer.get("covers"), (int, float)):
        return round(float(answer["covers"]), 3)
    if isinstance(rec.get("missing_share"), (int, float)):
        return round(1.0 - float(rec["missing_share"]), 3)
    box = asked.get("bbox")
    try:
        frame = [float(v) for v in (box.split(",") if isinstance(box, str) else box or [])]
    except ValueError:
        return None
    if len(frame) != 4:
        return None
    if rec.get("window_wgs84") or answer.get("window_wgs84"):
        import at_hand
        return round(at_hand.share(rec.get("window_wgs84") or answer["window_wgs84"], frame), 3)
    served = _library(_served(asked, answer, rec))
    import capability
    c = capability.of(served) if served else None
    return round(capability.share(c, frame), 3) if c and c.declared else None


def _served(asked: dict, answer: dict, rec: dict) -> str:
    prov = rec.get("provenance") if isinstance(rec.get("provenance"), dict) else {}
    return str(answer.get("served") or rec.get("entry") or prov.get("library_ref") or rec.get("library_ref") or answer.get("id") or rec.get("id") or asked.get("source") or "")


# ---------------------------------------------------------------------------------------------------------------- the typed answer
def typed(asked: dict, answer: dict, *, seconds: float | None = None) -> dict:
    f = _file(answer)
    rec = _record(answer, f)
    if answer.get("ok") is False:
        return dict(zip(KEYS, ("failed", asked, None, _why_failed(answer), None, None, None, None, None, None, _round(seconds))))
    prov = rec.get("provenance") if isinstance(rec.get("provenance"), dict) else rec
    sid = _served(asked, answer, rec)
    entry = _library(sid)
    holder, licence = _credit(prov, entry)
    share, cut = _share(asked, answer, rec, f), _cut(answer, rec)
    swap = rec.get("fallback_from") or answer.get("fallback_from")
    status, why = ("fallback", str(rec.get("fallback_why") or answer.get("fallback_why") or f"{swap} could not serve this map")) if swap else \
        ("partial", cut) if cut else ("partial", f"it has data for {round(100 * share)}% of the window") if share is not None and round(100 * share) < 100 else ("ok", None)
    vintage = prov.get("vintage") or rec.get("vintage") or rec.get("osm_base") or (entry.get("vintage") or {}).get("current") or rec.get("retrieved_at")
    return dict(zip(KEYS, (status, {**asked, "source": str(swap)} if swap else asked, {"source": sid, "title": entry.get("title") or prov.get("source") or None}, why, share, licence, holder,
                           str(vintage) if vintage else None, rec.get("cache_key") or (f.stem if f else None), f.stat().st_size if f else rec.get("bytes"), _round(seconds))))


def of_item(chosen: str | None, item: dict, rec: dict | None, said: list[str]) -> dict:
    """The typed answer for a file a job takes in (`data add`, `data file`): `chosen` is the entry the job took for it, None for a file of the
    person's own. A file whose record names another entry stands in for the chosen one."""
    ref = item.get("ref")
    other = bool(chosen and ref and ref != chosen)
    record = {**(rec or {}), "provenance": item["provenance"], **({"entry": ref} if ref else {}), "cache_key": item["sha256"][:16]}
    return typed({"source": chosen or item["provenance"].get("source") or item["name"]},
                 {"path": item["path"], "record": record, **({"fallback_from": chosen, "fallback_why": said[0] if said else "its record names another source"} if other else {})})


def _round(seconds: float | None) -> float | None:
    return None if seconds is None else round(float(seconds), 2)


def is_fetch(answer: dict) -> bool:
    """A plan, a list or a cost card brings nothing and has no outcome; a failure of the door does."""
    return answer.get("ok") is False or _file(answer) is not None or bool(answer.get("fetched")) or answer.get("done") is False


def door(fn):
    """The door's answer with its typed outcome. A fault passes through with the outcome on it, for the one place that turns it into an answer."""
    sig = inspect.signature(fn)

    @functools.wraps(fn)
    def wrapper(*a, **k):
        asked, t = asked_of(_bound(sig, a, k)), time.monotonic()
        try:
            res = fn(*a, **k)
        except Exception as ex:
            ex.outcome = typed(asked, {"ok": False, "error": str(ex).split("\n")[0]}, seconds=time.monotonic() - t)
            raise
        if isinstance(res, dict) and "outcome" not in res and is_fetch(res):
            res = {**res, "outcome": typed(asked, res, seconds=time.monotonic() - t)}
        return res
    wrapper.typed_door = True                               # what a new door is checked for
    return wrapper


def _bound(sig: inspect.Signature, a: tuple, k: dict) -> dict:
    try:
        return dict(sig.bind_partial(*a, **k).arguments)
    except TypeError:                                       # the call itself is wrong: the function says how
        return dict(k)
