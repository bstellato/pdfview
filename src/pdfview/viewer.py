"""pdfview: page through a PDF in a terminal that shows kitty-graphics images.

Made for Herdr panes: every page goes out as one compressed PNG (small, also
with the app on another machine), and nothing depends on the terminal answering
a graphics capability query. The bottom line follows the nvim lualine theme
(Herdr graphite / paper palettes, picked from the pane's background).

Usage: pdfview FILE.pdf [PAGE]

  n space right PgDn   next page          p left PgUp   previous page
  <count> g / Enter    go to page         g / G         first / last page
  + i                  zoom in            - o           zoom out
  w                    fit width / page   0             reset zoom
  h j k l / arrows     pan (j/k turn the page at the edge); the wheel scrolls
  click                follow a link      f             label the links, type a label
  Ctrl-o / Tab         back / forward after a jump
  /                    search text        N             next match
  d                    dark page on / off (recolor paper and ink to the pane)
  t                    page text in less (select and copy there)
  r                    reload (also automatic when the file changes)
  :                    command line: :12 page, :150% zoom, :q quit, :help
  q                    quit

A link that leaves the document is copied to the clipboard and shown on the
bottom line, where the terminal can open it.

Environment: PDFVIEW_QUALITY (render scale, default 2).
"""
import base64
import os
import re
import select
import shutil
import signal
import subprocess
import sys
import termios
import tty

from .document import Document, hint_labels

MAX_PNG = 2_500_000   # Herdr drops images somewhere between 3 and 8 MB
MAX_PIXELS = 6_000_000
QUALITY = float(os.environ.get("PDFVIEW_QUALITY", "2"))   # render scale over the reported cell pixels

# The Herdr palettes, as in the dotfiles' nvim/lua/plugins/ui.lua (base16 names).
PALETTES = {
    "dark": dict(base00="17191d", base01="202329", base03="818793", base04="a3a7b0", base05="d2d4d9",
                 base08="dc8c95", base0A="d8be87", base0B="a6bd91", base0D="96b2d7", base0E="b5a2ce"),
    "light": dict(base00="ffffff", base01="f3f4f6", base03="7b7e87", base04="5f6068", base05="25272c",
                  base08="c62a2a", base0A="8f5d00", base0B="1a7f37", base0D="1f62d0", base0E="7a45c8"),
}
MODES = {"NORMAL": "base0D", "COMMAND": "base0A", "SEARCH": "base0E", "LINK": "base0B"}
REPLIES = re.compile(r"\x1b\[6;(\d+);(\d+)t"                       # cell size
                     r"|\x1b\]1([01]);rgb:([0-9a-f]+)/([0-9a-f]+)/([0-9a-f]+)(?:\x1b\\|\x07)"  # fg / bg
                     r"|\x1b\[\?997;([12])n")                      # color scheme changed
KEYS = re.compile(r"\x1b\[<\d+;\d+;\d+[Mm]|\x1b\[[0-9;]*[A-Za-z~]|.", re.S)
MOUSE = re.compile(r"\x1b\[<(\d+);(\d+);(\d+)([Mm])")
QUERY_COLORS = b"\x1b]10;?\x1b\\\x1b]11;?\x1b\\"
MOUSE_ON, MOUSE_OFF = b"\x1b[?1000h\x1b[?1006h", b"\x1b[?1006l\x1b[?1000l"


def rgb(hexstr):
    return tuple(int(hexstr[i:i + 2], 16) for i in (0, 2, 4))


def sgr(fg, bg, bold=False):
    r, g, b = rgb(fg)
    br, bg_, bb = rgb(bg)
    return f"\x1b[0;{'1;' if bold else ''}38;2;{r};{g};{b};48;2;{br};{bg_};{bb}m"


def keys_mode():
    """cbreak, plus Ctrl-o and Ctrl-s/q delivered as keys (macOS binds Ctrl-o to discard)."""
    tty.setcbreak(0)
    attrs = termios.tcgetattr(0)
    attrs[0] &= ~termios.IXON
    attrs[3] &= ~termios.IEXTEN
    termios.tcsetattr(0, termios.TCSADRAIN, attrs)


