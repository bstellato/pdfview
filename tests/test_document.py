import io
import math
import os
import pathlib
import shutil
import time

import pdfgen
import pytest
from conftest import BOX_VIEW, decode
from PIL import Image, ImageChops

from pdfview.document import (
    HIGHLIGHT,
    OPEN_PAGES,
    Document,
    Heading,
    hint_labels,
    in_lines,
    png_encode,
    png_size,
    readable,
    tint,
    with_space,
)

FULL = (0, 0, 600, 800)


def near(a, b, tol=0.5):
    return all(abs(x - y) <= tol for x, y in zip(a, b, strict=True))


# --- opening ------------------------------------------------------------------
def test_pages_and_size(sample):
    doc = Document(sample)
    assert doc.pages == 5
    assert doc.size(1) == (600, 800)
    assert doc.size(3) == (800, 600)          # rotated page, as displayed


def test_missing_file():
    with pytest.raises(ValueError, match="no such file"):
        Document("/nonexistent/x.pdf")


def test_not_a_pdf(tmp_path):
    path = tmp_path / "x.pdf"
    path.write_text("this is not a pdf")
    with pytest.raises(ValueError, match="not a readable PDF"):
        Document(str(path))


def test_encrypted(encrypted):
    with pytest.raises(ValueError, match="password-protected"):
        Document(encrypted)
    doc = Document(encrypted, password="secret")
    assert doc.pages == 2 and "Locked page one" in doc.text(1)


def test_reload_after_the_file_changes(tmp_path, sample):
    path = tmp_path / "live.pdf"
    shutil.copy(sample, path)
    doc = Document(str(path))
    assert not doc.changed()
    import pdfgen
    path.write_bytes(pdfgen.build([dict(text=[(72, 100, 20, "Only page")])]))
    os.utime(path, (time.time() + 5, time.time() + 5))
    assert doc.changed()
    doc.load()
    assert doc.pages == 1 and "Only page" in doc.text(1) and not doc.changed()


def test_open_document_survives_the_file_being_rewritten(tmp_path, sample):
    """A LaTeX rebuild replaces the file under us: pages not read yet must still load."""
    path = tmp_path / "live.pdf"
    shutil.copy(sample, path)
    doc = Document(str(path))
    path.write_bytes(b"garbage while the compiler is writing")
    assert doc.size(5) == (600, 800) and "Page 5 heading" in doc.text(5)
    with pytest.raises(ValueError, match="not a readable PDF"):
        doc.load()
    assert doc.pages == 5 and "Page 4 heading" in doc.text(4)       # the failed reload changed nothing


def test_render_size_is_exact_with_two_scales(sample):
    image = decode(Document(sample).render(1, (1236 / 600, 1599 / 800), FULL))
    assert image.size == (1236, 1599)


def test_pages_without_color_are_sent_as_grayscale(sample):
    doc = Document(sample)
    gray = doc.render(4, 1.0, FULL)
    assert gray[25] == 0 and decode(gray).size == (600, 800)          # byte 25, the PNG color type: grayscale
    marked = doc.render(4, 1.0, FULL, query="needle")
    assert marked[25] == 2                                            # RGB: the blue highlight is color


def test_links_to_other_files_are_skipped(tmp_path):
    import pdfgen
    path = tmp_path / "remote.pdf"
    path.write_bytes(pdfgen.build([dict(links=[((10, 10, 50, 20), ("remote", "other.pdf")),
                                               ((10, 30, 50, 40), ("page", 2, 0))]), {}]))
    (link,) = Document(str(path)).links(1)
    assert link.page == 2


def test_changed_survives_a_missing_file(tmp_path, sample):
    path = tmp_path / "gone.pdf"
    shutil.copy(sample, path)
    doc = Document(str(path))
    path.unlink()
    assert doc.changed() is False             # mid-rebuild: keep showing what we have


# --- links --------------------------------------------------------------------
def test_links(sample):
    doc = Document(sample)
    to_page, to_named, to_url = doc.links(1)
    assert near(to_page.rect, (72, 288, 172, 304))
    assert to_page.page == 4 and to_page.uri is None and abs(to_page.top - 0.5) < 0.01
    assert to_named.page == 2 and abs(to_named.top - 0.25) < 0.01
    assert to_url.uri == "https://example.org/x" and to_url.page is None
    assert doc.links(2) == []


