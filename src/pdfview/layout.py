"""Where the page goes on screen. Pure arithmetic, no terminal and no PDF.

A terminal places images on whole cells, and shows any part of one. So a page goes out as
pictures, and scrolling only names other parts of them. It is cut into bands, because
everything else waits while a picture is on its way. A band also has the first two rows of the
next one, or an empty margin at the edge of the page: two pictures can then always meet between
two rows of cells, and the upper one also covers the first row of the lower one. Where they meet,
the terminal then never shows what is behind them, even when it draws an edge a fraction of a
pixel short or shows a frame half done. They are wider than the pane, so going sideways sends
nothing either."""
import math
from dataclasses import dataclass

ZOOM_MIN, ZOOM_MAX = 0.25, 8.0
BAND_ROWS = 10
BAND_WIDTH = 3             # at most this many times what the pane shows
# A glide lasts this many times the usual time between two scroll steps, within these bounds in seconds.
GLIDE_RATIO, GLIDE_MIN, GLIDE_MAX = 3.0, 0.1, 0.25
KICK = 3.0                 # a glide from rest starts at this many times its mean speed, and slows down
KICK_MIN = 0.5             # and one that follows another at least at half of it


@dataclass(frozen=True)
class Band:
    """One picture of a page, from start to end in display pixels from its top. See Layout.across for its width."""
    start: int
    end: int
    above: int             # empty pixels above the page, part of the picture
    below: int


@dataclass(frozen=True)
class Slice:
    """Some rows of the pane and what they show: the part of a band that starts `skip` pixels down."""
    band: int
    row: int               # 1-based
    rows: int
    skip: int
    over: int = 0          # rows of the next slice that its picture covers too: 1 where another band follows


