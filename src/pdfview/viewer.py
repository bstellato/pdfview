"""pdfview: page through a PDF in a terminal that shows kitty-graphics images.

Made for Herdr panes: every page goes out as a few compressed PNGs (small, also
with the app on another machine), and nothing depends on the terminal answering
a graphics capability query. The bar follows the nvim lualine theme (Herdr
graphite / paper palettes, picked from the pane's background). Messages and
typing go in the row below it, as in nvim.

  n space right PgDn   next page          p left PgUp   previous page
  <count> g / Enter    go to page         g / G         first / last page
  + i                  zoom in            - o           zoom out
  w                    fit width / page   0             reset zoom
  h j k l / arrows     pan (j/k turn the page at the edge)
  wheel, trackpad      scroll, from page to page
  drag                 select text and copy it; Esc or a click removes the highlight
  click                follow a link      f             label the links, type a label
  double-click         open the LaTeX source of this spot in the editor (SyncTeX)
  Cmd-click            open a web link (Ctrl on Linux; Ghostty: and Shift; kitty: Ctrl-Shift)
  c                    table of contents (also :toc): j/k move, h/l fold, / filter,
                       Enter or a click jumps, q closes
  Ctrl-o / Tab         back / forward after a jump
  Ctrl-g               show the file's path and page count (also :f)
  /                    search text        n N           next / previous match, until :noh
  d                    dark page on / off (recolor paper and ink to the pane)
  t                    page text in less
  r                    reload (also automatic when the file changes)
  :                    command line: :12 page, :150% zoom, :noh, :q quit, :help
  q                    quit

A link that leaves the document is copied to the clipboard and shown on the
last line, where the terminal can open it.

Environment:
  PDFVIEW_QUALITY      image pixels per display pixel (default 1, or 2 on a low-density display)
  PDFVIEW_AHEAD=0      do not send pages ahead of time
  PDFVIEW_EDITOR=cmd   what a double-click runs, with %l for the line and %f for the file
  PDFVIEW_TRACE=file   log every image sent and every frame of a glide, for bench/scroll.py
"""
import contextlib
import itertools
import math
import os
import re
import select
import shutil
import signal
import subprocess
import termios
import textwrap
import time
import tty
from dataclasses import dataclass

from . import layout, remote, statusline, synctex, term, toc
from .document import hint_labels, png_size, tint

MAX_PNG = 2_500_000   # Herdr drops images somewhere between 3 and 8 MB
MAX_PIXELS = 6_000_000
ZOOM_STEP = 1.25
WHEEL_ROWS, WHEEL_COLUMNS = 3, 6      # per wheel event, as in Neovim
SWIPE_SECONDS = 0.2   # wheel events closer together than this are one swipe, which goes one way
CACHE_SIZE = 120
HELD_BYTES = MAX_PNG  # images kept in the terminal, together: Herdr lost earlier ones after a large one
HELD_PIXELS = 30_000_000  # and their pixels, at 4 bytes each: Herdr drops the oldest hidden ones above 128 MiB
HELD_SECONDS = 120    # do not count on older ones: the app may have reconnected, and they are not sent again
DOUBLE_SECONDS = 0.4  # two clicks closer together than this are a double-click
FLIP_SECONDS = 0.3    # turns closer together than this are flipping, not reading
FRAME = 1 / 60        # seconds between two pictures of a glide: one for each refresh of most displays
# How a picture is drawn: (quality relative to the normal one, few colors). Sharp; in 15 shades or colors, which
# on text looks the same and takes half the bytes; and rough, for flipping, at half the resolution.
LEVELS = ((1.0, False), (1.0, True), (0.5, True))
AHEAD = 10            # pages sent ahead in the direction of reading: the next one sharp, the others in few colors
WINDOW = 100_000      # image bytes on their way before more has to wait: a key press queues up behind them
ANSWER_SECONDS = 3.0  # no receipt for this long: the terminal does not answer
# Seconds per image byte on the way to the terminal, from which a picture sent during a glide makes it stop for
# a moment (it waits behind the picture): then it is in few colors, and on a very slow link rough. Herdr: 0.6e-6.
FAST, SLOW = 0.1e-6, 1e-6
QUIT_COMMANDS = ("q", "q!", "qa", "wq", "x")
_DARK = statusline.PALETTES["dark"]
GRAPHITE = (statusline.rgb(_DARK["base00"]), statusline.rgb(_DARK["base05"]))


def quality(cell):
    """Image pixels per display pixel: from the environment, else one to one on a high-density display."""
    try:
        return max(0.25, float(os.environ["PDFVIEW_QUALITY"]))
    except (KeyError, ValueError):
        return 1.0 if cell[0] >= 30 else 2.0          # low density: finer than the display looks smoother


class Trace:
    """PDFVIEW_TRACE: one line per image, to see where the time goes."""

    def __init__(self, path):
        self.file = open(path, "a", buffering=1) if path else None
        self.start = time.perf_counter()

    def lap(self):
        self.start, before = time.perf_counter(), self.start
        return 1000 * (self.start - before)

    def log(self, what, page, **values):
        if self.file:
            self.file.write(f"{time.time():.4f} {what:7} page={page} "
                            + " ".join(f"{k}={v:.1f}" for k, v in values.items()) + "\n")


@dataclass(frozen=True)
class View:
    """What a picture shows: the arguments of Document.render. The same view is the same picture."""
    page: int
    scale: tuple
    clip: tuple
    colors: tuple | None
    query: str
    hit: int | None
    hints: bool
    mark: tuple | None
    rough: bool
    margin: tuple


@dataclass(frozen=True)
class Tint:
    """The selection on one picture of a page: a see-through picture over it. The arguments of document.tint."""
    page: int
    rects: tuple
    scale: tuple
    clip: tuple
    margin: tuple


@dataclass
class Held:
    """An image the terminal has in memory."""
    id: int
    size: int              # bytes
    shape: tuple           # width and height in pixels
    sent: float            # when, on the viewer's clock

    @property
    def share(self):
        return share(self.size, self.shape)


def share(size, shape):
    """How much of the room for images in the terminal one takes, between 0 and 1."""
    return max(size / HELD_BYTES, shape[0] * shape[1] / HELD_PIXELS)


def write_all(data):
    """os.write can stop short when a signal (a resize) arrives: a cut image would garble the screen."""
    view = memoryview(data)
    while view:
        view = view[os.write(1, view):]


def ready(fds, timeout):
    """The fds that select() finds ready within timeout seconds.

    macOS may wake a process up to half the timeout late (timer coalescing): a frame due in 16.7 ms came after
    23. A short wait goes in ever shorter steps, which keeps it within half a millisecond."""
    end = time.monotonic() + timeout
    while True:
        left = end - time.monotonic()
        step = left if left < 0.001 or timeout > 0.1 else 0.6 * left
        found = select.select(fds, [], [], max(0.0, step))[0]
        if found or step == left or left <= 0:
            return found