class Viewer:
    def __init__(self, path, page=1):
        self.doc = Document(path)
        self.page = max(1, min(page, self.doc.pages))
        self.zoom, self.fit_width = 1.0, False
        self.ox = self.oy = 0.0          # pan, in fractions of the zoomed page
        self.cell = (20, 10)             # cell height, width in pixels
        self.bg, self.fg = rgb(PALETTES["dark"]["base00"]), rgb(PALETTES["dark"]["base05"])
        self.dark = False                # recolor the page (toggle with `d`)
        self.count, self.msg, self.url, self.query = "", "", "", ""
        self.input = None                # [":" or "/", text] while typing on the bottom line
        self.hints = None                # typed label prefix while link labels are shown
        self.back, self.forward = [], []  # jump history: (page, oy)
        self.box = None                  # where the page sits on screen, for mouse clicks
        self.cache = {}

    # --- colors -----------------------------------------------------------
    def pane_is_dark(self):
        return sum(self.bg) < 384

    def page_colors(self):
        """(paper, ink) for a dark page: the pane's colors, or graphite in a light pane."""
        if self.pane_is_dark():
            return self.bg, self.fg
        return rgb(PALETTES["dark"]["base00"]), rgb(PALETTES["dark"]["base05"])

    # --- layout and rendering --------------------------------------------
    def layout(self):
        """Displayed box in cells and the page region to render, in display pixels."""
        cols, rows = shutil.get_terminal_size()
        rows -= 1                                    # status line
        ch, cw = self.cell
        pane_w, pane_h = cols * cw, rows * ch
        pw, ph = self.doc.size(self.page)
        aspect = pw / ph
        fit_w = pane_w if self.fit_width else min(pane_w, pane_h * aspect)
        full_w = fit_w * self.zoom                   # whole page, display pixels
        full_h = full_w / aspect
        view_w, view_h = min(pane_w, full_w), min(pane_h, full_h)
        self.max_ox = max(0.0, 1 - view_w / full_w)
        self.max_oy = max(0.0, 1 - view_h / full_h)
        self.ox = max(0.0, min(self.ox, self.max_ox))
        self.oy = max(0.0, min(self.oy, self.max_oy))
        box_c, box_r = max(1, round(view_w / cw)), max(1, round(view_h / ch))
        return cols, rows, box_c, box_r, full_w, full_h, view_w, view_h

    def render(self, full_w, full_h, view_w, view_h):
        q = QUALITY
        colors = self.page_colors() if self.dark else None
        pw, ph = self.doc.size(self.page)
        x0, y0 = self.ox * pw, self.oy * ph
        clip = (x0, y0, x0 + view_w / full_w * pw, y0 + view_h / full_h * ph)
        hints = self.hints is not None
        while True:
            q = min(q, (MAX_PIXELS / (view_w * view_h)) ** 0.5)
            scale = full_w * q / pw
            key = (self.page, round(scale, 4), tuple(round(c, 2) for c in clip), colors, self.query, hints)
            if key in self.cache:
                return self.cache[key]
            try:
                png = self.doc.render(self.page, scale, clip, colors, self.query, hints)
            except Exception:
                return None
            if len(png) <= MAX_PNG or q < 0.4:
                if len(self.cache) > 12:
                    self.cache.pop(next(iter(self.cache)))
                self.cache[key] = png
                return png
            q *= 0.7                                  # too heavy for Herdr: render coarser

    def preload(self):
        """While idle, render the next and previous page so a turn only has to send it.

        The image itself is not sent ahead: Herdr showed blank pages for images
        uploaded first and placed later, so every page goes out in one step."""
        if self.hints is not None:
            return
        page, oy = self.page, self.oy
        try:
            for n in (page + 1, page - 1):
                if 1 <= n <= self.doc.pages:
                    self.page, self.oy = n, 0.0
                    sizes = self.layout()[4:]
                    fresh = len(self.cache)
                    self.render(*sizes)
                    if len(self.cache) != fresh:
                        return                        # one render per idle tick
        finally:
            self.page, self.oy = page, oy
            self.layout()

    # --- drawing ----------------------------------------------------------
    def statusline(self, cols):
        """One row in the shape of the nvim lualine bar: mode | file | ... | view | % | page."""
        p = PALETTES["dark" if self.pane_is_dark() else "light"]
        mode = "NORMAL"
        if self.input:
            mode = {":": "COMMAND", "/": "SEARCH"}[self.input[0]]
        elif self.hints is not None:
            mode = "LINK"
        a, b, c = sgr(p["base00"], p[MODES[mode]], True), sgr(p["base05"], p["base01"]), sgr(p["base04"], p["base00"])
        if self.input:
            mid = f" {self.input[0]}{self.input[1]}█"
        elif self.hints is not None:
            mid = f" type a label: {self.hints}█"
        else:
            mid = " " + (self.count or self.msg or "? help")
        view = f"fit-{'width' if self.fit_width else 'page'} │ {round(self.zoom * 100)}%"
        if self.dark:
            view = "dark │ " + view
        left = [(a, f" {mode} "), (b, f" {os.path.basename(self.doc.path)} "), (c, mid)]
        right = [(c, f"{view} "), (b, f" {round(100 * self.page / self.doc.pages)}% "),
                 (a, f" {self.page}:{self.doc.pages} ")]
        room = cols - sum(len(t) for _, t in left[:1] + right[1:])
        if room < len(left[1][1]) + 8:               # narrow pane: drop the middle parts
            left, right = left[:1], right[1:]
        else:
            used = sum(len(t) for _, t in left + right)
            if used > cols:
                right = right[1:]
                used = sum(len(t) for _, t in left + right)
            if used > cols:
                left[2] = (c, left[2][1][:max(0, len(left[2][1]) - (used - cols))])
        pad = max(0, cols - sum(len(t) for _, t in left + right))
        line = "".join(s + t for s, t in left) + c + " " * pad + "".join(s + t for s, t in right) + "\x1b[m"
        if self.url and self.url in line:            # OSC 8: the terminal can open it
            line = line.replace(self.url, f"\x1b]8;;{self.url}\x1b\\\x1b[4m{self.url}\x1b[24m\x1b]8;;\x1b\\", 1)
        return line

    def draw(self):
        cols, rows, box_c, box_r, *sizes = self.layout()
        full_w, full_h, view_w, view_h = sizes
        png = self.render(*sizes)
        row0, col0 = (rows - box_r) // 2 + 1, (cols - box_c) // 2 + 1
        self.box = (col0, row0, box_c, box_r, view_w / full_w, view_h / full_h)
        o = [b"\x1b[?2026h\x1b_Ga=d,d=A,q=2\x1b\\\x1b[m\x1b[2J"]
        if png:
            o.append(b"\x1b[%d;%dH" % (row0, col0))
            b64 = base64.b64encode(png)
            chunks = [b64[i:i + 4096] for i in range(0, len(b64), 4096)]
            for i, c in enumerate(chunks):
                head = b"a=T,f=100,c=%d,r=%d,C=1,q=2," % (box_c, box_r) if i == 0 else b""
                o.append(b"\x1b_G" + head + b"m=%d;" % (i < len(chunks) - 1) + c + b"\x1b\\")
        else:
            self.msg = "could not render this page"
        o.append(b"\x1b[%d;1H" % (rows + 1) + self.statusline(cols).encode() + b"\x1b[?2026l")
        os.write(1, b"".join(o))

    def draw_status(self):
        cols, rows = shutil.get_terminal_size()
        os.write(1, b"\x1b[%d;1H" % rows + self.statusline(cols).encode())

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
            self.oy = top                            # layout() clamps it; no effect when the page fits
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
            os.write(1, b"\x1b]52;c;" + base64.b64encode(link.uri.encode()) + b"\x07")

    def cell_to_page(self, col, row):
        """Screen cell (1-based) -> point on the page, or None outside the page."""
        if not self.box:
            return None
        col0, row0, box_c, box_r, fx, fy = self.box
        u, v = (col - col0 + 0.5) / box_c, (row - row0 + 0.5) / box_r
        if not (0 <= u <= 1 and 0 <= v <= 1):
            return None
        pw, ph = self.doc.size(self.page)
        return (self.ox + u * fx) * pw, (self.oy + v * fy) * ph

    def click(self, col, row):
        at = self.cell_to_page(col, row)
        if not at:
            return
        pw, ph = self.doc.size(self.page)
        col0, row0, box_c, box_r, fx, fy = self.box
        slack = 0.5 * max(fx * pw / box_c, fy * ph / box_r)   # half a cell, in page points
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
        text = text.strip()
        if text in ("q", "q!", "qa", "wq", "x"):
            return False
        if text.isdigit():
            self.jump(int(text))
        elif re.fullmatch(r"\d+%", text):
            self.zoom = max(0.25, min(8.0, int(text[:-1]) / 100))
        elif text in ("h", "help"):
            self.pager(__doc__)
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
        if self.input:
            return self.typing(k)
        self.msg, self.url = "", ""
        m = MOUSE.fullmatch(k)
        if m:
            button, col, row, press = int(m.group(1)), int(m.group(2)), int(m.group(3)), m.group(4) == "M"
            if button in (64, 65):
                k = "k" if button == 64 else "j"     # wheel
            else:
                if button == 0 and not press and self.hints is None:
                    self.click(col, row)             # act on release of the left button
                return True
        if self.hints is not None:
            return self.hint_key(k)
        step = 0.25 / self.zoom
        if k.isdigit() and (self.count or k != "0"):
            self.count += k
            return True
        count, self.count = self.count, ""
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
            self.zoom = min(8.0, self.zoom * 1.25)
        elif k in ("-", "o"):
            self.zoom = max(0.25, self.zoom / 1.25)
        elif k == "0":
            self.zoom, self.ox, self.oy = 1.0, 0.0, 0.0
        elif k == "w":
            self.fit_width, self.oy = not self.fit_width, 0.0
        elif k == "d":
            self.dark = not self.dark
        elif k in ("j", "\x1b[B"):
            if self.oy >= self.max_oy - 1e-6 and self.page < self.doc.pages:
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
            self.pager(self.doc.text_layout(self.page))
        elif k == "?":
            self.pager(__doc__)
        return True

    def pager(self, text):
        os.write(1, MOUSE_OFF + b"\x1b_Ga=d,d=A,q=2\x1b\\\x1b[m\x1b[2J\x1b[H\x1b[?25h")
        termios.tcsetattr(0, termios.TCSADRAIN, self.cooked)
        subprocess.run(["less", "-c"], input=text.encode())
        keys_mode()
        os.write(1, b"\x1b[?25l" + MOUSE_ON)
        self.force_draw = True

    # --- input ------------------------------------------------------------
    def read_keys(self, timeout):
        """None on timeout, else (keys, changed): terminal replies are absorbed."""
        if not select.select([0], [], [], timeout)[0]:
            return None
        data = os.read(0, 4096).decode(errors="ignore")
        changed = False
        for m in REPLIES.finditer(data):
            if m.group(1):
                cell = (int(m.group(1)) or 20, int(m.group(2)) or 10)
                changed |= cell != self.cell
                self.cell = cell
            elif m.group(3):
                color = tuple(int(x[:2], 16) for x in m.group(4, 5, 6))
                which = "bg" if m.group(3) == "1" else "fg"
                changed |= color != getattr(self, which)
                setattr(self, which, color)
            else:
                os.write(1, QUERY_COLORS)             # scheme changed: ask for the new colors
        return KEYS.findall(REPLIES.sub("", data)), changed

    def state(self):
        return (self.page, self.zoom, self.ox, self.oy, self.fit_width, self.dark, self.doc.mtime,
                self.query, self.hints is not None)

    def run(self):
        self.cooked = termios.tcgetattr(0)
        self.force_draw = False
        resized = [False]
        signal.signal(signal.SIGWINCH, lambda *_: resized.__setitem__(0, True))
        os.write(1, b"\x1b[?1049h\x1b[?25l\x1b[?2031h" + MOUSE_ON)
        keys_mode()
        try:
            os.write(1, b"\x1b[16t" + QUERY_COLORS)    # cell size in pixels, pane colors
            pending, waited = [], 0
            while waited < 3 and (got := self.read_keys(0.15)) is not None:
                pending += got[0]
                waited += 1
            self.draw()
            busy = True
            while True:
                try:
                    got = (pending, False) if pending else self.read_keys(0.15 if busy else 1.0)
                except InterruptedError:
                    got = None
                pending = []
                busy = got is not None
                redraw = False
                if resized[0]:
                    resized[0] = False
                    os.write(1, b"\x1b[16t")
                    redraw = True
                if got is None:
                    self.preload()
                    if self.doc.changed():
                        try:
                            self.reload()
                            redraw = True
                        except Exception:
                            pass                       # file is mid-write: try again next tick
                else:
                    keys, changed = got
                    before = self.state()
                    for k in keys:
                        if not self.key(k):
                            return
                    if changed or self.force_draw or before != self.state():
                        redraw = True
                    elif keys:
                        self.draw_status()             # typing: only the bottom line changes
                    self.force_draw = False
                if redraw:
                    self.draw()
                    busy = True
        finally:
            os.write(1, MOUSE_OFF + b"\x1b_Ga=d,d=A,q=2\x1b\\\x1b[?2031l\x1b[m\x1b[?25h\x1b[?1049l")
            termios.tcsetattr(0, termios.TCSADRAIN, self.cooked)


def main():
    if len(sys.argv) < 2 or sys.argv[1] in ("-h", "--help"):
        sys.exit(__doc__)
    try:
        viewer = Viewer(sys.argv[1], int(sys.argv[2]) if len(sys.argv) > 2 else 1)
    except Exception as e:
        sys.exit(f"pdfview: {e}")
    viewer.run()


if __name__ == "__main__":
    main()
