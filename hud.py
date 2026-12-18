"""The animated "core" at the top of the Jarvis window.

An arc-reactor style display drawn on a Tk canvas at ~30 fps:
    idle       slow cyan breathing, rings turning gently
    listening  radial bars and side waveforms follow the live microphone volume
    thinking   violet, rings spin fast, orbiting particles speed up
    speaking   teal, a rhythmic pulse while Jarvis talks
    error      red flicker, then calm

Every shape is created once and only moved/recoloured each frame, so it stays light on the CPU, and
the animation stops completely while the window is hidden.
"""
import math
import random
import time
import tkinter as tk

BG = "#05070d"
GRID = "#0a1420"

MODE_COLOURS = {  # (main, secondary)
    "idle": ("#00bcd4", "#1a5fb4"),
    "listening": ("#00e5ff", "#00ffa3"),
    "thinking": ("#b388ff", "#536dfe"),
    "speaking": ("#1de9b6", "#00b0ff"),
    "done": ("#00e5ff", "#1de9b6"),
    "error": ("#ff3d57", "#ff9100"),
}
MODE_LABELS = {
    "idle": "STANDING BY", "listening": "LISTENING", "thinking": "PROCESSING",
    "speaking": "RESPONDING", "done": "READY", "error": "ATTENTION",
}

BARS = 72
PARTICLES = 26
FPS = 30


def _hex_to_rgb(colour: str) -> tuple[float, float, float]:
    colour = colour.lstrip("#")
    return tuple(int(colour[i:i + 2], 16) for i in (0, 2, 4))


def _rgb_to_hex(rgb) -> str:
    return "#%02x%02x%02x" % tuple(max(0, min(255, int(v))) for v in rgb)


def _mix(a, b, t: float):
    return tuple(x + (y - x) * t for x, y in zip(a, b))


def _dim(rgb, amount: float):
    """Blend a colour toward the background: amount 0 = background, 1 = full colour."""
    return _mix(_hex_to_rgb(BG), rgb, amount)


