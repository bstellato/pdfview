"""Sending pages ahead, checked against a model of the terminal's image memory."""
import base64
import dataclasses
import importlib.util
import io
import itertools
import os
import pathlib
import random
import re
import time

import pdfgen
import pytest
from conftest import decode
from PIL import Image, ImageChops, ImageStat
from test_keys import DOWN, LEFT, RIGHT, UP, Fake

from pdfview import layout, term, viewer
from pdfview.document import Document, tint


class Screen:
    """Keeps images the way kitty and Ghostty do: clearing the screen drops every one, shown or not."""

    def __init__(self):
        self.images, self.shown, self.loading = {}, {}, None      # id -> PNG, id -> (row, column, what was asked)
        self.cursor = (1, 1)
        self.cells, self.pen = {}, None               # (row, column) -> its color where not the pane's; the next one
        self.sent = 0                                 # bytes of image data so far
        self.replies = []                             # events the viewer has yet to hear about
        self.lossy = False

    def lose(self):
        """The app reconnected: every image is gone, and the viewer does not know."""
        self.images, self.shown, self.lossy = {}, {}, True

    def write(self, data):
        for m in re.finditer(rb"\x1b_G([^;\x1b]*);?([^\x1b]*)\x1b\\|\x1b\[2J|\x1b\[(\d+);(\d+)H"
                             rb"|\x1b\[48;2;(\d+);(\d+);(\d+)m|\x1b\[m|\x1b\[(\d+)X", data):
            if m.group(0) == b"\x1b[2J":
                self.images, self.shown, self.cells = {}, {}, {}
                continue
            if m.group(3):
                self.cursor = int(m.group(3)), int(m.group(4))
                continue
            if m.group(0) == b"\x1b[m" or m.group(5):
                self.pen = m.group(5) and tuple(int(m.group(k)) for k in (5, 6, 7))
                continue
            if m.group(8):
                row, col = self.cursor
                for cell in ((row, c) for c in range(col, col + int(m.group(8)))):
                    self.cells.pop(cell) if self.pen is None else self.cells.__setitem__(cell, self.pen)
                continue
            control = dict(kv.split(b"=") for kv in m.group(1).split(b","))
            if b"a" not in control or control[b"a"] in b"tT":
                self.load(control, m.group(2))
            elif control[b"a"] == b"q":
                self.replies.append(("receipt", int(control[b"i"]) - term.RECEIPT))
            elif control[b"a"] == b"p":
                if control[b"i"] in self.images:
                    asked = {k.decode(): int(v) for k, v in control.items() if k != b"a"}
                    self.shown[control[b"i"]] = *self.cursor, asked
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
            assert first[b"a"] == b"t"
            self.images[first[b"i"]] = base64.b64decode(b"".join(parts))

    def paint(self, cols, rows, cell, k, background, short=0):
        """What the pane shows, with k pixels for every display pixel; each picture `short` pixels short."""
        out = Image.new("RGB", (cols * cell[1] * k, rows * cell[0] * k), background)
        for (row, col), color in self.cells.items():
            out.paste(color, ((col - 1) * cell[1] * k, (row - 1) * cell[0] * k, col * cell[1] * k, row * cell[0] * k))
        for image_id, (row, col, c) in sorted(self.shown.items(), key=lambda item: item[1][2].get("z", 0)):
            image = Image.open(io.BytesIO(self.images[image_id])).convert("RGBA")
            assert c["x"] + c["w"] <= image.width and c["y"] + c["h"] <= image.height, "a part outside the image"
            part = image.crop((c["x"], c["y"], c["x"] + c["w"], c["y"] + c["h"]))
            size = c["c"] * cell[1] * k, c["r"] * cell[0] * k
            part = (part if part.size == size else part.resize(size)).crop((0, 0, size[0], size[1] - short))
            out.paste(part, ((col - 1) * cell[1] * k, (row - 1) * cell[0] * k), part)
        return out


