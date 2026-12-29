"""The spotter's voice: short clips spoken by the voice that is built into Windows, made on this computer the first time and played from then on.

Playing a ready clip starts at once; letting Windows speak live would come too late for "car left"."""
from __future__ import annotations

import os
import subprocess
import wave
from pathlib import Path

import numpy as np

from simtracker import jsonfile
from simtracker.paths import DATA_DIR

FOLDER = DATA_DIR / "spotter_voice"
WORDS = {"on": "Spotter on", "car_left": "Car left", "car_right": "Car right", "both": "Cars both sides", "still": "Still there",
         "clear_left": "Clear left", "clear_right": "Clear right", "all_clear": "All clear", "fast_behind": "Fast car behind"}
SPEED = 1                                            # how fast Windows speaks (-10 to 10)
MADE = {"words": WORDS, "speed": SPEED, "version": 2}          # kept beside the clips: when it changes, they are made again

# An English voice when there is one; every line of the list is "<clip>=<words>"
_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Speech
$s = New-Object System.Speech.Synthesis.SpeechSynthesizer
$v = $s.GetInstalledVoices() | Where-Object { $_.Enabled -and $_.VoiceInfo.Culture.Name -like 'en*' } | Select-Object -First 1
if ($v) { $s.SelectVoice($v.VoiceInfo.Name) }
$s.Rate = [int]$env:SPOTTER_SPEED
$f = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(22050, [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen, [System.Speech.AudioFormat.AudioChannel]::Mono)
foreach ($line in $env:SPOTTER_WORDS -split '\|') {
  $k, $w = $line -split '=', 2
  $s.SetOutputToWaveFile((Join-Path $env:SPOTTER_FOLDER ($k + '.new.wav')), $f)
  $s.Speak($w)
}
$s.Dispose()
"""


def make(folder: Path = FOLDER) -> None:
    """Make the clips. Raises OSError when Windows can't."""
    folder.mkdir(parents=True, exist_ok=True)
    env = {**os.environ, "SPOTTER_FOLDER": str(folder), "SPOTTER_SPEED": str(SPEED), "SPOTTER_WORDS": "|".join(f"{k}={w}" for k, w in WORDS.items())}
    shell = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    try:
        subprocess.run([str(shell), "-NoProfile", "-NonInteractive", "-Command", _SCRIPT], env=env, check=True, timeout=60, stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        for k in WORDS:
            raw = folder / f"{k}.new.wav"
            _tidy(raw, folder / f"{k}.wav")
            raw.unlink()
    except (subprocess.SubprocessError, wave.Error, ValueError, EOFError) as e:
        raise OSError(f"Windows could not make the voice: {e}") from e
    jsonfile.write(folder / "made.json", MADE)


def _tidy(src: Path, dest: Path) -> None:
    """Cut the silence before and after the words, so a call starts at once, and make every clip equally loud."""
    with wave.open(str(src), "rb") as w:
        rate, sound = w.getframerate(), np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").astype(float)
    loud = np.flatnonzero(np.abs(sound) > 0.004 * max(np.abs(sound).max(initial=0), 1))
    if len(loud) < rate // 10:
        raise ValueError("the clip is silent")
    sound = sound[max(loud[0] - rate // 60, 0):loud[-1] + rate // 12]            # the soft start of a C and the end of a T are part of the word
    sound *= 0.9 * 32767 / np.abs(sound).max()
    with wave.open(str(dest), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(sound.astype("<i2").tobytes())


class Voice:
    def __init__(self, folder: Path = FOLDER):
        self.folder = folder
        if jsonfile.read(folder / "made.json") != MADE or not all((folder / f"{k}.wav").is_file() for k in WORDS):
            make(folder)
        self.seconds = {}
        for k in WORDS:
            with wave.open(str(folder / f"{k}.wav"), "rb") as w:
                self.seconds[k] = w.getnframes() / w.getframerate()
        self.until = 0.0

    def speaking(self, now: float) -> bool:
        return now < self.until

    def say(self, what: str, now: float) -> None:
        """Start a clip; one that is still playing is cut off."""
        import winsound
        try:
            winsound.PlaySound(str(self.folder / f"{what}.wav"), winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT)
        except RuntimeError:                         # no sound device right now
            return
        self.until = now + self.seconds[what]
