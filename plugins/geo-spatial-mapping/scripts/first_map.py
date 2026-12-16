#!/usr/bin/env python3
"""The first map (5.25.0; adoption scope GMAP-ADOPT-20261212, programs A, C and D5; decisions M-1 and M-4).

What a person meets between installing the plugin and their first graded map, said rather than left silent:

  * the first map on a computer opens with one introduction (what the plugin does, three asks to try, the gallery) and, where the
    plugin's data server runs on the person's computer, one line on its own setup (A1, A5, D5);
  * a fresh cloud workspace starts installing its map packages at the brief, in the background, so the build does not begin with a
    ten-minute install (A2);
  * a new work folder in Cowork is told to bring the person's settings before the first build (A4);
  * after a map is graded, ONE offer is made, and each offer only once: their own brand, a key a source wanted, a project description (A6, M-4);
  * the three small synthetic samples ship with the plugin and can be copied to a folder, so a task that starts from a file can be tried
    with none (C1, M-1).

Nothing here asks the person anything or installs anything on their own computer. The state is one small file in their own folder
(first-run.yaml): what was said and offered, and when.

    first_map.py samples                          the samples, each with the ask that maps it
    first_map.py sample NAME --to FOLDER          copy one (grid.gpkg, program.csv, sites.csv) into FOLDER
    first_map.py packages                         the background install's state in this workspace
    first_map.py state [--reset]                  what was said and offered on this computer
"""
from __future__ import annotations

import argparse
import datetime as dt
import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
import gmap_common as gc  # noqa: E402

STATE_NAME = "first-run.yaml"
SAMPLES_DIR = ROOT / "samples"
GALLERY_URL = "https://mapping.acropolisdocs.com"
OFFERS = ("brand", "key", "project")

# The samples are the website's sample pack (docs/site/samples), the same files as examples/ (tests keep them identical). Synthetic.
SAMPLES = gc.load_yaml(SAMPLES_DIR / "samples.yaml") or {}

INTRO = ("{plugin} makes finished, checked maps in your brand from a request in plain words: a print map (PDF, PNG, SVG), an "
         "interactive page or an animation, for any place, from your own files or public data. Nothing to set up first and no key "
         "needed for the defaults.")
TRY = ["A map of a place: \"Map the hospitals in Tempe, Arizona, for a public audience.\"",
       "A map of your file: attach a CSV, KML or Shapefile and say what it should show.",
       "No file to hand: \"Use the plugin's sample sites.csv and draw the sectors coloured by band.\""]


# ---------------------------------------------------------------------------------------------------------------- state
def state_path(create: bool = False) -> Path:
    return gc.user_folder(create=create) / STATE_NAME


def load_state() -> dict:
    p = state_path()
    try:
        return (gc.load_yaml(p) or {}) if p.is_file() else {}
    except Exception:  # noqa: BLE001 - a damaged file is started again
        return {}


def save_state(st: dict) -> None:
    import yaml
    try:
        state_path(create=True).write_text("# geo-spatial-mapping: what the first map said and offered on this computer (first_map.py)\n"
                                           + yaml.safe_dump(st, sort_keys=True), encoding="utf-8")
    except OSError:
        pass


def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def plugin_name() -> str:
    try:
        m = gc.build_manifest() or {}
    except (OSError, ValueError):                           # the source tree, not a built edition
        m = {}
    return str((m.get("profile_snapshot") or {}).get("command_prefix") or m.get("plugin_name") or "geo-spatial-mapping")


# ---------------------------------------------------------------------------------------------------------------- A1, A5, D5: the first brief
def _maps_made_here() -> bool:
    """Whether this working folder holds a job other than the one being started (two or more job folders)."""
    try:
        jd = gc.workdir() / "jobs"
        return jd.is_dir() and sum(1 for p in jd.iterdir() if (p / "job.json").is_file()) >= 2
    except Exception:  # noqa: BLE001
        return False


