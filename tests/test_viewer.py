"""Drive the real program through a pty and read what it writes."""
import fcntl
import os
import pty
import re
import select
import signal
import struct
import sys
import termios
import time

import pytest

TIMEOUT = 10             # seconds to wait for the program to react; generous for CI machines
ROWS, COLS = 41, 120       # 40 rows of page at 20 px, 10 px cells: a 600x800 page fills 60x40 cells


class Session:
    def __init__(self, path, *args):
        self.pid, self.fd = pty.fork()
        if self.pid == 0:
            os.execv(sys.executable, [sys.executable, "-m", "pdfview.viewer", path, *args])
        fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", ROWS, COLS, 0, 0))
        self.buf = b""
        self.mark = 0

    def pump(self, seconds=0.05):
        end = time.time() + seconds
        while time.time() < end:
            if select.select([self.fd], [], [], 0.02)[0]:
                try:
                    self.buf += os.read(self.fd, 1 << 20)
                except OSError:
                    break

    def send(self, keys):
        self.mark = len(self.buf)
        os.write(self.fd, keys.encode() if isinstance(keys, str) else keys)
        return self

    def status(self):
        text = re.sub(rb"\x1b_G[^\x1b]*\x1b\\", b"", self.buf)
        text = re.sub(rb"\x1b\]8;;[^\x1b]*\x1b\\", b"", text)
        lines = re.findall(rb"\x1b\[%d;1H(.*?)\x1b\[m" % ROWS, text, re.DOTALL)
        return re.sub(rb"\x1b\[[0-9;]*m", b"", lines[-1]).decode() if lines else ""

    def expect(self, *texts, timeout=TIMEOUT):
        """Wait until the bottom line shows every text; fail with the line if it never does."""
        end = time.time() + timeout
        while True:
            self.pump()
            status = self.status()
            if all(t in status for t in texts):
                return self
            assert time.time() < end, f"wanted {texts} on the bottom line, got: {status!r}"

    def expect_output(self, *chunks, timeout=TIMEOUT):
        """Wait until everything written since the last send contains every chunk."""
        end = time.time() + timeout
        while True:
            self.pump()
            out = self.buf[self.mark:]
            if all(c in out for c in chunks):
                return self
            assert time.time() < end, f"wanted {chunks} in the output, got {len(out)} bytes without them"

    def settle(self, seconds=0.8):
        """For checks that nothing happens: give the program time to (not) react."""
        self.pump(seconds)
        return self

    def exited(self, timeout=TIMEOUT):
        end = time.time() + timeout
        while time.time() < end:
            self.pump()
            if os.waitpid(self.pid, os.WNOHANG)[0] == self.pid:
                self.pid = None
                return True
        return False

    def close(self):
        if self.pid is None:
            return
        try:
            os.kill(self.pid, signal.SIGTERM)          # lets coverage save its data
            end = time.time() + 3
            while time.time() < end:
                if os.waitpid(self.pid, os.WNOHANG)[0] == self.pid:
                    return
                time.sleep(0.02)
            os.kill(self.pid, signal.SIGKILL)
            os.waitpid(self.pid, 0)
        except (ProcessLookupError, ChildProcessError):
            pass


@pytest.fixture
def view(sample):
    s = Session(sample)
    s.expect(" NORMAL ", " 1:5 ")
    yield s
    s.close()


def click(col, row):
    return f"\x1b[<0;{col};{row}M\x1b[<0;{col};{row}m"


def test_starts_and_draws_one_step_png(view):
    view.expect_output(b"\x1b_Ga=T,f=100,c=60,r=40,C=1,q=2,m=")
    assert b"a=t," not in view.buf and b"a=p," not in view.buf   # Herdr loses upload-then-place


def test_page_turns(view):
    view.send("n").expect(" 2:5 ").expect_output(b"\x1b_Ga=T,f=100")
    view.send("p").expect(" 1:5 ")
    view.send("G").expect(" 5:5 ")
    view.send("3g").expect(" 3:5 ")


def test_click_internal_link_and_back(view):
    # Page is 60x40 cells from column 31: the link at x 72..172, y 288..304 is near col 43, row 15.
    view.send(click(43, 15)).expect(" 4:5 ", "Ctrl-o")
    view.send("\x0f").expect(" 1:5 ")
    view.send("\t").expect(" 4:5 ")


def test_click_outside_links_does_nothing(view):
    view.send(click(80, 30)).settle().expect(" 1:5 ", "? help")
    view.send(click(5, 5)).settle().expect(" 1:5 ", "? help")


def test_click_external_link_copies_and_shows_url(view):
    view.send(click(43, 25)).expect("https://example.org/x", " 1:5 ")
    view.expect_output(b"\x1b]52;c;aHR0cHM6Ly9leGFtcGxlLm9yZy94\x07",      # clipboard
                       b"\x1b]8;;https://example.org/x\x1b\\")              # hyperlink on the bottom line


def test_hints(view):
    view.send("f").expect(" LINK ")
    view.send("a").expect(" NORMAL ", " 4:5 ")
    view.send("\x0f").expect(" 1:5 ")
    view.send("f").expect(" LINK ")
    view.send("\x1b").expect(" NORMAL ", " 1:5 ")
    view.send("n").expect(" 2:5 ")
    view.send("f").expect("no links")


def test_wheel_scrolls_pages(view):
    view.send("\x1b[<65;40;20M").expect(" 2:5 ")
    view.send("\x1b[<64;40;20M").expect(" 1:5 ")


def test_command_line_and_search(view):
    view.send(":zz").expect(" COMMAND ", ":zz")
    view.send("\r").expect("E492")
    view.send(":150%\r").expect("150%")
    view.send("/needle").expect(" SEARCH ", "/needle")
    view.send("\r").expect(" 4:5 ")
    view.send("/absent\r").expect("not found")
    view.send(":12").expect(" COMMAND ")
    view.send("\x1b").expect(" NORMAL ", " 4:5 ")


def test_quit_restores_the_terminal(view):
    view.send(":q\r")
    assert view.exited()
    assert b"\x1b[?1049l" in view.buf[view.mark:] and b"\x1b[?1000l" in view.buf[view.mark:]


def test_missing_file_exits_cleanly(tmp_path):
    s = Session(str(tmp_path / "nope.pdf"))
    try:
        assert s.exited()
        assert b"pdfview:" in s.buf and b"Traceback" not in s.buf
    finally:
        s.close()