def test_links_on_a_rotated_page_are_in_view_space(sample):
    doc = Document(sample)
    (link,) = doc.links(3)
    assert link.page == 5
    assert near(link.rect, BOX_VIEW)
    # The same box is painted black on the page: the link must sit on the ink.
    image = decode(doc.render(3, 1.0, (0, 0, 800, 600)))
    cx, cy = (link.rect[0] + link.rect[2]) / 2, (link.rect[1] + link.rect[3]) / 2
    assert image.getpixel((round(cx), round(cy))) == (0, 0, 0)
    assert image.getpixel((round(link.rect[0] - 10), round(cy))) == (255, 255, 255)


def test_link_at(sample):
    doc = Document(sample)
    assert doc.link_at(1, 100, 296).page == 4
    assert doc.link_at(1, 100, 496).uri
    assert doc.link_at(1, 400, 296) is None
    assert doc.link_at(1, 100, 310) is None
    assert doc.link_at(1, 100, 310, slack=8).page == 4   # nearest within slack


def test_links_are_sorted_top_to_bottom(sample):
    tops = [link.rect[1] for link in Document(sample).links(1)]
    assert tops == sorted(tops)


def test_hint_labels():
    assert hint_labels(0) == []
    assert hint_labels(3) == ["a", "s", "d"]
    many = hint_labels(40)
    assert len(set(many)) == 40 and {len(label) for label in many} == {2}


# --- outline ------------------------------------------------------------------
def test_outline(sample):
    assert Document(sample).outline() == [
        Heading(1, "Part one", 1), Heading(2, "Chapter 1.1", 2), Heading(2, "Chapter 1.2", 3),
        Heading(1, "Part two", 4)]


def test_outline_empty(tmp_path):
    import pdfgen
    path = tmp_path / "flat.pdf"
    path.write_bytes(pdfgen.build([dict(text=[(72, 100, 20, "No outline")])]))
    assert Document(str(path)).outline() == []


# --- text ---------------------------------------------------------------------
def test_text(sample):
    assert "Page 2 heading" in Document(sample).text(2)


def test_text_has_no_control_characters():
    assert readable("compli\x02cated: x \x17 0, \x02x\x15\r\nnext\tline") == \
        "complicated: x \ufffd 0, \ufffdx\ufffd\r\nnext\tline"


LEFT_COLUMN = "The first line of the left column", "goes on in the second line and", "ends here."
RIGHT_COLUMN = "The right column starts with this", "line and has one more line."


@pytest.fixture
def columns(tmp_path):
    path = tmp_path / "columns.pdf"
    path.write_bytes(pdfgen.build([dict(text=[
        *((50, 100 + 14 * k, 12, text) for k, text in enumerate(LEFT_COLUMN)),
        *((320, 100 + 14 * k, 12, text) for k, text in enumerate(RIGHT_COLUMN))]), dict()]))
    return Document(str(path))


def test_passage_between_two_points(sample):
    doc = Document(sample)
    (x0, y0, _, y1), (_, _, x1, _) = (doc.matches(4, "needle")[k][0] for k in (0, 1))
    start, end = (doc.caret(4, x, (y0 + y1) / 2) for x in (x0, x1))
    assert doc.passage(4, start, end) == "Needle here and a needle"
    (box,) = doc.boxes(4, start, end)
    assert x0 - 2 < box[0] < x0 and x1 < box[2] < x1 + 2
    assert box[1] <= y0 and box[3] >= y1 and doc.boxes(4, start, start) == [] and doc.passage(4, start, start) == ""


def test_caret_goes_to_the_nearer_side_of_a_letter(sample):
    doc = Document(sample)
    x0, y0, x1, y1 = doc.matches(4, "N")[0][0]
    at = [doc.caret(4, x0 + part * (x1 - x0), (y0 + y1) / 2) for part in (0.1, 0.4, 0.6, 0.9)]
    assert at == [at[0], at[0], at[0] + 1, at[0] + 1]


def test_a_space_belongs_to_the_selection_only_when_it_is_crossed(sample):
    doc = Document(sample)
    (x0, y0, x1, y1), (after, *_) = doc.matches(4, "needle")[0][0], doc.matches(4, "here")[0][0]
    start = doc.caret(4, x0, (y0 + y1) / 2)
    assert [doc.passage(4, start, doc.caret(4, x, (y0 + y1) / 2)) for x in (x1 - 0.1, x1 + 0.5, after - 0.5)] == [
        "Needle", "Needle", "Needle "]
    assert doc.passage(4, doc.caret(4, after - 0.5, (y0 + y1) / 2), math.inf).startswith("here")
    assert doc.passage(4, doc.caret(4, x0 - 0.5, (y0 + y1) / 2), math.inf).startswith("Needle")


