#!/usr/bin/env python3
"""tfl_feed: a GTFS feed of London's rail lines, made from the timetables of TfL's Unified API.

Transport for London publishes no GTFS feed, so a transit isochrone, a line map or a stop count for London had nothing to read. The API does
answer with every line's route sequence and its timetable from each terminus: the stations of the run, the minutes to each of them and the
departures of every day type. The API has no timetable for the Elizabeth line and the Overground: their running times and how often a train
leaves come from its journey planner, asked on a coming Tuesday, Saturday and Sunday. This asks for them and writes them as an ordinary GTFS zip, which gtfs.py, isochrone.py and the maps read like
any agency's feed. A record beside the zip names the library entry, so what is made from the feed is credited to TfL.

    tfl_feed.py plan  [--modes tube,dlr,...]                          the requests it will send and about how long they take
    tfl_feed.py fetch --out feed.zip [--modes ...] [--answers DIR] [--time-budget-s S]      ask the API, then build; run it again to go on
    tfl_feed.py build --answers DIR --out feed.zip                        build from answers already kept

What the feed is and is not: the times are TfL's published timetable in whole minutes, the stops are stations (not platforms). A line read
through the journey planner stands in frequencies.txt: a train every so many minutes in each part of the day, the same in both directions. A
line that neither answers is left out and named. Buses are not read: their timetables are one request a stop.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import io
import json
import os
import re
import sys
import time
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
import gmap_common as gc  # noqa: E402

ENTRY = "ref.public-service.uk.transit.tfl"
MODES = ("tube", "elizabeth-line", "overground", "dlr", "tram")
ROUTE_TYPE = {"tube": 1, "dlr": 0, "tram": 0, "elizabeth-line": 2, "overground": 2}
DIRECTIONS = ("outbound", "inbound")
DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
DAY_RE = re.compile(r"\b(mon|tue|wed|thu|fri|sat|sun)[a-z]*\b", re.I)
PACE_S = 1.6                    # about 37 requests a minute: under what the API takes without a key
VALID_DAYS = 180
PLANNED_MODES = ("elizabeth-line", "overground")
PARTS_OF_DAY = {"0800": (6, 10), "1200": (10, 16), "1730": (16, 20), "2100": (20, 24)}   # the hour asked for -> the hours it stands for
WEEKEND_ASKED, WEEKEND_HOURS = "1200", (7, 24)
MIDDAY = ("weekday", "1200")    # the answers the running times are read from
WEEKS_ASKED = (0, 1, -1, 2, 3, 4)   # a weekend day with no trains is a closure: the same day of the weeks around it is asked, in this order
PLAN_AHEAD_DAYS = 8             # the planner is asked for a Tuesday at least this far on: past the coming days' closures


class FeedError(Exception):
    def __init__(self, message: str, code: int = gc.EXIT_RUNTIME):
        super().__init__(message)
        self.code = code


# ---------------------------------------------------------------------------------------------------------------- reading the answers
def days_of(name: str) -> set[int]:
    """The weekdays a schedule's name covers: 'Monday - Thursday', 'Mondays to Fridays', 'Saturday (also Good Friday)', 'Daily'."""
    text = re.sub(r"\(.*?\)", " ", name or "").split("(")[0]
    if re.search(r"\b(daily|every day|all days)\b", text, re.I):
        return set(range(7))
    out: set[int] = set()
    hits = [(m.start(), m.end(), [d[:3] for d in DAYS].index(m.group(1).lower())) for m in DAY_RE.finditer(text)]
    i = 0
    while i < len(hits):
        a = hits[i]
        if i + 1 < len(hits) and re.fullmatch(r"\s*(-|–|to|until|through)\s*", text[a[1]:hits[i + 1][0]], re.I):
            b = hits[i + 1][2]
            d = a[2]
            while True:
                out.add(d)
                if d == b:
                    break
                d = (d + 1) % 7
            i += 2
        else:
            out.add(a[2])
            i += 1
    return out


def _clock(minutes: float) -> str:
    s = int(round(minutes * 60))
    return f"{s // 3600:02d}:{s % 3600 // 60:02d}:{s % 60:02d}"


