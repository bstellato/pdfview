"""The PDF side: pages, rendering, links, outline, and text, on top of PDFium.

All geometry handed out by this module is in *view space*: points, origin at
the top left, the page as it is displayed (rotation applied). PDFium itself
works in page space (origin bottom left, unrotated); the conversion lives here.
"""
import ctypes
import io
import math
import os
import re
import struct
import zlib
from dataclasses import dataclass, field

import pypdfium2 as pdfium
import pypdfium2.raw as raw
from PIL import Image, ImageChops, ImageDraw, ImageFont

HINT_KEYS = "asdfghjklqwertyuiopzxcvbnm"
HIGHLIGHT, HIGHLIGHT_DARK = (191, 217, 252), (28, 64, 115)     # light blue, and its match on a dark page
TINT = (0, 104, 243, 64)     # red, green, blue, opacity: white paper under it looks like HIGHLIGHT, and ink stays dark
LABEL = (255, 217, 51)
LINK_TINT = (89, 153, 255)
OPEN_PAGES = 3               # PDFium keeps the decoded images of an open page: 25 MB for one color scan
_HYPHEN = re.compile(r"(?<=[^\W\d_])\x02(?=[^\W\d_])")      # how PDFium reports a word hyphenated at a line end
_NAMELESS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")   # symbols whose font does not say what they are


@dataclass(frozen=True)
class Link:
    rect: tuple            # x0, y0, x1, y1 in view space
    page: int | None       # target page, 1-based, for links inside the document
    top: float | None      # target height on that page, as a fraction from the top
    uri: str | None        # target for links that leave the document

    def distance(self, x, y):
        """How far a point is from the link: 0 inside it."""
        x0, y0, x1, y1 = self.rect
        return max(x0 - x, 0, x - x1) + max(y0 - y, 0, y - y1)


@dataclass(frozen=True)
class Heading:
    level: int             # 1 for top-level entries
    title: str             # one line of printable text
    page: int | None       # 1-based; None when the entry has no page target
    dest: object = field(default=None, repr=False, compare=False)      # for Document.heading_top


@dataclass(frozen=True)
class Line:
    """Characters of a page that follow each other from left to right."""
    chars: tuple           # (index, x0, x1) of each one that shows
    box: tuple             # around them, in view space
    reach: tuple           # x0, x1 of the column it is in, as far as the lines next to it tell

    @property
    def end(self):
        return self.chars[-1][0] + 1

    def distance(self, x, y):
        """How far a point is from the line; then, to choose between equals, from its text and its middle.

        Up and down count double: beside a short line, that line is meant and not the long one above it."""
        x0, y0, x1, y1 = self.box
        return (math.hypot(max(self.reach[0] - x, 0, x - self.reach[1]), 2 * max(y0 - y, 0, y - y1)),
                max(x0 - x, 0, x - x1), abs((y0 + y1) / 2 - y))

    def caret(self, x):
        """The gap between two characters nearest to x, as the index of the second one.

        A space does not show, so it has two: one behind the word before it, and one in front of the next word."""
        after, right = None, -math.inf                # the gap behind the character before, and where that ends
        for i, x0, x1 in self.chars:
            if x < (x0 + x1) / 2:
                return after if after is not None and x - right < x0 - x else i
            after, right = i + 1, x1
        return self.end


def in_lines(chars):
    """Characters (index, box), in the order of the text, as a list of Lines."""
    runs = []
    for i, (x0, y0, x1, y1) in chars:
        if runs:
            run, (left, top, right, bottom) = runs[-1]
            size = max(bottom - top, y1 - y0)
            if y0 < bottom and y1 > top and run[-1][1] - size / 2 < x0 < right + 2 * size:
                run.append((i, x0, x1))
                runs[-1][1] = min(left, x0), min(top, y0), max(right, x1), max(bottom, y1)
                continue
        runs.append([[(i, x0, x1)], (x0, y0, x1, y1)])
    out = []
    for k, (run, box) in enumerate(runs):
        near = [b for _, b in runs[max(0, k - 1):k + 2]          # above and below it in the same column
                if b[0] < box[2] and b[2] > box[0] and max(b[1] - box[3], box[1] - b[3]) < 2.5 * (box[3] - box[1])]
        out.append(Line(tuple(run), box, (min(b[0] for b in near), max(b[2] for b in near))))
    return out


