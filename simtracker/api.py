"""What the pages ask for: one function per question, each returning plain data that server.py sends as JSON.

`name` is always the session on screen (see sessiondata.py). A ValueError is a message for the user."""
from __future__ import annotations

import json
import re

import numpy as np
import pandas as pd

from simtracker import catalog, jsonfile, rivals, sessiondata
from simtracker.analysis import setup_report
from simtracker.analysis.consistency import turn_stats
from simtracker.analysis.corners import corner_report
from simtracker.analysis.edges import track_edges
from simtracker.analysis.laps import fmt_time, lap_on_grid, lap_summary
from simtracker.analysis.layout import MAX_RMS, lap_xy, match_to_map, outline_from_lap
from simtracker.paths import MAPS_DIR
from simtracker.storage import profiles, saved_laps, surface
from simtracker.telemetry.info import car_model
from simtracker.telemetry.sessions import facts, groups, recorded_at


# ------------------------------------------------------------------ the list of sessions
def _session_bytes(g: dict) -> int:
    total = 0
    for path in sessiondata.files(g):
        try:
            total += path.stat().st_size
        except OSError:
            pass
    return total


def session_label(g: dict) -> str:
    """A readable name for a session: "Tue 18 Nov 20:28 · Le Mans · Practice · McLaren 720S LMGT3 Evo · 2 runs".

    Built from what the file itself says (track, session type, car, when it started, in your own time zone).
    Falls back to the file name for a file that can't be read."""
    if not g["facts"]:
        return g["label"]
    track, _layout, car, kind = g["facts"]["who"]
    started = recorded_at(g["first"]["recorded"], g["id"])
    return " · ".join(part for part in (
        f"{started:%a} {started.day} {started:%b} {started:%H:%M}" if started else "",
        catalog.short_name(track) if track else "",
        kind,
        (car_model(str(sessiondata.files(g)[-1]), car) or car) if car else "",
        f"{g['runs']} runs" if g["runs"] > 1 else "") if part)


def sessions(everything: bool = False) -> list[dict]:
    """Sessions, newest first. The picker shows the newest 50; the "Manage sessions" window asks for all of them."""
    gs = groups(sessiondata.FOLDER)
    return [{"name": g["id"], "label": session_label(g), "mtime": g["mtime"], "runs": g["runs"], "bytes": _session_bytes(g)}
            for g in (gs if everything else gs[:50])]


def info(name: str) -> dict:
    return {"info": sessiondata.info(name)}


# ------------------------------------------------------------------ the laps of a session
def _keep_best(name: str, df: pd.DataFrame, summary: pd.DataFrame) -> dict:
    """Keep your personal best for this track and car up to date (see saved_laps). Only laps that count."""
    about = sessiondata.info(name)
    clean = summary[summary["complete"]]
    if not about.get("track") or not (about.get("car_model") or about.get("car")):
        return {"updated": False}
    g = sessiondata.group(name)
    here = g["id"]
    best = next((r for r in saved_laps.list_saved(about) if r["kind"] == "best"), None)
    if best and best["session"] == here and best["lap"] not in clean.index:
        saved_laps.discard_best(about)                      # saved from a lap that does not count (e.g. track limits)
        best = None
    if clean.empty:
        return {"updated": False}
    lap = int(clean["lap_time"].idxmin())
    lap_time = float(clean.loc[lap, "lap_time"])
    if best and best["session"] == here and best["lap"] == lap:
        if abs(best["lap_time"] - lap_time) > 0.0005 or not (best["has_gear"] and best["has_line"] and best["has_setup"]):       # same lap: add what is missing
            saved_laps.refresh_best(about, here, lap, lap_time, sessiondata.lap_grid(df, summary, lap), sessiondata.lap_setup(g, lap_time))
        return {"updated": False, "lap_time": lap_time}
    if best and lap_time >= best["lap_time"] - 0.0005:       # nothing faster: skip the resampling
        return {"updated": False, "lap_time": best["lap_time"]}
    result = saved_laps.update_best(about, here, lap, lap_time, sessiondata.lap_grid(df, summary, lap), sessiondata.lap_setup(g, lap_time))
    if result["updated"]:
        try:
            rivals.prune(about, lap_time)                   # rivals only count while they are faster than your best
        except Exception:
            pass
    return result


