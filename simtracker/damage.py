"""What is new on your car after a crash, for the spotter's damage calls.

Two sources, both only about your own car:
  * the shared memory (Live.read_damage): when the last hit was, dents at 8 places (many are just scratches), whether a part came off, flat tyres and lost wheels;
  * the game's web interface on this computer (Condition): suspension damage per wheel and aero damage. It does not always answer. "No damage" is only said
    when it did, so silence never means that the car is fine.

`Damage` holds the rules and knows nothing about the game, so it can be tested with made-up crashes. It speaks about 2 seconds after the last hit, about what
is new since it last looked. Repairs are taken over in silence."""
from __future__ import annotations

import json
import threading
import time
import urllib.request

from simtracker.voice import CORNERS

URLS = ("http://127.0.0.1:6397/rest/garage/UIScreen/DriverHandOffStintEnd", "http://127.0.0.1:6397/rest/garage/UIScreen/RepairAndRefuel")          # both hold it
AFTER_HIT_S = 2.0                    # quiet for this long after the last hit before it speaks
AT_MOST_S = 5.0                      # ... but when the hits go on (sliding along a wall) it speaks this long after the first
AFTER_CHANGE_S = 1.0                 # damage without a hit, such as a puncture
WAIT_ASK_S = 2.0                     # how much longer it waits for the web interface, when that was answering before the hit
WORTH_SAYING = 0.03                  # suspension and aero damage: a rise smaller than this (0 to 1) is not mentioned
HARD_HIT = 4.0                       # m/s that the speed or direction changed within 0.1 s: only after such a hit "no damage" is worth saying. Braking stays below it
MOST_CALLS = 3
ALL_ROUND = 6                        # dents at this many places: "heavy damage" says it, naming one place would not

AROUND = ("front", "front_left", "left", "rear_left", "rear", "rear_right", "right", "front_right")          # the game's order of the 8 dent places


def _dent_places(new: list[int]) -> list[str]:
    """Neighbouring dents are one hit: the place in the middle of each group, worst group first. `new` = how bad each place is, 0 = nothing new there."""
    if not any(new) or sum(map(bool, new)) >= ALL_ROUND:
        return []
    start = next(i for i in range(8) if not new[i])                           # begin at a hole, so no group is cut in two
    groups, run = [], []
    for i in [*range(start, start + 8), None]:
        if i is not None and new[i % 8]:
            run.append(i % 8)
        elif run:
            groups.append(run)
            run = []
    out = []
    for g in groups:
        worst = max(new[i] for i in g)
        middle = (len(g) - 1) / 2
        out.append((worst, min((abs(n - middle), n) for n, i in enumerate(g) if new[i] == worst)[1], g))
    return [AROUND[g[n]] for worst, n, g in sorted(out, key=lambda o: -o[0])]