class Reactor:
    def __init__(self, parent: tk.Widget, width: int, height: int, scale: float):
        self.w, self.h, self.s = width, height, scale
        self.cx, self.cy = width / 2, (height - 28 * scale) / 2 + 2 * scale
        self.R = 42 * scale  # radius where the bars start
        self.canvas = tk.Canvas(parent, width=width, height=height, bg=BG, highlightthickness=0)

        self.mode = "idle"
        self.speaking = False
        self._level_in = 0.0  # latest loudness from the microphone, 0..1 (set from any thread)
        self.level = 0.0      # smoothed loudness used for drawing
        self._colour = _hex_to_rgb(MODE_COLOURS["idle"][0])
        self._colour2 = _hex_to_rgb(MODE_COLOURS["idle"][1])
        self._spin = 0.0
        self._t0 = time.monotonic()
        self._running = False
        self._error_until = 0.0
        self._build()

    # ------------------------------------------------------------------ inputs
    def feed_level(self, rms: float) -> None:
        """Microphone loudness (RMS of 16-bit audio). Called from the audio thread."""
        # Speech is roughly 300-6000 RMS; a log curve makes quiet voices still visibly move the bars.
        self._level_in = max(0.0, min(1.0, math.log10(max(rms, 1) / 120) / math.log10(40)))

    def set_mode(self, mode: str) -> None:
        if mode == "error":
            self._error_until = time.monotonic() + 1.2
        self.mode = mode if mode in MODE_COLOURS else "idle"
        if mode != "listening":
            self._level_in = 0.0

    # ------------------------------------------------------------------- build
    def _build(self) -> None:
        c, s, cx, cy, R = self.canvas, self.s, self.cx, self.cy, self.R
        # faint grid
        step = int(22 * s)
        for x in range(0, self.w, step):
            c.create_line(x, 0, x, self.h, fill=GRID)
        for y in range(0, self.h, step):
            c.create_line(0, y, self.w, y, fill=GRID)
        # moving scan line
        self.scan = c.create_line(0, 0, self.w, 0, fill="#0d2a3a", width=max(1, int(2 * s)))
        # side waveforms (left and right of the core)
        self.waves = [c.create_line(0, 0, 0, 0, fill="#00bcd4", width=max(1, int(1.6 * s)), smooth=True)
                      for _ in range(4)]
        # outer tick ring
        self.ticks = []
        outer = R + 44 * s
        for i in range(60):
            a = math.radians(i * 6)
            long = i % 5 == 0
            r1, r2 = outer, outer + (7 if long else 3) * s
            self.ticks.append(c.create_line(cx + r1 * math.cos(a), cy + r1 * math.sin(a),
                                            cx + r2 * math.cos(a), cy + r2 * math.sin(a),
                                            fill="#123", width=max(1, int((2 if long else 1) * s))))
        # rotating arc segments: (radius, width, segments, length°, speed)
        self.arcs = []
        for radius, width, segs, length, speed in ((R + 36 * s, 3, 3, 62, 0.9), (R + 27 * s, 2, 4, 34, -1.6),
                                                   (R + 19 * s, 1.5, 2, 120, 2.4)):
            for k in range(segs):
                item = c.create_arc(cx - radius, cy - radius, cx + radius, cy + radius, start=k * 360 / segs,
                                    extent=length, style="arc", outline="#00bcd4", width=max(1, int(width * s)))
                self.arcs.append((item, k * 360 / segs, speed))
        # radial bars
        self.bars = [c.create_line(0, 0, 0, 0, fill="#00bcd4", width=max(2, int(2.4 * s)), capstyle="round")
                     for _ in range(BARS)]
        self._bar_noise = [random.random() for _ in range(BARS)]
        # orbiting particles: (radius, speed, phase, size)
        self.particles = []
        for _ in range(PARTICLES):
            spec = (R + random.uniform(8, 58) * s, random.uniform(0.3, 1.4) * random.choice((-1, 1)),
                    random.uniform(0, math.tau), random.uniform(1.2, 2.6) * s)
            self.particles.append((c.create_oval(0, 0, 0, 0, fill="#00e5ff", outline=""), spec))
        # glowing core: halo rings, body, bright centre
        self.halos = [c.create_oval(0, 0, 0, 0, outline="#0b3a46", width=max(1, int(w * s)))
                      for w in (6, 3, 1.5)]
        self.core = c.create_oval(0, 0, 0, 0, fill="#062a33", outline="#00e5ff", width=max(1, int(2 * s)))
        self.core_inner = c.create_oval(0, 0, 0, 0, fill="#00e5ff", outline="")
        # text
        self.label = c.create_text(cx, self.h - 13 * s, text="STANDING BY", fill="#00bcd4",
                                   font=("Bahnschrift SemiBold", 10), anchor="center")
        self.corner_l = c.create_text(14 * s, 14 * s, text="◈ J.A.R.V.I.S", fill="#00bcd4",
                                      font=("Bahnschrift SemiBold", 10), anchor="w")
        self.corner_r = c.create_text(self.w - 14 * s, 14 * s, text="", fill="#2b6a7a",
                                      font=("Bahnschrift", 9), anchor="e")
        self.readout = c.create_text(self.w - 14 * s, self.h - 13 * s, text="", fill="#2b6a7a",
                                     font=("Bahnschrift", 8), anchor="e")
        # corner brackets for the HUD frame
        b = 14 * s
        for x, y, dx, dy in ((4, 4, 1, 1), (self.w - 4, 4, -1, 1), (4, self.h - 4, 1, -1),
                             (self.w - 4, self.h - 4, -1, -1)):
            c.create_line(x, y + dy * b, x, y, x + dx * b, y, fill="#0f4c5c", width=max(1, int(2 * s)))

    # ----------------------------------------------------------------- animate
    def start(self) -> None:
        if not self._running:
            self._running = True
            self._frame()

    def stop(self) -> None:
        self._running = False

    def _frame(self) -> None:
        if not self._running:
            return
        try:
            self._draw()
        except tk.TclError:  # window closed
            self._running = False
            return
        self.canvas.after(int(1000 / FPS), self._frame)

    def _draw(self) -> None:
        c, s, cx, cy, R = self.canvas, self.s, self.cx, self.cy, self.R
        t = time.monotonic() - self._t0
        mode = "speaking" if self.speaking and self.mode != "listening" else self.mode
        if time.monotonic() < self._error_until:
            mode = "error"

        # loudness: live mic while listening, a synthetic voice rhythm while speaking
        if mode == "listening":
            target = self._level_in
        elif mode == "speaking":
            target = 0.35 + 0.3 * abs(math.sin(t * 7.3)) * abs(math.sin(t * 2.1 + 1))
        elif mode == "thinking":
            target = 0.18 + 0.08 * math.sin(t * 5)
        else:
            target = 0.06 + 0.04 * math.sin(t * 1.4)  # breathing
        self.level += (target - self.level) * (0.45 if target > self.level else 0.15)
        lv = self.level

        # colours glide toward the mode's palette
        main, second = MODE_COLOURS[mode]
        self._colour = _mix(self._colour, _hex_to_rgb(main), 0.12)
        self._colour2 = _mix(self._colour2, _hex_to_rgb(second), 0.12)
        col, col2 = self._colour, self._colour2
        bright, dim, faint = _rgb_to_hex(col), _rgb_to_hex(_dim(col, 0.45)), _rgb_to_hex(_dim(col, 0.2))
        if mode == "error" and int(t * 12) % 2:
            bright = _rgb_to_hex(_dim(col, 0.6))

        speed = {"thinking": 4.0, "listening": 1.6 + 3 * lv, "speaking": 2.0}.get(mode, 0.7)
        self._spin += speed

        # scan line
        y = (t * 38 * s) % self.h
        c.coords(self.scan, 0, y, self.w, y)
        c.itemconfigure(self.scan, fill=_rgb_to_hex(_dim(col, 0.12)))

        # side waveforms
        span = cx - R - 70 * s
        for n, item in enumerate(self.waves):
            side = -1 if n < 2 else 1
            phase = t * (3 + n) + n * 1.7
            amp = (4 + 34 * lv * (1 if n % 2 == 0 else 0.6)) * s
            pts = []
            for i in range(28):
                f = i / 27
                x = (cx - R - 64 * s - f * span) if side < 0 else (cx + R + 64 * s + f * span)
                fade = math.sin(f * math.pi) * (1 - 0.6 * f)
                pts += [x, cy + math.sin(f * 9 + phase) * amp * fade]
            c.coords(item, *pts)
            c.itemconfigure(item, fill=bright if n % 2 == 0 else _rgb_to_hex(_dim(col2, 0.7)))

        # ticks: a bright "sweep" travelling round
        sweep = (self._spin * 0.8) % 60
        for i, item in enumerate(self.ticks):
            d = min(abs(i - sweep), 60 - abs(i - sweep))
            c.itemconfigure(item, fill=bright if d < 1.5 else (dim if d < 5 else faint))

        # rotating arcs
        for item, base, sp in self.arcs:
            c.itemconfigure(item, start=(base + self._spin * sp) % 360,
                            outline=bright if sp > 0 else _rgb_to_hex(_dim(col2, 0.8)))

        # radial bars
        for i, item in enumerate(self.bars):
            a = math.radians(i * 360 / BARS - 90)
            wave = 0.5 + 0.5 * math.sin(i * 0.55 + t * 6) * math.sin(i * 0.17 - t * 2.3)
            if mode == "listening":
                self._bar_noise[i] += (random.random() - self._bar_noise[i]) * 0.35
                length = (3 + 30 * lv * (0.35 + 0.65 * self._bar_noise[i]) + 8 * lv * wave) * s
            else:
                length = (3 + 22 * lv * wave) * s
            r1 = R + 3 * s
            r2 = r1 + length
            c.coords(item, cx + r1 * math.cos(a), cy + r1 * math.sin(a), cx + r2 * math.cos(a), cy + r2 * math.sin(a))
            heat = min(1.0, length / (30 * s))
            c.itemconfigure(item, fill=_rgb_to_hex(_dim(_mix(col, col2, heat), 0.55 + 0.45 * heat)))

        # particles
        pspeed = {"thinking": 3.0, "listening": 1.2 + 2 * lv}.get(mode, 0.6)
        for item, (radius, sp, phase, size) in self.particles:
            a = phase + t * sp * pspeed
            r = radius + math.sin(t * 2 + phase) * 4 * s
            x, y = cx + r * math.cos(a), cy + r * math.sin(a)
            c.coords(item, x - size, y - size, x + size, y + size)
            c.itemconfigure(item, fill=_rgb_to_hex(_dim(col2 if sp > 0 else col, 0.35 + 0.5 * abs(math.sin(a * 3)))))

        # core
        core_r = R * (0.62 + 0.22 * lv)
        for k, item in enumerate(self.halos):
            hr = core_r + (6 + k * 5 + 6 * lv) * s
            c.coords(item, cx - hr, cy - hr, cx + hr, cy + hr)
            c.itemconfigure(item, outline=_rgb_to_hex(_dim(col, 0.12 + 0.12 * (2 - k) + 0.25 * lv)))
        c.coords(self.core, cx - core_r, cy - core_r, cx + core_r, cy + core_r)
        c.itemconfigure(self.core, outline=bright, fill=_rgb_to_hex(_dim(col, 0.14 + 0.2 * lv)))
        inner = core_r * (0.34 + 0.25 * lv + 0.05 * math.sin(t * 4))
        c.coords(self.core_inner, cx - inner, cy - inner, cx + inner, cy + inner)
        c.itemconfigure(self.core_inner, fill=_rgb_to_hex(_mix(col, (255, 255, 255), 0.35 + 0.4 * lv)))

        # text
        dots = "." * (int(t * 3) % 4) if mode in ("listening", "thinking") else ""
        label = MODE_LABELS[mode]
        c.itemconfigure(self.label, text=" ".join(label) + ("  " + dots if dots else ""), fill=bright)
        c.itemconfigure(self.corner_l, fill=bright)
        c.itemconfigure(self.corner_r, text=time.strftime("%H:%M:%S  ·  ONLINE"))
        c.itemconfigure(self.readout, text=f"SIGNAL {int(lv * 100):03d}%" if mode == "listening"
                        else f"CORE {int(50 + 40 * math.sin(t * 0.7)):02d}°")
