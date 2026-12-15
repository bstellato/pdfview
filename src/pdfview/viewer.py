"""pdfview: page through a PDF in a terminal that shows kitty-graphics images.

Made for Herdr panes: every page goes out as one compressed PNG (small, also
with the app on another machine), and nothing depends on the terminal answering
a graphics capability query. The bottom line follows the nvim lualine theme
(Herdr graphite / paper palettes, picked from the pane's background).

  n space right PgDn   next page          p left PgUp   previous page
  <count> g / Enter    go to page         g / G         first / last page
  + i                  zoom in            - o           zoom out
  w                    fit width / page   0             reset zoom
  h j k l / arrows     pan (j/k turn the page at the edge); the wheel scrolls
  click                follow a link      f             label the links, type a label
  Ctrl-o / Tab         back / forward after a jump
  Ctrl-g               show the file's path and page count (also :f)
  /                    search text        N             next match
  d                    dark page on / off (recolor paper and ink to the pane)
  t                    page text in less (select and copy there)
  r                    reload (also automatic when the file changes)
  :                    command line: :12 page, :150% zoom, :noh, :q quit, :help
  q                    quit

A link that leaves the document is copied to the clipboard and shown on the
bottom line, where the terminal can open it.

Environment:
  PDFVIEW_QUALITY      image pixels per display pixel (default 1, or 2 on a low-density display)
  PDFVIEW_AHEAD=0      do not send the next page ahead of time
  PDFVIEW_TRACE=file   log time and bytes of every image sent
"""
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

from . import layout, statusline, term
from .document import hint_labels

