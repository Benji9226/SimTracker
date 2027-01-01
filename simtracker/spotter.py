"""The spotter: a voice that says when a car is beside you, when it is clear again, and when a much faster car comes up behind.
After a crash it also says what is broken (damage.py).

It runs as a process of its own (switched on with the Spotter button, see overlaycontrol.py), reads where the cars are from the game's shared memory
(Live.read_traffic: positions and speeds, no names, nothing is kept) and plays short clips (voice.py).

`Spotter` holds the rules and knows nothing about the game or sound, so it can be tested with made-up traffic. Every car is described from your seat:
x = metres to your left (- = right), z = metres behind you (- = ahead), measured between the middles of the cars.

  * Beside you: the other car overlaps yours lengthwise. A car that comes up fast is called a moment before it is there, because saying the words takes time.
  * Clear: said only after there was a real gap for a moment, so it does not jump between "car left" and "clear".
  * Fast car behind: "how long ago was I where that car is now?" is its gap in seconds. That number does not care about corners and braking zones, so
    when it keeps shrinking the car really is faster."""
from __future__ import annotations

import sys
import time
from collections import deque

import numpy as np

from simtracker.damage import Damage

# ---- beside you (metres between the middles of the cars; cars are about 4.6 to 5.1 m long and 2 m wide)
AHEAD, BEHIND = 4.6, 4.8             # nearer than this lengthwise: beside you
GONE = 5.6                           # further than this lengthwise: no longer beside you
NARROW, WIDE = 1.2, 12.0             # sideways: nearer is in line with you, further is another piece of road
GONE_WIDE = 13.5
LEAD_S, LEAD_MAX = 0.30, 9.0         # a car catching you is called this many seconds early, at most this many metres
HEIGHT = 4.0                         # a car this much higher or lower is on a bridge or another road
SAME_WAY = 0.5                       # cosine of the angle between the cars: below it the car is spinning or coming the other way
SEEN_TWICE = 2                       # readings before a car counts as beside you: one odd reading never makes a call
FORGET_S = 0.15                      # ... that lie at most this far apart
CLEAR_AFTER_S = 0.25                 # the gap has to last this long before "clear"
STILL_AFTER_S, STILL_EVERY_S = 8.0, 20.0          # "still there": this long after the last call, and this long after the last "still there"
NEXT_AHEAD, NEXT_BEHIND, NEXT_ONE_S = 7.0, 9.0, 3.0          # with the next car this close on the same side it is not really clear yet: "clear" waits for it, at most this long
MIN_SPEED = 10.0                     # m/s: silent when you drive slower than this
SILENT_PHASES = (2, 3, 4, 7, 9)      # grid walk, formation lap, start lights, session stopped, paused
QUALIFYING = range(5, 9)             # the game's numbers for qualifying sessions. There the others are usually invisible and can't be hit, but the game still
                                     # sends where they are and not that they are invisible, so the spotter is silent in all qualifying

# ---- a faster car behind
FAST_GAP_S = 1.5                     # it is said when the car is this close (in seconds)
FAST_LOOK_S = 3.0                    # how long the gap is watched
FAST_RATE, FAST_RATE_SAME = 0.06, 0.15           # seconds the gap shrinks every second: for a car of another class, and for one of your own class
FAST_ETA_S, FAST_NEAR_S = 8.0, 0.5               # it will be with you within this many seconds, or it is already this close
FAST_AGAIN_S = 3.0                   # the same car is announced again only after its gap was bigger than this
FAST_PAUSE_S = 6.0                   # at least this long between two of these calls

LEFT, RIGHT = "left", "right"
NOTHING, NEW_CAR, ANYTHING = 0, 1, 2          # what the voice is free for


def _early(c: dict) -> float:
    """How many metres before it is beside you a car behind counts already: more when it comes up faster."""
    return min(max(c["closing"], 0.0) * LEAD_S, LEAD_MAX) if c["z"] > 0 else 0.0


