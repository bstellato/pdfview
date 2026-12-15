"""The PDF side: pages, rendering, links, and text, on top of PyMuPDF."""
import os
from dataclasses import dataclass

import pymupdf

HINT_KEYS = "asdfghjklqwertyuiopzxcvbnm"


@dataclass(frozen=True)
class Link:
    rect: tuple            # x0, y0, x1, y1 in page points, origin top left
    page: int | None       # target page, 1-based, for links inside the document
    top: float | None      # target height on that page, as a fraction from the top
    uri: str | None        # target for links that leave the document


def hint_labels(n):
    """n distinct labels of equal length, so no label is a prefix of another."""
    if n <= len(HINT_KEYS):
        return list(HINT_KEYS[:n])
    return [a + b for a in HINT_KEYS for b in HINT_KEYS][:n]


class Document:
    def __init__(self, path):
        self.path = path
        self.load()

    def load(self):
        self.doc = pymupdf.open(self.path)
        if self.doc.needs_pass:
            raise ValueError(f"{self.path} is password-protected")
        self.pages = len(self.doc)
        if not self.pages:
            raise ValueError(f"{self.path} has no pages")
        self.mtime = os.path.getmtime(self.path)
        self._flat = set()

    def changed(self):
        try:
            return os.path.getmtime(self.path) != self.mtime
        except OSError:
            return False

    def page(self, n):
        page = self.doc[n - 1]
        if n not in self._flat:          # bake rotation in, so all geometry is in one space
            page.remove_rotation()
            self._flat.add(n)
        return page

    def size(self, n):
        r = self.page(n).rect
        return r.width, r.height

    def links(self, n):
        page = self.page(n)
        out = []
        for item in page.get_links():
            r = item["from"]
            if item.get("uri"):
                out.append(Link((r.x0, r.y0, r.x1, r.y1), None, None, item["uri"]))
            elif item.get("page", -1) >= 0:
                target = item["page"] + 1
                to, top = item.get("to"), None
                if to is not None:
                    top = max(0.0, min(1.0, to.y / self.size(target)[1]))
                out.append(Link((r.x0, r.y0, r.x1, r.y1), target, top, None))
        out.sort(key=lambda k: (round(k.rect[1]), k.rect[0]))
        return out

    def link_at(self, n, x, y, slack=0.0):
        """The link under a point (page points), or the nearest one within slack."""
        best, best_d = None, None
        for link in self.links(n):
            x0, y0, x1, y1 = link.rect
            d = max(x0 - x, 0, x - x1) + max(y0 - y, 0, y - y1)
            if d <= slack and (best_d is None or d < best_d):
                best, best_d = link, d
        return best

    def text(self, n):
        return self.page(n).get_text()

    def text_layout(self, n):
        return self.page(n).get_text("text", sort=True)

    def find(self, query, start):
        """First page at or after start (wrapping) that contains query, or None."""
        for k in range(self.pages):
            n = (start - 1 + k) % self.pages + 1
            if self.page(n).search_for(query, quads=False):
                return n
        return None

    def render(self, n, scale, clip, colors=None, query="", hints=False):
        """PNG bytes of a page region.

        scale: pixels per page point. clip: x0, y0, x1, y1 in page points.
        colors: (paper, ink) RGB tuples to recolor white and black, or None.
        query: text whose matches are highlighted. hints: draw link labels.
        """
        page = self.page(n)
        clip_rect = pymupdf.Rect(*clip) & page.rect
        pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), clip=clip_rect, alpha=False)
        marks = []                                   # (rect in pixels, fill, opacity, label)

        def to_px(r):
            return pymupdf.Rect((r[0] - clip_rect.x0) * scale, (r[1] - clip_rect.y0) * scale,
                                (r[2] - clip_rect.x0) * scale, (r[3] - clip_rect.y0) * scale)

        if query:
            for r in page.search_for(query, quads=False):
                marks.append((to_px(r), (1, 0.85, 0.2), 0.4, None))
        if hints:
            links = self.links(n)
            for link, label in zip(links, hint_labels(len(links)), strict=True):
                marks.append((to_px(link.rect), (0.35, 0.6, 1), 0.18, label))
        if marks:
            pix = self._overlay(pix, marks, scale)
        if colors:
            paper, ink = colors
            pix.tint_with((ink[0] << 16) | (ink[1] << 8) | ink[2], (paper[0] << 16) | (paper[1] << 8) | paper[2])
        return pix.tobytes("png")

    @staticmethod
    def _overlay(pix, marks, scale):
        """Draw highlight boxes and hint labels on top of a rendered pixmap."""
        doc = pymupdf.open()
        page = doc.new_page(width=pix.width, height=pix.height)
        page.insert_image(page.rect, pixmap=pix)
        size = max(9.0, 7.5 * scale)
        for rect, fill, opacity, _ in marks:
            if not (rect & page.rect).is_empty:
                page.draw_rect(rect, color=None, fill=fill, fill_opacity=opacity)
        for rect, _, _, label in marks:
            if label is None or (rect & page.rect).is_empty:
                continue
            w = pymupdf.get_text_length(label, fontname="hebo", fontsize=size) + 0.5 * size
            x = max(0.0, rect.x0 - w)                 # left of the link, not over its text
            y = max(0.0, (rect.y0 + rect.y1) / 2 - 0.625 * size)
            box = pymupdf.Rect(x, y, x + w, y + 1.25 * size)
            page.draw_rect(box, color=(0.2, 0.2, 0.2), fill=(1, 0.85, 0.2), width=max(0.5, scale / 3))
            page.insert_text((box.x0 + 0.25 * size, box.y1 - 0.3 * size), label,
                             fontname="hebo", fontsize=size, color=(0, 0, 0))
        return page.get_pixmap(alpha=False)
