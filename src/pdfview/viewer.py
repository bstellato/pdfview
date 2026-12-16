"""pdfview: page through a PDF in a terminal that shows kitty-graphics images.

Made for Herdr panes: every page goes out as one compressed PNG (small, also
with the app on another machine), and nothing depends on the terminal answering
a graphics capability query. The bar follows the nvim lualine theme (Herdr
graphite / paper palettes, picked from the pane's background). Messages and
typing go in the row below it, as in nvim.

  n space right PgDn   next page          p left PgUp   previous page
  <count> g / Enter    go to page         g / G         first / last page
  + i                  zoom in            - o           zoom out
  w                    fit width / page   0             reset zoom
  h j k l / arrows     pan (j/k turn the page at the edge); the wheel scrolls a few rows
  click                follow a link      f             label the links, type a label
  double-click         open the LaTeX source of this spot in the editor (SyncTeX)
  Cmd-click            open a web link (Ctrl-click in some terminals)
  c                    table of contents (also :toc): j/k move, h/l fold, / filter,
                       Enter or a click jumps, q closes
  Ctrl-o / Tab         back / forward after a jump
  Ctrl-g               show the file's path and page count (also :f)
  /                    search text        n N           next / previous match, until :noh
  d                    dark page on / off (recolor paper and ink to the pane)
  t                    page text in less (select and copy there)
  r                    reload (also automatic when the file changes)
  :                    command line: :12 page, :150% zoom, :noh, :q quit, :help
  q                    quit

A link that leaves the document is copied to the clipboard and shown on the
last line, where the terminal can open it.

Environment:
  PDFVIEW_QUALITY      image pixels per display pixel (default 1, or 2 on a low-density display)
  PDFVIEW_AHEAD=0      do not send pages ahead of time
  PDFVIEW_EDITOR=cmd   what a double-click runs, with %l for the line and %f for the file
  PDFVIEW_TRACE=file   log time and bytes of every image sent
"""
import contextlib
import os
import re
import select
import shutil
import signal
import subprocess
import termios
import time
import tty
from dataclasses import dataclass

from . import layout, remote, statusline, synctex, term, toc
from .document import hint_labels

MAX_PNG = 2_500_000   # Herdr drops images somewhere between 3 and 8 MB
MAX_PIXELS = 6_000_000
ZOOM_STEP = 1.25
WHEEL_ROWS, WHEEL_COLUMNS = 3, 6      # per wheel event, as in Neovim
SWIPE_SECONDS = 0.2   # wheel events closer together than this are one swipe, which goes one way
CACHE_SIZE = 40
HELD_BYTES = MAX_PNG  # images kept in the terminal, together: Herdr lost earlier ones after a large one
HELD_SECONDS = 120    # do not count on older ones: the app may have reconnected, and they are not sent again
DOUBLE_SECONDS = 0.4  # two clicks closer together than this are a double-click
FLIP_SECONDS = 0.3    # turns closer together than this are flipping, not reading
DRAFT = 0.5           # quality of a page drawn while flipping, relative to the normal one
AHEAD = 10            # pages sent ahead in the direction of reading; beyond the next one, rough ones
WINDOW = 100_000      # image bytes on their way before more has to wait: a key press queues up behind them
ANSWER_SECONDS = 3.0  # no receipt for this long: the terminal does not answer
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
            self.file.write(f"{time.time():.3f} {what:7} page={page} "
                            + " ".join(f"{k}={v:.1f}" for k, v in values.items()) + "\n")


@dataclass
class Held:
    """An image the terminal has in memory."""
    id: int
    size: int              # bytes
    sent: float            # when, on the viewer's clock


