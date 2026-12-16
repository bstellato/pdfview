"""Sending pages ahead, checked against a model of the terminal's image memory."""
import random
import re

import pdfgen
import pytest
from test_keys import Fake

from pdfview import term, viewer
from pdfview.document import Document


class Screen:
    """Keeps images the way kitty and Ghostty do: clearing the screen drops every one, shown or not."""

    def __init__(self):
        self.images, self.shown, self.loading = {}, {}, None
        self.sent = 0                                 # bytes of image data so far
        self.replies = []                             # events the viewer has yet to hear about
        self.lossy = False

    def lose(self):
        """The app reconnected: every image is gone, and the viewer does not know."""
        self.images, self.shown, self.lossy = {}, {}, True

    def write(self, data):
        for m in re.finditer(rb"\x1b_G([^;\x1b]*);?([^\x1b]*)\x1b\\|\x1b\[2J", data):
            if m.group(0) == b"\x1b[2J":
                self.images, self.shown = {}, {}
                continue
            control = dict(kv.split(b"=") for kv in m.group(1).split(b","))
            if b"a" not in control or control[b"a"] in b"tT":
                self.load(control, m.group(2))
            elif control[b"a"] == b"q":
                self.replies.append(("receipt", int(control[b"i"]) - term.RECEIPT))
            elif control[b"a"] == b"p":
                if control[b"i"] in self.images:
                    self.shown[control[b"i"]] = control[b"c"], control[b"r"]
                else:
                    self.replies.append(("lost", int(control[b"i"])))
            elif control[b"d"] == b"A":
                self.images, self.shown = {}, {}
            else:
                self.shown.pop(control[b"i"], None)
                if control[b"d"] == b"I":
                    assert self.images.pop(control[b"i"], None) or self.lossy, "freed an image it does not have"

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
    """The viewer's loop in slow motion, writing to a Screen. answers=False: a terminal without receipts."""

    def __init__(self, doc, answers=True, **kw):
        super().__init__(doc, **kw)
        self.screen, self.answers = Screen(), answers
        self.v.write = self.screen.write
        self.v.answers = answers
        self.v.draw()
        self.hear()

    def hear(self):
        """Deliver the terminal's replies."""
        while self.screen.replies:
            events, self.screen.replies = self.screen.replies, []
            if self.answers and self.v.handle([], events) == "draw":
                self.v.draw()

    def press(self, *keys, after=1.0, hear=True):
        for k in keys:
            self.now += after
            if self.v.handle([k]) == "draw":
                self.v.draw()
            if hear:
                self.hear()

    def rest(self):
        self.now += viewer.FLIP_SECONDS
        for _ in range(40):
            self.now += 0.01
            self.hear()
            action = self.v.idle()
            if action == "draw":
                self.v.draw()
            elif action is None:
                return
        raise AssertionError("idle work never ends")

    def check(self, sharp=True):
        """One image on screen: the current view, at full quality unless told otherwise."""
        import base64
        if self.v.in_contents:
            assert not self.screen.shown and self.v.rows
            return
        assert len(self.screen.shown) == 1
        (image_id, box), = self.screen.shown.items()
        lay = self.v.layout()
        assert box == (b"%d" % lay.box_cols, b"%d" % lay.box_rows)
        if sharp:
            assert base64.b64decode(self.screen.images[image_id]) == self.v.render(lay)
        held = {b"%d" % h.id for h in self.v.held.values()}
        assert held == set(self.screen.images) or (self.screen.lossy and held > set(self.screen.images))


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


