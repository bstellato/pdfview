"""Drive the real program through a pty and read what it writes."""
import fcntl
import os
import pty
import re
import select
import struct
import sys
import termios
import time

import pytest

ROWS, COLS = 41, 120       # 40 rows of page at 20 px, 10 px cells: a 600x800 page fills 60x40 cells


class Session:
    def __init__(self, path, *args):
        self.pid, self.fd = pty.fork()
        if self.pid == 0:
            os.execv(sys.executable, [sys.executable, "-m", "pdfview.viewer", path, *args])
        fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", ROWS, COLS, 0, 0))
        self.buf = b""
        self.pump(1.5)

    def pump(self, seconds=0.6):
        end = time.time() + seconds
        while time.time() < end:
            if select.select([self.fd], [], [], 0.05)[0]:
                try:
                    self.buf += os.read(self.fd, 1 << 20)
                except OSError:
                    break

    def send(self, keys, wait=0.6):
        self.mark = len(self.buf)
        os.write(self.fd, keys.encode() if isinstance(keys, str) else keys)
        self.pump(wait)
        return self

    def status(self):
        text = re.sub(rb"\x1b_G[^\x1b]*\x1b\\", b"", self.buf)
        text = re.sub(rb"\x1b\]8;;[^\x1b]*\x1b\\", b"", text)
        lines = re.findall(rb"\x1b\[%d;1H(.*?)\x1b\[m" % ROWS, text, re.S)
        return re.sub(rb"\x1b\[[0-9;]*m", b"", lines[-1]).decode()

    def new_output(self):
        return self.buf[self.mark:]

    def exited(self):
        for _ in range(40):
            if os.waitpid(self.pid, os.WNOHANG)[0] == self.pid:
                return True
            time.sleep(0.05)
        return False

    def close(self):
        try:
            os.kill(self.pid, 9)
            os.waitpid(self.pid, 0)
        except (ProcessLookupError, ChildProcessError):
            pass


@pytest.fixture
def view(sample):
    s = Session(sample)
    yield s
    s.close()


def click(col, row):
    return f"\x1b[<0;{col};{row}M\x1b[<0;{col};{row}m"


def test_starts_and_draws_one_step_png(view):
    assert " NORMAL " in view.status() and " 1:5 " in view.status()
    assert b"\x1b_Ga=T,f=100,c=60,r=40,C=1,q=2,m=" in view.buf
    assert b"a=t," not in view.buf and b"a=p," not in view.buf   # Herdr loses upload-then-place


def test_page_turns(view):
    assert " 2:5 " in view.send("n").status()
    assert b"\x1b_Ga=T,f=100" in view.new_output()
    assert " 1:5 " in view.send("p").status()
    assert " 5:5 " in view.send("G").status()
    assert " 3:5 " in view.send("3g").status()


def test_click_internal_link_and_back(view):
    # Page is 60x40 cells from column 31: the link at x 72..172, y 288..304 is near col 43, row 15.
    view.send(click(43, 15))
    assert " 4:5 " in view.status() and "Ctrl-o" in view.status()
    assert " 1:5 " in view.send("\x0f").status()
    assert " 4:5 " in view.send("\t").status()


def test_click_outside_links_does_nothing(view):
    assert " 1:5 " in view.send(click(80, 30)).status()
    assert " 1:5 " in view.send(click(5, 5)).status()


def test_click_external_link_copies_and_shows_url(view):
    view.send(click(43, 25))
    assert "https://example.org/x" in view.status()
    out = view.new_output()
    assert b"\x1b]52;c;aHR0cHM6Ly9leGFtcGxlLm9yZy94\x07" in out      # clipboard
    assert b"\x1b]8;;https://example.org/x\x1b\\" in out               # hyperlink on the bottom line
    assert " 1:5 " in view.status()


def test_hints(view):
    view.send("f")
    assert " LINK " in view.status()
    assert " 4:5 " in view.send("a").status()
    assert " NORMAL " in view.status()
    view.send("\x0f").send("f").send("\x1b")
    assert " NORMAL " in view.status() and " 1:5 " in view.status()
    assert "no links" in view.send("n").send("f").status()


def test_wheel_scrolls_pages(view):
    assert " 2:5 " in view.send("\x1b[<65;40;20M").status()
    assert " 1:5 " in view.send("\x1b[<64;40;20M").status()


def test_command_line_and_search(view):
    assert " COMMAND " in view.send(":zz", 0.3).status()
    assert "E492" in view.send("\r").status()
    assert "150%" in view.send(":150%\r").status()
    assert " SEARCH " in view.send("/needle", 0.3).status()
    assert " 4:5 " in view.send("\r").status()
    assert "not found" in view.send("/absent\r").status()
    assert " NORMAL " in view.send(":12\x1b", 0.3).status()


def test_quit(view):
    view.send(":q\r")
    assert view.exited()
    assert b"\x1b[?1049l" in view.new_output() and b"\x1b[?1000l" in view.new_output()


def test_missing_file_exits_cleanly(tmp_path):
    s = Session(str(tmp_path / "nope.pdf"))
    try:
        assert s.exited() and b"pdfview:" in s.buf and b"Traceback" not in s.buf
    finally:
        s.close()
