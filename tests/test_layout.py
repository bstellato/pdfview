import pytest

from pdfview import layout

CELL = (20, 10)            # height, width in pixels
A4 = (600, 800)            # points; aspect 3:4


def lay(cols=120, lines=42, page=A4, **kw):
    return layout.compute(cols, lines, CELL, page, **kw)


def test_fit_page_in_a_wide_pane_is_limited_by_height():
    v = lay()
    assert (v.rows, v.box_rows, v.box_cols) == (40, 40, 60)       # 800 px tall -> 600 px wide
    assert (v.col0, v.row0) == (31, 1)                            # centered
    assert (v.full_w, v.full_h) == (600, 800) and (v.max_ox, v.max_oy) == (0, 0)


def test_fit_page_in_a_tall_pane_is_limited_by_width():
    v = lay(cols=30, lines=82)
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


def shown_part(v, page):
    """The region of the page in the pane, in points."""
    x0, x1 = (x / v.width * page[0] for x in (v.left, v.left + v.box_cols * v.cell_w))
    first, last = max(0, -v.top), min(v.height, v.rows * v.cell_h - v.top)
    return x0, first / v.height * page[1], x1, last / v.height * page[1]


def test_the_shown_region_in_points():
    assert shown_part(lay(), A4) == pytest.approx((0, 0, 600, 800))
    assert shown_part(lay(zoom=4.0, ox=0.5, oy=0.75), A4) == pytest.approx((300, 600, 600, 800))


def test_scale_and_the_pixel_cap():
    v = lay()
    assert v.scale(*A4, 2.0) == pytest.approx((2.0, 2.0))                   # 600 px shown at 2x
    band = v.bands()[0]
    assert v.quality(band, 2.0, 10_000_000) == 2.0
    assert v.quality(band, 2.0, 600 * 240) == pytest.approx(1.0, rel=0.03)  # capped


VIEWS = [{}, {"zoom": 1.3}, {"zoom": 4.0, "ox": 0.2, "oy": 0.6}, {"fit_width": True}, {"fit_width": True, "oy": 0.21},
         {"zoom": 0.5}, {"shift": 7}, {"shift": -333}, {"shift": 500}, {"fit_width": True, "oy": 1.0, "shift": -90}]


