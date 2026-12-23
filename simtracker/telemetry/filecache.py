"""Remember what was read from a telemetry file until that file changes."""
from __future__ import annotations

import time
from pathlib import Path

RETRY_S = 30.0          # a file that could not be read (usually: the game has it locked) is tried again after this long


class FileCache:
    """`cache.get(path)` is `compute(path)`, worked out once for as long as the file stays the same. None when it can't be read."""

    def __init__(self, compute):
        self._compute = compute
        self._known: dict[str, tuple] = {}          # file name -> (time and size of the file, result, when to try again if there is no result)

    def get(self, path: Path):
        st = path.stat()
        stamp = (st.st_mtime, st.st_size)
        known = self._known.get(path.name)
        if known and known[0] == stamp and (known[1] is not None or time.time() < known[2]):
            return known[1]
        try:
            result = self._compute(path)
        except Exception:
            result = None
        self._known[path.name] = (stamp, result, time.time() + RETRY_S)
        return result
