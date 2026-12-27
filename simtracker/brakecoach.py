"""Brake bias advice for the brake overlay: is the rear axle doing too much of the braking?

A tyre brakes hardest at a few percent of slip (the wheel turning a little slower than the car moves). When the rear wheels slip more than the front ones
the rears are already at their limit while the fronts still have grip left, so moving the bias forward makes the car stop better. That is what a test drive
showed (Spa, GT3, 27 December 2026): at 46.5% front the rears slipped about 0.7 points more than the fronts, at 52.3% it was even (-0.1), and the car
braked about 3% harder at high speed. That is one car on one track, so after every change the overlay checks how hard your car really brakes.

What it does NOT do, because the same test gave no ground for it: say anything about TC or ABS (they changed how the car felt, not how fast it stopped or
drove out of a corner), or tell you to move the bias back (a bias too far forward was not tested).

The rules: only whole laps in the dry, driven with one setting; advice after two of them that agree; one change at a time; and after a change it
compares how hard the car really brakes with before."""
from __future__ import annotations

import numpy as np

LAPS_NEEDED = 2                      # laps that have to agree before anything is said
LAPS_KEPT = 3                        # the newest laps with one setting that are looked at
REAR_HEAVY = 0.40                    # the rears slipping this much more than the fronts (in % of slip) is too much
SLIP_PER_BIAS = 0.14                 # moving the bias 1 point forward takes about this much off that difference
MAX_STEP = 2.0                       # never advise more than this many points at once
CLEAR_CHANGE = 1.5                   # % harder or softer braking that is more than the difference between two ordinary laps
BANDS = ((40, 55), (55, 80))         # m/s: braking is compared inside these speed ranges, because air drag helps a lot at high speed
MIN_HARD, MIN_ROLLING, MIN_BAND = 150, 300, 30          # readings (100 a second) a lap needs of hard braking, of fast straights, and in each speed range

FIELDS = ("t", "speed_ms", "brake", "steer", "rot_fl", "rot_fr", "rot_rl", "rot_rr", "wet")


def measure(lap: np.ndarray) -> dict | None:
    """One lap (a row per reading, columns as FIELDS) -> {"rear_extra": how much more the rears slip than the fronts under hard braking (%), "braking": how hard
    the car brakes (m/s2) or None}. None when the lap says nothing (too little hard braking, or a wet track)."""
    t, v, brake, steer = lap[:, 0], lap[:, 1], lap[:, 2], np.abs(lap[:, 3])
    rot = np.abs(lap[:, 4:8])
    if lap[:, 8].mean() > 0.05:
        return None
    hard = (brake > 0.6) & (steer < 0.08) & (v > 20) & (rot > 1).all(axis=1)
    rolling = (brake < 0.01) & (v > 55) & (steer < 0.05) & (rot > 1).all(axis=1)          # fast straights: the wheels hardly slip there
    if hard.sum() < MIN_HARD or rolling.sum() < MIN_ROLLING:
        return None
    radius = np.median(v[rolling, None] / rot[rolling], axis=0)               # from this lap itself: tyres grow and shrink with speed, heat and pressure
    slip = 1 - rot[hard] * radius / v[hard, None]
    rear_extra = 100 * float((slip[:, 2:].max(axis=1) - slip[:, :2].max(axis=1)).mean())
    decel = -np.gradient(v, t)
    full = (brake > 0.7) & (steer < 0.10)
    bands = [decel[full & (v > lo) & (v <= hi)] for lo, hi in BANDS]
    return {"rear_extra": rear_extra, "braking": float(np.mean([b.mean() for b in bands])) if all(len(b) >= MIN_BAND for b in bands) else None}


