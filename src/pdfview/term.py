"""The terminal protocol: the bytes pdfview writes and how it reads replies. No I/O here.

Images use the kitty graphics protocol, as PNG: either sent and shown in one
step (a=T), or uploaded (a=t) and shown later (a=p) with nothing left to send.
Placing an image again moves it, or shows another part of it.
Never clear the screen (CLEAR) between an upload and its `place`: that drops
every image, and the page stays blank (seen in Herdr, 2026-12-15).

A `receipt` is a question only the terminal at the far end answers (the Herdr
app, not the core next to us), after everything written before it has arrived.
"""
import base64
import re
import string
from dataclasses import dataclass
from urllib.parse import quote

ENTER = b"\x1b[?1049h\x1b[?25l\x1b[?2031h"        # alternate screen, hide cursor, theme-change reports
LEAVE = b"\x1b[?2031l\x1b[m\x1b[?25h\x1b[?1049l"
MOUSE_ON, MOUSE_OFF = b"\x1b[?1002h\x1b[?1006h", b"\x1b[?1016l\x1b[?1006l\x1b[?1002l"    # clicks and drags
PIXELS_ON = b"\x1b[?1016h"        # mouse positions in pixels instead of cells
FOCUS_ON, FOCUS_OFF = b"\x1b[?1004h", b"\x1b[?1004l"
SHOW_CURSOR, HIDE_CURSOR = b"\x1b[?25h", b"\x1b[?25l"
SYNC_BEGIN, SYNC_END = b"\x1b[?2026h", b"\x1b[?2026l"
QUERY_CELL = b"\x1b[16t"
QUERY_PIXELS = b"\x1b[?1016$p"    # can it do PIXELS_ON?
QUERY_COLORS = b"\x1b]10;?\x1b\\\x1b]11;?\x1b\\"
DELETE_IMAGES = b"\x1b_Ga=d,d=A,q=2\x1b\\"
CLEAR = b"\x1b[m\x1b[2J"
CLEAR_LINE = b"\x1b[m\x1b[K"      # from the cursor on; unlike CLEAR, this leaves images alone
CHUNK = 4096
RECEIPT = 1_000_000        # image ids from here on number receipts, not images

_REPLY = re.compile(r"\x1b\[6;(\d+);(\d+)t"                                             # cell size
                    r"|\x1b\]1([01]);rgb:([0-9a-fA-F]+)/([0-9a-fA-F]+)/([0-9a-fA-F]+)(?:\x1b\\|\x07)"   # fg, bg
                    r"|\x1b\[\?997;([12])n"                                              # theme changed
                    r"|\x1b\[([IO])"                                                     # focus in, out
                    r"|\x1b\[\?1016;(\d)\$y"                                            # mouse positions in pixels
                    r"|\x1b_G[^;\x1b]*?i=(\d+)[^;\x1b]*;([^\x1b]*)\x1b\\")                 # about an image
_KEY = re.compile(r"\x1b\[<\d+;-?\d+;-?\d+[Mm]|\x1b\[[0-9;]*[A-Za-z~]|.", re.DOTALL)
_MOUSE = re.compile(r"\x1b\[<(\d+);(-?\d+);(-?\d+)([Mm])")     # below 0: dragged out of the pane
# An escape sequence cut off by the end of a read: hold it until the rest arrives.
_PARTIAL = re.compile(r"\x1b(?:\[[<?0-9;-]*\$?|\][^\x07\x1b]*\x1b?|_[^\x1b]*\x1b?)?$")


TITLE_PUSH, TITLE_POP = b"\x1b[22;2t", b"\x1b[23;2t"     # save and restore the title, where supported


def title(text):
    """Set the terminal title (what Herdr shows above the pane)."""
    clean = "".join(ch if ch.isprintable() else " " for ch in text)
    return b"\x1b]2;" + clean.encode() + b"\x1b\\"


def move(row, col):
    return b"\x1b[%d;%dH" % (row, col)


def foreground(color):
    return "\x1b[38;2;{};{};{}m".format(*color)


def background(color):
    return "\x1b[48;2;{};{};{}m".format(*color)


def fill(cols, color=None):
    """Cells from the cursor on in a color, or back in the pane's own: under a picture that has yet to come."""
    return b"\x1b[m" + (background(color).encode() if color else b"") + b"\x1b[%dX\x1b[m" % cols


def _transmit(control, png):
    data = base64.b64encode(png)
    chunks = [data[i:i + CHUNK] for i in range(0, len(data), CHUNK)] or [b""]
    out = []
    for i, chunk in enumerate(chunks):
        head = control + b"," if i == 0 else b""
        out.append(b"\x1b_G" + head + b"m=%d;" % (i < len(chunks) - 1) + chunk + b"\x1b\\")
    return b"".join(out)


def _part(part, layer):
    return (b"x=%d,y=%d,w=%d,h=%d," % part if part else b"") + (b"z=%d," % layer if layer else b"")