def hint_labels(n):
    """n distinct labels of equal length, so no label is a prefix of another."""
    if n <= len(HINT_KEYS):
        return list(HINT_KEYS[:n])
    return [a + b for a in HINT_KEYS for b in HINT_KEYS][:n]


def readable(text):
    """PDFium's text without control characters: less would show them as ^B."""
    return _NAMELESS.sub("\ufffd", _HYPHEN.sub("", text))


def is_gray(image):
    """True when an RGB image has no color in it, so one channel carries everything."""
    r, g, b = image.split()
    return ImageChops.difference(r, g).getbbox() is None and ImageChops.difference(g, b).getbbox() is None


def png_encode(image):
    """A Pillow RGB or L image as PNG bytes. Plain zlib: as small as Pillow's encoder here, and faster."""
    w, h = image.size
    channels = len(image.getbands())
    pixels, stride = image.tobytes(), w * channels
    raw_rows = b"".join(b"\x00" + pixels[i:i + stride] for i in range(0, len(pixels), stride))

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    header = struct.pack(">IIBBBBB", w, h, 8, 2 if channels == 3 else 0, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
            + chunk(b"IDAT", zlib.compress(raw_rows, 3)) + chunk(b"IEND", b""))


def png_size(png):
    """Width and height of a PNG, from its header."""
    return struct.unpack(">II", png[16:24])


def gray_shades(image):
    """A gray image in 15 even shades, and room for one more: half the bytes, and the same to the eye on text.

    The paper, its most common gray, keeps its exact shade: next to a sharp picture, any other would show an edge."""
    gray = image.convert("L")
    counts = gray.histogram()
    paper = counts.index(max(counts))
    shades = [round(k * 255 / 14) for k in range(15)]
    shades[round(paper * 14 / 255)] = paper
    nearest = [min(range(15), key=lambda k: abs(shades[k] - v)) for v in range(256)]
    out = Image.frombytes("P", gray.size, gray.point(nearest).tobytes())
    out.putpalette([shade for shade in shades for _ in range(3)])
    return out


def few_colors(image):
    """An image in 15 colors, and room for one more: a third of the bytes, for a page that is only passing by."""
    # This method keeps the paper's exact color; the faster octree shifts it, and the page would flicker.
    return image.quantize(15, method=Image.Quantize.MAXCOVERAGE, dither=Image.Dither.NONE)


def with_margin(image, above, below, color):
    """Add empty rows around an image. One in few colors gets this one too; a gray one gets a gray as bright as it."""
    size, palette = (image.width, above + image.height + below), None
    if image.mode == "P":
        palette = (image.getpalette() + [0] * 45)[:45] + list(color)
        color = 15
    else:
        color = Image.new("RGB", (1, 1), color).convert(image.mode).getpixel((0, 0))
    out = Image.new(image.mode, size, color)
    out.paste(image, (0, above))
    if palette:
        out.putpalette(palette)
    return out


def with_space(rect):
    """PDFium's boxes hug the letters, so little color would show without a margin."""
    x0, y0, x1, y1 = rect
    return x0 - 1, y0 - 1.5, x1 + 1, y1 + 1.5


def tint(rects, scale, clip, margin):
    """A see-through PNG that colors these rectangles of the page. It goes over the picture that
    Document.render makes with the same scale, clip, and margin, and has the same size. About 1 KB."""
    (sx, sy), (x0, y0, x1, y1), (above, below) = scale, clip, margin
    image = Image.new("P", (max(1, round((x1 - x0) * sx)), above + max(1, round((y1 - y0) * sy)) + below))
    image.putpalette([0, 0, 0, *TINT[:3]])
    draw = ImageDraw.Draw(image)
    across, down = round(x0 * sx), round(y0 * sy) - above     # rounded like this, pictures that meet agree
    for r in rects:
        left, top, right, bottom = round(r[0] * sx), round(r[1] * sy), round(r[2] * sx), round(r[3] * sy)
        if left < right and top < bottom:
            draw.rectangle((left - across, top - down, right - across - 1, bottom - down - 1), fill=1)
    out = io.BytesIO()
    image.save(out, "PNG", bits=1, transparency=bytes([0, TINT[3]]))
    return out.getvalue()


