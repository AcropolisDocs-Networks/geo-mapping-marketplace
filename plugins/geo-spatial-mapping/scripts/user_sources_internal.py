"""user_sources_internal: your own source on an internal or VPN server (5.23.0, TODO "internal or VPN addresses in user sources", D6).

# 5.23.0 (TODO, waiting list: internal or VPN addresses in user sources): MAP-SRC-007 refused every address that is not public and sent the
# person to a service profile. A profile covers an OGC or Esri service; a plain REST, CSV or GeoJSON address on the company network (a
# GIS team's export, an intranet table of sites) had no road. Such a source now says so in the file itself:
#
#     network: {public: false, route: device-run, requires_vpn: true}
#
# and is then handled like a service profile with public false:
#   - the data server and the cloud session never send it (SafeHTTP would refuse the address anyway; the plugin does not try);
#   - its test is an approved run on the person's own computer (approved_run.py plan-curl, approve, command, finish), and `source_test` with
#     run_result= reads what that run brought back with the source's own reader: only an answer sets it active;
#   - a map uses the file the run brought back as a file layer; the internal host is withheld from listings ("internal data service") and
#     from every file the plugin writes, as approved_run does (MAP-LIC-009);
#   - loopback, link-local and cloud-metadata addresses stay refused even here (they are this computer, or the cloud's own control plane);
#   - http is accepted only for a source with no key: a key is never sent in clear text.
# route user-run is the person's own run with no approval record (capture-only, as a profile's user-run): the plugin plans nothing for it and
# reads the file they bring.
"""
from __future__ import annotations

import ipaddress
import re
import urllib.parse
from pathlib import Path

ROUTES = ("device-run", "user-run")
NEVER = re.compile(r"^(localhost|.*\.localhost|metadata\.google\.internal|metadata|instance-data(\..*)?)$", re.I)
WITHHELD = "internal data service"


def finding(fid: str, sev: str, message: str, detail=None) -> dict:
    return {"id": fid, "severity": sev, "message": message, "detail": detail}


def is_internal(e: dict) -> bool:
    n = e.get("network") if isinstance(e, dict) else None
    return isinstance(n, dict) and n.get("public") is False


def never_host(host: str) -> bool:
    """This computer, a link-local address or a cloud's metadata service: refused even for an internal source."""
    h = (host or "").strip("[]").lower()
    if NEVER.match(h):
        return True
    try:
        ip = ipaddress.ip_address(h)
    except ValueError:
        return False
    return bool(ip.is_loopback or ip.is_link_local or ip.is_unspecified or ip.is_multicast or str(ip) in ("169.254.169.254", "fd00:ec2::254"))


def findings(e: dict, hosts: list[str], urls: list[str]) -> list[dict]:
    """The checks an internal source has in place of MAP-SRC-007 (MAP-SRC-013 BLOCK, MAP-SRC-014 INFO)."""
    n = e.get("network") or {}
    fs = []
    if n.get("route") not in ROUTES:
        fs.append(finding("MAP-SRC-013", "BLOCK", "an internal source (network.public false) runs on your computer: network.route is device-run "
                          "(an approved run) or user-run (you run it and bring the file)", n.get("route")))
    bad = [h for h in hosts if never_host(h)]
    if bad:
        fs.append(finding("MAP-SRC-013", "BLOCK", f"{', '.join(bad)}: this computer, a link-local address or a cloud metadata service is never a "
                          "source, internal or not", bad))
    d = e.get("delivery") or {}
    keyed = isinstance(d.get("requires_credential"), dict) or isinstance((e.get("provider") or {}).get("requires_credential"), dict)
    clear = [u for u in urls if u and str(u).lower().startswith("http://")]
    if keyed and clear:
        fs.append(finding("MAP-SRC-013", "BLOCK", "a key is never sent over http: an internal source with a key uses https", clear[:3]))
    other = [u for u in urls if u and not re.match(r"^https?://", str(u), re.I)]
    if other:
        fs.append(finding("MAP-SRC-013", "BLOCK", "an internal source is an http or https address", other[:3]))
    if not fs:
        fs.append(finding("MAP-SRC-014", "INFO", "internal source: never sent by the data server or from the cloud; it is tested and fetched on "
                          "your computer" + (" (connect the VPN first)" if n.get("requires_vpn") else "") + ", and its host is withheld from listings"))
    return fs


