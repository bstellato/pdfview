"""SyncTeX: where a line of LaTeX source is in the PDF, and which line made a spot on a page.

TeX's own `synctex` command does the lookup. It knows the file format, and whoever
has a .synctex.gz file has the command too."""
import os
import shlex
import subprocess
from dataclasses import dataclass

GAP = 12.0                 # points between boxes that still belong together: about a line
LINE = 18.0                # height of a box that can be one line of text, with the math in it
BLOCK = 60.0               # and of one that belongs to the text around it: taller ones are figures, or the page
# vimtex quits this Neovim after the jump; qa! does when vimtex is missing
EDITOR = 'nvim --headless -c "VimtexInverseSearch %l \'%f\'" -c "qa!"'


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


def _height(box):
    return box[3] - box[1]


def _text_box(boxes):
    """One box around the lines of text a source line made.

    synctex also lists the boxes around them, up to the whole page, the boxes inside them (a
    formula, the word "Proof."), and the page's header and footer when the page ended on this line.
    So start from the best match, and only add what touches it in the same column."""
    inner = [b for b in boxes if _height(b) <= LINE or not any(_encloses(b, other) for other in boxes)]
    first = next((b for b in inner if b == boxes[0] or _encloses(boxes[0], b)), boxes[0])
    inner = [b for b in inner if _height(b) <= max(BLOCK, _height(first))]
    x0, y0, x1, y1 = first
    grown = True
    while grown:
        grown = False
        for b in inner:
            if b[0] < x1 and b[2] > x0 and b[1] <= y1 + GAP and b[3] >= y0 - GAP:
                around = min(x0, b[0]), min(y0, b[1]), max(x1, b[2]), max(y1, b[3])
                grown |= around != (x0, y0, x1, y1)
                x0, y0, x1, y1 = around
    return x0, y0, x1, y1


def _ask(pdf, *args):
    """What the synctex command prints about a PDF. ValueError, with a message for people, when it cannot say."""
    base = os.path.splitext(pdf)[0]
    if not any(os.path.exists(base + end) for end in (".synctex.gz", ".synctex")):
        raise ValueError(f"no {os.path.basename(base)}.synctex.gz yet: compile again (with -synctex=1)")
    try:
        return subprocess.run(["synctex", *args], capture_output=True, text=True, errors="replace",
                              timeout=20, check=False).stdout
    except FileNotFoundError as e:
        raise ValueError("the synctex command is missing (TeX Live has it)") from e
    except subprocess.TimeoutExpired as e:
        raise ValueError("the synctex command does not answer") from e


def forward(pdf, line, column, tex):
    """The Place of a source line in the PDF. ValueError, with a message for people, when there is none."""
    output = _ask(pdf, "view", "-i", f"{line}:{column}:{tex}", "-o", pdf)
    source = f"{os.path.basename(tex)}:{line}"
    found = [(page, b) for page, b in _records(output) if b[2] > b[0] and b[3] > b[1]]
    if not found:
        raise ValueError(f"{source} is not in the PDF")
    page = found[0][0]
    return Place(page, _text_box(list(dict.fromkeys(b for p, b in found if p == page))), source)


def backward(pdf, page, x, y):
    """The (file, line) that made a spot on a page, in points from its top left. ValueError when there is none."""
    output = _ask(pdf, "edit", "-o", f"{page}:{x:.2f}:{y:.2f}:{pdf}")
    fields = dict(reversed([row.partition(":")[::2] for row in output.splitlines()]))      # the first answer counts
    if not fields.get("Input") or not fields.get("Line", "").isdigit():
        raise ValueError("no source line for this spot")
    file = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(pdf)), fields["Input"]))
    if not os.path.exists(file):
        raise ValueError(f"{file} does not exist: compile again")
    return file, int(fields["Line"])


def open_editor(file, line):
    """Show a source line in the editor: PDFVIEW_EDITOR, or the Neovim where vimtex has the project open."""
    command = os.environ.get("PDFVIEW_EDITOR") or EDITOR
    try:
        args = [arg.replace("%l", str(line)).replace("%f", file) for arg in shlex.split(command)]
        subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)
    except (OSError, ValueError, IndexError) as e:
        raise ValueError(f"cannot run the editor: {command}") from e
