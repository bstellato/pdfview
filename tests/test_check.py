import json
import re

import pytest
from conftest import decode

from pdfview import check, term


class FakeTerminal:
    """Answers like a terminal would: replies to queries it knows, and types the scripted answers."""

    def __init__(self, answers="y", replies=True, click=True, pixels=(1200, 800)):
        self.out, self.queue = b"", ""
        self.answers, self.replies, self.click, self.pixels = answers, replies, click, pixels
        self.asked, self.stray = 0, ""

    def write(self, data):
        data = data if isinstance(data, bytes) else data.encode()
        self.out += data
        if self.replies:
            if b"a=q" in data:
                self.queue += "\x1b_Gi=31;OK\x1b\\"
            if term.QUERY_CELL in data:
                self.queue += "\x1b[6;20;10t"
            if b"\x1b]11;?" in data:
                self.queue += "\x1b]11;rgb:1717/1919/1d1d\x1b\\"
        if b"Click anywhere" in data:
            self.queue += self.stray
        if b"[y/n]" in data:
            self.queue += self.answers[min(self.asked, len(self.answers) - 1)]
            self.asked += 1
        if term.MOUSE_ON in data:
            self.queue += "\x1b[<0;5;5M" if self.click else "x"

    def read(self, timeout):
        got, self.queue = self.queue, ""
        return got

    def pixel_size(self):
        return list(self.pixels)


def test_everything_works():
    t = FakeTerminal()
    r = check.run(t, sleep=lambda s: None)
    assert r == {"graphics_query_answered": True, "cell_size": [20, 10], "pixel_size_in_winsize": [1200, 800],
                 "background_reported": True, "one_step_png": True, "upload_then_place": True,
                 "upload_wait_place": True, "upload_clear_place": True, "image_2mb": True, "image_5mb": True,
                 "image_12mb": True, "mouse_click": True, "clipboard": True, "hyperlink": True}
    assert set(check.QUESTIONS) <= set(r)
    assert t.asked == len(check.QUESTIONS)


def test_a_terminal_like_herdr_today():
    """No reply to the graphics query, no pixel size, uploads lost, large images dropped."""
    answers = "y" + "ynn" + "ynn" + "yy"          # A; B C D; 2 5 12 MB; clipboard, hyperlink
    t = FakeTerminal(answers=answers, replies=False, click=False, pixels=(0, 0))
    r = check.run(t, sleep=lambda s: None)
    assert r["graphics_query_answered"] is False and r["cell_size"] is None and r["background_reported"] is False
    assert r["pixel_size_in_winsize"] == [0, 0]
    assert (r["one_step_png"], r["upload_then_place"], r["upload_wait_place"], r["upload_clear_place"]) == \
        (True, True, False, False)
    assert (r["image_2mb"], r["image_5mb"], r["image_12mb"]) == (True, False, False)
    assert r["mouse_click"] is False              # a key press skips the step


def test_a_stray_enter_does_not_skip_the_mouse_step():
    t = FakeTerminal()
    t.stray = "\r"                                # typed after answering the question before
    assert check.run(t, sleep=lambda s: None)["mouse_click"] is True


def test_it_sends_each_image_form():
    t = FakeTerminal()
    check.run(t, sleep=lambda s: None)
    assert t.out.count(b"\x1b_Ga=T,f=100") == 4                       # card A and three noise images
    for image_id in (71, 72, 73):
        assert b"\x1b_Ga=t,f=100,i=%d,q=2," % image_id in t.out and b"\x1b_Ga=p,i=%d," % image_id in t.out
    assert term.clipboard(check.CLIPBOARD_TEXT) in t.out
    assert f"\x1b]8;;{check.LINK}\x1b\\".encode() in t.out
    assert t.out.count(term.MOUSE_ON) == 1 and t.out.count(term.MOUSE_OFF) == 1


def test_noise_images_have_the_advertised_size():
    for megabytes in (2, 5):
        size = len(check.noise(megabytes))
        assert megabytes * 0.95e6 < size < megabytes * 1.1e6


def test_card_is_a_readable_png():
    image = decode(check.card("A"))
    assert image.size == (360, 240) and image.getpixel((2, 2)) == (150, 178, 215)
    assert len(image.getcolors(maxcolors=1 << 16)) > 2                # the letter is drawn


def test_ask_repeats_until_y_or_n_and_can_be_cancelled():
    class T:
        def __init__(self, keys):
            self.keys, self.out = list(keys), ""

        def write(self, data):
            self.out += data if isinstance(data, str) else data.decode()

        def read(self, timeout):
            return self.keys.pop(0) if self.keys else ""

    assert check.ask(T(["x", "", "?N"]), "ok?") is False
    assert check.ask(T(["Y"]), "ok?") is True
    with pytest.raises(KeyboardInterrupt):
        check.ask(T(["q"]), "ok?")


def test_probe_times_out():
    t = FakeTerminal(replies=False)
    assert check.probe(t, term.QUERY_CELL, r"\x1b\[6;(\d+);(\d+)t", timeout=0.05) is None


def test_summary_and_results_path(monkeypatch, tmp_path):
    text = check.summary({"one_step_png": True, "image_5mb": False, "cell_size": [20, 10], "x": None})
    lines = [re.sub(r"\s+", " ", line.strip()) for line in text.splitlines()]
    assert lines == ["one step png yes", "image 5mb no", "cell size [20, 10]", "x no"]
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    assert check.results_path() == tmp_path / "pdfview" / "terminal-check.json"
    monkeypatch.delenv("XDG_STATE_HOME")
    assert str(check.results_path()).endswith(".local/state/pdfview/terminal-check.json")
    json.dumps(check.QUESTIONS)
