"""Your settings (data/settings.json). The file is created with these defaults the first time it is needed."""
from __future__ import annotations

import threading

from simtracker import jsonfile
from simtracker.paths import DATA_DIR

_FILE = DATA_DIR / "settings.json"
_lock = threading.Lock()
DEFAULTS = {
    "_note": "telemetry_cleanup_days: telemetry session files in the game's Telemetry folder that have not been "
             "written to for this many days are deleted automatically (0 = never delete anything). "
             "Your saved laps are kept.",
    "telemetry_cleanup_days": 30,
}


def load() -> dict:
    data = jsonfile.read(_FILE)
    if data is None and not _FILE.exists():
        _write(DEFAULTS)
    return {**DEFAULTS, **(data or {})}


def save(patch: dict) -> None:
    """Change some of your settings (the others stay as they are)."""
    with _lock:
        data = jsonfile.read(_FILE)
        if data is None and _FILE.exists():             # there is a file but it can't be read: keep it aside, it may hold settings you want back
            try:
                _FILE.replace(_FILE.with_name("settings.unreadable.json"))
            except OSError:
                return
        _write({**(data if data is not None else DEFAULTS), **patch})


def _write(data: dict) -> None:
    try:
        jsonfile.write(_FILE, data, indent=2)
    except OSError:
        pass
