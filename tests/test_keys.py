"""The viewer as a state machine: keys in, state and written bytes out. No terminal."""
import os
import re

import pdfgen
import pytest

from pdfview import statusline, synctex, term, viewer
from pdfview.document import Document
from pdfview.synctex import Place
from pdfview.viewer import Viewer


class Fake:
    def __init__(self, doc, size=(120, 42), **kw):       # 40 rows of page
        self.out = []
        self.now = 1000.0                             # the viewer's clock; a test moves it
        self.v = Viewer(doc, write=self.out.append, term_size=lambda: self.size, clock=lambda: self.now, **kw)
        self.size = size
        self.pages = []                               # what the pager was asked to show
        self.v.show_text = self.pages.append

    def keys(self, *keys):
        result = None
        for k in keys:
            result = self.v.handle([k])
            if result == "quit":
                break
        return result

    def written(self):
        return b"".join(self.out)


@pytest.fixture
def f(sample):
    fake = Fake(Document(sample))
    fake.v.draw()
    fake.out.clear()
    return fake


def click(col, row):
    return [f"\x1b[<0;{col};{row}M", f"\x1b[<0;{col};{row}m"]


# --- paging -------------------------------------------------------------------
def test_start_page_is_clamped(sample):
    assert Fake(Document(sample), page=99).v.page == 5 and Fake(Document(sample), page=-3).v.page == 1


@pytest.mark.parametrize("key", ["n", " ", "\x1b[C", "\x1b[6~"])
def test_next_page_keys(f, key):
    assert f.keys(key) == "draw" and f.v.page == 2


@pytest.mark.parametrize("key", ["p", "\x1b[D", "\x1b[5~", "\x7f"])
def test_previous_page_keys(f, key):
    f.keys("n", "n")
    assert f.keys(key) == "draw" and f.v.page == 2


def test_paging_stops_at_the_ends(f):
    assert f.keys("p") == "status" and f.v.page == 1
    f.keys("G")
    assert f.keys("n") == "status" and f.v.page == 5


def test_counts(f):
    assert f.keys("3") == "status" and f.v.count == "3" and f.v.status().text == "3"
    assert f.keys("g") == "draw" and f.v.page == 3 and f.v.count == ""
    f.keys("1", "2", "\r")
    assert f.v.page == 5                              # clamped
    f.keys("4", "n")                                  # a count before another key is dropped
    assert f.v.page == 5 and f.v.count == ""
    f.keys("0")
    assert f.v.count == ""                            # a leading 0 is the reset-zoom key


def test_first_and_last(f):
    f.keys("G")
    assert f.v.page == 5
    f.keys("g")
    assert f.v.page == 1


# --- zoom and pan ---------------------------------------------------------------
def test_zoom_keys_and_limits(f):
    f.keys("+")
    assert f.v.zoom == pytest.approx(1.25)
    f.keys("-", "o")
    assert f.v.zoom == pytest.approx(0.8)
    f.keys(*["i"] * 30)
    assert f.v.zoom == 8.0
    f.keys(*["o"] * 60)
    assert f.v.zoom == 0.25
    f.keys("0")
    assert (f.v.zoom, f.v.ox, f.v.oy) == (1.0, 0.0, 0.0)


def test_pan_moves_only_when_zoomed_and_is_clamped(f):
    f.keys("l", "h")
    assert (f.v.ox, f.v.oy) == (0.0, 0.0)             # page fits: nothing to pan
    f.keys("i", "i", "i", "i", "i", "i", "i")          # 4.77x: wider than the pane
    f.keys("l")
    assert f.v.ox > 0
    f.keys(*["l"] * 50)
    assert f.v.ox == pytest.approx(f.v.layout().max_ox)
    f.keys(*["h"] * 50)
    assert f.v.ox == 0.0


def test_j_and_k_scroll_then_turn_the_page(f):
    f.keys("w")                                       # fit width: the page is twice the pane height
    assert f.v.fit_width and f.v.layout().max_oy == pytest.approx(0.5)
    f.keys("j")
    assert f.v.page == 1 and f.v.oy == pytest.approx(0.25)
    f.keys("j")
    assert f.v.page == 1 and f.v.oy == pytest.approx(0.5)
    f.keys("j")
    assert f.v.page == 2 and f.v.oy == 0.0            # at the bottom edge: next page, at its top
    f.keys("k")
    assert f.v.page == 1 and f.v.oy == pytest.approx(0.5)    # back to the bottom of the page before
    f.keys("\x1b[A")
    assert f.v.oy == pytest.approx(0.25)


DOWN, UP = "\x1b[<65;10;10M", "\x1b[<64;10;10M"


def test_wheel_scrolls_three_rows(f):
    f.keys("w", DOWN)
    assert f.v.oy * f.v.layout().full_h == pytest.approx(3 * 20)      # three rows of 20 pixels
    f.keys(DOWN, UP, UP)
    assert f.v.page == 1 and f.v.oy == pytest.approx(0)


def test_wheel_goes_on_to_the_next_page(f):
    f.keys(*[DOWN] * 6)                                # 360 pixels; the pane has 800, and 20 are between pages
    assert f.v.page == 1 and f.v.pull == 360 and [n for n, _ in f.v.in_view()] == [1]      # it has yet to glide
    f.v.lag = 0.0
    assert [n for n, _ in f.v.in_view()] == [1, 2]
    f.keys(DOWN)                                       # the next page now fills more than half of the pane
    assert f.v.page == 2 and f.v.pull == 420 - 820
    f.keys(UP)
    assert f.v.page == 1 and f.v.pull == 360


