"""The terminal protocol: the bytes pdfview writes and how it reads replies. No I/O here.

Images use the kitty graphics protocol, as PNG: either sent and shown in one
step (a=T), or uploaded (a=t) and shown later (a=p) with nothing left to send.
Never clear the screen (CLEAR) between an upload and its `place`: that drops
every image, and the page stays blank (seen in Herdr, 2026-12-15).
"""
import base64
import re
from dataclasses import dataclass

ENTER = b"\x1b[?1049h\x1b[?25l\x1b[?2031h"        # alternate screen, hide cursor, theme-change reports
LEAVE = b"\x1b[?2031l\x1b[m\x1b[?25h\x1b[?1049l"
MOUSE_ON, MOUSE_OFF = b"\x1b[?1000h\x1b[?1006h", b"\x1b[?1006l\x1b[?1000l"
FOCUS_ON, FOCUS_OFF = b"\x1b[?1004h", b"\x1b[?1004l"
SHOW_CURSOR, HIDE_CURSOR = b"\x1b[?25h", b"\x1b[?25l"
SYNC_BEGIN, SYNC_END = b"\x1b[?2026h", b"\x1b[?2026l"
QUERY_CELL = b"\x1b[16t"
QUERY_COLORS = b"\x1b]10;?\x1b\\\x1b]11;?\x1b\\"
DELETE_IMAGES = b"\x1b_Ga=d,d=A,q=2\x1b\\"
CLEAR = b"\x1b[m\x1b[2J"
CHUNK = 4096

_REPLY = re.compile(r"\x1b\[6;(\d+);(\d+)t"                                             # cell size
                    r"|\x1b\]1([01]);rgb:([0-9a-fA-F]+)/([0-9a-fA-F]+)/([0-9a-fA-F]+)(?:\x1b\\|\x07)"   # fg, bg
                    r"|\x1b\[\?997;([12])n"                                              # theme changed
                    r"|\x1b\[([IO])")                                                    # focus in, out
_KEY = re.compile(r"\x1b\[<\d+;\d+;\d+[Mm]|\x1b\[[0-9;]*[A-Za-z~]|.", re.DOTALL)
_MOUSE = re.compile(r"\x1b\[<(\d+);(\d+);(\d+)([Mm])")
# An escape sequence cut off by the end of a read: hold it until the rest arrives.
_PARTIAL = re.compile(r"\x1b(?:\[[<?0-9;]*|\][^\x07\x1b]*\x1b?)?$")


TITLE_PUSH, TITLE_POP = b"\x1b[22;2t", b"\x1b[23;2t"     # save and restore the title, where supported


def title(text):
    """Set the terminal title (what Herdr shows above the pane)."""
    clean = "".join(ch if ch.isprintable() else " " for ch in text)
    return b"\x1b]2;" + clean.encode() + b"\x1b\\"


def move(row, col):
    return b"\x1b[%d;%dH" % (row, col)


def _transmit(control, png):
    data = base64.b64encode(png)
    chunks = [data[i:i + CHUNK] for i in range(0, len(data), CHUNK)] or [b""]
    out = []
    for i, chunk in enumerate(chunks):
        head = control + b"," if i == 0 else b""
        out.append(b"\x1b_G" + head + b"m=%d;" % (i < len(chunks) - 1) + chunk + b"\x1b\\")
    return b"".join(out)


def image(png, cols, rows, image_id=None):
    """A PNG shown at the cursor, scaled into cols x rows cells, cursor left in place.

    With an id the terminal keeps the image, so it can be placed again or deleted by id."""
    name = b"i=%d," % image_id if image_id else b""
    return _transmit(b"a=T,f=100," + name + b"c=%d,r=%d,C=1,q=2" % (cols, rows), png)


def upload(png, image_id):
    """Send a PNG without showing it. `place` shows it later, with nothing left to transfer."""
    return _transmit(b"a=t,f=100,i=%d,q=2" % image_id, png)


def place(image_id, cols, rows):
    """Show an uploaded image at the cursor, scaled into cols x rows cells."""
    return b"\x1b_Ga=p,i=%d,c=%d,r=%d,C=1,q=2\x1b\\" % (image_id, cols, rows)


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
    return f"\x1b]8;;{url}\x1b\\{text}\x1b]8;;\x1b\\"


@dataclass(frozen=True)
class Mouse:
    button: int            # 0 left, 1 middle, 2 right, 64 wheel up, 65 wheel down
    col: int               # 1-based cell
    row: int
    press: bool            # False on release


def parse_mouse(key):
    m = _MOUSE.fullmatch(key)
    return Mouse(int(m.group(1)), int(m.group(2)), int(m.group(3)), m.group(4) == "M") if m else None


def _color(parts):
    return tuple(int(p[:2], 16) if len(p) >= 2 else int(p, 16) * 17 for p in parts)


class Input:
    """Turns what the terminal sends into key presses and reply events.

    Events: ("cell", (height, width)), ("fg", rgb), ("bg", rgb), ("theme", None),
    ("focus", True or False).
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
            else:
                events.append(("focus", m.group(8) == "I"))
        return _KEY.findall(_REPLY.sub("", text)), events

    def flush(self):
        keys, self.pending = _KEY.findall(self.pending), ""
        return keys
