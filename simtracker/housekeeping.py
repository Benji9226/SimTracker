"""Looking after the game's Telemetry folder and what is learned from it: the automatic clean-up of old sessions, deleting sessions on request, and
the two jobs that run once at start-up (track surfaces and missing setups)."""
from __future__ import annotations

import threading
import time
from datetime import datetime
from pathlib import Path

from simtracker import api, sessiondata, settings
from simtracker.analysis.laps import lap_summary
from simtracker.paths import DATA_DIR
from simtracker.storage import saved_laps, surface
from simtracker.telemetry import cleanup
from simtracker.telemetry.info import read_info
from simtracker.telemetry.sessions import groups
from simtracker.version import VERSION

CLEANUP_LOG = DATA_DIR / "cleanup_log.txt"
_last_cleanup: dict | None = None


def _mb(size: int) -> float:
    return round(size / 1048576, 1)


def _cleanup_days() -> int:
    return int(settings.load().get("telemetry_cleanup_days") or 0)


def run_cleanup() -> None:
    """Delete telemetry session files older than the number of days in data/settings.json (see telemetry/cleanup.py).

    Before a session is deleted its laps are loaded once through api.laps, which checks its best clean lap
    against your saved personal best, so a record is never lost just because you never opened that session."""
    global _last_cleanup
    result = _last_cleanup = cleanup.run(sessiondata.FOLDER, _cleanup_days(), before_delete=lambda g: api.laps(g["id"]))
    lines = [f"{result['at']}  deleted {d['file']} ({d['bytes'] / 1048576:.1f} MB)" for d in result["deleted"]]
    lines += [f"{result['at']}  kept {k['session']}: {k['reason']}" for k in result["kept"]]
    if lines:
        with CLEANUP_LOG.open("a", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")


def status() -> dict:
    """For the line at the bottom of every page."""
    folder, last = cleanup.folder_summary(sessiondata.FOLDER), _last_cleanup
    return {"version": VERSION, "cleanup_days": _cleanup_days(), "folder_files": folder["files"], "folder_mb": _mb(folder["bytes"]),
            "last": None if not last else {"at": last["at"], "deleted": len(last["deleted"]), "freed_mb": _mb(last["freed_bytes"]), "kept": len(last["kept"])}}


def delete_sessions(names: list[str]) -> dict:
    """Delete whole sessions (every run of each) from the game's Telemetry folder, on the user's request.

    Same safeguards as the automatic clean-up: only *.duckdb files inside the Telemetry folder, names come from
    the list of sessions (never a path from the page), your personal best is checked first so it is never lost,
    and a file the game has open is left alone and reported."""
    deleted, failed, freed = 0, [], 0
    by_id = {g["id"]: g for g in groups(sessiondata.FOLDER)}
    for name in [str(n) for n in names][:1000]:
        g = by_id.get(Path(name).name)
        if not g:
            failed.append({"name": name, "reason": "not found (already deleted?)"})
            continue
        try:
            api.laps(g["id"])                      # keeps your personal best up to date before the data goes away
        except Exception:
            pass                                   # unreadable file: nothing worth keeping in it
        sessiondata.forget()
        problem = None
        for path in sessiondata.files(g):
            try:
                freed += cleanup.delete_file(path)
            except FileNotFoundError:
                pass
            except OSError as e:
                problem = e.strerror or str(e)
        if problem:
            failed.append({"name": api.session_label(g), "reason": f"could not be deleted: {problem} (is the game still using it?)"})
        else:
            deleted += 1
    return {"deleted": deleted, "failed": failed, "freed_mb": _mb(freed)}


# ------------------------------------------------------------------ jobs that run beside the dashboard
def _learn_surfaces(limit: int = 60) -> None:
    """Teach the track surface (storage/surface.py) from the sessions already in the Telemetry folder, newest first.
    Sessions that cannot be read right now (the game has the file open) are skipped; laps already used are not counted again."""
    for g in groups(sessiondata.FOLDER)[:limit]:
        try:
            df = sessiondata.load_laps(g)
            surface.update(read_info(str(sessiondata.files(g)[-1]))["info"], g["id"], df, lap_summary(df))
        except Exception:
            continue
        time.sleep(0.5)                           # be gentle: this runs next to the game


def _fill_in_setups() -> None:
    """Give personal bests that were saved before setups were kept the setup of their session, while that session's telemetry is
    still there. A best whose session is already deleted cannot be filled in (its setup is gone)."""
    by_id = {g["id"]: g for g in groups(sessiondata.FOLDER)}
    for path, meta in saved_laps.best_files_without_setup():
        g = by_id.get(meta.get("session") or "")
        if g:
            saved_laps.add_setup(path, sessiondata.lap_setup(g, float(meta["lap_time"])))


def _cleanup_every_day() -> None:
    while True:
        try:
            run_cleanup()
        except Exception as e:                   # never let clean-up take the dashboard down
            print(f"{datetime.now():%H:%M}  telemetry clean-up failed: {e}")
        time.sleep(24 * 3600)


def _quietly(job) -> None:
    try:
        job()
    except Exception:
        pass                                     # these jobs only add extras: the dashboard works without them


def start() -> None:
    threading.Thread(target=_cleanup_every_day, daemon=True).start()
    for job in (_learn_surfaces, _fill_in_setups):
        threading.Thread(target=_quietly, args=(job,), daemon=True).start()
