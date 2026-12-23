"""The sessions in the game's Telemetry folder, as the dashboard uses them: which files belong to a session, its laps, its car and track, its setup.

A session is always asked for by name (the file name of one of its runs, as the page sends it); a name can never point outside the Telemetry folder.
The laps of the last session opened stay in memory, so the pages do not read the files again for every click."""
from __future__ import annotations

import threading
from pathlib import Path

import pandas as pd

from simtracker.analysis.laps import grid_points, lap_on_grid, lap_summary
from simtracker.setup import model as setup_model
from simtracker.storage import profiles
from simtracker.telemetry.filecache import FileCache
from simtracker.telemetry.info import car_model, read_info
from simtracker.telemetry.loader import load_lmu_files, open_db
from simtracker.telemetry.sessions import group_for

FOLDER: Path | None = None          # the Telemetry folder, found when the dashboard starts (see server.main)
_lock = threading.Lock()
_laps: dict[tuple, pd.DataFrame] = {}
_infos: dict[tuple, dict] = {}


def forget() -> None:
    """Drop what is kept in memory (before files are deleted)."""
    with _lock:
        _laps.clear()
        _infos.clear()


def group(name: str) -> dict:
    """The session `name`, as sessions.groups describes it (a session can be several runs)."""
    return group_for(FOLDER, name)


def files(g: dict) -> list[Path]:
    return [FOLDER / f for f in g["files"]]


def load_laps(g: dict) -> pd.DataFrame:
    """Every sample of every run of a session, straight from the files."""
    return load_lmu_files(files(g), g["links"])


def laps(name: str) -> pd.DataFrame:
    """The same, for the session on screen: kept in memory until its files change."""
    g = group(name)
    key = tuple((p.name, p.stat().st_mtime) for p in files(g))
    with _lock:
        if key not in _laps:
            _laps.clear()                # keep only one session in memory
            _laps[key] = load_laps(g)
        return _laps[key]


def info(name: str) -> dict:
    """Car, class, track, layout ... of the latest run (see telemetry/info.py)."""
    p = files(group(name))[-1]
    key = (p.name, p.stat().st_mtime)
    with _lock:
        if key not in _infos:
            _infos.clear()
            _infos[key] = read_info(str(p))["info"]
        d = _infos[key]
        if not d["car_model"]:           # the game's results file may be written after the session starts
            d["car_model"] = car_model(str(p), d["car"])
        return d


def zones_for(name: str):
    """Function giving the turns of this session's track (from its saved profile) for any lap grid."""
    about = info(name)
    return lambda ref, length: profiles.zones_for(about, ref, length)


def lap_grid(df: pd.DataFrame, summary: pd.DataFrame, lap: int) -> pd.DataFrame:
    length = float(summary.loc[lap, "length_m"])
    return lap_on_grid(df, lap, length, grid_points(length))


def check_full_lap(summary: pd.DataFrame, lap: int, cannot: str) -> None:
    """Any full-length lap can be compared, also out laps and laps that did not count; anything shorter can't."""
    if lap not in summary.index or not bool(summary.loc[lap, "length_ok"]):
        raise ValueError(f"Lap {lap} is not a full lap, so it can't {cannot}.")


# ---- the setup a lap was driven with ----
def _file_setup(path: Path) -> dict:
    with open_db(path) as con:
        row = con.execute("SELECT value FROM metadata WHERE key = 'CarSetup'").fetchone()
    return setup_model.from_telemetry(row[0] if row else "")


def _clean_lap_times(path: Path) -> list[float]:
    summary = lap_summary(load_lmu_files([path]))
    return [float(t) for t in summary[summary["complete"]]["lap_time"]]


_run_times = FileCache(_clean_lap_times)


def lap_setup(g: dict, lap_time: float) -> dict:
    """The setup of the run that contains a lap with this time. A session can hold several runs with different setups, so with
    more than one file the lap times of each run are compared; if none matches, the latest run's setup is used."""
    runs = files(g)
    try:
        if len(runs) > 1:
            for p in reversed(runs):
                if any(abs(t - lap_time) < 0.002 for t in _run_times.get(p) or []):
                    return _file_setup(p)
        return _file_setup(runs[-1])
    except Exception:
        return {}
