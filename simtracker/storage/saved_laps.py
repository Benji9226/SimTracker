"""Saved laps: your fastest laps, kept so you can compare against them on any later day.

For every track and car there is a folder, data/saved_laps/<track>/<car>/ , holding:

    best.json         your personal best. It is replaced automatically whenever you set a faster clean
                      lap. The lap it replaces is moved to history/ so nothing is ever lost.
    pin-....json      laps you saved yourself with the Save button. Kept until you delete them.

and, one level up, data/saved_laps/<track>/_friends/friend-....json : laps imported from a friend (see
export_lap / import_lap). They belong to the track, not to a car, so you can compare against a friend's lap
whatever car either of you drove.

A saved lap stores the lap on a distance grid (a point about every 5.8 m): elapsed time, speed,
throttle, brake and steering, which is all the comparison needs.

Your own laps (the personal best, earlier bests and laps you saved) also keep the SETUP the car was driven with, as plain values
("setup": {"WM_PRESSURE-W_FL": ["136 kPa", 0], ...}). So when the old telemetry is cleaned up, the best lap still
comes with the setup that made it. Only setup values are stored, never a name or an ID. Laps sent to a friend do not carry it.
"""
from __future__ import annotations

import hashlib
import math
import re
from datetime import datetime

import pandas as pd

from simtracker import jsonfile
from simtracker.paths import SAVED_DIR
from simtracker.storage.profiles import slug, track_key

_CHANNELS = ("dist", "time", "speed", "throttle", "brake", "steer", "gear", "x", "y", "lateral", "edge")   # gear, then the racing line, are missing on laps saved before they were added
_PIN_ID = re.compile(r"^pin-[a-z0-9-]+$")
_FRIEND_ID = re.compile(r"^friend-[a-f0-9]{10}$")
_META = ("id", "kind", "track", "layout", "car", "car_model", "car_class", "session", "lap", "lap_time",
         "length_m", "date", "saved_at", "driver", "rival")
FORMAT = "simtracker-lap"
HISTORY_KEEP = 10          # replaced personal bests kept per track and car; older ones are deleted


def car_key(info: dict) -> str:
    return slug(info.get("car_model") or info.get("car") or "")


def _dir(info: dict):
    return SAVED_DIR / track_key(info) / car_key(info)


def friends_dir(info: dict):
    return SAVED_DIR / track_key(info) / "_friends"


def _file(info: dict, rec_id: str):
    """Where the lap with this id is kept, or None when it is not an id of ours."""
    if _FRIEND_ID.match(rec_id):
        return friends_dir(info) / f"{rec_id}.json"
    if rec_id == "best" or _PIN_ID.match(rec_id):
        return _dir(info) / f"{rec_id}.json"
    return None


def _meta(rec: dict) -> dict:
    """What the pages get to know about a saved lap (everything but its data)."""
    return {k: rec[k] for k in _META if k in rec}


def rival_records(info: dict) -> list[dict]:
    """The laps of other drivers recorded from the game (see rivals.py) for this track, with their data (metadata + grid)."""
    recs = (jsonfile.read(p) for p in friends_dir(info).glob("friend-*.json"))
    return [r for r in recs if r and r.get("rival")]


def _to_history(path, name: str) -> None:
    """Move a personal best into history/ (kept, not deleted) and drop the oldest ones there."""
    folder = path.parent / "history"
    folder.mkdir(parents=True, exist_ok=True)
    path.replace(folder / name)
    for old in sorted(folder.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)[HISTORY_KEEP:]:
        try:
            old.unlink()
        except OSError:
            pass


def compact_setup(setup: dict | None) -> dict | None:
    """A setup (see setup/model.py) as small plain values: {key: [what the game shows, step number]}."""
    if not setup:
        return None
    out = {}
    for key, v in setup.items():
        if isinstance(v, dict) and v.get("text") is not None:
            out[str(key)[:60]] = [str(v["text"])[:60], v.get("index") if isinstance(v.get("index"), (int, float)) else None]
    return out or None


def _record(kind: str, rec_id: str, info: dict, session: str, lap: int, lap_time: float, grid: pd.DataFrame, setup: dict | None = None) -> dict:
    rec = {
        "id": rec_id, "kind": kind, "track": info.get("track", ""), "layout": info.get("layout", ""),
        "car": info.get("car", ""), "car_model": info.get("car_model", ""), "car_class": info.get("car_class", ""),
        "session": session, "lap": int(lap), "lap_time": round(float(lap_time), 3),
        "length_m": round(float(grid["dist"].iloc[-1]), 1), "date": info.get("recorded", ""),
        "saved_at": datetime.now().isoformat(timespec="seconds"),
        "grid": {c: [round(float(x), 3) for x in grid[c]] for c in _CHANNELS if c in grid},
    }
    packed = compact_setup(setup)
    if packed:
        rec["setup"] = packed
    return rec