def sample_url(e: dict, params: dict | None = None) -> tuple[str | None, list[str]]:
    """The source's own sample request, filled (http allowed here: the run happens on the person's computer)."""
    import library_request as lr
    d = e.get("delivery") or {}
    if d.get("mode") == "fetch":
        return (e.get("source") or {}).get("url"), []
    smp = lr.sample(e)
    p = dict(smp.get("params") or {})
    p.update(params or {})
    _name, tpl = lr.template(e, smp.get("request"))
    url, missing = lr.fill(tpl, lr.values_with_bbox(p, smp.get("bbox")), d.get("defaults"), tuple((d.get("read") or {}).get("free_params") or ()))
    if not missing and (urllib.parse.urlsplit(url).hostname or "").lower() != (urllib.parse.urlsplit(tpl.replace("{", "").replace("}", "")).hostname or "").lower():
        return None, ["a value changed the request's host"]
    return url, missing


def device_plan(e: dict, device_dir: str, params: dict | None = None) -> dict:
    """The approved run that tests the source on the person's computer (route device-run), or what to bring (route user-run)."""
    url, missing = sample_url(e, params)
    if not url or missing:
        return {"ok": False, "id": e.get("id"), "findings": [finding("MAP-SRC-003", "BLOCK", "the source's sample request is not complete: " + ", ".join(missing or ["no address"]))]}
    route = (e.get("network") or {}).get("route")
    if route == "user-run":
        return {"ok": False, "needs_run_result": True, "id": e.get("id"), "route": route,
                "ask": "run the source's sample request on your own computer (on the network or VPN that reaches it) and save the answer to a file",
                "then": "call source_test again with run_result=<that file>", "host": WITHHELD}
    if not device_dir:
        return {"ok": False, "needs_device_dir": True, "id": e.get("id"), "host": WITHHELD,
                "ask": "the folder on your computer where the approved run writes its answer (device_dir)"}
    import approved_run as ar
    plan = ar.plan_curl(f'curl "{url}"', device_dir, show_host=True)
    if not plan.get("ok"):
        return {"ok": False, "id": e.get("id"), "findings": plan.get("findings") or []}
    return {"ok": False, "needs_device_run": True, "id": e.get("id"), "route": route, "run_id": plan.get("run_id"),
            "command_hash": plan.get("command_hash"), "card": plan.get("card"), "host": WITHHELD,
            "then": ("show the run card; on the person's yes: approved_run.py approve --run ID --hash HASH, run the command it gives on their "
                     "computer, approved_run.py finish, then source_test with run_result=<the file finish wrote>")}


def read_result(e: dict, path) -> dict:
    """What a run brought back, read with the source's own reader: the same answer a test of a public source gives."""
    import hashlib
    import library_request as lr
    p = Path(path)
    if not p.is_file():
        raise FileNotFoundError(f"run_result {p} is not a file")
    raw = p.read_bytes()
    read = ((e.get("delivery") or {}).get("read")) or {}
    kind = lr.kind_of(raw, "", read)
    rows = cols = geo = None
    if kind == "json":
        df, geo, rows = lr.read_json(raw, read)
        cols = [str(c) for c in df.columns][:40]
    elif kind == "csv":
        out = lr.read_csv(raw, read)
        df = out[0] if isinstance(out, tuple) else out
        geo = out[1] if isinstance(out, tuple) and len(out) > 1 else None
        rows = len(df)
        cols = [str(c) for c in df.columns][:40]
    else:
        try:
            import pyogrio
            info = pyogrio.read_info(p)
            rows, cols, geo = int(info.get("features") or 0), list(info.get("fields") or [])[:40], info.get("geometry_type")
        except Exception:  # noqa: BLE001 - the reader could not open it; said by the caller as no rows
            rows = 0
    return {"answer": f"{kind} from your own run", "rows": rows, "columns": cols, "geometry": geo, "sha256": hashlib.sha256(raw).hexdigest(),
            "send": WITHHELD, "file": str(p)}
