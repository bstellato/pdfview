"""The contents list on its own: keys in, lines out."""
import re

import pytest

from pdfview import toc
from pdfview.document import Heading
from pdfview.statusline import Status, cells, fit, segments

BOOK = [Heading(level, title, page) for level, title, page in [
    (1, "Preface", 1),                    # 0
    (1, "Part I", None),                  # 1: no page of its own
    (2, "1 Basics", 3),                   # 2
    (3, "1.1 Sets", 3),                   # 3
    (3, "1.2 Functions", 5),              # 4
    (2, "2 Duality", 9),                  # 5
    (1, "Appendix", 20)]]                 # 6
TITLES = [h.title for h in BOOK]


def plain(line):
    return re.sub(r"\x1b\[[0-9;]*m", "", line)


def opened(here=0, height=20):
    c = toc.Contents(BOOK)
    c.open(here, height)
    return c


def press(c, *keys, height=20):
    return [c.key(k, height) for k in keys][-1]


def shown(c):
    return [TITLES[i] for i in c.rows()]


@pytest.mark.parametrize("page,title", [(1, "Preface"), (2, "Preface"), (3, "1 Basics"), (4, "1.1 Sets"),
                                        (5, "1.2 Functions"), (19, "2 Duality"), (40, "Appendix")])
def test_current_section(page, title):
    assert TITLES[toc.current(BOOK, page)] == title


def test_current_section_when_there_is_none():
    assert toc.current([], 3) is None and toc.current([Heading(1, "Late", 5), Heading(1, "Nowhere", None)], 2) is None
    out_of_order = [Heading(1, "Body", 4), Heading(1, "Cover", 1)]
    assert toc.current(out_of_order, 6) == 0 and toc.current(out_of_order, 2) == 1


def test_a_short_outline_opens_unfolded_a_long_one_only_around_here():
    assert shown(opened()) == TITLES
    assert shown(opened(height=6)) == ["Preface", "Part I", "Appendix"]
    c = opened(here=4, height=6)
    assert c.cursor == 4 and shown(c) == TITLES


def test_moving():
    c = opened()
    press(c, "j", "\x1b[B")
    assert c.cursor == 2
    press(c, "k", "\x1b[A", "k")
    assert c.cursor == 0
    press(c, "G", "j")
    assert c.cursor == 6
    press(c, "\x1b[5~", height=4)
    assert c.cursor == 2
    press(c, " ", height=3)
    assert c.cursor == 5
    press(c, "g")
    assert c.cursor == 0


def test_folding():
    c = opened(here=3)
    press(c, "h")                                     # nothing to fold here: go to the parent
    assert c.cursor == 2
    press(c, "h")
    assert c.cursor == 2 and shown(c) == ["Preface", "Part I", "1 Basics", "2 Duality", "Appendix"]
    press(c, "h", "\x1b[D")                           # up again, and fold that too
    assert c.cursor == 1 and shown(c) == ["Preface", "Part I", "Appendix"]
    press(c, "j", "h")                                # a top-level entry without children
    assert c.cursor == 6
    press(c, "k", "l")
    assert c.cursor == 1 and shown(c) == ["Preface", "Part I", "1 Basics", "2 Duality", "Appendix"]
    press(c, "\x1b[C")                                # open already: go in
    assert c.cursor == 2
    c.open(4, 20)                                     # opened again from another page: folds stay, but not over it
    assert c.cursor == 4 and shown(c) == TITLES


def test_enter_and_click_give_the_heading():
    c = opened(here=5)
    assert press(c, "\r") is BOOK[5]
    c.cursor = 1
    assert press(c, "\n") is BOOK[2]                  # Part I has no page: its first chapter does
    c.lines(80, 20, None, True)
    assert c.click(7) is BOOK[6] and c.cursor == 6 and c.click(8) is None
    nowhere = toc.Contents([Heading(1, "Nowhere", None)])
    nowhere.open(None, 5)
    assert nowhere.key("\r", 5) is None