def keys_mode():
    """cbreak, plus Ctrl-o and Ctrl-s/q delivered as keys (macOS binds Ctrl-o to discard)."""
    tty.setcbreak(0)
    attrs = termios.tcgetattr(0)
    attrs[0] &= ~termios.IXON
    attrs[3] &= ~termios.IEXTEN
    termios.tcsetattr(0, termios.TCSADRAIN, attrs)


class Viewer:
    """State and key handling. `write` and `term_size` are injected so tests need no terminal."""

    def __init__(self, doc, page=1, write=None, term_size=None, clock=time.monotonic):
        self.doc = doc
        self.write = write or write_all
        self.clock = clock
        self.term_size = term_size or (lambda: tuple(shutil.get_terminal_size()))
        self.page = max(1, min(page, doc.pages))
        self.zoom, self.fit_width = 1.0, False
        self.ox = self.oy = 0.0          # pan, in fractions of the zoomed page
        self.cell = (20, 10)             # cell height, width in pixels, until the terminal answers
        self.pixels = False              # the mouse reports pixels, not cells
        self.clicked = None              # (time, x, y) of a click that hit nothing: half a double-click
        self.pressed = None              # the mouse event that put the left button down, while it is down
        self.dragged = None              # the last one of a drag, which may select text
        self.selection = None            # two places in the text, where the drag began and ended: (page, caret)
        self.bg, self.fg = GRAPHITE
        self.dark = False                # recolor the page (toggle with `d`)
        self.count, self.msg, self.url, self.query = "", "", "", ""
        self.msg = self.file_info()      # shown until the first key, as vim does on opening a file
        self.input = None                # [":" or "/", text] while typing on the last line
        self.contents = None             # the table of contents, once it was opened
        self.in_contents = False         # it is on screen instead of the page
        self.rows = None                 # what each line of it shows; None: the page is on screen
        self.picked = None               # the heading last jumped to
        self.swipe = (None, 0.0)         # the last wheel event that counted: (sideways, time)
        self.pull = 0.0                  # pixels the view is past the edge of the page: < 0 above it
        self.lag = 0.0                   # pixels from there to what the screen shows, while it glides
        self.motion = layout.Glide()     # how that changes
        self.travel = 0.0                # pixels scrolled in all: where the screen is, for PDFVIEW_TRACE
        self.framed = 0.0                # the beat of the last frame of a glide
        self.scrolling = False           # the last move was a scroll, not a jump or a page turn
        self.spare = False               # there is time for something else before the next frame
        self.hit = None                  # (page, index) of the match last gone to
        self.mark = None                 # (page, box) of the source line an editor asked for
        self.mailbox = None              # where editors ask, while the viewer runs
        self.hints = None                # typed label prefix while link labels are shown
        self.back, self.forward = [], []  # jump history: (page, oy)
        self.lays = []                   # (page, layout) of the pages on screen, for mouse clicks
        self.cache = {}
        self.inp = term.Input()
        self.force_draw = False
        self.ahead = os.environ.get("PDFVIEW_AHEAD", "1") != "0"
        self.held = {}                   # View -> Held: images the terminal has, oldest first
        self.shown = {}                  # View -> where on screen, and which part of it
        self.last_bottom = b""           # the two rows below the page, as last written
        self.next_id = 1
        self.screen = None               # pane and cell size of the last draw; None: redraw from scratch
        self.drafted = False             # the page on screen is a rough version
        self.linked = []                 # cells that carry a web link: (row, col, length, uri)
        self.painted = {}                # paper-colored cells, under bands on their way: row -> (col, cols, color)
        self.late = False                # the page on screen is an earlier one: the link is busy
        self.heading = 1                 # direction of reading: 1 or -1
        self.quick = False               # the last two turns came close together
        self.turned_at = self.active_at = float("-inf")
        self.flight = {}                 # receipt number -> (bytes of image data, when sent, alone on the link)
        self.receipts = 0                # the last number used
        self.answers = False             # the terminal sends receipts
        self.answer_at = 0.0             # when one was last asked for or came in
        self.trip = math.inf             # seconds until an answer, with nothing to carry
        self.link_free = 0.0             # when the link will have carried what was sent, at self.cost
        self.cost = None                 # seconds that the link and the terminal take for an image byte
        self.trace = Trace(os.environ.get("PDFVIEW_TRACE"))
        self.shown_title = None

    # --- layout and rendering --------------------------------------------
    def page_layout(self, n, oy=0.0, shift=0):
        cols, lines = self.term_size()
        return layout.compute(cols, lines, self.cell, self.doc.size(n), self.zoom, self.fit_width, self.ox, oy, shift)

    def layout(self):
        lay = self.page_layout(self.page, self.oy)
        self.ox, self.oy = lay.ox, lay.oy
        return lay

    def apart(self):
        """Pixels from the end of a page to the start of the next one: a pane, and a row between them."""
        return (layout.page_rows(self.term_size()[1]) + 1) * self.cell[0]

    def moved(self, way):
        """The place `way` pixels below the current one: (page, oy, pull), and how far that really is.

        Less than `way` at the ends of the document. The page is the one that fills most of the pane."""
        n, oy, pull, rest = self.page, self.oy, self.pull, 0.0
        y = None
        while True:
            lay = self.page_layout(n, oy)
            last = lay.max_oy * lay.full_h
            y = lay.oy * lay.full_h + pull + way if y is None else y
            pull = min(y, 0.0) + max(y - last, 0.0)
            if (n == 1 and pull < 0) or (n == self.doc.pages and pull > 0):
                pull, rest = 0.0, pull
            if abs(pull) <= self.apart() / 2:
                return n, max(0.0, min(y, last)) / lay.full_h, pull, way - rest
            n += 1 if pull > 0 else -1
            before = self.page_layout(n, 1.0)
            y = pull - self.apart() if pull > 0 else before.max_oy * before.full_h + self.apart() + pull

    def in_view(self):
        """(page, layout) of what the screen shows now: one page, or two that meet."""
        n, oy, pull, _ = self.moved(self.lag)
        lays = [(n, self.page_layout(n, oy, -round(pull)))]
        if pull > 0:
            lays.append((n + 1, self.page_layout(n + 1, 0.0, self.apart() - round(pull))))
        elif pull < 0:
            lays.insert(0, (n - 1, self.page_layout(n - 1, 1.0, -self.apart() - round(pull))))
        return [(n, lay) for n, lay in lays if lay.slices()]

    def page_colors(self):
        """(paper, ink) for a dark page: the pane's colors, or graphite in a light pane."""
        return (self.bg, self.fg) if statusline.is_dark(self.bg) else GRAPHITE

    def view(self, n, lay, band, level=0):
        """What to render for a band of page n, at one of LEVELS."""
        size, (part, rough) = self.doc.size(n), LEVELS[level]
        q = part * lay.quality(band, quality(self.cell), MAX_PIXELS)
        margin = (round(band.above * q), round(band.below * q), self.bg)
        return View(n, lay.scale(*size, q), lay.clip(band, *size), self.page_colors() if self.dark else None,
                    self.query, self.hit[1] if self.hit and self.hit[0] == n else None,
                    self.hints is not None and n == self.page,
                    self.mark[1] if self.mark and self.mark[0] == n else None, rough, margin)

    def best(self, views):
        """The sharpest of these views that the terminal has, or None."""
        return next((view for view in views if self.fresh(view)), None)

    def render(self, view):
        """The PNG for a view, from the cache when possible; None if the page cannot be drawn."""
        if isinstance(view, Tint):
            return tint(view.rects, view.scale, view.clip, view.margin)
        if view in self.cache:
            return self.cache[view]
        smaller = 1.0
        while True:
            above, below, color = view.margin
            try:
                png = self.doc.render(view.page, tuple(s * smaller for s in view.scale), view.clip, view.colors,
                                      view.query, view.hit, view.hints, view.mark, view.rough,
                                      (round(above * smaller), round(below * smaller), color))
            except Exception:  # noqa: BLE001 - a page PDFium cannot draw must not end the session
                return None
            if len(png) <= MAX_PNG or smaller < 0.2:
                while len(self.cache) >= CACHE_SIZE:
                    self.cache.pop(next(iter(self.cache)))
                self.cache[view] = png
                return png
            smaller *= 0.7                            # too heavy for Herdr: render coarser

    def beyond(self, way):
        """The bands after those in view, downwards (1) or upwards (-1): (page, layout, band), nearest first."""
        n, lay = self.in_view()[0 if way < 0 else -1]
        seen = [s.band for s in lay.slices()]
        while True:
            bands = lay.bands()
            rest = bands[max(seen) + 1:] if way > 0 else bands[:min(seen)][::-1]
            yield from ((n, lay, band) for band in rest)
            n += way
            if not 1 <= n <= self.doc.pages:
                return
            lay = self.page_layout(n)
            seen = [-1 if way > 0 else len(lay.bands())]

    def wanted(self):
        """Views worth having in the terminal, most useful first, each with the rougher ones that would do."""
        def level(piece, best):
            return [self.view(*piece, k) for k in range(best + 1)]

        if self.in_contents:                          # the page of the selected heading, once the cursor rests
            heading = self.contents.target()
            if heading and not self.moving():
                lay = self.page_layout(heading.page)
                yield from (level((heading.page, lay, lay.bands()[s.band]), 0) for s in lay.slices())
            return
        # Near: to the end of what the next page turn shows. Behind: a pane.
        near = [(n, lay, band) for n, lay, band in self.ahead_of_view(1)
                if n == self.page or self.heading < 0 or band.start < lay.rows * lay.cell_h]
        behind = itertools.islice(self.beyond(-self.heading), math.ceil(self.layout().rows / layout.BAND_ROWS))
        if self.moving() or self.lag:                 # a sharp page now would hold up the next turn
            if self.ahead and self.answers:
                shown = [(n, lay, lay.bands()[s.band]) for n, lay in self.in_view() for s in lay.slices()]
                empty = [p for p in shown if not self.best(level(p, len(LEVELS) - 1))]
                # What is missing on screen, what comes into view next, and then better ones for what shows.
                yield from (level(p, self.passing()) for p in [*empty, *near, *shown])
                if not self.scrolling:                # rough pages to flip to; a glide would wait behind them
                    yield from (level(p, 2) for p in self.ahead_of_view(AHEAD))
            return
        yield from (level(p, 0) for p in near)
        yield from (level(p, 0) for p in behind)
        if self.ahead:
            yield from (level(p, 1) for p in self.ahead_of_view(AHEAD))     # a glide shows no rough ones

    def ahead_of_view(self, pages):
        """The bands that come next in the direction of reading, up to so many pages from this one."""
        return itertools.takewhile(lambda p: abs(p[0] - self.page) <= pages, self.beyond(self.heading))

    def preload(self):
        """While idle, render what comes next and send it to the terminal.

        A turn then only has to name the image: no rendering and no transfer.
        Returns True when it did something, so there may be more to do."""
        if self.hints is not None or self.busy():
            return False
        near = list(self.shown)
        for views in itertools.islice(self.wanted(), CACHE_SIZE):      # more would push each other out, forever
            have = self.best(views)
            if have:
                near.append(have)
                continue
            view, known = views[-1], views[-1] in self.cache
            png = self.render(view)
            if png and self.ahead and self.clock() - self.active_at < HELD_SECONDS:    # else nobody reads
                near.append(view)
                if self.upload(view, png, near):
                    return True
            if png and not known:
                return True                           # one picture per idle tick
        return False

    # --- what is on its way to the terminal --------------------------------
    def ask_receipt(self, size):
        """The bytes that make the terminal confirm size bytes of image data, written right after them."""
        now = self.clock()
        self.receipts += 1
        self.flight[self.receipts] = size, now, not self.flight
        self.answer_at, self.link_free = now, max(self.link_free, now) + size * (self.cost or 0.0)
        return term.receipt(self.receipts)

    def receipt(self, n):
        """Everything up to question n has arrived."""
        size, sent, alone = self.flight.get(n, (0, 0.0, False))
        took = self.clock() - sent
        if alone:                                     # nothing was ahead of it on the link
            self.trip = min(self.trip, took)
            if size > 5000:
                cost = (took - self.trip) / size
                self.cost = cost if self.cost is None else (self.cost + cost) / 2
                self.trace.log("receipt", self.page, kB=size / 1000, ms=1000 * took, s_per_MB=1e6 * self.cost)
        self.answers, self.answer_at = True, self.clock()
        self.flight = {k: v for k, v in self.flight.items() if k > n}
        if not self.flight:
            self.link_free = min(self.link_free, self.clock())       # it was quicker than it seemed

    def busy(self):
        """True while so much is on its way that another image would only make key presses wait longer."""
        if self.flight and self.clock() - self.answer_at > ANSWER_SECONDS:
            self.flight, self.answers = {}, False     # the app is gone, or this terminal never answers
        if not self.answers:
            return False
        # A frame or a key press waits for what was sent before it: so no more than the link carries in a frame.
        # The answers take longer, on a link that is far away: they would hold up the pictures that come next.
        return sum(size for size, _, _ in self.flight.values()) > WINDOW or self.link_free - self.clock() > FRAME

    def settle(self):
        """Wait for receipts still to come: whoever reads the keyboard next would take them for keys."""
        end = self.clock() + 1.0
        while self.answers and self.flight and self.clock() < end:
            self.apply((self.read(0.1) or ([], []))[1])

    # --- images in the terminal -------------------------------------------
    def make_room(self, pngs, keep):
        """Free the oldest held images not in keep until these fit. Returns whether they do.

        Frees nothing when that would not be enough: two neighbors could otherwise evict each other forever."""
        excess = sum(h.share for h in self.held.values()) + sum(share(len(p), png_size(p)) for p in pngs) - 1
        spare = [view for view in self.held if view not in keep]
        if excess > sum(self.held[view].share for view in spare):
            return False
        for view in spare:
            if excess <= 0:
                break
            excess -= self.held[view].share
            self.write(term.free(self.held.pop(view).id))
        return True

    def fresh(self, view):
        """The held image for a view, if the terminal can be trusted to still have it."""
        held = self.held.get(view)
        return held if held and (view in self.shown or self.clock() - held.sent < HELD_SECONDS) else None

    def lost(self, image_id):
        """The terminal no longer has this image. Returns True when that left a hole on screen."""
        view = next((v for v, h in self.held.items() if h.id == image_id), None)
        if view is None:
            return False
        self.trace.log("lost", view.page)
        del self.held[view]
        self.forget_hidden()                          # the others may be gone too
        return self.shown.pop(view, None) is not None

    def forget_hidden(self):
        """Stop counting on images that are not on screen: they may not survive a reconnect."""
        for view in [v for v in self.held if v not in self.shown]:
            self.write(term.free(self.held.pop(view).id))

    def send(self, view, png):
        """The bytes that give the terminal an image, and have it say when it has arrived."""
        old = self.held.pop(view, None)
        self.held[view] = Held(self.next_id, len(png), png_size(png), self.clock())
        self.next_id += 1
        return (term.free(old.id) if old else b"") + term.upload(png, self.held[view].id) + self.ask_receipt(len(png))

    def upload(self, view, png, keep):
        """Send an image ahead of time. Returns False when the terminal has it or there is no room."""
        if self.fresh(view) or view in self.shown or not self.make_room([png], keep):
            return False
        self.trace.lap()
        self.write(self.send(view, png))
        self.trace.log("ahead", view.page, kB=len(png) / 1000, write_ms=self.trace.lap())
        return True

    def show(self, places, rising=False):
        """The bytes that show these places, {view: (row, col, cols, rows, part, layer)}, and nothing else.

        New ones first, so the pane is never empty. A terminal may also draw between two of them. While the
        pages rise, the lowest goes first, else the highest: then two pictures never leave a row between them."""
        moved = sorted((view for view, place in places.items() if self.shown.get(view) != place),
                       key=lambda view: (places[view][5], -places[view][0] if rising else places[view][0]))
        out = [term.move(*places[view][:2]) + term.place(self.held[view].id, *places[view][2:], report=True)
               for view in moved]
        for view in self.shown:
            if view not in places and view in self.held:       # a drag makes many tints, each for a moment
                out.append(term.free(self.held.pop(view).id) if isinstance(view, Tint)
                           else term.unplace(self.held[view].id))
        self.shown = places
        return b"".join(out)

    # --- drawing ----------------------------------------------------------
    def status(self):
        if self.input:
            mode = {":": "COMMAND", "/": "SEARCH"}[self.input[0]]
            text = f"{self.input[0]}{self.input[1]}{statusline.CURSOR}"
        elif self.hints is not None:
            mode, text = "LINK", f"type a label: {self.hints}{statusline.CURSOR}"
        elif self.in_contents:
            typed = self.contents.filter
            mode, text = "CONTENTS", "" if typed is None else f"/{typed}{statusline.CURSOR}"
        else:
            mode, text = "NORMAL", self.count or self.msg
        here = self.section()
        section = "Enter go  h/l fold  / filter  q close" if self.in_contents else \
            self.doc.outline()[here].title if here is not None else "? help"
        return statusline.Status(mode, text, self.page, self.doc.pages, self.zoom, self.fit_width, self.dark,
                                 statusline.is_dark(self.bg), section, self.url)

    def section(self):
        """Index of the section being read, or None."""
        outline = self.doc.outline()
        if self.picked in outline and self.picked.page == self.page:
            return outline.index(self.picked)         # not another one that starts on the same page
        return toc.current(outline, self.page)

    def title(self):
        """Like `nvim README.md`: the program and the file without its folders. The page is in the bar."""
        return f"pdfview {os.path.basename(self.doc.path)}"

    def file_info(self):
        """Like vim's Ctrl-g: the file's path and size."""
        path, home = os.path.abspath(self.doc.path), os.path.expanduser("~")
        if path.startswith(home + os.sep):
            path = "~" + path[len(home):]
        return f'"{path}" {self.doc.pages} page{"s" if self.doc.pages != 1 else ""}'

    def moving(self):
        """True until the keys have rested for a moment."""
        return self.clock() - self.turned_at < FLIP_SECONDS

    def glide(self):
        """Move what the screen shows closer to where the view is, for a frame now."""
        now = self.clock()
        self.lag = self.motion.lag(now)
        if abs(self.lag) < 0.5:
            self.lag = 0.0
            self.motion.stop()
        # Frames keep to a beat: timed from the frame before, each would come a little late, and a 60 Hz
        # display would miss one every few frames. After a long stop the beat starts again.
        beats = math.floor((now + 0.001 - self.framed) / FRAME)
        self.framed = self.framed + beats * FRAME if beats < 3 else now
        self.spare = True

    def passing(self):
        """The level of what is sent while things move. A glide shows each picture for a while: a rough one, next
        to a sharp one, makes a line across the page. Pages flipped by do not stay."""
        if not self.scrolling:
            return 2
        if self.cost is None:                         # not measured yet, or the terminal does not answer
            return 1
        return 0 if self.cost < FAST else 1 if self.cost < SLOW else 2

    def choose(self, n, lay, band, draft):
        """The view to show for a band now: a rough one while things move, or the best that is there."""
        views = [self.view(n, lay, band, level) for level in range(len(LEVELS))]
        have = self.best(views)
        if have and (draft or have == views[0]):
            return have, views[0]
        if draft:
            return views[self.passing() if abs(self.lag) < self.apart() else 2], views[0]
        return views[0], views[0]

    def draw(self):
        """Draw the page and the two rows below it.

        A rough page comes first when pages go by quickly, or when the terminal has only that one.
        When the link cannot keep up, only the bar changes: the page follows once there is
        room, and pages passed in the meantime are never sent. A glide never waits: what is
        missing stays empty for a moment."""
        if self.title() != self.shown_title:
            self.shown_title = self.title()
            self.write(term.title(self.shown_title))
        if self.in_contents:
            self.draw_contents()
            return
        gliding = bool(self.lag)
        if gliding:
            self.glide()
        self.layout()
        lays = self.in_view()
        rising = gliding and bool(self.lays) and (lays[0][0], -lays[0][1].top) > (self.lays[0][0], -self.lays[0][1].top)
        if self.dragged:                              # what is under the mouse may have scrolled away
            self.lays = lays
            self.drag(self.dragged)
        slices = [(n, lay, lay.bands()[s.band], s) for n, lay in lays for s in lay.slices()]
        screen = (self.term_size(), self.cell)
        new_screen = not self.ahead or screen != self.screen
        if new_screen:                                # it is cleared below, and that drops the held images too
            self.held, self.shown, self.linked, self.painted = {}, {}, [], {}
        draft = gliding or self.moving() and (self.quick or self.scrolling or any(
            self.best([self.view(n, lay, band, k) for k in (1, 2)]) for n, lay, band, _ in slices))
        self.trace.lap()
        places, pngs, holes, levels, tints = {}, {}, [], [], {}
        for n, lay, band, s in slices:
            view, best = self.choose(n, lay, band, draft)
            if not self.fresh(view):
                if draft and not new_screen and (self.busy() or gliding and pngs):
                    holes.append((lay, s, self.doc.paper(n, view.colors)))
                    continue
                if not draft and pngs and not new_screen:      # sharpen one after another: a key press may come
                    view = self.best([self.view(n, lay, band, k) for k in (1, 2)]) or view
            if not self.fresh(view):
                png = self.render(view)
                if not png:
                    self.msg = "could not render this page"
                    continue
                pngs[view] = png
            levels.append(0 if view == best else 1 if view.scale == best.scale else 2)      # see LEVELS
            places[view] = lay, s
            over = self.selected(n, lay, band)
            if over:
                tints[over] = lay, s
        places.update(tints)
        pngs.update({over: self.render(over) for over in tints if not self.fresh(over)})
        render_ms = self.trace.lap()
        self.late = bool(holes)
        if holes and not gliding:
            self.draw_status()
            return
        self.lays, self.drafted = lays, gliding or any(levels)     # after a glide, the links are still to come
        out = []
        if new_screen:
            out += [term.DELETE_IMAGES, term.CLEAR]
            self.screen = screen
        elif self.rows is not None:
            out += [term.move(row, 1) + term.CLEAR_LINE for row in range(1, lays[0][1].rows + 1)]
        self.rows = None
        out.append(self.paper_cells(holes))
        out.append(self.link_cells([] if self.drafted or not places else self.web_links()))
        if pngs and self.ahead:
            if not self.make_room(pngs.values(), {*self.shown, *places}):
                self.forget_hidden()                  # a page to read comes first
                pngs.update({view: self.render(view) for view in places if view not in self.held})
            out += [self.send(view, png) for view, png in pngs.items()]
        where = {}
        for view, (lay, s) in places.items():
            shape = png_size(pngs[view]) if view in pngs else self.held[view].shape
            tinted = isinstance(view, Tint)           # see-through: twice over a row would make a line
            rows = s.rows if tinted else s.rows + s.over
            where[view] = s.row, lay.col0, lay.box_cols, rows, self.part(shape, lay, s, rows), int(tinted)
        if self.ahead:
            out.append(self.show(where, rising))
        else:
            out += [term.move(*place[:2]) + term.image(pngs[view], *place[2:]) for view, place in where.items()]
        bottom = self.bottom()
        if not gliding or bottom != self.last_bottom:
            out.append(bottom)
        self.last_bottom = bottom
        if any(out):                                  # the last frames of a glide move by less than a pixel
            self.write(b"".join([term.SYNC_BEGIN, *out, term.SYNC_END]))
        if sum(held.share for held in self.held.values()) > 1:
            self.forget_hidden()
        self.active_at = self.clock()
        self.trace.log("glide" if gliding else "draft" if self.drafted else "send" if pngs else "place", self.page,
                       render_ms=render_ms, kB=sum(len(o) for o in out) / 1000, write_ms=self.trace.lap(),
                       y=self.travel + self.lag, few=levels.count(1), half=levels.count(2), holes=len(holes),
                       new=len(pngs))

    @staticmethod
    def part(shape, lay, s, rows):
        """The (x, y, width, height) that rows from a slice show of an image of this shape, in its pixels."""
        width, height = shape
        band, (start, across) = lay.bands()[s.band], lay.across
        kx, ky = width / across, height / (band.above + band.end - band.start + band.below)
        x, y = round((lay.left - start) * kx), round(s.skip * ky)
        w, h = round(lay.box_cols * lay.cell_w * kx), round(rows * lay.cell_h * ky)
        return x, y, min(w, width - x), min(h, height - y)

    def draw_contents(self):
        """The table of contents in place of the page. The terminal keeps the page's image, so closing is instant."""
        cols, lines = self.term_size()
        height = layout.page_rows(lines)
        out = [term.SYNC_BEGIN]
        if self.rows is None:
            out.append(self.show({}) if self.ahead else term.DELETE_IMAGES)
            self.linked, self.painted, self.drafted, self.late = [], {}, False, False
        rows = self.contents.lines(cols, height, self.section(), statusline.is_dark(self.bg))
        before = self.rows if self.rows and self.rows[0] == (cols, height) else [None] * (height + 1)
        out += [term.move(n, 1) + row.encode() + term.CLEAR_LINE
                for n, row in enumerate(rows, 1) if row != before[n]]
        self.rows = [(cols, height), *rows]
        out += [self.bottom(), term.SYNC_END]
        self.write(b"".join(out))
        self.active_at = self.clock()

    def slack(self, n, lay):
        """How far beside a link a click may land, in page points: half a cell."""
        return 0.5 * max(lay.cell_size_on_page(*self.doc.size(n)))

    def web_links(self):
        """The cells where a click finds a link that leaves the document, as runs (row, col, length, uri)."""
        runs = []
        for n, lay in self.lays:
            size, slack, best = self.doc.size(n), self.slack(n, lay), {}
            for link in self.doc.links(n):
                for cell in lay.cells_near(link.rect, *size):
                    at = lay.cell_to_page(*cell, *size)
                    d = link.distance(*at) if at else slack + 1
                    if d <= slack and (cell not in best or d < best[cell][0]):
                        best[cell] = d, link.uri
            for (col, row), (_, uri) in sorted(best.items(), key=lambda item: item[0][::-1]):
                if not uri:
                    continue
                if runs and runs[-1][0] == row and runs[-1][1] + runs[-1][2] == col and runs[-1][3] == uri:
                    runs[-1][2] += 1
                else:
                    runs.append([row, col, 1, uri])
        return runs

    def paper_cells(self, holes):
        """The bytes that give the cells under bands still on their way the color of the paper, and the others
        back the pane's: Preview, too, shows blank paper where it has yet to draw. holes: (layout, slice, color).

        Not the cells on the edge of the pane: Ghostty, and so Herdr, can stretch their color into the window's
        border, and it would flash."""
        rows, ch = {}, self.cell[0]
        for lay, s, color in holes:
            col, end = max(2, lay.col0), min(lay.cols - 1, lay.col0 + lay.box_cols - 1)
            for row in range(max(2, s.row), s.row + s.rows):
                if lay.top <= (row - 0.5) * ch < lay.top + lay.height and col <= end:   # not between two pages
                    rows[row] = col, end - col + 1, color
        out = []
        for row in sorted(self.painted.keys() | rows.keys()):
            was, now = self.painted.get(row), rows.get(row)
            if was != now:
                out += [term.move(row, was[0]) + term.fill(was[1])] if was else []
                out += [term.move(row, now[0]) + term.fill(now[1], now[2])] if now else []
        self.painted = rows
        return b"".join(out)

    def link_cells(self, runs):
        """The bytes that make the blank cells under the page carry these links, for Cmd-click.

        The image covers the cells, so nothing of this shows."""
        if runs == self.linked:
            return b""
        out = [term.move(row, col) + b" " * n for row, col, n, _ in self.linked]
        out += [term.move(row, col) + term.hyperlink(uri, " " * n).encode() for row, col, n, uri in runs]
        self.linked = runs
        return b"".join(out)

    def bottom(self):
        """The bytes of the last two rows: the bar, and below it messages and typing."""
        cols, lines = self.term_size()
        status = self.status()
        bar = term.move(max(1, lines - 1), 1) + statusline.render(status, cols).encode()
        return bar if lines < 2 else bar + term.move(lines, 1) + statusline.message(status, cols).encode()

    def draw_status(self):
        self.last_bottom = self.bottom()
        self.write(self.last_bottom)

    # --- actions ----------------------------------------------------------
    def still(self):
        """Nothing glides, and no other page shows: what follows is a jump."""
        self.pull = self.lag = 0.0
        self.motion.stop()
        self.scrolling = False

    def slide(self, way):
        """The view went `way` pixels down: let the screen follow."""
        if not self.lag:
            self.framed = self.clock() - FRAME        # the first step is due now
        self.travel += way
        self.trace.log("step", self.page, way=way)
        if self.ahead:
            self.motion.step(self.clock(), way)
            self.lag = self.motion.lag(self.clock())
        self.scrolling = True
        if way:
            self.heading = 1 if way > 0 else -1

    def pan(self, step):
        """Move down the page by a part of it, not past its edges."""
        lay, at = self.layout(), self.oy
        self.oy += step
        self.layout()
        way, self.pull = (self.oy - at) * lay.full_h - self.pull, 0.0
        self.slide(way)

    def goto(self, n, top=0.0):
        self.still()
        n = max(1, min(n, self.doc.pages))
        if n != self.page:
            self.heading = -1 if n == self.page - 1 else 1
            self.page, self.oy = n, top

    def jump(self, n, top=None):
        """Go to a page and remember where we came from (Ctrl-o returns)."""
        here = (self.page, self.oy)
        self.goto(n)
        if top is not None:
            self.oy = top
        self.layout()                                # clamp, so equal places compare equal
        if (self.page, self.oy) != here:
            self.back.append(here)
            self.forward.clear()

    def reveal(self, page, box):
        """Go to a rectangle on a page, and pan only when it is not in view."""
        size = self.doc.size(page)
        lay = layout.compute(*self.term_size(), self.cell, size, self.zoom, self.fit_width)
        self.ox = layout.reveal(box[0] / size[0], self.ox, lay.view_w / lay.full_w, margin=0.1)
        self.jump(page, layout.reveal(box[1] / size[1], self.oy if page == self.page else None,
                                      lay.view_h / lay.full_h))

    def show_place(self, place):
        """Go to the place an editor asked for (SyncTeX forward search) and highlight it."""
        if self.doc.changed():                        # compiled just now: the place is in the new file
            with contextlib.suppress(ValueError):
                self.reload()
        if not 1 <= place.page <= self.doc.pages:
            self.msg = f"{place.source} is on page {place.page}, which this file does not have"
            return
        self.input, self.hints, self.count, self.url, self.in_contents = None, None, "", "", False
        box = self.doc.typeset_to_view(place.page, place.box)
        if box:
            self.reveal(place.page, box)
        else:
            self.jump(place.page)
        self.mark = (place.page, box) if box else None
        self.msg = f"{place.source}  (Ctrl-o back)"

    def history(self, src, dst):
        if not src:
            self.msg = "no more jumps"
            return
        dst.append((self.page, self.oy))
        self.still()
        self.page, self.oy = src.pop()

    def follow(self, link):
        if link.page:
            self.jump(link.page, link.top)
            self.msg = f"page {link.page}  (Ctrl-o back)"
        elif link.uri:
            self.url = link.uri
            self.msg = f"copied {link.uri}"
            self.write(term.clipboard(link.uri))

    def wheel(self, way, sideways=False):
        """One wheel event, down or right (1), up or left (-1): a few rows or columns.

        No hand moves in a straight line, so a swipe keeps the direction it started in."""
        self.hints, self.count = None, ""
        was_sideways, at = self.swipe
        if sideways != was_sideways and self.clock() - at < SWIPE_SECONDS:
            return
        self.swipe = sideways, self.clock()
        lay = self.layout()
        if sideways:
            self.ox += way * WHEEL_COLUMNS * lay.cell_w / lay.full_w
            self.layout()                             # clamp the pan
            return
        self.page, self.oy, self.pull, far = self.moved(way * WHEEL_ROWS * lay.cell_h)
        self.slide(far)

    def click(self, mouse):
        """A click follows a link; a double-click beside links opens the source."""
        before, self.clicked = self.clicked, None
        hits = [(n, lay, lay.to_page(mouse.x, mouse.y, *self.doc.size(n))) for n, lay in self.lays]
        n, lay, at = next((hit for hit in hits if hit[2]), (None, None, None))
        if not at:
            return
        link = self.doc.link_at(n, *at, slack=self.slack(n, lay))
        if link:
            self.follow(link)
        elif before and self.clock() - before[0] < DOUBLE_SECONDS and max(abs(mouse.x - before[1]),
                                                                          abs(mouse.y - before[2])) <= 1:
            self.open_source(n, *at)
        else:
            self.clicked = self.clock(), mouse.x, mouse.y

    # --- selecting text ---------------------------------------------------
    def place_at(self, mouse):
        """The place in the text nearest to the mouse, as (page, caret), or None on a page without text."""
        near = [(lay.nearest(mouse.x, mouse.y, *self.doc.size(n)), n) for n, lay in self.lays]
        if not near:
            return None
        (at, _), n = min(near, key=lambda hit: hit[0][1])
        caret = self.doc.caret(n, *at)
        return None if caret is None else (n, caret)

    def drag(self, mouse):
        """The mouse moved with the left button down. By less than a cell, it can still be a click."""
        if self.pressed and (self.dragged or max(abs(mouse.x - self.pressed.x), abs(mouse.y - self.pressed.y)) >= 1):
            start = self.selection[0] if self.selection else self.place_at(self.pressed)
            end, self.dragged = self.place_at(mouse), mouse
            self.selection = (start, end) if start and end else None

    def release(self, mouse):
        """The left button went up: the end of a drag copies what it selected, anything else is a click."""
        self.drag(mouse)
        dragged, self.pressed, self.dragged = self.dragged, None, None
        if not dragged:
            self.click(mouse)
            return
        text = "\n".join(self.doc.passage(*span) for span in self.spans())
        if text.strip():
            self.write(term.clipboard(text))
            self.msg = f'copied "{textwrap.shorten(text, 60, placeholder="...")}"'
        elif not self.selection:
            self.msg = "no text to select here"

    def spans(self):
        """The selection page by page: (page, start, end)."""
        if not self.selection:
            return []
        (first, start), (last, end) = sorted(self.selection)
        return [(n, start if n == first else 0, end if n == last else math.inf) for n in range(first, last + 1)]

    def selected(self, n, lay, band):
        """The Tint over the picture of a band of page n, or None when nothing on it is selected."""
        view = self.view(n, lay, band)
        rects = tuple(r for page, *span in self.spans() if page == n for r in self.doc.boxes(n, *span)
                      if r[1] < view.clip[3] and r[3] > view.clip[1])
        return Tint(n, rects, view.scale, view.clip, view.margin[:2]) if rects else None

    def open_source(self, n, x, y):
        """Open the line of LaTeX that made this spot in the editor (SyncTeX backward search)."""
        at = self.doc.view_to_typeset(n, x, y)
        try:
            if not at:
                raise ValueError("SyncTeX cannot find the source on a rotated page")
            file, line = synctex.backward(self.doc.path, n, *at)
            synctex.open_editor(file, line)
            self.msg = f"{os.path.basename(file)}:{line}"
        except ValueError as e:
            self.msg = str(e)

    def hint_key(self, k):
        links = self.doc.links(self.page)
        labels = hint_labels(len(links))
        if k in ("\x1b", "\x03", "f"):
            self.hints = None
        elif k in ("\x7f", "\x08"):
            self.hints = self.hints[:-1]
        elif len(k) == 1 and k.isalpha():
            typed = self.hints + k.lower()
            if typed in labels:
                self.hints = None
                self.follow(links[labels.index(typed)])
            elif any(label.startswith(typed) for label in labels):
                self.hints = typed
            else:
                self.hints, self.msg = None, f"no link {typed}"
        return True

    def open_contents(self):
        if not self.doc.outline():
            self.msg = "this file has no table of contents"
            return
        self.contents = self.contents or toc.Contents(self.doc.outline())
        self.contents.open(self.section(), layout.page_rows(self.term_size()[1]))
        self.in_contents, self.lag = True, 0.0        # nothing glides behind it
        self.motion.stop()

    def contents_key(self, k, mouse):
        """A key or a mouse event while the table of contents is on screen."""
        height = layout.page_rows(self.term_size()[1])
        if mouse and mouse.button in (64, 65):
            k = toc.UP[1] if mouse.button == 64 else toc.DOWN[1]
        if mouse and k not in (toc.UP[1], toc.DOWN[1]):
            released = mouse.button == 0 and not mouse.press and mouse.row <= height
            went = self.contents.click(mouse.row) if released else None
        else:
            went = self.contents.key(k, height)
        if went == "close":
            self.in_contents = False
        elif went:
            self.in_contents, self.picked = False, went
            self.jump(went.page, self.doc.heading_top(went))
        return True

    def search(self, query):
        """Set the text to highlight; the next find() starts from what is on screen."""
        self.query, self.hit = query, None

    def find(self, step=1):
        """Go to the next match (step 1) or the one before (-1), around the end of the file."""
        if not self.query:
            return
        page, hits = self.page, self.doc.matches(self.page, self.query)
        if self.hit and self.hit[0] == page:
            i = self.hit[1] + step
        else:                                         # like a cursor at the top of what shows
            top = self.oy * self.doc.size(page)[1]
            i = next((k for k, rects in enumerate(hits) if rects[0][3] > top), len(hits)) - (step < 0)
        if not 0 <= i < len(hits):
            page = self.doc.find(self.query, page + step, step)
            if page is None:
                self.msg = f"/{self.query}  not found"
                self.search("")
                return
            hits = self.doc.matches(page, self.query)
            i = 0 if step > 0 else len(hits) - 1
        self.hit = page, i
        self.reveal(page, hits[i][0])
        self.msg = f"/{self.query}  {i + 1} of {len(hits)} on page {page}"

    def reload(self):
        self.doc.load()
        self.cache.clear()
        self.page = max(1, min(self.page, self.doc.pages))
        self.msg = "reloaded"
        self.contents = self.mark = self.hit = None   # they may have changed
        self.pressed = self.dragged = self.selection = None
        if self.in_contents:
            self.in_contents = False
            self.open_contents()
        self.screen, self.force_draw = None, True     # from scratch: also the way out of a garbled screen

    def command(self, text):
        """Run a : command. Returns False to quit."""
        text = text.strip()
        if text in QUIT_COMMANDS:
            return False
        if text.isdigit():
            self.jump(int(text))
        elif re.fullmatch(r"\d+%", text):
            self.still()
            self.zoom = layout.clamp_zoom(int(text[:-1]) / 100)
        elif text in ("h", "help"):
            self.pager(__doc__)
        elif text in ("f", "file"):
            self.msg = self.file_info()
        elif text == "toc":
            self.open_contents()
        elif text in ("noh", "nohlsearch"):
            self.search("")
            self.mark = None
        elif text:
            self.msg = f"E492: Not a command: {text}"
        return True

    def typing(self, k):
        """Input for : and / on the last line. Returns False to quit."""
        kind, text = self.input
        if k in ("\r", "\n"):
            self.input = None
            if kind == ":":
                return self.command(text)
            if text:
                self.search(text)
            self.find()
        elif k in ("\x1b", "\x03"):
            self.input = None
        elif k in ("\x7f", "\x08"):
            self.input = [kind, text[:-1]] if text else None
        elif len(k) == 1 and k.isprintable():
            self.input[1] += k
        return True

    def key(self, k):
        """Handle one key press or mouse event. Returns False to quit."""
        if self.input:
            return self.typing(k)
        self.msg, self.url = "", ""
        mouse = term.parse_mouse(k, self.cell if self.pixels else None)
        if self.in_contents:
            return self.contents_key(k, mouse)
        if mouse:
            if mouse.button in (64, 65, 66, 67):
                self.wheel(1 if mouse.button % 2 else -1, sideways=mouse.button > 65)
            elif mouse.button == 0 and self.hints is None:
                if mouse.press:
                    self.pressed, self.dragged, self.selection = mouse, None, None
                else:
                    self.release(mouse)
            elif mouse.button == 32:
                self.drag(mouse)
            return True
        self.scrolling = False
        if self.hints is not None:
            return self.hint_key(k)
        if k.isdigit() and (self.count or k != "0"):
            self.count += k
            return True
        count, self.count = self.count, ""
        lay = self.layout()
        step = 0.25 / self.zoom
        if k in ("q", "\x03"):
            return False
        if count and k in ("\r", "\n", "g", "G"):
            self.jump(int(count))
        elif k == "\x1b":
            self.selection = None
        elif k in (":", "/"):
            self.input = [k, ""]
        elif k == "f":
            if self.doc.links(self.page):
                self.hints = ""
            else:
                self.msg = "no links on this page"
        elif k == "c":
            self.open_contents()
        elif k == "\x07":
            self.msg = self.file_info()
        elif k == "\x0f":
            self.history(self.back, self.forward)
        elif k == "\t":
            self.history(self.forward, self.back)
        elif k in ("n", "N") and self.query:
            self.find(1 if k == "n" else -1)
        elif k in ("n", " ", "\x1b[C", "\x1b[6~"):
            self.goto(self.page + 1)
        elif k in ("p", "\x1b[D", "\x1b[5~", "\x7f"):
            self.goto(self.page - 1)
        elif k == "g":
            self.jump(1)
        elif k == "G":
            self.jump(self.doc.pages)
        elif k in ("+", "=", "i"):
            self.still()
            self.zoom = layout.clamp_zoom(self.zoom * ZOOM_STEP)
        elif k in ("-", "o"):
            self.still()
            self.zoom = layout.clamp_zoom(self.zoom / ZOOM_STEP)
        elif k == "0":
            self.still()
            self.zoom, self.ox, self.oy = 1.0, 0.0, 0.0
        elif k == "w":
            self.still()
            self.fit_width, self.oy = not self.fit_width, 0.0
        elif k == "d":
            self.dark = not self.dark
        elif k in ("j", "\x1b[B"):
            if self.oy >= lay.max_oy - 1e-6 and self.page < self.doc.pages:
                self.goto(self.page + 1)
            else:
                self.pan(step)
        elif k in ("k", "\x1b[A"):
            if self.oy <= 1e-6 and self.page > 1:
                self.goto(self.page - 1, top=1.0)
            else:
                self.pan(-step)
        elif k == "l":
            self.ox += step
        elif k == "h":
            self.ox -= step
        elif k == "r":
            self.reload()
        elif k == "t":
            self.pager(self.doc.text(self.page))
        elif k == "?":
            self.pager(__doc__)
        self.layout()                                # clamp the pan
        return True

    def pager(self, text):
        """Show text in less, then come back."""
        self.settle()
        self.write(term.MOUSE_OFF + term.DELETE_IMAGES + term.CLEAR + term.move(1, 1) + term.SHOW_CURSOR)
        self.show_text(text)
        self.write(term.HIDE_CURSOR + term.MOUSE_ON + (term.PIXELS_ON if self.pixels else b""))
        self.screen, self.force_draw = None, True

    def show_text(self, text):
        termios.tcsetattr(0, termios.TCSADRAIN, self.cooked)
        try:
            # -X: less would otherwise leave our screen on its way out, and the viewer would draw over the shell's
            subprocess.run(["less", "-cX"], input=text.encode(), check=False)
        finally:
            keys_mode()

    # --- input ------------------------------------------------------------
    def apply(self, events):
        """Take in terminal replies. Returns True when the page must be redrawn."""
        changed = False
        for kind, value in events:
            if kind == "cell":
                cell = (value[0] or 20, value[1] or 10)
                changed |= cell != self.cell
                self.cell = cell
            elif kind in ("fg", "bg"):
                changed |= value != getattr(self, kind)
                setattr(self, kind, value)
            elif kind == "focus":
                if value:
                    self.active_at = self.clock()
                    self.forget_hidden()
            elif kind == "pixels":
                self.pixels = value
                self.write(term.PIXELS_ON if value else b"")
            elif kind == "receipt":
                self.receipt(value)
            elif kind == "lost":
                changed |= self.lost(value)
            elif kind == "place":
                self.show_place(value)
                changed = True
            elif kind == "theme":
                self.write(term.QUERY_COLORS)         # ask for the new colors
        return changed

    def state(self):
        return (self.page, self.zoom, self.ox, self.oy, self.pull, self.lag, self.fit_width, self.dark, self.doc.mtime,
                self.query, self.hit, self.mark, self.hints is not None,
                self.in_contents and self.contents.state())

    def handle(self, keys, events=()):
        """Process one batch of input. Returns 'quit', 'draw', 'status', or None."""
        changed = self.apply(events)
        before, selection = self.state(), self.selection
        for k in keys:
            if not self.key(k):
                return "quit"
        turned = self.force_draw or before != self.state()
        if turned and keys:
            self.quick, self.turned_at = self.moving(), self.clock()
        if changed or turned or selection != self.selection or (self.late and not self.busy()):
            self.force_draw = False
            if not self.lag or self.frame_due():
                return "draw"
            return None                               # the next frame of the glide shows it
        return "status" if keys else None

    def frame_due(self):
        return self.clock() - self.framed >= FRAME - 0.001

    def idle(self):
        """Work for a quiet moment. Returns 'draw' when the page must be redrawn, 'more' when there is
        more to do soon, or None."""
        if self.doc.changed():
            try:
                self.reload()
                self.force_draw = False               # drawn right away
                return "draw"
            except ValueError:
                return None                           # the file is mid-write: try again next tick
        if self.lag:
            if self.frame_due():
                return "draw"
            spare, self.spare = self.spare, False     # right after a frame there is time for one picture
            return "more" if spare and self.preload() else None
        if (self.drafted or self.late) and not self.moving():
            return None if self.busy() else "draw"
        return "more" if self.preload() else None

    def pause(self, action):
        """Seconds to wait for input before the next idle(), given what the last one returned."""
        if action:
            return 0.0
        if self.lag:
            return max(0.0, self.framed + FRAME - self.clock())
        if self.moving():
            return max(0.01, self.turned_at + FLIP_SECONDS - self.clock())
        return 1.0

    def read(self, timeout):
        """None on timeout, else (keys, events)."""
        if self.inp.pending:
            timeout = min(timeout, 0.05)              # a held Escape: do not keep the user waiting
        found = ready([0, self.mailbox] if self.mailbox else [0], timeout)
        if not found:
            return (self.inp.flush(), []) if self.inp.pending else None
        keys, events = self.inp.feed(os.read(0, 4096).decode(errors="ignore")) if 0 in found else ([], [])
        place = self.mailbox.receive() if self.mailbox in found else None
        return keys, [*events, ("place", place)] if place else events

    def run(self):
        self.cooked = termios.tcgetattr(0)
        with contextlib.suppress(OSError):            # no mailbox: everything but forward search still works
            self.mailbox = remote.Mailbox(self.doc.path)
        resized = [False]

        def stop(*_):
            raise SystemExit(0)                       # unwind through `finally`: leave the terminal clean

        signal.signal(signal.SIGWINCH, lambda *_: resized.__setitem__(0, True))
        signal.signal(signal.SIGTERM, stop)
        signal.signal(signal.SIGHUP, stop)
        self.write(term.TITLE_PUSH + term.ENTER + term.MOUSE_ON + (term.FOCUS_ON if self.ahead else b""))
        keys_mode()
        try:
            self.write(term.QUERY_CELL + term.QUERY_COLORS + term.QUERY_PIXELS
                       + (self.ask_receipt(0) if self.ahead else b""))
            keys = []
            for _ in range(3):                         # collect the replies before the first draw
                got = self.read(0.15)
                if got is None:
                    break
                keys += got[0]
                self.apply(got[1])
            self.draw()
            wait, got = 0.15, (keys, []) if keys else None
            while True:
                if got is None:
                    try:
                        got = self.read(wait)
                    except InterruptedError:
                        got = None
                if got is None:
                    action = self.idle()
                    wait = self.pause(action)
                else:
                    action = self.handle(*got)
                    # With receipts, idle work never gets in the way.
                    wait = self.pause(None) if self.lag else 0.0 if self.answers else 0.15
                    if action == "quit":
                        return
                got = None
                if resized[0]:
                    resized[0] = False
                    self.write(term.QUERY_CELL)
                    action = "draw"
                if action == "draw":
                    self.draw()
                elif action == "status":
                    self.draw_status()
        finally:
            try:
                self.write(term.FOCUS_OFF + term.MOUSE_OFF + term.DELETE_IMAGES + term.LEAVE + term.TITLE_POP)
                self.settle()
            except OSError:
                pass                                  # the terminal is gone (hangup)
            finally:
                if self.mailbox:
                    self.mailbox.close()
                # TCSANOW: draining would block forever when nobody reads the terminal anymore.
                termios.tcsetattr(0, termios.TCSANOW, self.cooked)
