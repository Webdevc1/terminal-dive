"""DIVE - cave demo. Alcom swims through an endless cave while a FAKE install runs.

Run:   python dive.py            (Windows Terminal, no packages needed)
       python dive.py --seed 7   (replay one particular cave)
Keys:  1 swim   2 quiet   3 long quiet   4 error   5 finish   L raw log   Q quit
"""
import argparse
import math
import os
import random
import shutil
import sys
import time

FPS = 20
TILE = 16
QUIET_AFTER = 3.0
LONG_QUIET_AFTER = 20.0
BRAILLE = ((0x01, 0x08), (0x02, 0x10), (0x04, 0x20), (0x40, 0x80))


def mix(a, b, t):
    t = max(0.0, min(1.0, t))
    return tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3))


# ------------------------------------------------------------------ the cave
class Cave:
    """Endless cave. A path is carved first, so the diver can never get stuck."""

    def __init__(self, seed):
        rng = random.Random(seed)
        self.perm = list(range(256))
        rng.shuffle(self.perm)
        self.perm *= 2
        self.val = [rng.uniform(-1, 1) for _ in range(256)]
        self.tiles = {}
        self.rows = {}
        self.cavern_y = None  # below this the cave opens into a huge cavern

    def noise(self, x, y):
        xi, yi = math.floor(x), math.floor(y)
        fx, fy = x - xi, y - yi
        fx, fy = fx * fx * (3 - 2 * fx), fy * fy * (3 - 2 * fy)
        p, v = self.perm, self.val
        a, b = p[xi & 255], p[(xi + 1) & 255]
        y0, y1 = yi & 255, (yi + 1) & 255
        top = v[p[a + y0]] * (1 - fx) + v[p[b + y0]] * fx
        bot = v[p[a + y1]] * (1 - fx) + v[p[b + y1]] * fx
        return top * (1 - fy) + bot * fy

    def path_x(self, y):
        return -0.85 * y + 42 * self.noise(y / 85, 3.5)

    def row(self, y):
        """(path x, how slanted the path is, half width) for one row of dots."""
        r = self.rows.get(y)
        if r is None:
            slope = (self.path_x(y + 2) - self.path_x(y - 2)) / 4
            width = 27 + 7 * self.noise(y / 60, 9.5)
            if self.cavern_y is not None and y > self.cavern_y:
                width += (y - self.cavern_y) * 2.2
            r = self.rows[y] = (self.path_x(y), math.hypot(1, slope), width)
        return r

    def is_rock(self, x, y):
        px, slant, width = self.row(y)
        d = abs(x - px) / slant / width
        if d < 0.38:
            return False
        rough = 0.42 * self.noise(x / 21, y / 21) + 0.17 * self.noise(x / 7, y / 7)
        if d + rough < 1:
            return False
        # side pockets and separate chambers
        return self.noise(x / 46 + 50, y / 38 + 50) + 0.25 * rough < 0.42

    def tile(self, tx, ty):
        t = self.tiles.get((tx, ty))
        if t is None:
            x0, y0, n = tx * TILE, ty * TILE, TILE + 2
            g = [[self.is_rock(x0 + i - 1, y0 + j - 1) for i in range(n)] for j in range(n)]
            edge, grain = [], []
            for j in range(1, n - 1):
                for i in range(1, n - 1):
                    if not g[j][i]:
                        continue
                    if not (g[j - 1][i] and g[j + 1][i] and g[j][i - 1] and g[j][i + 1]):
                        edge.append((x0 + i - 1, y0 + j - 1))
                    elif ((x0 + i) * 7349 ^ (y0 + j) * 9151) % 37 == 0:
                        grain.append((x0 + i - 1, y0 + j - 1))
            solid = [r[1:-1] for r in g[1:-1]]
            t = self.tiles[(tx, ty)] = (edge, grain, solid)
        return t

    def rock_at(self, x, y):
        x, y = int(x), int(y)
        return self.tile(x // TILE, y // TILE)[2][y % TILE][x % TILE]

    def open_cavern(self, y):
        self.cavern_y = y
        self.rows = {k: v for k, v in self.rows.items() if k <= y}
        self.tiles = {k: v for k, v in self.tiles.items() if (k[1] + 1) * TILE < y}

    def forget(self, cx, cy, reach):
        if len(self.tiles) > 1500:
            self.tiles = {k: v for k, v in self.tiles.items()
                          if abs(k[0] * TILE - cx) < reach and abs(k[1] * TILE - cy) < reach}


# ---------------------------------------------------------------- the screen
class Canvas:
    def __init__(self, cols, rows):
        self.cols, self.rows = cols, rows
        self.w, self.h = cols * 2, rows * 4
        n = cols * rows
        self.bits, self.rank = [0] * n, [-1] * n
        self.fg = [(0, 0, 0)] * n
        self.bg = [(0, 0, 0)] * rows
        self.text = {}

    def dot(self, x, y, color, rank=0):
        x, y = int(x), int(y)
        if 0 <= x < self.w and 0 <= y < self.h:
            i = (y >> 2) * self.cols + (x >> 1)
            self.bits[i] |= BRAILLE[y & 3][x & 1]
            if rank >= self.rank[i]:
                self.rank[i], self.fg[i] = rank, color

    def line(self, x0, y0, x1, y1, color, rank=0):
        n = int(max(abs(x1 - x0), abs(y1 - y0))) + 1
        for k in range(n + 1):
            self.dot(x0 + (x1 - x0) * k / n, y0 + (y1 - y0) * k / n, color, rank)

    def write(self, col, row, s, color):
        if 0 <= row < self.rows:
            for k, ch in enumerate(s):
                if 0 <= col + k < self.cols:
                    self.text[row * self.cols + col + k] = (ch, color)

    def cell(self, i):
        if i in self.text:
            return self.text[i]
        return (chr(0x2800 + self.bits[i]) if self.bits[i] else " "), self.fg[i]

    def ansi(self):
        out = ["\x1b[H"]
        for r in range(self.rows):
            out.append("\x1b[%d;1H\x1b[48;2;%d;%d;%dm" % ((r + 1,) + self.bg[r]))
            last = None
            for c in range(self.cols):
                ch, fg = self.cell(r * self.cols + c)
                if ch != " " and fg != last:
                    out.append("\x1b[38;2;%d;%d;%dm" % fg)
                    last = fg
                out.append(ch)
        out.append("\x1b[0m")
        return "".join(out)


# ----------------------------------------------------------- the fake install
PACKAGES = ("react vite three gsap tailwindcss typescript eslint zod clsx postcss esbuild "
            "rollup lodash chalk semver ws acorn picomatch nanoid magic-string").split()
FAKE_ERROR = [
    "npm ERR! code ERESOLVE",
    "npm ERR! ERESOLVE unable to resolve dependency tree",
    "npm ERR! (this is a made-up error from the demo, nothing is broken)",
]


class FakeInstall:
    """Stands in for a real command. Same outputs: log lines, status, progress."""
    TOTAL = 180

    def __init__(self, rng):
        self.rng, self.log, self.count = rng, ["$ npm install   (DEMO: nothing is being installed)"], 0
        self.status, self.next, self.auto = "running", 0.0, True
        self.paused, self.last_output, self.skip = False, 0.0, 0.0

    def quiet_for(self, t):
        return t - self.last_output + self.skip

    def update(self, t):
        if self.status != "running":
            return
        if self.auto:
            self.paused = 13 < t < 28
            # the demo shortens the 20s wait so you don't have to sit through it
            self.skip = 13.0 if 20 < t < 28 else 0.0
            if t > 40:
                self.finish()
                return
        if self.paused or t < self.next:
            return
        self.count = min(self.TOTAL - 1, self.count + self.rng.randint(1, 3))
        name = self.rng.choice(PACKAGES)
        self.log.append("added %s@%d.%d.%d" % (name, self.rng.randint(1, 9), self.rng.randint(0, 20), self.rng.randint(0, 9)))
        self.last_output = t
        self.next = t + self.rng.uniform(0.08, 0.5)

    def finish(self):
        self.status, self.count = "done", self.TOTAL
        self.log.append("added %d packages (demo)" % self.TOTAL)

    def fail(self):
        self.status = "error"
        self.log += FAKE_ERROR


# ------------------------------------------------------------------ the scene
SUIT, LAMP, TRIM = (225, 240, 245), (255, 214, 120), (70, 225, 215)
WHALE = [(-62, 2), (-60, -10), (-50, -16), (-30, -17), (-8, -15), (14, -10), (34, -4), (50, -1),
         (60, -9), (70, -11), (63, -1), (70, 8), (59, 5), (49, 3), (30, 8), (8, 13), (-14, 14),
         (-30, 10), (-50, 8), (-58, 7), (-62, 2)]


class Scene:
    def __init__(self, seed):
        self.rng = random.Random(seed)
        self.cave = Cave(seed)
        self.job = FakeInstall(random.Random(seed + 1))
        self.t = self.kick = 0.0
        self.y = 60.0
        self.speed, self.angle = 0.0, 2.3
        self.cling = 0.0            # 0 = on the path, 1 = holding the wall
        self.wall = None
        self.bubbles, self.fish, self.rocks = [], [], []
        self.whale = None
        self.ended = None
        self.show_log = self.closed = False

    def state(self):
        if self.job.status != "running":
            return self.job.status
        q = self.job.quiet_for(self.t)
        return "swim" if q < QUIET_AFTER else "quiet" if q < LONG_QUIET_AFTER else "hold"

    def key(self, k):
        j = self.job
        if k == "q":
            self.closed = True
        elif k == "l":
            self.show_log = not self.show_log
        elif j.status == "running" and k in "12345":
            j.auto = False
            j.paused, j.skip = k in "23", 0.0
            if k == "1":
                j.next = 0
                j.last_output = self.t
            elif k == "2":
                j.last_output = self.t - QUIET_AFTER
            elif k == "3":
                j.last_output = self.t - LONG_QUIET_AFTER
            elif k == "4":
                j.fail()
            elif k == "5":
                j.finish()

    def step(self, dt, view_h):
        self.t += dt
        self.job.update(self.t)
        s = self.state()
        if s in ("done", "error") and self.ended is None:
            self.ended = self.t
            if s == "done":
                self.cave.open_cavern(int(self.y + view_h * 0.55 + 8))
        since = self.t - self.ended if self.ended is not None else 0

        target = {"swim": 21, "quiet": 2.5, "hold": 0, "error": 0, "done": 40 if since < 3.6 else 5}[s]
        self.speed += (target - self.speed) * min(1, dt * 2.2)
        self.y += self.speed * dt * (1 - self.cling) ** 3    # let go of the wall before swimming off
        self.kick += dt * (2 + self.speed * 0.42)
        slope = (self.cave.path_x(self.y + 5) - self.cave.path_x(self.y - 5)) / 10
        goal = math.atan2(1, slope) if s in ("swim", "done") else math.pi / 2 + math.pi
        if s == "done" and since > 4.2:
            goal = 1.5 * math.pi
        self.angle += (goal - self.angle) * min(1, dt * 2.5)

        if s == "hold" and self.wall is None:
            x, y = self.cave.path_x(self.y), self.y
            reach = next((d for d in range(4, 90) if self.cave.rock_at(x - d, y)), 30)
            self.wall = -(reach - 7)
        self.cling += ((1 if s == "hold" else 0) - self.cling) * min(1, dt * 1.6)
        if s != "hold" and self.cling < 0.03:
            self.wall = None

        x, y = self.position()
        if self.rng.random() < dt * (5 if s == "swim" else 2):
            self.bubbles.append([x, y - 3, self.rng.uniform(0, 6)])
        for b in self.bubbles:
            b[1] -= 15 * dt
        self.bubbles = [b for b in self.bubbles if y - b[1] < view_h and not self.cave.rock_at(b[0], b[1])]

        if len(self.fish) < 7 and self.rng.random() < dt * 1.6:
            fy = y + self.rng.uniform(0.1, 0.8) * view_h
            fx = self.cave.path_x(fy) + self.rng.uniform(-14, 14)
            hue = self.rng.choice([(90, 235, 210), (255, 150, 120), (180, 150, 255), (120, 200, 255)])
            self.fish.append([fx, fy, self.rng.choice([-1, 1]) * self.rng.uniform(5, 13), hue, self.rng.uniform(0, 6)])
        for f in self.fish:
            nx = f[0] + f[2] * dt
            if self.cave.rock_at(nx + math.copysign(6, f[2]), f[1]):
                f[2] = -f[2]
            else:
                f[0] = nx
        self.fish = [f for f in self.fish if abs(f[1] - y) < view_h]

        if s == "hold" and self.whale is None:
            self.whale = [x + 175, y + 6]
        if self.whale:
            self.whale[0] -= 34 * dt
            if self.whale[0] < x - 260:
                self.whale = [x + 200, y + 6] if s == "hold" else None

        if s == "error" and since < 2.2:
            for _ in range(2):
                self.rocks.append([x + self.rng.uniform(-60, 60), y - view_h * 0.55, self.rng.uniform(0, 20),
                                   self.rng.randint(1, 4)])
        for r in self.rocks:
            r[2] += 95 * dt
            r[1] += r[2] * dt
        self.cave.forget(x, y, 420)
        if self.ended is not None and since > (3.6 if s == "error" else 10):
            self.closed = True

    def position(self):
        x = self.cave.path_x(self.y)
        bob = math.sin(self.t * 1.7) * (1.6 if self.speed < 8 else 0.4)
        off, y = (self.wall or 0) * self.cling, self.y + bob
        gap = 0                      # stop at the first rock between the path and the wall
        while gap < -off and not self.cave.rock_at(x - gap - 5, y):
            gap += 1
        return x + max(off, -gap), y

    # -- drawing
    def draw(self, cols, rows):
        c = Canvas(cols, rows)
        s = self.state()
        depth = self.job.count / self.job.TOTAL
        top, low = mix((7, 44, 66), (3, 10, 26), depth), mix((3, 24, 44), (1, 3, 12), depth)
        if s == "error":
            top, low = mix(top, (70, 8, 14), 0.6), mix(low, (34, 3, 8), 0.6)
        c.bg = [mix(top, low, r / max(1, rows - 1)) for r in range(rows)]
        if self.show_log:
            for i, line in enumerate(self.job.log[-(rows - 3):]):
                c.write(2, 1 + i, line, (190, 215, 220))
            self.hud(c, s, bottom=False)
            return c

        x, y = self.position()
        cx, cy = self.cave.path_x(self.y) - c.w / 2, self.y - c.h / 2
        if s == "error":
            shake = max(0, 2.4 - (self.t - self.ended))
            cx += self.rng.uniform(-shake, shake)
            cy += self.rng.uniform(-shake, shake)
        cx, cy = int(cx), int(cy)
        sx, sy = x - cx, y - cy

        if self.whale:
            wx, wy = self.whale[0] - cx, self.whale[1] - cy
            sway = math.sin(self.t * 1.6) * 3
            body = [(wx + px * 1.15, wy + py * 1.15 + sway * max(0, px) / 40) for px, py in WHALE]
            tone, skin = (150, 135, 215), (62, 58, 120)

            def ghost(ax, ay, bx, by, color):
                n = int(max(abs(bx - ax), abs(by - ay))) + 1
                for k in range(n + 1):
                    gx, gy = ax + (bx - ax) * k / n, ay + (by - ay) * k / n
                    c.dot(gx, gy, color, 4)
            for py in range(int(min(p[1] for p in body)), int(max(p[1] for p in body)) + 1, 2):
                hits = sorted(a[0] + (py - a[1]) * (b[0] - a[0]) / (b[1] - a[1])
                              for a, b in zip(body, body[1:]) if (a[1] <= py) != (b[1] <= py))
                for left, right in zip(hits[::2], hits[1::2]):
                    for px in range(max(0, int(left)), min(c.w, int(right)), 2):
                        c.dot(px + (py // 2) % 2, py, skin, 3.5)
            for a, b in zip(body, body[1:]):
                ghost(*a, *b, tone)
            ghost(wx - 68, wy + 5, wx - 34, wy + 6, tone)            # jaw line
            ghost(wx - 20, wy + 15, wx - 10, wy + 25, tone)          # flipper
            ghost(wx - 10, wy + 25, wx - 4, wy + 14, tone)
            ghost(wx - 36, wy - 1, wx - 34, wy - 1, (255, 90, 70))   # eye
            c.dot(wx - 35, wy, (255, 90, 70), 5)

        rock_far, rock_near = mix(top, (60, 120, 140), 0.55), (190, 232, 230)
        if s == "error":
            rock_far, rock_near = (110, 40, 44), (255, 170, 150)
        glow = 74 if s != "hold" else 48
        shades = [mix(rock_near, rock_far, k / 12) for k in range(13)]
        for ty in range(cy // TILE, (cy + c.h) // TILE + 1):
            for tx in range(cx // TILE, (cx + c.w) // TILE + 1):
                edge, grain, _ = self.cave.tile(tx, ty)
                near = math.hypot(tx * TILE + 8 - x, ty * TILE + 8 - y)
                for ex, ey in edge:
                    k = min(12, int(math.hypot(ex - x, ey - y) / glow * 12)) if near < glow + 12 else 12
                    c.dot(ex - cx, ey - cy, shades[k], 3)
                dim = mix(top, rock_far, 0.45)
                for gx, gy in grain:
                    c.dot(gx - cx, gy - cy, dim, 0)

        for fx, fy, vx, hue, ph in self.fish:
            if self.cave.rock_at(fx, fy):
                continue
            px, py, d = fx - cx, fy - cy + math.sin(self.t * 2 + ph), math.copysign(1, vx)
            wag = math.sin(self.t * 9 + ph)
            for ox, oy in ((3, 0), (2, -1), (2, 1), (1, -1), (1, 1), (0, -1), (0, 1), (-1, 0), (-2, 0), (-3, -1 + wag), (-3, 1 + wag)):
                c.dot(px + ox * d, py + oy, hue, 4)
        for bx, by, ph in self.bubbles:
            c.dot(bx - cx + math.sin(self.t * 3 + ph) * 1.5, by - cy, (150, 220, 235), 2)
        if s == "done":
            for k in range(70):
                gx, gy = (k * 97 + 31) % c.w, (k * 61 + 17) % c.h
                if self.cave.rock_at(gx + cx, gy + cy) or gy + cy < (self.cave.cavern_y or 0):
                    continue
                pulse = 0.5 + 0.5 * math.sin(self.t * 2 + k)
                c.dot(gx, gy, mix(low, (130, 255, 220) if k % 3 else LAMP, pulse), 1)

        self.diver(c, sx, sy, s)
        for rx, ry, _, size in self.rocks:
            for i in range(-size, size + 1):
                for j in range(-size, size + 1):
                    if abs(i) + abs(j) <= size:
                        c.dot(rx - cx + i, ry - cy + j, (235, 150, 130), 7)
        self.hud(c, s)
        return c

    def diver(self, c, x, y, s):
        """A small skeleton, tilted to match where he is going."""
        ca, sa = math.cos(self.angle), math.sin(self.angle)
        swim = s in ("swim", "done") and self.speed > 8
        k = math.sin(self.kick * 2.2)

        def at(fwd, side):
            return x + fwd * ca - side * sa, y + fwd * sa + side * ca

        def limb(points, color, rank=6):
            pts = [at(*p) for p in points]
            for a, b in zip(pts, pts[1:]):
                c.line(*a, *b, color, rank)
        for i in range(12):                                  # helmet
            a = i * math.pi / 6
            c.dot(*at(9 + 2.6 * math.cos(a), 2.6 * math.sin(a)), SUIT, 6)
        limb([(6, 0), (-5, 0)], SUIT)
        limb([(6, 0.8), (-4, 0.8)], SUIT)
        limb([(4, -2.6), (4, 2.6)], TRIM)                    # shoulder plates
        if swim:
            pull = math.sin(self.kick * 1.1)
            limb([(4, 2), (6 + 4 * pull, 6), (9 + 5 * pull, 5)], SUIT)
            limb([(4, -2), (6 + 4 * pull, -6), (9 + 5 * pull, -5)], SUIT)
            limb([(-5, 0), (-10, 1.5 + 2 * k), (-15, 1 + 3.5 * k)], SUIT)
            limb([(-5, 0), (-10, -1.5 - 2 * k), (-15, -1 - 3.5 * k)], SUIT)
            limb([(-15, 1 + 3.5 * k), (-19, 2 + 5 * k)], TRIM)
            limb([(-15, -1 - 3.5 * k), (-19, -2 - 5 * k)], TRIM)
        else:
            if s == "hold":
                limb([(4, -2), (7, -6), (6, -9)], SUIT)
                limb([(3, -2), (1, -6), (2, -9)], SUIT)
            elif s == "done":
                limb([(4, 2), (9, 6), (14, 7 + k)], SUIT)
                limb([(4, -2), (9, -6), (14, -7 - k)], SUIT)
            else:
                limb([(4, -2), (0, -5), (-2, -4 + k)], SUIT)
            limb([(-5, 0), (-10, 2 + k), (-14, 2.5)], SUIT)
            limb([(-5, 0), (-10, -2 + k), (-14, -2)], SUIT)
            if s in ("quiet", "error", "hold"):              # lamp, looking around
                look = 0.25 + 0.75 * math.sin(self.t * 0.9)
                hx, hy = at(5, 7)
                limb([(4, 2), (3, 5), (5, 7)], SUIT)
                for spread in (-0.2, -0.07, 0.07, 0.2):
                    for d in range(5, 44, 3):
                        c.dot(hx + d * math.cos(look + spread), hy + d * math.sin(look + spread),
                              mix(LAMP, (20, 40, 60), d / 48), 2)
                c.dot(hx, hy, LAMP, 8)
                c.dot(hx + 1, hy, LAMP, 8)

    def hud(self, c, s, bottom=True):
        j, q = self.job, self.job.quiet_for(self.t)
        label = {"swim": "diving", "quiet": "no output for %ds" % q, "hold": "no output for %ds, something is down here" % q,
                 "error": "CAVE-IN  the command failed", "done": "reached the great cavern"}[s]
        color = {"swim": TRIM, "quiet": LAMP, "hold": (255, 150, 110), "error": (255, 110, 100), "done": (140, 255, 200)}[s]
        c.write(2, 0, " %5dm " % (j.count * 60), (235, 250, 250))
        c.write(11, 0, label + " ", color)
        right = " %d/%d packages  DEMO " % (j.count, j.TOTAL)
        c.write(c.cols - len(right) - 1, 0, right, (150, 190, 200))
        keys = " 1 swim 2 quiet 3 long quiet 4 error 5 finish  L log  Q quit "
        c.write(max(0, c.cols - len(keys) - 1), c.rows - 1, keys, (110, 150, 165))
        if bottom:
            room = max(10, c.cols - len(keys) - 5)
            c.write(2, c.rows - 1, j.log[-1][:room], (170, 200, 205))
            if s == "done" and self.t - self.ended > 4.5:
                msg = "  DIVE COMPLETE   %d packages   %.0fs  " % (j.count, self.ended)
                c.write((c.cols - len(msg)) // 2, max(2, c.rows // 4), msg, (255, 235, 170))


# --------------------------------------------------------------- the terminal
class Keys:
    def __enter__(self):
        self.win = os.name == "nt"
        if self.win:
            import ctypes
            import msvcrt
            self.ms = msvcrt
            k = ctypes.windll.kernel32
            k.GetStdHandle.restype = ctypes.c_void_p
            h = ctypes.c_void_p(k.GetStdHandle(-11))
            mode = ctypes.c_uint32()
            if k.GetConsoleMode(h, ctypes.byref(mode)):
                k.SetConsoleMode(h, mode.value | 4)  # understand colour codes
        else:
            import termios
            import tty
            self.termios, self.fd = termios, sys.stdin.fileno()
            self.old = termios.tcgetattr(self.fd)
            tty.setcbreak(self.fd)
        return self

    def __exit__(self, *_):
        if not self.win:
            self.termios.tcsetattr(self.fd, self.termios.TCSADRAIN, self.old)

    def read(self):
        if self.win:
            if not self.ms.kbhit():
                return ""
            ch = self.ms.getwch()
            if ch in ("\x00", "\xe0"):  # arrow and function keys send two codes
                self.ms.getwch()
                return ""
            return ch.lower()
        import select
        if select.select([sys.stdin], [], [], 0)[0]:
            return sys.stdin.read(1).lower()
        return ""


def main():
    ap = argparse.ArgumentParser(description="Cave dive demo (fake install)")
    ap.add_argument("--seed", type=int, default=None, help="replay a particular cave")
    seed = ap.parse_args().seed
    seed = random.randrange(10000) if seed is None else seed
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        sys.exit("Open this in a terminal window: python dive.py")
    sys.stdout.reconfigure(encoding="utf-8")
    scene = Scene(seed)
    try:
        with Keys() as keys:
            sys.stdout.write("\x1b[?1049h\x1b[?25l\x1b[2J")
            size, last = None, time.perf_counter()
            while not scene.closed:
                start = time.perf_counter()
                k = keys.read()
                if k:
                    scene.key(k)
                now = tuple(shutil.get_terminal_size())
                if now != size:
                    size = now
                    sys.stdout.write("\x1b[0m\x1b[2J")
                cols, rows = max(20, size[0]), max(8, size[1])
                scene.step(min(0.1, start - last), rows * 4)
                last = start
                sys.stdout.write(scene.draw(cols, rows).ansi())
                sys.stdout.flush()
                time.sleep(max(0, 1 / FPS - (time.perf_counter() - start)))
    except KeyboardInterrupt:
        pass
    finally:
        sys.stdout.write("\x1b[0m\x1b[?25h\x1b[?1049l")
        sys.stdout.flush()
    if scene.job.status == "error":
        print("\n".join(FAKE_ERROR))
    print("Demo over. Cave seed %d (python dive.py --seed %d to see it again)" % (seed, seed))


if __name__ == "__main__":
    main()