class Spotter:
    """update() gets one reading and returns the clip to play now, or None: car_left, car_right, both, still, clear_left, clear_right, all_clear, fast_behind."""

    def __init__(self):
        self.reset()

    def reset(self) -> None:
        self.beside: dict[int, dict] = {}            # car -> {"side", "gone": since when it is no longer beside you, or None}
        self.seen: dict[int, tuple] = {}             # car -> (side, readings that it is there, when the last one was)
        self.told = {LEFT: False, RIGHT: False}      # what the driver was told last
        self.told_at, self.still_at = 0.0, -1e9
        self.empty = {LEFT: 0.0, RIGHT: 0.0}         # since when nobody is there (None: somebody is)
        self.next_one: set[str] = set()              # sides where another car is right in front of or behind the gap
        self.crowded = False                         # cars close by: not the moment for a long damage call
        self.mine: deque = deque(maxlen=400)         # (game time, distance driven) of your car
        self.gaps: dict[int, deque] = {}             # car -> (game time, its gap behind you in seconds)
        self.announced: set[int] = set()
        self.fast_at = -1e9

    def update(self, now: float, me: dict, cars: list[dict], free: int = ANYTHING) -> str | None:
        """free: what the voice can say right now. me: {"v" m/s, "dist", "track_len", "time": the game's clock for the distances, "pits", "phase", "session", "driving", "car_class"};
        cars: [{"id", "x", "y", "z", "closing": m/s it comes nearer from behind, "same_way", "v", "dist", "pits", "car_class"}]"""
        if me["pits"] or not me["driving"] or me["phase"] in SILENT_PHASES or me["session"] in QUALIFYING:
            self.reset()
            return None
        if me["v"] < MIN_SPEED:
            self.beside, self.seen, self.told, self.crowded = {}, {}, {LEFT: False, RIGHT: False}, False
            return None
        cars = [c for c in cars if not c["pits"]]
        self._look_beside(now, cars)
        call = self._what_to_say(now, free)
        fast = self._look_behind(now, me, cars, free == ANYTHING and not call and not self.beside)
        return call or fast

    # ------------------------------------------------------------------ beside you
    def _look_beside(self, now: float, cars: list[dict]) -> None:
        here = {c["id"]: c for c in cars}
        close = [c for c in cars if abs(c["x"]) < WIDE and abs(c["y"]) < HEIGHT and c["same_way"] > SAME_WAY]
        self.next_one = {LEFT if c["x"] > 0 else RIGHT for c in close if abs(c["x"]) > NARROW and -NEXT_AHEAD < c["z"] < NEXT_BEHIND}
        self.crowded = any(abs(c["z"]) < CROWD_M or 0 < c["z"] < CROWD_M + c["closing"] * 2.5 for c in close)
        for cid, state in list(self.beside.items()):
            c = here.get(cid)
            if c and -GONE < c["z"] < GONE + _early(c) and abs(c["x"]) < GONE_WIDE and abs(c["y"]) < HEIGHT:
                state["gone"] = None
                if abs(c["x"]) > NARROW:
                    state["side"] = LEFT if c["x"] > 0 else RIGHT
            elif state["gone"] is None:
                state["gone"] = now
            elif now - state["gone"] >= CLEAR_AFTER_S:
                del self.beside[cid]
        for cid, c in here.items():
            if cid in self.beside:
                continue
            if -AHEAD < c["z"] < BEHIND + _early(c) and NARROW < abs(c["x"]) < WIDE and abs(c["y"]) < HEIGHT and c["same_way"] > SAME_WAY:
                side = LEFT if c["x"] > 0 else RIGHT
                before = self.seen.get(cid)
                count = before[1] + 1 if before and before[0] == side and now - before[2] <= FORGET_S else 1
                self.seen[cid] = (side, count, now)
                if count >= SEEN_TWICE:
                    self.beside[cid] = {"side": side, "gone": None}
                    del self.seen[cid]
        for cid in [k for k in self.seen if k not in here]:
            del self.seen[cid]

    def _what_to_say(self, now: float, free: int) -> str | None:
        """What is true now and the driver does not know yet. Whatever came and went while the voice was busy is never said."""
        there = {side: any(s["side"] == side for s in self.beside.values()) for side in (LEFT, RIGHT)}
        now_there = {side: any(s["side"] == side and s["gone"] is None for s in self.beside.values()) for side in (LEFT, RIGHT)}          # not one that is just leaving
        for side in (LEFT, RIGHT):
            if there[side]:
                self.empty[side] = None
            elif self.empty[side] is None:
                self.empty[side] = now
        if new := [s for s in (LEFT, RIGHT) if now_there[s] and not self.told[s]]:          # a car beside you always goes before "clear"
            if free == NOTHING:
                return None
            self.told_at = now
            for side in new:
                self.told[side] = True
            return "both" if all(now_there.values()) else f"car_{new[0]}"
        if free != ANYTHING:
            return None
        gone = [s for s in (LEFT, RIGHT) if self.told[s] and not there[s] and (s not in self.next_one or now - self.empty[s] >= NEXT_ONE_S)]
        if gone:
            self.told_at = now
            for side in gone:
                self.told[side] = False
            return "all_clear" if len(gone) == 2 else f"clear_{gone[0]}"
        if any(now_there.values()) and now - self.told_at >= STILL_AFTER_S and now - self.still_at >= STILL_EVERY_S:
            self.told_at = self.still_at = now
            return "still"
        return None

    # ------------------------------------------------------------------ behind you
    def _look_behind(self, now: float, me: dict, cars: list[dict], say: bool) -> str | None:
        """Keeps every gap up to date; a faster car is only named when `say` (the voice is free and nobody is beside you)."""
        length, t = me["track_len"], me["time"]
        if length < 500 or (self.mine and t == self.mine[-1][0]):
            return None                              # the game gives new distances about 5 times a second
        if self.mine:
            last_t, last_d = self.mine[-1]
            step = (me["dist"] - last_d + length / 2) % length - length / 2
            if t < last_t or t - last_t > 2 or abs(step) > 120 * (t - last_t) + 30:          # another session, a pause, or put back in the garage
                self.mine.clear()
                self.gaps.clear()
            else:
                self.mine.append((t, last_d + step))
        if not self.mine:
            self.mine.append((t, me["dist"]))
        times, driven = (np.array(x) for x in zip(*self.mine))
        there, best = set(), None
        for c in cars:
            behind = (me["dist"] - c["dist"]) % length
            if not 0 < behind < 400 or driven[-1] - behind < driven[0]:
                continue
            gap = t - float(np.interp(driven[-1] - behind, np.maximum.accumulate(driven), times))
            there.add(c["id"])
            line = self.gaps.setdefault(c["id"], deque(maxlen=40))
            line.append((t, gap))
            while t - line[0][0] > FAST_LOOK_S + 0.3:
                line.popleft()
            if gap > FAST_AGAIN_S:
                self.announced.discard(c["id"])
            if c["id"] in self.announced or gap > FAST_GAP_S or t - line[0][0] < FAST_LOOK_S - 0.3:
                continue
            at, was = np.array(line).T
            rate = -float(np.polyfit(at - at[-1], was, 1)[0])
            if rate >= (FAST_RATE_SAME if c["car_class"] == me["car_class"] else FAST_RATE) and (gap / rate < FAST_ETA_S or gap < FAST_NEAR_S):
                best = min(best or (gap, c["id"]), (gap, c["id"]))
        for cid in [k for k in self.gaps if k not in there]:
            del self.gaps[cid]
            self.announced.discard(cid)              # it passed you, or it is far away
        if best is None or not say or now - self.fast_at < FAST_PAUSE_S:
            return None
        self.announced.add(best[1])
        self.fast_at = now
        return "fast_behind"


