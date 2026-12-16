import re

import pytest

from pdfview import statusline
from pdfview.statusline import CURSOR, Status, message, render, segments

BASE = dict(mode="NORMAL", text="", section="? help", page=3, pages=37, zoom=1.0)


def plain(text):
    text = re.sub(r"\x1b\]8;;[^\x1b]*\x1b\\", "", text)
    return re.sub(r"\x1b\[[0-9;]*m", "", text)


def test_full_bar_has_every_part_in_order():
    bar = "".join(t for _, t in segments(Status(**BASE), 100))
    assert len(bar) == 100
    assert bar.startswith(" NORMAL  ? help ")
    assert bar.endswith(f"fit-page {statusline.BAR} 100%  8%  3:37 ")


@pytest.mark.parametrize("cols", range(1, 140))
def test_bar_is_exactly_the_pane_width(cols):
    for status in (Status(**BASE), Status(**{**BASE, "section": "x" * 300})):
        parts = segments(status, cols)
        assert sum(len(t) for _, t in parts) == cols, (cols, parts)
        assert len(plain(render(status, cols))) == cols


def test_narrow_pane_keeps_mode_percent_and_page():
    bar = "".join(t for _, t in segments(Status(**BASE), 22))
    assert bar == " NORMAL " + " " * 4 + " 8%  3:37 "


@pytest.mark.parametrize("cols", range(30, 140))
def test_a_space_separates_the_section_from_what_follows(cols):
    for section in ("main", "s" * 300):
        bar = "".join(t for _, t in segments(Status(**{**BASE, "section": section}), cols))
        assert re.match(r" NORMAL  (main|s+\u2026) ", bar), bar


def test_messages_leave_the_bar_alone():
    quiet, busy = Status(**BASE), Status(**{**BASE, "text": "no more jumps"})
    assert render(quiet, 80) == render(busy, 80)
    assert message(quiet, 80) == "\x1b[m" + " " * 80
    assert message(busy, 80) == "\x1b[m" + "no more jumps".ljust(80)
    assert plain(message(Status(**{**BASE, "text": "m" * 300}), 20)) == "m" * 19 + "\u2026"


def test_a_long_input_shows_its_end():
    typed = Status(**{**BASE, "text": "/" + "a" * 50 + "xyz" + CURSOR})
    assert plain(message(typed, 10)) == "aaaaaaxyz" + CURSOR


def test_view_part_shows_fit_zoom_and_dark():
    bar = "".join(t for _, t in segments(Status(**{**BASE, "fit_width": True, "zoom": 1.5625, "dark_page": True}), 120))
    assert f"dark {statusline.BAR} fit-width {statusline.BAR} 156%" in bar


@pytest.mark.parametrize("mode,color", [("NORMAL", "150;178;215"), ("COMMAND", "216;190;135"),
                                         ("SEARCH", "181;162;206"), ("LINK", "166;189;145")])
def test_mode_block_uses_the_lualine_colors(mode, color):
    out = render(Status(**{**BASE, "mode": mode}), 100)
    assert out.startswith(f"\x1b[0;1;38;2;23;25;29;48;2;{color}m {mode} ")       # bold, dark text on the mode color
    assert out.endswith("\x1b[m")


def test_light_pane_uses_the_paper_palette():
    out = render(Status(**{**BASE, "dark_pane": False}), 100)
    assert out.startswith("\x1b[0;1;38;2;255;255;255;48;2;31;98;208m NORMAL ")
    assert "48;2;243;244;246m 8% " in out


def test_url_in_the_message_becomes_a_hyperlink():
    url = "https://example.org/x"
    out = message(Status(**{**BASE, "text": f"copied {url}", "url": url}), 120)
    assert f"\x1b]8;;{url}\x1b\\\x1b[4m{url}\x1b[24m\x1b]8;;\x1b\\" in out
    assert plain(out).count(url) == 1 and len(plain(out)) == 120


def test_long_url_is_shortened_in_the_middle_and_links_to_the_whole_url():
    url = "https://example.org/" + "x" * 200 + "/end.html"
    out = message(Status(**{**BASE, "text": f"copied {url}", "url": url}), 80)
    assert f"\x1b]8;;{url}\x1b\\" in out and len(plain(out)) == 80
    label = re.search(r"\x1b\[4m(.*?)\x1b\[24m", out).group(1)
    assert label.startswith("https://example.org/") and label.endswith("\u2026xxx/end.html") and len(label) == 73


@pytest.mark.parametrize("cols", range(1, 140))
def test_message_with_a_long_url_is_exactly_the_pane_width(cols):
    url = "https://example.org/" + "x" * 90
    status = Status(**{**BASE, "text": f"copied {url}", "url": url})
    out = message(status, cols)
    assert len(plain(out)) == cols
    assert "\x1b]8;;" not in out or f"\x1b]8;;{url}\x1b\\" in out     # a link, when shown, is the whole URL


def test_shorten():
    assert statusline.shorten("abcdef", 6) == "abcdef" and statusline.shorten("abcdef", 2) == "ab"
    short = statusline.shorten("https://example.org/a/b/c/d/e/f/g/h.pdf", 24)
    assert short == "https://example\u2026/g/h.pdf" and len(short) == 24
    assert statusline.shorten("abcdef", 0) == ""


def test_helpers():
    assert statusline.rgb("17191d") == (0x17, 0x19, 0x1d)
    assert statusline.is_dark((23, 25, 29)) and not statusline.is_dark((255, 255, 255))