MAX_PNG = 2_500_000   # Herdr drops images somewhere between 3 and 8 MB
MAX_PIXELS = 6_000_000
ZOOM_STEP = 1.25
CACHE_SIZE = 12
HELD_BYTES = MAX_PNG  # images kept in the terminal, together: Herdr lost earlier ones after a large one
HELD_SECONDS = 120    # do not count on older ones: the app may have reconnected, and they are not sent again
FLIP_SECONDS = 0.3    # draws closer together than this are flipping, not reading
DRAFT = 0.5           # quality of a page drawn while flipping, relative to the normal one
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
    size: int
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
        self.bg, self.fg = GRAPHITE
        self.dark = False                # recolor the page (toggle with `d`)
        self.count, self.msg, self.url, self.query = "", "", "", ""
        self.msg = self.file_info()      # shown until the first key, as vim does on opening a file
        self.input = None                # [":" or "/", text] while typing on the bottom line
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
        self.drawn_at = self.active_at = float("-inf")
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

    def view(self, lay, q):
        """What Document.render needs for this view at quality q; also its key in the cache."""
        size = self.doc.size(self.page)
        colors = self.page_colors() if self.dark else None
        return (self.page, lay.scale(*size, q, MAX_PIXELS), lay.clip(*size), colors, self.query,
                self.hints is not None)

    def render(self, lay, draft=False):
        """PNG for the current view, from the cache when possible; None if the page cannot be drawn."""
        q = quality(self.cell)
        if draft:
            sharp = self.cache.get(self.view(lay, q))
            if sharp and self.fresh(sharp):
                return sharp                          # already in the terminal: nothing is cheaper
            q *= DRAFT
        while True:
            view = self.view(lay, q)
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

    def preload(self):
        """While idle, render the next and previous page and send them to the terminal.

        A turn then only has to name the image: no rendering and no transfer.
        Returns True when it did something, so there may be more to do."""
        if self.hints is not None:
            return False
        page, oy, near = self.page, self.oy, [self.shown]
        try:
            for n in (page + 1, page - 1):
                if 1 <= n <= self.doc.pages:
                    self.page, self.oy = n, 0.0
                    before = next(reversed(self.cache), None)
                    png = self.render(self.layout())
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
        self.write(term.upload(png, self.hold(png)))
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
            out = term.place(held.id, *box)
        else:
            if png in self.held:
                out = term.free(self.held.pop(png).id)
            if not self.make_room(len(png), [self.shown]):
                self.forget_hidden()                  # a page to read comes first
            out += term.image(png, *box, self.hold(png))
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
        else:
            mode, text = "NORMAL", self.count or self.msg or "? help"
        return statusline.Status(mode, text, self.page, self.doc.pages,
                                 self.zoom, self.fit_width, self.dark, statusline.is_dark(self.bg), self.url)

    def title(self):
        """Like `nvim README.md`: the program and the file without its folders. The page is on the bottom line."""
        return f"pdfview {os.path.basename(self.doc.path)}"

    def file_info(self):
        """Like vim's Ctrl-g: the file's path and size."""
        path, home = os.path.abspath(self.doc.path), os.path.expanduser("~")
        if path.startswith(home + os.sep):
            path = "~" + path[len(home):]
        return f'"{path}" {self.doc.pages} page{"s" if self.doc.pages != 1 else ""}'

    def flipping(self):
        """True when pages go by quickly: a rough version is enough until the keys rest."""
        return self.clock() - self.drawn_at < FLIP_SECONDS

    def draw(self, draft=False):
        if self.title() != self.shown_title:
            self.shown_title = self.title()
            self.write(term.title(self.shown_title))
        lay = self.lay = self.layout()
        self.trace.lap()
        png = self.render(lay, draft)
        render_ms, known = self.trace.lap(), self.fresh(png)
        screen = (self.term_size(), self.cell)
        out = [term.SYNC_BEGIN]
        if not self.ahead or not png or screen != self.screen:
            out += [term.DELETE_IMAGES, term.CLEAR]   # this drops the held images too
            self.held.clear()
            self.screen, self.shown, known = screen, None, None
        if png:
            out += [term.move(lay.row0, lay.col0), self.show(png, lay)]
        else:
            self.msg = "could not render this page"
        self.drafted = draft and bool(png) and png != self.cache.get(self.view(lay, quality(self.cell)))
        out += [term.move(lay.rows + 1, 1), statusline.render(self.status(), lay.cols).encode(), term.SYNC_END]
        self.write(b"".join(out))
        self.drawn_at = self.active_at = self.clock()
        self.trace.log("draft" if self.drafted else "place" if known else "send", self.page, render_ms=render_ms,
                       kB=sum(len(o) for o in out) / 1000, write_ms=self.trace.lap())

    def draw_status(self):
        cols, lines = self.term_size()
        self.write(term.move(lines, 1) + statusline.render(self.status(), cols).encode())

    # --- actions ----------------------------------------------------------
    def goto(self, n, top=0.0):
        n = max(1, min(n, self.doc.pages))
        if n != self.page:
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

    def click(self, col, row):
        if not self.lay:
            return
        size = self.doc.size(self.page)
        at = self.lay.cell_to_page(col, row, *size)
        if at:
            slack = 0.5 * max(self.lay.cell_size_on_page(*size))     # half a cell
            link = self.doc.link_at(self.page, *at, slack=slack)
            if link:
                self.follow(link)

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

    def find(self, start):
        if not self.query:
            return
        n = self.doc.find(self.query, start)
        if n is None:
            self.msg, self.query = f"/{self.query}  not found", ""
        else:
            self.jump(n)
            self.msg = f"/{self.query}  page {n}  (N next)"

    def reload(self):
        self.doc.load()
        self.cache.clear()
        self.page = max(1, min(self.page, self.doc.pages))
        self.msg = "reloaded"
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
        elif text in ("noh", "nohlsearch"):
            self.query = ""
        elif text:
            self.msg = f"E492: Not a command: {text}"
        return True

    def typing(self, k):
        """Bottom-line input for : and /. Returns False to quit."""
        kind, text = self.input
        if k in ("\r", "\n"):
            self.input = None
            if kind == ":":
                return self.command(text)
            self.query = text or self.query
            self.find(self.page)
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
        mouse = term.parse_mouse(k)
        if mouse:
            if mouse.button in (64, 65):
                k = "k" if mouse.button == 64 else "j"     # wheel
            else:
                if mouse.button == 0 and not mouse.press and self.hints is None:
                    self.click(mouse.col, mouse.row)       # act on release of the left button
                return True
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
        elif k == "\x07":
            self.msg = self.file_info()
        elif k == "\x0f":
            self.history(self.back, self.forward)
        elif k == "\t":
            self.history(self.forward, self.back)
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
        elif k == "N":
            self.find(self.page % self.doc.pages + 1)
        elif k == "t":
            self.pager(self.doc.text(self.page))
        elif k == "?":
            self.pager(__doc__)
        self.layout()                                # clamp the pan
        return True

    def pager(self, text):
        """Show text in less, then come back."""
        self.write(term.MOUSE_OFF + term.DELETE_IMAGES + term.CLEAR + term.move(1, 1) + term.SHOW_CURSOR)
        self.show_text(text)
        self.write(term.HIDE_CURSOR + term.MOUSE_ON)
        self.screen, self.force_draw = None, True

    def show_text(self, text):
        termios.tcsetattr(0, termios.TCSADRAIN, self.cooked)
        try:
            subprocess.run(["less", "-c"], input=text.encode(), check=False)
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
            elif kind == "theme":
                self.write(term.QUERY_COLORS)         # ask for the new colors
        return changed

    def state(self):
        return (self.page, self.zoom, self.ox, self.oy, self.fit_width, self.dark, self.doc.mtime,
                self.query, self.hints is not None)

    def handle(self, keys, events=()):
        """Process one batch of input. Returns 'quit', 'draw', 'status', or None."""
        changed = self.apply(events)
        before = self.state()
        for k in keys:
            if not self.key(k):
                return "quit"
        if changed or self.force_draw or before != self.state():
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
        if self.drafted:
            return "draw"
        return "more" if self.preload() else None

    def read(self, timeout):
        """None on timeout, else (keys, events)."""
        if self.inp.pending:
            timeout = min(timeout, 0.05)              # a held Escape: do not keep the user waiting
        if not select.select([0], [], [], timeout)[0]:
            return (self.inp.flush(), []) if self.inp.pending else None
        return self.inp.feed(os.read(0, 4096).decode(errors="ignore"))

    def run(self):
        self.cooked = termios.tcgetattr(0)
        resized = [False]

        def stop(*_):
            raise SystemExit(0)                       # unwind through `finally`: leave the terminal clean

        signal.signal(signal.SIGWINCH, lambda *_: resized.__setitem__(0, True))
        signal.signal(signal.SIGTERM, stop)
        signal.signal(signal.SIGHUP, stop)
        self.write(term.TITLE_PUSH + term.ENTER + term.MOUSE_ON + (term.FOCUS_ON if self.ahead else b""))
        keys_mode()
        try:
            self.write(term.QUERY_CELL + term.QUERY_COLORS)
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
                keys = bool(got and got[0])
                action = self.idle() if got is None else None
                wait = 0.15 if got is not None else 0.0 if action == "more" else 1.0
                if got is not None:
                    action = self.handle(*got)
                    if action == "quit":
                        return
                got = None
                if resized[0]:
                    resized[0] = False
                    self.write(term.QUERY_CELL)
                    action = "draw"
                if action == "draw":
                    self.draw(draft=keys and self.flipping())
                    wait = 0.15
                elif action == "status":
                    self.draw_status()
        finally:
            try:
                self.write(term.FOCUS_OFF + term.MOUSE_OFF + term.DELETE_IMAGES + term.LEAVE + term.TITLE_POP)
            except OSError:
                pass                                  # the terminal is gone (hangup)
            # TCSANOW: draining would block forever when nobody reads the terminal anymore.
            termios.tcsetattr(0, termios.TCSANOW, self.cooked)