def list_saved(info: dict) -> list[dict]:
    """Saved laps for this track and car (without the lap data): personal best first, then by lap time."""
    out = []
    for p in [*_dir(info).glob("*.json"), *friends_dir(info).glob("*.json")]:
        rec = jsonfile.read(p)
        if not rec or not all(rec.get(k) for k in ("id", "kind", "lap_time", "grid")):         # a damaged file must not hide the other laps
            continue
        out.append({**_meta(rec), "has_gear": "gear" in rec["grid"], "has_line": "x" in rec["grid"], "has_setup": bool(rec.get("setup"))})
    order = {"best": 0, "pinned": 1}
    return sorted(out, key=lambda r: (order.get(r["kind"], 2), r["lap_time"]))


def load_grid(info: dict, rec_id: str) -> tuple[dict, pd.DataFrame] | None:
    """(metadata, lap on its distance grid) for one saved lap, or None."""
    path = _file(info, rec_id)
    rec = jsonfile.read(path) if path else None
    return (_meta(rec), pd.DataFrame(rec["grid"])) if rec and rec.get("grid") else None


def update_best(info: dict, session: str, lap: int, lap_time: float, grid: pd.DataFrame, setup: dict | None = None) -> dict:
    """Save this lap as the personal best if it beats the stored one (or there is none)."""
    path = _file(info, "best")
    old = jsonfile.read(path)
    if old and lap_time >= old["lap_time"] - 0.0005:
        return {"updated": False, "lap_time": old["lap_time"]}
    if old:                                       # keep the lap being replaced
        stamp = re.sub(r"[^0-9]", "", old.get("saved_at", "")) or "old"
        _to_history(path, f"best-{old['lap_time']:.3f}s-{stamp}.json")
    jsonfile.write(path, _record("best", "best", info, session, lap, lap_time, grid, setup))
    return {"updated": True, "lap_time": round(float(lap_time), 3), "previous": old["lap_time"] if old else None}


def pin(info: dict, session: str, lap: int, lap_time: float, grid: pd.DataFrame, setup: dict | None = None) -> dict:
    """Save a lap yourself. Saving the same lap again just overwrites it."""
    rec_id = f"pin-{slug(session)}-lap{int(lap)}"[:120]
    rec = _record("pinned", rec_id, info, session, lap, lap_time, grid, setup)
    jsonfile.write(_file(info, rec_id), rec)
    return _meta(rec)


def delete(info: dict, rec_id: str) -> bool:
    """Delete a lap you saved yourself, or one imported from a friend. The personal best can't be deleted here (it is automatic)."""
    path = _file(info, rec_id)
    if not path or rec_id == "best" or not path.is_file():
        return False
    path.unlink()
    return True


def discard_best(info: dict) -> None:
    """Put the personal best aside, e.g. when that lap turns out not to count."""
    path = _file(info, "best")
    if path.is_file():
        _to_history(path, f"best-discarded-{datetime.now():%Y%m%d%H%M%S}.json")


def refresh_best(info: dict, session: str, lap: int, lap_time: float, grid: pd.DataFrame, setup: dict | None = None) -> None:
    """Rewrite the personal best for the same lap (e.g. with the game's exact lap time), without archiving it. A setup already stored is kept."""
    path = _file(info, "best")
    rec = _record("best", "best", info, session, lap, lap_time, grid, setup)
    if "setup" not in rec:
        kept = (jsonfile.read(path) or {}).get("setup")
        if kept:
            rec["setup"] = kept
    jsonfile.write(path, rec)


def best_files_without_setup():
    """(path, record without its grid) of every personal best (and earlier best) that has no setup yet (to fill in from the telemetry that is still there)."""
    out = []
    for path in [*SAVED_DIR.glob("*/*/best.json"), *SAVED_DIR.glob("*/*/history/best-*.json")] if SAVED_DIR.is_dir() else []:
        rec = jsonfile.read(path)
        if rec and not rec.get("setup"):
            out.append((path, _meta(rec)))
    return out


def add_setup(path, setup: dict) -> bool:
    """Write a setup into an existing saved lap file (used to fill in the setup of laps saved before setups were kept)."""
    rec, packed = jsonfile.read(path), compact_setup(setup)
    if not rec or not packed:
        return False
    rec["setup"] = packed
    jsonfile.write(path, rec)
    return True


# ------------------------------------------------------------------ sharing laps with a friend
_REQUIRED = ("dist", "time", "speed", "throttle", "brake", "steer")
_LINE = ("x", "y", "lateral", "edge")      # the racing line (optional: laps from older versions have none)
_MAX_POINTS = 5000
_UNSAFE = re.compile(r"[\x00-\x1f\x7f<>&\"'`]")


