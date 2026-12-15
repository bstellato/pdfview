"""pdfview --check-terminal: find out what this terminal supports.

CI cannot test a real terminal, least of all Herdr, whose limits shaped this
viewer. This shows a few things and asks whether they arrived, then saves the
answers. Run it after a terminal update to learn which limits have lifted.
"""
import base64
import datetime
import fcntl
import json
import os
import pathlib
import re
import select
import struct
import sys
import termios
import time
import tty

from PIL import Image, ImageDraw, ImageFont

from . import term
from .document import png_encode

CLIPBOARD_TEXT = "pdfview clipboard check"
LINK = "https://example.org/pdfview-check"
QUESTIONS = {       # key -> what the person is asked; order is the order on screen
    "one_step_png": "Is a card with the letter A visible?",
    "upload_then_place": "Is a card with the letter B visible?",
    "upload_wait_place": "Is a card with the letter C visible?",
    "upload_clear_place": "Is a card with the letter D visible?",
    "image_2mb": "Is a card of colored noise visible?",
    "image_5mb": "Is a card of colored noise visible?",
    "image_12mb": "Is a card of colored noise visible?",
    "clipboard": f"Paste somewhere. Did you get '{CLIPBOARD_TEXT}'?",
    "hyperlink": "Can you open the underlined link above (for example with Cmd-click)?",
}


def card(label, color=(150, 178, 215), size=(360, 240)):
    image = Image.new("RGB", size, color)
    draw = ImageDraw.Draw(image)
    draw.rectangle((6, 6, size[0] - 7, size[1] - 7), outline=(23, 25, 29), width=4)
    draw.text((size[0] / 2, size[1] / 2), label, fill=(23, 25, 29), font=ImageFont.load_default(size=140), anchor="mm")
    return png_encode(image)


def noise(megabytes):
    """A PNG of about this many megabytes: random pixels do not compress."""
    side = int((megabytes * 1_000_000 / 3) ** 0.5)
    return png_encode(Image.frombytes("RGB", (side, side), os.urandom(side * side * 3)))


def _chunks(control, png):
    data = base64.b64encode(png)
    parts = [data[i:i + term.CHUNK] for i in range(0, len(data), term.CHUNK)]
    return b"".join(b"\x1b_G" + (control + b"," if i == 0 else b"") + b"m=%d;" % (i < len(parts) - 1) + part
                    + b"\x1b\\" for i, part in enumerate(parts))


def upload(png, image_id):
    return _chunks(b"a=t,f=100,i=%d,q=2" % image_id, png)


def place(image_id):
    return b"\x1b_Ga=p,i=%d,c=36,r=12,C=1,q=2\x1b\\" % image_id


class Terminal:
    """The real terminal: raw writes and timed reads."""

    def write(self, data):
        os.write(1, data if isinstance(data, bytes) else data.encode())

    def read(self, timeout):
        if not select.select([0], [], [], timeout)[0]:
            return ""
        return os.read(0, 4096).decode(errors="ignore")

    def pixel_size(self):
        try:
            rows, cols, xpx, ypx = struct.unpack("HHHH", fcntl.ioctl(0, termios.TIOCGWINSZ, b"\0" * 8))
        except OSError:
            return None
        return [xpx, ypx]


def probe(t, query, pattern, timeout=0.6):
    """Send a query and return the regex match on the reply, or None."""
    t.write(query)
    end, buf = time.time() + timeout, ""
    while time.time() < end:
        buf += t.read(0.05)
        m = re.search(pattern, buf)
        if m:
            return m
    return None


def ask(t, question):
    """y or n from the person; anything else repeats the question."""
    t.write(f"\r\n{question} [y/n] ")
    while True:
        for ch in t.read(1.0):
            if ch in "yYnN":
                t.write(ch + "\r\n")
                return ch in "yY"
            if ch in "\x03\x04q":
                raise KeyboardInterrupt


def fresh(t, title):
    t.write(term.DELETE_IMAGES + term.CLEAR + term.move(1, 1))
    t.write(f"pdfview terminal check: {title}\r\n\r\n")


