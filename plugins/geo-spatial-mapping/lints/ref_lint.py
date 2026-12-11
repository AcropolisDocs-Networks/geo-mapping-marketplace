"""Reference lint, MAP-REF-* (spec 12.7d): checks a map's use of the reference library. Not the library's own lint (library_lint.py).

    lint_plan(plan, entries, tags, types, today)   001-004, 006-009 from the plan (layers, map type, audience)

Rule summary (BLOCK unless noted):
  001 every library id the MapSpec names resolves        002 status is not blocked, retired or draft (deprecated: WARN, names its replacement)
  003 stale entry or vintage (WARN)                      004 the license class permits the stated audience and use
  005 retired in 5.24.0 (see below)                      006 the map type fits the layers (needs a normalized rate, and so on)
  007 the task is in avoid_for (WARN)                    008 provenance records library_ref and library_rev
  009 a local entry that supersedes a shipped one is named (WARN)
  010 an entry's delivery.tool names a tool the plugin has a route for (5.24.0)
"""
from __future__ import annotations

import datetime as dt
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "scripts"))
import library_lint as ll  # noqa: E402

AUDIENCES = ("any", "internal", "external", "regulatory")
DEFAULT_AUDIENCE = "external"      # the safe assumption when a MapSpec does not say who sees the map


def finding(fid: str, sev: str, message: str, detail=None) -> dict:
    return {"id": fid, "severity": sev, "message": message, "detail": detail}


def map_type_entry(spec: dict, entries: list[dict]) -> tuple[dict | None, str | None]:
    """The map-type entry the MapSpec names (`choropleth` or `ref.map-type.choropleth`), or (None, name)."""
    name = spec.get("map_type")
    if not name:
        return None, None
    full = name if name.startswith("ref.") else f"ref.map-type.{name}"
    for e in entries:
        if e.get("id") == full:
            return e, name
    return None, name


def lint_plan(plan, entries: list[dict], tags: dict, types: dict, today: dt.date | None = None) -> list[dict]:
    import ref_select as rs
    today = today or dt.date.today()
    spec = plan.spec
    audience = spec.get("audience") or DEFAULT_AUDIENCE
    out: list[dict] = []
    ids = {e.get("id"): e for e in entries if e.get("_scope") == "shipped"}
    shipped_ids = set(ids)

    # map type
    mt, name = map_type_entry(spec, entries)
    if name and mt is None:
        out.append(finding("MAP-REF-001", "BLOCK", f"map_type '{name}' is not a map-type entry in the library; choose one with ref-library select", name))
    elif mt is not None:
        out += _status(mt, f"map type '{name}'")
        out += _stale(mt, today)
        roles = {l.role for l in plan.layers}
        uf = set((mt.get("tags") or {}).get("use_for") or [])
        if uf and not _role_fits(name, plan):
            out.append(finding("MAP-REF-006", "BLOCK", f"map_type '{name}' does not fit the layers ({', '.join(sorted(roles))}); {mt.get('title')} needs "
                               f"{(mt.get('requires') or {}).get('data_shape', 'different data')}", {"roles": sorted(roles)}))
        for term in rs._list(spec.get("task")):
            if term in ((mt.get("tags") or {}).get("avoid_for") or []):
                out.append(finding("MAP-REF-007", "WARN", f"map type '{name}' lists '{term}' in avoid_for"))

    # layers
    for l in plan.layers:
        e = l.entry
        if e is None:
            continue
        src = (l.spec.get("source") or {})
        label = f"layer '{l.id}' ({e['id']})"
        out += _status(e, label)
        out += _stale(e, today, label)
        reasons, _ = rs.gates(e, {"audience": audience, "use_for": [], "task": rs._list(spec.get("task"))}, today)
        lic = [r for r in reasons if r.startswith(("license_class", "entry audience", "entry confidentiality", "commercial", "redistribution"))]
        for r in lic:
            out.append(finding("MAP-REF-004", "BLOCK", f"{label}: {r} (audience of this map: {audience})", {"audience": audience, "entry": e["id"]}))
        avoid = (e.get("tags") or {}).get("avoid_for") or []
        for term in rs._list(spec.get("task")):
            if term in avoid:
                out.append(finding("MAP-REF-007", "WARN", f"{label}: the task '{term}' is in the entry's avoid_for"))
        # 5.24.0 (spec one-contract W7; audit R-14): MAP-REF-010, for an entry a map uses (a person's own source is not in the library's lint)
        tool_ = (e.get("delivery") or {}).get("tool")
        if tool_ and ll.tool_routes() and tool_ not in ll.tool_routes():
            out.append(finding("MAP-REF-010", "BLOCK", f"{label}: its delivery.tool '{tool_}' names no tool the plugin has a route for, so the layer "
                               "cannot be fetched; correct the entry's delivery.tool", {"entry": e["id"], "tool": tool_}))
        p = l.provenance or {}
        if p.get("library_ref") != e["id"] or p.get("library_rev") != e.get("rev"):
            out.append(finding("MAP-REF-008", "BLOCK", f"{label}: provenance does not record library_ref and library_rev", {"have": {k: p.get(k) for k in ("library_ref", "library_rev")}}))
        if e.get("_scope") in ("local", "user") and e["id"] in shipped_ids:
            out.append(finding("MAP-REF-009", "WARN", f"{label}: a{' local' if e.get('_scope') == 'local' else ' user'} entry supersedes the shipped entry of the same id; the QA report names it", e["id"]))
        if e.get("_scope") == "user" and e.get("overrides") in shipped_ids:
            out.append(finding("MAP-REF-009", "WARN", f"{label}: your own source {e['id']} stands in for the shipped {e['overrides']} (overrides:); the QA report names it", e["overrides"]))
        sup = [s for s in rs._list(e.get("supersedes")) if s in shipped_ids]
        if e.get("_scope") == "local" and sup:
            out.append(finding("MAP-REF-009", "WARN", f"{label}: the local entry supersedes {', '.join(sup)}; the QA report names it", sup))
        if src.get("type") == "ref" and src.get("vintage") and (e.get("vintage") or {}).get("current") not in (None, str(src["vintage"])):
            out.append(finding("MAP-REF-003", "WARN", f"{label}: the MapSpec asks for vintage {src['vintage']} but the library holds {e['vintage']['current']}"))
    return out


