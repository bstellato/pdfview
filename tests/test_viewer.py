"""Drive the real program through a pty and read what it writes."""
import fcntl
import os
import pty
import re
import select
import shutil
import signal
import struct
import subprocess
import sys
import termios
import time

import pytest

from pdfview import remote, term
from pdfview.synctex import Place

TIMEOUT = 10             # seconds to wait for the program to react; generous for CI machines
ROWS, COLS = 42, 120       # 40 rows of page at 20 px, 10 px cells: a 600x800 page fills 60x40 cells


class Session:
    def __init__(self, *args, env=None):
        self.fd, slave = pty.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", ROWS, COLS, 0, 0))
        proc = subprocess.Popen([sys.executable, "-m", "pdfview.cli", *args], stdin=slave, stdout=slave,
                                stderr=slave, start_new_session=True,
                                env={**os.environ, "TERM": "xterm-256color", **(env or {})})   # CI has no TERM
        os.close(slave)
        self.pid = proc.pid
        proc.returncode = 0                    # we reap the child ourselves; keep Popen quiet about it
        self.buf = bytearray()             # appended a kilobyte at a time, up to 25 MB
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
        bars = re.findall(rb"\x1b\[%d;1H(.*?)\x1b\[m" % (ROWS - 1), text, re.DOTALL)
        messages = re.findall(rb"\x1b\[%d;1H\x1b\[m([^\x1b]*(?:\x1b\[2?4m[^\x1b]*)*)" % ROWS, text)
        return re.sub(rb"\x1b\[[0-9;]*m", b"", b"".join(bars[-1:] + messages[-1:])).decode(errors="replace")

    def expect(self, *texts, timeout=TIMEOUT):
        """Wait until the bar and the message row show every text; fail with both if they never do."""
        end = time.time() + timeout
        while True:
            self.pump()
            status = self.status()
            if all(t in status for t in texts):
                return self
            assert time.time() < end, f"wanted {texts} in the bar or below it, got: {status!r}"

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
            pid, status = os.waitpid(self.pid, os.WNOHANG)
            if pid == self.pid:
                self.pid, self.code = None, os.waitstatus_to_exitcode(status)
                return True
        return False

    def resize(self, rows, cols):
        fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
        os.kill(self.pid, signal.SIGWINCH)
        return self

    def expect_raw(self, *chunks, timeout=TIMEOUT):
        """Wait until everything written so far contains every chunk (for screens without our status line)."""
        end = time.time() + timeout
        while True:
            self.pump()
            if all(c in self.buf for c in chunks):
                return self
            assert time.time() < end, f"wanted {chunks} in the output; last bytes: {self.buf[-300:]!r}"

    def close(self):
        if self.pid is None:
            return
        try:
            os.kill(self.pid, signal.SIGTERM)          # lets coverage save its data
            end = time.time() + 3
            while time.time() < end:
                self.pump(0.02)                        # keep reading, or its last writes block
                if os.waitpid(self.pid, os.WNOHANG)[0] == self.pid:
                    return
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


PLACED = rb"\x1b_Ga=p,i=(\d+),p=1,x=0,y=\d+,w=\d+,h=\d+,c=%d,r=(\d+),C=1,q=1\x1b\\"
BANDS = [b"11", b"11", b"11", b"10"]      # ten rows each, and the first three cover a row of the next one too


def test_starts_and_draws_bands(view):
    view.expect_output(b"\x1b_Ga=t,f=100,i=", term.SYNC_END)
    first = view.buf[:view.buf.index(term.SYNC_END)]             # pages sent ahead may follow at any moment
    assert re.findall(PLACED % 60, first) == list(zip([b"1", b"2", b"3", b"4"], BANDS, strict=True))
    assert first.count(b"\x1b_Ga=t,") == 4


def test_page_turns(view):
    view.send("n").expect(" 2:5 ").expect_output(b"\x1b_Ga=p,")
    view.send("p").expect(" 1:5 ")
    view.send("G").expect(" 5:5 ")
    view.send("3g").expect(" 3:5 ")


def test_click_internal_link_and_back(view):
    # Page is 60x40 cells from column 31: the link at x 72..172, y 288..304 is near col 43, row 15.
    view.send(click(43, 15)).expect(" 4:5 ", "Ctrl-o")
    view.send("\x0f").expect(" 1:5 ")
    view.send("\t").expect(" 4:5 ")


def test_click_outside_links_does_nothing(view):
    view.send(click(80, 30)).settle().expect(" 1:5 ", "NORMAL  Part one ")
    view.send(click(5, 5)).settle().expect(" 1:5 ", "NORMAL  Part one ")


def test_click_external_link_copies_and_shows_url(view):
    view.send(click(43, 25)).expect("https://example.org/x", " 1:5 ")
    view.expect_output(b"\x1b]52;c;aHR0cHM6Ly9leGFtcGxlLm9yZy94\x07",      # clipboard
                       b"\x1b]8;;https://example.org/x\x1b\\")              # hyperlink on the last line