@dataclass(frozen=True)
class Layout:
    cols: int              # pane width in cells
    rows: int              # rows available to the page (see page_rows)
    col0: int              # top-left cell of the page box, 1-based
    row0: int
    box_cols: int          # page box size in cells
    box_rows: int
    full_w: float          # the whole page at this zoom, in display pixels
    full_h: float
    view_w: float          # the part of it that is shown, in display pixels
    view_h: float
    ox: float              # pan, as a fraction of the whole page (clamped)
    oy: float
    max_ox: float
    max_oy: float
    cell_w: int            # a cell in display pixels
    cell_h: int
    shift: int = 0         # display pixels the whole box is moved down, between two pages

    @property
    def width(self):
        """The whole page in whole display pixels. One that fits is stretched to its box, by under a cell:
        its picture then has exactly the pixels of its cells, and nothing is resampled."""
        return max(self.box_cols * self.cell_w, round(self.full_w) if self.max_ox > 1e-9 else 0)

    @property
    def height(self):
        return max(self.box_rows * self.cell_h, round(self.full_h) if self.max_oy > 1e-9 else 0)

    @property
    def top(self):
        """Where the top of the page is, in display pixels from the top of the pane. Negative: above it."""
        hidden = min(round(self.oy * self.height), self.height - self.box_rows * self.cell_h)
        return (self.row0 - 1) * self.cell_h - hidden + self.shift

    @property
    def left(self):
        """Where the pane starts on the page, in display pixels from the left edge of the page."""
        return min(round(self.ox * self.width), self.width - self.box_cols * self.cell_w)

    @property
    def across(self):
        """The part of the page's width that its pictures have: (start, width) in display pixels.

        All of it, or for a very wide page a part, which changes once for every pane of way."""
        pane = self.box_cols * self.cell_w
        width = min(self.width, BAND_WIDTH * pane)
        return max(0, min(round(self.left / pane - 1) * pane, self.width - width)), width

    def bands(self):
        """The pictures this page is cut into, from its top."""
        row, size = self.cell_h, BAND_ROWS * self.cell_h
        count = max(1, round(self.height / size))
        return [Band(0 if k == 0 else k * size, self.height if k == count - 1 else (k + 1) * size + 2 * row,
                     row if k == 0 else 0, row if k == count - 1 else 0) for k in range(count)]

    def slices(self):
        """What the pane shows of this page."""
        bands, row, top, out = self.bands(), self.cell_h, self.top, []
        r = max(0, top // row)
        end = min(self.rows, math.ceil((top + self.height) / row))
        while r < end:
            y = r * row - top                         # this row on the page; negative in the margin above it
            k = max(0, min(len(bands) - 1, y // (BAND_ROWS * row)))
            band = bands[k]
            stop = end if k == len(bands) - 1 else min(end, math.ceil((bands[k + 1].start + top) / row))
            out.append(Slice(k, r + 1, stop - r, y - band.start + band.above, int(stop < end)))
            r = stop
        return out

    def clip(self, band, page_w, page_h):
        """The part of the page in a band, in page points: x0, y0, x1, y1."""
        x0, width = self.across
        return (x0 / self.width * page_w, band.start / self.height * page_h,
                (x0 + width) / self.width * page_w, band.end / self.height * page_h)

    def quality(self, band, wanted, max_pixels):
        """Image pixels per display pixel: as wanted, or less for a very large picture."""
        return min(wanted, (max_pixels / (self.across[1] * (band.end - band.start))) ** 0.5)

    def scale(self, page_w, page_h, quality):
        """Image pixels per point, across and down. The two differ by under one cell over the page."""
        return self.width * quality / page_w, self.height * quality / page_h

    def cell_to_page(self, col, row, page_w, page_h):
        """Center of a screen cell (1-based) as a point on the page, or None outside the page box."""
        return self.to_page(col - 0.5, row - 0.5, page_w, page_h)

    def to_page(self, x, y, page_w, page_h):
        """A place in the pane, in cells from its top left corner, as a point on the page, or None outside it."""
        u, v = self._in_box(x, y)
        if not (0 <= u <= 1 and 0 <= v <= 1 and 0 <= y <= self.rows):
            return None
        return self._on_page(u, v, page_w, page_h)

    def nearest(self, x, y, page_w, page_h):
        """The same, or for a place outside the page box the closest point in it; and how many rows away that is."""
        u, v = self._in_box(x, max(0, min(y, self.rows)))
        v_in = max(0.0, min(v, 1.0))
        return self._on_page(max(0.0, min(u, 1.0)), v_in, page_w, page_h), abs(v - v_in) * self.box_rows

    def _in_box(self, x, y):
        return (x - self.col0 + 1) / self.box_cols, (y - self.shift / self.cell_h - self.row0 + 1) / self.box_rows

    def _on_page(self, u, v, page_w, page_h):
        return ((self.ox + u * self.view_w / self.full_w) * page_w,
                (self.oy + v * self.view_h / self.full_h) * page_h)

    def cells_near(self, rect, page_w, page_h):
        """The screen cells on and just around a rectangle of the page, as (col, row)."""
        def span(a, b, size, offset, part, first, count, last):
            lo, hi = (first + (v / size - offset) / part * count for v in (a, b))
            return range(max(1, math.floor(lo) - 1), min(last, math.floor(hi) + 1) + 1)

        cols = span(rect[0], rect[2], page_w, self.ox, self.view_w / self.full_w, self.col0, self.box_cols, self.cols)
        rows = span(rect[1], rect[3], page_h, self.oy, self.view_h / self.full_h,
                    self.row0 + self.shift / self.cell_h, self.box_rows, self.rows)
        return [(col, row) for row in rows for col in cols]

    def cell_size_on_page(self, page_w, page_h):
        """Width and height of one screen cell, in page points."""
        return (self.view_w / self.full_w * page_w / self.box_cols,
                self.view_h / self.full_h * page_h / self.box_rows)


class Glide:
    """How the screen follows a scroll: the lag, in pixels from the view to what the screen shows, over time.

    Each scroll step starts a curve from the lag and speed of the moment to rest at the view. It lasts a few
    times the usual time between two steps, so the next one comes before it slows down: a steady swipe moves
    at a steady speed, and the screen stops soon after the last step. Firefox scrolls the same way."""

    def __init__(self):
        self.start, self.began, self.length, self.kick = 0.0, 0.0, GLIDE_MAX, 0.0
        self.gap, self.last = None, -math.inf      # the usual time between two steps, and when the last came
        self.speed_before = 0.0                    # the speed when the steps of the last read began

    def lag(self, now):
        """Where the curve is. Its shape: 1 - e(s) with e(s) = k s + (3 - 2k) s^2 + (k - 2) s^3, for k the kick."""
        s, k = max(0.0, min(1.0, (now - self.began) / self.length)), self.kick
        return self.start * (1 - s * (k + s * (3 - 2 * k + s * (k - 2))))

    def speed(self, now):
        """How fast the lag changes, in pixels per second."""
        s, k = (now - self.began) / self.length, self.kick
        return -self.start * (1 - s) * (k + (6 - 3 * k) * s) / self.length if 0 <= s < 1 else 0.0

    def step(self, now, way):
        """The view moved `way` pixels down. Steps in the same read of the terminal count as one."""
        lag, gap = self.lag(now), now - self.last
        if gap > 0.001:
            self.speed_before = self.speed(now)
            self.gap = None if gap > GLIDE_MAX else gap if self.gap is None else self.gap + 0.2 * (gap - self.gap)
            self.length = GLIDE_MAX if self.gap is None else max(GLIDE_MIN, min(GLIDE_MAX, GLIDE_RATIO * self.gap))
        self.last, self.began, self.start = now, now, lag - way
        # Keep the speed of the moment. Between 0 and 3 the curve never goes past the view and back.
        keep = -self.speed_before * self.length / self.start if self.start else 0.0
        self.kick = max(KICK_MIN, min(3.0, keep)) if self.speed_before else KICK

    def stop(self):
        self.start = 0.0


def page_rows(lines):
    """The rows of a pane left for the page: the last two are the bar and the message row, as in Neovim."""
    return max(1, lines - 2)


def compute(cols, lines, cell, page_size, zoom=1.0, fit_width=False, ox=0.0, oy=0.0, shift=0):
    """Lay out a page in a pane.

    cols, lines: pane size in cells, including the bar and the message row.
    cell: (height, width) of a cell in pixels. page_size: (width, height) in points.
    shift: pixels to move the page down, see Layout.
    """
    rows = page_rows(lines)
    cols = max(1, cols)
    ch, cw = cell
    pane_w, pane_h = cols * cw, rows * ch
    aspect = page_size[0] / page_size[1]
    fit_w = pane_w if fit_width else min(pane_w, pane_h * aspect)
    full_w = fit_w * zoom
    full_h = full_w / aspect
    view_w, view_h = min(pane_w, full_w), min(pane_h, full_h)
    max_ox, max_oy = max(0.0, 1 - view_w / full_w), max(0.0, 1 - view_h / full_h)
    box_cols = max(1, min(cols, round(view_w / cw)))
    box_rows = max(1, min(rows, round(view_h / ch)))
    return Layout(cols, rows, (cols - box_cols) // 2 + 1, (rows - box_rows) // 2 + 1, box_cols, box_rows,
                  full_w, full_h, view_w, view_h,
                  max(0.0, min(ox, max_ox)), max(0.0, min(oy, max_oy)), max_ox, max_oy, cw, ch, shift)


def reveal(at, pan, shown, margin=1 / 3):
    """The pan that brings a spot on the page into view, with some of the page before it.

    at: the spot, pan: the pan now (None: any will do), shown: the visible part; all fractions of
    the page. A spot that is well in view stays where it is."""
    if pan is not None and pan <= at <= pan + 0.8 * shown:
        return pan
    return max(0.0, at - margin * shown)


def clamp_zoom(zoom):
    return max(ZOOM_MIN, min(ZOOM_MAX, zoom))
