"""DIVE - Alcom swims through a cave while your downloads run.

    dive npm install          the real command, with the dive on top
    dive pip install numpy
    dive git clone <url>
    dive                      the demo (fake install, nothing is downloaded)

Keys: L raw log, Q hide the dive (the command keeps running), Ctrl+C cancel.
Any other command is run normally, without the dive, because it might ask you
a question the scene would cover up.
"""
import math
import os
import random
import re
import shutil
import subprocess
import sys
import threading
import time

FPS = 20
TILE = 16
QUIET_AFTER = 3.0
LONG_QUIET_AFTER = 20.0
BRAILLE = ((0x01, 0x08), (0x02, 0x10), (0x04, 0x20), (0x40, 0x80))

QUARTERS = " \u2598\u259d\u2580\u2596\u258c\u259e\u259b\u2597\u259a\u2590\u259c\u2584\u2599\u259f\u2588"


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
        self.solid = {}   # solid dots for Alcom: (x, y) -> (rank, colour)
        self.blocks = {}  # finished cells made from them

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

    def fill(self, x, y, color, rank):
        x, y = int(x), int(y)
        if 0 <= x < self.w and 0 <= y < self.h:
            old = self.solid.get((x, y))
            if old is None or rank >= old[0]:
                self.solid[(x, y)] = (rank, color)

    def blob(self, a, b, ra, rb, tones, rank):
        """A rounded, tapered limb from a to b, lit from above."""
        (ax, ay), (bx, by) = a, b
        dx, dy, big = bx - ax, by - ay, max(ra, rb)
        ll = dx * dx + dy * dy or 1e-6
        for y in range(math.floor(min(ay, by) - big), math.ceil(max(ay, by) + big) + 1):
            for x in range(math.floor(min(ax, bx) - big), math.ceil(max(ax, bx) + big) + 1):
                k = max(0.0, min(1.0, ((x - ax) * dx + (y - ay) * dy) / ll))
                ox, oy, rad = x - ax - k * dx, y - ay - k * dy, ra + (rb - ra) * k
                if ox * ox + oy * oy <= rad * rad:
                    light = -(oy * 0.9 + ox * 0.3) / max(rad, 0.5)
                    self.fill(x, y, tones[0] if light > 0.45 else tones[1] if light > -0.35 else tones[2], rank)

    def bake(self):
        """Turn solid dots into quarter blocks, two colours per character."""
        cells = {}
        for (x, y), v in self.solid.items():
            quarter = cells.setdefault((y >> 2) * self.cols + (x >> 1), [None] * 4)
            q = ((y & 3) >> 1) * 2 + (x & 1)
            if quarter[q] is None or v[0] > quarter[q][0]:
                quarter[q] = v
        for i, qs in cells.items():
            full = [q for q in qs if q]
            fg = max(full)[1]
            if len(full) < 4:
                bg = self.bg[i // self.cols]
                on = [q is not None for q in qs]
            else:
                rest = [q[1] for q in qs if q[1] != fg]
                bg = max(rest, key=rest.count) if rest else fg
                on = [sum(abs(q[1][k] - fg[k]) for k in range(3)) <= sum(abs(q[1][k] - bg[k]) for k in range(3)) for q in qs]
            self.blocks[i] = (QUARTERS[sum(1 << k for k in range(4) if on[k])], fg, bg)

    def cell(self, i):
        if i in self.text:
            return self.text[i]
        if i in self.blocks:
            return self.blocks[i][:2]
        return (chr(0x2800 + self.bits[i]) if self.bits[i] else " "), self.fg[i]

    def ansi(self):
        out = ["\x1b[H"]
        for r in range(self.rows):
            out.append("\x1b[%d;1H\x1b[48;2;%d;%d;%dm" % ((r + 1,) + self.bg[r]))
            last, under = None, self.bg[r]
            for c in range(self.cols):
                i = r * self.cols + c
                ch, fg = self.cell(i)
                bg = self.blocks[i][2] if i in self.blocks and i not in self.text else self.bg[r]
                if bg != under:
                    out.append("\x1b[48;2;%d;%d;%dm" % bg)
                    under = bg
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
    TOTAL, real = 180, False

    def fraction(self):
        return self.count / self.TOTAL

    def depth(self):
        return self.count * 60

    def amount(self):
        return "%d/%d packages" % (self.count, self.TOTAL)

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


# ----------------------------------------------------------- the real command
def tool_of(cmd):
    """Which supported download is this? None means: run it without the dive."""
    name = re.sub(r"\.(exe|cmd|bat)$", "", os.path.basename(cmd[0]).lower())
    rest = cmd[1:]
    if re.fullmatch(r"python[\d.]*|py", name) and rest[:2] == ["-m", "pip"]:
        name, rest = "pip", rest[2:]
    sub = rest[0] if rest else ""
    if {"-h", "--help"} & set(rest):
        return None
    if name == "npm" and sub in ("install", "i", "ci", "add", "update"):
        return "npm"
    if re.fullmatch(r"pip[\d.]*", name) and sub in ("install", "download"):
        return "pip"
    # ssh clones can ask for a passphrase, so those run normally
    if name == "git" and sub == "clone" and not any("ssh://" in a or re.match(r"[^/]+@[^/]+:", a) for a in rest):
        return "git"
    return None


def resolve(cmd):
    """Full path of the program. On Windows npm is really npm.cmd."""
    path = shutil.which(cmd[0])
    if not path:
        sys.exit("dive: can't find the command '%s'" % cmd[0])
    if path.lower().endswith((".cmd", ".bat")) and any(ch in a for a in cmd[1:] for ch in "^&|<>%"):
        cli = os.path.join(os.path.dirname(path), "node_modules", "npm", "bin", "npm-cli.js")
        node = shutil.which("node")
        if node and os.path.exists(cli):  # batch files garble these characters, so skip the batch file
            return [node, cli] + cmd[1:]
    return [path] + cmd[1:]


class RealInstall:
    """Runs the command and reads its output. Progress is only shown if the tool reports it."""
    real, auto = True, False
    GIT = {"Receiving objects": (0.0, 0.75), "Resolving deltas": (0.75, 0.17), "Updating files": (0.92, 0.08)}

    def __init__(self, cmd, tool):
        self.tool, self.log, self.count = tool, ["$ " + " ".join(cmd)], 0
        self.status, self.code, self.part, self.phase = "running", None, 0.0, ""
        self.temporary = self.eof = False
        self.lock, self.heard, self.seen = threading.Lock(), 0, 0
        self.last_output, self.gone, self.printed = 0.0, None, 1
        self.names = set()
        env = dict(os.environ, PYTHONUNBUFFERED="1", PIP_NO_INPUT="1", GIT_TERMINAL_PROMPT="0")
        run = resolve(cmd)
        if tool == "npm":
            env.setdefault("npm_config_loglevel", "http")  # makes npm say what it is fetching
        elif tool == "git":
            i = run.index("clone") + 1
            if not {"-q", "--quiet", "--progress"} & set(run):
                run[i:i] = ["--progress"]
        elif tool == "pip" and "PIP_PROGRESS_BAR" not in env:
            i = max(run.index(x) for x in ("install", "download") if x in run)
            try:
                v = subprocess.run(run[:i] + ["--version"], capture_output=True, text=True, timeout=20).stdout
                major, minor = re.match(r"pip (\d+)\.(\d+)", v).groups()
                if (int(major), int(minor)) >= (24, 1):
                    env["PIP_PROGRESS_BAR"] = "raw"  # older pip would refuse this
            except (AttributeError, OSError, subprocess.SubprocessError):
                pass
        self.proc = subprocess.Popen(run, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                     stderr=subprocess.STDOUT, env=env)
        threading.Thread(target=self.listen, daemon=True).start()

    def listen(self):
        buf = b""
        while True:
            try:
                data = os.read(self.proc.stdout.fileno(), 65536)
            except OSError:
                data = b""
            buf += data
            while True:
                m = re.search(rb"\r\n|\n|\r(?!$)", buf) or (None if data else re.search(rb"\r", buf))
                if not m:
                    break
                self.line(buf[:m.start()].decode("utf-8", "replace"), m.group() == b"\r")
                buf = buf[m.end():]
            if not data:
                break
        if buf:
            self.line(buf.decode("utf-8", "replace"), False)
        self.eof = True

    def line(self, s, temporary):
        s = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]|[\x00-\x08\x0b-\x1f]", "", s).replace("\t", "    ").rstrip()
        with self.lock:
            self.heard += 1
            m = re.match(r"Progress (\d+) of (\d+)$", s) if self.tool == "pip" else None
            if m:
                self.phase = "this file %d%%" % (100 * int(m[1]) / max(1, int(m[2])))
                return
            m = re.match(r"(?:remote: )?([A-Z][a-z]+ [a-z]+): +(\d+)%", s) if self.tool == "git" else None
            if m:
                self.phase = "%s %s%%" % (m[1].lower(), m[2])
                if m[1] in self.GIT:
                    base, size = self.GIT[m[1]]
                    self.part = max(self.part, base + size * int(m[2]) / 100)
            elif self.tool == "npm" and s.startswith("npm http fetch"):
                self.count += 1
            elif self.tool == "pip" and s.lstrip().startswith("Collecting "):
                self.names.add(s.split()[1])
                self.count, self.phase = len(self.names), ""
            if self.temporary and self.log:
                self.log[-1] = s
            elif s or self.log[-1]:
                self.log.append(s)
            self.temporary = temporary

    def quiet_for(self, t):
        return t - self.last_output

    def update(self, t):
        if self.heard != self.seen:
            self.seen, self.last_output = self.heard, t
        if self.status == "running" and self.proc.poll() is not None:
            self.gone = self.gone or time.perf_counter()
            # wait for the last lines, but not for a helper left running in the background
            if self.eof or time.perf_counter() - self.gone > 1:
                self.code = self.proc.returncode
                self.status = "error" if self.code else "done"

    def fraction(self):
        if self.status == "done":
            return 1.0
        return self.part if self.tool == "git" else 1 - math.exp(-self.count / 150)

    def depth(self):
        return 10800 * self.fraction()

    def amount(self):
        if self.tool == "git":
            return self.phase or "connecting"
        what = "%d %s" % (self.count, "downloads" if self.tool == "npm" else "packages")
        return what + (", " + self.phase if self.phase and self.status == "running" else "")

    def show_new_lines(self):
        """Print the normal output that hasn't been printed yet."""
        with self.lock:
            end = len(self.log) - (1 if self.temporary and self.code is None else 0)
            lines, self.printed = self.log[self.printed:end], max(self.printed, end)
        for s in lines:
            if not s.startswith("npm http "):
                print(s, flush=True)

    def stop(self):
        try:
            self.proc.wait(3)       # Ctrl+C reached the command too, let it tidy up
        except (subprocess.TimeoutExpired, KeyboardInterrupt):
            if os.name == "nt":
                subprocess.run(["taskkill", "/T", "/F", "/PID", str(self.proc.pid)], capture_output=True)
            else:
                self.proc.terminate()