def test_wheel_across_a_tall_page(f):
    f.keys("w", *[DOWN] * 24)                          # 800 pixels to the end of the page, and 640 more
    assert f.v.page == 2 and f.v.oy == 0 and f.v.pull == pytest.approx(1440 - 800 - 820)
    f.keys(*[DOWN] * 6)
    assert f.v.pull == 0 and f.v.oy * 1600 == pytest.approx(180)


def test_wheel_stops_at_both_ends(f):
    assert f.keys(*[UP] * 9) == "status" and (f.v.page, f.v.pull, f.v.lag) == (1, 0, 0)
    f.keys("G", *[DOWN] * 9)
    assert (f.v.page, f.v.pull, f.v.lag) == (5, 0, 0)


@pytest.mark.parametrize("key,page", [("n", 3), ("p", 1), ("g", 1), ("G", 5), ("j", 3), ("k", 1), ("\x0f", 1)])
def test_keys_put_the_page_back_in_place(f, key, page):
    f.keys("2", "g", *[DOWN] * 3)
    assert f.v.page == 2 and f.v.pull and f.v.lag
    f.keys(key)
    assert (f.v.page, f.v.pull, f.v.lag) == (page, 0, 0)


def test_a_key_that_ends_a_glide_shows_it_at_once(f):
    f.keys("w", DOWN)
    assert f.v.lag and f.keys("p") == "draw" and f.v.lag == 0         # page 1 already: only the glide ends


def test_the_bar_is_right_on_every_frame_of_a_glide(f):
    f.keys(DOWN)
    f.v.draw()
    quiet = f.v.last_bottom
    f.keys("\x0f")                                    # "no more jumps"
    f.v.draw_status()
    f.keys(DOWN)                                      # takes the message away
    f.now += 1 / 60
    f.out.clear()
    f.v.draw()
    assert f.v.lag and quiet in f.written()


def test_contents_end_a_glide(f):
    f.keys(DOWN, "c")
    assert f.v.lag == 0 and f.v.pull == 60
    f.v.draw()
    assert f.v.idle() is None                         # it would otherwise draw every frame for nothing


def test_other_keys_leave_the_view_where_it_is(f):
    f.keys(*[DOWN] * 3)
    for key in ("d", "/", "\x1b", "h", "\x07"):
        f.keys(key)
        assert f.v.pull == 180


def test_j_glides_down_the_page(f):
    f.keys("w", "j")
    assert f.v.oy == 0.25 and f.v.lag == pytest.approx(-400)
    f.keys("k")
    assert f.v.oy == 0 and f.v.lag == pytest.approx(0)


LEFT, RIGHT = "\x1b[<66;10;10M", "\x1b[<67;10;10M"


def test_wheel_sideways(f):
    f.keys(RIGHT)
    assert (f.v.page, f.v.ox) == (1, 0)                # the whole width shows
    f.keys("w", "+", "+", RIGHT, RIGHT, LEFT)
    assert f.v.ox * f.v.layout().full_w == pytest.approx(6 * 10)      # six columns of 10 pixels
    f.keys(*[RIGHT] * 50)
    assert f.v.ox == pytest.approx(f.v.layout().max_ox) and (f.v.page, f.v.oy) == (1, 0)


def test_a_swipe_keeps_its_direction(f):
    f.keys("w", "+", "+", DOWN, RIGHT, DOWN, RIGHT)
    assert f.v.ox == 0 and f.v.oy > 0
    f.now += 1
    oy = f.v.oy
    f.keys(RIGHT, DOWN, RIGHT)
    assert f.v.ox > 0 and f.v.oy == oy


def test_wheel_puts_link_labels_away(f):
    f.keys("w", "f", DOWN)
    assert f.v.hints is None and f.v.oy > 0 and f.v.msg == ""


def test_dark_toggle_changes_the_render_colors(f):
    assert f.keys("d") == "draw" and f.v.dark and f.v.status().dark_page
    f.v.draw()
    assert f.v.page_colors() == viewer.GRAPHITE
    f.v.handle([], [("bg", (255, 255, 255)), ("fg", (0, 0, 0))])
    assert f.v.page_colors() == viewer.GRAPHITE       # light pane: still a dark page, in graphite
    f.keys("d")
    assert not f.v.dark


# --- links and history ---------------------------------------------------------
def test_click_internal_link_records_a_jump(f):
    assert f.keys(*click(43, 15)) == "draw"
    assert f.v.page == 4 and f.v.back == [(1, 0.0)] and "Ctrl-o" in f.v.msg


def test_click_needs_press_and_release_and_the_left_button(f):
    f.keys("\x1b[<0;43;15M")
    assert f.v.page == 1                              # press alone does nothing
    f.keys("\x1b[<2;43;15m")
    assert f.v.page == 1                              # right button
    f.keys("\x1b[<0;43;15m")
    assert f.v.page == 4


def test_click_beside_a_link_within_half_a_cell(f):
    f.keys(*click(37, 15))                            # the link starts at x 72 = col 38.2; col 37 is just left
    assert f.v.page == 4
    f.keys("\x0f", *click(34, 15))
    assert f.v.page == 1


def test_click_outside_the_page_or_before_a_draw(sample, f):
    f.keys(*click(5, 5), *click(118, 40))
    assert f.v.page == 1
    fresh = Fake(Document(sample))
    fresh.keys(*click(43, 15))                        # never drawn: no layout to map the click
    assert fresh.v.page == 1


def test_link_target_position_is_used_when_the_page_scrolls(f):
    f.keys("w")
    f.v.draw()                                        # fit width: 5 pt per column, 10 pt per row
    f.keys(*click(25, 30))                            # the link at y 288..304 is on row 30
    assert f.v.page == 4 and f.v.oy == pytest.approx(0.5)     # the link points to mid-page