def laps(name: str) -> dict:
    df = sessiondata.laps(name)
    s = lap_summary(df)
    try:
        surface.update(sessiondata.info(name), sessiondata.group(name)["id"], df, s)      # what this session's laps show of the track
    except Exception:
        pass                                                                              # never let this stop the laps from loading
    pb = _keep_best(name, df, s)
    try:
        rivals.resolve_pending()                            # rival laps that waited for your best lap on this track
    except Exception:
        pass
    clean = s[s["complete"]].sort_values("lap_time", kind="stable").index
    return {"laps": [{"lap": int(i), "time": r.lap_time, "complete": bool(r.complete), "reason": r.reason, "comparable": bool(r.length_ok)} for i, r in s.iterrows()],
            "ref": int(clean[0]) if len(clean) else None, "pb": pb}


def turns(name: str, include_saved: bool = True) -> dict:
    """Consistency per turn. Saved laps from other sessions count as extra passes; this session's own
    saved laps are skipped, because those laps are already part of the session."""
    about = sessiondata.info(name)
    saved = []
    if include_saved:
        here = sessiondata.group(name)["id"]
        for meta in saved_laps.list_saved(about):
            if meta["kind"] in ("best", "pinned") and meta.get("session") != here:
                loaded = saved_laps.load_grid(about, meta["id"])
                if loaded:
                    saved.append(loaded)
    r = turn_stats(sessiondata.laps(name), sessiondata.zones_for(name), saved)
    if not r:
        return {"error": "Need at least one complete, clean lap (no pit visit)."}
    r["track_check"] = profiles.track_check(about)          # (the profile exists once turn_stats has run)
    return r


def rename_turn(name: str, number: int, new_name: str) -> dict:
    if not profiles.rename_turn(sessiondata.info(name), number, new_name):
        raise ValueError("No such turn.")
    return {"ok": True}


# ------------------------------------------------------------------ comparing two laps
_TRACE = ("speed", "throttle", "brake", "steer", "gear", "time")      # what the charts draw (and, with time, what the track view plays back)
_LINE = ("x", "y", "lateral", "edge")                           # the racing line (metres), for the track view


def _numbers(values, digits: int = 4) -> list:
    return [None if not np.isfinite(v) else round(float(v), digits) for v in np.asarray(values, float)]


def _lap_data(lap: pd.DataFrame) -> dict:
    return {**{c: _numbers(lap[c]) for c in _TRACE if c in lap}, **{c: _numbers(lap[c], 2) for c in _LINE if c in lap}}


def _align(grid: pd.DataFrame, dist: np.ndarray) -> pd.DataFrame:
    """A saved lap resampled onto the distance points of another lap (the laps may differ a little in measured length)."""
    own = grid["dist"].to_numpy(float)
    at = dist * (own[-1] / dist[-1])
    return pd.DataFrame({"dist": dist, **{c: np.interp(at, own, grid[c].to_numpy(float)) for c in grid.columns if c != "dist"}})


def _sectors(about: dict, ref: pd.DataFrame, other: pd.DataFrame) -> list | None:
    """Time in each of the three sectors for both laps, using the sector lines found from the rival laps recorded on this track."""
    lines = [[m / rec["length_m"] for m in rec["sector_m"]] for rec in saved_laps.rival_records(about) if rec.get("sector_m") and rec.get("length_m")]
    if not lines:
        return None
    end = float(ref["dist"].iloc[-1])
    cuts = [0.0, *(np.median(np.array(lines), axis=0) * end), end]
    times = [np.diff(np.interp(cuts, lap["dist"].to_numpy(float), lap["time"].to_numpy(float))) for lap in (ref, other)]
    return [{"n": n, "ref": round(float(r), 3), "other": round(float(o), 3), "diff": round(float(o - r), 3)} for n, (r, o) in enumerate(zip(*times), 1)]


def compare(name: str, ref: str, other: str) -> dict:
    """Compare the lap `other` with `ref`. Each is a lap number of this session or "saved:<id>" (your best, a lap you saved, a friend's or a rival's)."""
    df, about = sessiondata.laps(name), sessiondata.info(name)
    summary = lap_summary(df)
    for item in (ref, other):
        if not item.startswith("saved:"):
            sessiondata.check_full_lap(summary, int(item), "be compared")
    ref_lap = saved_lap(about, ref)[1] if ref.startswith("saved:") else sessiondata.lap_grid(df, summary, int(ref))
    dist = ref_lap["dist"].to_numpy(float)
    length = float(dist[-1])
    other_lap = _align(saved_lap(about, other)[1], dist) if other.startswith("saved:") else lap_on_grid(df, int(other), length, len(dist))
    delta = other_lap["time"] - ref_lap["time"]
    single = ref == other and not ref.startswith("saved:")       # one lap on its own, nothing to compare against
    return {
        "dist": _numbers(dist),
        "delta": _numbers(delta),
        "ref": _lap_data(ref_lap),
        "other": _lap_data(other_lap),
        "single": single,
        "final_delta": round(float(delta.iloc[-1]), 3),
        "corners": corner_report(ref_lap, other_lap, delta, sessiondata.zones_for(name)(ref_lap, length)),
        "sectors": None if single else _sectors(about, ref_lap, other_lap),
    }