def _minutes(clock: str) -> float:
    h, m, s = (int(x) for x in clock.split(":"))
    return h * 60 + m + s / 60


def _line_strings(seq: dict) -> list[list]:
    """The branches' tracks: each a JSON text of one or more lists of lon, lat."""
    out = []
    for t in seq.get("lineStrings") or []:
        try:
            v = json.loads(t) if isinstance(t, str) else t
        except ValueError:
            continue
        for part in v if v and isinstance(v[0], list) and v[0] and isinstance(v[0][0], list) else [v]:
            pts = [(float(p[0]), float(p[1])) for p in part if isinstance(p, list) and len(p) >= 2]
            if len(pts) > 1:
                out.append(pts)
    return out


def _within(stops: list[str], run: list[str]) -> bool:
    """Every stop of the trip is on the run, in the run's order."""
    it = iter(run)
    return all(s in it for s in stops)


def starts(seq: dict) -> list[str]:
    """The stops the timetables of one line and direction are asked from: the first of every ordered run, each once."""
    runs = [r.get("naptanIds") or [] for r in seq.get("orderedLineRoutes") or []]
    return list(dict.fromkeys(r[0] for r in runs if r))


def _stations(seq: dict) -> dict:
    out = {}
    for s in (seq.get("stations") or []) + [p for q in seq.get("stopPointSequences") or [] for p in q.get("stopPoint") or []]:
        i = s.get("stationId") or s.get("id")
        for k in {i, s.get("id")} - {None}:
            if s.get("lat") is not None and s.get("lon") is not None:
                out.setdefault(k, {"name": s.get("name") or k, "lat": float(s["lat"]), "lon": float(s["lon"]), "hub": s.get("topMostParentId")})
    return out


def trips_of(tt: dict) -> list[dict]:
    """The trips of one timetable answer: {stops: [(id, minutes)], leaves: minutes after midnight, days: {0..6}}, and what could not be read."""
    out = []
    table = tt.get("timetable") or {}
    first = table.get("departureStopId")
    for route in table.get("routes") or []:
        runs = {}
        for k, si in enumerate(route.get("stationIntervals") or []):
            stops, last = [(first, 0.0)], 0.0
            for iv in si.get("intervals") or []:
                last = max(last, float(iv.get("timeToArrival") or 0))
                stops.append((iv.get("stopId"), last))
            runs[str(si.get("id", k))] = stops
        for sch in route.get("schedules") or []:
            days = days_of(sch.get("name") or "")
            for j in sch.get("knownJourneys") or []:
                stops = runs.get(str(j.get("intervalId")))
                if stops and len(stops) > 1 and days:
                    out.append({"stops": stops, "leaves": int(j["hour"]) * 60 + int(j["minute"]), "days": days})
    return out


def runs_of(seqs: list[dict]) -> list[list[str]]:
    """The ordered runs of a line, longest first, each once: the other direction's run is the same one turned round."""
    out: list[list[str]] = []
    for seq in seqs:
        for r in seq.get("orderedLineRoutes") or []:
            ids = list(r.get("naptanIds") or [])
            if len(ids) > 1 and ids not in out and ids[::-1] not in out:
                out.append(ids)
    return sorted(out, key=len, reverse=True)


def pairs_of(runs: list[list[str]]) -> list[tuple[str, str]]:
    """The journeys that give every run its times: from its first stop to each stop at an end of a stretch no longer run has."""
    known, out = set(), []
    for ids in runs:
        need = set()
        for a, b in zip(ids, ids[1:], strict=False):
            if (a, b) not in known and (b, a) not in known:
                need |= {a, b}
                known.add((a, b))
        out += [(ids[0], b) for b in ids[1:] if b in need and (ids[0], b) not in out]
    return out


