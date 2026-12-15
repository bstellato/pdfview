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

Environment: PDFVIEW_QUALITY (render scale, default 2).
"""
import os
import re
import select
import shutil
import signal
import subprocess
import termios
import tty

from . import layout, statusline, term
from .document import hint_labels

MAX_PNG = 2_500_000   # Herdr drops images somewhere between 3 and 8 MB
MAX_PIXELS = 6_000_000
ZOOM_STEP = 1.25
CACHE_SIZE = 12
QUIT_COMMANDS = ("q", "q!", "qa", "wq", "x")
_DARK = statusline.PALETTES["dark"]
GRAPHITE = (statusline.rgb(_DARK["base00"]), statusline.rgb(_DARK["base05"]))


def quality():
    try:
        return max(0.25, float(os.environ.get("PDFVIEW_QUALITY", "2")))
    except ValueError:
        return 2.0


def keys_mode():
    """cbreak, plus Ctrl-o and Ctrl-s/q delivered as keys (macOS binds Ctrl-o to discard)."""
    tty.setcbreak(0)
    attrs = termios.tcgetattr(0)
    attrs[0] &= ~termios.IXON
    attrs[3] &= ~termios.IEXTEN
    termios.tcsetattr(0, termios.TCSADRAIN, attrs)


class Viewer:
    """State and key handling. `write` and `term_size` are injected so tests need no terminal."""

    def __init__(self, doc, page=1, write=None, term_size=None):
        self.doc = doc
        self.write = write or (lambda data: os.write(1, data))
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
        self.quality = quality()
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

    def render(self, lay):
        """PNG for the current view, from the cache when possible; None if the page cannot be drawn."""
        pw, ph = self.doc.size(self.page)
        colors = self.page_colors() if self.dark else None
        clip = lay.clip(pw, ph)
        hints = self.hints is not None
        q = self.quality
        while True:
            scale = lay.scale(pw, q, MAX_PIXELS)
            key = (self.page, round(scale, 4), tuple(round(c, 2) for c in clip), colors, self.query, hints)
            if key in self.cache:
                return self.cache[key]
            try:
                png = self.doc.render(self.page, scale, clip, colors, self.query, hints)
            except Exception:  # noqa: BLE001 - a page PDFium cannot draw must not end the session
                return None
            if len(png) <= MAX_PNG or q < 0.4:
                while len(self.cache) >= CACHE_SIZE:
                    self.cache.pop(next(iter(self.cache)))
                self.cache[key] = png
                return png
            q *= 0.7                                  # too heavy for Herdr: render coarser

    def preload(self):
        """While idle, render the next and previous page so a turn only has to send it.

        The image itself is not sent ahead: Herdr showed blank pages for images
        uploaded first and placed later, so every page goes out in one step.
        Returns True when it rendered something."""
        if self.hints is not None:
            return False
        page, oy = self.page, self.oy
        try:
            for n in (page + 1, page - 1):
                if 1 <= n <= self.doc.pages:
                    self.page, self.oy = n, 0.0
                    before = len(self.cache), next(reversed(self.cache), None)
                    self.render(self.layout())
                    if (len(self.cache), next(reversed(self.cache), None)) != before:
                        return True                   # one render per idle tick
            return False
        finally:
            self.page, self.oy = page, oy
            self.layout()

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

    def draw(self):
        if self.title() != self.shown_title:
            self.shown_title = self.title()
            self.write(term.title(self.shown_title))
        lay = self.lay = self.layout()
        png = self.render(lay)
        out = [term.SYNC_BEGIN, term.DELETE_IMAGES, term.CLEAR]
        if png:
            out += [term.move(lay.row0, lay.col0), term.image(png, lay.box_cols, lay.box_rows)]
        else:
            self.msg = "could not render this page"
        out += [term.move(lay.rows + 1, 1), statusline.render(self.status(), lay.cols).encode(), term.SYNC_END]
        self.write(b"".join(out))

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
        self.force_draw = True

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
        """Work for a quiet moment. Returns True when the page must be redrawn."""
        if self.doc.changed():
            try:
                self.reload()
                return True
            except ValueError:
                return False                          # the file is mid-write: try again next tick
        self.preload()
        return False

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
        self.write(term.TITLE_PUSH + term.ENTER + term.MOUSE_ON)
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
            busy, got = True, (keys, []) if keys else None
            while True:
                if got is None:
                    try:
                        got = self.read(0.15 if busy else 1.0)
                    except InterruptedError:
                        got = None
                busy = got is not None
                action = "draw" if got is None and self.idle() else None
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
                    self.draw()
                    busy = True
                elif action == "status":
                    self.draw_status()
        finally:
            try:
                self.write(term.MOUSE_OFF + term.DELETE_IMAGES + term.LEAVE + term.TITLE_POP)
            except OSError:
                pass                                  # the terminal is gone (hangup)
            # TCSANOW: draining would block forever when nobody reads the terminal anymore.
            termios.tcsetattr(0, termios.TCSANOW, self.cooked)
