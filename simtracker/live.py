"""Live numbers from the game: the speed, throttle, brake and gear of the player's car, read from the game's own shared memory.

Le Mans Ultimate publishes a read-only block of memory called "LMU_Data" for tools like this (Studio 397 ships the description of it with the
game, in Support\\SharedMemoryInterface). It needs the game setting "Enable external plugins" switched on (Settings.JSON, on by default), and
nothing has to be installed or changed in the game's folder. This module only ever READS from it: it never writes, never takes the game's
lock, and of the other cars it only reads (for the spotter) where they are, how fast they go, their class and whether they are in the pits: never a name.

Where things are (the game's structures are packed to 4 bytes, so the sizes simply add up; the total, 324,820 bytes, matches the block):
    general data 332 bytes + paths 1,300 + scoring 126,832  ->  the telemetry part starts at byte 128,464:
        1 byte: number of cars, 1 byte: which slot is the player's car, 1 byte: the player has a car, 1 byte padding, then 104 slots of 1,888 bytes.
    inside a slot: elapsed time (double) at 12, velocity (3 doubles, m/s) at 184, gear (int) at 352,
        raw throttle (double, 0..1) at 388, raw brake at 396, raw steering (-1..1) at 404,
        throttle and brake after the car's driver aids (the same as the raw ones, minus what TC or ABS took away) at 420 and 428,
        "ABS is working" (1 byte) at 746, "TC is working" (1 byte) at 747, the highest TC level of this car at 751, the highest ABS level at 757.
"""
from __future__ import annotations

import ctypes
import math
import struct
import sys

_NAME = "LMU_Data"
_TELEMETRY = 332 + 1300 + 126832          # where the telemetry part begins
_SLOT, _SLOTS, _TOTAL = 1888, 104, 324820
_READ = 760                               # bytes read from the player's slot: everything up to the driver-aid levels

# ---- lap timing: the scoring part of the block (about 5 updates a second) plus a few numbers of the player's telemetry slot ----
_SCORING = 332 + 1300                    # where the scoring part begins
_SCORING_INFO = 548                      # size of the track information at its start
_VEHICLES = _SCORING + _SCORING_INFO + 12          # the cars: 104 records of 584 bytes
_VEHICLE = 584
# inside the scoring information: track name (64 bytes) at 0, track length (double) at 88, number of cars (int) at 104
# inside a car record: id (int) at 0, sector (1 = first, 2 = second, 0 = third) at 102,
#   distance around the lap (double) at 104, best lap at 144, last lap at 168,
#   the current lap's sector 1 / sector 1+2 at 176 / 184 (when valid), is-player (1 byte) at 196, in the pits at 198, class (32 bytes) at 200
# for the spotter: scoring information: the session's clock (double) at 68, game phase (1 byte) at 108, you are driving (1 byte) at 115;
#   telemetry slot: id (int) at 0, position (3 doubles, m) at 160, velocity as seen from the car at 184, the car's direction (3 x 3 doubles) at 232.
#   Seen from a car: +x is left, +y is up, +z is back.


def _text(raw: bytes, start: int, size: int) -> str:
    return raw[start:start + size].split(b"\0")[0].decode("utf-8", "replace")


