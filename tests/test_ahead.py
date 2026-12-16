"""Sending pages ahead, checked against a model of the terminal's image memory."""
import random
import re

import pytest
from test_keys import Fake

from pdfview import term, viewer
from pdfview.document import Document


class Screen:
    """Keeps images the way kitty and Ghostty do: clearing the screen drops every one, shown or not."""

    def __init__(self):
        self.images, self.shown, self.loading = {}, {}, None
        self.sent = 0                                 # bytes of image data so far

    def write(self, data):
        for m in re.finditer(rb"\x1b_G([^;\x1b]*);?([^\x1b]*)\x1b\\|\x1b\[2J", data):
            if m.group(0) == b"\x1b[2J":
                self.images, self.shown = {}, {}
                continue
            control = dict(kv.split(b"=") for kv in m.group(1).split(b","))
            if b"a" not in control or control[b"a"] in b"tT":
                self.load(control, m.group(2))
            elif control[b"a"] == b"p":
                assert control[b"i"] in self.images, "placed an image the terminal does not have"
                self.shown[control[b"i"]] = control[b"c"], control[b"r"]
            elif control[b"d"] == b"A":
                self.images, self.shown = {}, {}
            else:
                self.shown.pop(control[b"i"], None)
                if control[b"d"] == b"I":
                    assert self.images.pop(control[b"i"], None), "freed an image the terminal does not have"

    def load(self, control, payload):
        if b"a" in control:
            assert self.loading is None
            self.loading = control, []
        self.loading[1].append(payload)
        self.sent += len(payload)
        if control[b"m"] == b"0":
            (first, parts), self.loading = self.loading, None
            self.images[first[b"i"]] = b"".join(parts)
            if first[b"a"] == b"T":
                self.shown[first[b"i"]] = first[b"c"], first[b"r"]


class Pane(Fake):
    """The viewer's loop in slow motion, writing to a Screen."""

    def __init__(self, doc, **kw):
        super().__init__(doc, **kw)
        self.screen = Screen()
        self.v.write = self.screen.write
        self.v.draw()

    def press(self, *keys, after=1.0):
        for k in keys:
            self.now += after
            if self.v.handle([k]) == "draw":
                self.v.draw(draft=self.v.flipping())

    def rest(self):
        for _ in range(20):
            self.now += 0.15
            action = self.v.idle()
            if action == "draw":
                self.v.draw()
            elif action is None:
                return
        raise AssertionError("idle work never ends")

    def check(self, sharp=True):
        """One image on screen: the current view, at full quality unless told otherwise."""
        import base64
        assert len(self.screen.shown) == 1
        (image_id, box), = self.screen.shown.items()
        lay = self.v.layout()
        assert box == (b"%d" % lay.box_cols, b"%d" % lay.box_rows)
        if sharp:
            assert base64.b64decode(self.screen.images[image_id]) == self.v.render(lay)
        assert {b"%d" % h.id for h in self.v.held.values()} == set(self.screen.images)


@pytest.fixture
def pane(sample):
    return Pane(Document(sample))


def test_a_turn_after_a_rest_sends_no_image_data(pane):
    pane.rest()
    before = pane.screen.sent
    pane.press("n")
    pane.check()
    assert pane.v.page == 2 and pane.screen.sent == before
    pane.rest()                                       # page 3 goes out now
    assert pane.screen.sent > before
    before = pane.screen.sent
    pane.press("p", "n", "n")
    pane.check()
    assert pane.v.page == 3 and pane.screen.sent == before


def test_the_old_page_goes_only_after_the_new_one_is_up(pane):
    pane.rest()
    out = []
    pane.v.write = out.append
    pane.press("n")
    out = b"".join(out)
    assert re.findall(rb"\x1b_Ga=(\w)", out) == [b"p", b"d"] and term.CLEAR not in out


