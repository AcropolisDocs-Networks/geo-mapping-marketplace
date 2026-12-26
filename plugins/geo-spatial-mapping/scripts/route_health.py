"""route_health: did a source answer when it was last checked (specification 5.8, FF-4)?

data/route-health.yaml holds one row a source: `ok` (it answered as its entry expects), `failed` (it answered that the address is gone, or with a
server's failure, or not at all) or `unknown` (nothing can be said from where the check ran). tools/ref_verify.py --health writes it.

    trouble(entry_id)              the sentence to show beside a source that failed its last check, or None
    check(entry, net)              one small request to a source's address: {status, said}
    write(rows, path, today)       the table

A check behind a proxy cannot tell a host that is down from one the proxy refuses, so a connection that fails there is `unknown`. A result
grows old (limits.yaml, route_result_days_max): a source that failed a month ago may have been back for weeks.
"""
from __future__ import annotations

import datetime as dt
import functools
import os
from pathlib import Path

import gmap_common as gc

FILE = "route-health.yaml"


@functools.lru_cache(maxsize=4)
def _read(path: str, _mtime: float) -> dict:
    return gc.load_yaml(Path(path)) or {}


def table() -> dict:
    p = gc.plugin_root() / "data" / FILE
    return _read(str(p), p.stat().st_mtime) if p.is_file() else {}


def _day(v) -> dt.date | None:
    try:
        return v if isinstance(v, dt.date) else dt.date.fromisoformat(str(v)[:10])
    except ValueError:
        return None


def trouble(entry_id: str, doc: dict | None = None, today: dt.date | None = None) -> str | None:
    import limits
    doc = table() if doc is None else doc
    row = (doc.get("routes") or {}).get(entry_id) or {}
    on = _day(row.get("checked_on") or doc.get("checked_on"))
    today = today or _day(os.environ.get("GMAP_FIXED_DATE") or dt.date.today())
    if row.get("status") != "failed" or on is None or not 0 <= (today - on).days <= limits.get("route_result_days_max"):
        return None
    return f"did not answer when it was last checked ({on.isoformat()}: {row.get('said') or 'no answer'})"


def check(entry: dict, net) -> dict | None:
    """One request to the address the entry's own check names, or None for a source with no address of its own (a bundled file, a person's file)."""
    import ref_maint as rm
    c = (entry.get("maintenance") or {}).get("check") or {}
    url = rm.entry_url(entry) if c.get("kind") in ("http_head", "http_get") else (entry.get("source") or {}).get("url")
    if not url or (entry.get("delivery") or {}).get("mode") in ("bundled", "user-supplied"):
        return None
    try:
        code = net.status(url, "GET" if c.get("kind") == "http_get" else "HEAD")
    except rm.MaintError as ex:
        refused, proxied = ex.code == gc.EXIT_REFUSED, bool(os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy"))
        return {"status": "unknown" if refused or proxied else "failed", "said": "no connection"}
    if code == int(c.get("expect") or 200) or 200 <= code < 400:
        return {"status": "ok"}
    # 401 and 403 are a key that was not sent, or a proxy's own answer; 405 is an address that takes no HEAD: the source is there
    return {"status": "failed" if code in (404, 410) or code >= 500 else "unknown", "said": f"HTTP {code}"}


def write(rows: dict, path: Path, today: dt.date) -> None:
    import yaml
    head = "".join(ln for ln in path.read_text(encoding="utf-8").splitlines(keepends=True) if ln.startswith("#")) if path.is_file() else ""
    path.write_text(head + yaml.safe_dump({"checked_on": today.isoformat(), "routes": dict(sorted(rows.items()))}, sort_keys=False, allow_unicode=True,
                                          default_flow_style=None, width=150), encoding="utf-8")