class Pane(Fake):
    """The viewer's loop in slow motion, writing to a Screen. answers=False: a terminal without receipts."""

    def __init__(self, doc, answers=True, **kw):
        super().__init__(doc, **kw)
        self.screen, self.answers = Screen(), answers
        self.drawn = {}                               # whole pages to compare with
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
        for _ in range(2000):
            self.now += 0.01
            self.hear()
            action = self.v.idle()
            if action == "draw":
                self.v.draw()
            elif action is None and not self.v.lag:
                return
        raise AssertionError("idle work never ends")

    def check(self, sharp=True):
        """The pane shows what it should, or about that when it need not be sharp yet."""
        v = self.v
        if v.in_contents:
            assert not self.screen.shown and v.rows
            return
        k, cell, doc = round(viewer.quality(v.cell)), v.cell, v.doc
        background = v.bg
        rows = v.layout().rows
        shown = self.screen.paint(self.size[0], rows, cell, k, background)
        lays = v.in_view()
        assert {view.page for view in v.shown} == {n for n, _ in lays}
        for n, lay in lays:
            w, h = doc.size(n)
            x0, _, x1, _ = lay.clip(lay.bands()[0], w, h)
            example = next(view for view in v.shown if view.page == n and isinstance(view, viewer.View))
            args = (n, lay.scale(w, h, k), (x0, 0, x1, h), example.colors, example.query, example.hit, example.hints,
                    example.mark)
            if args not in self.drawn:
                self.drawn[args] = decode(doc.render(*args))
            page, selected = self.drawn[args], [r for m, *span in v.spans() if m == n for r in doc.boxes(n, *span)]
            if selected:
                over = Image.open(io.BytesIO(tint(selected, args[1], args[2], (0, 0)))).convert("RGBA")
                page = page.copy()
                page.paste(over, (0, 0), over)
            top, bottom = max(0, lay.top), min(rows * cell[0], lay.top + lay.height)
            left = (lay.col0 - 1) * cell[1] * k
            x, width = (lay.left - lay.across[0]) * k, lay.box_cols * cell[1] * k
            want = page.crop((x, (top - lay.top) * k, x + width, (bottom - lay.top) * k))
            got = shown.crop((left, top * k, left + width, bottom * k))
            difference = ImageChops.difference(want, got)
            if sharp:                                 # PDFium rounds a little differently when it draws a part
                assert max(high for _, high in difference.getextrema()) <= 16, \
                    f"page {n} is not sharp: {difference.getextrema()}"
            part = (bottom - top) / (rows * cell[0])
            assert part * sum(ImageStat.Stat(difference).mean) < 6, f"page {n} looks wrong"
            edge = 0 if sharp else 4                  # a rough picture may end a pixel early or late
            shown.paste(background, (left - edge, max(0, top * k - edge), left + width + edge, bottom * k + edge))
        around = {color for _, color in shown.getcolors(1 << 24)}      # nothing but the pane around the pages
        assert all(max(abs(a - b) for a, b in zip(color, background, strict=True)) <= 12 for color in around), around
        held = {b"%d" % h.id for h in v.held.values()}
        assert held == set(self.screen.images) or (self.screen.lossy and held > set(self.screen.images))

    def scroll(self, *keys, gap=1 / 60, check=True):
        """Wheel events, with the frames of the glide between them, until it rests."""
        tops = []
        for k in [*keys, None]:
            if k and self.v.handle([k]) == "draw":
                self.v.draw()
            end = self.now + (gap if k else 3)
            while self.now < end - 1e-6 and (k or self.v.lag):
                self.now += min(1 / 240, end - self.now)
                if self.v.idle() == "draw":
                    self.v.draw()
                    if check and not self.v.late:
                        self.check(sharp=False)
                    tops.append(self.where())
                self.hear()
        return tops

    def where(self):
        """How far down the document the screen is, in pixels; all pages must have the same size."""
        n, oy, pull, _ = self.v.moved(self.v.lag)
        lay = self.v.page_layout(n)
        return (n - 1) * (lay.max_oy * lay.full_h + self.v.apart()) + oy * lay.full_h + pull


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
    assert re.findall(rb"\x1b_Ga=(\w)", out) == [b"p"] * 4 + [b"d"] * 4 and term.CLEAR not in out      # four bands