def hello_lines(where: dict, mark: bool = True) -> list[str]:
    """The first brief on this computer: the introduction to say once, and the data server's setup where it runs on the person's PC."""
    st = load_state()
    if st.get("hello"):
        return []
    # 5.25.6 (run 14, item 40): the hello appeared in a scheduled job, whose cloud workspace starts with no state. A scheduled or unattended
    # run (GMAP_SCHEDULED=1, or GMAP_NO_OFFERS=1) and a folder where maps were made before say nothing
    if os.environ.get("GMAP_SCHEDULED") == "1" or os.environ.get("GMAP_NO_OFFERS") == "1" or _maps_made_here():
        if mark:
            st["hello"] = _now()
            save_state(st)
        return []
    name = plugin_name()
    L = ["", "First map on this computer. Before the map, say this once in your own words (never again after this job):",
         "  " + INTRO.format(plugin=name),
         "  Three asks to try: " + " | ".join(TRY),
         f"  Real maps it made: {GALLERY_URL}"]
    if where.get("computer") == "linked" or str(where.get("place", "")).startswith("host"):
        L += ["  The plugin's data server on the person's computer set itself up the first time Claude started (about 5 minutes, once). "
              "If its tools are missing or failing, call the setup_status tool and say its state and its one fix in a line; after a "
              "first setup Claude must be restarted once, and that restart is the only setup step the person takes."]
    if mark:
        st["hello"] = _now()
        save_state(st)
    return L


# ---------------------------------------------------------------------------------------------------------------- A2: packages at the brief
def packages_missing() -> bool:
    return importlib.util.find_spec("geopandas") is None


def _pk_dir(create: bool = False) -> Path:
    d = gc.workdir(create=create) / "packages"
    if create:
        d.mkdir(parents=True, exist_ok=True)
    return d


def packages_state() -> dict:
    p = _pk_dir() / "state.json"
    try:
        return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}
    except ValueError:
        return {}


def _alive(pid: int | None) -> bool:
    if not pid:
        return False
    try:
        os.kill(int(pid), 0)
    except (OSError, ValueError):
        return False
    return True


def packages_running() -> bool:
    st = packages_state()
    return st.get("state") == "installing" and _alive(st.get("pid"))


def start_packages(popen=subprocess.Popen) -> dict | None:
    """In a fresh cloud workspace with no map packages: start `doctor.py --fix --quick` in the background now, so the install runs while the
    brief, the sources and the data are worked out. On the person's own computer nothing is installed (the skill asks first)."""
    if os.environ.get("GMAP_NO_AUTO_INSTALL") == "1" or not packages_missing():
        return None
    try:
        import env_probe
        if not env_probe.cloud_workspace():
            return None
    except Exception:  # noqa: BLE001
        return None
    if packages_running():
        return packages_state()
    d = _pk_dir(create=True)
    log = d / "install.log"
    with open(log, "w", encoding="utf-8") as fh:
        proc = popen([sys.executable, str(HERE / "doctor.py"), "--fix", "--quick"], stdout=fh, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                     cwd=str(d), start_new_session=True)
    st = {"state": "installing", "pid": proc.pid, "started": _now(), "log": str(log)}
    (d / "state.json").write_text(json.dumps(st), encoding="utf-8")
    return st


def wait_for_packages(limit_s: float = 150.0, poll_s: float = 2.0, sleep=None) -> str:
    """Called before a draft or a build: wait for a background install this workspace started, at most limit_s (a shell call may have
    only 180 s). Returns 'none' (no install), 'done', or 'still' (still running: run the step again)."""
    import time
    sleep = sleep or time.sleep
    st = packages_state()
    if st.get("state") != "installing":
        return "none"
    waited = 0.0
    while _alive(st.get("pid")) and waited < limit_s:
        sleep(poll_s)
        waited += poll_s
    if _alive(st.get("pid")):
        return "still"
    st["state"] = "done" if not packages_missing() else "failed"
    st["ended"] = _now()
    try:
        (_pk_dir(create=True) / "state.json").write_text(json.dumps(st), encoding="utf-8")
    except OSError:
        pass
    return "done"


def package_lines(st: dict | None) -> list[str]:
    if not st:
        return []
    return [f"  map packages: not installed in this workspace; installing now in the background (doctor.py --fix --quick, log {st['log']}). "
            "The draft waits for them; nothing to do meanwhile."]


# ---------------------------------------------------------------------------------------------------------------- A4: settings in a new folder
def settings_line(where: dict) -> list[str]:
    """In Cowork (the session's machine beside the connected folders), a folder with no brought settings: one call before the first build."""
    if where.get("place") != "cowork-vm":
        return []
    try:
        import brandlib
        if (gc.workdir() / brandlib.SYNC_MARK).is_file():
            return []
    except Exception:  # noqa: BLE001
        return []
    return ["  settings: this folder has none of the person's own yet. Call the user_settings tool now (op=bring, work_folder=<this folder's "
            "path on their computer>), once for this folder, without asking: it brings their brand, acknowledgment and sources"]


