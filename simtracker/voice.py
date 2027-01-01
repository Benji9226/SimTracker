"""The spotter's voice: ready clips that ship with the program (web/voice, one wav per line). See the README for how they were made."""
from __future__ import annotations

import wave

from simtracker.paths import WEB_DIR

FOLDER = WEB_DIR / "voice"
CORNERS = ("front_left", "front_right", "rear_left", "rear_right")
CLIPS = ("on", "car_left", "car_right", "both", "still", "clear_left", "clear_right", "all_clear", "fast_behind",
         "no_damage", "heavy_damage", "aero_damage", "parts_missing", "wheel_lost",
         *(f"damage_{p}" for p in ("front", "rear", "left", "right", *CORNERS)), *(f"suspension_{c}" for c in CORNERS), *(f"puncture_{c}" for c in CORNERS))


class Voice:
    def __init__(self):
        self.seconds = {}
        for k in CLIPS:
            with wave.open(str(FOLDER / f"{k}.wav"), "rb") as w:
                self.seconds[k] = w.getnframes() / w.getframerate()
        self.until = 0.0

    def speaking(self, now: float) -> bool:
        return now < self.until

    def say(self, what: str, now: float) -> None:
        """Start a clip; one that is still playing is cut off."""
        import winsound
        try:
            winsound.PlaySound(str(FOLDER / f"{what}.wav"), winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT)
        except RuntimeError:                         # no sound device right now
            return
        self.until = now + self.seconds[what]