# ------------------------------------------------------------------ the track
def _map_dot(xy: np.ndarray | None, length: float, shapes: list) -> dict | None:
    """Where each metre of the lap is on the map (so the page can show a dot), or None when that can't be told
    (no GPS in the file, a map drawn as a filled band, or a poor fit)."""
    if len(shapes) != 1 or shapes[0]["kind"] != "stroke" or len(shapes[0]["rings"]) != 1:
        return None
    found = match_to_map(xy, np.array(shapes[0]["rings"][0], float))
    if not found or found["rms"] > MAX_RMS:
        return None
    return {"length": round(length, 1), "rms": round(found["rms"], 4), "points": [_numbers(p) for p in found["points"]]}


def _gps_map(xy: np.ndarray | None, length: float, about: dict) -> dict | None:
    """A drawing made from the lap's own GPS positions, for a layout that has no drawing in data/track_maps
    (for example the short Sebring School Circuit). The dot then follows the lap exactly."""
    if xy is None:
        return None
    pts = [_numbers(p) for p in outline_from_lap(xy)]
    return {"slug": "gps", "title": about.get("layout") or about.get("track") or "Track", "author": "the game's own GPS positions",
            "shapes": [{"kind": "stroke", "rings": [pts]}], "dot": {"length": round(length, 1), "rms": 0.0, "points": pts}}


def track_map(name: str) -> dict:
    """The drawing of this session's track layout (from data/track_maps), or {"map": None}.

    The circuit comes from the session's track name and lap length, via the catalog (so a short layout
    of a circuit does not get the full circuit's drawing)."""
    about, df = sessiondata.info(name), sessiondata.laps(name)
    s = lap_summary(df)
    clean = s[s["complete"]]
    if clean.empty:
        return {"map": None}
    lap = int(clean["lap_time"].idxmin())
    length = float(s.loc[lap, "length_m"])
    entry = catalog.find(about.get("track", ""), float(clean["length_m"].median()))
    slug = (entry or {}).get("map")
    drawing = jsonfile.read(MAPS_DIR / f"{slug}.json") if slug and re.fullmatch(r"[a-z0-9]+", slug) else None
    if drawing:
        drawing["dot"] = _map_dot(lap_xy(df, lap, length), length, drawing.get("shapes") or [])
        if drawing["dot"]:
            return {"map": drawing}
    # no drawing for this layout, or the lap does not fit it: draw the layout from the lap itself
    return {"map": _gps_map(lap_xy(df, lap, length, n=400), length, about) or drawing}


def edges(name: str) -> dict:
    """The two edges of the track in metres, from every lap driven here so far (see storage/surface.py and analysis/edges.py)."""
    df, about = sessiondata.laps(name), sessiondata.info(name)
    s = lap_summary(df)
    try:
        surface.update(about, sessiondata.group(name)["id"], df, s)
        known = surface.edges(about)
    except Exception:
        known = None
    return {"edges": known or track_edges(df, s)}


# ------------------------------------------------------------------ saved laps
def saved_lap(about: dict, item: str) -> tuple[dict, pd.DataFrame]:
    """(details, lap on its distance grid) for "saved:<id>"."""
    loaded = saved_laps.load_grid(about, item.removeprefix("saved:"))
    if not loaded:
        raise ValueError("That saved lap no longer exists.")
    return loaded


def saved(name: str) -> dict:
    return {"items": saved_laps.list_saved(sessiondata.info(name))}


def save_lap(name: str, lap: int) -> dict:
    df = sessiondata.laps(name)
    s = lap_summary(df)
    if lap not in s.index or not bool(s.loc[lap, "complete"]):
        raise ValueError("Only clean laps can be saved (a full lap without a pit visit).")
    g, lap_time = sessiondata.group(name), float(s.loc[lap, "lap_time"])
    kept = saved_laps.pin(sessiondata.info(name), g["id"], lap, lap_time, sessiondata.lap_grid(df, s, lap), sessiondata.lap_setup(g, lap_time))
    return {"saved": kept, **saved(name)}


