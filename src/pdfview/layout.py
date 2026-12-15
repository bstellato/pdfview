"""Where the page goes on screen. Pure arithmetic, no terminal and no PDF."""
from dataclasses import dataclass

ZOOM_MIN, ZOOM_MAX = 0.25, 8.0


@dataclass(frozen=True)
class Layout:
    cols: int              # pane width in cells
    rows: int              # rows available to the page (the pane minus the status line)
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

    def clip(self, page_w, page_h):
        """The shown region in page points: x0, y0, x1, y1."""
        x0, y0 = self.ox * page_w, self.oy * page_h
        return x0, y0, x0 + self.view_w / self.full_w * page_w, y0 + self.view_h / self.full_h * page_h

    def scale(self, page_w, quality, max_pixels):
        """Render scale in pixels per point, capped so the image stays under max_pixels."""
        quality = min(quality, (max_pixels / (self.view_w * self.view_h)) ** 0.5)
        return self.full_w * quality / page_w

    def cell_to_page(self, col, row, page_w, page_h):
        """Center of a screen cell (1-based) as a point on the page, or None outside the page box."""
        u, v = (col - self.col0 + 0.5) / self.box_cols, (row - self.row0 + 0.5) / self.box_rows
        if not (0 <= u <= 1 and 0 <= v <= 1):
            return None
        return ((self.ox + u * self.view_w / self.full_w) * page_w,
                (self.oy + v * self.view_h / self.full_h) * page_h)

    def cell_size_on_page(self, page_w, page_h):
        """Width and height of one screen cell, in page points."""
        return (self.view_w / self.full_w * page_w / self.box_cols,
                self.view_h / self.full_h * page_h / self.box_rows)


def compute(cols, lines, cell, page_size, zoom=1.0, fit_width=False, ox=0.0, oy=0.0):
    """Lay out a page in a pane.

    cols, lines: pane size in cells, including the status line.
    cell: (height, width) of a cell in pixels. page_size: (width, height) in points.
    """
    rows = max(1, lines - 1)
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
                  max(0.0, min(ox, max_ox)), max(0.0, min(oy, max_oy)), max_ox, max_oy)


def clamp_zoom(zoom):
    return max(ZOOM_MIN, min(ZOOM_MAX, zoom))