class BrakeCoach:
    """Follows your laps (readings of Live.read_brakes) and keeps `bias` (now, % front), `laps` (how many it has with this setting) and `advice`:
    None, or {"to": the bias to try or None, "why": ..., "result": what your last change did, or None}."""

    def __init__(self):
        self.track = None
        self.t = None
        self._start_over()

    def _start_over(self) -> None:
        self.lap_no = None
        self.settings: tuple | None = None                       # (bias % front, TC, TC slip, TC cut, ABS)
        self.done: dict[tuple, list[dict]] = {}                  # settings -> what the newest laps with them measured
        self.before: tuple | None = None                         # the settings before the last change
        self.too_far: float | None = None                        # a bias this far forward (or further) made the car brake worse
        self.advice: dict | None = None
        self.whole = False                                       # this lap: seen from the line, out of the pits, one setting
        self.rows: list[tuple] = []

    @property
    def bias(self) -> float | None:
        return self.settings[0] if self.settings else None

    @property
    def laps(self) -> int:
        return len(self.done.get(self.settings, []))

    def update(self, d: dict) -> bool:
        if d["t"] == self.t:
            return False
        if self.track != (d["track"], d["car_class"]) or (self.t is not None and d["t"] < self.t):
            self.track = (d["track"], d["car_class"])
            self._start_over()
        self.t = d["t"]
        if self.lap_no is not None and d["lap_no"] != self.lap_no:
            if self.whole and self.rows:
                self._lap_done(np.array(self.rows, dtype=float))
            self.whole, self.rows = True, []
        self.lap_no = d["lap_no"]
        if d["in_pits"]:                                         # (in the garage the game reports the settings as 0 for a moment)
            self.whole, self.rows = False, []
            return True
        if d["settings"] != self.settings:
            if self.settings and self.laps:
                self.before = self.settings
            self.settings, self.advice, self.whole, self.rows = d["settings"], None, False, []
            if self.before == self.settings:
                self.before = None                               # back again without a lap in between: nothing to compare with
            self.done.pop(self.settings, None)                   # driven before, but fuel and tyres have changed since: measure it again
        if self.whole:
            self.rows.append(tuple(d[k] for k in FIELDS))
        return True

    def _lap_done(self, lap: np.ndarray) -> None:
        m = measure(lap)
        if m is None:
            return
        laps = self.done.setdefault(self.settings, [])
        laps.append(m)
        del laps[:-LAPS_KEPT]
        if len(laps) >= LAPS_NEEDED:
            self.advice = self._advise(laps)

    def _advise(self, laps: list[dict]) -> dict:
        change = self._change(laps)
        result = None if change is None else f"Brakes {abs(change):.0f}% {'stronger' if change > 0 else 'weaker'} than at {self.before[0]:.1f}" \
            if abs(change) >= CLEAR_CHANGE else f"No clear difference from {self.before[0]:.1f}"
        if change is not None and change <= -CLEAR_CHANGE and self.before[0] != self.bias:
            if self.before[0] < self.bias:
                self.too_far = min(self.bias, self.too_far or 100.0)
            return {"to": self.before[0], "why": "It braked better before", "result": result}
        extra = [m["rear_extra"] for m in laps]
        if min(extra) > REAR_HEAVY:
            step = min(max(round(float(np.mean(extra)) / SLIP_PER_BIAS), 1), MAX_STEP)
            to = round(self.bias + step, 1)
            if self.too_far and to >= self.too_far:              # tried that already: don't send you back and forth
                return {"to": None, "why": f"{self.too_far:.1f} braked worse", "result": result}
            return {"to": to, "why": "Rear wheels slip most when braking", "result": result}
        return {"to": None, "why": "Rear wheels are not overworked", "result": result}

    def _change(self, laps: list[dict]) -> float | None:
        """How much harder (+) or softer (-) the car brakes than before the last bias change, in %. None when that can't be compared."""
        if not self.before or self.before[1:] != self.settings[1:]:
            return None
        new, old = ([m["braking"] for m in x if m["braking"]] for x in (laps, self.done.get(self.before, [])))
        if min(len(new), len(old)) < LAPS_NEEDED:
            return None
        return 100 * (float(np.mean(new)) / float(np.mean(old)) - 1)
