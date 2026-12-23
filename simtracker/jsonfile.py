"""Reading and writing the small JSON files the program keeps (settings, saved laps, track profiles ...).

Several threads, and the overlay windows (separate processes), use these files at the same time. So a file is never written in place: the new
content goes to a temporary file that then takes the old one's place in one step, and a reader sees either the old or the new file, never half of one."""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

_TRIES, _WAIT_S = 10, 0.02        # Windows refuses to replace or open a file for the moment that another program has it open


def read(path: Path) -> dict | None:
    """The content of a JSON file, or None when it is missing, can't be read or isn't a JSON object."""
    for _ in range(_TRIES):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else None
        except PermissionError:
            time.sleep(_WAIT_S)
        except (OSError, ValueError):
            return None
    return None


def write(path: Path, data: dict, indent: int | None = None) -> None:
    """Replace the file by `data`. Without `indent` it is written as compactly as possible."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}-{threading.get_ident()}.tmp")
    try:
        tmp.write_text(json.dumps(data, indent=indent, separators=None if indent else (",", ":")), encoding="utf-8")
        for left in range(_TRIES - 1, -1, -1):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:
                if not left:
                    raise
                time.sleep(_WAIT_S)
    finally:
        tmp.unlink(missing_ok=True)
