"""The overlays: small windows that stay on top of the game. Four of them, each its own window that you switch on and off:
  * pedals: throttle and brake for the last few seconds (with dots where ABS / TC work) and your speed in km/h
  * delta bar: how far ahead or behind your best lap of this session you are, as a bar and a number
  * sectors: the three sector times and gaps to a reference lap, plus last lap, best lap and the reference lap
  * brake bias: after each lap, whether to move the brake bias, and why (see brakecoach.py)

Each is a separate window, nothing is put inside the game: it reads the live numbers from the game's own shared memory (see live.py) and
draws them. It only shows over the game when Le Mans Ultimate runs in borderless or windowed mode (not exclusive fullscreen, not VR).

The pedals graph runs a tenth of a second behind the game. That small delay is used to draw it smoothly: the line is resampled evenly between the
readings and lightly smoothed, so it moves without stepping.

Drag it with the left mouse button to move it (the position is remembered); right-click for the menu. It never takes the keyboard focus
from the game.
"""
from __future__ import annotations

import ctypes
import sys
import threading
import time
from collections import deque

import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont, ImageTk

from simtracker import settings
from simtracker.brakecoach import LAPS_NEEDED, BrakeCoach
from simtracker.lapclock import LapTracker, RefClient, Reference, SessionBestTracker
from simtracker.live import Live

W, H = 470, 113
S = 2                            # the picture is drawn at twice the size and scaled down, which makes the lines smooth
HISTORY_S = 12.0                 # seconds of driving shown
DELAY_S = 0.10                   # the graph runs this far behind the game, so it can be drawn smoothly
STEP_S = 1 / 60                  # one point of the drawn line
PAD, TOP = 12, 38
BG, GRID = (4, 12, 20), (14, 52, 72)
CYAN, ORANGE, TEXT, DIM = (0, 229, 255), (255, 90, 54), (211, 244, 255), (106, 147, 168)
STALE_S = 1.0                    # no new game time for this long: the game is paused, in a menu, or closed
DOT_RATE = (2.0, 12.0)           # dots per second on the line while ABS / TC is working: the lightest and the hardest hit
TC_CUT_FULL = 0.6                # TC taking this much of the throttle away counts as a hard hit
ABS_PULSES_FULL = 12.0           # ABS switching on this many times a second counts as a hard hit
PANEL, PANEL_LINE = (8, 22, 34), (14, 60, 82)          # the boxes inside the delta bar and sectors overlays, and their thin outline
BRIGHT, BORDER = (235, 252, 255), (10, 70, 92)
DOT_COLOR = {"abs": (255, 255, 255), "tc": (255, 236, 0)}      # white dots on the orange brake line, yellow dots on the cyan throttle line: both stand out from their line

_KERNEL = np.array([1, 4, 6, 4, 1], dtype=float) / 16.0


def _font(size: float):
    for name in ("bahnschrift.ttf", "segoeuib.ttf", "arial.ttf"):
        try:
            return ImageFont.truetype(name, int(size * S))
        except OSError:
            continue
    return ImageFont.load_default()


def _alive(pid: int) -> bool:
    """Is the program with this process number still running?"""
    if sys.platform != "win32":
        return True
    k = ctypes.windll.kernel32
    k.OpenProcess.restype = ctypes.c_void_p
    handle = k.OpenProcess(0x00100000, 0, pid)                    # SYNCHRONIZE
    if not handle:
        return False
    try:
        return k.WaitForSingleObject(ctypes.c_void_p(handle), 0) == 0x102     # WAIT_TIMEOUT: still running
    finally:
        k.CloseHandle(ctypes.c_void_p(handle))