@pytest.mark.parametrize("key", ["q", "c", "\x1b", "\x03"])
def test_closing(key):
    assert press(opened(), key) == "close"


def test_filter():
    c = opened(height=6)                              # folds do not hide matches
    press(c, "/", *"1. S")
    assert c.filter == "1. S" and shown(c) == ["1.1 Sets", "1.2 Functions"] and c.cursor == 3
    press(c, "\x1b[B")
    assert c.cursor == 4 and press(c, "\r") is BOOK[4]
    press(c, *"q")                                    # a letter like any other while typing
    assert shown(c) == [] and press(c, "\r") is None and press(c, "\x1b[B") is None
    assert "no section matches" in plain(c.lines(60, 6, 0, True)[0])
    press(c, "\x7f", "\x7f", "\x7f", "\x7f", "\x7f")
    assert c.filter == ""
    press(c, "\x7f")
    assert c.filter is None and c.cursor == 4 and "1.2 Functions" in shown(c)      # unfolded around the cursor
    press(c, "/", "x", "\x1b")
    assert c.filter is None
    assert press(c, "/", "\x00") is None and c.filter == ""


def test_lines_show_folds_indent_and_page_numbers():
    c = opened(here=2)
    press(c, "h")
    lines = [plain(line) for line in c.lines(60, 10, 2, True)]
    assert len(lines) == 10 and lines[5:] == [""] * 5
    assert lines[0] == "    Preface" + " " * 46 + " 1 " and lines[1].startswith("  ▾ Part I ")
    assert lines[2].startswith("▌   ▸ 1 Basics ") and lines[2].endswith(" 3 ")
    assert lines[1].rstrip() == "  ▾ Part I"           # no page, no number
    flat = toc.Contents([Heading(1, "Cover", 1)])
    flat.open(0, 5)
    assert plain(flat.lines(40, 5, 0, True)[0]).startswith("▌ Cover ")             # no room kept for fold marks


@pytest.mark.parametrize("cols", [*range(1, 30), 97, 200])
def test_lines_fit_the_pane(cols):
    wide = [Heading(1, "量子最適化" * 8, 12), *BOOK, Heading(9, "deep " * 40, 1234)]
    c = toc.Contents(wide)
    c.open(0, 12)
    for line in c.lines(cols, 12, 0, False):
        assert cells(plain(line)) <= min(cols, toc.MAX_WIDTH)


def test_scrolling_keeps_the_cursor_in_view():
    many = [Heading(1, f"Section {n}", n) for n in range(1, 101)]
    c = toc.Contents(many)
    c.open(50, 11)
    assert sum("▌" in line for line in c.lines(60, 11, 50, True)) == 1
    tops = []
    for key in "jjjjjjjjjjGkkkkkkkkkkkkg":
        c.key(key, 11)
        lines = [plain(line) for line in c.lines(60, 11, 50, True)]
        assert sum(line.startswith("▌") for line in lines) == 1 and all(lines)
        tops.append(c.top)
    assert tops[-1] == 0 and max(tops) == 89
    for height in (1, 2, 3):
        c.key("G", height)
        assert any("▌" in line for line in c.lines(60, height, 50, True))


# --- the bottom line -------------------------------------------------------------
def test_fit_counts_columns():
    assert fit("abc", 3) == "abc" and fit("abcd", 3) == "ab…" and fit("abcd", 0) == ""
    assert cells("é") == 1 and cells("é") == 1 and cells("最") == 2
    assert fit("最適化", 5) == "最適…" and fit("最適化", 4) == "最…"


@pytest.mark.parametrize("cols", range(30, 140))
def test_section_on_the_bottom_line_is_shortened_first(cols):
    status = Status("NORMAL", "", 3, 37, 1.0, section="量子 A long section title that goes on and on")
    bar = "".join(t for _, t in segments(status, cols))
    assert cells(bar) == cols and bar.endswith(" 3:37 ")
    if cols >= 60:
        assert "fit-page" in bar and "量子 A" in bar and ("…" in bar or "on and on" in bar)
