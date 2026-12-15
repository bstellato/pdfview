import pymupdf
import pytest


@pytest.fixture(scope="session")
def sample(tmp_path_factory):
    """A 5-page PDF: page 1 links to page 4 and to a URL; page 3 is rotated."""
    path = tmp_path_factory.mktemp("pdf") / "sample.pdf"
    doc = pymupdf.open()
    for n in range(1, 6):
        page = doc.new_page(width=600, height=800)
        page.insert_text((72, 100), f"Page {n} heading", fontsize=20)
        page.insert_text((72, 140), "needle" if n == 4 else "hay", fontsize=12)
    first = doc[0]
    first.insert_text((72, 300), "see page four", fontsize=12)
    first.insert_link({"kind": pymupdf.LINK_GOTO, "from": pymupdf.Rect(72, 288, 172, 304),
                       "page": 3, "to": pymupdf.Point(0, 400)})
    first.insert_text((72, 500), "example.org", fontsize=12)
    first.insert_link({"kind": pymupdf.LINK_URI, "from": pymupdf.Rect(72, 488, 172, 504),
                       "uri": "https://example.org/x"})
    doc[2].set_rotation(90)
    doc.save(path)
    return str(path)
