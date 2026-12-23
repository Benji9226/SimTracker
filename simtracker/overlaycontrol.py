"""The dashboard's side of the overlays: starting and stopping their windows, and telling them which lap to compare with.

Each overlay (overlay.py) is a separate process. The sectors overlay asks here for its reference lap, and hands back where the track's sector lines are."""
from __future__ import annotations

import atexit
import os
import subprocess
import sys
import threading
from pathlib import Path

from simtracker import api, rivals, sessiondata, settings
from simtracker.analysis.laps import fmt_time, lap_summary
from simtracker.paths import FROZEN
from simtracker.storage.profiles import slug

KINDS = ("pedals", "delta", "sectors")
_windows: dict[str, subprocess.Popen] = {}        # kind -> the process of that overlay window
_lock = threading.Lock()                          # one click at a time, so a double click never opens two


# ------------------------------------------------------------------ the windows
def running() -> dict:
    return {k: k in _windows and _windows[k].poll() is None for k in KINDS}


def switch(kind: str, action: str, port: int) -> dict:
    """Start or stop one overlay window. Returns which are running now."""
    with _lock:
        on = running().get(kind)
        if action == "start" and on is False:
            program = [sys.executable] if FROZEN else [sys.executable, str(Path(__file__).resolve().parent.parent / "dashboard.py")]
            _windows[kind] = subprocess.Popen([*program, "--overlay", kind, "--parent", str(os.getpid()), "--port", str(port)],      # it closes itself when this program closes
                                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        elif action == "stop" and on:
            _stop(kind)
        return running()


def _stop(kind: str) -> None:
    _windows[kind].terminate()
    try:
        _windows[kind].wait(timeout=1.0)          # so the answer already says it is gone
    except subprocess.TimeoutExpired:
        pass


@atexit.register
def _stop_all() -> None:
    for kind, on in running().items():
        if on:
            _stop(kind)


# ------------------------------------------------------------------ the reference lap
def _for_overlay(label: str, lap_time: float, dist, time) -> dict:
    """A lap as the overlay needs it: its time at every distance."""
    return {"label": label, "lap_time": lap_time, "length_m": float(dist[-1]), "dist": [round(float(x), 2) for x in dist], "time": [round(float(x), 4) for x in time]}


def _lines_key(track: str, length: float) -> str:
    return f"{slug(track)}|{round(length)}"


def _is_track(picked: dict, track: str, length: float) -> bool:
    """Was the picked lap driven on the track the game is on? The game's live name can be the circuit, the layout, or a part of either."""
    want = slug(track)
    names = {slug(n) for n in (picked.get("layout"), picked.get("track"), f"{picked.get('track')} {picked.get('layout')}") if n}
    return any(want in n or n in want for n in names) and (length <= 0 or abs(float(picked["ref"]["length_m"]) / length - 1) < 0.05)


def reference(track: str, car_class: str, length: float, known: str = "") -> dict:
    """Which lap the sectors overlay compares with, for the track and car the game is on: the lap picked in the dashboard when it is for this track,
    otherwise your best lap on this track in this class. Also the sector lines remembered for the track.

    Every answer carries a `token` that names the lap chosen. The overlay asks again every couple of seconds and passes the token it has (`known`): when
    nothing changed, the answer is just {"same": true}, so a lap picked in the dashboard is taken over within a moment without sending the lap again."""
    cfg = settings.load()
    picked = cfg.get("overlay_ref")
    ref, note, token = None, "", "none"
    if track and picked and picked.get("ref") and _is_track(picked, track, length):
        ref, token = picked["ref"], picked.get("token", "picked")
    elif best := rivals.find_reference(track, car_class):
        ref = _for_overlay("BEST " + fmt_time(best["lap_time"]), best["lap_time"], best["dist"], best["time"])
        token = f"best:{best['lap_time']}"
    else:
        note = f"nothing saved for {track or 'this track'}"
    if known and known == token:
        return {"same": True, "token": known}
    return {"ref": ref, "lines": (cfg.get("sector_lines") or {}).get(_lines_key(track, length)), "note": note, "token": token}


def remember_lines(track: str, length: float, lines: list) -> dict:
    """Remember where the two sector lines of a track are (as fractions of the lap), learned by the sectors overlay."""
    if len(lines) != 2 or not all(isinstance(x, (int, float)) and 0 < x < 1 for x in lines) or not track:
        raise ValueError("bad sector lines")
    settings.save({"sector_lines": {**(settings.load().get("sector_lines") or {}), _lines_key(track, length): [round(float(x), 5) for x in lines]}})
    return {"ok": True}


def pick(name: str, target: str) -> dict:
    """The lap picked with a Ref circle on the Compare laps page also becomes the lap the sectors overlay compares with. `target` is a lap of this session
    (its number) or "saved:<id>" (your best, a saved lap, a friend's or a rival's). The lap's distance-and-time data is stored with the choice, so it
    keeps working after the session's telemetry has been cleaned up."""
    about = sessiondata.info(name)
    if target.startswith("saved:"):
        meta, grid = api.saved_lap(about, target)
        lap_time = float(meta["lap_time"])
        who = (meta.get("driver") or "FRIEND") if meta["kind"] == "friend" else "BEST" if meta["kind"] == "best" else "SAVED"
    else:
        lap, df = int(target), sessiondata.laps(name)
        summary = lap_summary(df)
        sessiondata.check_full_lap(summary, lap, "be used as a reference")
        grid, lap_time, who = sessiondata.lap_grid(df, summary, lap), float(summary.loc[lap, "lap_time"]), f"LAP {lap}"
    label = f"{who} {fmt_time(lap_time)}"
    settings.save({"overlay_ref": {"track": about.get("track"), "layout": about.get("layout"),
                                   "ref": _for_overlay(label, lap_time, grid["dist"].to_numpy(), grid["time"].to_numpy()),
                                   "token": f"picked:{label}:{about.get('track')}:{about.get('layout')}:{target}"}})
    return picked_label(name)


def picked_label(name: str) -> dict:
    """The label of the picked lap when it belongs to the track of this session, else None."""
    picked = settings.load().get("overlay_ref") or {}
    here = sessiondata.info(name)
    same = picked.get("ref") and all(picked.get(k) == here.get(k) for k in ("track", "layout"))
    return {"label": picked["ref"]["label"] if same else None}