# ------------------------------------------------------------------ the process
CROWD_M = 12.0                                       # a car this close: a damage call waits ...
CROWD_WAIT_S, BESIDE_WAIT_S = 6.0, 12.0              # ... at most this long, and when a car stays beside you at most this long
PAUSE_S = 0.15                                       # between two damage calls
TOO_OLD_S = 25.0                                     # a damage call that had to wait longer than this is dropped


class Caller:
    """Joins the reading, the rules and the voice; run() calls step() over and over.

    A call is always finished; then comes what is true at that moment, so nothing outdated is said. Cars around you go before damage: damage calls wait for a
    quiet moment, and a new car beside you is the only thing that cuts one off (it is said again later)."""

    def __init__(self, read, voice, read_damage=None, condition=None):
        self.read, self.voice, self.spotter = read, voice, Spotter()
        self.game_t, self.new_at = None, 0.0
        self.read_damage, self.condition, self.damage = read_damage, condition, Damage()
        self.line: list[str] = []                    # damage calls still to say
        self.line_at, self.saying = 0.0, None

    def step(self, now: float) -> bool:
        """One reading. False when the game has nothing to follow."""
        busy = self._traffic(now)
        if self.read_damage:
            self._damage(now)
        return busy

    def _damage(self, now: float) -> None:
        d = self.read_damage()
        if d is None:
            self.damage.reset()
            self.line, self.saying = [], None
            return
        if self.condition:
            self.condition.wanted = now
        if new := self.damage.update(now, d, self.condition.answer if self.condition else None):
            self.line, self.line_at = [c for c in self.line if c not in new] + new, now
        if self.voice.speaking(now - PAUSE_S):
            return
        self.saying = None
        waited = now - self.line_at
        if self.line and (waited < BESIDE_WAIT_S if self.spotter.beside else waited < CROWD_WAIT_S and self.spotter.crowded):
            return
        if self.line and waited < TOO_OLD_S:
            self.saying = self.line.pop(0)
            self.voice.say(self.saying, now)
        else:
            self.line = []

    def _traffic(self, now: float) -> bool:
        d = self.read()
        if d is None:
            self.spotter.reset()
            return False
        if d["me"]["t"] != self.game_t:
            self.game_t, self.new_at = d["me"]["t"], now
        elif now - self.new_at > 1.0:                # the game stands still: paused, or in a menu
            self.spotter.reset()
            return True
        else:
            return True
        speaking = self.voice.speaking(now)
        call = self.spotter.update(now, d["me"], d["cars"], ANYTHING if not speaking else NEW_CAR if self.saying else NOTHING)
        if call:
            if speaking:                             # it cuts off a damage call
                self.line.insert(0, self.saying)
            self.saying = None
            self.voice.say(call, now)
        return True


def run() -> None:
    from simtracker.damage import Condition
    from simtracker.live import Live
    from simtracker.overlay import _alive
    from simtracker.voice import Voice
    parent = int(sys.argv[sys.argv.index("--parent") + 1]) if "--parent" in sys.argv else None
    voice = Voice()
    live = Live()
    caller, look = Caller(live.read_traffic, voice, live.read_damage, Condition().start()), 0.0
    voice.say("on", time.monotonic())
    while True:
        now = time.monotonic()
        try:
            busy = caller.step(now)
        except Exception:                            # one odd reading must not silence the spotter for the rest of the race
            caller.spotter.reset()
            busy = False
        if parent and now > look:
            look = now + 2
            if not _alive(parent):
                return
        time.sleep(0.025 if busy else 0.5)