def test_random_keys_always_end_on_the_right_sharp_page(sample, monkeypatch):
    monkeypatch.setattr(viewer, "WINDOW", 4000)       # the sample's pages are small
    wheel = DOWN, DOWN, UP, UP, LEFT, RIGHT
    for seed in range(16):
        rng = random.Random(seed)
        pane = Pane(Document(sample), answers=seed % 4 > 0)
        for _ in range(60):
            what = rng.random()
            if what < 0.7:
                key = rng.choice([*"nnnnppjjkkiowd0gGch\r", *wheel * 2]) if rng.random() < 0.95 else "r"
                keys = [key] * (rng.randrange(1, 12) if key in wheel else 1)
                if rng.random() < 0.15:               # drag over the page, now and then with the wheel turning
                    keys = [f"\x1b[<{b};{rng.randrange(25, 100)};{rng.randrange(1, 43)}M" for b in (0, *[32] * 4)]
                    keys.insert(3, rng.choice(wheel)) if rng.random() < 0.3 else None
                    keys += [keys[-1][:-1].replace("<32", "<0") + "m"] * (rng.random() < 0.8)
                pane.press(*keys,
                           after=rng.choice([0.01, 0.05, 1]), hear=rng.random() < 0.5)
                if pane.v.in_contents and rng.random() < 0.3:
                    pane.press("q")
                if pane.v.lag:
                    pane.now += viewer.FRAME
                    pane.v.draw()                     # what was pressed in a glide shows with the next frame
                if pane.screen.lossy and not pane.answers and len(pane.screen.shown) < len(pane.v.shown):
                    pane.press("r")
                for _ in range(3 if pane.screen.lossy and pane.answers else 0):
                    pane.hear()                       # bands are missing until the terminal says so,
                    if pane.v.lag:
                        pane.v.draw()                 # and in a glide until the next frame
                if pane.v.late:
                    assert pane.v.flight or pane.v.lag
                else:
                    pane.check(sharp=not pane.v.drafted)
                if rng.random() < 0.3:
                    pane.v.idle() != "draw" or pane.v.draw()
            elif what < 0.73:
                pane.press("q") if pane.v.in_contents else None
                pane.v.still()
                pane.hear()                           # else the next page may already show, with nothing to place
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
                pane.v.late or pane.check(sharp=not pane.v.drafted)


def test_flipping_draws_rough_pages_then_the_sharp_one(pane):
    pane.press("n")
    before = pane.screen.sent
    pane.press("n", after=0.05)
    assert pane.v.drafted
    rough = pane.screen.sent - before
    pane.check(sharp=False)
    assert pane.v.idle() != "draw"                    # the keys have not rested yet
    pane.now += viewer.FLIP_SECONDS + 0.01
    before = pane.screen.sent
    while pane.v.idle() == "draw":                    # band after band
        pane.v.draw()
        pane.check(sharp=not pane.v.drafted)
        if pane.v.drafted:
            pane.hear()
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
    assert set(pane.v.held) == set(pane.v.shown)      # only the page on screen
    pane.rest()
    assert pane.screen.sent > before and len(pages_held(pane)) >= 3


def test_held_images_stay_under_the_limit(sample, monkeypatch):
    pane = Pane(Document(sample))
    size = sum(h.size for h in pane.v.held.values())
    monkeypatch.setattr(viewer, "AHEAD", 2)
    monkeypatch.setattr(viewer, "HELD_BYTES", int(2.2 * size))
    for key in "nnnpp":
        pane.press(key)
        pane.rest()                                   # would never end if two pages kept evicting each other
        pane.check()
        assert sum(h.size for h in pane.v.held.values()) <= 2.2 * size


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
        assert len(pane.screen.images) == 4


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
    return {view.page: view.rough for view in pane.v.held}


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
    pane.rest()
    hidden = next(h.id for view, h in pane.v.held.items() if view not in pane.v.shown)
    assert not pane.v.lost(hidden) and set(pane.v.held) == set(pane.v.shown)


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
    assert out.count(b"\x1b_Ga=T,f=100,x=0,y=") == 8 and b"a=t" not in out and b"a=p" not in out
    assert out.count(term.CLEAR) == 2 and fake.v.held == {}
    fake.keys(DOWN)
    assert fake.v.lag == 0 and fake.v.pull == 60       # no glide either: every frame would be sent again