def image(png, cols, rows, part=None, layer=0):
    """A PNG shown at the cursor, scaled into cols x rows cells, cursor left in place.

    part: the (x, y, width, height) of it to show, in its own pixels. layer: a higher one goes over a lower one."""
    return _transmit(b"a=T,f=100," + _part(part, layer) + b"c=%d,r=%d,C=1,q=2" % (cols, rows), png)


def upload(png, image_id):
    """Send a PNG without showing it. `place` shows it later, with nothing left to transfer."""
    return _transmit(b"a=t,f=100,i=%d,q=2" % image_id, png)


def place(image_id, cols, rows, part=None, layer=0, report=False):
    """Show an uploaded image at the cursor, scaled into cols x rows cells, instead of where it was before.

    part and layer: as for image.

    With report the terminal says so when it does not have the image: a ("lost", image_id) event."""
    return b"\x1b_Ga=p,i=%d,p=1,%bc=%d,r=%d,C=1,q=%d\x1b\\" % (image_id, _part(part, layer), cols, rows,
                                                              1 if report else 2)


def receipt(n):
    """Ask the terminal to confirm that all of this has arrived: a ("receipt", n) event."""
    return b"\x1b_Gi=%d,s=1,v=1,a=q,t=d,f=24;AAAA\x1b\\" % (RECEIPT + n)


def unplace(image_id):
    """Take an image off the screen but keep it in the terminal."""
    return b"\x1b_Ga=d,d=i,i=%d,q=2\x1b\\" % image_id


def free(image_id):
    """Take an image off the screen and out of the terminal's memory."""
    return b"\x1b_Ga=d,d=I,i=%d,q=2\x1b\\" % image_id


def clipboard(text):
    """OSC 52: put text on the clipboard of the machine the terminal runs on."""
    return b"\x1b]52;c;" + base64.b64encode(text.encode()) + b"\x07"


def hyperlink(url, text):
    """OSC 8: text the terminal can open as a link."""
    url = quote(url, safe=string.punctuation)         # a control character would end the sequence early
    return f"\x1b]8;;{url}\x1b\\{text}\x1b]8;;\x1b\\"


@dataclass(frozen=True)
class Mouse:
    button: int            # 0 left, 1 middle, 2 right; 32 a drag with left; wheel: 64 up, 65 down, 66 left, 67 right
    col: int               # 1-based cell
    row: int
    press: bool            # False on release
    x: float               # the same place in cells from the top left corner of the pane, as exact as it is known
    y: float


def parse_mouse(key, cell=None):
    """The mouse event in a key, or None. cell: (height, width) in pixels when PIXELS_ON is in effect."""
    m = _MOUSE.fullmatch(key)
    if not m:
        return None
    button, a, b, press = int(m.group(1)), int(m.group(2)), int(m.group(3)), m.group(4) == "M"
    if cell:
        x, y = a / cell[1], b / cell[0]
        return Mouse(button, int(x) + 1, int(y) + 1, press, x, y)
    return Mouse(button, a, b, press, a - 0.5, b - 0.5)


def _color(parts):
    return tuple(int(p[:2], 16) if len(p) >= 2 else int(p, 16) * 17 for p in parts)


class Input:
    """Turns what the terminal sends into key presses and reply events.

    Events: ("cell", (height, width)), ("fg", rgb), ("bg", rgb), ("theme", None),
    ("focus", True or False), ("pixels", True or False), ("receipt", number), ("lost", image id).
    A sequence split across two reads is held back; flush() releases what is
    held, for when nothing more arrives (a lone Escape key looks like a start).
    """

    def __init__(self):
        self.pending = ""

    def feed(self, data):
        text, self.pending = self.pending + data, ""
        cut = _PARTIAL.search(text)
        if cut and cut.start() < len(text):
            text, self.pending = text[:cut.start()], text[cut.start():]
        events = []
        for m in _REPLY.finditer(text):
            if m.group(1):
                events.append(("cell", (int(m.group(1)), int(m.group(2)))))
            elif m.group(3):
                events.append(("bg" if m.group(3) == "1" else "fg", _color(m.group(4, 5, 6))))
            elif m.group(7):
                events.append(("theme", None))
            elif m.group(8):
                events.append(("focus", m.group(8) == "I"))
            elif m.group(9):
                events.append(("pixels", m.group(9) in "123"))      # 0: never heard of it, 4: always off
            elif int(m.group(10)) >= RECEIPT:
                events.append(("receipt", int(m.group(10)) - RECEIPT))
            elif m.group(11) != "OK":
                events.append(("lost", int(m.group(10))))
        return _KEY.findall(_REPLY.sub("", text)), events

    def flush(self):
        pending, self.pending = self.pending, ""
        if len(pending) > 2 and pending[1] in "]_":
            return []                                 # half a reply, not something a person typed
        return _KEY.findall(pending)
