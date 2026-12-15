import re

import pytest

from pdfview import statusline
from pdfview.statusline import Status, render, segments

BASE = dict(mode="NORMAL", name="paper.pdf", text="? help", page=3, pages=37, zoom=1.0)


def plain(text):
    text = re.sub(r"\x1b\]8;;[^\x1b]*\x1b\\", "", text)
    return re.sub(r"\x1b\[[0-9;]*m", "", text)


def test_full_bar_has_every_part_in_order():
    bar = "".join(t for _, t in segments(Status(**BASE), 100))
    assert len(bar) == 100
    assert bar.startswith(" NORMAL  paper.pdf  ? help")
    assert bar.endswith(f"fit-page {statusline.BAR} 100%  8%  3:37 ")


@pytest.mark.parametrize("cols", range(1, 140))
def test_bar_is_exactly_the_pane_width(cols):
    for status in (Status(**BASE), Status(**{**BASE, "text": "x" * 300}), Status(**{**BASE, "name": "n" * 200})):
        parts = segments(status, cols)
        assert sum(len(t) for _, t in parts) == cols, (cols, parts)
        assert len(plain(render(status, cols))) == cols


def test_narrow_pane_keeps_mode_percent_and_page():
    bar = "".join(t for _, t in segments(Status(**BASE), 30))
    assert " NORMAL " in bar and " 3:37 " in bar and "paper.pdf" not in bar


def test_long_message_is_cut_before_the_right_side():
    bar = "".join(t for _, t in segments(Status(**{**BASE, "text": "m" * 300}), 80))
    assert bar.endswith(" 8%  3:37 ") and "mmmm" in bar and "fit-page" not in bar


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
    assert "48;2;243;244;246m paper.pdf " in out


def test_url_in_the_message_becomes_a_hyperlink():
    url = "https://example.org/x"
    out = render(Status(**{**BASE, "text": f"copied {url}", "url": url}), 120)
    assert f"\x1b]8;;{url}\x1b\\\x1b[4m{url}\x1b[24m\x1b]8;;\x1b\\" in out
    assert plain(out).count(url) == 1 and len(plain(out)) == 120


def test_truncated_url_is_not_linked():
    url = "https://example.org/" + "x" * 200
    out = render(Status(**{**BASE, "text": f"copied {url}", "url": url}), 80)
    assert "\x1b]8;;" not in out and len(plain(out)) == 80


def test_helpers():
    assert statusline.rgb("17191d") == (0x17, 0x19, 0x1d)
    assert statusline.is_dark((23, 25, 29)) and not statusline.is_dark((255, 255, 255))