@pytest.mark.parametrize("kw", VIEWS)
@pytest.mark.parametrize("cell", [(20, 10), (41, 18), (33, 15)])
@pytest.mark.parametrize("page", [(612, 792), (960, 540), (300, 1500)])
def test_slices_show_every_row_of_the_page_once(kw, cell, page):
    v = layout.compute(97, 40, cell, page, **kw)
    bands, ch, row = v.bands(), cell[0], None
    assert bands[0].start == 0 and bands[-1].end == v.height
    assert all(a.end == b.start + 2 * ch for a, b in zip(bands, bands[1:], strict=False))     # two rows in common
    for s, after in zip(v.slices(), [*v.slices()[1:], None], strict=True):
        assert s.rows >= 1 and (row is None or s.row == row)              # without a gap or an overlap
        assert s.over == (after is not None)                              # its picture covers a row of the next
        band = bands[s.band]
        picture = band.above + band.end - band.start + band.below
        assert 0 <= s.skip and s.skip + (s.rows + s.over) * ch <= picture  # only what the picture has
        assert (s.row - 1) * ch - v.top == band.start - band.above + s.skip      # at its place on the page
        row = s.row + s.rows
    if v.slices():
        first = v.slices()[0].row
        assert first == max(1, v.top // ch + 1) and 0 <= (row - 1) * ch - min(v.top + v.height, v.rows * ch) < ch
    else:
        assert v.top >= v.rows * ch or v.top + v.height <= 0


@pytest.mark.parametrize("kw", [{}, {"zoom": 1.3}, {"zoom": 4.0, "ox": 0.2, "oy": 0.6}, {"fit_width": True}])
@pytest.mark.parametrize("cell", [(20, 10), (41, 18), (33, 15)])
def test_pictures_have_exactly_the_pixels_of_their_cells(kw, cell):
    """At quality 1 the terminal then shows them pixel for pixel."""
    page = (612, 792)
    v = layout.compute(97, 40, cell, page, **kw)
    sx, sy = v.scale(*page, 1.0)
    for band in v.bands():
        x0, y0, x1, y1 = v.clip(band, *page)
        assert (x0 * sx, (x1 - x0) * sx) == pytest.approx(v.across)
        assert (y0 * sy, y1 * sy) == pytest.approx((band.start, band.end))
    assert sx == pytest.approx(sy, rel=0.02)                                # the page keeps its shape


@pytest.mark.parametrize("kw", [{}, {"zoom": 2.0, "oy": 0.3}, {"zoom": 4.0, "ox": 0.2, "oy": 0.6},
                                {"fit_width": True, "oy": 0.5}, {"zoom": 0.5}])
def test_cell_to_page_matches_what_is_shown(kw):
    v = lay(**kw)
    x0, y0, x1, y1 = shown_part(v, A4)
    first = v.cell_to_page(v.col0, v.row0, *A4)
    last = v.cell_to_page(v.col0 + v.box_cols - 1, v.row0 + v.box_rows - 1, *A4)
    cw, ch = v.cell_size_on_page(*A4)
    assert first == pytest.approx((x0 + cw / 2, y0 + ch / 2))
    assert last == pytest.approx((x1 - cw / 2, y1 - ch / 2))


@pytest.mark.parametrize("zoom", [1.0, 1.3, 2.9, 3.1, 8.0])
def test_pictures_are_wider_than_the_pane(zoom):
    starts = []
    for ox in range(1001):
        v = lay(fit_width=True, zoom=zoom, ox=ox / 1000)
        start, width = v.across
        assert 0 <= start <= v.left and v.left + v.box_cols * v.cell_w <= start + width <= v.width
        assert width == min(v.width, layout.BAND_WIDTH * v.box_cols * v.cell_w)
        starts.append(start)
    assert len(set(starts)) <= max(1, zoom - 1)                             # they rarely change


def test_a_shifted_page():
    v = lay(shift=200)                                                      # ten rows further down
    assert v.cell_to_page(40, 10, *A4) is None and v.cell_to_page(40, 11, *A4) == lay().cell_to_page(40, 1, *A4)
    assert v.to_page(40, 40.5, *A4) is None                                 # below the pane
    rows = {row for _, row in v.cells_near((100, 590, 200, 900), *A4)}
    assert rows == {39, 40}


def test_cell_to_page_outside_the_box():
    v = lay()
    assert v.cell_to_page(v.col0 - 1, 5, *A4) is None
    assert v.cell_to_page(v.col0 + v.box_cols + 1, 5, *A4) is None
    assert v.cell_to_page(40, v.row0 + v.box_rows + 1, *A4) is None


@pytest.mark.parametrize("cols,lines", [(1, 1), (1, 2), (2, 2), (3, 50), (300, 2)])
def test_tiny_panes_do_not_break(cols, lines):
    v = lay(cols=cols, lines=lines, zoom=3.0, ox=0.4, oy=0.4)
    assert 1 <= v.box_cols <= max(1, cols) and 1 <= v.box_rows <= max(1, lines - 2)
    assert v.col0 >= 1 and v.row0 >= 1
    x0, y0, x1, y1 = v.clip(v.bands()[0], *A4)
    assert x0 <= x1 and y0 <= y1 and v.slices()


def test_clamp_zoom():
    assert layout.clamp_zoom(0.01) == layout.ZOOM_MIN and layout.clamp_zoom(99) == layout.ZOOM_MAX
    assert layout.clamp_zoom(1.5) == 1.5


def test_reveal():
    assert layout.reveal(0.5, 0.3, 0.4) == 0.3                        # in view: stay
    assert layout.reveal(0.69, 0.3, 0.4) == pytest.approx(0.69 - 0.4 / 3)      # at the lower edge
    assert layout.reveal(0.1, 0.3, 0.4) == 0.0                        # above: the page starts here
    assert layout.reveal(0.9, 0.0, 0.3, margin=0.1) == pytest.approx(0.87)
    assert layout.reveal(0.5, None, 0.3) == pytest.approx(0.4)        # another page: no pan to keep


def test_nearest_is_to_page_inside_the_box_and_its_edge_outside():
    v = lay()                                         # columns 31 to 90, all 40 rows
    assert v.nearest(45, 10, *A4) == (v.to_page(45, 10, *A4), 0)
    assert v.nearest(2, 10, *A4)[0] == pytest.approx((0, 200))
    assert v.nearest(110, 99, *A4)[0] == pytest.approx((600, 800))
    moved = lay(shift=200)                            # the page starts 10 rows down, below another one
    assert moved.nearest(45, 4, *A4) == (pytest.approx((150, 0)), pytest.approx(6))


# --- glide ------------------------------------------------------------------
def test_a_glide_from_rest_starts_fast_and_ends_at_rest_on_the_view():
    glide = layout.Glide()
    glide.step(10.0, 100)
    lags = [glide.lag(10.0 + t / 100) for t in range(30)]
    assert lags[0] == -100 and lags == sorted(lags) and glide.lag(10.0 + layout.GLIDE_MAX) == 0
    assert glide.speed(10.0) == pytest.approx(layout.KICK * 100 / layout.GLIDE_MAX)
    assert glide.speed(10.0 + layout.GLIDE_MAX) == 0 and glide.lag(99.0) == 0


def test_a_step_keeps_the_speed_of_the_glide_and_never_goes_past_the_view():
    glide, now = layout.Glide(), 0.0
    for gap in (0.05, 0.05, 0.08, 0.03, 0.12, 0.06):
        before = glide.speed(now)
        glide.step(now, 60)
        if before:
            assert glide.speed(now) == pytest.approx(before) or glide.kick in (layout.KICK_MIN, 3.0)
        assert all(glide.lag(now + t / 1000) <= 0 for t in range(400))
        now += gap


def test_a_glide_lasts_a_few_times_the_gap_between_steps():
    glide = layout.Glide()
    for k in range(10):
        glide.step(k * 0.05, 60)
    assert glide.length == pytest.approx(layout.GLIDE_RATIO * 0.05)
    glide.step(5.0, 60)                               # a new swipe
    assert glide.length == layout.GLIDE_MAX
    for _ in range(7):
        glide.step(5.0, 60)                           # the same read: one step, as fast at first
    assert glide.length == layout.GLIDE_MAX and glide.kick == layout.KICK and glide.lag(5.0) == -480
    glide.stop()
    assert glide.lag(5.01) == 0


def test_steps_in_one_read_glide_as_one_step():
    one, many = layout.Glide(), layout.Glide()
    for glide, steps in ((one, [180]), (many, [60, 60, 60])):
        glide.step(1.0, 60)
        for way in steps:
            glide.step(1.08, way)                     # in the middle of a glide
    assert many.speed(1.08) == pytest.approx(one.speed(1.08))
    assert [many.lag(1.1), many.kick] == pytest.approx([one.lag(1.1), one.kick])