# ------------------------------------------------------------------ the scene
LAMP, TRIM = (255, 214, 120), (70, 225, 215)
# Alcom: near-black shell plates (lifted a little so they show against dark water)
PLATE = ((118, 146, 172), (58, 78, 104), (32, 45, 66))
FAR = ((62, 82, 106), (36, 50, 72), (24, 34, 52))
GLASS = ((24, 96, 116), (12, 58, 76), (8, 38, 54))
CYAN, BREACH = (42, 238, 251), (255, 74, 58)
WHALE = [(-62, 2), (-60, -10), (-50, -16), (-30, -17), (-8, -15), (14, -10), (34, -4), (50, -1),
         (60, -9), (70, -11), (63, -1), (70, 8), (59, 5), (49, 3), (30, 8), (8, 13), (-14, 14),
         (-30, 10), (-50, 8), (-58, 7), (-62, 2)]


class Scene:
    def __init__(self, seed, job=None):
        self.rng = random.Random(seed)
        self.cave = Cave(seed)
        self.job = job or FakeInstall(random.Random(seed + 1))
        # finish: swim out, turn to face you, leave. Real installs get a shorter one.
        self.swim_out, self.turn, self.leave = (2.0, 2.2, 6.0) if self.job.real else (3.6, 4.2, 10.0)
        self.t = self.kick = 0.0
        self.y = 60.0
        self.speed, self.angle = 0.0, 2.3
        self.cling = 0.0            # 0 = on the path, 1 = holding the wall
        self.wall = None
        self.face = 1.0             # 1 = belly down swimming, -1 = turned round, 0 = facing you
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
        if k == "q" or (j.real and self.ended is not None):
            self.closed = True
        elif k == "l":
            self.show_log = not self.show_log
        elif not j.real and j.status == "running" and k in "12345":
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

        target = {"swim": 21, "quiet": 2.5, "hold": 0, "error": 0, "done": 40 if since < self.swim_out else 5}[s]
        self.speed += (target - self.speed) * min(1, dt * 2.2)
        self.y += self.speed * dt * (1 - self.cling) ** 3    # let go of the wall before swimming off
        self.kick += dt * (2 + self.speed * 0.42)
        slope = (self.cave.path_x(self.y + 5) - self.cave.path_x(self.y - 5)) / 10
        goal = math.atan2(1, slope) if s in ("swim", "done") else math.pi / 2 + math.pi
        if s == "done" and since > self.turn:
            goal = 1.5 * math.pi
        self.angle += (goal - self.angle) * min(1, dt * 2.5)

        side = 1 if s == "swim" or (s == "done" and since < self.turn) else 0 if s == "done" else -1
        self.face += (side - self.face) * min(1, dt * 3)

        if s == "hold" and self.wall is None:
            x, y = self.cave.path_x(self.y), self.y
            reach = next((d for d in range(4, 90) if self.cave.rock_at(x - d, y)), 30)
            self.wall = -(reach - 9)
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
        if self.ended is not None and since > (3.6 if s == "error" else self.leave):
            self.closed = True

    def position(self):
        x = self.cave.path_x(self.y)
        bob = math.sin(self.t * 1.7) * (1.6 if self.speed < 8 else 0.4)
        off, y = (self.wall or 0) * self.cling, self.y + bob
        gap = 0                      # stop at the first rock between the path and the wall
        while gap < -off and not self.cave.rock_at(x - gap - 8, y):
            gap += 1
        return x + max(off, -gap), y

    # -- drawing
    def draw(self, cols, rows):
        c = Canvas(cols, rows)
        s = self.state()
        depth = self.job.fraction()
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
        """Alcom. Local units: fwd runs feet to head, up runs belly to back."""
        z = max(0.55, min(1.2, c.h / 120))
        ca, sa = math.cos(self.angle) * z, math.sin(self.angle) * z
        eye = BREACH if s == "error" else CYAN
        seam, vein = mix(PLATE[1], eye, 0.75), mix(PLATE[1], eye, 0.38)
        front = s == "done" and abs(self.face) < 0.3
        turn = 1.0 if front else self.face if abs(self.face) > 0.25 else math.copysign(0.25, self.face)
        k, pull = math.sin(self.kick * 1.5), math.sin(self.kick * 0.75)
        sway = math.sin(self.t * 1.7)

        def at(p):
            up = p[1] * turn
            return x + p[0] * ca - up * sa, y + p[0] * sa + up * ca

        def part(points, radii, tones, rank):
            for i in range(len(points) - 1):
                c.blob(at(points[i]), at(points[i + 1]), radii[i] * z, radii[i + 1] * z, tones, rank)

        def glow(points, color, rank):
            for p, q in zip(points, points[1:]):
                (ax, ay), (bx, by) = at(p), at(q)
                n = int(max(abs(bx - ax), abs(by - ay))) + 1
                for i in range(n + 1):
                    c.fill(ax + (bx - ax) * i / n, ay + (by - ay) * i / n, color, rank)

        def leg(hip, knee, foot, toe, tones, rank):
            part([hip, knee, foot], [3.6, 2.7, 1.8], tones, rank)
            part([foot, toe], [1.6, 2.6], tones, rank)                      # webbed foot
            glow([knee, knee], seam, rank + 0.4)
            glow([toe, toe], seam, rank + 0.4)

        def arm(shoulder, elbow, hand, tones, rank):
            part([shoulder, elbow, hand], [2.6, 2.1, 1.9], tones, rank)
            d = math.hypot(hand[0] - elbow[0], hand[1] - elbow[1]) or 1
            ux, uy = (hand[0] - elbow[0]) / d, (hand[1] - elbow[1]) / d
            for w in (-1.6, 0, 1.6):                                        # claws
                part([hand, (hand[0] + ux * 4 - uy * w, hand[1] + uy * 4 + ux * w)], [0.9, 0.5], tones, rank)
            glow([elbow, elbow], seam, rank + 0.4)

        if front:                                                           # facing you, arms up
            for m in (-1, 1):
                leg((-5, 2.6 * m), (-14, 4 * m), (-23, (3.6 + 0.5 * sway) * m), (-28, 5.5 * m), PLATE, 2)
                arm((10, 6 * m), (13, 13 * m), (23 + sway, 15 * m), PLATE, 4)
            part([(9, 0), (2, 0), (-5, 0)], [6.4, 5, 4.4], PLATE, 3)
            for m in (-1, 1):
                part([(11, 6.5 * m), (9, 7.5 * m)], [3.6, 3], PLATE, 5)     # shoulder shells
            for f, w in ((6, 5), (1, 4), (-3, 3.4)):
                glow([(f, -w), (f - 1.5, 0), (f, w)], vein, 6)
            for f, w, h in ((28, 0, 9), (27, 2.5, 6), (27, -2.5, 6)):
                part([(f, w), (f + h, w * 1.7)], [1.2, 0.5], PLATE, 5)
                glow([(f + h, w * 1.7), (f + h, w * 1.7)], seam, 6)
            part([(23, 0), (17, 0)], [6.6, 4], PLATE, 6)
            part([(23, -1.6), (23, 1.6)], [4.3, 4.3], GLASS, 7)
            for m in (-1, 1):
                glow([(25.5, 2 * m), (23, 3.4 * m), (20.5, 2 * m)], eye, 8)
                glow([(23, 2.6 * m), (23, 3.4 * m)], eye, 8)
            c.bake()
            return

        swim = s in ("swim", "done") and self.speed > 8
        if swim:
            leg((-5, 0), (-14, -1.5 - 2 * k), (-23, -1 - 4.5 * k), (-29, 0.5 - 6.5 * k), FAR, 1)
            arm((10, -1), (13 + 5 * pull, -8), (17 + 8 * pull, -11 + 2 * pull), FAR, 1)
            near_leg = ((-5, 0), (-14, 1 + 2 * k), (-23, 0.5 + 4.5 * k), (-29, 2 + 6.5 * k))
            near_arm = ((9, -1), (8 - 7 * pull, -8), (12 - 13 * pull, -11 - 2 * pull))
        elif s == "error":                                                  # arms up against the rocks
            leg((-5, 0), (-13, -4), (-21, 1), (-25, -3), FAR, 1)
            arm((10, 0), (18, -9), (29, -7), FAR, 1)
            near_leg = ((-5, 0), (-13, 2), (-22, 5), (-26, 1.5))
            near_arm = ((9, -1), (19, -6), (31, 0))
        elif s == "hold":                                                   # back to the wall, one hand on it
            leg((-5, 0), (-14, -3 + sway * 0.4), (-22, 1), (-26, -2.5), FAR, 1)
            arm((10, 2), (8, 7), (12, 10), FAR, 1)
            near_leg = ((-5, 0), (-14, -1), (-23, 2), (-27, -1.5))
            near_arm = ((9, -1), (2, -7), (6, -13))
        else:                                                               # floating
            leg((-5, 0), (-13, -4 - sway), (-21, 0), (-26, -2 + sway), FAR, 1)
            arm((10, -1), (4, -7), (9 + sway, -14), FAR, 1)
            near_leg = ((-5, 0), (-14, -1 + sway), (-23, 3), (-28, 1 - sway))
            near_arm = ((9, 0), (1, -3), (-4, -8 - sway))

        bend = 1.1 * max(0.0, min(1.0, (1 - self.face) / 2))                # upright: look ahead, not up
        cb, sb = math.cos(bend), math.sin(bend)

        def head(*points):
            return [(13 + (f - 13) * cb + (u - 1) * sb, 1 - (f - 13) * sb + (u - 1) * cb) for f, u in points]

        for f, h in ((5, 3), (0, 2.6), (-5, 2)):                            # small fins down the spine
            part([(f, 4), (f - 4, 4.5 + h)], [1.3, 0.5], FAR, 2)
        part([(10, 0), (3, 0.4), (-5, 0)], [5.8, 4.6, 4], PLATE, 3)         # shell body
        for f, w in ((5.5, 4.6), (1, 4), (-3.5, 3.4)):
            glow([(f + 1, w), (f - 1, 0), (f, -w)], vein, 4)
        for f, base, tip, h in ((25, 5, 20, 12), (21, 5, 14.5, 13), (17, 4.5, 10, 11.5), (13, 4, 6, 9)):
            part(head((f, base), (tip, h)), [1.6, 0.5], FAR, 2)                 # crest, swept back
            glow(head((f - 2, base + 1.5), (tip, h)), seam, 2.5)
        part(head((25, 0), (19, 1.2), (13, 1.2)), [5.4, 5, 3.4], PLATE, 5)      # long fish skull
        part(head((27, -1.4), (22.5, -1.6)), [3.5, 3], GLASS, 6)                # smoky visor
        glow(head((28.6, 0.6), (26.4, -0.6), (26, -2.4), (27.6, -4)), eye, 7)   # crescent eye
        glow(head((27.4, 0), (27, -1.6), (27, -3)), eye, 7)
        glow(head((17, -1.6), (15.4, 0.6)), seam, 6)                            # gills
        leg(*near_leg, PLATE, 4)
        part([(10.5, 0.5), (8, 0.5)], [4, 3.2], PLATE, 7)                   # shoulder shell
        glow([(6.8, 2.8), (5.6, 0.4), (6.8, -2)], seam, 7.5)
        arm(*near_arm, PLATE, 6.5)

        if s in ("quiet", "hold"):                                          # his eyes light the dark
            hx, hy = at(head((29, -2))[0])
            look = 0.2 + 0.6 * math.sin(self.t * 0.9)
            for spread in (-0.24, -0.12, 0, 0.12, 0.24):
                for d in range(4, 58, 3):
                    c.dot(hx + d * z * math.cos(look + spread), hy + d * z * math.sin(look + spread),
                          mix(CYAN, c.bg[c.rows // 2], 0.15 + d / 66), 2)
        c.bake()

    def hud(self, c, s, bottom=True):
        j, q = self.job, self.job.quiet_for(self.t)
        label = {"swim": "diving", "quiet": "no output for %ds" % q, "hold": "no output for %ds, something is down here" % q,
                 "error": "CAVE-IN  the command failed", "done": "reached the great cavern"}[s]
        color = {"swim": TRIM, "quiet": LAMP, "hold": (255, 150, 110), "error": (255, 110, 100), "done": (140, 255, 200)}[s]
        c.write(2, 0, " %5dm " % j.depth(), (235, 250, 250))
        c.write(11, 0, label + " ", color)
        right = " %s%s " % (j.amount(), "" if j.real else "  DEMO")
        c.write(c.cols - len(right) - 1, 0, right, (150, 190, 200))
        keys = " L log  Q hide " if j.real else " 1 swim 2 quiet 3 long quiet 4 error 5 finish  L log  Q quit "
        c.write(max(0, c.cols - len(keys) - 1), c.rows - 1, keys, (110, 150, 165))
        if bottom:
            room = max(10, c.cols - len(keys) - 5)
            c.write(2, c.rows - 1, j.log[-1][:room], (170, 200, 205))
            if s == "done" and self.t - self.ended > self.turn + 0.3:
                msg = "  DIVE COMPLETE   %.0fs  " % self.ended
                c.write((c.cols - len(msg)) // 2, 2, msg, (255, 235, 170))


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


def play(scene):
    """Show the scene until it closes."""
    try:
        with Keys() as keys:
            sys.stdout.write("\x1b[?1049h\x1b[?25l\x1b[2J")
            size, last, rang = None, time.perf_counter(), False
            while not scene.closed:
                start = time.perf_counter()
                k = keys.read()
                if k == "\x03":
                    raise KeyboardInterrupt
                if k:
                    scene.key(k)
                now = tuple(shutil.get_terminal_size())
                if now != size:
                    size = now
                    sys.stdout.write("\x1b[0m\x1b[2J")
                cols, rows = max(20, size[0]), max(8, size[1])
                scene.step(min(0.5 if scene.job.real else 0.1, start - last), rows * 4)
                last = start
                sys.stdout.write(scene.draw(cols, rows).ansi())
                if scene.ended is not None and not rang:
                    rang = True
                    sys.stdout.write("\a")
                    if scene.job.real and scene.ended < 2:
                        break  # it was over in a blink, don't make you wait for a show
                sys.stdout.flush()
                time.sleep(max(0, 1 / FPS - (time.perf_counter() - start)))
    finally:
        sys.stdout.write("\x1b[0m\x1b[?25h\x1b[?1049l")
        sys.stdout.flush()


def run(cmd):
    tool = tool_of(cmd)
    if tool is None or not (sys.stdin.isatty() and sys.stdout.isatty()):
        try:
            return subprocess.call(resolve(cmd))
        except KeyboardInterrupt:
            return 130
    job = RealInstall(cmd, tool)
    started = time.perf_counter()
    try:
        try:
            play(Scene(random.randrange(10000), job))
        except Exception as e:  # the animation may break, the install may not
            print("dive: the animation stopped (%s: %s), your command is still running" % (type(e).__name__, e))
        while job.status == "running":  # hidden with Q, or the animation broke
            job.update(0)
            job.show_new_lines()
            time.sleep(0.1)
    except KeyboardInterrupt:
        job.stop()
        job.show_new_lines()
        print("dive: cancelled")
        return 130
    job.show_new_lines()
    if job.code:
        print("dive: '%s' failed with exit code %d after %.0fs" % (" ".join(cmd), job.code, time.perf_counter() - started))
        if any("terminal prompts disabled" in s for s in job.log):
            print("dive: git wanted a login. Run the same command without 'dive' to sign in.")
    return job.code


def setup():
    """Windows: put this folder on your own PATH so 'dive' works in any terminal."""
    if os.name != "nt":
        sys.exit("--setup is only for Windows")
    import ctypes
    import winreg
    here = os.path.dirname(os.path.abspath(__file__))
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_READ | winreg.KEY_WRITE) as key:
        try:
            old, kind = winreg.QueryValueEx(key, "Path")
        except FileNotFoundError:
            old, kind = "", winreg.REG_EXPAND_SZ
        if here.lower() in [p.strip().rstrip("\\").lower() for p in old.split(";")]:
            print("Already set up.")
        else:
            winreg.SetValueEx(key, "Path", 0, kind, old.rstrip(";") + ";" + here if old else here)
            # tell Windows, so new terminals notice
            ctypes.windll.user32.SendMessageTimeoutW(0xFFFF, 0x1A, 0, ctypes.c_wchar_p("Environment"), 2, 3000, None)
            print("Added %s to your PATH." % here)
    print("Open a NEW terminal and type:  dive")


def main():
    args = sys.argv[1:]
    if args == ["--setup"]:
        return setup()
    if args and args[0] in ("-h", "--help"):
        return print(__doc__)
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    if args and args[0] != "--seed":
        sys.exit(run(args))
    seed = int(args[1]) if len(args) == 2 and args[1].isdigit() else random.randrange(10000)
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        sys.exit("Open this in a terminal window: python dive.py")
    scene = Scene(seed)
    try:
        play(scene)
    except KeyboardInterrupt:
        pass
    if scene.job.status == "error":
        print("\n".join(FAKE_ERROR))
    print("Demo over. Cave seed %d (dive --seed %d to see it again)" % (seed, seed))


if __name__ == "__main__":
    main()
