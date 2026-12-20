"""How smooth scrolling is, from a PDFVIEW_TRACE log: frame times, speed, and how sharp the pictures are.

    PDFVIEW_TRACE=scroll.log pdfview paper.pdf       # swipe through a few pages in your terminal, then quit
    uv run python bench/scroll.py scroll.log

Or with pdfview in a pty, a terminal played here, and the swipes made up here:

    uv run python bench/scroll.py --swipe paper.pdf [--link 1.6] [--delay 30] [--cold]

--link is the MB/s from pdfview to the terminal (Herdr: about 1.6), --delay the ms its answers take to come
back (a terminal on another machine), and --cold starts each swipe right after the pane regains focus, when
pdfview no longer counts on the pages it sent ahead.

For each glide: its frames and the time between them, as written and, with --swipe, as they reach the terminal
behind the pictures sent before them; how evenly the screen moves (the spread of its speed around the average
of the 0.1 s around it: 0 is perfectly even); the frames that show a picture in 15 shades, at half resolution,
or none at all for a band (holes), and those that had to send a picture with them; the image data sent; and the
scroll steps that drove it. Then how long the terminal took per MB, from the receipts.
"""
import argparse
import itertools
import math
import os
import pty
import re
import select
import statistics
import sys
import tempfile
import time

CELL, COLS, LINES = (41, 18), 97, 42              # a Herdr pane on a 2x display
DOWN, UP = b"\x1b[<65;500;400M", b"\x1b[<64;500;400M"


def read(path):
    """The trace as (time, kind, {key: value})."""
    out = []
    for line in open(path):
        stamp, kind, *pairs = line.split()
        out.append((float(stamp), kind, {k: float(v) for k, v in (pair.split("=") for pair in pairs)}))
    return out


def glides(events, starts=None):
    """The trace cut into (name, events): at the given (name, time) of each swipe, else into glides, each from
    its first step to the frame drawn at rest after it."""
    if starts:
        ends = [t for _, t in starts[1:]] + [math.inf]
        return [(name, [e for e in events if t0 <= e[0] < t1]) for (name, t0), t1 in zip(starts, ends, strict=True)]
    out, current = [], None
    for event in events:
        if event[1] == "step" and current is None:
            current = []
        if current is not None:
            current.append(event)
            if event[1] in ("place", "draft", "send"):
                out.append((str(len(out) + 1), current))
                current = None
    return out


def spread(frames):
    """How much the speed of the screen varies from frame to frame, relative to its average over 0.1 s."""
    speeds = [((t1 + t0) / 2, (y1 - y0) / (t1 - t0)) for (t0, y0), (t1, y1) in itertools.pairwise(frames)
              if t1 - t0 > 0.005]                   # not the end of a glide and the start of the next
    near = [statistics.mean(v for u, v in speeds if abs(u - t) <= 0.05) for t, _ in speeds]
    pairs = [(v, m) for (_, v), m in zip(speeds, near, strict=True) if abs(m) > 1]
    if len(pairs) < 4:
        return math.nan
    return math.sqrt(statistics.mean((v - m) ** 2 for v, m in pairs)) / statistics.mean(abs(m) for _, m in pairs)


def report(events, starts=None):
    print(f"{'glide':9} {'frames':>6} {'every ms: p50':>14} {'p95':>5} {'max':>5} {'there: p95':>10} {'max':>5}  "
          f"{'spread':>6}  {'15 shades':>9} {'half res':>8} {'holes':>5} {'sent with':>9}  {'sent kB':>7}  "
          f"{'steps':>5} {'gap ms':>6}")
    for name, glide in glides(events, starts):
        frames = [(t, v) for t, kind, v in glide if kind == "glide"]
        steps = [t for t, kind, _ in glide if kind == "step"]
        if len(frames) < 3:
            continue
        gaps = sorted(1000 * (b[0] - a[0]) for a, b in itertools.pairwise(frames) if b[0] - a[0] < 0.1)
        late = sorted(1000 * (b[1]["there"] - a[1]["there"]) for a, b in itertools.pairwise(frames)
                      if b[0] - a[0] < 0.1 and "there" in a[1] and "there" in b[1]) or [math.nan]
        during = [v for (t, kind, v) in glide if kind == "ahead"] + [v for _, v in frames if v["kB"] > 2]
        gap = statistics.median(1000 * (b - a) for a, b in itertools.pairwise(steps) if b > a) if len(steps) > 2 else 0
        count = {key: sum(v[key] > 0 for _, v in frames) for key in ("few", "half", "holes", "new")}
        print(f"{name:9} {len(frames):6} {gaps[len(gaps) // 2]:14.1f} {gaps[int(0.95 * len(gaps))]:5.1f} "
              f"{gaps[-1]:5.1f} {late[int(0.95 * len(late))]:10.1f} {late[-1]:5.1f}  "
              f"{spread([(t, v['y']) for t, v in frames]):6.2f}  {count['few']:9} {count['half']:8} "
              f"{count['holes']:5} {count['new']:9}  {sum(v['kB'] for v in during):7.0f}  {len(steps):5} {gap:6.0f}")
    lost = sum(kind == "lost" for _, kind, _ in events)
    costs = [v["s_per_MB"] for _, kind, v in events if kind == "receipt"]
    if costs:
        print(f"link: {statistics.median(costs):.2f} s per MB (median of {len(costs)} receipts)"
              + (f"; {lost} pictures the terminal had lost" if lost else ""))


