#!/usr/bin/env python3
"""trace_records: where map-trace reads the builds' records when they were made on another computer (5.22.0, run day 8 trace).

A map-trace run in the cloud read "layers not known" and found no outputs: the builds ran on the linked computer, so their files, their
provenance sidecars and the job records (.geo-mapping/jobs) were there, and the transcript's paths (C:\\claude\\...\\out\\x.svg) named
nothing in the cloud. `map_trace.py --records PATH` (repeatable) takes those records from a folder (the work folder, staged or copied) or
a bundle (a .zip, .tar or .tar.gz of it). A path the transcript names that is not on this machine is looked for there by its name and the
folders above it, and the trace says plainly where it looked and how many of the builds' files it found.

    rec = Records.open([folder_or_bundle, ...])
    rec.locate(path) -> Path | None          the file here (as named, or found by name under a records root)
    rec.locate_dir(path) -> Path | None      the folder here
    rec.job_doc(base) -> dict | None         the current job of the work folder `base` (base/.geo-mapping/jobs, or the records' own)
    rec.looked() -> {...}                    where it looked and what it found, for the report
Standard library only.
"""
from __future__ import annotations

import json
import re
import tarfile
import tempfile
import zipfile
from pathlib import Path

MAX_FILES = 200_000
SPLIT = re.compile(r"[\\/]+")


def parts_of(raw) -> list[str]:
    """A path's parts whatever machine wrote it (C:\\claude\\x\\out\\a.svg -> [C:, claude, x, out, a.svg])."""
    return [p for p in SPLIT.split(str(raw)) if p]


def _safe_extract(bundle: Path, dest: Path) -> None:
    """Unpack a bundle, never outside `dest` (no absolute paths, no ..)."""
    if zipfile.is_zipfile(bundle):
        with zipfile.ZipFile(bundle) as z:
            for m in z.infolist():
                ps = parts_of(m.filename)
                if not ps or ps[0] in ("..",) or ".." in ps or m.filename.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:", m.filename):
                    continue
                target = dest.joinpath(*ps)
                if m.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                with z.open(m) as src, open(target, "wb") as out:
                    out.write(src.read())
        return
    with tarfile.open(bundle) as t:
        for m in t.getmembers():
            ps = parts_of(m.name)
            if not ps or ".." in ps or m.name.startswith("/") or not (m.isfile() or m.isdir()):
                continue
            target = dest.joinpath(*ps)
            if m.isdir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            f = t.extractfile(m)
            if f is not None:
                target.write_bytes(f.read())


