"""The dashboard's side of the overlays and the spotter: starting and stopping their windows, and telling them which lap to compare with.

Each overlay (overlay.py) is a separate process. The sectors overlay asks here for its reference lap, and hands back where the track's sector lines are."""
from __future__ import annotations

import atexit
import os
import subprocess
import sys
import threading
from pathlib import Path

from simtracker import api, rivals, sessiondata, settings, spotter
from simtracker.analysis.laps import fmt_time, lap_summary
from simtracker.paths import FROZEN
from simtracker.storage.profiles import slug

KINDS = ("pedals", "delta", "sectors", "spotter")          # the spotter is a voice, not a window, but it is switched on and off in the same way
_windows: dict[str, subprocess.Popen] = {}        # kind -> the process of that overlay window
_picked: dict | None = None                       # the lap picked with a Ref circle. Not kept on disk: SimTracker always starts with your own best lap
_lock = threading.Lock()                          # one click at a time, so a double click never opens two


# ------------------------------------------------------------------ the windows
def running() -> dict:
    """Which are on, and "problem": why the spotter stopped by itself (or None)."""
    voiceless = "spotter" in _windows and _windows["spotter"].poll() == spotter.NO_VOICE
    return {**_on(), "problem": "The spotter needs a Windows voice, and Windows could not make one on this computer." if voiceless else None}


def _on() -> dict:
    return {k: k in _windows and _windows[k].poll() is None for k in KINDS}


def switch(kind: str, action: str, port: int) -> dict:
    """Start or stop one overlay window. Returns which are running now."""
    with _lock:
        on = _on().get(kind)
        if kind == "spotter" and action in ("start", "stop"):
            settings.save({"spotter": action == "start"})          # remembered: next time SimTracker starts it as you left it
        if action == "start" and on is False:
            program = [sys.executable] if FROZEN else [sys.executable, str(Path(__file__).resolve().parent.parent / "dashboard.py")]
            _windows[kind] = subprocess.Popen([*program, *(["--spotter"] if kind == "spotter" else ["--overlay", kind]), "--parent", str(os.getpid()), "--port", str(port)],      # it closes itself when this program closes
                                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        elif action == "stop" and on:
            _stop(kind)
        return running()


def start_remembered(port: int) -> None:
    """When SimTracker starts: the spotter, if you left it on."""
    if settings.load().get("spotter") is True:
        switch("spotter", "start", port)


def _stop(kind: str) -> None:
    _windows[kind].terminate()
    try:
        _windows[kind].wait(timeout=1.0)          # so the answer already says it is gone
    except subprocess.TimeoutExpired:
        pass


@atexit.register
def _stop_all() -> None:
    for kind, on in _on().items():
        if on:
            _stop(kind)


# ------------------------------------------------------------------ the reference lap
def _for_overlay(label: str, lap_time: float, dist, time) -> dict:
    """A lap as the overlay needs it: its time at every distance."""
    return {"label": label, "lap_time": lap_time, "length_m": float(dist[-1]), "dist": [round(float(x), 2) for x in dist], "time": [round(float(x), 4) for x in time]}


def _lines_key(track: str, length: float) -> str:
    return f"{slug(track)}|{round(length)}"


def reference(track: str, car_class: str, length: float, known: str = "") -> dict:
    """Which lap the sectors overlay compares with, for the track and car the game is on: your own best lap on this layout in this class, unless you
    picked another lap for it in the dashboard. Also the sector lines remembered for the track.

    Every answer carries a `token` that names the lap chosen. The overlay asks again every couple of seconds and passes the token it has (`known`): when
    nothing changed, the answer is just {"same": true}, so a lap picked in the dashboard is taken over within a moment without sending the lap again."""
    picked = _picked
    ref, note, token = None, "", "none"
    if track and picked and rivals.same_track(picked, track, length) and rivals.same_class(picked["car_class"], car_class):
        ref, token = picked["ref"], picked["token"]
    elif best := rivals.find_reference(track, car_class, length):
        ref = _for_overlay("BEST " + fmt_time(best["lap_time"]), best["lap_time"], best["dist"], best["time"])
        token = f"best:{best['lap_time']}"
    else:
        note = f"nothing saved for {track or 'this track'}"
    if known and known == token:
        return {"same": True, "token": known}
    return {"ref": ref, "lines": (settings.load().get("sector_lines") or {}).get(_lines_key(track, length)), "note": note, "token": token}


def remember_lines(track: str, length: float, lines: list) -> dict:
    """Remember where the two sector lines of a track are (as fractions of the lap), learned by the sectors overlay."""
    if len(lines) != 2 or not all(isinstance(x, (int, float)) and 0 < x < 1 for x in lines) or not track:
        raise ValueError("bad sector lines")
    settings.save({"sector_lines": {**(settings.load().get("sector_lines") or {}), _lines_key(track, length): [round(float(x), 5) for x in lines]}})
    return {"ok": True}


def pick(name: str, target: str) -> dict:
    """The lap picked with a Ref circle on the Compare laps page also becomes the lap the sectors overlay compares with. `target` is a lap of this session
    (its number) or "saved:<id>" (your best, a saved lap, a friend's or a rival's). It counts for the layout and car class of this session, until SimTracker is closed."""
    global _picked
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
    ref = _for_overlay(label, lap_time, grid["dist"].to_numpy(), grid["time"].to_numpy())
    _picked = {"track": about.get("track"), "layout": about.get("layout"), "car_class": about.get("car_class") or "", "length_m": ref["length_m"], "ref": ref,
               "token": f"picked:{label}:{about.get('layout')}:{about.get('car_class')}:{name}:{target}"}
    return picked_label(name)


def picked_label(name: str) -> dict:
    """The label of the picked lap when it belongs to the layout and car class of this session, else None."""
    here = sessiondata.info(name)
    same = _picked and all(_picked[k] == (here.get(k) or "") for k in ("track", "layout", "car_class"))
    return {"label": _picked["ref"]["label"] if same else None}