def test_caret_stays_in_the_column(columns):
    def before(x, y):
        return columns.passage(1, 0, columns.caret(1, x, y)).split("\n")[-1]

    assert before(250, 125) == LEFT_COLUMN[2]         # right of a short line: its end, not the long one above it
    assert before(40, 109) in ("", LEFT_COLUMN[0])    # between two lines, left of them
    assert before(590, 97) == RIGHT_COLUMN[0]
    assert before(590, 700) == RIGHT_COLUMN[1]        # far below everything, on the right
    for k, y in enumerate((97, 111)):                 # the same height, two columns
        assert LEFT_COLUMN[k].startswith(before(210, y)) and len(before(210, y)) > 20
        assert RIGHT_COLUMN[k].startswith(before(340, y)) and 1 < len(before(340, y)) < 8


def test_a_selection_follows_the_text_from_column_to_column(columns):
    start, end = columns.caret(1, 50, 111), columns.caret(1, 590, 97)
    assert columns.passage(1, start, end).split("\n") == [*LEFT_COLUMN[1:], RIGHT_COLUMN[0]]
    boxes = columns.boxes(1, start, end)
    assert len(boxes) == 3 and all(x1 < 300 or x0 > 300 for x0, _, x1, _ in boxes)
    assert columns.passage(1, 0, math.inf).split("\n") == [*LEFT_COLUMN, *RIGHT_COLUMN]


def test_letters_joined_into_one_stay_in_their_line():
    boxes = [(0, 3, 4, 8), *[(4, 0, 14, 8)] * 3, (14, 3, 18, 8), (0, 12, 4, 20)]       # "e", "ffi" in one box, "c"
    assert [(line.chars[0][0], line.end, line.box) for line in in_lines(enumerate(boxes))] == [
        (0, 5, (0, 0, 18, 8)), (5, 6, (0, 12, 4, 20))]


def test_no_caret_on_a_page_without_text(columns):
    assert columns.caret(2, 100, 100) is None and columns.boxes(2, 0, math.inf) == []


def test_tint_looks_like_a_highlight_and_fits_the_picture(sample):
    doc = Document(sample)
    clip, margin = (0, 100, 600, 200), (7, 5)
    page = doc.render(4, (2.0, 2.0), clip, margin=(*margin, (9, 9, 9)))
    png = tint([with_space(r) for r in doc.matches(4, "needle")[0]], (2.0, 2.0), clip, margin)
    over = Image.open(io.BytesIO(png)).convert("RGBA")
    assert over.size == png_size(page) and len(png) < 1000
    both = Image.alpha_composite(decode(page).convert("RGBA"), over).convert("RGB")
    found = decode(doc.render(4, (2.0, 2.0), clip, query="Needle here", margin=(*margin, (9, 9, 9))))
    x0, y0, x1, _ = doc.matches(4, "needle")[0][0]
    spot = round(x0 + x1), round((y0 - 1 - clip[1]) * 2) + margin[0]         # paper, just above the word
    assert max(abs(a - b) for a, b in zip(both.getpixel(spot), found.getpixel(spot), strict=True)) <= 2
    assert min(both.getpixel(spot)) < 200 and both.getpixel((20, 60)) == (255, 255, 255)


def test_find_wraps_and_ignores_case(sample):
    doc = Document(sample)
    assert doc.find("needle", 1) == 4
    assert doc.find("NEEDLE", 5) == 4
    assert doc.find("absent", 1) is None
    assert doc.find("", 1) is None
    assert doc.find("hay", 4, -1) == 2 and doc.find("hay", 1, -1) == 5      # backward, around the start


def test_matches_give_rectangles_on_the_text(sample):
    doc = Document(sample)
    rects = [r for match in doc.matches(4, "needle") for r in match]
    assert len(rects) == 2                    # "Needle" and "needle"
    for x0, y0, x1, y1 in rects:
        assert 72 < x0 < x1 < 300 and 125 < y0 < y1 < 146      # on the 12 pt line at y 140
    assert doc.matches(2, "needle") == []