def _role_fits(name: str, plan) -> bool:
    roles = {l.role for l in plan.layers}
    short = name.rsplit(".", 1)[-1]
    want = {"choropleth": {"choropleth"}, "proportional-symbol": {"proportional"}, "site-map": {"points", "lines", "polygons"},
            "locator-inset": None}.get(short, None)
    if want is None:
        return True
    return bool(roles & want)


def _status(e: dict, label: str) -> list[dict]:
    st = e.get("status")
    out = []
    if st in ("blocked", "retired", "draft"):
        why = (e.get("blocked") or {}).get("why") if st == "blocked" else None
        out.append(finding("MAP-REF-002", "BLOCK", f"{label} is {st}" + (f": {why}" if why else "; it cannot be used for a map"), e.get("id")))
    elif st == "deprecated":
        sup = e.get("superseded_by")
        out.append(finding("MAP-REF-002", "WARN", f"{label} is deprecated" + (f"; use {', '.join(ll._as_list(sup))}" if sup else ""), e.get("id")))
    return out


def _stale(e: dict, today: dt.date, label: str | None = None) -> list[dict]:
    out = []
    label = label or e.get("id")
    vb = ll._d((e.get("maintenance") or {}).get("verify_by"))
    if vb and today > vb:
        out.append(finding("MAP-REF-003", "WARN", f"{label}: review overdue since {vb}; confirm the source is current", e.get("id")))
    nxt = ll._d((e.get("vintage") or {}).get("next_expected"))
    if nxt and today >= nxt:
        out.append(finding("MAP-REF-003", "WARN", f"{label}: a newer vintage than {(e.get('vintage') or {}).get('current')} was expected by {nxt}", e.get("id")))
    return out


# 5.24.0 (spec one-contract W5; audits L-06, TG-09): check_join (rule 005 of this lint: a client table's key column against a library entry's
# join key) had no caller but its tests. A table is joined by table_join.py, which pads a key that lost its leading zeros and says so
# (MAP-JOIN-005), and stops when a key column is missing or no row matches (MAP-JOIN-001); the function and its id are retired.