def test_random_keys_always_end_on_the_right_sharp_page(sample, monkeypatch):
    monkeypatch.setattr(viewer, "WINDOW", 4000)       # the sample's pages are small
    for seed in range(16):
        rng = random.Random(seed)
        pane = Pane(Document(sample), answers=seed % 4 > 0)
        for _ in range(60):
            what = rng.random()
            if what < 0.7:
                pane.press(rng.choice("nnnnppjjkkiowd0gGch\r") if rng.random() < 0.95 else "r",
                           after=rng.choice([0.05, 0.05, 1]), hear=rng.random() < 0.5)
                if pane.v.in_contents and rng.random() < 0.3:
                    pane.press("q")
                if pane.screen.lossy and not pane.screen.shown and not pane.v.in_contents:
                    # blank until the terminal says why
                    pane.hear() if pane.answers else pane.press("r")
                if pane.v.late:
                    assert pane.v.busy() and len(pane.screen.shown) == 1
                else:
                    pane.check(sharp=not pane.v.drafted)
                if rng.random() < 0.3:
                    pane.v.idle() != "draw" or pane.v.draw()
            elif what < 0.73:
                pane.press("q") if pane.v.in_contents else None
                pane.screen.lose()
                pane.press("n" if pane.v.page < 5 else "p")
                pane.press("r") if not pane.answers else pane.rest()
                pane.check()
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
                pane.check(sharp=not pane.v.drafted)


def test_flipping_draws_rough_pages_then_the_sharp_one(pane):
    pane.press("n")
    before = pane.screen.sent
    pane.press("n", after=0.05)
    assert pane.v.drafted
    rough = pane.screen.sent - before
    pane.check(sharp=False)
    assert pane.v.idle() != "draw"                    # the keys have not rested yet
    pane.now += viewer.FLIP_SECONDS + 0.01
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
    pane.v.turned_at = pane.now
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
    assert pane.screen.sent > before and len(pane.v.held) >= 3


def test_held_images_stay_under_the_limit(sample, monkeypatch):
    pane = Pane(Document(sample))
    size = max(len(p) for p in pane.v.held)
    monkeypatch.setattr(viewer, "AHEAD", 2)
    monkeypatch.setattr(viewer, "HELD_BYTES", int(2.2 * size))
    for key in "nnnpp":
        pane.press(key)
        pane.rest()                                   # would never end if two pages kept evicting each other
        pane.check()
        held = [h.size for h in pane.v.held.values()]
        assert sum(held) <= 2.2 * size or len(held) == 1


def test_contents_take_the_page_away_and_bring_it_back_for_free(pane):
    pane.rest()
    before = pane.screen.sent
    pane.press("c")
    assert pane.screen.shown == {} and pane.screen.images and pane.v.in_contents
    pane.press("q")
    pane.check()
    assert pane.screen.sent == before
    pane.press("c", "j", "j")                         # Chapter 1.2, page 3
    pane.rest()
    sent = pane.screen.sent
    assert sent > before
    pane.press("\r")
    pane.check()
    assert pane.v.page == 3 and pane.screen.sent == sent             # it went ahead while the cursor was on it
    pane.press("\x0f")
    assert pane.v.page == 1


def test_reload_and_pager_start_from_scratch(pane):
    pane.rest()
    for key in "rt":
        pane.press(key)
        pane.check()
        assert len(pane.screen.images) == 1


# --- several pages ahead, and receipts -------------------------------------------
@pytest.fixture
def long(tmp_path):
    """30 pages that differ."""
    path = tmp_path / "long.pdf"
    path.write_bytes(pdfgen.build([dict(text=[(72, 100, 20, f"Page {n} heading"), (72, 140 + 9 * n, 12, "x" * n)])
                                   for n in range(1, 31)]))
    return Document(str(path))


def pages_held(pane):
    """{page: rough} of what the terminal has."""
    return {view[0]: view[-1] for view, png in pane.v.cache.items() if png in pane.v.held}


def test_a_burst_after_a_rest_is_all_in_the_terminal(long):
    pane = Pane(long)
    pane.press("n", "n", "n", "n")                    # page 5
    pane.rest()
    held = pages_held(pane)
    assert not (held[4] or held[5] or held[6]) and all(held[n] for n in range(7, 16)) and 16 not in held
    before = pane.screen.sent
    pane.press(*"nnnnnnnnnn", after=0.03)
    assert pane.v.page == 15 and pane.screen.sent == before
    pane.check(sharp=False)
    pane.rest()
    pane.check()


