"""Where the page goes on screen. Pure arithmetic, no terminal and no PDF."""
from dataclasses import dataclass

ZOOM_MIN, ZOOM_MAX = 0.25, 8.0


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
    cell_w: float          # a cell in display pixels
    cell_h: float

    def clip(self, page_w, page_h):
        """The shown region in page points: x0, y0, x1, y1."""
        x0, y0 = self.ox * page_w, self.oy * page_h
        return x0, y0, x0 + self.view_w / self.full_w * page_w, y0 + self.view_h / self.full_h * page_h

    def scale(self, page_w, page_h, quality, max_pixels):
        """Pixels per point, across and down, for an image of `quality` pixels per display pixel.

        The two differ by under one cell over the page: the image then has exactly the
        pixels of its box, and at quality 1 the terminal shows it without resampling."""
        w, h = self.box_cols * self.cell_w, self.box_rows * self.cell_h
        quality = min(quality, (max_pixels / (w * h)) ** 0.5)
        x0, y0, x1, y1 = self.clip(page_w, page_h)
        return w * quality / (x1 - x0), h * quality / (y1 - y0)

    def cell_to_page(self, col, row, page_w, page_h):
        """Center of a screen cell (1-based) as a point on the page, or None outside the page box."""
        return self.to_page(col - 0.5, row - 0.5, page_w, page_h)

    def to_page(self, x, y, page_w, page_h):
        """A place in the pane, in cells from its top left corner, as a point on the page, or None outside it."""
        u, v = (x - self.col0 + 1) / self.box_cols, (y - self.row0 + 1) / self.box_rows
        if not (0 <= u <= 1 and 0 <= v <= 1):
            return None
        return ((self.ox + u * self.view_w / self.full_w) * page_w,
                (self.oy + v * self.view_h / self.full_h) * page_h)

    def cells_near(self, rect, page_w, page_h):
        """The screen cells on and just around a rectangle of the page, as (col, row)."""
        def span(a, b, size, offset, part, first, count):
            lo, hi = ((v / size - offset) / part * count for v in (a, b))
            return range(first + max(0, int(lo) - 1), first + min(count, int(hi) + 2))

        cols = span(rect[0], rect[2], page_w, self.ox, self.view_w / self.full_w, self.col0, self.box_cols)
        rows = span(rect[1], rect[3], page_h, self.oy, self.view_h / self.full_h, self.row0, self.box_rows)
        return [(col, row) for row in rows for col in cols]

    def cell_size_on_page(self, page_w, page_h):
        """Width and height of one screen cell, in page points."""
        return (self.view_w / self.full_w * page_w / self.box_cols,
                self.view_h / self.full_h * page_h / self.box_rows)


def page_rows(lines):
    """The rows of a pane left for the page: the last two are the bar and the message row, as in Neovim."""
    return max(1, lines - 2)


def compute(cols, lines, cell, page_size, zoom=1.0, fit_width=False, ox=0.0, oy=0.0):
    """Lay out a page in a pane.

    cols, lines: pane size in cells, including the bar and the message row.
    cell: (height, width) of a cell in pixels. page_size: (width, height) in points.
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
                  max(0.0, min(ox, max_ox)), max(0.0, min(oy, max_oy)), max_ox, max_oy, cw, ch)


def reveal(at, pan, shown, margin=1 / 3):
    """The pan that brings a spot on the page into view, with some of the page before it.

    at: the spot, pan: the pan now (None: any will do), shown: the visible part; all fractions of
    the page. A spot that is well in view stays where it is."""
    if pan is not None and pan <= at <= pan + 0.8 * shown:
        return pan
    return max(0.0, at - margin * shown)


def clamp_zoom(zoom):
    return max(ZOOM_MIN, min(ZOOM_MAX, zoom))