def _text(value, limit: int) -> str:
    """Text from a file we did not write: no control characters or markup, and not too long."""
    return _UNSAFE.sub("", str(value if value is not None else "")).strip()[:limit]


def export_lap(rec: dict, driver: str) -> dict:
    """The file content for sharing one lap. `rec` is a stored record (with its grid); nothing about your
    computer (file names, folders) goes into it."""
    return {
        "format": FORMAT, "version": 1, "driver": _text(driver, 40) or "Unknown driver",
        **{k: rec.get(k, "") for k in ("track", "layout", "car", "car_model", "car_class", "date")},
        "lap_time": rec["lap_time"], "length_m": rec["length_m"], "grid": rec["grid"],
    }


def export_grid(info: dict, lap_time: float, grid: pd.DataFrame, driver: str) -> dict:
    """Share a lap of a session: the lap on its distance grid, with the car and track it was driven in."""
    return export_lap(_record("export", "export", info, "", 0, lap_time, grid), driver)


def export_saved(info: dict, rec_id: str, driver: str) -> dict | None:
    """Share one of your own saved laps (your personal best, or a lap you saved)."""
    if rec_id != "best" and not _PIN_ID.match(rec_id):
        return None
    rec = jsonfile.read(_file(info, rec_id))
    return export_lap(rec, driver) if rec else None


def import_lap(data: object) -> dict:
    """Check a lap file from a friend, then keep it under data/saved_laps/<track>/_friends/.

    The file is untrusted: the format, every number and every text is checked, and the file name is made
    from a fingerprint of the lap (nothing in the file chooses where it is written). Importing the same lap
    twice just replaces it. Returns the lap's details; raises ValueError with a plain message if it is not valid."""
    if not isinstance(data, dict) or data.get("format") != FORMAT:
        raise ValueError("That is not a SimTracker lap file.")
    if data.get("version") != 1:
        raise ValueError("That lap file is from a newer version of SimTracker. Update SimTracker and try again.")
    grid = data.get("grid")
    if not isinstance(grid, dict) or any(c not in grid for c in _REQUIRED):
        raise ValueError("The lap file is incomplete.")
    clean: dict[str, list[float]] = {}
    n = None
    for c in (*_REQUIRED, "gear", *_LINE):
        if c not in grid:
            continue
        col = grid[c]
        if not isinstance(col, list) or not 100 <= len(col) <= _MAX_POINTS or (n is not None and len(col) != n):
            raise ValueError("The lap file's data is the wrong size.")
        n = len(col)
        try:
            vals = [round(float(x), 3) for x in col]
        except (TypeError, ValueError):
            raise ValueError("The lap file contains something that is not a number.") from None
        if not all(math.isfinite(v) for v in vals):
            raise ValueError("The lap file contains something that is not a number.")
        if c in _LINE and any(abs(v) > 5e6 for v in vals):
            raise ValueError("The lap file's racing line is not believable.")
        clean[c] = vals
    try:
        lap_time, length = round(float(data["lap_time"]), 3), round(float(data["length_m"]), 1)
    except (KeyError, TypeError, ValueError):
        raise ValueError("The lap file is missing its lap time or length.") from None
    if not (math.isfinite(lap_time) and math.isfinite(length) and 20 < lap_time < 1800 and 300 < length < 30000):
        raise ValueError("That lap's time or length is not believable.")
    d, t = clean["dist"], clean["time"]
    if any(b < a for a, b in zip(d, d[1:])) or any(b < a for a, b in zip(t, t[1:])) or abs(d[-1] - length) > 0.05 * length:
        raise ValueError("The lap file's data does not add up.")
    track, layout = _text(data.get("track"), 120), _text(data.get("layout"), 120)
    if not track:
        raise ValueError("The lap file does not say which track it is for.")
    info = {"track": track, "layout": layout}
    fingerprint = hashlib.sha1(f"{track}|{layout}|{lap_time}|{length}|{d[len(d) // 2]}|{t[len(t) // 2]}".encode()).hexdigest()[:10]
    rec_id = f"friend-{fingerprint}"
    rec = {
        "id": rec_id, "kind": "friend", "driver": _text(data.get("driver"), 40) or "Friend",
        "track": track, "layout": layout, "car": _text(data.get("car"), 120), "car_model": _text(data.get("car_model"), 120),
        "car_class": _text(data.get("car_class"), 40), "session": "", "lap": 0, "lap_time": lap_time, "length_m": length,
        "date": _text(data.get("date"), 40), "saved_at": datetime.now().isoformat(timespec="seconds"), "grid": clean,
    }
    jsonfile.write(_file(info, rec_id), rec)
    return _meta(rec)