class Damage:
    def __init__(self):
        self.reset()

    def reset(self) -> None:
        self.known: dict | None = None               # the damage the driver knows of (None: the next reading is where it starts)
        self.car = self.hit = self.t = None
        self.first = self.due = None                 # when the first hit of this crash was, and when to speak
        self.last_hit = 0.0
        self.hard, self.hard_at = False, -9.0
        self.speeds: list[tuple] = []                # (time, velocity) of the last moments

    def update(self, now: float, d: dict, asked: tuple | None = None) -> list[str]:
        """d: Live.read_damage(). asked: (when, {"aero", "suspension"}) of the newest answer of the web interface, or None. Returns the clips to say now."""
        if d["car"] != self.car or self.t is None or d["t"] < self.t - 1 or d["pits"]:
            self.reset()                             # another car or session, or in the pits, where it can be repaired
            self.car, self.hit = d["car"], d["hit"]
        self.t = d["t"]
        fresh = asked is not None and now - asked[0] < 5
        state = {**{k: d[k] for k in ("dents", "parts", "flat", "lost")}, "aero": asked[1]["aero"] if fresh else None,
                 "suspension": asked[1]["suspension"] if fresh else None}
        if self.known is None:
            self.known = state
            return []
        for k in ("aero", "suspension"):             # the first answer is where it starts, unless there was a crash before it came: then it is all new
            if self.known[k] is None and state[k] is not None:
                self.known[k] = state[k] if self.due is None else 0.0 if k == "aero" else [0.0] * 4
        self._feel(d)
        if d["hit"] != self.hit:
            self.hit, self.last_hit = d["hit"], now
            self.first = now if self.first is None else self.first
            self.due = min(now + AFTER_HIT_S, self.first + AT_MOST_S)
        elif self.due is None and self._new(state):
            self.due, self.last_hit = now + AFTER_CHANGE_S, now
        if self.due is None or now < self.due:
            return []
        answered = asked is not None and asked[0] > self.last_hit + 0.5          # an answer from before the hit says nothing about it
        sliding = self.first is not None and self.due >= self.first + AT_MOST_S
        if fresh and not answered and not sliding and now < self.due + WAIT_ASK_S:
            return []
        say, hard = self._new(state), self.hard
        crash = self.first is not None
        self.first = self.due = None
        self.hard = False
        if say:
            self._remember(state)
            return say[:MOST_CALLS]
        self.known["dents"] = state["dents"]         # scratches: not worth a word, and not to be blamed on a later hit
        return ["no_damage"] if crash and hard and answered and state["suspension"] is not None and self._nothing(state) else []

    def _feel(self, d: dict) -> None:
        """Whether a hit was hard: how much the velocity changed within a tenth of a second."""
        self.speeds = [s for s in self.speeds if 0 < d["t"] - s[0] <= 0.12] + [(d["t"], d["going"])]
        jump = max(sum((a - b) ** 2 for a, b in zip(d["going"], g)) ** 0.5 for _, g in self.speeds)
        if jump >= HARD_HIT:
            self.hard_at = d["t"]
        self.hard = self.hard or (d["hit"] != self.hit or self.first is not None) and d["t"] - self.hard_at < 0.5

    def _new(self, s: dict) -> list[str]:
        """The clips for what is worse than the driver knows, most serious first."""
        k = self.known
        lost = [i for i in range(4) if s["lost"][i] and not k["lost"][i]]
        flat = [i for i in range(4) if s["flat"][i] and not k["flat"][i] and not s["lost"][i]]
        bent = []
        if s["suspension"] and k["suspension"]:
            rise = [b - a for a, b in zip(k["suspension"], s["suspension"])]
            bent = sorted((i for i in range(4) if rise[i] >= WORTH_SAYING and not s["lost"][i]), key=lambda i: -rise[i])
        dents = [b if b > a else 0 for a, b in zip(k["dents"], s["dents"])]
        if s["aero"] is not None and k["aero"] is not None:
            body = s["aero"] - k["aero"] >= WORTH_SAYING                      # this is what counts; the dents only tell where it is
        else:
            body = max(dents) >= 2                                            # no web interface: a light dent is often just a scratch, so only a bad one counts
        if not body:
            dents = [0] * 8
        out = ["wheel_lost"] if lost else []
        out += ["heavy_damage"] if max(dents) >= 2 or sum(map(bool, dents)) >= ALL_ROUND else []
        out += [f"puncture_{CORNERS[i]}" for i in flat] + [f"suspension_{CORNERS[i]}" for i in bent]
        places = _dent_places(dents)
        out += [f"damage_{p}" for p in places]
        out += ["parts_missing"] if s["parts"] and not k["parts"] else []
        out += ["aero_damage"] if body and not places and "heavy_damage" not in out else []
        return out

    def _nothing(self, s: dict) -> bool:
        """Nothing at all got worse, not even too little to mention."""
        k = self.known
        return not (any(b > a + 0.001 for a, b in zip(k["suspension"] or [0] * 4, s["suspension"])) or (s["aero"] or 0) > (k["aero"] or 0) + 0.001)

    def _remember(self, s: dict) -> None:
        self.known = {k: s[k] if s[k] is not None else self.known[k] for k in s}


# ------------------------------------------------------------------ the web interface
def read_answer(data: dict) -> dict | None:
    """{"aero": 0..1 or None, "suspension": [4 x 0..1] or None} from what the game's repair page says, or None when it holds neither."""
    def share(x):
        return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) and 0 <= x <= 1 else None
    worn = data.get("wearables") if isinstance(data, dict) else None
    if not isinstance(worn, dict):
        return None
    body, legs = worn.get("body"), worn.get("suspension")
    aero = share(body.get("aero")) if isinstance(body, dict) else None
    legs = [share(x) for x in legs] if isinstance(legs, list) and len(legs) == 4 else None
    legs = None if legs is None or None in legs else legs
    return None if aero is None and legs is None else {"aero": aero, "suspension": legs}


class Condition:
    """Asks the web interface once a second in the background, so a slow answer never holds up "car left"."""

    def __init__(self):
        self.answer: tuple | None = None             # (when it was asked, what it said)
        self.wanted = 0.0                            # the spotter sets this while you drive; without it nothing is asked

    def start(self) -> "Condition":
        threading.Thread(target=self._run, daemon=True).start()
        return self

    def _run(self) -> None:
        while True:
            time.sleep(1.0)
            if time.monotonic() - self.wanted < 2:
                self.ask()

    def ask(self) -> None:
        at = time.monotonic()
        for url in URLS:
            try:
                with urllib.request.urlopen(url, timeout=2) as r:
                    said = read_answer(json.loads(r.read()))
            except (OSError, ValueError):
                continue
            if said:
                self.answer = (at, said)
                return