def test_trace(sample, monkeypatch, tmp_path):
    log = tmp_path / "trace.log"
    monkeypatch.setenv("PDFVIEW_TRACE", str(log))
    pane = Pane(Document(sample))
    pane.rest()
    pane.press("n")
    pane.press("n", after=0.05)
    words = [line.split()[1] for line in log.read_text().splitlines()]
    frames = [word for word in words if word != "receipt"]
    assert frames[:2] == ["send", "ahead"] and frames[-2:] == ["place", "draft"] and "receipt" in words
    assert "kB=" in log.read_text() and "write_ms=" in log.read_text()


def test_bench_scroll_reads_the_trace(long, monkeypatch, tmp_path, capsys):
    """bench/scroll.py reads what the trace writes: a field renamed on one side breaks the other."""
    spec = importlib.util.spec_from_file_location("scroll", pathlib.Path(__file__).parents[1] / "bench" / "scroll.py")
    scroll = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(scroll)
    log = tmp_path / "trace.log"
    monkeypatch.setenv("PDFVIEW_TRACE", str(log))
    pane = Pane(long)
    monkeypatch.setattr(viewer.time, "time", lambda: pane.now)       # the trace on the pane's clock
    pane.rest()
    pane.scroll(*[DOWN] * 10, gap=0.05, check=False)
    pane.rest()                                       # the frame at rest ends the glide
    scroll.report(scroll.read(log))
    glide = re.search(r"^1 +(\d+) ", capsys.readouterr().out, re.MULTILINE)
    assert glide and int(glide[1]) > 10                               # one glide, with its frames


def test_a_terminal_that_draws_pictures_a_pixel_short_shows_no_line(long):
    pane = Pane(long)
    pane.rest()
    pane.scroll(*[DOWN] * 4)
    v, k = pane.v, round(viewer.quality(pane.v.cell))
    rows, (_, lay), (ch, cw) = v.layout().rows, v.in_view()[0], v.cell
    slices = lay.slices()
    assert len(slices) > 1
    exact, short = (pane.screen.paint(pane.size[0], rows, v.cell, k, v.bg, short) for short in (0, 1))
    end = slices[-1].row - 1 + slices[-1].rows               # the last picture ends with the pane: not a seam
    left, right = (lay.col0 - 1) * cw * k, (lay.col0 - 1 + lay.box_cols) * cw * k
    box = left, (slices[0].row - 1) * ch * k, right, end * ch * k - 1
    assert ImageChops.difference(exact.crop(box), short.crop(box)).getbbox() is None


def test_a_short_wait_ends_on_time_or_at_once_when_a_key_comes():
    start = time.monotonic()
    assert viewer.ready([], 0.03) == [] and time.monotonic() - start >= 0.03
    read, write = os.pipe()
    os.write(write, b"j")
    start = time.monotonic()
    assert viewer.ready([read], 0.5) == [read] and time.monotonic() - start < 0.1
    os.close(read)
    os.close(write)


