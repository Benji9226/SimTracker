"""The lap clock behind the delta overlays: where you are on the lap, how far ahead or behind a reference lap you are, and the sector gaps.

It works from the numbers in live.py (`Live.read_lap`):
  * time into the lap: the game's clock (100 readings a second) minus the moment the lap started, exact.
  * distance along the lap: the game updates it about 5 times a second, so in between it is carried forward from your speed (and snapped to the
    game's value at each update). This is what the reference lap is looked up with: "where was the reference lap, in time, at this distance?"
  * delta = your time into the lap - the reference lap's time at the same distance. Behind is positive (+), ahead is negative (-).
  * sector times come from the game (exact). The positions of the two sector lines are learned while you drive: at the moment a sector ends, the game
    says how long it took, and the distance at that moment of the lap is looked up in the distance trace of your own lap. They are kept as a fraction
    of the track length, averaged over laps, and remembered (see overlaycontrol.py).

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
        self.on_lines = on_lines                 # called with the two sector line fractions when they change
        self.track = None
        self.lap_no = None
        self.timing = False                       # this is a real lap: it began at the line, on the track (not in the garage or the pit lane)
        self._timed_before = True                 # ... and so was the lap before (True at first: that lap was before we were looking)
        self.d = 0.0                              # distance along the lap, metres (carried forward between the game's updates)
        self.tl = 0.0                             # time into the lap, seconds
        self.delta: float | None = None           # smoothed delta to the reference (+ behind), None without a reference or when not on a timed lap
        self.sector = 0                           # 0, 1, 2: the sector you are in now (first, second, third)
        self.d_info: dict | None = None
        self._t_prev = None
        self._dist_seen = None
        self._new_lap()
        self._new_session()
        self._new_track()

    # -- setup --
    def _new_lap(self) -> None:
        self.series_t, self.series_d = [], []
        self.shown = [{"time": None, "delta": None} for _ in range(3)]       # the time and gap of each sector you finished this lap
        self.cum = [None, None]                   # the gap to the reference at the end of sector 1 and of sector 2, this lap

    def _new_session(self) -> None:
        self.last = {"time": None, "delta": None}  # the lap you just finished
        self.best_time: float | None = None
        self._last_lap_seen = None

    def _new_track(self) -> None:
        self.ref: Reference | None = None
        self.lines: list[float | None] = [None, None]                        # where the two sector lines are, as fractions of the lap
        self.saved_lines: list[float | None] = [None, None]                  # ... as remembered from earlier sessions
        self.obs: list[list[float]] = [[], []]                               # ... as seen on the laps driven now

    def set_reference(self, ref: Reference | None, lines=None) -> None:
        self.ref = ref
        if lines and len(lines) == 2 and all(isinstance(x, (int, float)) for x in lines):
            self.saved_lines = [float(lines[0]), float(lines[1])]
        self._refresh_lines()

    def _refresh_lines(self) -> None:
        new = []
        for seen, saved in zip(self.obs, self.saved_lines):
            use_saved = saved is not None and len(seen) < MIN_LINE_LAPS
            new.append(saved if use_saved else float(np.median(seen)) if seen else None)
        changed = self.lines != new
        self.lines = new
        if changed and self.on_lines and all(self.obs):
            self.on_lines(list(new))

    # -- sector references --
    def _ref_sector(self, i: int) -> float | None:
        """How long the reference lap took in sector i (0, 1, 2), or None when the sector lines are not known yet."""
        if not self.ref or self.lines[0] is None or (i > 0 and self.lines[1] is None):
            return None
        first = self.ref.time_at(self.lines[0])
        if i == 0:
            return first
        second = self.ref.time_at(self.lines[1])
        return second - first if i == 1 else self.ref.lap_time - second

    # -- the stream of readings --
    def update(self, d: dict) -> bool:
        """Take one reading of `Live.read_lap`. Returns False when it is the same moment as the last one."""
        t = d["t"]
        if self._t_prev is not None and t == self._t_prev:
            return False
        track_len = d["track_len"] if d["track_len"] > 100 else None
        self.d_info = d
        restarted = self._t_prev is not None and t < self._t_prev
        mid_lap = self.lap_no is None or restarted               # the first reading, or a new session: we were not there when the lap began
        new_lap = d["lap_no"] != self.lap_no or restarted
        dt = 0.0 if self._t_prev is None else min(max(t - self._t_prev, 0.0), 0.1)
        self._t_prev = t
        if restarted:
            self._new_session()
        if d["track"] != self.track:
            if self.track is not None:                           # another track: what was learned on the last one says nothing here
                self._new_session()
                self._new_track()
            self.track = d["track"]
        if new_lap:
            self._timed_before = mid_lap or self.timing
            self.timing = not mid_lap
            self.lap_no = d["lap_no"]
            self._new_lap()
            # A lap that starts in front of us starts at the line, distance 0. The game's own distance still shows the end of the lap before for up to
            # a fifth of a second (it updates five times a second), so it is not used until it changes.
            self.d = d["dist"] if mid_lap else 0.0
            self._dist_seen = d["dist"]
            self.sector = {1: 0, 2: 1, 0: 2}.get(d["sector"], 0)
        else:
            self.d += d["speed_ms"] * dt
            if d["dist"] != self._dist_seen:                       # the game's own figure just changed: use it, unless it is far from where we are (a glitch)
                self._dist_seen = d["dist"]
                if abs(d["dist"] - self.d) < 0.2 * (track_len or 1e9):
                    self.d = d["dist"]
        if d["in_pits"]:                                           # leaving the garage, or back in the pits: nothing is timed until you cross the line
            self.timing = False
        self.tl = max(t - d["lap_start"], 0.0)
        self.series_t.append(self.tl)
        self.series_d.append(self.d)
        if self.ref and track_len and self.timing and d.get("driving", True):          # only on a real lap: not in the garage, the pit lane or on the out lap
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
            if not self.timing:
                return
            gap = self._gap(d["cur_s1"], self.lines[0])
            self.shown[0] = {"time": d["cur_s1"], "delta": None if gap is None else d["cur_s1"] - self._ref_sector(0)}
            self.cum[0] = gap
        elif prev == 1 and sec == 2 and d["cur_s12"] > d["cur_s1"] > 0:    # the second sector has just ended
            frac = self._line_at(d["cur_s12"], track_len)
            if frac is not None:
                self.obs[1].append(frac)
                self._refresh_lines()
            if not self.timing:
                return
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
        if not self._timed_before:                                   # that was the lap out of the pits
            return
        self.last = {"time": lap, "delta": None if not self.ref else lap - self.ref.lap_time}
        self.best_time = d["best_lap"] if d["best_lap"] > 0 else self.best_time

    # -- what the overlays draw --
    def running_sector_delta(self) -> float | None:
        """The gap gained or lost so far inside the sector you are in."""
        if self.delta is None or not self.timing:
            return None
        if self.sector == 0:
            return self.delta
        base = self.cum[self.sector - 1]
        return None if base is None else self.delta - base

    def sector_progress(self) -> float | None:
        """How far through the sector you are in (0..1), once the two sector lines are known."""
        d = self.d_info
        if not d or not self.timing or not d["track_len"] > 100 or self.lines[0] is None:
            return None
        L = d["track_len"]
        a, b = [(0.0, self.lines[0]), (self.lines[0], self.lines[1]), (self.lines[1], 1.0)][self.sector]
        if b is None or a is None or b <= a:
            return None
        return min(max((self.d / L - a) / (b - a), 0.0), 1.0)


class SessionBestTracker(LapTracker):
    """A lap clock that compares you with your own fastest lap of this session. It records each lap as you drive it, so it only knows the laps
    driven while it was running. A lap counts when the game gave it a time, you saw all of it from the line, and it did not touch the pit lane."""

    def _new_session(self) -> None:
        super()._new_session()
        self.ref = None
        self._pending = None                   # the lap just finished, waiting for the game to report its time
        self._previous_last = None
        self._pits = False

    def update(self, d: dict) -> bool:
        if self._t_prev is not None and d["t"] == self._t_prev:
            return False
        if (self._t_prev is not None and d["t"] < self._t_prev) or (self.track is not None and d["track"] != self.track):
            self._new_session()                # (before the lap in progress is looked at: it belongs to the session that ended)
            self.lap_no = None
        if self.lap_no is not None and d["lap_no"] != self.lap_no:
            whole = self.series_t and self.series_t[0] < 1.0 and not self._pits
            self._pending = (list(self.series_t), list(self.series_d), self._previous_last) if whole else None
            self._pits = False
        super().update(d)
        self._pits = self._pits or d["in_pits"]
        if self._pending and d["last_lap"] != self._pending[2]:
            times, dists, _ = self._pending
            self._pending = None
            self._keep(times, dists, d["last_lap"], d["track_len"])
        self._previous_last = d["last_lap"]
        return True

    def _keep(self, times: list, dists: list, lap_time: float, length: float) -> None:
        if lap_time <= 0 or length <= 100 or (self.ref and lap_time >= self.ref.lap_time):
            return
        if not dists or dists[0] > 0.2 * length or max(dists) < 0.9 * length:      # not a clean trace of a whole lap: do not use it
            return
        dist = np.clip(np.maximum.accumulate(np.array(dists, dtype=float)), 0.0, length)
        self.ref = Reference({"label": "SESSION BEST", "lap_time": lap_time, "length_m": length,
                              "dist": np.r_[0.0, dist, length], "time": np.r_[0.0, np.array(times, dtype=float), lap_time]})


class RefClient:
    """Asks SimTracker's dashboard (on this computer) which lap to compare with for the track and car the game is on."""

    def __init__(self, port: int = 8765):
        self.base = f"http://127.0.0.1:{port}"

    def fetch(self, d: dict, known: str = "") -> dict | None:
        q = urllib.parse.urlencode({"track": d["track"], "car_class": d["car_class"], "length": round(d["track_len"]), "known": known})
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
