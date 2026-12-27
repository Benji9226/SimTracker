"""Record a test drive, to find out what TC, ABS and brake bias changes really do.

A test tool that is off unless "record_aids" is true in data/settings.json. SimTracker then starts it beside the dashboard (a process of its own, that writes
in the same black window). It only reads what the game shares (see live.py) and saves numbers about your own car: speed, pedals, wheels, the TC / ABS /
brake bias settings and lap times. No names. The files go to output/aids/ and stay on this computer: <name>.bin (rows of 32-bit numbers) and
<name>.json (what the columns are)."""
from __future__ import annotations

import json
import os
import struct
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

from simtracker import settings
from simtracker.analysis.laps import fmt_time
from simtracker.live import Live, _SLOT
from simtracker.paths import FROZEN, OUTPUT_DIR

# Where the numbers are inside the player's slot (InternalsPlugin.hpp, packed to 4 bytes)
CAR = {"vx": 184, "vy": 192, "vz": 200, "throttle": 388, "brake": 396, "steer": 404, "throttle_used": 420, "brake_used": 428, "rear_bias": 664}
FLAGS = {"abs_on": 746, "tc_on": 747}
LEVELS = {"tc": 750, "tc_slip": 752, "tc_cut": 754, "abs": 756, "migration": 760}
WHEELS, WHEEL_SIZE = 848, 260                       # four wheels: front left, front right, rear left, rear right
WHEEL = {"load": 104, "brake_temp": 24, "brake_pressure": 32, "rotation": 40, "patch_lat": 48, "patch_long": 56, "ground_long": 72, "force_long": 96, "sliding": 112}
WHEEL_BYTES = {"surface": 176, "radius_cm": 179}
LAP = ("lap_no", "dist", "in_pits", "last_lap")
COLUMNS = ["t", *CAR, *FLAGS, *LEVELS, *(f"{n}_{w}" for w in ("fl", "fr", "rl", "rr") for n in (*WHEEL, *WHEEL_BYTES)), *LAP]
MAX_BYTES = 1_000_000_000                          # about ten hours of driving
SETTINGS = ("tc", "tc_slip", "tc_cut", "abs", "rear_bias")


def row_of(slot: bytes, lap: dict, t0: float) -> list[float]:
    """One reading as a list of numbers, in the order of COLUMNS."""
    number = lambda at: struct.unpack_from("<d", slot, at)[0]
    row = [number(12) - t0, *(number(at) for at in CAR.values()), *(slot[at] for at in (*FLAGS.values(), *LEVELS.values()))]
    for w in range(4):
        start = WHEELS + w * WHEEL_SIZE
        row += [*(number(start + at) for at in WHEEL.values()), *(slot[start + at] for at in WHEEL_BYTES.values())]
    return row + [float(lap[k]) for k in LAP]


def describe(s: tuple) -> str:
    return f"TC {s[0]} (slip {s[1]}, cut {s[2]})  ABS {s[3]}  brake bias {100 - 100 * s[4]:.1f}% front"


class Recorder:
    def __init__(self, live, folder: Path, say=print):
        self.live, self.folder, self.say = live, folder, say
        self.file = None
        self.t = self.t0 = self.track = self.lap_no = self.settings = None
        self.whole = False                            # this lap was seen from the line, stayed out of the pits and kept one setting
        self.done: dict[tuple, int] = {}              # settings -> good laps driven with them
        self.waiting: tuple | None = None             # the lap just finished (its settings, the last lap time before it): the game reports its time a moment later
        self.last_lap = None

    def step(self) -> bool:
        """Take one reading. False when the game has nothing new."""
        lap = self.live.read_lap()
        slot = self.live._player_slot(_SLOT) if lap else None
        if not slot:
            return False
        t = struct.unpack_from("<d", slot, 12)[0]
        if t == self.t:
            return False
        if self.file is None or t < self.t or lap["track"] != self.track:
            self._new_file(t, lap)
        self.t = t
        row = row_of(slot, lap, self.t0)
        self.file.write(struct.pack(f"<{len(row)}f", *row))
        self._follow_laps(lap, tuple(round(row[COLUMNS.index(k)], 4) for k in SETTINGS))
        return True

    def _new_file(self, t: float, lap: dict) -> None:
        self.close()
        self.folder.mkdir(parents=True, exist_ok=True)
        name = self.folder / f"aids_{datetime.now():%Y-%m-%d_%H%M%S_%f}"
        name.with_suffix(".json").write_text(json.dumps({"track": lap["track"], "track_len": lap["track_len"], "car_class": lap["car_class"], "columns": COLUMNS}), encoding="utf-8")
        self.file = name.with_suffix(".bin").open("wb")
        self.t0, self.track, self.lap_no, self.settings, self.whole, self.waiting, self.last_lap = t, lap["track"], None, None, False, None, None
        self.done = {}
        self.say(f"Recording: {lap['track']}, {lap['car_class']}")

    def _follow_laps(self, lap: dict, now: tuple) -> None:
        if now != self.settings:
            self.say(f"Settings: {describe(now)}")
            self.settings, self.whole = now, False
        if self.lap_no is not None and lap["lap_no"] != self.lap_no:
            self.waiting = (now, self.last_lap) if self.whole else None
            self.whole = True
            self.file.flush()
        self.lap_no = lap["lap_no"]
        if lap["in_pits"]:
            self.whole = False
        if self.waiting and lap["last_lap"] != self.waiting[1]:
            used, self.waiting = self.waiting[0], None
            if lap["last_lap"] > 0:
                self.done[used] = self.done.get(used, 0) + 1
                self.say(f"  Good lap {fmt_time(lap['last_lap'])}   ({self.done[used]} with these settings)")
            else:
                self.say("  That lap did not count in the game (track limits?), so drive one more")
        self.last_lap = lap["last_lap"]

    def close(self) -> None:
        if self.file:
            self.file.close()
            self.file = None


def start_if_wanted() -> None:
    """Called when SimTracker starts: runs the recorder beside it when the setting is on."""
    if settings.load().get("record_aids") is not True:
        return
    program = [sys.executable] if FROZEN else [sys.executable, str(Path(__file__).resolve().parent.parent / "dashboard.py")]
    subprocess.Popen([*program, "--record-aids", "--parent", str(os.getpid())])


def main() -> None:
    from simtracker.overlay import _alive
    parent = int(sys.argv[sys.argv.index("--parent") + 1]) if "--parent" in sys.argv else None
    folder = OUTPUT_DIR / "aids"
    if sum(f.stat().st_size for f in folder.glob("*.bin")) > MAX_BYTES:
        print(f"Test recorder: not recording, {folder} is full. Delete old recordings there first.", flush=True)
        return
    rec = Recorder(Live(), folder, lambda text: print("Test recorder: " + text.strip(), flush=True))
    rec.say("on. It starts when you get in the car, and stops when you close SimTracker.")
    look = 0.0
    try:
        while True:
            time.sleep(0.003 if rec.step() else 0.002 if rec.file else 0.5)
            if parent and time.time() > look:
                look = time.time() + 2
                if not _alive(parent):
                    break
    except KeyboardInterrupt:
        pass
    finally:
        rec.close()