def delete_saved(name: str, rec_id: str) -> dict:
    if not saved_laps.delete(sessiondata.info(name), rec_id):
        raise ValueError("Could not delete that lap. (Only laps you saved yourself can be deleted.)")
    return saved(name)


def export_lap(name: str, lap: str | None, rec_id: str | None, driver: str) -> tuple[bytes, str]:
    """A lap as a small file to send to a friend: (file content, file name). Either a lap of this session
    (only laps that count) or one of your own saved laps."""
    about = sessiondata.info(name)
    if rec_id:
        data = saved_laps.export_saved(about, rec_id, driver)
        if not data:
            raise ValueError("That saved lap could not be found.")
    else:
        df = sessiondata.laps(name)
        s = lap_summary(df)
        n = int(lap)
        if n not in s.index or not bool(s.loc[n, "complete"]):
            raise ValueError("Only laps that count can be shared.")
        data = saved_laps.export_grid(about, float(s.loc[n, "lap_time"]), sessiondata.lap_grid(df, s, n), driver)
    parts = ["SimTracker", catalog.short_name(data["track"]), fmt_time(data["lap_time"]).replace(":", "-"), data["driver"]]
    file_name = re.sub(r"[^A-Za-z0-9._ -]+", "", " - ".join(p for p in parts if p)).strip()[:120] or "SimTracker lap"
    return json.dumps(data, separators=(",", ":")).encode("utf-8"), file_name + ".simlap"


def import_lap(name: str, data) -> dict:
    """Keep a lap file from a friend (see saved_laps.import_lap) and say whether it belongs to the track on screen."""
    meta = saved_laps.import_lap(data)
    return {"imported": meta, "same_track": profiles.track_key(sessiondata.info(name)) == profiles.track_key(meta), **saved(name)}


# ------------------------------------------------------------------ the Setup page
def _letter(n: int) -> str:
    """0 -> A ... 25 -> Z, 26 -> AA ..."""
    return (_letter(n // 26 - 1) if n >= 26 else "") + chr(65 + n % 26)


def setup(name: str, a: str | None = None, b: str | None = None) -> dict:
    """Setup report for the car and track of session `name`: every run (telemetry file) of that car on that track, what each showed,
    findings for the run on screen, and a comparison of two runs. Only your own laps are used (see analysis/setup_report.py)."""
    here = sessiondata.group(name)
    now = facts(sessiondata.files(here)[-1])
    if not now:
        raise ValueError("This session can't be read yet.")
    who = now["who"][:3]
    runs, skipped = [], 0
    for g in groups(sessiondata.FOLDER):
        for path in sessiondata.files(g):
            f = facts(path)
            if not f or f["who"][:3] != who:
                continue
            m = setup_report.run_metrics(path)
            if m and m["n_laps"] >= setup_report.MIN_LAPS:
                runs.append(m)
            else:
                skipped += 1
    if not runs:
        raise ValueError(f"Need at least {setup_report.MIN_LAPS} clean laps in one run of this car on this track.")
    runs.sort(key=lambda r: r["recorded"])
    same = {r["id"]: setup_report.setup_id(r["setup"]) for r in runs}
    letters: dict[str, str] = {}                     # runs with the same setup get the same letter
    for r in runs:
        letters.setdefault(same[r["id"]], _letter(len(letters)))
    by_id = {r["id"]: r for r in runs}
    shown = by_id.get(b) or next((r for r in reversed(runs) if r["id"] in here["files"]), runs[-1])
    earlier = [r for r in runs if r["recorded"] < shown["recorded"] and same[r["id"]] != same[shown["id"]]]
    base = by_id.get(a) or (earlier[-1] if earlier else None)
    turn_list = (profiles.load(sessiondata.info(name)) or {}).get("turns")
    rows = [{**{k: r[k] for k in ("id", "recorded", "n_laps", "best", "median", "tc_s_per_lap", "abs_pct")},
             "setup": letters[same[r["id"]]], "session": r["session_type"],
             "tc": setup_report.setting(r, "VM_TRACTIONCONTROLMAP"), "abs": setup_report.setting(r, "VM_ANTILOCKBRAKESYSTEMMAP")} for r in runs]
    return {"car": who[2], "track": who[0], "layout": who[1], "runs": rows, "skipped": skipped, "shown": shown["id"],
            "base": base["id"] if base else None, "findings": setup_report.findings(shown, turn_list),
            "detail": {k: shown.get(k) for k in ("tyre_inner_minus_outer", "tyre_temp", "pressure", "brake_temp_mean", "brake_temp_peak")},
            "compare": setup_report.compare(base, shown) if base else None}