class Records:
    def __init__(self, roots: list[Path], given: list[str], notes: list[str]):
        self.roots = roots
        self.given = given
        self.notes = notes
        self._index: dict[str, list[Path]] | None = None
        self.found: list[str] = []
        self.missing: list[str] = []
        self.foreign: list[str] = []                      # the builds' working folders that are not on this machine
        self._tmp = []

    @classmethod
    def open(cls, paths) -> "Records":
        roots, given, notes, tmps = [], [], [], []
        for raw in paths or []:
            p = Path(str(raw)).expanduser()
            given.append(str(p))
            if p.is_dir():
                roots.append(p.resolve())
            elif p.is_file() and (zipfile.is_zipfile(p) or tarfile.is_tarfile(p)):
                td = tempfile.TemporaryDirectory(prefix="gm-trace-records-")
                tmps.append(td)
                try:
                    _safe_extract(p, Path(td.name))
                    roots.append(Path(td.name))
                    notes.append(f"{p.name}: unpacked to read")
                except (OSError, zipfile.BadZipFile, tarfile.TarError) as ex:
                    notes.append(f"{p.name}: could not be unpacked ({type(ex).__name__})")
            else:
                notes.append(f"{p}: not a folder or a bundle (.zip, .tar, .tar.gz) here")
        r = cls(roots, given, notes)
        r._tmp = tmps
        return r

    # ------------------------------------------------------------------------------------------------ finding files
    def index(self) -> dict[str, list[Path]]:
        if self._index is None:
            idx: dict[str, list[Path]] = {}
            n = 0
            for root in self.roots:
                for f in root.rglob("*"):
                    n += 1
                    if n > MAX_FILES:
                        break
                    idx.setdefault(f.name.lower(), []).append(f)
            self._index = idx
        return self._index

    def _best(self, raw, want_dir: bool) -> Path | None:
        ps = parts_of(raw)
        if not ps:
            return None
        cands = [c for c in self.index().get(ps[-1].lower(), []) if (c.is_dir() if want_dir else c.is_file())]
        if not cands:
            return None

        def tail_match(c: Path) -> int:
            cp = [x.lower() for x in c.parts]
            k = 0
            for a, b in zip(reversed([x.lower() for x in ps]), reversed(cp)):
                if a != b:
                    break
                k += 1
            return k
        return sorted(cands, key=lambda c: (-tail_match(c), len(c.parts)))[0]

    def locate(self, raw) -> Path | None:
        p = Path(str(raw))
        if p.is_file():
            return p
        if not self.roots:
            self._miss(raw)
            return None
        q = self._best(raw, want_dir=False)
        if q is None:
            self._miss(raw)
        elif str(q) not in self.found:
            self.found.append(str(q))
        return q

    def locate_dir(self, raw) -> Path | None:
        p = Path(str(raw))
        if p.is_dir():
            return p
        return self._best(raw, want_dir=True) if self.roots else None

    def _miss(self, raw) -> None:
        s = str(raw)
        if s not in self.missing:
            self.missing.append(s)

    # ------------------------------------------------------------------------------------------------ the job records
    def job_doc(self, base) -> dict | None:
        """The current job of the work folder `base`: its own .geo-mapping/jobs here, else the records' (the folder of that name, or the only
        one)."""
        cands = [Path(str(base))]
        d = self.locate_dir(base) if self.roots else None
        if d is not None:
            cands.append(d)
        jobs_dirs = [r for r in self.roots]
        for root in jobs_dirs:
            cands.append(root)
            cands += [c.parent.parent for c in root.rglob("current.txt") if c.parent.name == "jobs" and c.parent.parent.name == ".geo-mapping"][:20]
        name = parts_of(base)[-1].lower() if parts_of(base) else ""
        ordered = sorted(dict.fromkeys(cands), key=lambda c: (c != Path(str(base)), c.name.lower() != name))
        for c in ordered:
            try:
                jd = c / ".geo-mapping" / "jobs"
                jid = (jd / "current.txt").read_text(encoding="utf-8").strip()
                doc = json.loads((jd / jid / "job.json").read_text(encoding="utf-8"))
                doc["_jobs_dir"] = str(jd)
                return doc
            except (OSError, ValueError):
                continue
        return None

    def jobs_dirs(self) -> list[Path]:
        out = []
        for root in self.roots:
            for c in root.rglob("current.txt"):
                if c.parent.name == "jobs" and c.parent.parent.name == ".geo-mapping":
                    out.append(c.parent)
        return out

    def looked(self) -> dict:
        return {"records": self.given, "roots": [str(r) for r in self.roots], "notes": self.notes, "found_here": len(self.found),
                "not_here": len(self.missing), "not_here_examples": self.missing[:3], "foreign": self.foreign[:3]}


def where_line(lk: dict | None) -> str | None:
    """One plain line: where the trace looked for the builds' files and records, and what it found."""
    if not lk:
        return None
    miss = int(lk.get("not_here") or 0)
    if lk.get("records"):
        s = (f"Records   looked in {', '.join(lk['records'])}: {lk.get('found_here', 0)} build file(s) found there"
             + (f"; {miss} named in the transcript are in neither place (e.g. {lk['not_here_examples'][0]})" if miss else ""))
        return s + ("; " + "; ".join(lk["notes"]) if lk.get("notes") else "")
    if lk.get("foreign"):
        return (f"Records   looked on this machine only: the builds ran in {lk['foreign'][0]}, which is not here, so their files, provenance and job "
                "records are on that computer. Pass --records <the work folder, or a .zip of it> to read them")
    return None
