"""The table of contents as a list on the screen: moving, folding, filtering. Keys in, lines out; no I/O."""
from . import term
from .statusline import PALETTES, cells, fit, rgb

UP, DOWN = ("k", "\x1b[A"), ("j", "\x1b[B")
MAX_WIDTH = 90             # page numbers far to the right of the titles are hard to follow


def current(headings, page):
    """Index of the section a page belongs to: the first that starts on it, else the last that started before."""
    started = [(h.page, i) for i, h in enumerate(headings) if h.page and h.page <= page]
    if not started:
        return None
    last = max(p for p, _ in started)
    on_it = [i for p, i in started if p == last]
    return on_it[0] if last == page else on_it[-1]


class Contents:
    """headings is the outline in order; the cursor, the folds, and the rows are indices into it."""

    def __init__(self, headings):
        self.headings = headings
        self.cursor = self.top = 0       # selected heading; first row on screen
        self.folded = None               # headings whose children are hidden; None until first opened
        self.filter = None               # text being typed after /, or None

    # --- structure ----------------------------------------------------------
    def has_children(self, i):
        return i + 1 < len(self.headings) and self.headings[i + 1].level > self.headings[i].level

    def parent(self, i):
        return next((j for j in range(i - 1, -1, -1) if self.headings[j].level < self.headings[i].level), None)

    def reveal(self, i):
        """Unfold whatever hides heading i."""
        while (i := self.parent(i)) is not None:
            self.folded.discard(i)

    def rows(self):
        """The headings on the list: all that match the filter, or all that no fold hides."""
        if self.filter:
            words = self.filter.casefold().split()
            return [i for i, h in enumerate(self.headings) if all(w in h.title.casefold() for w in words)]
        out, hidden_below = [], None
        for i, h in enumerate(self.headings):
            if hidden_below is not None and h.level > hidden_below:
                continue
            hidden_below = h.level if i in self.folded else None
            out.append(i)
        return out

    # --- keys -----------------------------------------------------------------
    def open(self, here, height):
        """Show the list with heading `here` selected."""
        if self.folded is None:                       # a long outline starts folded, except around here
            long = len(self.headings) > height
            self.folded = {i for i in range(len(self.headings)) if long and self.has_children(i)}
        self.filter, self.cursor = None, here or 0
        self.reveal(self.cursor)
        self.top = self.rows().index(self.cursor) - height // 2

    def target(self):
        """The heading to jump to: the selected one, or the first below it when that has no page."""
        rows = self.rows()
        return next((h for h in self.headings[self.cursor:] if h.page), None) if self.cursor in rows else None

    def key(self, k, height):
        """Handle a key. Returns "close", a Heading to jump to, or None."""
        rows = self.rows()
        at = rows.index(self.cursor) if self.cursor in rows else 0
        step = {UP[1]: -1, DOWN[1]: 1, "\x1b[5~": -height, "\x1b[6~": height}.get(k)
        if step is None and self.filter is None:
            step = {UP[0]: -1, DOWN[0]: 1, " ": height, "g": -len(rows), "G": len(rows)}.get(k)
        if step is not None:
            if rows:
                self.cursor = rows[max(0, min(len(rows) - 1, at + step))]
        elif k in ("\r", "\n"):
            return self.target()
        elif self.filter is not None:
            self.type(k)
        elif k in ("q", "c", "\x1b", "\x03"):
            return "close"
        elif k == "/":
            self.filter = ""
        elif k in ("l", "\x1b[C"):
            if self.cursor in self.folded:
                self.folded.remove(self.cursor)
            elif self.has_children(self.cursor):
                self.cursor += 1
        elif k in ("h", "\x1b[D"):
            if self.has_children(self.cursor) and self.cursor not in self.folded:
                self.folded.add(self.cursor)
            elif self.parent(self.cursor) is not None:
                self.cursor = self.parent(self.cursor)
        return None

    def type(self, k):
        if k in ("\x1b", "\x03"):
            self.filter = None
        elif k in ("\x7f", "\x08"):
            self.filter = self.filter[:-1] if self.filter else None
        elif len(k) == 1 and k.isprintable():
            self.filter += k
        if not self.filter:
            self.reveal(self.cursor)                  # stay on it when the folds are back
        rows = self.rows()
        if rows and self.cursor not in rows:
            self.cursor = rows[0]

    def click(self, row):
        """The heading on a screen row (1-based), now selected, or None."""
        rows = self.rows()
        if not 0 <= self.top + row - 1 < len(rows):
            return None
        self.cursor = rows[self.top + row - 1]
        return self.target()

    def state(self):
        return self.cursor, self.filter, frozenset(self.folded or ())

    # --- drawing ------------------------------------------------------------------
    def lines(self, cols, height, here, dark):
        """The list as exactly `height` lines with colors, scrolled to the cursor. here: the section being read."""
        rows = self.rows()
        at = rows.index(self.cursor) if self.cursor in rows else 0
        margin = min(3, (height - 1) // 2)            # rows kept in view beyond the cursor
        self.top = max(0, min(max(at - height + 1 + margin, min(self.top, at - margin)), len(rows) - height))
        p = PALETTES["dark" if dark else "light"]
        deep = any(h.level > 1 for h in self.headings)
        out = [self.line(i, min(cols, MAX_WIDTH), p, i == self.cursor, i == here, deep)
               for i in rows[self.top:self.top + height]]
        if not rows:
            out = [term.foreground(rgb(p["base03"])) + fit("  no section matches", cols)]
        return out + [""] * (height - len(out))

    def line(self, i, width, p, selected, here, deep):
        """One row: cursor bar, indent, fold mark, title, page number at the right."""
        def fg(name):
            return term.foreground(rgb(p[name]))

        h = self.headings[i]
        fold = "" if self.filter or not deep else "▸ " if i in self.folded else "▾ " if self.has_children(i) else "  "
        number = fit(f" {h.page or ''} ", max(0, width - 2))
        room = max(0, width - 2 - len(number))
        title = fit("  " * min(h.level - 1, 8) + fold + h.title, room)
        top_level = deep and h.level == 1
        return "".join([
            term.background(rgb(p["base01"])) if selected else "",
            fg("base0D") + fit("▌ " if selected else "  ", width),
            "\x1b[1m" if selected or top_level else "",
            fg("base0D" if here else "base05" if selected or top_level or not deep else "base04"),
            title + " " * (room - cells(title)),
            "\x1b[22m" + fg("base0D" if here else "base03") + number])
