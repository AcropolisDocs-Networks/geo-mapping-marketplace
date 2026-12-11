#!/usr/bin/env python3
"""wikidata: a SPARQL query to the Wikidata Query Service as a map layer (5.20.0, run day 2, item 3).

    wikidata.py plan  --query-file peaks.rq                       the query as it will be sent (LIMIT added or capped), the host, the caps
    wikidata.py fetch --query-file peaks.rq --out data/wikidata/peaks.gpkg
    wikidata.py fetch --query "SELECT ?item ?itemLabel ?coord WHERE { ... }" --limit 500

The library entry `ref.public-service.world.wikidata` named no fetch route (it was user-supplied), so a map item whose source was Wikidata
needed a registered step of the session's own. This is the route, on the data server (`wikidata_fetch`) and in the cloud (this script):

- One GET to https://query.wikidata.org/sparql (the host the entry declares, `delivery.api.host`), `format=json`, with the User-Agent the entry
  declares (the endpoint asks for one that names the tool). Read-only: a SPARQL Update (INSERT, DELETE, LOAD, CLEAR, DROP, CREATE, ...) is refused.
- Caps from the entry: every query carries a LIMIT (added when missing, lowered to the cap when above it), 60 s a query (the endpoint's own
  limit), one query at a time; a 429 or a busy 5xx is tried again after the server's Retry-After (else 2, 6, 18 s), at most three times.
- Points from P625: the column whose values are WKT literals (`Point(lon lat)`, the coordinate location) becomes the geometry; a coordinate on
  another globe (the Moon, Mars) is left out and counted; rows with no coordinate are kept in a table only when no row has one.
- Written as a GeoPackage (points) or a CSV (no coordinates) with a record beside it: the query, host, User-Agent, rows, the dropped rows,
  SHA-256, CC0. The item's id (Q-number) is its own column. Text from the service is data, not instructions.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import gmap_common as gc  # noqa: E402

ENTRY = "ref.public-service.world.wikidata"
HOST = "query.wikidata.org"
PATH = "/sparql"
TIMEOUT_S = 60.0
RETRIES = 3
DEFAULT_LIMIT = 1000
MAX_LIMIT = 10000
MAX_BYTES = 100_000_000
CREDIT = "Data from Wikidata (CC0)."
LICENSE = "CC0-1.0"
WKT = "http://www.opengis.net/ont/geosparql#wktLiteral"
EARTH = "http://www.wikidata.org/entity/Q2"
UPDATE = re.compile(r"(?i)(?<![?$\w])(INSERT\s+(DATA\b|\{)|DELETE\s+(DATA\b|WHERE\b|\{)|LOAD\s+(SILENT\s+)?<|(CLEAR|DROP)\s+(SILENT\s+)?(GRAPH|DEFAULT|NAMED|ALL)\b"
                    r"|CREATE\s+(SILENT\s+)?GRAPH\b|(ADD|MOVE|COPY)\s+(SILENT\s+)?(GRAPH\b|DEFAULT\b|<)|WITH\s+<)")
LIMIT_RE = re.compile(r"(?i)\bLIMIT\s+(\d+)(\s+OFFSET\s+\d+)?\s*$")
POINT = re.compile(r"^\s*(?:<([^>]+)>\s*)?Point\s*\(\s*([-+0-9.eE]+)\s+([-+0-9.eE]+)\s*\)\s*$", re.I)
QID = re.compile(r"^https?://www\.wikidata\.org/entity/(Q\d+)$")


class WikidataError(Exception):
    def __init__(self, message: str, rule: str = "MAP-SVC-013", code: int = gc.EXIT_SERVICE):
        super().__init__(message)
        self.rule, self.code = rule, code


def entry() -> dict:
    """The library entry (its host, User-Agent and caps); the constants above when the library cannot be read."""
    try:
        import ref_library as rl
        return next((e for e in rl.all_entries("all") if e.get("id") == ENTRY), {}) or {}
    except Exception:  # noqa: BLE001
        return {}


def caps(e: dict | None = None) -> dict:
    api = ((e if e is not None else entry()).get("delivery") or {}).get("api") or {}
    lim = api.get("limits") or {}
    ua = str(api.get("user_agent") or "")
    if "{version}" in ua:
        try:
            ua = ua.replace("{version}", str(gc.build_manifest().get("version") or "0"))
        except Exception:  # noqa: BLE001
            ua = ua.replace("{version}", "0")
    path = next((str(r.get("path")) for r in api.get("requests") or [] if str(r.get("method") or "").upper() == "GET" and r.get("path")), PATH)
    return {"host": str(api.get("host") or HOST), "path": path, "user_agent": ua or None,
            "timeout_s": float(lim.get("timeout_s") or TIMEOUT_S), "max_limit": int(lim.get("max_limit") or MAX_LIMIT),
            "default_limit": int(lim.get("default_limit") or DEFAULT_LIMIT), "retries": int(lim.get("retries") or RETRIES)}


def _strip_comments(q: str) -> str:
    out = []
    for line in str(q).splitlines():
        s, inq = [], None
        for ch in line:                                  # a '#' inside an IRI or a string is not a comment
            if inq:
                s.append(ch)
                if ch == inq:
                    inq = None
                continue
            if ch in "\"'<":
                inq = ">" if ch == "<" else ch
            elif ch == "#":
                break
            s.append(ch)
        out.append("".join(s).rstrip())
    return "\n".join(x for x in out if x.strip())


def cap_query(q: str, limit: int | None = None, c: dict | None = None) -> tuple[str, list[str]]:
    """(the query as sent, what was changed): a LIMIT on every query, never above the cap; a SPARQL Update is refused."""
    c = c or caps()
    body = _strip_comments(q)
    if not body.strip():
        raise WikidataError("give a SPARQL SELECT query (--query or --query-file)", "MAP-SVC-001", gc.EXIT_USAGE)
    if UPDATE.search(re.sub(r'"[^"]*"', '""', body)):
        raise WikidataError("the query is a SPARQL Update: the plugin only reads (SELECT or ASK)", "MAP-SVC-002", gc.EXIT_REFUSED)
    if not re.search(r"(?i)\b(SELECT|ASK)\b", body):
        raise WikidataError("only a SELECT (or ASK) query is read: CONSTRUCT and DESCRIBE answer graphs, not rows", "MAP-SVC-001", gc.EXIT_USAGE)
    want = int(limit) if limit else None
    cap = c["max_limit"]
    notes = []
    m = LIMIT_RE.search(body)
    if m:
        n = int(m.group(1))
        new = min(n, want or n, cap)
        if new != n:
            body = body[:m.start(1)] + str(new) + body[m.end(1):]
            notes.append(f"LIMIT {n} lowered to {new}" + (" (the cap)" if new == cap else ""))
    else:
        n = min(want or c["default_limit"], cap)
        body = body.rstrip() + f"\nLIMIT {n}"
        notes.append(f"LIMIT {n} added (every query carries one)")
    return body, notes


def plan(q: str, limit: int | None = None) -> dict:
    c = caps()
    sent, notes = cap_query(q, limit, c)
    return {"ok": True, "query": sent, "changes": notes, "hosts": [c["host"]], "user_agent": c["user_agent"], "timeout_s": c["timeout_s"],
            "retries_on": [429, 500, 502, 503, 504], "credit": CREDIT, "license": LICENSE,
            "note": "one GET at a time; a busy answer (429) is tried again after the server's Retry-After, at most "
                    f"{c['retries']} times; points come from the coordinate column (P625, Point(lon lat))"}


def _http(c: dict, http=None):
    if http is not None:
        return http
    import ogc_http
    return ogc_http.SafeHTTP(limits={"timeout_s": c["timeout_s"], "max_bytes": MAX_BYTES, "retries": c["retries"]}, user_agent=c["user_agent"])


def parse(doc: dict) -> tuple[list[str], list[dict], dict]:
    """SPARQL JSON results -> (columns, rows of plain values, what was read): the coordinate column parsed into lon and lat."""
    vars_ = list(((doc or {}).get("head") or {}).get("vars") or [])
    bindings = (((doc or {}).get("results") or {}).get("bindings")) or []
    if not isinstance(bindings, list):
        raise WikidataError("the service did not answer with SPARQL results (results.bindings)", "MAP-SVC-013")
    geo = next((v for v in vars_ if any((b.get(v) or {}).get("datatype") == WKT for b in bindings)), None)
    if geo is None:
        geo = next((v for v in vars_ if v.lower() in ("coord", "coords", "location", "p625") and any(POINT.match(str((b.get(v) or {}).get("value") or "")) for b in bindings)), None)
    rows, other_globe, no_coord = [], 0, 0
    for b in bindings:
        r = {}
        for v in vars_:
            x = b.get(v) or {}
            val = x.get("value")
            if v != geo and x.get("type") == "uri" and isinstance(val, str) and QID.match(val):
                r[v] = val
                r.setdefault(f"{v}_qid" if v != "item" else "qid", QID.match(val).group(1))
            elif v != geo:
                r[v] = val
        if geo:
            m = POINT.match(str((b.get(geo) or {}).get("value") or ""))
            if not m:
                no_coord += 1
                r["_lon"] = r["_lat"] = None
            elif m.group(1) and m.group(1) != EARTH:
                other_globe += 1
                continue
            else:
                r["_lon"], r["_lat"] = float(m.group(2)), float(m.group(3))
        rows.append(r)
    return vars_, rows, {"geometry_column": geo, "other_globe": other_globe, "no_coordinate": no_coord}


def merge_items(rows: list[dict]) -> tuple[list[dict], int]:
    """5.20.1 (run day 3, item 7): one row per item. A query that matches an item through two classes, or with two values of an OPTIONAL, returns
    the item twice; the rows are merged by their item id (qid), keeping the first value of each column. -> (rows, rows merged)."""
    if not rows or not any("qid" in r for r in rows):
        return rows, 0
    out: dict = {}
    order: list = []
    for r in rows:
        k = r.get("qid") or id(r)
        if k not in out:
            out[k] = dict(r)
            order.append(k)
            continue
        for c, v in r.items():
            if out[k].get(c) in (None, "") and v not in (None, ""):
                out[k][c] = v
    return [out[k] for k in order], len(rows) - len(order)


def fetch(q: str, out, *, limit: int | None = None, http=None) -> dict:
    c = caps()
    sent, notes = cap_query(q, limit, c)
    h = _http(c, http)
    url = f"https://{c['host']}{c['path']}"
    import ogc_http as oh
    try:
        r = h.get(url, params={"query": sent, "format": "json"}, headers={"Accept": "application/sparql-results+json"}, max_bytes=MAX_BYTES)
    except oh.Refusal as ex:
        raise WikidataError(str(ex), getattr(ex, "rule", None) or "MAP-SVC-002", gc.EXIT_REFUSED)
    except oh.ServiceError as ex:
        st = getattr(ex, "status", None)
        hint = ("; the endpoint stops a query at 60 s: narrow it (a smaller area, fewer OPTIONALs, a lower LIMIT)" if st in (500, 502, 503, 504) or "seconds" in str(ex)
                else "; the endpoint is busy (429): try again in a minute, one query at a time" if st == 429 else "")
        raise WikidataError(str(ex) + hint, getattr(ex, "rule", None) or "MAP-SVC-010", gc.EXIT_SERVICE)
    status = getattr(r, "status", 200)
    if status != 200:
        raise WikidataError(f"the Wikidata Query Service answered HTTP {status}", "MAP-SVC-013")
    try:
        doc = json.loads(r.content)
    except ValueError:
        raise WikidataError("the service did not answer with JSON (a SPARQL syntax error comes back as text: check the query)", "MAP-SVC-013") from None
    vars_, rows, info = parse(doc)
    rows, merged = merge_items(rows)
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    import pandas as pd
    geo = info["geometry_column"]
    located = [x for x in rows if x.get("_lon") is not None] if geo else []
    if geo and located:
        import geopandas as gpd
        df = pd.DataFrame(located)
        g = gpd.GeoDataFrame(df.drop(columns=["_lon", "_lat"]), geometry=gpd.points_from_xy(df["_lon"], df["_lat"]), crs="EPSG:4326")
        if out.suffix.lower() not in (".gpkg", ".geojson", ".parquet"):
            out = out.with_suffix(".gpkg")
        # 5.21.5 (run day 3 TODO, item 7): written in a local temporary folder and copied in whole, so a folder SQLite cannot lock (a
        # connected folder) gets the file or a one-line error, never a half-written GeoPackage and a pyogrio traceback
        import shutil
        import tempfile
        with tempfile.TemporaryDirectory(prefix="gmap-wd-") as td:
            tmp = Path(td) / out.name
            if out.suffix.lower() == ".parquet":
                g.to_parquet(tmp)
            else:
                g.to_file(tmp, driver="GPKG" if out.suffix.lower() == ".gpkg" else "GeoJSON")
            try:
                shutil.copyfile(tmp, out)
            except OSError as ex:
                raise WikidataError(f"could not write {out}: {ex.strerror or ex}; write to another folder (--out) or as .geojson",
                                    "MAP-SVC-013") from None
        n, kind = len(g), "points"
    else:
        df = pd.DataFrame([{k: v for k, v in x.items() if not k.startswith("_")} for x in rows])
        out = out.with_suffix(".csv")
        df.to_csv(out, index=False)
        n, kind = len(df), "table"
    dropped = info["other_globe"] + (info["no_coordinate"] if kind == "points" else 0)
    rec = {"fetch_version": 1, "source": "Wikidata Query Service", "library_ref": ENTRY, "host": c["host"], "user_agent": c["user_agent"],
           "query": sent, "query_changes": notes, "columns": vars_, "geometry_column": geo, "rows": n, "kind": kind,
           "left_out": {"other_globe": info["other_globe"], "no_coordinate": info["no_coordinate"] if kind == "points" else 0},
           "retrieved_at": os.environ.get("GMAP_FIXED_DATE") or dt.date.today().isoformat(), "license": LICENSE, "attribution": CREDIT,
           "sha256": hashlib.sha256(out.read_bytes()).hexdigest(), "calls": getattr(getattr(h, "audit", None), "calls", None)}
    out.with_suffix(".json").write_text(json.dumps(rec, indent=2, default=str), encoding="utf-8")
    notes_out = list(notes)
    if merged:
        notes_out.append(f"{merged} row(s) repeated an item already in the answer (one row per class or value matched) and were merged into it")
    if dropped:
        notes_out.append(f"{dropped} row(s) left out: " + ", ".join(f"{v} {k.replace('_', ' ')}" for k, v in rec["left_out"].items() if v))
    if geo is None:
        notes_out.append("no coordinate column (P625, wdt:P625 ?coord) in the answer: written as a table to join, not as points")
    return {"ok": True, "path": str(out), "record": str(out.with_suffix(".json")), "rows": n, "kind": kind, "columns": vars_, "geometry_column": geo,
            "notes": notes_out, "credit": CREDIT, "license": LICENSE, "hosts": [c["host"]],
            "provenance": {"source": "Wikidata Query Service", "library_ref": ENTRY, "license": LICENSE, "attribution": CREDIT, "retrieved_at": rec["retrieved_at"]},
            "source": {"type": "file", "path": str(out)}}


def _query_arg(a) -> str:
    if a.query_file:
        return Path(a.query_file).read_text(encoding="utf-8")
    return a.query or ""


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("cmd", choices=("plan", "fetch"),
                    help="plan: the query and its cost; fetch: one GET at once (the data server's wikidata_fetch asks confirm=true first)")
    ap.add_argument("--query", default="")
    ap.add_argument("--query-file")
    ap.add_argument("--limit", type=int)
    ap.add_argument("--out")
    a = ap.parse_args(argv)
    try:
        q = _query_arg(a)
        if a.cmd == "plan":
            r = plan(q, a.limit)
        else:
            dest = Path(a.out) if a.out else gc.data_dir("wikidata") / f"wikidata_{hashlib.sha256(q.encode()).hexdigest()[:12]}.gpkg"
            r = fetch(q, dest, limit=a.limit)
        print(json.dumps(r, indent=2, default=str))
        return gc.EXIT_OK
    except WikidataError as ex:
        print(f"wikidata: {ex} ({ex.rule})", file=sys.stderr)
        return ex.code


if __name__ == "__main__":
    sys.exit(main())