def test_a_short_wait_ends_on_time_when_the_system_wakes_it_late(monkeypatch):
    now = [0.0]

    def late(fds, _, __, timeout):                    # macOS: up to half the timeout late
        now[0] += 1.5 * timeout
        return [], [], []

    monkeypatch.setattr(viewer.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(viewer.select, "select", late)
    assert viewer.ready([], viewer.FRAME) == []
    assert viewer.FRAME <= now[0] < viewer.FRAME + 0.0005             # one wait would end after 25 ms


def test_write_all_finishes_short_writes(monkeypatch):
    got = []
    monkeypatch.setattr(viewer.os, "write", lambda fd, data: got.append(bytes(data[:3])) or len(got[-1]))
    viewer.write_all(b"0123456789")
    assert b"".join(got) == b"0123456789"


# --- scrolling ------------------------------------------------------------------
def test_a_scroll_glides_to_its_end_and_never_back(pane):
    pane.rest()
    tops = pane.scroll(*[DOWN] * 10)
    assert tops == sorted(tops) and len(tops) > 10 and tops[-1] == pytest.approx(10 * 60)
    steps = [b - a for a, b in zip(tops, tops[1:], strict=False)]
    assert max(steps) < 60                            # no frame moves as far as one wheel event
    tops = pane.scroll(*[UP] * 10)
    assert tops == sorted(tops, reverse=True) and tops[-1] == pytest.approx(0)


def test_a_steady_swipe_glides_at_a_steady_speed_and_stops_soon(long):
    pane = Pane(long)
    pane.rest()
    frames = []
    pane.v.draw = lambda draw=pane.v.draw: draw() or frames.append((pane.now, pane.where()))
    pane.scroll(*[DOWN] * 20, gap=0.1, check=False)
    speeds = [(y1 - y0) / (t1 - t0) for (t0, y0), (t1, y1) in zip(frames, frames[1:], strict=False)
              if t1 > t0]
    middle = speeds[len(speeds) // 4:len(speeds) // 2]
    assert max(middle) < 1.25 * min(middle)           # it pulsed with every event: 2.4 times as fast, then slow
    assert frames[-1][1] == pytest.approx(frames[0][1] + 20 * 60, abs=60)
    end = next(t for t, y in frames if y == frames[-1][1])
    assert end - frames[0][0] < 20 * 0.1 + 0.3         # the old glide crept on for most of a second


def test_frames_keep_a_60_hz_beat_though_each_comes_a_little_late(long):
    pane = Pane(long)
    pane.rest()
    assert pane.v.handle([DOWN]) == "draw"
    pane.v.draw()
    beats = [pane.v.framed]
    for _ in range(8):
        pane.now = pane.v.framed + viewer.FRAME + 0.002                # each frame comes 2 ms late
        assert pane.v.idle() == "draw"
        pane.v.draw()
        beats.append(pane.v.framed)
        assert pane.v.pause(None) == pytest.approx(viewer.FRAME - 0.002)   # and the next is on time
    assert [b - a for a, b in itertools.pairwise(beats)] == pytest.approx([viewer.FRAME] * 8)


@pytest.mark.parametrize("keys", ["", "w", "+", "-", "wd", "www+"])
def test_every_frame_of_a_glide_is_whole(long, keys):
    pane = Pane(long, page=8)
    pane.press(*keys)
    pane.rest()
    at = pane.where()
    pane.scroll(*[DOWN] * 16)                          # each frame is checked
    assert pane.where() == pytest.approx(at + 16 * 60)
    pane.rest()
    pane.check()
    pane.scroll(*[UP] * 32)
    assert pane.where() == pytest.approx(at - 16 * 60)
    pane.rest()
    pane.check()


@pytest.mark.parametrize("keys", ["", "w"])
def test_a_terminal_that_draws_in_the_middle_of_a_frame_shows_no_gap(long, keys):
    """Each step of each frame, as a terminal that draws between two of them would show it."""
    pane = Pane(long, page=3)
    pane.press(*keys)
    pane.rest()
    screen, frames = pane.screen, []

    def covered():
        return {row + k for row, _, asked in screen.shown.values() if not asked.get("z") for k in range(asked["r"])}

    def write(data):
        before = covered()
        frames.append([])
        for m in re.finditer(rb"\x1b_G[^\x1b]*\x1b\\|\x1b\[2J|\x1b\[\d+;\d+H", data):
            screen.write(m.group(0))
            frames[-1].append(covered())
        frames[-1] = [(before & frames[-1][-1]) - step for step in frames[-1]] if frames[-1] else []

    pane.v.write = write
    for way in (DOWN, UP):
        pane.scroll(*[way] * 30, check=False)
    assert sum(map(len, frames)) > 100 and not any(map(any, frames))


def test_pages_of_different_shapes_meet(tmp_path):
    path = tmp_path / "mixed.pdf"
    sizes = [(600, 800), (800, 600), (300, 1200), (600, 800)]
    path.write_bytes(pdfgen.build([dict(text=[(40, 100, 20, f"Page {n}")], size=size)
                                   for n, size in enumerate(sizes, 1)]))
    for keys in ("", "w"):
        pane = Pane(Document(str(path)))
        pane.press(*keys)
        pane.rest()
        for way in (DOWN, UP):
            pages = {pane.v.page}
            for _ in range(16):
                pane.scroll(*[way] * 11, check=False)
                pane.v.late or pane.check(sharp=False)
                pages.add(pane.v.page)
            assert pages == {1, 2, 3, 4}
            pane.rest()
            pane.check()


def test_a_glide_after_a_rest_sends_nothing_at_first(long, monkeypatch):
    pane = Pane(long, page=8)
    pane.press("w")
    pane.rest()
    sent, idle = pane.screen.sent, pane.v.preload
    pane.v.preload = lambda: False
    pane.scroll(*[DOWN] * 8)
    assert pane.screen.sent == sent                   # what comes next was there already
    pane.v.preload = idle
    monkeypatch.setattr(viewer, "FAST", 1.0)          # on a fast link, what comes into view gets sharp
    pane.scroll(*[DOWN] * 60, check=False)
    assert pane.screen.sent > sent                    # while it glides


def test_a_glide_sends_only_what_it_shows_and_the_pane_after(long, monkeypatch):
    monkeypatch.setattr(viewer, "FAST", 1.0)
    pane = Pane(long, page=8)
    pane.rest()
    sent, upload = [], pane.v.upload
    pane.v.upload = lambda view, png, keep: (sent.append((pane.v.page, view.page)), upload(view, png, keep))[1]
    pane.scroll(*[DOWN] * 40, check=False)
    assert sent and all(page - 1 <= sending <= page + 1 for page, sending in sent)
    pane.rest()
    assert max(sending for _, sending in sent) > pane.v.page + 3          # pages to flip to come at rest


@pytest.mark.parametrize("cost", [1.0, 0.1e-6])
def test_a_glide_waits_for_the_link_but_not_for_answers(long, cost):
    pane = Pane(long)                                 # nothing sent ahead yet
    pane.v.cost = cost                                # seconds per byte: a picture takes the whole glide, or little
    pane.v.handle([DOWN] * 8)
    pane.v.draw()
    most = 0
    while pane.v.lag:                                 # the terminal never confirms
        pane.now += 1 / 60
        if pane.v.idle() == "draw":
            pane.v.draw()
        pane.v.idle()
        if pane.v.lag:                                # at rest, the link is for what comes next
            most = max(most, len(pane.v.flight))
            assert sum(size for size, _, _ in pane.v.flight.values()) <= viewer.WINDOW + 100_000
    assert most == 1 if cost == 1.0 else most > 1


def test_a_band_on_its_way_shows_blank_paper_and_not_the_pane(long, monkeypatch):
    monkeypatch.setattr(viewer, "WINDOW", 500)
    pane = Pane(long)
    pane.v.flight, pane.v.answer_at = {99: (10_000, pane.now, True)}, pane.now
    pane.v.handle([DOWN] * 8)
    pane.now += 1 / 60
    pane.v.draw()
    v, k, (ch, cw) = pane.v, round(viewer.quality(pane.v.cell)), pane.v.cell
    assert v.late and v.painted
    shown = pane.screen.paint(pane.size[0], v.layout().rows, v.cell, k, v.bg)
    for _, lay in v.in_view():
        left, right = (lay.col0 - 1) * cw * k, (lay.col0 - 1 + lay.box_cols) * cw * k
        for row in range(2, v.layout().rows + 1):              # the top row stays the pane's, see the next test
            if lay.top <= (row - 1) * ch and row * ch <= lay.top + lay.height:
                strip = shown.crop((left, (row - 1) * ch * k, right, row * ch * k))
                assert strip.getcolors(1) != [(strip.width * strip.height, v.bg)], f"row {row} shows the pane"
    pane.v.receipt(99)                                # the band comes, and its cells go back to the pane's color
    pane.scroll()
    pane.rest()
    assert not v.painted and not pane.screen.cells


def test_blank_paper_stays_off_the_edge_of_the_pane(long):
    pane = Pane(long)
    v, (_, lay) = pane.v, pane.v.in_view()[0]
    whole = dataclasses.replace(lay, col0=1, box_cols=lay.cols, row0=1, shift=0)      # a page as wide as the pane
    pane.screen.write(v.paper_cells([(whole, layout.Slice(0, 1, 5, 0), (255, 255, 255))]))
    assert pane.screen.cells and all(row > 1 and 1 < col < lay.cols for row, col in pane.screen.cells)


def test_a_glide_does_not_wait_for_a_busy_link(long, monkeypatch):
    monkeypatch.setattr(viewer, "WINDOW", 500)
    pane = Pane(long)
    pane.v.flight, pane.v.answer_at = {99: (10_000, pane.now, True)}, pane.now
    pane.v.handle([DOWN] * 8)
    pane.now += 1 / 60
    pane.v.draw()
    assert pane.v.late and pane.v.lag and pane.screen.shown         # page 2 is missing, page 1 moves
    pane.v.receipt(99)
    assert pane.v.handle([], []) in ("draw", None)
    pane.scroll()
    pane.rest()
    pane.check()


def test_links_come_back_after_a_glide_for_both_pages(tmp_path):
    path = tmp_path / "links.pdf"
    path.write_bytes(pdfgen.build([dict(links=[((72, y, 172, y + 16), ("uri", f"https://example.org/{n}"))])
                                   for n, y in ((1, 700), (2, 60))]))
    pane = Pane(Document(str(path)))
    pane.rest()
    assert [run[3] for run in pane.v.linked] == ["https://example.org/1"] * 2
    pane.v.handle([DOWN])
    pane.v.draw()
    assert pane.v.linked == []
    pane.scroll(*[DOWN] * 5)
    pane.rest()
    assert {run[3] for run in pane.v.linked} == {"https://example.org/1", "https://example.org/2"}
    for row, col, _, uri in pane.v.linked:
        pane.press(f"\x1b[<0;{col};{row}M", f"\x1b[<0;{col};{row}m")
        assert pane.v.url == uri


def test_a_link_not_measured_gets_pictures_in_few_colors_while_it_glides(long):
    pane = Pane(long, answers=False)                  # a terminal that never confirms: its link is never timed
    pane.v.scrolling = True
    assert pane.v.cost is None and pane.v.passing() == 1


def test_a_slow_link_gets_rough_pictures_while_it_glides(long):
    pane = Pane(long)
    pane.v.trip, pane.v.cost, pane.v.flight, size = 0.02, 0.0, {}, 100_000          # 20 ms is the way there
    for seconds, level in ((0.03, 0), (0.22, 2), (0.22, 2), (0.02, 1), (0.02, 1), (0.02, 1), (0.02, 0)):
        pane.v.flight = {7: (size, pane.now, True)}
        pane.now += seconds
        pane.v.receipt(7)
        pane.v.scrolling = True
        assert pane.v.passing() == level, (seconds, pane.v.cost)
    pane.v.scrolling = False
    assert pane.v.passing() == 2                      # pages flipped by do not stay
    cost = pane.v.cost
    pane.v.flight = {8: (size, pane.now, False)}      # one behind another says nothing about the link
    pane.now += 5
    pane.v.receipt(8)
    assert pane.v.cost == cost


@pytest.mark.parametrize("zoom,most", [("w+", 0), ("w++++", 0), ("w++++++", 4)])
def test_going_sideways_sends_next_to_nothing(long, zoom, most):
    """Else all pictures change at once, and a terminal may show the edges between them."""
    pane = Pane(long)
    pane.press(*zoom)
    pane.rest()
    for way in (RIGHT, LEFT):
        at, sent = pane.v.ox, []
        for i in range(60):
            before = pane.screen.sent
            pane.press(way, after=0.02)
            if i % 6 == 0:
                pane.check(sharp=not most)
            sent.append(pane.screen.sent > before)
        assert pane.v.ox != at and sum(sent) <= most
        pane.rest()
        pane.check()


@pytest.mark.parametrize("keys", ["w", "w++", "w++++", "w++++++++"])
def test_a_long_document_at_high_zoom(long, keys):
    """The terminal has room for what it gets, and the idle work ends, though there is more to prepare than fits."""
    pane = Pane(long, size=(139, 40))
    pane.press(*keys)
    pane.rest()                                       # fails when it never ends
    if len(keys) < 6:                                 # else the page to compare with is too large for Pillow
        pane.check()
    assert sum(4 * width * height for width, height in (h.shape for h in pane.v.held.values())) < 128 * 2 ** 20
    views = [views[0] for views in itertools.islice(pane.v.wanted(), 3)]
    assert all(map(pane.v.fresh, views))              # the nearest ones are there


def test_selecting_sends_only_a_thin_layer_over_the_page(sample):
    pane = Pane(Document(sample), page=4)
    pane.rest()
    pages, before = [view for view in pane.v.shown], pane.screen.sent
    pane.press("\x1b[<0;38;7M", *[f"\x1b[<32;{col};7M" for col in range(39, 60)], after=0.01)
    pane.check()
    tints = [view for view in pane.v.shown if isinstance(view, viewer.Tint)]
    assert len(tints) == 1 and [view for view in pane.v.shown if view not in tints] == pages       # still sharp
    assert pane.screen.sent - before < 21 * 1000 and len(pane.screen.images) == len(pane.v.held)
    pane.press("\x1b[<0;60;7m", "\x1b")
    pane.check()
    assert pages == list(pane.v.shown)


def test_a_selection_moves_with_the_page_and_runs_over_the_gap_between_two(sample):
    pane = Pane(Document(sample), page=4)
    pane.press("w", "\x1b[<0;15;14M", "\x1b[<32;30;14M")
    pane.check()
    pane.scroll(*[DOWN] * 8, gap=0.03)                # with the button down: more and more is selected
    assert pane.v.selection[1][0] == 4
    pane.scroll(*[DOWN] * 9, gap=0.03)
    pane.check()
    assert [view.page for view in pane.v.shown if isinstance(view, viewer.View)][-1] == 5
    pane.press("\x1b[<32;90;38M", "\x1b[<0;90;38m")
    pane.check()
    assert [span[0] for span in pane.v.spans()] == [4, 5]


def test_a_selected_line_that_ends_where_two_pictures_meet(tmp_path):
    path = tmp_path / "edge.pdf"                      # bands are 200 points high; the margin of these lines is 1.5
    path.write_bytes(pdfgen.build([dict(text=[(100, 199, 12, "HHHHHH")]),
                                   dict(text=[(100, 210.5, 12, "HHHHHH")])]))
    for page, row in ((1, 10), (2, 11)):
        pane = Pane(Document(str(path)), page=page)
        pane.press(f"\x1b[<0;35;{row}M", f"\x1b[<32;60;{row}M")
        assert sum(isinstance(view, viewer.Tint) for view in pane.v.shown) == 2
        pane.check()


def test_selecting_without_pages_sent_ahead(sample, monkeypatch):
    monkeypatch.setenv("PDFVIEW_AHEAD", "0")
    f = Fake(Document(sample), page=4)
    f.v.draw()
    f.keys("\x1b[<0;38;7M", "\x1b[<32;60;7M")
    f.out.clear()
    f.v.draw()
    assert re.findall(rb"a=T[^;]*", f.written())[-1].count(b"z=1") == 1 and not f.v.held