def test_external_link_copies_and_shows_the_url(f):
    f.keys(*click(43, 25))
    assert f.v.page == 1 and f.v.url == "https://example.org/x" and f.v.msg == "copied https://example.org/x"
    assert term.clipboard("https://example.org/x") in f.written()
    f.keys("l")
    assert f.v.url == "" and f.v.msg == ""            # the next key clears the message


# --- selecting text ---------------------------------------------------------------
def drag(*places):
    """Mouse events from the first (col, row) over the others to the last."""
    (col, row), (last_col, last_row) = places[0], places[-1]
    return [f"\x1b[<0;{col};{row}M", *(f"\x1b[<32;{c};{r}M" for c, r in places[1:]), f"\x1b[<0;{last_col};{last_row}m"]


@pytest.fixture
def text(f):
    """Page 4, with "a Needle here and a needle there" on row 7 from column 38 on."""
    f.keys("4", "g")
    f.v.draw()
    f.out.clear()
    return f


def test_a_drag_selects_and_copies_on_release(text):
    *moves, up = drag((30, 7), (40, 7), (70, 7))
    assert text.keys(*moves) == "draw" and b"\x1b]52" not in text.written()
    assert text.keys(up) == "status"                  # nothing new to draw
    assert term.clipboard("a Needle here and a needle there") in text.written()
    assert text.v.msg == 'copied "a Needle here and a needle there"' and text.v.page == 4 and len(text.v.back) == 1


def test_a_drag_backwards_selects_the_same(text):
    text.keys(*drag((70, 7), (30, 7)))
    assert term.clipboard("a Needle here and a needle there") in text.written()


def test_a_long_selection_is_shortened_in_the_message(text):
    text.keys(*drag((30, 4), (70, 7)))
    assert term.clipboard("Page 4 heading\na Needle here and a needle there") in text.written()
    assert text.v.msg == 'copied "Page 4 heading a Needle here and a needle there"'
    text.v.doc.passage = lambda *_: "word " * 200
    text.keys(*drag((30, 4), (70, 7)))
    assert len(text.v.msg) < 75 and text.v.msg.endswith('word..."')


def test_a_click_or_escape_removes_the_selection_and_other_keys_keep_it(text):
    text.keys(*drag((30, 7), (70, 7)), "i", "d", "n", "p")
    assert text.v.selection
    assert text.keys("\x1b") == "draw" and not text.v.selection
    text.keys(*drag((30, 7), (70, 7)))
    assert text.keys(*click(60, 30)) and not text.v.selection


def test_a_click_with_a_shaky_hand_still_follows_the_link(f):
    f.v.pixels = True
    f.keys("\x1b[<0;425;290M", "\x1b[<32;428;291M", "\x1b[<32;431;289M", "\x1b[<0;431;289m")
    assert f.v.page == 4 and not f.v.selection


def test_a_drag_over_a_link_selects_its_text(f):
    f.keys(*drag((35, 15), (70, 15)))
    assert f.v.page == 1 and term.clipboard("see page four") in f.written()


def test_a_drag_out_of_the_pane_selects_to_the_end(text):
    text.v.pixels = True
    text.keys("\x1b[<0;300;130M", "\x1b[<32;2000;5000M", "\x1b[<0;2000;5000m")
    assert term.clipboard("a Needle here and a needle there") in text.written()
    text.keys("\x1b[<0;700;130M", "\x1b[<32;-30;-5M", "\x1b[<0;-30;-5m")
    assert text.v.msg.startswith('copied "Page 4')


def test_a_drag_on_a_page_without_text(tmp_path):
    path = tmp_path / "scan.pdf"
    path.write_bytes(pdfgen.build([dict(boxes=[(100, 100, 200, 200)])]))
    f = Fake(Document(str(path)))
    f.v.draw()
    f.out.clear()
    f.keys(*drag((40, 10), (60, 20)))
    assert f.v.msg == "no text to select here" and b"\x1b]52" not in f.written()


def test_a_drag_that_comes_back_copies_nothing(text):
    text.keys(*drag((45, 7), (60, 7), (45, 7)))
    assert b"\x1b]52" not in text.written() and text.v.msg == ""


def test_a_reload_drops_the_selection(text):
    text.keys(*drag((30, 7), (70, 7)), "r")
    assert not text.v.selection


def test_history_back_and_forward(f):
    f.keys("3", "g", "G", ":", "2", "\r")
    assert f.v.page == 2 and f.v.back == [(1, 0.0), (3, 0.0), (5, 0.0)]
    f.keys("\x0f", "\x0f")
    assert f.v.page == 3 and f.v.forward == [(2, 0.0), (5, 0.0)]
    f.keys("\t")
    assert f.v.page == 5
    f.keys("1", "g")                                  # a new jump drops the forward list
    assert f.v.forward == []
    f.keys("\x0f", "\x0f", "\x0f", "\x0f", "\x0f")
    assert f.v.page == 1 and f.v.msg == "no more jumps"
    assert f.keys("n") == "draw" and f.v.back == []   # plain paging is not a jump


def test_jump_to_the_same_place_is_not_recorded(f):
    f.keys("1", "g", "g")
    assert f.v.back == []


# --- hints --------------------------------------------------------------------
def test_hints_follow_a_label(f):
    assert f.keys("f") == "draw" and f.v.hints == "" and f.v.status().mode == "LINK"
    assert f.keys("s") == "draw" and f.v.hints is None and f.v.page == 2      # second link: the named one
    assert f.v.oy == 0.0