def write_all(data):
    """os.write can stop short when a signal (a resize) arrives: a cut image would garble the screen."""
    view = memoryview(data)
    while view:
        view = view[os.write(1, view):]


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
        self.pull = 0                    # rows the wheel went past the edge of the page: < 0 upwards
        self.hit = None                  # (page, index) of the match last gone to
        self.mark = None                 # (page, box) of the source line an editor asked for
        self.mailbox = None              # where editors ask, while the viewer runs
        self.hints = None                # typed label prefix while link labels are shown
        self.back, self.forward = [], []  # jump history: (page, oy)
        self.lay = None                  # layout of the last draw, for mouse clicks
        self.cache = {}
        self.inp = term.Input()
        self.force_draw = False
        self.ahead = os.environ.get("PDFVIEW_AHEAD", "1") != "0"
        self.held = {}                   # png -> Held: images the terminal has, oldest first
        self.shown = None                # the png on screen
        self.next_id = 1
        self.screen = None               # pane and cell size of the last draw; None: redraw from scratch
        self.drafted = False             # the page on screen is a rough version
        self.linked = []                 # cells that carry a web link: (row, col, length, uri)
        self.late = False                # the page on screen is an earlier one: the link is busy
        self.heading = 1                 # direction of reading: 1 or -1
        self.quick = False               # the last two turns came close together
        self.turned_at = self.active_at = float("-inf")
        self.flight = {}                 # receipt number -> bytes of image data sent, not yet confirmed
        self.receipts = 0                # the last number used
        self.answers = False             # the terminal sends receipts
        self.answer_at = 0.0             # when one was last asked for or came in
        self.trace = Trace(os.environ.get("PDFVIEW_TRACE"))
        self.shown_title = None

    # --- layout and rendering --------------------------------------------
    def layout(self):
        cols, lines = self.term_size()
        lay = layout.compute(cols, lines, self.cell, self.doc.size(self.page), self.zoom, self.fit_width,
                             self.ox, self.oy)
        self.ox, self.oy = lay.ox, lay.oy
        return lay

    def page_colors(self):
        """(paper, ink) for a dark page: the pane's colors, or graphite in a light pane."""
        return (self.bg, self.fg) if statusline.is_dark(self.bg) else GRAPHITE

    def view(self, lay, q, rough=False):
        """What Document.render needs for this view at quality q; also its key in the cache."""
        size = self.doc.size(self.page)
        colors = self.page_colors() if self.dark else None
        mark = self.mark[1] if self.mark and self.mark[0] == self.page else None
        hit = self.hit[1] if self.hit and self.hit[0] == self.page else None
        return (self.page, lay.scale(*size, q, MAX_PIXELS), lay.clip(*size), colors, self.query, hit,
                self.hints is not None, mark, rough)

    def ready(self, lay, rough=False):
        """The PNG for the current view when the terminal has it already, else None."""
        q = quality(self.cell)
        png = self.cache.get(self.view(lay, q * DRAFT if rough else q, rough))
        return png if png and self.fresh(png) else None

    def render(self, lay, draft=False):
        """PNG for the current view, from the cache when possible; None if the page cannot be drawn."""
        q = quality(self.cell)
        if draft:
            sharp = self.ready(lay)
            if sharp:
                return sharp                          # already in the terminal: nothing is cheaper
            q *= DRAFT
        while True:
            view = self.view(lay, q, draft)
            if view in self.cache:
                return self.cache[view]
            try:
                png = self.doc.render(*view)
            except Exception:  # noqa: BLE001 - a page PDFium cannot draw must not end the session
                return None
            if len(png) <= MAX_PNG or q < 0.4:
                while len(self.cache) >= CACHE_SIZE:
                    self.cache.pop(next(iter(self.cache)))
                self.cache[view] = png
                return png
            q *= 0.7                                  # too heavy for Herdr: render coarser

    def wanted(self):
        """Pages worth having in the terminal, most useful first: (page, rough)."""
        near = [(self.page + self.heading, False), (self.page - self.heading, False)]
        if self.in_contents:                          # the page of the selected heading, once the cursor rests
            heading = self.contents.target()
            return [(heading.page, False)] if heading and not self.moving() else []
        if not self.ahead:
            return near
        far = [(self.page + self.heading * i, True) for i in range(1, AHEAD + 1)]
        if self.moving():                             # a sharp page now would hold up the next turn
            return far if self.answers else []
        return [near[0], *far, near[1]]

    def preload(self):
        """While idle, render the pages around this one and send them to the terminal.

        A turn then only has to name the image: no rendering and no transfer.
        Returns True when it did something, so there may be more to do."""
        if self.hints is not None or self.busy():
            return False
        page, oy, near = self.page, self.oy, [self.shown]
        try:
            for n, rough in self.wanted():
                if 1 <= n <= self.doc.pages:
                    self.page, self.oy = n, 0.0
                    before = next(reversed(self.cache), None)
                    png = self.render(self.layout(), rough)
                    if png and self.ahead and self.clock() - self.active_at < HELD_SECONDS:    # else nobody reads
                        near.append(png)
                        if self.upload(png, near):
                            return True
                    if next(reversed(self.cache), None) != before:
                        return True                   # one page per idle tick
            return False
        finally:
            self.page, self.oy = page, oy
            self.layout()

    # --- what is on its way to the terminal --------------------------------
    def ask_receipt(self, size):
        """The bytes that make the terminal confirm size bytes of image data, written right after them."""
        self.receipts += 1
        self.flight[self.receipts] = size
        self.answer_at = self.clock()
        return term.receipt(self.receipts)

    def receipt(self, n):
        """Everything up to question n has arrived."""
        self.answers, self.answer_at = True, self.clock()
        self.flight = {k: size for k, size in self.flight.items() if k > n}

    def busy(self):
        """True while so much is on its way that another image would only make key presses wait longer."""
        if self.flight and self.clock() - self.answer_at > ANSWER_SECONDS:
            self.flight, self.answers = {}, False     # the app is gone, or this terminal never answers
        return self.answers and sum(self.flight.values()) > WINDOW

    def settle(self):
        """Wait for receipts still to come: whoever reads the keyboard next would take them for keys."""
        end = self.clock() + 1.0
        while self.answers and self.flight and self.clock() < end:
            self.apply((self.read(0.1) or ([], []))[1])

    # --- images in the terminal -------------------------------------------
    def make_room(self, size, keep):
        """Free the oldest held images not in keep until size more bytes fit. Returns whether they do.

        Frees nothing when that would not be enough: two neighbors could otherwise evict each other forever."""
        excess = sum(h.size for h in self.held.values()) + size - HELD_BYTES
        spare = [png for png in self.held if png not in keep]
        if excess > sum(self.held[png].size for png in spare):
            return False
        for png in spare:
            if excess <= 0:
                break
            excess -= self.held[png].size
            self.write(term.free(self.held.pop(png).id))
        return True

    def hold(self, png):
        self.held[png] = Held(self.next_id, len(png), self.clock())
        self.next_id += 1
        return self.held[png].id

    def fresh(self, png):
        """The held image for png, if the terminal can be trusted to still have it."""
        held = self.held.get(png)
        return held if held and self.clock() - held.sent < HELD_SECONDS else None

    def lost(self, image_id):
        """The terminal no longer has this image. Returns True when that left the page blank."""
        png = next((p for p, h in self.held.items() if h.id == image_id), None)
        if png is None:
            return False
        del self.held[png]
        self.forget_hidden()                          # the others may be gone too
        if png != self.shown:
            return False
        self.shown = None
        return True

    def forget_hidden(self):
        """Stop counting on images that are not on screen: they may not survive a reconnect."""
        for png in [p for p in self.held if p != self.shown]:
            self.write(term.free(self.held.pop(png).id))

    def upload(self, png, keep):
        """Send an image ahead of time. Returns False when the terminal has it or there is no room."""
        if self.fresh(png) or png == self.shown:
            return False
        if png in self.held:
            self.write(term.free(self.held.pop(png).id))
        if not self.make_room(len(png), keep):
            return False
        self.trace.lap()
        self.write(term.upload(png, self.hold(png)) + self.ask_receipt(len(png)))
        self.trace.log("ahead", self.page, kB=len(png) / 1000, write_ms=self.trace.lap())
        return True

    def show(self, png, lay):
        """The bytes that put png on screen in place of the image shown now."""
        box = lay.box_cols, lay.box_rows
        if not self.ahead:
            self.shown = png
            return term.image(png, *box)
        if png == self.shown:
            return b""
        out, old, held = b"", self.held.get(self.shown), self.fresh(png)
        if held:
            out = term.place(held.id, *box, report=True)
        else:
            if png in self.held:
                out = term.free(self.held.pop(png).id)
            if not self.make_room(len(png), [self.shown]):
                self.forget_hidden()                  # a page to read comes first
            out += term.image(png, *box, self.hold(png)) + self.ask_receipt(len(png))
        before, self.shown = self.shown, png
        if not old:
            return out
        if sum(h.size for h in self.held.values()) > HELD_BYTES:
            return out + term.free(self.held.pop(before).id)
        return out + term.unplace(old.id)             # last, so the pane is never empty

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

    def draw(self):
        """Draw the page and the two rows below it.

        A rough page comes first when pages go by quickly, or when the terminal has only that one.
        When the link cannot keep up, only the bar changes: the page follows once there is
        room, and pages passed in the meantime are never sent."""
        if self.title() != self.shown_title:
            self.shown_title = self.title()
            self.write(term.title(self.shown_title))
        if self.in_contents:
            self.draw_contents()
            return
        lay = self.layout()
        draft = self.moving() and (self.quick or bool(self.ready(lay, rough=True)))
        self.trace.lap()
        png = self.render(lay, draft)
        render_ms, known = self.trace.lap(), self.fresh(png)
        screen = (self.term_size(), self.cell)
        self.late = draft and not known and png != self.shown and screen == self.screen and self.busy()
        if self.late:
            self.draw_status()
            return
        self.lay = lay
        self.drafted = draft and bool(png) and png != self.cache.get(self.view(lay, quality(self.cell)))
        out = [term.SYNC_BEGIN]
        if not self.ahead or not png or screen != self.screen:
            out += [term.DELETE_IMAGES, term.CLEAR]   # this drops the held images too
            self.held.clear()
            self.screen, self.shown, known = screen, None, None
            self.linked = []
        elif self.rows is not None:
            out += [term.move(row, 1) + term.CLEAR_LINE for row in range(1, lay.rows + 1)]
        self.rows = None
        out.append(self.link_cells(self.web_links(lay) if png and not self.drafted else []))
        if png:
            out += [term.move(lay.row0, lay.col0), self.show(png, lay)]
        else:
            self.msg = "could not render this page"
        out += [self.bottom(), term.SYNC_END]
        self.write(b"".join(out))
        self.active_at = self.clock()
        self.trace.log("draft" if self.drafted else "place" if known else "send", self.page, render_ms=render_ms,
                       kB=sum(len(o) for o in out) / 1000, write_ms=self.trace.lap())

    def draw_contents(self):
        """The table of contents in place of the page. The terminal keeps the page's image, so closing is instant."""
        cols, lines = self.term_size()
        height = layout.page_rows(lines)
        out = [term.SYNC_BEGIN]
        if self.rows is None:
            held = self.held.get(self.shown)
            out.append(term.unplace(held.id) if held else term.DELETE_IMAGES)
            self.shown, self.linked, self.drafted, self.late = None, [], False, False
        rows = self.contents.lines(cols, height, self.section(), statusline.is_dark(self.bg))
        before = self.rows if self.rows and self.rows[0] == (cols, height) else [None] * (height + 1)
        out += [term.move(n, 1) + row.encode() + term.CLEAR_LINE
                for n, row in enumerate(rows, 1) if row != before[n]]
        self.rows = [(cols, height), *rows]
        out += [self.bottom(), term.SYNC_END]
        self.write(b"".join(out))
        self.active_at = self.clock()

    def slack(self, lay):
        """How far beside a link a click may land, in page points: half a cell."""
        return 0.5 * max(lay.cell_size_on_page(*self.doc.size(self.page)))

    def web_links(self, lay):
        """The cells where a click finds a link that leaves the document, as runs (row, col, length, uri)."""
        size, slack, best = self.doc.size(self.page), self.slack(lay), {}
        for link in self.doc.links(self.page):
            for cell in lay.cells_near(link.rect, *size):
                d = link.distance(*lay.cell_to_page(*cell, *size))
                if d <= slack and (cell not in best or d < best[cell][0]):
                    best[cell] = d, link.uri
        runs = []
        for (col, row), (_, uri) in sorted(best.items(), key=lambda item: item[0][::-1]):
            if not uri:
                continue
            if runs and runs[-1][0] == row and runs[-1][1] + runs[-1][2] == col and runs[-1][3] == uri:
                runs[-1][2] += 1
            else:
                runs.append([row, col, 1, uri])
        return runs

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
        self.write(self.bottom())

    # --- actions ----------------------------------------------------------
    def goto(self, n, top=0.0):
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

        No hand moves in a straight line, so a swipe keeps the direction it started in.
        At the edge of the page, it takes a quarter of the pane to turn it: a swipe on a trackpad
        is many events, and would skip pages otherwise."""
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
        if (self.oy < lay.max_oy - 1e-6) if way > 0 else (self.oy > 1e-6):
            self.pull = 0
            self.oy += way * WHEEL_ROWS * lay.cell_h / lay.full_h
            self.layout()                             # clamp the pan
            return
        self.pull = way * WHEEL_ROWS + (self.pull if self.pull * way > 0 else 0)
        if abs(self.pull) >= lay.rows / 4:
            self.pull = 0
            self.goto(self.page + way, top=0.0 if way > 0 else 1.0)
            self.layout()

    def click(self, mouse):
        """A click follows a link; a double-click beside links opens the source."""
        before, self.clicked = self.clicked, None
        at = self.lay and self.lay.to_page(mouse.x, mouse.y, *self.doc.size(self.page))
        if not at:
            return
        link = self.doc.link_at(self.page, *at, slack=self.slack(self.lay))
        if link:
            self.follow(link)
        elif before and self.clock() - before[0] < DOUBLE_SECONDS and max(abs(mouse.x - before[1]),
                                                                          abs(mouse.y - before[2])) <= 1:
            self.open_source(*at)
        else:
            self.clicked = self.clock(), mouse.x, mouse.y

    def open_source(self, x, y):
        """Open the line of LaTeX that made this spot in the editor (SyncTeX backward search)."""
        at = self.doc.view_to_typeset(self.page, x, y)
        try:
            if not at:
                raise ValueError("SyncTeX cannot find the source on a rotated page")
            file, line = synctex.backward(self.doc.path, self.page, *at)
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
        self.in_contents = True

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
            elif mouse.button == 0 and not mouse.press and self.hints is None:
                self.click(mouse)                          # act on release of the left button
            return True
        self.pull = 0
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
            self.zoom = layout.clamp_zoom(self.zoom * ZOOM_STEP)
        elif k in ("-", "o"):
            self.zoom = layout.clamp_zoom(self.zoom / ZOOM_STEP)
        elif k == "0":
            self.zoom, self.ox, self.oy = 1.0, 0.0, 0.0
        elif k == "w":
            self.fit_width, self.oy = not self.fit_width, 0.0
        elif k == "d":
            self.dark = not self.dark
        elif k in ("j", "\x1b[B"):
            if self.oy >= lay.max_oy - 1e-6 and self.page < self.doc.pages:
                self.goto(self.page + 1)
            else:
                self.oy += step
        elif k in ("k", "\x1b[A"):
            if self.oy <= 1e-6 and self.page > 1:
                self.goto(self.page - 1, top=1.0)
            else:
                self.oy -= step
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
        return (self.page, self.zoom, self.ox, self.oy, self.fit_width, self.dark, self.doc.mtime,
                self.query, self.hit, self.mark, self.hints is not None,
                self.in_contents and self.contents.state())

    def handle(self, keys, events=()):
        """Process one batch of input. Returns 'quit', 'draw', 'status', or None."""
        changed = self.apply(events)
        before = self.state()
        for k in keys:
            if not self.key(k):
                return "quit"
        turned = self.force_draw or before != self.state()
        if turned and keys:
            self.quick, self.turned_at = self.moving(), self.clock()
        if changed or turned or (self.late and not self.busy()):
            self.force_draw = False
            return "draw"
        return "status" if keys else None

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
        if (self.drafted or self.late) and not self.moving():
            return None if self.busy() else "draw"
        return "more" if self.preload() else None

    def pause(self, action):
        """Seconds to wait for input before the next idle(), given what the last one returned."""
        if action:
            return 0.0
        if self.moving():
            return max(0.01, self.turned_at + FLIP_SECONDS - self.clock())
        return 1.0

    def read(self, timeout):
        """None on timeout, else (keys, events)."""
        if self.inp.pending:
            timeout = min(timeout, 0.05)              # a held Escape: do not keep the user waiting
        ready = select.select([0, self.mailbox] if self.mailbox else [0], [], [], timeout)[0]
        if not ready:
            return (self.inp.flush(), []) if self.inp.pending else None
        keys, events = self.inp.feed(os.read(0, 4096).decode(errors="ignore")) if 0 in ready else ([], [])
        place = self.mailbox.receive() if self.mailbox in ready else None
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
                    wait = 0.0 if self.answers else 0.15     # with receipts, idle work never gets in the way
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