# --- rendering ------------------------------------------------------------------
def test_only_the_pages_used_last_stay_open(sample):
    doc = Document(sample)
    first = [doc.render(n, 1, FULL, query="page", hints=True) for n in range(1, 6)]
    assert list(doc._pages)[-1] == 5 and len(doc._pages) <= OPEN_PAGES + 1
    assert set(doc._text) <= set(doc._pages)
    assert [doc.render(n, 1, FULL, query="page", hints=True) for n in range(1, 6)] == first      # opened again
    assert doc.find("absent", 1) is None
    assert len(doc._pages) <= OPEN_PAGES and set(doc._text) <= set(doc._pages)
    doc.close()


def test_render_is_a_png_of_the_requested_size(sample):
    png = Document(sample).render(1, 1.5, FULL)
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    assert decode(png).size == (900, 1200)


def test_render_clip_shows_that_region(sample):
    doc = Document(sample)
    whole = decode(doc.render(3, 1.0, (0, 0, 800, 600)))
    x0, y0, x1, y1 = BOX_VIEW
    part = decode(doc.render(3, 1.0, (x0 - 20, y0 - 20, x1 + 20, y1 + 20)))
    assert part.size == (round(x1 - x0) + 40, round(y1 - y0) + 40)
    assert part.getpixel((40, 70)) == (0, 0, 0) and part.getpixel((5, 5)) == (255, 255, 255)
    assert whole.crop((int(x0) - 20, int(y0) - 20, int(x1) + 20, int(y1) + 20)).tobytes() == part.tobytes()


def test_render_clip_is_clamped_to_the_page(sample):
    image = decode(Document(sample).render(1, 1.0, (-50, -50, 700, 900)))
    assert image.size == (600, 800)


def test_dark_page_recolors_paper_and_ink(sample):
    paper, ink = (23, 25, 29), (210, 212, 217)
    image = decode(Document(sample).render(3, 1.0, (0, 0, 800, 600), colors=(paper, ink)))
    assert image.getpixel((5, 5)) == paper
    x0, y0, x1, y1 = BOX_VIEW
    assert image.getpixel((round((x0 + x1) / 2), round((y0 + y1) / 2))) == ink


def test_search_highlight_tints_the_match(sample):
    doc = Document(sample)
    plain, marked = decode(doc.render(4, 2.0, FULL)), decode(doc.render(4, 2.0, FULL, query="needle"))
    x0, y0, x1, y1 = doc.matches(4, "needle")[0][0]
    assert marked.getpixel((round(2 * x0) - 2, round(2 * y0) - 3)) == HIGHLIGHT      # the margin around the letters
    assert marked.getpixel((round(2 * x0) - 4, round(2 * y0) - 3)) == (255, 255, 255)
    assert marked.getpixel((20, 20)) == plain.getpixel((20, 20)) == (255, 255, 255)


def test_hints_draw_a_label_left_of_each_link(sample):
    doc = Document(sample)
    plain, hinted = decode(doc.render(1, 2.0, FULL)), decode(doc.render(1, 2.0, FULL, hints=True))
    for link in doc.links(1):
        x0, y0, x1, y1 = (2 * v for v in link.rect)
        label_box = (round(x0 - 16), round((y0 + y1) / 2 - 8), round(x0 - 2), round((y0 + y1) / 2 + 8))
        assert hinted.crop(label_box).tobytes() != plain.crop(label_box).tobytes()
    assert hinted.getpixel((1100, 1500)) == (255, 255, 255)                # nothing drawn elsewhere


def test_png_encode_round_trips():
    from PIL import Image
    for mode, color in (("RGB", (10, 200, 30)), ("L", 77)):
        image = Image.new(mode, (37, 11), color)
        image.putpixel((3, 4), (255, 0, 0) if mode == "RGB" else 255)
        back = decode(png_encode(image))
        assert back.size == (37, 11) and back.tobytes() == image.convert("RGB").tobytes()


@pytest.mark.parametrize("colors", [None, ((23, 25, 29), (230, 230, 230)), ((30, 30, 30), (230, 230, 230))])
def test_rough_pages_are_small_and_keep_the_paper_color(colors):
    path = pathlib.Path(__file__).parent / "data" / "encrypted.pdf"
    doc = Document(str(path), password="secret")
    region = (0, 0, *doc.size(1))
    sharp, rough = (doc.render(1, 1.5, region, colors=colors, rough=r) for r in (False, True))
    assert len(rough) < len(sharp) and decode(rough).size == decode(sharp).size
    assert len(decode(rough).getcolors()) <= 16
    assert decode(rough).getpixel((2, 2)) == decode(sharp).getpixel((2, 2)) == (colors[0] if colors else (255,) * 3)


