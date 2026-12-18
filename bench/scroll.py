"""How smooth scrolling is, from a PDFVIEW_TRACE log: frame times, speed, and how sharp the pictures are.

    PDFVIEW_TRACE=scroll.log pdfview paper.pdf       # swipe through a few pages in your terminal, then quit
    uv run python bench/scroll.py scroll.log

Or with pdfview in a pty, a terminal played here, and the swipes made up here:

    uv run python bench/scroll.py --swipe paper.pdf [--link 1.6]     # MB/s from pdfview to the terminal

For each glide: its frames and the time between them; how evenly the screen moves (the spread of its speed
around the average of the 0.1 s around it: 0 is perfectly even); the frames that show a picture in 15 shades
or at half resolution; the image data sent while it glides; and the scroll steps that drove it. Then how
long the terminal took per MB, from the receipts.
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
DOWN = b"\x1b[<65;500;400M"


def read(path):
    """The trace as (time, kind, {key: value})."""
    out = []
    for line in open(path):
        stamp, kind, *pairs = line.split()
        out.append((float(stamp), kind, {k: float(v) for k, v in (pair.split("=") for pair in pairs)}))
    return out


def glides(events):
    """The trace cut into glides: lists of events, from the first step to the frame that ends the glide."""
    out, current = [], None
    for event in events:
        if event[1] == "step" and current is None:
            current = []
        if current is not None:
            current.append(event)
            if event[1] in ("place", "draft", "send"):        # a frame drawn at rest
                out.append(current)
                current = None
    return out


def spread(frames):
    """How much the speed of the screen varies from frame to frame, relative to its average over 0.1 s."""
    speeds = [((t1 + t0) / 2, (y1 - y0) / (t1 - t0)) for (t0, y0), (t1, y1) in itertools.pairwise(frames)
              if t1 > t0]
    near = [statistics.mean(v for u, v in speeds if abs(u - t) <= 0.05) for t, _ in speeds]
    pairs = [(v, m) for (_, v), m in zip(speeds, near, strict=True) if abs(m) > 1]
    if len(pairs) < 4:
        return math.nan
    return math.sqrt(statistics.mean((v - m) ** 2 for v, m in pairs)) / statistics.mean(abs(m) for _, m in pairs)


def report(events, names=()):
    print(f"{'glide':8} {'frames':>6} {'every ms: p50':>14} {'p95':>5} {'max':>5}  {'spread':>6}  "
          f"{'15 shades':>9} {'half res':>8}  {'sent kB':>7}  {'steps':>5} {'gap ms':>6}")
    for k, glide in enumerate(glides(events)):
        frames = [(t, v) for t, kind, v in glide if kind in ("glide", "place", "draft", "send")]
        steps = [t for t, kind, _ in glide if kind == "step"]
        gaps = sorted(1000 * (b[0] - a[0]) for a, b in itertools.pairwise(frames[:-1]))     # the last is at rest
        during = [v for (t, kind, v) in glide if kind == "ahead"] + [v for _, v in frames if v["kB"] > 2]
        gap = statistics.median(1000 * (b - a) for a, b in itertools.pairwise(steps) if b > a) if len(steps) > 2 else 0
        print(f"{names[k] if k < len(names) else k + 1:8} {len(frames):6} {gaps[len(gaps) // 2]:14.1f} "
              f"{gaps[int(0.95 * len(gaps))]:5.1f} {gaps[-1]:5.1f}  {spread([(t, v['y']) for t, v in frames]):6.2f}  "
              f"{sum(v['few'] > 0 for _, v in frames):9} {sum(v['half'] > 0 for _, v in frames):8}  "
              f"{sum(v['kB'] for v in during):7.0f}  {len(steps):5} {gap:6.0f}")
    costs = [v["s_per_MB"] for _, kind, v in events if kind == "receipt"]
    if costs:
        print(f"link: {statistics.median(costs):.2f} s per MB (median of {len(costs)} receipts)")


class Terminal:
    """Answers pdfview's questions, and confirms each picture once a link of `rate` bytes/s has carried it."""

    def __init__(self, fd, rate):
        self.fd, self.rate, self.buffer, self.free_at, self.due = fd, rate, b"", 0.0, []

    def feed(self, data):
        now = time.perf_counter()
        self.free_at = max(self.free_at, now) + len(data) / self.rate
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
                self.due.append((self.free_at, b"\x1b_G%s;OK\x1b\\" % re.search(rb"i=\d+", m[1])[0]))
        self.buffer = self.buffer[end:] if end else self.buffer[-64:]

    def answer(self):
        now = time.perf_counter()
        for _, data in [d for d in self.due if d[0] <= now]:
            os.write(self.fd, data)
        self.due = [d for d in self.due if d[0] > now]


def swipes():
    """(name, [(seconds from its start, wheel events at once)]): slow and steady swipes, and a flick of a trackpad
    whose terminal sends a wheel event for every row the finger moves, 120 times a second."""
    flick, rows, t = [], 0.0, 0.0
    while (speed := 60 * math.exp(-t / 0.35)) > 0.5:      # rows per second
        rows += speed / 120
        if rows >= 1:
            flick.append((t, int(rows)))
            rows -= int(rows)
        t += 1 / 120
    return [("8 Hz", [(k / 8, 1) for k in range(16)]), ("30 Hz", [(k / 30, 1) for k in range(60)]), ("flick", flick)]


def swipe(path, rate):
    """Run pdfview on path, swipe, and return its trace."""
    log = tempfile.mktemp(suffix=".log")
    env = dict(os.environ, PDFVIEW_TRACE=log, COLUMNS=str(COLS), LINES=str(LINES))
    pid, fd = pty.fork()
    if pid == 0:
        os.execvpe(sys.executable, [sys.executable, "-c", "from pdfview.cli import main; main()", path], env)
    terminal = Terminal(fd, rate)

    def run(seconds):
        end = time.perf_counter() + seconds
        while (left := end - time.perf_counter()) > 0:
            if select.select([fd], [], [], min(0.001, left))[0]:
                terminal.feed(os.read(fd, 1 << 16))
            terminal.answer()

    run(3.0)                                          # it opens and sends pages ahead
    for _, events in swipes():
        start = time.perf_counter()
        for at, count in events:
            run(start + at - time.perf_counter())
            os.write(fd, DOWN * count)
        run(1.5)
    os.write(fd, b"q")
    run(0.5)
    os.waitpid(pid, 0)
    events = read(log)
    os.unlink(log)
    return events


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("file", help="a PDFVIEW_TRACE log, or with --swipe a PDF")
    p.add_argument("--swipe", action="store_true", help="run pdfview on the PDF and swipe through it")
    p.add_argument("--link", type=float, default=10.0, help="with --swipe: MB/s to the terminal (Herdr: about 1.6)")
    args = p.parse_args()
    if args.swipe:
        report(swipe(args.file, args.link * 1e6), [name for name, _ in swipes()])
    else:
        report(read(args.file))


if __name__ == "__main__":
    main()
