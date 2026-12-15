import io
import pathlib
import sys

import pytest
from PIL import Image

sys.path.insert(0, str(pathlib.Path(__file__).parent))
import pdfgen  # noqa: E402

DATA = pathlib.Path(__file__).parent / "data"

# Page 3 is rotated by 90 degrees and carries a black box under a link, both at
# the same place in the page's own space; in view space that is BOX_VIEW.
BOX = (100, 200, 200, 240)
BOX_VIEW = (560, 100, 600, 200)


def sample_bytes():
    pages = [
        dict(text=[(72, 100, 20, "Page 1 heading"), (72, 300, 12, "see page four"), (72, 500, 12, "example.org")],
             links=[((72, 288, 172, 304), ("page", 4, 400)),
                    ((72, 388, 172, 404), ("named", "intro")),
                    ((72, 488, 172, 504), ("uri", "https://example.org/x"))]),
        dict(text=[(72, 100, 20, "Page 2 heading"), (72, 140, 12, "hay")]),
        dict(text=[(72, 100, 20, "Page 3 heading")], boxes=[BOX], links=[(BOX, ("page", 5, 0))], rotate=90),
        dict(text=[(72, 100, 20, "Page 4 heading"), (72, 140, 12, "a Needle here and a needle there")]),
        dict(text=[(72, 100, 20, "Page 5 heading"), (72, 140, 12, "hay")]),
    ]
    outline = [(1, "Part one", 1), (2, "Chapter 1.1", 2), (2, "Chapter 1.2", 3), (1, "Part two", 4)]
    return pdfgen.build(pages, outline=outline, named={"intro": (2, 200)})


@pytest.fixture(scope="session")
def sample(tmp_path_factory):
    """A 5-page PDF with links (page, named, URL), a rotated page, text to search, and an outline."""
    path = tmp_path_factory.mktemp("pdf") / "sample.pdf"
    path.write_bytes(sample_bytes())
    return str(path)


@pytest.fixture
def encrypted():
    return str(DATA / "encrypted.pdf")        # user password: secret


def decode(png):
    return Image.open(io.BytesIO(png)).convert("RGB")