class Live:
    """Opens the game's memory block when it exists, and reads the player's car from it. `read()` returns None while the game is not publishing."""

    def __init__(self):
        self._handle = None
        self._ptr = None
        self._k = None
        self._moved: dict[int, tuple] = {}    # car -> (its position, when it got there): see read_traffic
        self._scoring_slot = 0                # where the player's car was found in the scoring part
        if sys.platform == "win32":
            k = ctypes.windll.kernel32
            k.OpenFileMappingW.restype = ctypes.c_void_p
            k.OpenFileMappingW.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_wchar_p]
            k.MapViewOfFile.restype = ctypes.c_void_p
            k.MapViewOfFile.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_size_t]
            k.UnmapViewOfFile.argtypes = [ctypes.c_void_p]
            k.CloseHandle.argtypes = [ctypes.c_void_p]
            self._k = k

    def _open(self) -> bool:
        if self._ptr or not self._k:
            return bool(self._ptr)
        handle = self._k.OpenFileMappingW(0x0004, 0, _NAME)           # FILE_MAP_READ: read only
        if not handle:
            return False
        ptr = self._k.MapViewOfFile(handle, 0x0004, 0, 0, _TOTAL)
        if not ptr:
            self._k.CloseHandle(handle)
            return False
        self._handle, self._ptr = handle, ptr
        return True

    def close(self) -> None:
        if self._ptr:
            self._k.UnmapViewOfFile(self._ptr)
            self._ptr = None
        if self._handle:
            self._k.CloseHandle(self._handle)
            self._handle = None

    def _player_slot(self, size: int) -> bytes | None:
        """The first `size` bytes of the player's telemetry slot, or None when the player has no car."""
        has_car = ctypes.string_at(self._ptr + _TELEMETRY + 2, 1)[0]
        idx = ctypes.string_at(self._ptr + _TELEMETRY + 1, 1)[0]
        if not has_car or idx >= _SLOTS:
            return None
        return ctypes.string_at(self._ptr + _TELEMETRY + 4 + idx * _SLOT, size)

    def read(self) -> dict | None:
        """{"t": game time (s), "speed": km/h, "throttle": 0..1, "brake": 0..1, "gear": int, plus whether TC / ABS are working (None when unknown)} or None."""
        if not self._open():
            return None
        try:
            raw = self._player_slot(_READ)
        except (OSError, ValueError):
            return None
        if raw is None:
            return None
        t = struct.unpack_from("<d", raw, 12)[0]
        vx, vy, vz = struct.unpack_from("<3d", raw, 184)
        gear = struct.unpack_from("<i", raw, 352)[0]
        throttle, brake = struct.unpack_from("<2d", raw, 388)
        if not all(math.isfinite(x) for x in (t, vx, vy, vz, throttle, brake)):
            return None
        after_tc = struct.unpack_from("<d", raw, 420)[0]
        aids_ok = (raw[750] <= raw[751] <= 30 and raw[756] <= raw[757] <= 30 and raw[746] <= 1 and raw[747] <= 1
                   and math.isfinite(after_tc))                                    # a quick check that these bytes are where they should be
        return {"t": t, "speed": math.sqrt(vx * vx + vy * vy + vz * vz) * 3.6, "gear": gear,
                "throttle": min(max(throttle, 0.0), 1.0), "brake": min(max(brake, 0.0), 1.0),
                "throttle_after_tc": min(max(after_tc, 0.0), 1.0) if aids_ok else None,
                "abs_active": bool(raw[746]) if aids_ok else None, "tc_active": bool(raw[747]) if aids_ok else None}

    def read_lap(self) -> dict | None:
        """What the lap timing overlays need: where the player is on the lap, how long the lap has run, the sector times the game keeps, and which
        track and car it is. None while the game is not publishing a car."""
        if not self._open():
            return None
        try:
            slot = self._player_slot(208)
            if slot is None:
                return None
            info = ctypes.string_at(self._ptr + _SCORING, 116)
            n = min(max(struct.unpack_from("<i", info, 104)[0], 0), _SLOTS)
            car_id = struct.unpack_from("<i", slot, 0)[0]
            rec = None
            for i in (self._scoring_slot, *range(n)):                    # it is nearly always the same record as last time
                raw = ctypes.string_at(self._ptr + _VEHICLES + i * _VEHICLE, 224)
                if raw[196] and struct.unpack_from("<i", raw, 0)[0] == car_id:
                    self._scoring_slot, rec = i, raw
                    break
        except (OSError, ValueError, struct.error):
            return None
        if rec is None:
            return None
        t, lap_start = struct.unpack_from("<d", slot, 12)[0], struct.unpack_from("<d", slot, 24)[0]
        vx, vy, vz = struct.unpack_from("<3d", slot, 184)
        track_len, dist = struct.unpack_from("<d", info, 88)[0], struct.unpack_from("<d", rec, 104)[0]
        best_lap, last_lap, cur_s1, cur_s12 = (struct.unpack_from("<d", rec, at)[0] for at in (144, 168, 176, 184))
        speed = math.sqrt(vx * vx + vy * vy + vz * vz)
        if not all(math.isfinite(v) for v in (t, lap_start, speed, dist, track_len)):
            return None
        return {"t": t, "lap_no": struct.unpack_from("<i", slot, 20)[0], "lap_start": lap_start, "speed_ms": speed,
                "track": _text(info, 0, 64), "track_len": track_len, "car_class": _text(rec, 200, 24),
                "dist": dist, "sector": struct.unpack_from("<b", rec, 102)[0], "in_pits": bool(rec[198]), "driving": bool(info[115]),
                "best_lap": best_lap, "last_lap": last_lap, "cur_s1": cur_s1, "cur_s12": cur_s12}

    def read_damage(self) -> dict | None:
        """The state of your own car after hits (see damage.py), or None while you have no car. "hit" changes with every new hit."""
        if not self._open():
            return None
        try:
            raw = self._player_slot(_SLOT)
            info = ctypes.string_at(self._ptr + _SCORING, 116)
        except (OSError, ValueError):
            return None
        if raw is None or not info[115] or info[108] == 9:            # not driving, or paused
            return None
        t, hit = struct.unpack_from("<d", raw, 12)[0], struct.unpack_from("<d", raw, 552)[0]
        going = _placed(struct.unpack_from("<18d", raw, 160))[2]
        wheels = [_SLOT - 4 * 260 + i * 260 for i in range(4)]        # front left, front right, rear left, rear right
        if not all(math.isfinite(x) for x in (t, hit, *going)) or max(raw[544:552]) > 2:
            return None
        return {"car": struct.unpack_from("<i", raw, 0)[0], "t": t, "hit": hit, "going": going, "parts": bool(raw[542]), "dents": list(raw[544:552]),
                "flat": [bool(raw[w + 177]) for w in wheels], "lost": [bool(raw[w + 178]) for w in wheels], "pits": struct.unpack_from("<i", raw, 600)[0] < 0}          # the pit lane is the sign of the sector number

    def read_traffic(self) -> dict | None:
        """What the spotter needs: {"me": your car, "cars": the others as seen from your seat} (see spotter.py). None while you have no car."""
        if not self._open():
            return None
        try:
            count, mine, has_car = ctypes.string_at(self._ptr + _TELEMETRY, 3)
            if not has_car or mine >= _SLOTS:
                return None
            info = ctypes.string_at(self._ptr + _SCORING, 116)
            where = {}
            for i in range(min(count, _SLOTS)):                       # only these two pieces of each slot: the names lie between them
                at = self._ptr + _TELEMETRY + 4 + i * _SLOT
                where[struct.unpack("<i", ctypes.string_at(at, 4))[0]] = (i == mine, struct.unpack("<18d", ctypes.string_at(at + 160, 144)))
            t = struct.unpack("<d", ctypes.string_at(self._ptr + _TELEMETRY + 4 + mine * _SLOT + 12, 8))[0]
            score = {}
            for i in range(min(max(struct.unpack_from("<i", info, 104)[0], 0), _SLOTS)):
                at = self._ptr + _VEHICLES + i * _VEHICLE
                rec = ctypes.string_at(at + 104, 120)
                score[struct.unpack("<i", ctypes.string_at(at, 4))[0]] = (struct.unpack_from("<d", rec, 0)[0], bool(rec[94]), _text(rec, 96, 24))
        except (OSError, ValueError, struct.error):
            return None
        me = next((cid for cid, (is_me, _) in where.items() if is_me), None)
        if me is None or me not in score:
            return None
        pos, turn, going = _placed(where[me][1])
        track_len, clock = struct.unpack_from("<d", info, 88)[0], struct.unpack_from("<d", info, 68)[0]
        speed = math.hypot(*going)
        dist, pits, car_class = score[me]
        if not all(math.isfinite(x) for x in (t, speed, *pos, track_len, clock, dist)):
            return None
        cars, moved = [], {}
        for cid, (is_me, numbers) in where.items():
            if is_me or cid not in score or not all(math.isfinite(x) for x in numbers):
                continue
            p, their_turn, their_going = _placed(numbers)
            if p == (0.0, 0.0, 0.0):                                  # not on the track yet
                continue
            before = self._moved.get(cid)
            moved[cid] = before if before and before[0] == p and before[1] <= t else (p, t)
            late = min(t - moved[cid][1], 0.25)                       # online a car's position can stand still between updates: it has driven on meanwhile
            x, y, z = _seen_from(turn, [a + v * late - b for a, v, b in zip(p, their_going, pos)])
            cars.append({"id": cid, "x": x, "y": y, "z": z, "closing": -_seen_from(turn, [a - b for a, b in zip(their_going, going)])[2],
                         "same_way": sum(turn[3 * r + 2] * their_turn[3 * r + 2] for r in range(3)), "v": math.hypot(*their_going),
                         "dist": score[cid][0], "pits": score[cid][1], "car_class": score[cid][2]})
        self._moved = moved
        return {"me": {"t": t, "time": clock, "v": speed, "dist": dist, "track_len": track_len, "pits": pits, "car_class": car_class,
                       "phase": info[108], "session": struct.unpack_from("<i", info, 64)[0], "driving": bool(info[115])}, "cars": cars}


def _placed(numbers: tuple) -> tuple:
    """(position, direction, velocity in the world) from the 18 numbers at 160 in a telemetry slot (position, velocity, acceleration, direction)."""
    turn = numbers[9:]
    return numbers[:3], turn, [sum(turn[3 * r + c] * numbers[3 + c] for c in range(3)) for r in range(3)]


def _seen_from(turn: tuple, world) -> list[float]:
    """A direction in the world as seen from a car: (left, up, back)."""
    return [sum(turn[3 * r + c] * world[r] for r in range(3)) for c in range(3)]