def test_pages_go_ahead_in_the_direction_of_reading(long):
    pane = Pane(long, page=20)
    pane.rest()
    assert max(pages_held(pane)) == 30
    pane.press("p")
    pane.rest()
    assert min(pages_held(pane)) == 9
    pane.press("2", "g")                              # a jump says nothing about the direction
    pane.rest()
    assert max(pages_held(pane)) >= 12


def test_rough_pages_keep_coming_while_the_keys_are_busy(long):
    pane = Pane(long)
    pane.rest()
    pane.press("n", "n", after=0.05)
    sent = pane.screen.sent
    assert pane.v.idle() == "more" and pane.screen.sent > sent and pages_held(pane)[12]
    assert 0 < pane.v.pause(None) <= viewer.FLIP_SECONDS and pane.v.pause("more") == 0


def test_a_busy_link_gets_the_page_number_now_and_the_page_later(long, monkeypatch):
    monkeypatch.setattr(viewer, "WINDOW", 500)
    pane = Pane(long)
    pane.press("n")
    pane.press("n", after=0.05, hear=False)           # on its way
    sent, shown = pane.screen.sent, dict(pane.screen.shown)
    out = []
    pane.v.write = lambda data: (out.append(data), pane.screen.write(data))
    pane.press("n", "n", "n", after=0.05, hear=False)
    assert pane.v.late and pane.screen.sent == sent and pane.screen.shown == shown
    assert b" 6:30 " in re.sub(rb"\x1b\[[0-9;]*m", b"", out[-1])
    assert pane.v.idle() is None                      # nothing is added to the queue either
    pane.hear()
    pane.check(sharp=False)                           # page 6, and pages 4 and 5 were never sent
    assert not pane.v.late and set(pages_held(pane)) == {1, 2, 3, 6}


def test_a_terminal_that_stops_answering_is_not_waited_for(long, monkeypatch):
    monkeypatch.setattr(viewer, "WINDOW", 500)
    pane = Pane(long)
    pane.press("n")
    pane.press("n", "n", after=0.05, hear=False)
    assert pane.v.late
    pane.screen.replies.clear()                       # they never come
    pane.now += viewer.ANSWER_SECONDS + 0.1
    assert pane.v.idle() == "draw"
    pane.v.draw()
    pane.check()
    assert not pane.v.answers and not pane.v.busy()
    pane.hear()                                       # it is back: this draw was confirmed
    assert pane.v.answers


def test_a_lost_image_is_sent_again(pane):
    pane.rest()
    pane.screen.lose()
    pane.press("n", hear=False)
    assert not pane.screen.shown                      # a blank page, until the terminal says why
    pane.hear()
    pane.check()
    assert not pane.v.lost(12345)                     # an image freed in the meantime
    hidden = next(h.id for p, h in pane.v.held.items() if p == pane.v.shown)
    pane.rest()
    other = next(h.id for p, h in pane.v.held.items() if h.id != hidden)
    assert not pane.v.lost(other) and len(pane.v.held) == 1


def test_receipts_are_taken_in_before_less_reads_the_keyboard(pane):
    pane.press("n", hear=False)
    assert pane.v.flight
    waited = []

    def read(timeout):
        waited.append(timeout)
        pane.now += timeout
        return None if len(waited) < 3 else ([], [("receipt", pane.v.receipts)])

    pane.v.read = read
    pane.press("t", hear=False)
    assert len(waited) == 3 and len(pane.pages) == 1
    pane.v.read = lambda timeout: setattr(pane, "now", pane.now + timeout)
    start = pane.now
    pane.v.settle()                                   # the terminal has gone quiet: only for a moment
    assert pane.now - start <= 1.2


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
    assert words[:2] == ["send", "ahead"] and words[-2:] == ["place", "draft"]
    assert "kB=" in log.read_text() and "write_ms=" in log.read_text()


def test_write_all_finishes_short_writes(monkeypatch):
    got = []
    monkeypatch.setattr(viewer.os, "write", lambda fd, data: got.append(bytes(data[:3])) or len(got[-1]))
    viewer.write_all(b"0123456789")
    assert b"".join(got) == b"0123456789"