def rides(answer: dict, line: str) -> list[tuple[int, float]]:
    """The direct trains of a planner's answer on one line: [(leaves, minutes after midnight; minutes on board)], each once. An answer goes on
    to the next morning's first train, or starts there on a day without trains: only the trains of the day asked for count."""
    asked = str((answer.get("searchCriteria") or {}).get("dateTime") or "")[:10]
    out, day = set(), dt.date.fromisoformat(asked) if asked else None
    for j in answer.get("journeys") or []:
        legs = [x for x in j.get("legs") or [] if (x.get("mode") or {}).get("id") != "walking"]
        if len(legs) != 1 or not any((o.get("lineIdentifier") or {}).get("id") == line for o in legs[0].get("routeOptions") or []):
            continue
        a, b = (dt.datetime.fromisoformat(legs[0][k][:19]) for k in ("departureTime", "arrivalTime"))
        day = day or a.date()
        if a.date() == day:
            out.add((a.hour * 60 + a.minute, (b - a).total_seconds() / 60))
    return sorted(out)


def steps_of(line: str, runs: list[list[str]], plans: dict) -> dict:
    """{(stop, next stop): minutes} of a line, from the planner's midday answers: the difference between two stops asked from one start, else
    the ride between the two."""
    asked = {(a, b): min((m for _t, m in rides(ans, line)), default=None) for (ln, a, b, day, hour), ans in plans.items() if ln == line and (day, hour) == MIDDAY}
    known: dict = {}
    for ids in runs:
        at = {ids[0]: 0.0} | {b: asked[(ids[0], b)] for b in ids[1:] if asked.get((ids[0], b)) is not None}
        for a, b in zip(ids, ids[1:], strict=False):
            if a in at and b in at and at[b] > at[a]:
                known.setdefault((a, b), at[b] - at[a])
            elif asked.get((a, b)):
                known.setdefault((a, b), asked[(a, b)])
    return known


def asked_from(run: list[str], others: list[list[str]]) -> str:
    """The stop a run's departures are asked from: its first one that no other line joins with its last, or the planner answers with the other line's
    trains (Highbury to Clapham Junction is the Mildmay's journey, though the Windrush runs it too)."""
    return next((a for a in run[:-1] if not any(a in o and run[-1] in o for o in others)), run[0])


def unknown(runs: list[list[str]], known: dict) -> list[tuple[str, str]]:
    return list(dict.fromkeys((a, b) for ids in runs for a, b in zip(ids, ids[1:], strict=False) if not (known.get((a, b)) or known.get((b, a)))))