def test_outline_titles_are_one_clean_line(tmp_path):
    import pdfgen
    path = tmp_path / "odd.pdf"
    title = ("\ufeff" + "A\x07[2J  title\non two lines ").encode("utf-16-be").decode("latin-1")
    path.write_bytes(pdfgen.build([{}], outline=[(1, title, (1, 200))]))
    doc = Document(str(path))
    (heading,) = doc.outline()
    assert heading.title == "A [2J title on two lines" and doc.heading_top(heading) == pytest.approx(0.25)
    assert doc.heading_top(Heading(1, "x", None)) is None and doc.outline() is doc.outline()


def test_typeset_to_view(sample):
    doc = Document(sample)
    assert doc.typeset_to_view(1, (100, 200, 300, 212)) == pytest.approx((100, 200, 300, 212), abs=0.01)
    assert doc.typeset_to_view(1, (-50, 700, 900, 1000)) == pytest.approx((0, 700, 600, 800), abs=0.01)      # cut
    assert doc.typeset_to_view(1, (100, -90, 300, -10)) is None                   # off the page
    assert doc.typeset_to_view(3, (100, 200, 300, 212)) is None                   # rotated: the box cannot be trusted


def test_mark_is_drawn_where_it_belongs(sample):
    doc = Document(sample)
    plain, marked = decode(doc.render(2, 1.0, FULL)), decode(doc.render(2, 1.0, FULL, mark=(100, 400, 300, 420)))
    assert ImageChops.difference(plain, marked).getbbox() == (100, 400, 300, 420)


def test_highlights_are_blue_and_keep_the_text_readable(sample):
    doc, box = Document(sample), (60, 120, 300, 150)                       # around "a Needle here ..."
    for colors, paper in ((None, (255, 255, 255)), (((24, 24, 27), (230, 230, 230)), (24, 24, 27))):
        plain, marked = (decode(doc.render(4, 2.0, box, colors=colors, mark=m)) for m in (None, box))
        r, g, b = marked.getpixel((2, 2))
        assert plain.getpixel((2, 2)) == paper and b > g > r
        darkest, lightest = marked.convert("L").getextrema()
        assert lightest - darkest > 130


def test_highlight_outside_the_shown_part_is_skipped(sample):
    doc = Document(sample)
    top = (0, 0, 600, 100)
    assert doc.render(2, 1.0, top, mark=(100, 400, 300, 420)) == doc.render(2, 1.0, top)


def test_view_to_typeset(sample):
    doc = Document(sample)
    for x, y in ((0, 0), (123.4, 567.8), (600, 800)):
        assert doc.view_to_typeset(1, x, y) == pytest.approx((x, y), abs=0.01)
    assert doc.view_to_typeset(3, 10, 10) is None                                 # rotated


@pytest.mark.parametrize("rough", [False, True])
@pytest.mark.parametrize("colors", [None, ((23, 25, 29), (163, 167, 176))])
def test_margins_have_the_color_of_the_pane(sample, rough, colors):
    pane = (23, 25, 29)
    doc = Document(sample)
    plain = decode(doc.render(1, 1.0, FULL, colors=colors, rough=rough))
    image = decode(doc.render(1, 1.0, FULL, colors=colors, rough=rough, margin=(20, 10, pane)))
    assert image.size == (600, 830) and image.crop((0, 20, 600, 820)).tobytes() == plain.tobytes()
    for y in (0, 19, 820, 829):
        assert image.getpixel((5, y)) == (pane if rough or colors else (25, 25, 25))      # gray goes with a gray page


def test_the_paper_is_learned_from_the_pages_drawn(tmp_path):
    import pdfgen
    path = tmp_path / "papers.pdf"
    path.write_bytes(pdfgen.build([{"text": [(50, 100, 12, "white")]}, {"boxes": [(0, 0, 600, 800)]}, {}, {}]))
    doc, dark = Document(str(path)), ((23, 25, 29), (230, 230, 230))
    assert doc.paper(3) == (255, 255, 255) and doc.paper(3, dark) == dark[0]      # nothing drawn yet
    for n in (1, 2):
        doc.render(n, 0.5, (0, 0, 600, 800), rough=True)
    assert doc.paper(1) == (255, 255, 255) and doc.paper(2) == doc.paper(4) == (0, 0, 0)
    assert doc.paper(2, dark) == dark[0]              # drawn in other colors: not known yet
