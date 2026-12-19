"""The lap clock behind the delta overlays: where you are on the lap, how far ahead or behind a reference lap you are, and the sector gaps.

It works from the numbers in live.py (`Live.read_lap`):
  * time into the lap: the game's clock (100 readings a second) minus the moment the lap started, exact.
  * distance along the lap: the game updates it about 5 times a second, so in between it is carried forward from your speed (and snapped to the
    game's value at each update). This is what the reference lap is looked up with: "where was the reference lap, in time, at this distance?"
  * delta = your time into the lap - the reference lap's time at the same distance. Behind is positive (+), ahead is negative (-).
  * sector times come from the game (exact). The positions of the two sector lines are learned while you drive: at the moment a sector ends, the game
    says how long it took, and the distance at that moment of the lap is looked up in the distance trace of your own lap. They are kept as a fraction
    of the track length, averaged over laps, and remembered (see /api/overlay/ref).

Nothing here touches the game or the screen; the overlays only draw what this says.
"""
from __future__ import annotations

import json
import math
import urllib.parse
import urllib.request

import numpy as np

SMOOTH_S = 0.05                  # the delta is smoothed over about this long
MIN_LINE_LAPS = 3                # until this many laps have shown where a sector line is, the remembered position is used when there is one


class Reference:
    """A lap to compare with: its time at every distance along the lap."""

    def __init__(self, data: dict):
        self.label = data.get("label", "Reference")
        self.lap_time = float(data["lap_time"])
        self.length = float(data["length_m"])
        self.dist = np.asarray(data["dist"], dtype=float)
        self.time = np.asarray(data["time"], dtype=float)

    def time_at(self, frac: float) -> float:
        """Seconds into the reference lap at this fraction (0..1) of the lap."""
        return float(np.interp(min(max(frac, 0.0), 1.0) * self.length, self.dist, self.time))