def test_hints(view):
    view.send("f").expect(" LINK ")
    view.send("a").expect(" NORMAL ", " 4:5 ")
    view.send("\x0f").expect(" 1:5 ")
    view.send("f").expect(" LINK ")
    view.send("\x1b").expect(" NORMAL ", " 1:5 ")
    view.send("n").expect(" 2:5 ")
    view.send("f").expect("no links")


def test_wheel_scrolls_pages(view):
    view.send("\x1b[<65;40;20M" * 14).expect(" 2:5 ").settle()
    frames = view.buf[view.mark:].split(term.SYNC_BEGIN)[1:]
    assert sum(b"\x1b_Ga=p," in frame for frame in frames) > 5       # how many depends on the machine
    view.send("\x1b[<64;40;20M" * 14).expect(" 1:5 ")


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
    assert b"\x1b[?1049l" in view.buf[view.mark:] and b"\x1b[?1002l" in view.buf[view.mark:]


def test_missing_file_exits_cleanly(tmp_path):
    s = Session(str(tmp_path / "nope.pdf"))
    try:
        assert s.exited()
        assert b"pdfview:" in s.buf and b"Traceback" not in s.buf
    finally:
        s.close()


# --- what only the whole program shows ---------------------------------------------
def test_resize_redraws_at_the_new_size(view):
    view.mark = len(view.buf)
    view.resize(22, 60)                       # 20 rows of page: the 3:4 page becomes 30x20 cells
    view.expect_output(b",c=30,r=10,C=1,q=1\x1b\\")
    view.send("n").expect_output(b"\x1b[21;1H", b"\x1b[22;1H")     # the bar and the messages moved along


def test_reload_when_the_file_changes(tmp_path, sample):
    import shutil

    import pdfgen
    path = tmp_path / "live.pdf"
    shutil.copy(sample, path)
    s = Session(str(path), "3")
    try:
        s.expect(" 3:5 ")
        path.write_bytes(pdfgen.build([dict(text=[(72, 100, 20, "second version")]), {}]))
        os.utime(path, (time.time() + 5, time.time() + 5))
        s.expect("reloaded", " 2:2 ", timeout=15)
    finally:
        s.close()


def test_text_pager_and_back(view):
    start = len(view.buf)
    view.send("t").expect_raw(b"Page 1 heading", b"see page four")
    assert b"\x1b[?1006l" in view.buf[view.mark:]                 # mouse reporting off while less runs
    view.send("q").expect_output(b"\x1b[?1002h", b"\x1b_Ga=p,")        # back: mouse on, page redrawn
    view.send("n").expect(" 2:5 ")                                # and keys work again
    assert b"\x1b[?1049" not in view.buf[start:]                  # never on the shell's screen in between


def test_sigterm_leaves_the_terminal_clean(view):
    view.mark = len(view.buf)
    os.kill(view.pid, signal.SIGTERM)
    assert view.exited() and view.code == 0
    out = view.buf[view.mark:]
    assert b"\x1b[?1049l" in out and b"\x1b[?1002l" in out and b"\x1b[?25h" in out
    assert out.endswith(b"\x1b[23;2t")                         # the title from before is restored


def test_lone_escape_cancels_typing_quickly(view):
    view.send(":12").expect(" COMMAND ")
    start = time.time()
    view.send("\x1b").expect(" NORMAL ")
    assert time.time() - start < 1.0          # not held until the next idle tick


def test_password_prompt(encrypted):
    s = Session(encrypted)
    try:
        s.expect_raw(b"Password for")
        s.send("wrong\n").expect_raw(b"Password for " + encrypted.encode() + b": \r\nPassword for")
        s.send("secret\n").expect(" NORMAL ", " 1:2 ")
    finally:
        s.close()


def test_wrong_password_three_times(encrypted):
    s = Session(encrypted)
    try:
        for _ in range(3):
            s.expect_raw(b"Password for")
            del s.buf[:]
            s.send("nope\n")
        assert s.exited() and s.code == 1
        assert b"wrong password" in s.buf
    finally:
        s.close()


def test_start_page_argument(sample):
    s = Session(sample, "4")
    try:
        s.expect(" 4:5 ")
    finally:
        s.close()


