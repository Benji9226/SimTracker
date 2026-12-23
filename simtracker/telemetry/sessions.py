"""Group LMU telemetry files that belong to the same game session.

The game starts a new .duckdb every time you leave the garage, even inside one practice
session. Two files are the same session when they are for the same track, car and session
type AND the later one carries on where the earlier one stopped: its first lap number is the
earlier one's last lap (or the next), and the odometer (Total Dist) continues.

Runs that do not carry on (the game was restarted, or the session was left and joined again) are also put in
one session when they are from the same day (your own time zone) with the same track, layout, car and session
type, so a day of practice with a car on one track is one session. For those, `links` says which files carry
on from the one before (True) and which start over (False); the loader uses that to renumber the laps.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path

from simtracker.telemetry.filecache import FileCache
from simtracker.telemetry.loader import open_db


def _read_facts(path: Path) -> dict:
    with open_db(path) as con:
        meta = dict(con.execute("SELECT key, value FROM metadata").fetchall())
        laps = [r[0] for r in con.execute('SELECT value FROM "Lap" ORDER BY ts').fetchall()]
        d0, d1 = con.execute('SELECT min(value), max(value) FROM "Total Dist"').fetchone()
        t0 = con.execute('SELECT min(value) FROM "GPS Time"').fetchone()[0]
    return {"who": (meta.get("TrackName"), meta.get("TrackLayout"), meta.get("CarName"), meta.get("SessionType")),
            "recorded": meta.get("RecordingTime", path.name),
            "first_lap": int(laps[0]) if laps else None, "last_lap": int(laps[-1]) if laps else None, "dist0": d0, "dist1": d1, "t0": t0}


_facts = FileCache(_read_facts)


def facts(path: Path) -> dict | None:
    """Small fingerprint of one file: what was driven ("who"), when, and where its laps, distance and clock start and end. None if unreadable."""
    return _facts.get(path)


def _continues(a: dict, b: dict) -> bool:
    """Does file b carry on from file a?"""
    if a["who"] != b["who"] or None in (a["last_lap"], b["first_lap"], a["dist1"], b["dist0"], a["t0"], b["t0"]):
        return False
    return (b["first_lap"] in (a["last_lap"], a["last_lap"] + 1)
            and abs(b["dist0"] - a["dist1"]) < 200
            and b["t0"] >= a["t0"])


_RECORDED = re.compile(r"(\d{4})-(\d\d)-(\d\d)T(\d\d)_(\d\d)_(\d\d)Z")


def recorded_at(recorded: str | None, name: str) -> datetime | None:
    """When a run was recorded, in this computer's time zone: from the file's own data, or else from its name. None when neither says."""
    m = _RECORDED.search(recorded or "") or _RECORDED.search(name)
    return datetime(*map(int, m.groups()), tzinfo=timezone.utc).astimezone() if m else None


def _runs_that_continue(folder: Path) -> list[dict]:
    """The files, oldest first, with every file that carries on from an earlier one put in one group with it."""
    items = []
    for p in folder.glob("*.duckdb"):
        try:
            items.append((p, facts(p), p.stat().st_mtime))
        except OSError:
            continue
    items.sort(key=lambda x: x[1]["recorded"] if x[1] else x[0].name)
    out: list[dict] = []
    for p, f, mtime in items:
        before = next((g for g in reversed(out) if g["facts"] and _continues(g["facts"], f)), None) if f else None      # the most recent one first
        if before:
            before["files"].append(p.name)
            before["links"].append(True)                  # carries on from the file before it
            before["facts"] = f
            before["mtime"] = max(before["mtime"], mtime)
        else:
            out.append({"id": p.name, "files": [p.name], "links": [], "facts": f, "first": f, "mtime": mtime})
    return out


def groups(folder: Path) -> list[dict]:
    """Sessions, newest first: {"id" (its first file), "files" (oldest first), "links", "first" and "facts" (of its first
    and its last file), "label", "mtime", "runs"}."""
    by_day: dict[tuple, dict] = {}                        # same day, track, layout, car and session type: one session
    out: list[dict] = []
    for g in _runs_that_continue(folder):
        started = recorded_at(g["first"]["recorded"], g["id"]) if g["first"] else None
        key = (started.date(), g["facts"]["who"]) if started else None
        if key in by_day:
            day = by_day[key]
            day["files"] += g["files"]
            day["links"] += [False] + g["links"]          # a new start: laps and clock begin again
            day["facts"] = g["facts"]
            day["mtime"] = max(day["mtime"], g["mtime"])
            continue
        out.append(g)
        if key:
            by_day[key] = g
    for g in out:
        g["runs"] = len(g["files"])
        g["label"] = g["id"].replace(".duckdb", "").replace("_", " ") + (f"  ({g['runs']} runs)" if g["runs"] > 1 else "")
    out.sort(key=lambda g: g["mtime"], reverse=True)
    return out


def group_for(folder: Path, name: str) -> dict:
    """The group whose id (first file name) or any member file is `name`."""
    base = Path(name).name
    for g in groups(folder):
        if base == g["id"] or base in g["files"]:
            return g
    raise FileNotFoundError(name)
