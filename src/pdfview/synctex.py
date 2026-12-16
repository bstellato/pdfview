"""SyncTeX: where a line of LaTeX source is in the PDF.

TeX's own `synctex` command does the lookup. It knows the file format, and whoever
has a .synctex.gz file has the command too."""
import os
import subprocess
from dataclasses import dataclass

GAP = 12.0                 # points between boxes that still belong together: about a line


@dataclass(frozen=True)
class Place:
    page: int              # 1-based
    box: tuple             # x0, y0, x1, y1 in points from the top left of the page
    source: str            # what it shows, for people: "main.tex:12"


def parse_position(text):
    """LINE:COL:FILE -> (line, column, file)."""
    line, _, rest = text.partition(":")
    column, _, file = rest.partition(":")
    if not (line.isdigit() and column.isdigit() and file):
        raise ValueError(f"not LINE:COL:FILE: {text}")
    return int(line), int(column), file


def _records(output):
    """The (page, box) pairs in the output of `synctex view`, best match first."""
    out, fields = [], {}
    for row in output.splitlines():
        name, _, value = row.partition(":")
        if name in ("Page", "h", "v", "W", "H"):
            fields[name] = float(value)
        if name == "H":                                # the last number of a record
            x, bottom = fields["h"], fields["v"]
            out.append((int(fields["Page"]), (x, bottom - fields["H"], x + fields["W"], bottom)))
    return out


def _encloses(a, b):
    return a != b and a[0] <= b[0] + 0.5 and a[1] <= b[1] + 0.5 and a[2] >= b[2] - 0.5 and a[3] >= b[3] - 0.5


def _text_box(boxes):
    """One box around the lines of text a source line made.

    synctex also lists the boxes around them, up to the whole page, and the page's header and
    footer when the page ended on this line. So start from the best match and only add what
    touches it in the same column."""
    inner = [b for b in boxes if not any(_encloses(b, other) for other in boxes)]
    x0, y0, x1, y1 = next((b for b in inner if b == boxes[0] or _encloses(boxes[0], b)), boxes[0])
    grown = True
    while grown:
        grown = False
        for b in inner:
            if b[0] < x1 and b[2] > x0 and b[1] <= y1 + GAP and b[3] >= y0 - GAP:
                around = min(x0, b[0]), min(y0, b[1]), max(x1, b[2]), max(y1, b[3])
                grown |= around != (x0, y0, x1, y1)
                x0, y0, x1, y1 = around
    return x0, y0, x1, y1


def forward(pdf, line, column, tex):
    """The Place of a source line in the PDF. ValueError, with a message for people, when there is none."""
    base = os.path.splitext(pdf)[0]
    if not any(os.path.exists(base + end) for end in (".synctex.gz", ".synctex")):
        raise ValueError(f"no {os.path.basename(base)}.synctex.gz next to the PDF: compile with -synctex=1")
    try:
        run = subprocess.run(["synctex", "view", "-i", f"{line}:{column}:{tex}", "-o", pdf],
                             capture_output=True, text=True, errors="replace", timeout=20, check=False)
    except FileNotFoundError as e:
        raise ValueError("the synctex command is missing (TeX Live has it)") from e
    except subprocess.TimeoutExpired as e:
        raise ValueError("the synctex command does not answer") from e
    source = f"{os.path.basename(tex)}:{line}"
    found = [(page, b) for page, b in _records(run.stdout) if b[2] > b[0] and b[3] > b[1]]
    if not found:
        raise ValueError(f"{source} is not in the PDF")
    page = found[0][0]
    return Place(page, _text_box(list(dict.fromkeys(b for p, b in found if p == page))), source)