# ---------------------------------------------------------------------------------------------------------------- A6: one offer after a graded map
def _brand_is_own() -> bool:
    try:
        import brandlib
        d, _src = brandlib.user_default(gc.build_manifest() or {})
        return bool(d)
    except Exception:  # noqa: BLE001
        return True                                         # cannot tell: never offer


def _key_wanted(job: dict) -> str | None:
    """A need whose sheet had a keyed source the person has no key for (the first one), else None."""
    if job.get("keys_ready") is None:                       # which keys are ready was never said: nothing to go on
        return None
    ready = {str(k).lower() for k in job.get("keys_ready") or []}
    for n in job.get("needs") or []:
        for c in n.get("candidates") or []:
            k = c.get("key")
            if isinstance(k, str) and k and k.lower() not in ready and c.get("id") != n.get("chosen"):
                return k
    return None


def project_description(job: dict) -> str:
    b = job.get("brief") or {}
    region = (b.get("region_resolved") or {}).get("name") or b.get("place_name") or ""
    bits = [f"Maps for this project are made with the {plugin_name()} plugin", f"for a {b.get('audience') or 'external'} audience",
            f"on {b.get('template') or 'letter-landscape'}"]
    if region:
        bits.append(f"usually of {region}")
    return ", ".join(bits) + ". Keep its defaults unless asked; say a ready-by time for each map and hand it over with its grade."


def offer_lines(job: dict, mark: bool = True) -> list[str]:
    """After a map that met the floor: at most one offer, each kind once on this computer (the project description once per folder)."""
    if os.environ.get("GMAP_NO_OFFERS") == "1":
        return []
    st = load_state()
    made = st.setdefault("offers", {})
    folder = str(gc.workdir().resolve())
    pick = None
    if "brand" not in made and not _brand_is_own():
        pick = ("brand", [f"  offer (once, after the hand-over): the map is in the plugin's default brand. Their own: type /{plugin_name()}:brand "
                          "(a logo, colours and a font of theirs), then every map uses it."])
    elif "key" not in made and _key_wanted(job):
        k = _key_wanted(job)
        pick = ("key", [f"  offer (once): a better source for this map takes a key of theirs ({k}). Type /{plugin_name()}:map-credentials add {k}; "
                        "the key goes in a file in their own editor, never in the chat."])
    elif folder not in (made.get("project") or []):
        pick = ("project", ["  offer (once for this folder): a project description, so later chats keep this map's choices. Offer this text to paste "
                            "into the project's instructions:", "    " + project_description(job)])
    if not pick:
        return []
    if mark:
        if pick[0] == "project":
            made["project"] = list(made.get("project") or []) + [folder]
        else:
            made[pick[0]] = _now()
        save_state(st)
    return [""] + pick[1] + ["  Never in the middle of a map, never in a scheduled run; one offer now, the next after a later map."]


# ---------------------------------------------------------------------------------------------------------------- C1: samples
def copy_sample(name: str, to: Path) -> Path:
    if name not in SAMPLES:
        raise SystemExit(f"first_map: no sample '{name}': {', '.join(SAMPLES)}")
    src = SAMPLES_DIR / name
    if not src.is_file():
        raise SystemExit(f"first_map: this edition was built without its samples ({src})")
    to.mkdir(parents=True, exist_ok=True)
    dest = to / name
    shutil.copyfile(src, dest)
    return dest


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="first_map.py", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("samples")
    s = sub.add_parser("sample")
    s.add_argument("name", choices=sorted(SAMPLES))
    s.add_argument("--to", required=True)
    sub.add_parser("packages")
    stt = sub.add_parser("state")
    stt.add_argument("--reset", action="store_true")
    a = ap.parse_args(argv)
    if a.cmd == "samples":
        for n, d in SAMPLES.items():
            print(f"{n}: {d['what']} (synthetic)\n  ask: {d['ask']}")
        return 0
    if a.cmd == "sample":
        dest = copy_sample(a.name, Path(a.to))
        print(f"{dest}  (synthetic sample: every value, site and status is made up; say so on the map's source line)")
        print(f"  ask: {SAMPLES[a.name]['ask']}")
        print("  source for gmap.py data file: --source \"Synthetic sample data (geo-spatial-mapping)\" --license \"Apache-2.0 (a synthetic sample shipped with the plugin)\"")
        return 0
    if a.cmd == "packages":
        print(json.dumps(packages_state() or {"state": "none"}, indent=1))
        return 0
    if a.reset:
        save_state({})
    print(json.dumps(load_state(), indent=1, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
