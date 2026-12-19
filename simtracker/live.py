"""Live numbers from the game: the speed, throttle, brake and gear of the player's car, read from the game's own shared memory.

Le Mans Ultimate publishes a read-only block of memory called "LMU_Data" for tools like this (Studio 397 ships the description of it with the
game, in Support\\SharedMemoryInterface). It needs the game setting "Enable external plugins" switched on (Settings.JSON, on by default), and
nothing has to be installed or changed in the game's folder. This module only ever READS from it: it never writes, never takes the game's
lock, and never touches other drivers' data (the block also holds the whole field, which is not read).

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


class Live:
    """Opens the game's memory block when it exists, and reads the player's car from it. `read()` returns None while the game is not publishing."""

    def __init__(self):
        self._handle = None
        self._ptr = None
        self._k = None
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

    def read(self) -> dict | None:
        """{"t": game time (s), "speed": km/h, "throttle": 0..1, "brake": 0..1, "gear": int, plus whether TC / ABS are working (None when unknown)} or None."""
        if not self._open():
            return None
        try:
            has_car = ctypes.string_at(self._ptr + _TELEMETRY + 2, 1)[0]
            idx = ctypes.string_at(self._ptr + _TELEMETRY + 1, 1)[0]
            if not has_car or idx >= _SLOTS:
                return None
            raw = ctypes.string_at(self._ptr + _TELEMETRY + 4 + idx * _SLOT, _READ)
        except (OSError, ValueError):
            return None
        t = struct.unpack_from("<d", raw, 12)[0]
        vx, vy, vz = struct.unpack_from("<3d", raw, 184)
        gear = struct.unpack_from("<i", raw, 352)[0]
        throttle, brake = struct.unpack_from("<2d", raw, 388)
        if not all(math.isfinite(x) for x in (t, vx, vy, vz, throttle, brake)):
            return None
        thr_f, brk_f = struct.unpack_from("<2d", raw, 420)
        aids_ok = raw[751] <= 30 and raw[757] <= 30 and raw[750] <= raw[751] and raw[756] <= raw[757] and raw[746] <= 1 and raw[747] <= 1 and math.isfinite(thr_f) and math.isfinite(brk_f)   # a quick check that these bytes are where they should be
        return {"t": t, "speed": math.sqrt(vx * vx + vy * vy + vz * vz) * 3.6, "gear": gear,
                "throttle": min(max(throttle, 0.0), 1.0), "brake": min(max(brake, 0.0), 1.0),
                "throttle_after_tc": min(max(thr_f, 0.0), 1.0) if aids_ok else None, "brake_after_abs": min(max(brk_f, 0.0), 1.0) if aids_ok else None,
                "abs_active": bool(raw[746]) if aids_ok else None, "tc_active": bool(raw[747]) if aids_ok else None}


# ---- lap timing: the scoring part of the block (about 5 updates a second) plus a few numbers of the player's telemetry slot ----
_SCORING = 332 + 1300                    # where the scoring part begins
_SCORING_INFO = 548                      # size of the track information at its start (track name, track length, number of cars ...)
_VEHICLES = _SCORING + 548 + 12          # the cars: 104 records of 584 bytes
_VEHICLE = 584
# inside the scoring information: track name (64 bytes) at 0, track length (double) at 88, number of cars (int) at 104
# inside a car record: id (int) at 0, name (64 bytes) at 36, laps done (short) at 100, sector (1 = first, 2 = second, 0 = third) at 102,
#   distance around the lap (double) at 104, best sector 1 / best sector 1+2 / best lap at 128 / 136 / 144, last ... at 152 / 160 / 168,
#   the current lap's sector 1 / sector 1+2 at 176 / 184 (when valid), is-player (1 byte) at 196, in the pits at 198, class (32 bytes) at 200


def _text(raw: bytes, start: int, size: int) -> str:
    return raw[start:start + size].split(b"\0")[0].decode("utf-8", "replace")


def _read_lap(self) -> dict | None:
    """What the lap timing overlays need: where the player is on the lap, how long the lap has run, the sector times the game keeps, and which
    track and car it is. None while the game is not publishing a car."""
    if not self._open():
        return None
    try:
        has_car = ctypes.string_at(self._ptr + _TELEMETRY + 2, 1)[0]
        idx = ctypes.string_at(self._ptr + _TELEMETRY + 1, 1)[0]
        if not has_car or idx >= _SLOTS:
            return None
        slot = ctypes.string_at(self._ptr + _TELEMETRY + 4 + idx * _SLOT, 208)
        info = ctypes.string_at(self._ptr + _SCORING, 112)
        n = min(max(struct.unpack_from("<i", info, 104)[0], 0), _SLOTS)
        car_id = struct.unpack_from("<i", slot, 0)[0]
        rec = None
        for i in ([self._scoring_slot] if getattr(self, "_scoring_slot", None) is not None else []) + list(range(n)):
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
    g = lambda off: struct.unpack_from("<d", rec, off)[0]
    out = {"t": t, "lap_no": struct.unpack_from("<i", slot, 20)[0], "lap_start": lap_start, "speed_ms": math.sqrt(vx * vx + vy * vy + vz * vz),
           "track": _text(info, 0, 64), "track_len": struct.unpack_from("<d", info, 88)[0], "vehicle": _text(rec, 36, 64), "car_class": _text(rec, 200, 24),
           "dist": g(104), "sector": struct.unpack_from("<b", rec, 102)[0], "in_pits": bool(rec[198]),
           "best_s1": g(128), "best_s12": g(136), "best_lap": g(144), "last_s1": g(152), "last_s12": g(160), "last_lap": g(168), "cur_s1": g(176), "cur_s12": g(184)}
    if not all(math.isfinite(v) for v in (t, lap_start, out["speed_ms"], out["dist"], out["track_len"])):
        return None
    return out


Live.read_lap = _read_lap