def planned(line: str, seqs: list[dict], plans: dict, others: list[list[str]] = ()) -> list[dict]:
    """The trains of a line with no timetable, from the planner's answers {(line, from, to, day, hour): answer}:
    [{stops: [(id, minutes)], every: minutes, days, hours: (from, to)}], both directions."""
    runs, out = runs_of(seqs), []
    known = steps_of(line, runs, plans)
    for ids in runs:
        if unknown([ids], known):
            continue
        steps = [known.get((a, b)) or known.get((b, a)) for a, b in zip(ids, ids[1:], strict=False)]
        there, back = [(ids[0], 0.0)], [(ids[-1], 0.0)]
        for b, m in zip(ids[1:], steps, strict=True):
            there.append((b, there[-1][1] + m))
        for a, m in zip(ids[-2::-1], steps[::-1], strict=True):
            back.append((a, back[-1][1] + m))
        for (ln, a, b, day, hour), ans in plans.items():
            if ln != line or (a, b) != (asked_from(ids, others), ids[-1]):
                continue
            leave = sorted({t for t, _m in rides(ans, line)})
            gaps = sorted(y - x for x, y in zip(leave, leave[1:], strict=False) if y > x)
            if gaps:
                days = {"weekday": range(5), "saturday": (5,), "sunday": (6,)}[day]
                hours = PARTS_OF_DAY[hour] if day == "weekday" else WEEKEND_HOURS
                out += [{"stops": s, "every": gaps[len(gaps) // 2], "days": set(days), "hours": hours} for s in (there, back)]
    return out


def _seqs(answers: dict, line: str) -> list[dict]:
    return [answers["sequences"].get((line, d)) or {} for d in DIRECTIONS]


def _others(answers: dict, line: str) -> list[list[str]]:
    """The runs of the other lines the planner is asked about."""
    return [r for ln in answers["lines"] if ln["id"] != line and ln.get("modeName") in PLANNED_MODES for r in runs_of(_seqs(answers, ln["id"]))]


def build(answers: dict, out: Path, *, day: dt.date | None = None) -> dict:
    """Write the zip from {"lines": [...], "sequences": {(line, direction): answer}, "timetables": {(line, direction, stop): answer}}."""
    day = day or dt.date.today()
    stops: dict = {}
    shapes: dict = {}
    routes, trips, times, seen = [], [], [], set()
    services: dict = {}
    by_planner: list = []
    missing, per_line, often, one_way = [], {}, [], []
    for ln in answers["lines"]:
        lid, mode = ln["id"], ln.get("modeName") or "tube"
        n0, first = len(trips), len(times)
        for direction in DIRECTIONS:
            seq = answers["sequences"].get((lid, direction)) or {}
            for i, s in _stations(seq).items():
                stops.setdefault(i, s)
            runs = [r.get("naptanIds") or [] for r in seq.get("orderedLineRoutes") or []]
            tracks = _line_strings(seq)
            for k, pts in enumerate(tracks if len(tracks) == len(runs) else []):
                shapes[f"{lid}-{direction}-{k}"] = pts
            for stop in starts(seq):
                tt = answers["timetables"].get((lid, direction, stop)) or {}
                got = trips_of(tt)
                if not got:
                    missing.append({"line": lid, "direction": direction, "from": (stops.get(stop) or {}).get("name", stop)})
                for t in got:
                    ids = [s for s, _ in t["stops"]]
                    key = (lid, direction, t["leaves"], tuple(t["stops"]), tuple(sorted(t["days"])))
                    if key in seen:                         # two runs that start at one stop answer with the same timetable
                        continue
                    seen.add(key)
                    sid = services.setdefault(tuple(sorted(t["days"])), "d" + "".join(str(d + 1) for d in sorted(t["days"])))
                    tid = f"{lid}-{len(trips) + 1}"
                    shape = next((f"{lid}-{direction}-{k}" for k, r in enumerate(runs) if f"{lid}-{direction}-{k}" in shapes and ids[0] == r[0]
                                  and ids[-1] == r[-1] and _within(ids, r)), "")
                    trips.append((lid, sid, tid, DIRECTIONS.index(direction), (stops.get(ids[-1]) or {}).get("name", ""), shape))
                    for n, (s, m) in enumerate(t["stops"]):
                        at = _clock(t["leaves"] + m)
                        times.append((tid, at, at, s, n + 1))
        ran = [t for t in trips[n0:]]
        if len({t[3] for t in ran}) == 1:                   # the API has the timetable of one direction only: the other runs as often, the same way back
            legs: dict = {}
            for row in times[first:]:
                legs.setdefault(row[0], []).append(row)
            for _l, sid, tid, way, _head, _shape in ran:
                calls = legs[tid]
                at = [_minutes(c[1]) for c in calls]
                back = f"{lid}-{len(trips) + 1}"
                trips.append((lid, sid, back, 1 - way, (stops.get(calls[0][3]) or {}).get("name", ""), ""))
                for n, (c, m) in enumerate(zip(calls[::-1], at[::-1], strict=True)):
                    when = _clock(at[0] + at[-1] - m)
                    times.append((back, when, when, c[3], n + 1))
            one_way.append(lid)
        by_plan = planned(lid, _seqs(answers, lid), answers.get("plans") or {}, _others(answers, lid)) if mode in PLANNED_MODES else []
        for k, t in enumerate(by_plan):
            sid = services.setdefault(tuple(sorted(t["days"])), "d" + "".join(str(d + 1) for d in sorted(t["days"])))
            tid = f"{lid}-{len(trips) + 1}"
            trips.append((lid, sid, tid, k % 2, (stops.get(t["stops"][-1][0]) or {}).get("name", ""), ""))
            a, b = (h * 60 for h in t["hours"])
            often.append((tid, _clock(a), _clock(b), int(round(t["every"] * 60)), 0))
            for n, (s, m) in enumerate(t["stops"]):
                times.append((tid, _clock(a + m), _clock(a + m), s, n + 1))
        if by_plan:
            missing = [m for m in missing if m["line"] != lid]
            by_planner.append(lid)
        if len(trips) > n0:
            routes.append((lid, "TfL", ln.get("name") or lid, ROUTE_TYPE.get(mode, 1)))
            per_line[lid] = len(trips) - n0
    if not trips:
        raise FeedError("no timetable in the answers: nothing to build a feed from", gc.EXIT_SERVICE)
    used = {t[3] for t in times}
    lost = sorted(used - set(stops))
    if lost:                                                # a stop with no position cannot be reached or left: its calls are dropped, and said
        times = [t for t in times if t[3] in stops]
    hubs: dict = {}
    for i in used - set(lost):
        if stops[i].get("hub") and stops[i]["hub"] != i:
            hubs.setdefault(stops[i]["hub"], []).append(i)
    a, b = day.strftime("%Y%m%d"), (day + dt.timedelta(days=VALID_DAYS)).strftime("%Y%m%d")
    tables = {
        "agency.txt": (("agency_id", "agency_name", "agency_url", "agency_timezone"), [("TfL", "Transport for London", "https://tfl.gov.uk", "Europe/London")]),
        "routes.txt": (("route_id", "agency_id", "route_long_name", "route_type"), routes),
        "stops.txt": (("stop_id", "stop_name", "stop_lat", "stop_lon"), [(i, stops[i]["name"], stops[i]["lat"], stops[i]["lon"]) for i in sorted(used - set(lost))]),
        "trips.txt": (("route_id", "service_id", "trip_id", "direction_id", "trip_headsign", "shape_id"), trips),
        "stop_times.txt": (("trip_id", "arrival_time", "departure_time", "stop_id", "stop_sequence"), times),
        "calendar.txt": (("service_id", *DAYS, "start_date", "end_date"), [(s, *(int(d in ds) for d in range(7)), a, b) for ds, s in services.items()]),
        "frequencies.txt": (("trip_id", "start_time", "end_time", "headway_secs", "exact_times"), often),
        "shapes.txt": (("shape_id", "shape_pt_lat", "shape_pt_lon", "shape_pt_sequence"),
                       [(k, y, x, n) for k, pts in shapes.items() for n, (x, y) in enumerate(pts)]),
        "transfers.txt": (("from_stop_id", "to_stop_id", "transfer_type"), [(x, y, 0) for ids in hubs.values() for x in sorted(ids) for y in sorted(ids) if x != y]),
        "feed_info.txt": (("feed_publisher_name", "feed_publisher_url", "feed_lang", "feed_start_date", "feed_end_date"),
                          [("Transport for London", "https://api-portal.tfl.gov.uk/", "en", a, b)]),
    }
    out.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name, (head, rows) in tables.items():
            buf = io.StringIO()
            w = csv.writer(buf, lineterminator="\n")
            w.writerow(head)
            w.writerows(rows)
            z.writestr(name, buf.getvalue())
    rep = {"path": str(out), "lines": per_line, "trips": len(trips), "stops": len(used) - len(lost), "from": a, "to": b,
           "from_the_planner": by_planner, "mirrored": one_way, "no_timetable": missing, "stops_without_position": lost}
    return rep


# ---------------------------------------------------------------------------------------------------------------- asking the API
def url_of(kind: str, line: str = "", direction: str = "", stop: str = "", modes=MODES) -> str:
    base = "https://api.tfl.gov.uk/Line"
    if kind == "lines":
        return f"{base}/Mode/{','.join(modes)}"
    if kind == "sequence":
        return f"{base}/{line}/Route/Sequence/{direction}?serviceTypes=Regular&excludeCrowding=true"
    return f"{base}/{line}/Timetable/{stop}?direction={direction}"


def plan_url(a: str, b: str, mode: str, day: dt.date, hour: str) -> str:
    return (f"https://api.tfl.gov.uk/Journey/JourneyResults/{a}/to/{b}?mode={mode}&date={day:%Y%m%d}&time={hour}&timeIs=Departing"
            "&journeyPreference=LeastInterchange")


def _asked_days(today: dt.date | None = None) -> dict:
    """The days the planner is asked for: the next Tuesday past PLAN_AHEAD_DAYS, and the Saturday and Sunday after it."""
    d = (today or dt.date.today()) + dt.timedelta(days=PLAN_AHEAD_DAYS)
    tue = d + dt.timedelta(days=(1 - d.weekday()) % 7)
    return {"weekday": tue, "saturday": tue + dt.timedelta(days=4), "sunday": tue + dt.timedelta(days=5)}


def _name(kind: str, *parts: str) -> str:
    return "_".join([kind, *[re.sub(r"[^A-Za-z0-9-]", "", p) for p in parts]]) + ".json"


def fetch(raw_dir: Path, modes=MODES, *, http=None, auth=None, budget_s: float | None = None, sleep=time.sleep, clock=time.monotonic) -> dict:
    """Ask for what the folder does not hold yet. -> {"answers": ..., "asked": n, "left": n}. A 404 is kept as an empty answer: the API has no
    timetable from that stop, and asking again would not change it."""
    import ogc_http as oh
    if http is None:
        http = oh.SafeHTTP(auth=auth)
    raw_dir.mkdir(parents=True, exist_ok=True)
    t0, asked, left = clock(), 0, 0

    def get(name: str, url: str):
        nonlocal asked, left
        p = raw_dir / name
        if p.is_file():
            return json.loads(p.read_text(encoding="utf-8"))
        if budget_s is not None and clock() - t0 > budget_s:
            left += 1
            return None
        if asked:
            sleep(PACE_S)
        asked += 1
        try:
            obj = json.loads(http.get(url, expect="any").content)
        except oh.ServiceError as ex:
            if getattr(ex, "status", None) != 404:
                raise FeedError(f"TfL did not answer {url.split('?')[0]}: {ex}", gc.EXIT_SERVICE) from None
            obj = {}
        part = p.with_suffix(".part")
        part.write_text(json.dumps(obj), encoding="utf-8")
        part.replace(p)
        return obj

    answers = {"lines": get(_name("lines", *modes), url_of("lines", modes=modes)) or [], "sequences": {}, "timetables": {}, "plans": {}}
    days = _asked_days()
    for ln in answers["lines"]:
        for d in DIRECTIONS:
            seq = get(_name("sequence", ln["id"], d), url_of("sequence", ln["id"], d))
            if seq is None:
                continue
            answers["sequences"][(ln["id"], d)] = seq
            for stop in starts(seq):
                tt = get(_name("timetable", ln["id"], d, stop), url_of("timetable", ln["id"], d, stop))
                if tt is not None:
                    answers["timetables"][(ln["id"], d, stop)] = tt
    for ln in answers["lines"]:
        lid, mode = ln["id"], ln.get("modeName")
        if mode not in PLANNED_MODES or any(trips_of(t) for k, t in answers["timetables"].items() if k[0] == lid):
            continue

        def plan(a: str, b: str, day: str, hour: str, lid=lid, mode=mode) -> None:
            for week in WEEKS_ASKED if day in ("saturday", "sunday") else (0,):
                ans = get(_name("plan", lid, a, b, day, hour, *([f"week{week}" if week > 0 else "before"] if week else [])), plan_url(a, b, mode, days[day] + dt.timedelta(days=7 * week), hour))
                if ans is None:
                    return
                _keep(answers["plans"], (lid, a, b, day, hour), ans)
                if len(rides(ans, lid)) > 1:      # one train gives no headway
                    return
        runs = runs_of(_seqs(answers, lid))
        for a, b in pairs_of(runs):
            plan(a, b, *MIDDAY)
        for a, b in unknown(runs, steps_of(lid, runs, answers["plans"])):      # the stretches no train from the first stop covers, each by itself
            plan(a, b, *MIDDAY)
        for r in runs:
            a = asked_from(r, _others(answers, lid))
            for day, hour in [("weekday", h) for h in PARTS_OF_DAY] + [("saturday", WEEKEND_ASKED), ("sunday", WEEKEND_ASKED)]:
                plan(a, r[-1], day, hour)
    return {"answers": answers, "asked": asked, "left": left}


def _keep(plans: dict, key: tuple, answer: dict) -> None:
    """Of the answers to one question asked for several weeks, the one with the most trains."""
    if key not in plans or len(rides(answer, key[0])) > len(rides(plans[key], key[0])):
        plans[key] = answer


def read_raw(raw_dir: Path) -> dict:
    """The answers a fetch kept."""
    answers: dict = {"lines": [], "sequences": {}, "timetables": {}, "plans": {}}
    for p in sorted(Path(raw_dir).glob("*.json")):
        obj = json.loads(p.read_text(encoding="utf-8"))
        kind, *parts = p.stem.split("_")
        if kind == "lines":
            answers["lines"] += obj
        elif kind == "sequence" and len(parts) == 2:
            answers["sequences"][tuple(parts)] = obj
        elif kind == "timetable" and len(parts) == 3:
            answers["timetables"][tuple(parts)] = obj
        elif kind == "plan" and len(parts) in (5, 6):      # the sixth part: asked again for a later week
            _keep(answers["plans"], tuple(parts[:5]), obj)
    return answers


def record(out: Path, rep: dict) -> Path:
    """The record isochrone.py and the credits read: the library entry the feed came from."""
    import ref_fetch as rf
    e = rf.find_entry(ENTRY)
    rec = {"request_version": 1, "entry": ENTRY, "request": "gtfs", "answer": "file", "path": str(out), "derived_by": "tfl_feed",
           "retrieved_at": os.environ.get("GMAP_FIXED_DATE") or dt.date.today().isoformat(),
           "attribution": (e.get("license") or {}).get("attribution_text"), **{k: v for k, v in rep.items() if k != "path"}}
    p = out.with_suffix(".json")
    p.write_text(json.dumps(rec, indent=2), encoding="utf-8")
    return p


def make(out: Path, modes=MODES, raw_dir: Path | None = None, *, budget_s: float | None = None, http=None, auth=None) -> dict:
    """Fetch what is missing, then build: {"ok": False, "left": n} while the time budget stops it before the last answer."""
    raw_dir = raw_dir or out.parent / f"{out.stem}-answers"
    got = fetch(raw_dir, modes, http=http, auth=auth, budget_s=budget_s)
    if got["left"]:
        return {"ok": False, "asked": got["asked"], "left": got["left"], "answers": str(raw_dir),
                "next": "run the same command again: it goes on from the answers it kept"}
    rep = build(got["answers"], out)
    return {"ok": True, "asked": got["asked"], **rep, "record": str(record(out, rep))}


def _auth():
    """The person's optional app_key, when one is registered; the API answers without."""
    import credentials as cr
    import ref_fetch as rf
    b = cr.entry_block(rf.find_entry(ENTRY))
    try:
        return cr.resolve(f"cred:{b['name']}", store=cr.Store(), host=b["host"], block=b) if cr.Store().get(b["name"]) else None
    except Exception:  # noqa: BLE001 - no credential folder on this machine: the request goes without a key
        return None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("op", choices=("plan", "fetch", "build"))
    ap.add_argument("--modes", default=",".join(MODES))
    ap.add_argument("--answers", type=Path)
    ap.add_argument("--out", type=Path)
    ap.add_argument("--time-budget-s", type=float)
    a = ap.parse_args(argv)
    modes = tuple(m.strip() for m in a.modes.split(",") if m.strip())
    if bad := [m for m in modes if m not in MODES]:
        ap.error(f"no timetable feed for {', '.join(bad)}: the modes are {', '.join(MODES)}")
    if a.op != "plan" and not a.out:
        ap.error("--out feed.zip")
    try:
        if a.op == "plan":
            res = {"ok": True, "send": [url_of("lines", modes=modes), url_of("sequence", "{line}", "{direction}"), url_of("timetable", "{line}", "{direction}", "{first stop}")],
                   "host": "api.tfl.gov.uk", "about": "one request a line and direction, then one a terminus: about 150 for all five modes; the Elizabeth line and the Overground add about 300 of the journey planner; 12 minutes in all"}
        elif a.op == "build":
            if not a.answers:
                ap.error("--answers DIR")
            rep = build(read_raw(a.answers), a.out)
            res = {"ok": True, **rep, "record": str(record(a.out, rep))}
        else:
            res = make(a.out, modes, a.answers, budget_s=a.time_budget_s, auth=_auth())
    except FeedError as ex:
        print(json.dumps({"ok": False, "rule": "MAP-SVC-013", "message": str(ex)}, indent=2))
        return ex.code
    print(json.dumps(res, indent=2))
    return gc.EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