def test_check_terminal_end_to_end(tmp_path):
    import json
    s = Session("--check-terminal", env={"XDG_STATE_HOME": str(tmp_path)})
    try:
        at, skipped = 0, False                 # scan only what is new: the images are 19 MB
        end = time.time() + 120
        while time.time() < end and s.buf.find(b"saved to", at) < 0:
            s.pump(0.05)
            question = s.buf.find(b"[y/n] ", at)
            if question >= 0:
                os.write(s.fd, b"y")
                at = question + 6
            elif not skipped and s.buf.find(b"Press any key to skip", at) >= 0:
                os.write(s.fd, b"x")
                skipped = True
        assert s.exited() and s.code == 0
        record = json.loads((tmp_path / "pdfview" / "terminal-check.json").read_text())
        r = record["results"]
        assert r["one_step_png"] is True and r["hyperlink"] is True and r["mouse_click"] is False
        assert r["graphics_query_answered"] is False and r["pixel_size_in_winsize"] == [0, 0]
        assert "date" in record and "TERM" in record
    finally:
        s.close()


def test_title_names_the_file(view):
    assert b"\x1b[22;2t" in view.buf and b"\x1b]2;pdfview sample.pdf\x1b\\" in view.buf
    view.send("n").expect(" 2:5 ")
    assert b"\x1b]2;" not in view.buf[view.mark:]             # the title does not follow the page


def test_next_page_is_sent_ahead_and_then_only_placed(view):
    view.expect_output(b"\x1b_Ga=t,f=100,i=8,q=2,m=")            # page 2, while page 1 is read
    view.settle()
    view.send("n").expect(" 2:5 ").expect_output(term.SYNC_END)
    turn = view.buf[view.mark:view.buf.index(term.SYNC_END, view.mark)]
    assert re.findall(PLACED % 60, turn) == list(zip([b"5", b"6", b"7", b"8"], BANDS, strict=True))
    assert b"\x1b_Ga=t" not in turn and b"\x1b[2J" not in turn and len(turn) < 1500


def test_a_receipt_that_comes_after_quitting_does_not_reach_the_shell(view):
    def answer(n):
        os.write(view.fd, b"\x1b_Gi=%d;OK\x1b\\" % (term.RECEIPT + n))

    asked = re.compile(rb"\x1b_Gi=(\d+),s=1,v=1,a=q")
    answer(0)                                                   # this terminal answers, so more pages come
    view.settle()
    last = int(asked.findall(view.buf)[-1]) - term.RECEIPT
    view.send("q").expect_output(b"\x1b[?1049l")
    assert not view.exited(0.3)                                  # the pane is restored; it waits for the rest
    answer(last)
    assert view.exited()
    view.pump()
    assert b"^[_G" not in view.buf                               # what a shell would echo


def test_contents_open_jump_and_come_back(view):
    view.send("c").expect("CONTENTS", "Enter go", " 1:5 ").expect_output(b"Chapter 1.2")
    view.send("jj\r").expect("NORMAL", "Chapter 1.2", " 3:5 ").expect_output(b"\x1b_Ga=")
    view.send("\x0f").expect("Part one", " 1:5 ")
    view.send("cq").expect("NORMAL", " 1:5 ")


# --- forward search ---------------------------------------------------------------
def test_an_editor_shows_a_line(view, sample, state):
    place = Place(4, (72, 130, 300, 142), "main.tex:12")
    view.mark = len(view.buf)
    assert remote.post(sample, place) == 1
    view.expect(" 4:5 ", "main.tex:12").expect_output(b"\x1b_Ga=t,f=100")
    view.send("\x0f").expect(" 1:5 ")
    view.send("q")
    assert view.exited() and view.code == 0 and remote.post(sample, place) == 0
    assert os.listdir(remote.folder()) == []


def test_works_without_a_mailbox(sample, tmp_path):
    (tmp_path / "file").touch()
    s = Session(sample, env={"XDG_STATE_HOME": str(tmp_path / "file")})      # no folder can be made there
    s.expect(" 1:5 ").send("n").expect(" 2:5 ")
    s.close()


def test_double_click_runs_the_editor(tmp_path, sample, synctex_command):
    pdf, tex, out = tmp_path / "main.pdf", tmp_path / "main.tex", tmp_path / "out"
    shutil.copy(sample, pdf)
    tex.touch()
    (tmp_path / "main.synctex.gz").touch()
    args = synctex_command(f"Input:{tmp_path}/./main.tex\nLine:12\n")
    s = Session(str(pdf), env={"PDFVIEW_EDITOR": f"sh -c 'echo \"$0\" > {out}' %f:%l"})
    s.expect(" 1:5 ").expect_output(b"\x1b[?1016$p")
    s.send(b"\x1b[6;40;20t\x1b[?1016;2$y").expect_output(b"\x1b[?1016h")       # a terminal that can do pixels
    s.send(click(1400, 800) * 2).expect("main.tex:12")
    end = time.time() + TIMEOUT
    while not (out.exists() and out.read_text()):
        assert time.time() < end, "the editor did not run"
        time.sleep(0.02)
    assert out.read_text() == f"{tex}:12\n" and args.read_text().splitlines()[2] == f"1:400.00:400.00:{pdf}"
    s.close()