def test_random_keys_always_end_on_the_right_sharp_page(sample):
    for seed in range(12):
        rng = random.Random(seed)
        pane = Pane(Document(sample))
        for _ in range(60):
            what = rng.random()
            if what < 0.7:
                pane.press(rng.choice("nnnnppjjkkiowd0gG") if rng.random() < 0.95 else "r", after=rng.choice([0.05, 1]))
                pane.check(sharp=not pane.v.drafted)
            elif what < 0.9:
                pane.rest()
                pane.check()
            elif what < 0.94:
                pane.now += 500
            elif what < 0.97:
                pane.v.handle([], [("focus", True)])
            else:
                pane.size = rng.choice([(120, 41), (97, 40), (60, 20)])
                pane.v.draw()
                pane.check()


def test_flipping_draws_rough_pages_then_the_sharp_one(pane):
    before = pane.screen.sent
    pane.press("n", after=0.05)
    assert pane.v.drafted
    rough = pane.screen.sent - before
    pane.check(sharp=False)
    assert pane.v.idle() == "draw"
    before = pane.screen.sent
    pane.v.draw()
    pane.check()
    assert not pane.v.drafted and 0 < rough < 0.6 * (pane.screen.sent - before)


def test_a_rough_page_seen_again_is_still_sharpened(pane):
    pane.press("n", "p", "n", after=0.05)             # the second visit finds the rough page in the terminal
    pane.rest()
    pane.check()


def test_flipping_uses_the_sharp_page_when_the_terminal_has_it(pane):
    pane.rest()
    before = pane.screen.sent
    pane.v.drawn_at = pane.now
    pane.press("n", after=0.05)
    assert not pane.v.drafted and pane.screen.sent == before
    pane.check()


def test_old_or_unfocused_images_are_not_trusted(pane):
    """The app may have reconnected since: an image it never showed would be missing."""
    pane.rest()
    pane.now += viewer.HELD_SECONDS + 1
    before = pane.screen.sent
    pane.rest()
    assert pane.screen.sent == before                 # nobody is reading: nothing is sent again
    pane.press("n")
    pane.check()
    assert pane.screen.sent > before
    pane.rest()
    before = pane.screen.sent
    pane.v.handle([], [("focus", False)])
    pane.v.handle([], [("focus", True)])
    assert len(pane.v.held) == 1                      # only the page on screen
    pane.rest()
    assert pane.screen.sent > before and len(pane.v.held) == 3


def test_held_images_stay_under_the_limit(sample, monkeypatch):
    pane = Pane(Document(sample))
    size = max(len(p) for p in pane.v.held)
    monkeypatch.setattr(viewer, "HELD_BYTES", int(2.2 * size))
    for key in "nnnpp":
        pane.press(key)
        pane.rest()                                   # would never end if two pages kept evicting each other
        pane.check()
        held = [h.size for h in pane.v.held.values()]
        assert sum(held) <= 2.2 * size or len(held) == 1


def test_reload_and_pager_start_from_scratch(pane):
    pane.rest()
    for key in "rt":
        pane.press(key)
        pane.check()
        assert len(pane.screen.images) == 1


def test_ahead_can_be_turned_off(sample, monkeypatch):
    monkeypatch.setenv("PDFVIEW_AHEAD", "0")
    fake = Fake(Document(sample))
    fake.v.draw()
    while fake.v.idle():
        pass
    fake.keys("n")
    fake.v.draw()
    out = fake.written()
    assert out.count(b"\x1b_Ga=T,f=100,c=") == 2 and b"a=t" not in out and b"a=p" not in out
    assert out.count(term.CLEAR) == 2 and fake.v.held == {}


def test_trace(sample, monkeypatch, tmp_path):
    log = tmp_path / "trace.log"
    monkeypatch.setenv("PDFVIEW_TRACE", str(log))
    pane = Pane(Document(sample))
    pane.rest()
    pane.press("n")
    pane.press("n", after=0.05)
    words = [line.split()[1] for line in log.read_text().splitlines()]
    assert words[0] == "send" and words[1] == "ahead" and words[2] == "place" and words[3] == "draft"
    assert "kB=" in log.read_text() and "write_ms=" in log.read_text()


def test_write_all_finishes_short_writes(monkeypatch):
    got = []
    monkeypatch.setattr(viewer.os, "write", lambda fd, data: got.append(bytes(data[:3])) or len(got[-1]))
    viewer.write_all(b"0123456789")
    assert b"".join(got) == b"0123456789"