def run(t, sleep=time.sleep):
    """Run every check on terminal t. Returns the results as a dict."""
    r = {}
    fresh(t, "automatic probes")
    r["graphics_query_answered"] = probe(t, b"\x1b_Gi=31,s=1,v=1,a=q,t=d,f=24;AAAA\x1b\\", r"\x1b_Gi=31;") is not None
    m = probe(t, term.QUERY_CELL, r"\x1b\[6;(\d+);(\d+)t")
    r["cell_size"] = [int(m.group(1)), int(m.group(2))] if m else None
    r["pixel_size_in_winsize"] = t.pixel_size()
    r["background_reported"] = probe(t, b"\x1b]11;?\x1b\\", r"\x1b\]11;rgb:") is not None

    fresh(t, "image, one step")
    t.write(term.image(card("A"), 36, 12) + b"\r\n" * 13)
    r["one_step_png"] = ask(t, QUESTIONS["one_step_png"])

    fresh(t, "image, uploaded and then placed at once")
    t.write(upload(card("B", (166, 189, 145)), 71) + place(71) + b"\r\n" * 13)
    r["upload_then_place"] = ask(t, QUESTIONS["upload_then_place"])

    fresh(t, "image, uploaded, placed one second later")
    t.write(upload(card("C", (216, 190, 135)), 72))
    sleep(1.0)
    t.write(place(72) + b"\r\n" * 13)
    r["upload_wait_place"] = ask(t, QUESTIONS["upload_wait_place"])

    fresh(t, "image, uploaded, screen cleared, then placed")
    t.write(upload(card("D", (181, 162, 206)), 73) + term.CLEAR + term.move(1, 1))
    t.write("pdfview terminal check: image, uploaded, screen cleared, then placed\r\n\r\n")
    t.write(place(73) + b"\r\n" * 13)
    r["upload_clear_place"] = ask(t, QUESTIONS["upload_clear_place"])

    for megabytes in (2, 5, 12):
        fresh(t, f"large image, about {megabytes} MB")
        t.write(term.image(noise(megabytes), 36, 12) + b"\r\n" * 13)
        r[f"image_{megabytes}mb"] = ask(t, QUESTIONS[f"image_{megabytes}mb"])

    fresh(t, "mouse")
    t.write("Click anywhere in this pane. Press any key to skip.\r\n")
    while t.read(0.2):                            # an Enter typed after the last answer must not skip this step
        pass
    t.write(term.MOUSE_ON)
    end, buf, r["mouse_click"] = time.time() + 20, "", False
    while time.time() < end and not r["mouse_click"]:
        got = t.read(0.2)
        buf += got
        r["mouse_click"] = bool(re.search(r"\x1b\[<\d+;\d+;\d+[Mm]", buf))
        if got and not r["mouse_click"] and not buf.startswith("\x1b"):
            break
    t.write(term.MOUSE_OFF)

    fresh(t, "clipboard")
    t.write(term.clipboard(CLIPBOARD_TEXT))
    r["clipboard"] = ask(t, QUESTIONS["clipboard"])

    fresh(t, "hyperlink")
    t.write("  " + term.hyperlink(LINK, f"\x1b[4m{LINK}\x1b[24m") + "\r\n")
    r["hyperlink"] = ask(t, QUESTIONS["hyperlink"])
    t.write(term.DELETE_IMAGES + term.CLEAR + term.move(1, 1))
    return r


def results_path():
    base = os.environ.get("XDG_STATE_HOME") or os.path.join(os.path.expanduser("~"), ".local", "state")
    return pathlib.Path(base) / "pdfview" / "terminal-check.json"


def summary(r):
    lines = []
    for key, value in r.items():
        mark = "yes" if value is True else "no" if value in (False, None) else value
        lines.append(f"  {key.replace('_', ' '):28} {mark}")
    return "\n".join(lines)


def main():
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        sys.exit("pdfview: --check-terminal needs a terminal")
    t, cooked = Terminal(), termios.tcgetattr(0)
    tty.setcbreak(0)
    try:
        results = run(t)
    except KeyboardInterrupt:
        t.write(term.MOUSE_OFF + term.DELETE_IMAGES + term.CLEAR + term.move(1, 1))
        print("cancelled, nothing saved")
        return 1
    finally:
        termios.tcsetattr(0, termios.TCSANOW, cooked)
    record = {"date": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
              "TERM": os.environ.get("TERM"), "TERM_PROGRAM": os.environ.get("TERM_PROGRAM"),
              "herdr_terminal": bool(os.environ.get("HC_TERMINAL_ID")), "results": results}
    path = results_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record, indent=2) + "\n")
    print(summary(results))
    print(f"\nsaved to {path}")
    return 0