class Terminal:
    """Answers pdfview's questions, and confirms each picture once a link of `rate` bytes/s has carried it and
    the answer has come back, `delay` seconds later."""

    def __init__(self, fd, rate, delay):
        self.fd, self.rate, self.delay, self.buffer, self.free_at, self.due = fd, rate, delay, b"", 0.0, []
        self.frames = []                  # when each frame has come through the link

    def feed(self, data):
        now = time.time()
        start = max(self.free_at, now)
        tail = self.buffer[-7:]                           # the end of a frame may come in two reads
        self.frames += [start + (m.end() - len(tail)) / self.rate
                        for m in re.finditer(rb"\x1b\[\?2026l", tail + data)]
        self.free_at = start + len(data) / self.rate
        self.buffer += data
        end = 0
        for m in re.finditer(rb"\x1b\[16t|\x1b\]11;\?|\x1b\[\?1016\$p|\x1b_G([^;\x1b]*)[^\x1b]*\x1b\\", self.buffer):
            end = m.end()
            if m[0] == b"\x1b[16t":
                self.due.append((now, b"\x1b[6;%d;%dt" % CELL))
            elif m[0] == b"\x1b]11;?":
                self.due.append((now, b"\x1b]10;rgb:d2d2/d4d4/d9d9\x1b\\\x1b]11;rgb:1717/1919/1d1d\x1b\\"))
            elif m[0] == b"\x1b[?1016$p":
                self.due.append((now, b"\x1b[?1016;2$y"))
            elif b"a=q" in m[1]:
                self.due.append((self.free_at + self.delay, b"\x1b_G%s;OK\x1b\\" % re.search(rb"i=\d+", m[1])[0]))
        self.buffer = self.buffer[end:] if end else self.buffer[-64:]

    def answer(self):
        now = time.time()
        for _, data in [d for d in self.due if d[0] <= now]:
            os.write(self.fd, data)
        self.due = [d for d in self.due if d[0] > now]


def flick(rows_per_second, way=DOWN):
    """A flick of a trackpad whose terminal sends a wheel event for every row the finger moves, 120 times a
    second, and slows down."""
    out, rows, t = [], 0.0, 0.0
    while (speed := rows_per_second * math.exp(-t / 0.35)) > 0.5:
        rows += speed / 120
        if rows >= 1:
            out.append((t, way * int(rows)))
            rows -= int(rows)
        t += 1 / 120
    return out


def swipes():
    """(name, [(seconds from its start, wheel events at once)]): slow and steady swipes, and flicks; then back up."""
    return [("8 Hz", [(k / 8, DOWN) for k in range(16)]), ("30 Hz", [(k / 30, DOWN) for k in range(60)]),
            ("flick", flick(60)), ("fast", flick(300)), ("up 30 Hz", [(k / 30, UP) for k in range(90)]),
            ("up fast", flick(300, UP))]


def swipe(path, rate, delay, cold=False):
    """Run pdfview on path, swipe, and return its trace. Cold: each swipe comes 0.2 s after the pane regains
    focus, when pdfview no longer counts on the pages it sent ahead."""
    handle, log = tempfile.mkstemp(suffix=".log")
    os.close(handle)
    env = dict(os.environ, PDFVIEW_TRACE=log, COLUMNS=str(COLS), LINES=str(LINES))
    pid, fd = pty.fork()
    if pid == 0:
        os.execvpe(sys.executable, [sys.executable, "-c", "from pdfview.cli import main; main()", path], env)
    terminal = Terminal(fd, rate, delay)

    def run(seconds):
        end = time.perf_counter() + seconds
        while (left := end - time.perf_counter()) > 0:
            if select.select([fd], [], [], min(0.001, left))[0]:
                try:
                    data = os.read(fd, 1 << 16)
                except OSError:                       # Linux, once pdfview has quit; macOS reads nothing
                    data = b""
                if not data:
                    return
                terminal.feed(data)
            terminal.answer()

    run(3.0)                                          # it opens and sends pages ahead
    starts = []
    for name, events in swipes():
        if cold:
            os.write(fd, b"\x1b[I")
            run(0.2)
        starts.append((name, time.time()))
        start = time.perf_counter()
        for at, wheel in events:
            run(start + at - time.perf_counter())
            os.write(fd, wheel)
        run(1.5)
    os.write(fd, b"q")
    run(0.5)
    os.waitpid(pid, 0)
    events = read(log)
    os.unlink(log)
    # Each frame written comes through the link in turn: note when, on the frame. One may not be in the trace.
    arrived = iter(terminal.frames)
    for t, kind, v in events:
        if kind in ("glide", "place", "draft", "send") and v["kB"] > 0:
            v["there"] = next((a for a in arrived if a > t - 0.002), math.nan)
    return events, starts


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("file", help="a PDFVIEW_TRACE log, or with --swipe a PDF")
    p.add_argument("--swipe", action="store_true", help="run pdfview on the PDF and swipe through it")
    p.add_argument("--link", type=float, default=10.0, help="with --swipe: MB/s to the terminal (Herdr: about 1.6)")
    p.add_argument("--delay", type=float, default=0.0, help="with --swipe: ms for an answer to come back")
    p.add_argument("--cold", action="store_true", help="with --swipe: right after the pane regains focus")
    args = p.parse_args()
    if args.swipe:
        report(*swipe(args.file, args.link * 1e6, args.delay / 1000, args.cold))
    else:
        report(read(args.file))


if __name__ == "__main__":
    main()