def _frame(d, w: int, h: int, bracket: int = 14) -> None:
    """The thin border and bright corner brackets all overlays have (w, h in window pixels; d draws at S times that)."""
    W2, H2 = w * S, h * S
    d.rectangle([0, 0, W2 - 1, H2 - 1], outline=BORDER, width=S)
    b = bracket * S
    for (cx, cy, sx, sy) in ((0, 0, 1, 1), (W2 - 1, 0, -1, 1), (0, H2 - 1, 1, -1), (W2 - 1, H2 - 1, -1, -1)):
        d.line([(cx, cy + sy * b), (cx, cy), (cx + sx * b, cy)], fill=CYAN, width=2 * S)
    if w > 330:
        d.line([(30 * S, 0), (W2 - 30 * S, 0)], fill=(0, 140, 170, 255), width=S)


class BaseOverlay:
    """The window part that all overlays share: a frameless always-on-top window that never takes the keyboard from the game, that you drag with the
    left mouse button (the position is remembered under `pos_key`), and that closes itself when SimTracker closes."""

    def __init__(self, size, pos_key, default_pos, read=None, read_name="read", seconds: float | None = None):
        import tkinter as tk
        if sys.platform == "win32":
            try:
                ctypes.windll.shcore.SetProcessDpiAwareness(1)          # sharp drawing, and positions in real pixels
            except Exception:
                pass
        self.size, self.pos_key = size, pos_key
        self.live = None if read else Live()
        self.read = read or getattr(self.live, read_name)
        self.deadline = time.time() + seconds if seconds else None
        self.parent = int(sys.argv[sys.argv.index("--parent") + 1]) if "--parent" in sys.argv else None
        self.running = True
        root = self.root = tk.Tk()
        root.title("SimTracker overlay")
        root.overrideredirect(True)
        root.attributes("-topmost", True)
        root.attributes("-alpha", 0.94)
        sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
        pos = settings.load().get(pos_key) or {}
        w, h = size
        x = min(max(int(pos.get("x", default_pos[0] if default_pos[0] >= 0 else sw // 2 - w // 2)), 0), max(sw - w, 0))
        y = min(max(int(pos.get("y", default_pos[1] if default_pos[1] >= 0 else sh - h - 90)), 0), max(sh - h, 0))
        root.geometry(f"{w}x{h}+{x}+{y}")
        self.canvas = tk.Canvas(root, width=w, height=h, bg="#040c14", highlightthickness=0, cursor="fleur")
        self.canvas.pack()
        self.image_item = self.canvas.create_image(0, 0, anchor="nw")
        self.photo = None
        self.menu = tk.Menu(root, tearoff=0)
        self.menu.add_command(label="Close overlay", command=self.close)
        self.drag = (0, 0)
        self.canvas.bind("<ButtonPress-1>", self._press)
        self.canvas.bind("<B1-Motion>", self._move)
        self.canvas.bind("<ButtonRelease-1>", self._release)
        self.canvas.bind("<Button-3>", lambda e: self.menu.tk_popup(e.x_root, e.y_root))
        root.update_idletasks()
        self._no_focus()

    def _show(self, img) -> None:
        """Put a finished picture (drawn at S times the window size) on the window."""
        self.photo = ImageTk.PhotoImage(img)
        self.canvas.itemconfig(self.image_item, image=self.photo)

    # -- window behaviour --
    def _no_focus(self) -> None:
        """Clicking the overlay must not take the keyboard from the game, and it should not show up in Alt+Tab."""
        if sys.platform != "win32":
            return
        try:
            u = ctypes.windll.user32
            hwnd = u.GetParent(self.root.winfo_id()) or self.root.winfo_id()
            style = u.GetWindowLongW(hwnd, -20)
            u.SetWindowLongW(hwnd, -20, style | 0x08000000 | 0x00000080)          # WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW
        except Exception:
            pass

    def _keep_on_top(self) -> None:
        self.root.attributes("-topmost", True)
        self.root.lift()
        if self.parent and not _alive(self.parent):               # SimTracker was closed: the overlay goes with it
            return self.close()
        self.root.after(2000, self._keep_on_top)

    def _press(self, e) -> None:
        self.drag = (e.x_root - self.root.winfo_x(), e.y_root - self.root.winfo_y())

    def _move(self, e) -> None:
        self.root.geometry(f"+{e.x_root - self.drag[0]}+{e.y_root - self.drag[1]}")

    def _release(self, _e) -> None:
        settings.save({self.pos_key: {"x": self.root.winfo_x(), "y": self.root.winfo_y()}})

    def close(self) -> None:
        self.running = False
        time.sleep(0.03)
        if self.live:
            self.live.close()
        self.root.destroy()


class PedalsOverlay(BaseOverlay):
    def __init__(self, read=None, seconds: float | None = None):
        super().__init__((W, H), "overlay", (24, -1), read, "read", seconds)
        self.samples: deque = deque()               # (game time, throttle, brake)
        self.dots = {"abs": deque(), "tc": deque()}  # game times at which a dot sits on the brake / throttle line
        self.dot_state = {"abs": {"phase": 1.0, "level": 0.0}, "tc": {"phase": 1.0, "level": 0.0}}
        self.abs_edges: deque = deque()              # when ABS switched on, to tell how fast it pulses
        self.prev: dict | None = None
        self.lock = threading.Lock()
        self.last_t, self.last_new = None, 0.0
        self.latest: dict | None = None
        self.connected = False
        self.f_big, self.f_mid, self.f_small = _font(26), _font(12), _font(10.5)
        threading.Thread(target=self._sample_loop, daemon=True).start()      # reads the game about 200 times a second, so no ABS pulse is missed
        self._tick()
        self._keep_on_top()

    # -- data --
    def _sample_loop(self) -> None:
        while self.running:
            try:
                d = self.read()
                now = time.time()
                with self.lock:
                    self.connected = d is not None
                    if d and d["t"] != self.last_t:
                        self._ingest(d, now)
                    self.latest = d if d and now - self.last_new < STALE_S else None
            except Exception:
                pass
            time.sleep(0.004)

    def _ingest(self, d: dict, now: float) -> None:
        """Keep a new reading, and decide where ABS and TC dots go: faster the harder it hits. Called with the lock held."""
        t = d["t"]
        if self.samples and t < self.samples[-1][0]:                # the game time went backwards: a new session started
            for q in (self.samples, self.dots["abs"], self.dots["tc"], self.abs_edges):
                q.clear()
            self.prev = None
        dt = min(max(t - self.prev["t"], 0.0), 0.1) if self.prev else 0.0
        self.last_t, self.last_new = t, now
        self.samples.append((t, d["throttle"], d["brake"]))
        if d.get("abs_active") and not (self.prev or {}).get("abs_active"):
            self.abs_edges.append(t)
        while self.abs_edges and self.abs_edges[0] < t - 0.25:
            self.abs_edges.popleft()
        # how hard: TC by the share of the throttle it takes away, ABS by how fast it pulses on and off
        tc_level = 0.0
        if d.get("tc_active") and d.get("throttle_after_tc") is not None:
            tc_level = min(max(d["throttle"] - d["throttle_after_tc"], 0.0) / TC_CUT_FULL, 1.0)
        abs_level = max(0.25, min(len(self.abs_edges) / 0.25 / ABS_PULSES_FULL, 1.0)) if d.get("abs_active") else 0.0
        for key, active, level in (("tc", d.get("tc_active"), tc_level), ("abs", d.get("abs_active"), abs_level)):
            st = self.dot_state[key]
            if not active:
                st["phase"], st["level"] = 1.0, 0.0                 # the next hit puts a dot at once
                continue
            st["level"] = level if not st["level"] else st["level"] + (level - st["level"]) * min(dt / 0.08, 1.0)
            st["phase"] += (DOT_RATE[0] + (DOT_RATE[1] - DOT_RATE[0]) * st["level"]) * dt
            if st["phase"] >= 1.0:
                st["phase"] -= 1.0
                self.dots[key].append(t)
        self.prev = d
        horizon = t - HISTORY_S - 2
        while self.samples and self.samples[0][0] < horizon:
            self.samples.popleft()
        for q in self.dots.values():
            while q and q[0] < horizon:
                q.popleft()

    def _tick(self) -> None:
        now = time.time()
        if self.deadline and now > self.deadline:
            return self.close()
        self._draw(now)
        self.root.after(14, self._tick)

    def _curves(self, now: float):
        """Throttle and brake on an even time grid, ending DELAY_S behind the newest reading, lightly smoothed. Returns (times, throttle, brake, head).

        The grid points sit at fixed moments of game time (multiples of STEP_S), and the smoothing only ever uses real neighbours, so a point of the
        line keeps its height while it scrolls by. (A grid that moved along with the clock made the line, and the dots on it, shimmer.)"""
        with self.lock:
            s = np.array(self.samples, dtype=float)
            last_t, last_new = self.last_t, self.last_new
        newest = s[-1, 0]
        head = min(last_t + (now - last_new), newest + 0.05) - DELAY_S          # the game clock, estimated between readings
        k0, k1 = int(np.ceil((head - HISTORY_S) / STEP_S)), int(np.floor(head / STEP_S)) + 1
        grid = np.arange(k0 - 2, k1 + 3) * STEP_S                  # two extra points each side, only there to give the smoothing real neighbours
        out = []
        for col in (1, 2):
            y = np.interp(grid, s[:, 0], s[:, col])
            out.append(np.clip(np.convolve(y, _KERNEL, "same")[2:-2], 0.0, 1.0))
        return grid[2:-2], out[0], out[1], head

    # -- drawing --
    def _draw(self, now: float) -> None:
        img = Image.new("RGBA", (W * S, H * S), BG + (255,))
        d = ImageDraw.Draw(img)
        gx0, gx1, gy0, gy1 = PAD * S, (W - PAD) * S, TOP * S, (H - 10) * S
        span = gx1 - gx0
        with self.lock:
            latest, connected, n_samples = self.latest, self.connected, len(self.samples)
            dots = {k: np.array(v, dtype=float) for k, v in self.dots.items()}
        live = latest is not None and n_samples > 3
        glow = None
        if live:
            times, thr, brk, head = self._curves(now)
        for frac in (0.0, 0.5, 1.0):
            y = gy1 - frac * (gy1 - gy0)
            d.line([(gx0, y), (gx1, y)], fill=GRID + (255,), width=1 if frac == 0.5 else S)
        if live:                                                    # vertical marks every two seconds, scrolling with the graph
            first = np.ceil((head - HISTORY_S) / 2.0) * 2.0
            for tt in np.arange(first, head, 2.0):
                x = gx1 - (head - tt) / HISTORY_S * span
                d.line([(x, gy0), (x, gy1)], fill=(10, 36, 52, 255), width=1)

        if live:
            xs = gx1 - (head - times) / HISTORY_S * span
            pts = {}
            for key, v in (("thr", thr), ("brk", brk)):
                pts[key] = list(zip(xs.tolist(), (gy1 - v * (gy1 - gy0)).tolist()))
            fill = Image.new("RGBA", img.size, (0, 0, 0, 0))
            fd = ImageDraw.Draw(fill)
            fd.polygon(pts["thr"] + [(gx1, gy1), (gx0, gy1)], fill=CYAN + (38,))
            fd.polygon(pts["brk"] + [(gx1, gy1), (gx0, gy1)], fill=ORANGE + (58,))
            img = Image.alpha_composite(img, fill)
            d = ImageDraw.Draw(img)
            glow = Image.new("RGB", (W, H), (0, 0, 0))                 # the glow is made at the final size (cheaper), and added at the end
            gd = ImageDraw.Draw(glow)
            gd.line([(x / S, y / S) for x, y in pts["thr"]], fill=CYAN, width=5)
            gd.line([(x / S, y / S) for x, y in pts["brk"]], fill=ORANGE, width=5)
            glow = glow.filter(ImageFilter.GaussianBlur(3)).point(lambda v: int(v * 0.85))
            d.line(pts["thr"], fill=CYAN, width=2 * S, joint="curve")
            d.line(pts["brk"], fill=(255, 112, 80), width=2 * S, joint="curve")
            for key, line_pts in (("abs", brk), ("tc", thr)):       # dots on the line where ABS / TC is working: closer together the harder it hits
                tt = dots[key]
                tt = tt[(tt >= times[0]) & (tt <= times[-1])]
                if len(tt):
                    dx = gx1 - (head - tt) / HISTORY_S * span
                    dy = gy1 - np.interp(tt, times, line_pts) * (gy1 - gy0)
                    r = 2.3 * S
                    for x, y in zip(dx.tolist(), dy.tolist()):
                        d.ellipse([x - r, y - r, x + r, y + r], fill=DOT_COLOR[key], outline=BG, width=1)
            x, y = pts["thr"][-1]                                    # a bright dot where the line is being drawn
            d.ellipse([x - 3 * S, y - 3 * S, x + 3 * S, y + 3 * S], fill=(220, 252, 255))
            x, y = pts["brk"][-1]
            d.ellipse([x - 3 * S, y - 3 * S, x + 3 * S, y + 3 * S], fill=(255, 190, 170))
        else:
            msg = "WAITING FOR LE MANS ULTIMATE" if not connected else "NOT DRIVING"
            d.text((W * S / 2, (gy0 + gy1) / 2), msg, fill=DIM, font=self.f_mid, anchor="mm")

        # header: pedal names, speed and gear
        d.rectangle([PAD * S, 12 * S, PAD * S + 7 * S, 19 * S], fill=CYAN)
        d.text((PAD * S + 12 * S, 15.5 * S), "THROTTLE", fill=TEXT, font=self.f_small, anchor="lm")
        d.rectangle([(PAD + 84) * S, 12 * S, (PAD + 91) * S, 19 * S], fill=ORANGE)
        d.text(((PAD + 96) * S, 15.5 * S), "BRAKE", fill=TEXT, font=self.f_small, anchor="lm")
        if latest:
            speed, gear = latest["speed"], latest["gear"]
            d.text(((W - PAD - 38) * S, 22 * S), f"{speed:.0f}", fill=BRIGHT, font=self.f_big, anchor="rm")
            d.text(((W - PAD - 34) * S, 26 * S), "KM/H", fill=CYAN, font=self.f_small, anchor="lm")
            g = "R" if gear < 0 else "N" if gear == 0 else str(gear)
            bx = (W - PAD - 160) * S
            d.polygon([(bx + 6 * S, 8 * S), (bx + 30 * S, 8 * S), (bx + 30 * S, 28 * S), (bx, 28 * S), (bx, 14 * S)], outline=CYAN, width=S)
            d.text((bx + 16 * S, 18.5 * S), g, fill=BRIGHT, font=self.f_mid, anchor="mm")

        _frame(d, W, H)
        out = img.convert("RGB").reduce(S)
        if glow is not None:
            out = ImageChops.add(out, glow)
        self._show(out)


# ======================================================================================================================================
# The lap overlays: delta bar and sectors. Both follow the lap with a tracker from lapclock.py.
# ======================================================================================================================================

def _fmt_lap(sec) -> str:
    if sec is None or sec <= 0:
        return "–"
    m = int(sec // 60)
    return f"{m}:{sec - 60 * m:06.3f}"


def _fmt_gap(v) -> str:
    return "–" if v is None else f"{v:+.3f}"


def _gap_color(v):
    if v is None:
        return DIM
    return TEXT if abs(v) < 0.0005 else CYAN if v < 0 else ORANGE          # ahead (negative) cyan, behind (positive) orange


def _port() -> int:
    return int(sys.argv[sys.argv.index("--port") + 1]) if "--port" in sys.argv else 8765


class LapOverlay(BaseOverlay):
    """Shared by the delta bar and the sectors: the reading loop and the tracker that follows the lap."""

    def __init__(self, size, pos_key, default_pos, read=None, seconds: float | None = None, read_name="read_lap"):
        super().__init__(size, pos_key, default_pos, read, read_name, seconds)
        self.lock = threading.Lock()
        self.tracker = self._make_tracker()
        self.latest: dict | None = None
        self.connected = False
        self.last_new = 0.0
        self.f_mid, self.f_small = _font(12), _font(10.5)
        threading.Thread(target=self._sample_loop, daemon=True).start()
        self._tick()
        self._keep_on_top()

    def _make_tracker(self) -> LapTracker:
        raise NotImplementedError

    def _sample_loop(self) -> None:
        while self.running:
            try:
                d = self.read()
                now = time.time()
                with self.lock:
                    self.connected = d is not None
                    if d and self.tracker.update(d):
                        self.last_new = now
                    self.latest = d if d and now - self.last_new < STALE_S else None
            except Exception:
                pass
            time.sleep(0.004)

    def _tick(self) -> None:
        now = time.time()
        if self.deadline and now > self.deadline:
            return self.close()
        self._draw()
        self.root.after(14, self._tick)


class DeltaBarOverlay(LapOverlay):
    """A thin strip: the gap to your best lap of this session as a small number over the centre line, and a bar that grows left when you are behind
    and right when you are ahead."""
    WIDTH, HEIGHT = 240, 30
    RANGE_S = 1.0                      # the bar is full at this many seconds ahead or behind

    def __init__(self, read=None, seconds=None):
        super().__init__((self.WIDTH, self.HEIGHT), "overlay_delta", (-1, -1), read, seconds)

    def _make_tracker(self) -> LapTracker:
        return SessionBestTracker()

    def _draw(self) -> None:
        w, h = self.size
        img = Image.new("RGBA", (w * S, h * S), BG + (255,))
        d = ImageDraw.Draw(img)
        with self.lock:
            connected, driving, delta = self.connected, self.latest is not None, self.tracker.delta
        bx0, bx1, by0, by1 = 9 * S, (w - 9) * S, 16 * S, 25 * S
        mid = (bx0 + bx1) // 2
        d.rectangle([bx0, by0, bx1, by1], fill=PANEL, outline=PANEL_LINE, width=S)
        for sec in (-0.5, 0.5):
            x = mid + sec / self.RANGE_S * (bx1 - mid)
            d.line([(x, by1 - 3 * S), (x, by1)], fill=(24, 90, 116, 255), width=S)
        glow = None
        if connected and driving and delta is not None:
            clamped = max(-self.RANGE_S, min(self.RANGE_S, delta))
            x = mid - clamped / self.RANGE_S * (bx1 - mid)
            color = _gap_color(delta)
            lo, hi = (x, mid) if x < mid else (mid, x)
            glow = Image.new("RGB", (w, h), (0, 0, 0))
            ImageDraw.Draw(glow).rectangle([lo / S, by0 / S, hi / S, by1 / S], fill=color)
            glow = glow.filter(ImageFilter.GaussianBlur(3)).point(lambda v: int(v * 0.8))
            d.rectangle([lo, by0 + S, hi, by1 - S], fill=color)
            d.line([(x, by0 - S), (x, by1 + S)], fill=BRIGHT, width=2 * S)
            d.text((mid, 8 * S), _fmt_gap(delta), fill=color, font=self.f_small, anchor="mm")       # the number sits over the centre line
        else:
            text = "WAITING" if not connected else "PAUSED" if not driving else "NO LAP YET"
            d.text((mid, 8 * S), text, fill=DIM, font=self.f_small, anchor="mm")
        d.line([(mid, by0 - 2 * S), (mid, by1 + 2 * S)], fill=CYAN, width=S)
        _frame(d, w, h, 6)
        out = img.convert("RGB").reduce(S)
        if glow is not None:
            out = ImageChops.add(out, glow)
        self._show(out)


class SectorsOverlay(LapOverlay):
    """A compact list: one row per sector (tag, time, gap) with the sector you are in filling up as you drive it, and a small card with best, last
    and reference lap."""
    WIDTH, HEIGHT = 262, 168
    ROW_H = 26

    def __init__(self, read=None, seconds=None, client=None):
        self.client = client or RefClient(_port())
        self.ref_key, self.ref_token, self.ref_label = None, "", None
        super().__init__((self.WIDTH, self.HEIGHT), "overlay_sectors", (24, -1), read, seconds)
        threading.Thread(target=self._ref_loop, daemon=True).start()

    def _make_tracker(self) -> LapTracker:
        return LapTracker(on_lines=self._lines_changed)

    def _ref_loop(self) -> None:
        """Ask the dashboard which lap to compare with, again and again: you may pick another lap there."""
        while self.running:
            try:
                with self.lock:
                    d = self.tracker.d_info
                if d and d["track"]:
                    self._ask_reference(d)
            except Exception:
                pass
            time.sleep(2.0 if self.ref_key else 1.0)

    def _ask_reference(self, d: dict) -> None:
        key = (d["track"], d["car_class"], round(d["track_len"]))
        answer = self.client.fetch(d, self.ref_token if key == self.ref_key else "")
        if answer is None or answer.get("same"):
            return
        ref = answer.get("ref")
        with self.lock:
            self.ref_key, self.ref_token = key, answer.get("token", "")
            self.ref_label = ref["label"] if ref else None
            self.tracker.set_reference(Reference(ref) if ref else None, answer.get("lines"))

    def _lines_changed(self, lines) -> None:
        threading.Thread(target=self.client.post_lines, args=(self.tracker.d_info, lines), daemon=True).start()

    def _draw(self) -> None:
        w, h = self.size
        img = Image.new("RGBA", (w * S, h * S), BG + (255,))
        d = ImageDraw.Draw(img)
        with self.lock:
            tr = self.tracker
            waiting = "WAITING FOR LE MANS ULTIMATE" if not self.connected else "NOT DRIVING" if self.latest is None else None
            shown, running, sector, progress = [dict(s) for s in tr.shown], tr.running_sector_delta(), tr.sector if tr.timing else None, tr.sector_progress()
            last, best, ref, label = dict(tr.last), tr.best_time, tr.ref, self.ref_label
        d.text((12 * S, 14 * S), "DELTA", fill=CYAN, font=self.f_mid, anchor="lm")
        d.text(((w - 12) * S, 14 * S), ("vs " + label[:22]) if label else "no reference lap", fill=DIM, font=self.f_small, anchor="rm")
        if waiting is not None:
            d.text((w * S / 2, 84 * S), waiting, fill=DIM, font=self.f_small, anchor="mm")
            _frame(d, w, h, 8)
            return self._show(img.convert("RGB").reduce(S))
        x0, x1 = 10 * S, (w - 10) * S
        for i in range(3):
            y0 = (26 + i * (self.ROW_H + 3)) * S
            y1 = y0 + self.ROW_H * S
            active = i == sector
            s = shown[i]
            gap_v = (running if running is not None else s["delta"]) if active else s["delta"]
            color = _gap_color(gap_v)
            d.rectangle([x0, y0, x1, y1], fill=PANEL, outline=CYAN if active else GRID, width=S)
            tag_w = 40 * S                                              # the tag: a glow of the gap's colour fading to the right
            for k in range(tag_w if gap_v is not None else 0):
                strength = int(90 * (1 - k / tag_w)) / 255
                d.line([(x0 + S + k, y0 + S), (x0 + S + k, y1 - S)], fill=tuple(int(p + (c - p) * strength) for p, c in zip(PANEL, color)))
            if active and progress is not None:                         # the sector you are in fills up as you go through it
                px = x0 + tag_w + int(progress * (x1 - x0 - tag_w - S))
                d.rectangle([x0 + tag_w, y0 + S, px, y1 - S], fill=(0, 70, 88, 255))
            d.text((x0 + 12 * S, (y0 + y1) / 2), f"S{i + 1}", fill=color if gap_v is not None else (TEXT if active else DIM), font=self.f_mid, anchor="lm")
            d.text(((x0 + x1) / 2 + 2 * S, (y0 + y1) / 2), _fmt_lap(s["time"]), fill=TEXT if s["time"] else DIM, font=self.f_mid, anchor="mm")
            d.text((x1 - 8 * S, (y0 + y1) / 2), _fmt_gap(gap_v), fill=color, font=self.f_mid, anchor="rm")
        cy0, cy1 = 26 * S + 3 * (self.ROW_H + 3) * S + 4 * S, (h - 8) * S
        d.rectangle([x0, cy0, x1, cy1], fill=PANEL, outline=GRID, width=S)
        ref_time = ref.lap_time if ref else None
        best_gap = best - ref_time if best is not None and ref_time is not None else None
        cw = (x1 - x0) / 3
        for i, (name, t, gap) in enumerate((("BEST", best, best_gap), ("LAST", last["time"], last["delta"]), ("REF", ref_time, None))):
            cx = x0 + cw * (i + 0.5)
            d.text((cx, cy0 + 9 * S), name, fill=DIM, font=self.f_small, anchor="mm")
            d.text((cx, cy0 + 22 * S), _fmt_lap(t), fill=TEXT if t else DIM, font=self.f_mid, anchor="mm")
            d.text((cx, cy0 + 35 * S), "REF" if name == "REF" else _fmt_gap(gap), fill=_gap_color(gap), font=self.f_small, anchor="mm")
        _frame(d, w, h, 8)
        self._show(img.convert("RGB").reduce(S))


class BrakesOverlay(LapOverlay):
    """The brake bias now, and after each lap one change to make (or none) with a short reason, and what your last change did."""
    WIDTH, HEIGHT = 262, 66

    def __init__(self, read=None, seconds=None):
        self.drawn = None
        super().__init__((self.WIDTH, self.HEIGHT), "overlay_brakes", (-1, 24), read, seconds, "read_brakes")

    def _make_tracker(self) -> BrakeCoach:
        return BrakeCoach()

    def _lines(self) -> tuple:
        """What to show: (the big text, its colour, the reason, the line at the bottom)."""
        c = self.tracker
        if not self.connected:
            return "WAITING FOR THE GAME", DIM, "", ""
        if c.bias is None:
            return "DRIVE OUT", DIM, f"Advice comes after {LAPS_NEEDED} full laps", ""
        if c.advice is None:
            return f"{c.bias:.1f}", TEXT, f"Measuring: {c.laps} of {LAPS_NEEDED} full laps", ""
        to, result = c.advice["to"], c.advice["result"] or ""
        return (f"{c.bias:.1f}  >  {to:.1f}", ORANGE, c.advice["why"], result) if to is not None else (f"{c.bias:.1f}  KEEP", CYAN, c.advice["why"], result)

    def _draw(self) -> None:
        with self.lock:
            lines = self._lines()
        if lines == self.drawn:                          # it changes once a lap: no need to draw it again and again
            return
        self.drawn = lines
        big, color, why, result = lines
        w, h = self.size
        img = Image.new("RGBA", (w * S, h * S), BG + (255,))
        d = ImageDraw.Draw(img)
        d.text((10 * S, 16 * S), "BRAKE BIAS", fill=DIM, font=self.f_small, anchor="lm")
        d.text(((w - 10) * S, 16 * S), big, fill=color, font=_font(17 if self.tracker.bias is not None else 12), anchor="rm")
        d.text((10 * S, 36 * S), why, fill=TEXT, font=self.f_mid, anchor="lm")
        d.text((10 * S, 53 * S), result, fill=DIM, font=self.f_small, anchor="lm")
        _frame(d, w, h, 8)
        self._show(img.convert("RGB").reduce(S))


OVERLAYS = {"pedals": PedalsOverlay, "delta": DeltaBarOverlay, "sectors": SectorsOverlay, "brakes": BrakesOverlay}


def run(kind: str = "pedals", seconds: float | None = None) -> None:
    OVERLAYS[kind](seconds=seconds).root.mainloop()