class LapTracker:
    def __init__(self, on_lines=None):
        self.ref: Reference | None = None
        self.on_lines = on_lines                 # called with the two sector line fractions when they change
        self.lap_no = None
        self.d = 0.0                              # distance along the lap, metres (carried forward between the game's updates)
        self.tl = 0.0                             # time into the lap, seconds
        self.delta: float | None = None           # smoothed delta to the reference (+ behind), None without a reference
        self.series_t: list[float] = []
        self.series_d: list[float] = []
        self.sector = 0                           # 0, 1, 2: the sector you are in now (first, second, third)
        self.shown = [{"time": None, "delta": None} for _ in range(3)]       # the last finished time and gap of each sector
        self.cum = [None, None]                   # the gap to the reference at the end of sector 1 and of sector 2, this lap
        self.lines: list[float | None] = [None, None]
        self.saved_lines: list[float | None] = [None, None]
        self.obs: list[list[float]] = [[], []]
        self.last = {"time": None, "delta": None}  # the lap you just finished
        self.best_time: float | None = None
        self.d_info: dict | None = None
        self._t_prev = None
        self._dist_seen = None
        self._last_lap_seen = None

    # -- setup --
    def set_reference(self, ref: Reference | None, lines=None) -> None:
        self.ref = ref
        if lines and len(lines) == 2 and all(isinstance(x, (int, float)) for x in lines):
            self.saved_lines = [float(lines[0]), float(lines[1])]
        self._refresh_lines()

    def _refresh_lines(self) -> None:
        new = []
        for i in (0, 1):
            new.append(float(np.median(self.obs[i])) if len(self.obs[i]) >= MIN_LINE_LAPS else (self.saved_lines[i] if self.saved_lines[i] is not None else
                       (float(np.median(self.obs[i])) if self.obs[i] else None)))
        changed = self.lines != new
        self.lines = new
        if changed and self.on_lines and all(x is not None for x in new) and len(self.obs[0]) >= 1 and len(self.obs[1]) >= 1:
            self.on_lines(list(new))

    # -- sector references --
    def _ref_sector(self, i: int) -> float | None:
        """How long the reference lap took in sector i (0, 1, 2), or None when the sector lines are not known yet."""
        if not self.ref or self.lines[0] is None or (i > 0 and self.lines[1] is None):
            return None
        a, b = self.ref.time_at(self.lines[0]), self.ref.time_at(self.lines[1]) if self.lines[1] is not None else None
        if i == 0:
            return a
        if i == 1:
            return b - a
        return self.ref.lap_time - b

    # -- the stream of readings --
    def update(self, d: dict) -> bool:
        """Take one reading of `Live.read_lap`. Returns False when it is the same moment as the last one."""
        t = d["t"]
        if self._t_prev is not None and t == self._t_prev:
            return False
        track_len = d["track_len"] if d["track_len"] > 100 else None
        self.d_info = d
        new_lap = d["lap_no"] != self.lap_no or (self._t_prev is not None and t < self._t_prev)
        dt = 0.0 if self._t_prev is None else min(max(t - self._t_prev, 0.0), 0.1)
        self._t_prev = t
        if new_lap:
            self.lap_no = d["lap_no"]
            self.series_t, self.series_d = [], []
            self.cum = [None, None]
            self.shown = [{"time": None, "delta": None} for _ in range(3)]      # a new lap starts from zero: the sectors fill in as you finish them
            self.d = d["dist"]
            self._dist_seen = d["dist"]
            self.sector = {1: 0, 2: 1, 0: 2}.get(d["sector"], 0)
        else:
            self.d += d["speed_ms"] * dt
            if d["dist"] != self._dist_seen:                       # the game's own figure just changed: use it
                self._dist_seen = d["dist"]
                self.d = d["dist"]
        self.tl = max(t - d["lap_start"], 0.0)
        self.series_t.append(self.tl)
        self.series_d.append(self.d)
        if self.ref and track_len:
            raw = self.tl - self.ref.time_at(self.d / track_len)
            a = 1.0 - math.exp(-dt / SMOOTH_S) if dt > 0 else 1.0
            self.delta = raw if self.delta is None else self.delta + (raw - self.delta) * a
        else:
            self.delta = None
        self._sectors(d, track_len)
        self._finished_lap(d, track_len)
        return True

    def _line_at(self, tl: float, track_len: float | None) -> float | None:
        """The fraction of the lap you were at, `tl` seconds into it: used to find where a sector line is."""
        if not track_len or len(self.series_t) < 5 or self.series_t[0] > tl + 0.05 or tl > self.series_t[-1] + 0.05:
            return None
        return float(np.interp(tl, self.series_t, self.series_d)) / track_len

    def _sectors(self, d: dict, track_len: float | None) -> None:
        sec = {1: 0, 2: 1, 0: 2}.get(d["sector"], self.sector)
        if sec == self.sector:
            return
        prev, self.sector = self.sector, sec
        if prev == 0 and sec == 1 and d["cur_s1"] > 1:               # the first sector has just ended
            frac = self._line_at(d["cur_s1"], track_len)
            if frac is not None:
                self.obs[0].append(frac)
                self._refresh_lines()
            gap = self._gap(d["cur_s1"], self.lines[0])
            self.shown[0] = {"time": d["cur_s1"], "delta": None if gap is None else d["cur_s1"] - self._ref_sector(0)}
            self.cum[0] = gap
        elif prev == 1 and sec == 2 and d["cur_s12"] > d["cur_s1"] > 0:    # the second sector has just ended
            frac = self._line_at(d["cur_s12"], track_len)
            if frac is not None:
                self.obs[1].append(frac)
                self._refresh_lines()
            t2 = d["cur_s12"] - d["cur_s1"]
            ref2 = self._ref_sector(1)
            self.shown[1] = {"time": t2, "delta": None if ref2 is None else t2 - ref2}
            self.cum[1] = self._gap(d["cur_s12"], self.lines[1])

    def _gap(self, game_time: float, line: float | None) -> float | None:
        """Your time at a sector line minus the reference lap's time there."""
        if not self.ref or line is None:
            return None
        return game_time - self.ref.time_at(line)

    def _finished_lap(self, d: dict, track_len: float | None) -> None:
        """A lap has just been finished: the game now reports it as the last lap (shown in the last-lap card; the sector rows start again from zero)."""
        lap = d["last_lap"]
        if lap <= 0 or lap == self._last_lap_seen:
            return
        self._last_lap_seen = lap
        self.last = {"time": lap, "delta": None if not self.ref else lap - self.ref.lap_time}
        self.best_time = d["best_lap"] if d["best_lap"] > 0 else self.best_time

    # -- what the overlays draw --
    def running_sector_delta(self) -> float | None:
        """The gap gained or lost so far inside the sector you are in."""
        if self.delta is None:
            return None
        if self.sector == 0:
            return self.delta
        base = self.cum[self.sector - 1]
        return None if base is None else self.delta - base


def _sector_progress(self) -> float | None:
    """How far through the sector you are in (0..1), once the two sector lines are known."""
    d = self.d_info
    if not d or not d["track_len"] > 100 or self.lines[0] is None:
        return None
    L = d["track_len"]
    a, b = [(0.0, self.lines[0]), (self.lines[0], self.lines[1]), (self.lines[1], 1.0)][self.sector]
    if b is None or a is None or b <= a:
        return None
    return min(max((self.d / L - a) / (b - a), 0.0), 1.0)


LapTracker.sector_progress = _sector_progress


class RefClient:
    """Asks SimTracker's dashboard (on this computer) which lap to compare with for the track and car the game is on."""

    def __init__(self, port: int = 8765):
        self.base = f"http://127.0.0.1:{port}"

    def fetch(self, d: dict, known: str = "") -> dict | None:
        q = urllib.parse.urlencode({"track": d["track"], "vehicle": d["vehicle"], "car_class": d["car_class"], "length": round(d["track_len"]), "known": known})
        try:
            with urllib.request.urlopen(f"{self.base}/api/overlay/ref?{q}", timeout=4) as r:
                return json.loads(r.read().decode("utf-8"))
        except Exception:
            return None

    def post_lines(self, d: dict, lines: list[float]) -> None:
        body = json.dumps({"track": d["track"], "length": round(d["track_len"]), "lines": lines}).encode()
        try:
            req = urllib.request.Request(f"{self.base}/api/overlay/lines", data=body, headers={"Content-Type": "application/json"})
            urllib.request.urlopen(req, timeout=4).read()
        except Exception:
            pass