def test_hints_cancel_unknown_and_no_links(f):
    f.keys("f", "\x1b")
    assert f.v.hints is None and f.v.page == 1
    f.keys("f", "f")
    assert f.v.hints is None
    f.keys("f", "z")
    assert f.v.hints is None and f.v.msg == "no link z"
    f.keys("f", "7")
    assert f.v.hints == ""                            # not a letter: ignored
    f.keys("\x1b", "n", "f")
    assert f.v.hints is None and f.v.msg == "no links on this page"


def test_hints_with_two_letter_labels(tmp_path):
    links = [((20 + 14 * (k % 40), 100 + 30 * (k // 40), 30 + 14 * (k % 40), 110 + 30 * (k // 40)),
              ("page", 2 + k % 3, 0)) for k in range(30)]
    path = tmp_path / "many.pdf"
    path.write_bytes(pdfgen.build([dict(links=links), {}, {}, {}]))
    fake = Fake(Document(str(path)))
    fake.v.draw()
    fake.keys("f", "a")
    assert fake.v.hints == "a" and fake.v.status().text.startswith("type a label: a")
    fake.keys("\x7f")
    assert fake.v.hints == ""
    fake.keys("a", "d")                               # "ad" is the third label
    assert fake.v.hints is None and fake.v.page == 4
    fake.keys("\x0f", "f", "a", "0")
    assert fake.v.hints == "a"
    fake.keys("1")
    assert fake.v.hints == "a"                        # digits are not labels


def test_mouse_is_ignored_while_hints_show(f):
    f.keys("f", *click(43, 15))
    assert f.v.page == 1 and f.v.hints == ""


# --- command line and search ----------------------------------------------------
def test_command_line_editing(f):
    assert f.keys(":") == "status" and f.v.status().mode == "COMMAND"
    f.keys("1", "2", "\x7f")
    assert f.v.input == [":", "1"] and f.v.status().text.startswith(":1")
    f.keys("\x7f", "\x7f")
    assert f.v.input is None                          # backspace on empty input leaves it
    f.keys(":", "3", "\x1b")
    assert f.v.input is None and f.v.page == 1
    f.keys(":", "\x1b[A", "\t")                       # non-printable keys are ignored while typing
    assert f.v.input == [":", ""]


@pytest.mark.parametrize("cmd", viewer.QUIT_COMMANDS)
def test_quit_commands(f, cmd):
    assert f.keys(":", *cmd, "\r") == "quit"


@pytest.mark.parametrize("key", ["q", "\x03"])
def test_quit_keys(f, key):
    assert f.keys(key) == "quit"


def test_commands(f):
    f.keys(":", "4", "\r")
    assert f.v.page == 4 and f.v.back == [(1, 0.0)]
    f.keys(":", *"150%", "\r")
    assert f.v.zoom == 1.5
    f.keys(":", *"9999%", "\r")
    assert f.v.zoom == 8.0
    f.keys(":", *"bogus", "\r")
    assert f.v.msg == "E492: Not a command: bogus"
    f.keys(":", " ", "\r")
    assert f.v.msg == ""                              # empty command: nothing


def test_help_and_text_open_the_pager(f):
    assert f.keys("?") == "draw" and "next page" in f.pages[-1]
    assert term.MOUSE_OFF in f.written() and f.written().endswith(term.HIDE_CURSOR + term.MOUSE_ON)
    f.keys(":", *"help", "\r")
    assert len(f.pages) == 2
    f.keys("t")
    assert "Page 1 heading" in f.pages[-1]


def test_search(f):
    assert f.keys("/") == "status" and f.v.status().mode == "SEARCH"
    assert f.keys(*"needle", "\r") == "draw"
    assert f.v.page == 4 and f.v.query == "needle" and "1 of 2 on page 4" in f.v.msg
    f.keys("g", "/", "\r")
    assert f.v.page == 4                              # empty search repeats the last one
    f.keys(":", *"noh", "\r")
    assert f.v.query == ""
    f.keys("/", *"absent", "\r")
    assert "not found" in f.v.msg and f.v.query == ""
    f.keys("N")
    assert f.v.page == 4                              # nothing to search for


def at(f):
    return f.v.hit


def test_n_and_N_step_through_the_matches(f):
    f.keys("/", *"e", "\r")                           # "Page 1 heading", "see page four", "example.org"
    count = {n: len(f.v.doc.matches(n, "e")) for n in range(1, 6)}
    every = [(n, i) for n in count for i in range(count[n])]
    assert at(f) == every[0]
    for expected in [*every[1:], every[0]]:           # through every page, then around the end
        assert f.keys("n") == "draw" and at(f) == expected and f.v.page == expected[0]
    for expected in [*reversed(every[1:]), every[0]]:
        assert f.keys("N") == "draw" and at(f) == expected
    assert f"1 of {count[1]} on page 1" in f.v.msg


def test_search_goes_on_from_the_page_on_screen(f):
    f.keys("/", *"hay", "\r")
    assert at(f) == (2, 0)
    f.keys("3", "g", "n")
    assert at(f) == (5, 0)
    f.keys("4", "g", "N")
    assert at(f) == (2, 0)
    f.keys("/", "\r")                                 # empty: the next one
    assert at(f) == (5, 0)


def test_search_starts_below_what_is_scrolled_away(f):
    f.keys("+", "+", "+", "+", "4", "g")
    f.v.oy = 0.3                                      # both matches of page 4 are above
    f.keys("/", *"needle", "\r")
    assert at(f) == (4, 0) and f.v.oy < 0.2           # around the end, back to this page
    f.v.oy, f.v.hit = 0.3, None
    f.keys("N")
    assert at(f) == (4, 1)


def test_n_turns_pages_without_a_search(f):
    f.keys("/", *"needle", "\r", "g", ":", *"noh", "\r")
    assert at(f) is None
    f.keys("n", "n")
    assert f.v.page == 3
    f.keys("/", *"needle", "\r", "g", " ", "p", "\x1b[C")
    assert f.v.page == 2                              # the other page keys still turn pages


def pictures(f):
    """The sharp pictures of the current page."""
    lay = f.v.layout()
    return [f.v.render(f.v.view(f.v.page, lay, band)) for band in lay.bands()]


def test_the_current_match_looks_different(f):
    f.keys("/", *"needle", "\r")
    first = pictures(f)
    f.keys("n")
    assert pictures(f) != first
    f.keys("N")
    assert pictures(f) == first


def test_reload_during_a_search(f):
    f.keys("/", *"needle", "\r", "n", "r")
    assert at(f) is None and f.v.query == "needle"    # the file may have fewer matches now
    f.keys("n")
    assert at(f) == (4, 0)


def test_search_highlight_is_part_of_the_drawn_image(f):
    f.keys("4", "g")
    f.v.draw()
    plain = pictures(f)
    f.keys("/", *"needle", "\r")
    assert pictures(f) != plain


# --- drawing and terminal replies -----------------------------------------------
def test_draw_writes_one_frame(f):
    f.v.screen = None
    f.v.draw()
    out = f.written()
    assert out.startswith(term.SYNC_BEGIN + term.DELETE_IMAGES + term.CLEAR)
    for row in (1, 11, 21, 31):                        # four bands of ten rows
        assert term.move(row, 31) + b"\x1b_Ga=p" in out
    assert out.endswith(term.move(42, 1) + statusline.message(f.v.status(), 120).encode() + term.SYNC_END)
    assert out.count(b"\x1b_Ga=t,") == out.count(b"\x1b_Ga=p,") == 4 and term.move(41, 1) in out


def test_title_names_the_file_and_page_and_is_sent_only_when_it_changes(sample):
    fake = Fake(Document(sample))
    fake.v.draw()
    assert fake.written().startswith(term.title("pdfview sample.pdf"))
    fake.out.clear()
    fake.keys("i", "G")
    fake.v.draw()
    assert b"\x1b]2;" not in fake.written()           # the page is in the bar, not in the title


def test_file_info_on_opening_and_on_demand(sample, monkeypatch):
    fake = Fake(Document(sample))
    info = f'"{sample}" 5 pages'
    assert fake.v.status().text == info               # shown on opening, as vim does
    fake.keys("n")
    assert fake.v.status().text == "" and fake.v.status().section == "Chapter 1.1"  # until the first key
    assert fake.keys("\x07") == "status" and fake.v.msg == info
    fake.keys("n", ":", "f", "\r")
    assert fake.v.msg == info
    import os
    monkeypatch.setenv("HOME", os.path.dirname(sample))
    assert fake.v.file_info() == '"~/sample.pdf" 5 pages'


def test_file_info_counts_one_page(tmp_path):
    path = tmp_path / "one.pdf"
    path.write_bytes(pdfgen.build([{}]))
    assert Fake(Document(str(path))).v.file_info().endswith('one.pdf" 1 page')


def test_typing_redraws_only_the_status_line(f):
    f.keys(":")
    f.out.clear()
    f.v.draw_status()
    assert f.written().startswith(term.move(41, 1)) and b"\x1b_G" not in f.written()


def test_the_bar_stays_and_messages_go_below_it(f):
    def drawn():
        f.out.clear()
        f.v.draw_status()
        return f.written().split(term.move(42, 1))

    quiet, _ = drawn()
    f.keys("\x0f")                                    # nothing to go back to
    bar, below = drawn()
    assert bar == quiet and bar.startswith(term.move(41, 1)) and b"no more jumps" in below
    f.keys("5")                                       # a count, as it is typed
    assert b"no more jumps" not in drawn()[1] and b"5 " in drawn()[1]


@pytest.mark.parametrize("lines", [1, 2, 3])
def test_tiny_panes_show_the_bar(f, lines):
    f.size = (80, lines)
    f.v.draw()
    assert term.move(max(1, lines - 1), 1) + b"\x1b[0;1;" in f.written() and f.v.lays[0][1].box_rows == 1
    assert (term.move(lines, 1) + b"\x1b[m" in f.written()) == (lines > 1)


def test_replies_update_cell_size_and_colors(f):
    assert f.v.handle([], [("cell", (18, 9))]) == "draw" and f.v.cell == (18, 9)
    assert f.v.handle([], [("cell", (18, 9))]) is None                # unchanged: no redraw
    assert f.v.handle([], [("cell", (0, 0))]) == "draw" and f.v.cell == (20, 10)      # zeros: fall back
    assert f.v.handle([], [("bg", (255, 255, 255))]) == "draw"
    assert not f.v.status().dark_pane
    f.out.clear()
    assert f.v.handle([], [("theme", None)]) is None
    assert f.written() == term.QUERY_COLORS                           # asks for the new colors


def test_cache_reuses_and_is_bounded(f, monkeypatch):
    calls = []
    real = f.v.doc.render
    monkeypatch.setattr(f.v.doc, "render", lambda *a, **k: calls.append(a) or real(*a, **k))
    f.v.draw()
    f.v.draw()
    assert calls == []                                # drawn in the fixture: cached
    for _ in range(4):
        f.keys("i")
        f.v.draw()
    for _ in range(4):
        f.keys("G", "i")
        f.v.draw()
        f.keys("g", "o", "o")
        f.v.draw()
    assert len(f.v.cache) <= viewer.CACHE_SIZE


def test_oversized_page_is_rendered_coarser(f, monkeypatch):
    monkeypatch.setattr(viewer, "MAX_PNG", 1_500)
    f.v.cache.clear()
    scales = []
    real = f.v.doc.render
    monkeypatch.setattr(f.v.doc, "render", lambda n, scale, *a: scales.append(scale) or real(n, scale, *a))
    lay = f.v.layout()
    png = f.v.render(f.v.view(1, lay, lay.bands()[0]))
    assert len(scales) > 1 and scales == sorted(scales, reverse=True) and len(png) <= 1_500
    monkeypatch.setattr(viewer, "MAX_PNG", 10)
    f.v.cache.clear()
    assert f.v.render(f.v.view(1, lay, lay.bands()[0]))             # gives up, and takes what there is


def test_unrenderable_page_shows_a_message(f, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("bad page")
    monkeypatch.setattr(f.v.doc, "render", boom)
    f.v.cache.clear()
    f.v.screen = None
    f.v.draw()
    assert b"could not render this page" in f.written() and b"\x1b_Ga=t" not in f.written()


def test_pixel_cap_limits_the_render_scale(f, monkeypatch):
    monkeypatch.setattr(viewer, "MAX_PIXELS", 33_000)
    f.v.cache.clear()
    scales = []
    real = f.v.doc.render
    monkeypatch.setattr(f.v.doc, "render", lambda n, scale, *a: scales.append(scale) or real(n, scale, *a))
    pictures(f)
    assert scales[0] == pytest.approx((0.5, 0.5))     # a band of 600x220: 33k pixels is half scale


def test_quality_from_the_environment(monkeypatch):
    monkeypatch.setenv("PDFVIEW_QUALITY", "1.5")
    assert viewer.quality((41, 18)) == viewer.quality((20, 10)) == 1.5
    monkeypatch.setenv("PDFVIEW_QUALITY", "0")
    assert viewer.quality((20, 10)) == 0.25
    monkeypatch.setenv("PDFVIEW_QUALITY", "junk")
    assert viewer.quality((20, 10)) == 2.0
    monkeypatch.delenv("PDFVIEW_QUALITY")
    assert viewer.quality((20, 10)) == 2.0 and viewer.quality((41, 18)) == 1.0     # a 2x display: one to one


# --- idle work ------------------------------------------------------------------
def test_preload_renders_neighbors_one_per_tick(f):
    f.keys("3", "g")
    f.v.draw()
    assert f.v.preload() is False                     # the keys have not rested yet
    f.now += 1
    before = len(f.v.cache)
    for i in range(1, 13):
        assert f.v.preload() is True and len(f.v.cache) == before + i
    assert [(view.page, view.rough) for view in list(f.v.cache)[before:]] == \
        [(4, False)] * 4 + [(2, False)] * 4 + [(5, True)] * 4
    assert f.v.preload() is False
    assert f.v.page == 3 and f.v.oy == 0.0                            # view untouched


def test_preload_skips_while_hints_show(f):
    f.keys("f")
    assert f.v.preload() is False


def test_idle_reloads_a_changed_file(tmp_path, sample):
    import os
    import shutil
    import time
    path = tmp_path / "live.pdf"
    shutil.copy(sample, path)
    fake = Fake(Document(str(path)), page=5)
    fake.v.draw()
    while fake.v.idle():
        pass
    path.write_bytes(pdfgen.build([dict(text=[(72, 100, 20, "v2")]), {}]))
    os.utime(path, (time.time() + 5, time.time() + 5))
    assert fake.v.idle() == "draw"
    assert fake.v.doc.pages == 2 and fake.v.page == 2 and fake.v.msg == "reloaded" and fake.v.cache == {}
    path.write_bytes(b"half written")
    os.utime(path, (time.time() + 9, time.time() + 9))
    assert fake.v.idle() is None                      # unreadable for now: keep the open document
    assert fake.v.doc.pages == 2 and fake.keys("p") == "draw" and fake.v.page == 1
    fake.v.draw()                                     # and it still renders
    assert b"\x1b_Ga=p" in fake.written()


def test_reload_key(f):
    f.v.cache["x"] = b""
    assert f.keys("r") == "draw" and f.v.msg == "reloaded" and "x" not in f.v.cache


# --- links for Cmd-click ----------------------------------------------------------
def linked_cells(v):
    return {(col + i, row): uri for row, col, n, uri in v.linked for i in range(n)}


@pytest.mark.parametrize("keys", ["", "w", "wjj", "+++", "+++jjll", "ww-"])
def test_cmd_click_and_click_agree_on_every_cell(f, keys):
    f.keys(*keys)
    f.v.lag = 0.0
    f.now += 1
    f.v.draw()
    (_, lay), = f.v.lays
    size, cells = f.v.doc.size(1), {}
    for row in range(1, lay.rows + 1):
        for col in range(1, lay.cols + 1):
            at = lay.cell_to_page(col, row, *size)
            link = at and f.v.doc.link_at(1, *at, slack=f.v.slack(1, lay))
            if link and link.uri:
                cells[col, row] = link.uri
    assert linked_cells(f.v) == cells
    if keys in ("", "wjj"):
        assert set(cells.values()) == {"https://example.org/x"}


def test_links_go_under_the_page_and_leave_with_it(f):
    f.v.screen = None
    f.v.draw()
    out = f.written()
    assert 0 < out.index(b"\x1b]8;;https://example.org/x\x1b\\ ") < out.index(b"\x1b_Ga=p")
    (row, col, n, _), *_ = f.v.linked
    f.out.clear()
    f.now += 1
    f.keys("n")
    f.v.draw()
    assert f.v.linked == [] and term.move(row, col) + b" " * n in f.written() and b"\x1b]8;;http" not in f.written()
    f.out.clear()
    f.v.draw()
    assert term.move(row, col) not in f.written()     # only once


def test_pages_passing_by_carry_no_links(f):
    f.keys("n")
    f.v.draw()
    f.now += 0.05
    f.keys("p")
    f.v.cache.clear()
    f.v.held.clear()
    f.v.shown.clear()
    f.v.draw()
    assert f.v.drafted and f.v.linked == []
    f.now += 1
    while f.v.drafted:                                # sharpened band by band
        f.v.draw()
    assert f.v.linked


# --- table of contents ------------------------------------------------------------
def screen_text(f):
    """What the contents view has on each line, with runs of spaces between title and page shortened."""
    return [re.sub(r"(?<=\S) {2,}", " ", re.sub(r"\x1b\[[0-9;]*m", "", row)).rstrip() for row in f.v.rows[1:]]


def test_contents_open_on_the_current_section_and_jump(f):
    f.keys("n")
    assert f.keys("c") == "draw" and f.v.in_contents
    f.out.clear()
    f.v.draw()
    assert screen_text(f)[:5] == ["  ▾ Part one 1", "▌ Chapter 1.1 2", "      Chapter 1.2 3", "    Part two 4", ""]
    assert b"CONTENTS" in f.written() and term.CLEAR not in f.written()
    assert f.keys("G") == "draw" and f.keys("G") == "status"         # the cursor is there already
    f.out.clear()
    f.v.draw()
    assert f.written().count(term.CLEAR_LINE) == 2                   # only the two lines that changed
    assert f.keys("\r") == "draw" and f.v.page == 4 and not f.v.in_contents
    f.v.draw()
    assert f.v.rows is None and f.v.status().section == "Part two"
    f.keys("\x0f")
    assert f.v.page == 2


def test_contents_close_without_moving(f):
    for close in ("q", "c", "\x1b"):
        f.keys("c", "j", "j", close)
        assert f.v.page == 1 and not f.v.in_contents and not f.v.back
    assert f.keys("q") == "quit"


def test_contents_command_and_filter(f):
    f.keys(":", *"toc", "\r")
    assert f.v.in_contents and f.v.status().section.startswith("Enter go")
    f.keys("/", *"two")
    assert f.v.status().text == "/two█" and f.v.status().mode == "CONTENTS"
    f.keys("\r")
    assert f.v.page == 4


def test_contents_with_the_mouse(f):
    f.keys("c")
    f.v.draw()
    f.keys("\x1b[<65;5;5M", "\x1b[<65;5;5M", "\x1b[<64;5;5M")
    assert f.v.contents.cursor == 1
    f.keys("/", "\x1b[<65;5;5M")
    assert f.v.contents.filter == ""                                 # the wheel does not type
    f.keys("\x1b", "\x1b[<2;5;3M", "\x1b[<2;5;3m", *click(5, 41), *click(5, 30))
    assert f.v.in_contents
    f.keys(*click(5, 3))
    assert f.v.page == 3 and not f.v.in_contents


def test_contents_jump_lands_on_the_section_when_zoomed(tmp_path):
    path = tmp_path / "two.pdf"
    path.write_bytes(pdfgen.build([{}, dict(text=[(72, 100, 20, "a")])],
                                  outline=[(1, "Top", 1), (1, "High", (2, 80)), (1, "Low", (2, 240))]))
    fake = Fake(Document(str(path)))
    fake.keys("+", "+", "+", "c", "G", "\r")
    assert fake.v.page == 2 and fake.v.oy == pytest.approx(0.3)
    assert fake.v.status().section == "Low"                          # not High, which starts on the same page
    fake.keys("p", "n")
    assert fake.v.status().section == "Low"
    fake.keys("g", "n")
    fake.v.picked = None
    assert fake.v.status().section == "High"


def test_no_contents(tmp_path):
    path = tmp_path / "plain.pdf"
    path.write_bytes(pdfgen.build([{}]))
    fake = Fake(Document(str(path)))
    assert fake.keys("c") == "status" and "no table of contents" in fake.v.msg and not fake.v.in_contents
    fake.keys("x")
    assert fake.v.status().section == "? help"


def test_contents_follow_a_changed_file(tmp_path, sample):
    import os
    import shutil
    import time
    path = tmp_path / "live.pdf"
    shutil.copy(sample, path)
    fake = Fake(Document(str(path)))
    fake.keys("c")
    fake.v.draw()
    for n, outline in enumerate([[(1, "New one", 1)], []], 1):
        path.write_bytes(pdfgen.build([{}], outline=outline))
        os.utime(path, (time.time() + 5 * n, time.time() + 5 * n))
        assert fake.v.idle() == "draw"
        fake.v.draw()
        assert fake.v.in_contents == bool(outline)
        assert not outline or screen_text(fake)[0].startswith("▌ New one")
    assert "no table of contents" in fake.v.msg


def test_contents_redraw_after_a_resize(f):
    f.keys("c")
    f.v.draw()
    f.size = (60, 20)
    f.out.clear()
    f.v.draw()
    assert f.written().count(term.CLEAR_LINE) == 18 and len(f.v.rows) == 19
    f.keys("q")
    f.out.clear()
    f.v.draw()
    assert term.CLEAR in f.written() and b"\x1b_Ga=p" in f.written()


# --- forward search from an editor ------------------------------------------------
def ask(fake, page, box=(72, 400, 500, 412), source="main.tex:12"):
    return fake.v.handle([], [("place", Place(page, box, source))])


def test_place_shows_the_page_with_the_line_marked(f):
    assert ask(f, 4) == "draw" and f.v.page == 4 and f.v.mark[0] == 4
    assert "main.tex:12" in f.v.status().text
    assert f.v.mark[1] == pytest.approx((72, 400, 500, 412), abs=0.01)
    here = pictures(f)
    f.keys("\x0f")
    lay = f.v.layout()
    assert f.v.page == 1 and f.v.view(1, lay, lay.bands()[0]).mark is None       # other pages carry no mark
    f.keys("\t")
    assert f.v.view(4, lay, lay.bands()[0]).mark and pictures(f) == here          # and it is still there


def test_place_on_this_page_is_drawn_again(f):
    assert ask(f, 1) == "draw" and f.v.page == 1 and f.v.back == []
    assert ask(f, 1) == "draw"


def test_place_scrolls_only_when_the_line_is_out_of_view(f):
    f.keys("+", "+", "+", "+")                        # 2.4 times: 41% of the page's height shows
    ask(f, 2, (72, 600, 300, 612))
    lay = f.v.layout()
    assert lay.oy < 600 / 800 < lay.oy + lay.view_h / lay.full_h
    before = f.v.oy
    ask(f, 2, (72, 620, 300, 632))
    assert f.v.oy == before
    ask(f, 2, (72, 100, 300, 112))
    assert f.v.oy == 0.0


def test_place_closes_what_is_in_the_way(f):
    for keys in (["c"], ["f"], [":", "1"], ["/", "x"], ["4"]):
        f.keys("g", *keys)
        ask(f, 2)
        assert f.v.page == 2 and f.v.status().mode == "NORMAL" and "main.tex" in f.v.status().text, keys
        f.keys("\x1b")


def test_noh_and_reload_remove_the_mark(f):
    for keys in (":noh\r", "r"):
        ask(f, 1)
        assert f.v.mark and f.keys(*keys) == "draw" and f.v.mark is None


def test_place_in_a_file_compiled_just_now(tmp_path, sample):
    path = tmp_path / "doc.pdf"
    path.write_bytes(pdfgen.build([dict(text=[(72, 100, 20, "one page")])]))
    fake = Fake(Document(str(path)))
    fake.v.draw()
    with open(sample, "rb") as new:
        path.write_bytes(new.read())
    os.utime(path, (1, 1))
    assert ask(fake, 4) == "draw" and fake.v.page == 4 and fake.v.mark      # did not wait for the next look at the file


def test_place_the_file_does_not_have(f):
    ask(f, 9)
    assert f.v.page == 1 and f.v.mark is None and "page 9" in f.v.status().text


def test_place_on_a_rotated_page_has_no_mark(f):
    assert ask(f, 3) == "draw" and f.v.page == 3 and f.v.mark is None


# --- double-click: the source of a spot --------------------------------------------
@pytest.fixture
def opened(monkeypatch):
    """What was looked up and opened, instead of asking TeX and starting an editor."""
    calls = []
    monkeypatch.setattr(synctex, "backward", lambda pdf, *at: calls.append(at) or ("/src/main.tex", 12))
    monkeypatch.setattr(synctex, "open_editor", lambda *at: calls.append(at))
    return calls


def test_double_click_opens_the_source(f, opened):
    f.keys(*click(80, 30))
    assert opened == [] and f.v.msg == ""
    f.keys(*click(80, 30))
    assert opened == [(1, pytest.approx(495), pytest.approx(590)), ("/src/main.tex", 12)]      # 10 points per column
    assert f.v.msg == "main.tex:12" and f.v.page == 1
    f.keys(*click(80, 30))
    assert len(opened) == 2                           # a third click starts over


def test_clicks_that_are_no_double_click(f, opened):
    f.keys(*click(80, 30))
    f.now += 1
    f.keys(*click(80, 30), *click(60, 30))            # too late, then too far away
    f.keys("n", *click(5, 5), *click(5, 5))           # beside the page
    assert opened == []


def test_double_click_on_a_link_only_follows_it(f, opened):
    f.keys(*click(43, 15))
    f.v.draw()
    f.keys(*click(43, 15))                            # the second click lands on page 4
    assert f.v.page == 4 and opened == []


def test_double_click_in_pixels(f, opened):
    f.v.apply([("cell", (40, 20)), ("pixels", True)])
    assert term.PIXELS_ON in f.written()
    f.v.draw()
    f.keys("2", "g")
    f.v.draw()
    f.keys(*click(1403, 812), *click(1405, 811))
    at = opened[0]
    assert at[0] == 2 and at[1:] == pytest.approx((402.5, 405.5), abs=0.1)      # 2 pixels per point, page from x 600
    f.keys("g")
    f.v.draw()
    f.keys(*click(850, 590))                          # links work in pixels too
    assert f.v.page == 4
    f.out.clear()
    f.keys("t")
    assert term.PIXELS_ON in f.written()              # on again after the pager


def test_double_click_says_what_is_wrong(f, monkeypatch):
    def fail(*args):
        raise ValueError("no source line for this spot")
    monkeypatch.setattr(synctex, "backward", fail)
    f.keys(*click(80, 30), *click(80, 30))
    assert f.v.msg == "no source line for this spot"
    f.keys("3", "g")
    f.v.draw()
    f.keys(*click(60, 20), *click(60, 20))
    assert "rotated page" in f.v.msg
