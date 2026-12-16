import pytest

from pdfview import layout

CELL = (20, 10)            # height, width in pixels
A4 = (600, 800)            # points; aspect 3:4


def lay(cols=120, lines=41, page=A4, **kw):
    return layout.compute(cols, lines, CELL, page, **kw)


def test_fit_page_in_a_wide_pane_is_limited_by_height():
    v = lay()
    assert (v.rows, v.box_rows, v.box_cols) == (40, 40, 60)       # 800 px tall -> 600 px wide
    assert (v.col0, v.row0) == (31, 1)                            # centered
    assert (v.full_w, v.full_h) == (600, 800) and (v.max_ox, v.max_oy) == (0, 0)


def test_fit_page_in_a_tall_pane_is_limited_by_width():
    v = lay(cols=30, lines=81)
    assert (v.box_cols, v.box_rows) == (30, 20)                   # 300 px wide -> 400 px tall
    assert (v.col0, v.row0) == (1, 31)


def test_fit_width_fills_the_pane_and_scrolls():
    v = lay(fit_width=True)
    assert v.box_cols == 120 and v.box_rows == 40
    assert v.full_w == 1200 and v.full_h == 1600
    assert v.max_ox == 0 and v.max_oy == pytest.approx(0.5)


def test_landscape_page():
    v = lay(page=(800, 600))
    assert (v.box_cols, v.box_rows) == (107, 40)                  # 800 px tall -> 1067 px wide
    assert v.full_w / v.full_h == pytest.approx(800 / 600)


@pytest.mark.parametrize("zoom", [0.25, 0.5, 1.0, 1.25, 2.0, 8.0])
def test_zoom_scales_the_page_and_keeps_the_aspect(zoom):
    v = lay(zoom=zoom)
    assert v.full_w == pytest.approx(600 * zoom) and v.full_w / v.full_h == pytest.approx(0.75)
    assert v.view_w <= 1200 and v.view_h <= 800
    assert 1 <= v.box_cols <= 120 and 1 <= v.box_rows <= 40


def test_pan_is_clamped():
    v = lay(zoom=2.0, ox=5.0, oy=-3.0)
    assert v.ox == 0 and v.max_ox == 0                                      # 1200 px fits the 1200 px pane
    assert v.oy == 0.0
    v = lay(zoom=4.0, ox=5.0, oy=5.0)
    assert v.ox == v.max_ox == pytest.approx(0.5) and v.oy == v.max_oy == pytest.approx(0.75)
    assert lay(ox=0.3, oy=0.3).ox == 0 and lay(ox=0.3, oy=0.3).oy == 0      # nothing to pan when it fits


def test_clip_is_the_shown_region_in_points():
    assert lay().clip(*A4) == pytest.approx((0, 0, 600, 800))
    v = lay(zoom=4.0, ox=0.5, oy=0.75)
    assert v.clip(*A4) == pytest.approx((300, 600, 600, 800))


def test_scale_follows_quality_and_respects_the_pixel_cap():
    v = lay()
    assert v.scale(*A4, 2.0, 10_000_000) == pytest.approx((2.0, 2.0))       # 600 px shown at 2x
    assert v.scale(*A4, 2.0, 480_000) == pytest.approx((1.0, 1.0))          # capped at the 1x pixel count


@pytest.mark.parametrize("kw", [{}, {"zoom": 1.3}, {"zoom": 4.0, "ox": 0.2, "oy": 0.6}, {"fit_width": True}])
@pytest.mark.parametrize("cell", [(20, 10), (41, 18), (33, 15)])
def test_image_has_exactly_the_pixels_of_its_box(kw, cell):
    """At quality 1 the terminal then shows it pixel for pixel."""
    page = (612, 792)
    v = layout.compute(97, 40, cell, page, **kw)
    sx, sy = v.scale(*page, 1.0, 10**9)
    x0, y0, x1, y1 = v.clip(*page)
    assert ((x1 - x0) * sx, (y1 - y0) * sy) == pytest.approx((v.box_cols * cell[1], v.box_rows * cell[0]))
    assert sx == pytest.approx(sy, rel=0.02)                                # the page keeps its shape


@pytest.mark.parametrize("kw", [{}, {"zoom": 2.0, "oy": 0.3}, {"zoom": 4.0, "ox": 0.2, "oy": 0.6},
                                {"fit_width": True, "oy": 0.5}, {"zoom": 0.5}])
def test_cell_to_page_matches_the_clip(kw):
    v = lay(**kw)
    x0, y0, x1, y1 = v.clip(*A4)
    first = v.cell_to_page(v.col0, v.row0, *A4)
    last = v.cell_to_page(v.col0 + v.box_cols - 1, v.row0 + v.box_rows - 1, *A4)
    cw, ch = v.cell_size_on_page(*A4)
    assert first == pytest.approx((x0 + cw / 2, y0 + ch / 2))
    assert last == pytest.approx((x1 - cw / 2, y1 - ch / 2))


def test_cell_to_page_outside_the_box():
    v = lay()
    assert v.cell_to_page(v.col0 - 1, 5, *A4) is None
    assert v.cell_to_page(v.col0 + v.box_cols + 1, 5, *A4) is None
    assert v.cell_to_page(40, v.row0 + v.box_rows + 1, *A4) is None


@pytest.mark.parametrize("cols,lines", [(1, 1), (1, 2), (2, 2), (3, 50), (300, 2)])
def test_tiny_panes_do_not_break(cols, lines):
    v = lay(cols=cols, lines=lines, zoom=3.0, ox=0.4, oy=0.4)
    assert 1 <= v.box_cols <= max(1, cols) and 1 <= v.box_rows <= max(1, lines - 1)
    assert v.col0 >= 1 and v.row0 >= 1
    assert all(a <= b for a, b in zip(v.clip(*A4)[:2], v.clip(*A4)[2:], strict=True))


def test_clamp_zoom():
    assert layout.clamp_zoom(0.01) == layout.ZOOM_MIN and layout.clamp_zoom(99) == layout.ZOOM_MAX
    assert layout.clamp_zoom(1.5) == 1.5


def test_reveal():
    assert layout.reveal(0.5, 0.3, 0.4) == 0.3                        # in view: stay
    assert layout.reveal(0.69, 0.3, 0.4) == pytest.approx(0.69 - 0.4 / 3)      # at the lower edge
    assert layout.reveal(0.1, 0.3, 0.4) == 0.0                        # above: the page starts here
    assert layout.reveal(0.9, 0.0, 0.3, margin=0.1) == pytest.approx(0.87)
    assert layout.reveal(0.5, None, 0.3) == pytest.approx(0.4)        # another page: no pan to keep
