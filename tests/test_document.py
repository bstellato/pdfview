from pdfview.document import Document, hint_labels


def test_pages_and_size(sample):
    doc = Document(sample)
    assert doc.pages == 5
    assert doc.size(1) == (600, 800)
    assert doc.size(3) == (800, 600)          # rotation is baked in


def test_links(sample):
    doc = Document(sample)
    inside, outside = doc.links(1)
    assert inside.page == 4 and inside.uri is None
    assert abs(inside.top - 0.5) < 0.01
    assert outside.uri == "https://example.org/x" and outside.page is None
    assert doc.links(2) == []


def test_link_at(sample):
    doc = Document(sample)
    assert doc.link_at(1, 100, 296).page == 4
    assert doc.link_at(1, 100, 496).uri
    assert doc.link_at(1, 400, 296) is None
    assert doc.link_at(1, 100, 310) is None
    assert doc.link_at(1, 100, 310, slack=8).page == 4   # nearest within slack


def test_find_wraps(sample):
    doc = Document(sample)
    assert doc.find("needle", 1) == 4
    assert doc.find("needle", 5) == 4
    assert doc.find("absent", 1) is None


def test_render_variants(sample):
    doc = Document(sample)
    clip = (0, 0, 600, 800)
    plain = doc.render(1, 1.0, clip)
    assert plain[:8] == b"\x89PNG\r\n\x1a\n"
    assert doc.render(1, 1.0, clip, hints=True) != plain
    assert doc.render(4, 1.0, clip, query="needle") != doc.render(4, 1.0, clip)
    dark = doc.render(1, 1.0, clip, colors=((23, 25, 29), (210, 212, 217)))
    assert dark != plain


def test_dark_page_colors(sample):
    import pymupdf
    doc = Document(sample)
    png = doc.render(2, 0.5, (0, 0, 600, 800), colors=((23, 25, 29), (210, 212, 217)))
    pix = pymupdf.Pixmap(png)
    assert tuple(pix.pixel(5, 5)) == (23, 25, 29)        # paper took the pane background


def test_hint_labels():
    assert hint_labels(3) == ["a", "s", "d"]
    many = hint_labels(40)
    assert len(set(many)) == 40 and {len(label) for label in many} == {2}