class Document:
    def __init__(self, path, password=None):
        self.path, self.password = path, password
        self.pdf = None
        self.load()

    def load(self):
        """Open the file, or reopen it after a change. On failure the document already open stays in use."""
        try:
            mtime = os.path.getmtime(self.path)
            # Read it whole: PDFium reads lazily, and a file rewritten underneath an open
            # document (a LaTeX rebuild) would otherwise fail on the next page turn.
            with open(self.path, "rb") as f:
                data = f.read()
            pdf = pdfium.PdfDocument(data, password=self.password)
        except pdfium.PdfiumError as e:
            if "password" in str(e).lower():
                raise ValueError(f"{self.path} is password-protected") from e
            raise ValueError(f"cannot open {self.path}: not a readable PDF") from e
        except FileNotFoundError as e:
            raise ValueError(f"no such file: {self.path}") from e
        except OSError as e:
            raise ValueError(f"cannot read {self.path}: {e.strerror}") from e
        if not len(pdf):
            pdf.close()
            raise ValueError(f"{self.path} has no pages")
        self.close()
        self.pdf, self.pages, self.mtime = pdf, len(pdf), mtime
        self._pages, self._text = {}, {}               # open in PDFium, the one used last at the end
        self._sizes, self._links, self._lines, self._outline = {}, {}, {}, None
        self._papers = {}                              # colors -> {page: the color of its paper}

    def paper(self, n, colors=None):
        """The color of page n's paper, from a picture drawn of it or of the nearest page drawn so far."""
        known = self._papers.get(colors)
        if not known:
            return colors[0] if colors else (255, 255, 255)
        return known[min(known, key=lambda k: abs(k - n))]

    def close(self):
        if self.pdf is not None:
            for cache in (self._text, self._pages):
                for obj in cache.values():
                    obj.close()
            self.pdf.close()
            self.pdf = None

    def changed(self):
        try:
            return os.path.getmtime(self.path) != self.mtime
        except OSError:
            return False

    # --- pages and geometry -------------------------------------------------
    def page(self, n):
        self._pages[n] = self._pages.pop(n) if n in self._pages else self.pdf[n - 1]
        return self._pages[n]

    def close_idle_pages(self):
        """Close all pages but the last few used. Only for when no page is being read: PDFium's handles die with it."""
        for n in list(self._pages)[:-OPEN_PAGES]:
            if n in self._text:
                self._text.pop(n).close()
            self._pages.pop(n).close()

    def textpage(self, n):
        if n not in self._text:
            self._text[n] = self.page(n).get_textpage()
        return self._text[n]

    def size(self, n):
        """Width and height of the page as displayed, in points."""
        if n not in self._sizes:
            self._sizes[n] = self.pdf.get_page_size(n - 1)      # without reading the whole page
        return self._sizes[n]

    def _to_view(self, n, x, y):
        """Page space (PDFium) -> view space.

        PDFium converts to a device of whole pixels and applies rotation and the
        y flip on the way. A device of 1000 pixels per point keeps the precision."""
        w, h = self.size(n)
        k = 1000
        dx, dy = ctypes.c_int(), ctypes.c_int()
        raw.FPDF_PageToDevice(self.page(n), 0, 0, round(w * k), round(h * k), 0, x, y, dx, dy)
        return dx.value / k, dy.value / k

    def _rect_to_view(self, n, left, bottom, right, top):
        (xa, ya), (xb, yb) = self._to_view(n, left, bottom), self._to_view(n, right, top)
        return min(xa, xb), min(ya, yb), max(xa, xb), max(ya, yb)

    def typeset_to_view(self, n, box):
        """A box from SyncTeX (points from the top left of the paper) -> view space, cut to the page.

        None when nothing of it is on the page, and for a rotated page: LaTeX turns the text there
        (pdflscape) without SyncTeX knowing, so the box is somewhere else."""
        if self.page(n).get_rotation():
            return None
        left, _, _, top = self.page(n).get_mediabox()
        x0, y0, x1, y1 = self._rect_to_view(n, left + box[0], top - box[3], left + box[2], top - box[1])
        w, h = self.size(n)
        x0, y0, x1, y1 = max(0.0, x0), max(0.0, y0), min(w, x1), min(h, y1)
        return (x0, y0, x1, y1) if x0 < x1 and y0 < y1 else None

    def view_to_typeset(self, n, x, y):
        """The other way, for a point. None on a rotated page."""
        if self.page(n).get_rotation():
            return None
        w, h = self.size(n)
        k, px, py = 1000, ctypes.c_double(), ctypes.c_double()
        raw.FPDF_DeviceToPage(self.page(n), 0, 0, round(w * k), round(h * k), 0, round(x * k), round(y * k), px, py)
        left, _, _, top = self.page(n).get_mediabox()
        return px.value - left, top - py.value

    # --- links ----------------------------------------------------------------
    def links(self, n):
        if n not in self._links:
            self._links[n] = self._read_links(n)
        return self._links[n]

    def _read_links(self, n):
        page, out = self.page(n), []
        pos, link = ctypes.c_int(0), raw.FPDF_LINK()
        while raw.FPDFLink_Enumerate(page, pos, link):
            box = raw.FS_RECTF()
            if not raw.FPDFLink_GetAnnotRect(link, box):
                continue
            rect = self._rect_to_view(n, box.left, box.bottom, box.right, box.top)
            dest, uri = None, None
            action = raw.FPDFLink_GetAction(link)
            if not action:
                dest = raw.FPDFLink_GetDest(self.pdf, link)
            else:
                kind = raw.FPDFAction_GetType(action)
                if kind == raw.PDFACTION_GOTO:
                    dest = raw.FPDFAction_GetDest(self.pdf, action)
                elif kind == raw.PDFACTION_URI:
                    # Links into other files and launch actions are skipped: PDFium would
                    # hand back their target as if it were a page of this document.
                    size = raw.FPDFAction_GetURIPath(self.pdf, action, None, 0)
                    buf = ctypes.create_string_buffer(size)
                    raw.FPDFAction_GetURIPath(self.pdf, action, buf, size)
                    uri = buf.value.decode("utf-8", errors="replace")
            if dest:
                target = raw.FPDFDest_GetDestPageIndex(self.pdf, dest) + 1
                if 1 <= target <= self.pages:
                    out.append(Link(rect, target, self._dest_top(target, dest), None))
            elif uri:
                out.append(Link(rect, None, None, uri))
        out.sort(key=lambda k: (round(k.rect[1]), k.rect[0]))
        return out

    def _dest_top(self, target, dest):
        """Where on the target page a destination points, as a fraction from the top."""
        has_x, has_y, has_zoom = ctypes.c_int(), ctypes.c_int(), ctypes.c_int()
        x, y, zoom = raw.FS_FLOAT(), raw.FS_FLOAT(), raw.FS_FLOAT()
        if not raw.FPDFDest_GetLocationInPage(dest, has_x, has_y, has_zoom, x, y, zoom) or not has_y.value:
            return None
        _, vy = self._to_view(target, x.value if has_x.value else 0.0, y.value)
        return max(0.0, min(1.0, vy / self.size(target)[1]))

    def link_at(self, n, x, y, slack=0.0):
        """The link under a point (view space), or the nearest one within slack."""
        best, best_d = None, None
        for link in self.links(n):
            d = link.distance(x, y)
            if d <= slack and (best_d is None or d < best_d):
                best, best_d = link, d
        return best

    # --- outline --------------------------------------------------------------
    def outline(self):
        if self._outline is None:
            self._outline = self._read_outline()
        return self._outline

    def _read_outline(self):
        out = []
        for item in self.pdf.get_toc():
            dest = item.get_dest()
            index = dest.get_index() if dest else None
            page = index + 1 if index is not None and 0 <= index < self.pages else None
            title = "".join(ch if ch.isprintable() else " " for ch in item.get_title())
            out.append(Heading(item.level + 1, " ".join(title.split()), page, dest))
        return out

    def heading_top(self, heading):
        """Where on its page a heading is, as a fraction from the top, or None."""
        return self._dest_top(heading.page, heading.dest.raw) if heading.page and heading.dest else None

    # --- text -------------------------------------------------------------------
    def text(self, n):
        """The text of a page: hyphenated words joined again, unknown symbols as the replacement character."""
        return readable(self.textpage(n).get_text_bounded())

    def lines(self, n):
        """The lines of text on a page, in the order of the text."""
        if n not in self._lines:
            textpage, chars = self.textpage(n), []
            for i in range(textpage.count_chars()):
                left, bottom, right, top = textpage.get_charbox(i)
                if left < right and bottom < top:     # not a space or a line end
                    chars.append((i, self._rect_to_view(n, left, bottom, right, top)))
            self._lines[n] = in_lines(chars)
        return self._lines[n]

    def caret(self, n, x, y):
        """The gap between two characters nearest to a point (view space), as the index of the second one.

        None on a page without text."""
        line = min(self.lines(n), key=lambda line: line.distance(x, y), default=None)
        return line and line.caret(x)

    def passage(self, n, start, end):
        """The text between two carets of a page. An end beyond the last one is the end of the page."""
        # One by one: PDFium's function for a range has no characters beyond U+FFFF, such as italic math letters.
        textpage = self.textpage(n)
        text = "".join(chr(raw.FPDFText_GetUnicode(textpage, i))
                       for i in range(start, min(end, textpage.count_chars())))
        return readable(text).replace("\r\n", "\n")

    def boxes(self, n, start, end):
        """Where that text is: a rectangle (view space) per line, as high as the line whatever letters it has."""
        out = []
        for line in self.lines(n):
            inside = [(x0, x1) for i, x0, x1 in line.chars if start <= i < end]
            if inside:
                out.append(with_space((min(x0 for x0, _ in inside), line.box[1],
                                       max(x1 for _, x1 in inside), line.box[3])))
        return out

    def matches(self, n, query):
        """Every match of query on a page, case ignored: a list of rectangles (view space) each, one per line."""
        if not query:
            return []
        textpage, out = self.textpage(n), []
        searcher = textpage.search(query, match_case=False)
        try:
            while (hit := searcher.get_next()) is not None:
                rects = [self._rect_to_view(n, *textpage.get_rect(k)) for k in range(textpage.count_rects(*hit))]
                if rects:
                    out.append(rects)
        finally:
            searcher.close()
        return out

    def find(self, query, start, step=1):
        """First page with query from start on, forward (step 1) or backward (-1), around the end; or None."""
        for k in range(self.pages):
            n = (start - 1 + k * step) % self.pages + 1
            if self.matches(n, query):
                return n
            self.close_idle_pages()
        return None

    # --- rendering ------------------------------------------------------------
    def render(self, n, scale, clip, colors=None, query="", hit=None, hints=False, mark=None, rough=False,
               margin=None):
        """PNG bytes of a page region.

        scale: pixels per point, one number or (across, down). clip: x0, y0, x1, y1 in view space.
        colors: (paper, ink) RGB tuples to recolor white and black, or None.
        query: text whose matches are highlighted. hit: index of the match to show darker. hints: draw link labels.
        mark: one more rectangle (view space) to highlight, or None. rough: few colors, few bytes.
        margin: (pixels above, pixels below, color) to add around the page, or None.
        """
        self.close_idle_pages()
        w, h = self.size(n)
        x0, y0 = max(0.0, clip[0]), max(0.0, clip[1])
        x1, y1 = min(w, clip[2]), min(h, clip[3])
        sx, sy = scale if isinstance(scale, tuple) else (scale, scale)
        width, height = max(1, round((x1 - x0) * sx)), max(1, round((y1 - y0) * sy))
        # pypdfium2's own render() takes one scale and rounds up, so call PDFium directly.
        bitmap = pdfium.PdfBitmap.new_native(width, height, raw.FPDFBitmap_BGR, rev_byteorder=True)
        bitmap.fill_rect((255, 255, 255, 255), 0, 0, width, height)
        raw.FPDF_RenderPageBitmap(bitmap, self.page(n), -round(x0 * sx), -round(y0 * sy), round(w * sx), round(h * sy),
                                  0, raw.FPDF_ANNOT | raw.FPDF_REVERSE_BYTE_ORDER)
        image = bitmap.to_pil().convert("RGB")

        def to_px(r):
            return ((r[0] - x0) * sx, (r[1] - y0) * sy, (r[2] - x0) * sx, (r[3] - y0) * sy)

        if hints:
            self._label([to_px(link.rect) for link in self.links(n)], image, sx, top=-y0 * sy)
        if colors:
            paper, ink = colors
            image = image.point([round(ink[c] + (paper[c] - ink[c]) * v / 255) for c in range(3) for v in range(256)])
        found = [[with_space(r) for r in rects] for rects in self.matches(n, query)]
        current = found[hit] if hit is not None else []
        # In turn, because color on color is darker: the current match, and a match in the marked line.
        for rects in (sum(found, []), current, [mark] if mark else []):
            self._highlight([to_px(r) for r in rects], image, dark=bool(colors))
        known = self._papers.setdefault(colors, {})
        if n not in known:                            # the most common value of each channel: the paper, mostly
            counts = image.histogram()
            known[n] = tuple(max(range(256), key=counts[256 * c:256 * c + 256].__getitem__) for c in range(3))
        # A page without color goes out as grayscale: the same picture in about half the bytes.
        if is_gray(image):
            image = gray_shades(image) if rough else image.convert("L")
        elif rough:
            image = few_colors(image)
        if margin:
            image = with_margin(image, *margin)
        if not rough:
            return png_encode(image)
        out = io.BytesIO()
        image.save(out, "PNG", compress_level=6)
        return out.getvalue()

    @staticmethod
    def _highlight(rects, image, dark):
        """Color rectangles of a rendered page like a marker pen, in place: the text keeps its contrast.

        All in one go, so that nothing is colored twice where they overlap."""
        mask = Image.new("L", image.size)
        draw = ImageDraw.Draw(mask)
        for x0, y0, x1, y1 in (map(round, rect) for rect in rects):
            if x0 < x1 and y0 < y1:
                draw.rectangle((x0, y0, x1 - 1, y1 - 1), fill=255)
        box = mask.getbbox()
        if box:
            part = image.crop(box)
            blend, color = (ImageChops.screen, HIGHLIGHT_DARK) if dark else (ImageChops.multiply, HIGHLIGHT)
            image.paste(blend(part, Image.new("RGB", part.size, color)), box, mask.crop(box))

    @staticmethod
    def _label(rects, image, scale, top):
        """Tint links and draw their hint labels onto a rendered page, in place. top: where the page starts."""
        draw = ImageDraw.Draw(image, "RGBA")
        for rect in rects:
            draw.rectangle(rect, fill=(*LINK_TINT, 46))
        size = max(9.0, 7.5 * scale)
        font = ImageFont.load_default(size=size)
        for rect, label in zip(rects, hint_labels(len(rects)), strict=True):
            tw = draw.textlength(label, font=font)
            bw, bh = tw + 0.5 * size, 1.25 * size
            x = max(0.0, rect[0] - bw)                 # left of the link, not over its text
            y = max(top, (rect[1] + rect[3]) / 2 - bh / 2)
            draw.rectangle((x, y, x + bw, y + bh), fill=(*LABEL, 255), outline=(50, 50, 50, 255),
                           width=max(1, round(scale / 3)))
            draw.text((x + bw / 2, y + bh / 2), label, fill=(0, 0, 0, 255), font=font, anchor="mm")
