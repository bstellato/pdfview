# /// script
# requires-python = ">=3.11"
# dependencies = ["pdfview", "pyte>=0.8"]
# [tool.uv.sources]
# pdfview = { path = "..", editable = true }
# ///
"""The demo in the README: what is pressed, when, and what the caption says. See README.md here.

  uv run demo/demo.py      writes demo/out/demo.gif and demo/out/sheet.png
"""
import os
import shutil
import sys
from pathlib import Path

import recorder

from pdfview import layout
from pdfview.document import Document

HERE = Path(__file__).resolve().parent
OUT = HERE / "out"
BOOK, PAPER = OUT / "cvxbook.pdf", OUT / "osqp.pdf"
TYPING = 0.065               # seconds between the letters of a command


def say(text, *keys):
    """Change the caption: the keys, then what they do."""
    return {"caption": (keys, text), "hold": 0.25}


def press(keys, hold, every=0.08):
    return {"keys": keys, "hold": hold, "every": every}


def click(doc, page, text, pan, hold):
    """Point at the link with this text and click it. The page must be at fit-width, scrolled down by pan (0 to 1)."""
    width, height = doc.size(page)
    for link in doc.links(page):
        x0, y0, x1, y1 = link.rect
        if text in doc.textpage(page).get_text_bounded(x0, height - y1, x1, height - y0):
            break
    else:
        raise SystemExit(f"no link with the text {text!r} on page {page}")
    lay = layout.compute(recorder.COLS, recorder.LINES, (recorder.CELL_H, recorder.CELL_W), (width, height),
                         fit_width=True, oy=pan)
    cells = lay.cells_near(link.rect, width, height)
    col, row = min(cells, key=lambda c: link.distance(*lay.cell_to_page(*c, width, height))
                   + abs(lay.cell_to_page(*c, width, height)[0] - (x0 + x1) / 2))
    return [{"pointer": (col, row), "hold": 0.9},
            {"press": True, "keys": [f"\x1b[<0;{col};{row}M"], "hold": 0.12},
            {"press": False, "keys": [f"\x1b[<0;{col};{row}m"], "hold": hold},
            {"pointer": None}]


def storyboard(paper):
    return [
        say("PDFs in the terminal"), press("pdfview books/cvxbook.pdf", 0.3, TYPING), press("\r", 1.4),
        say("go to a page", "4", "0", "g"), press("40", 0, 0.18), press("g", 1.1),
        say("next, previous page", "n", "p"), press("nnnnnnnnn", 1.1, 0.17),
        say("fit the width", "w"), press("w", 1.0),
        say("scroll, also with the mouse wheel", "j", "k"), press("jj", 0.5, 0.45),
        say("dark page", "d"), press("d", 1.2), press("kk", 1.0, 0.4), press("d", 0.4),
        say("search", "/"), press("/", 0), press("Slater", 0.3, 0.09), press("\r", 1.4),
        say("next match", "n"), press("n", 1.2),
        say("fit the page", "w"), press("w", 0.5),
        say("zoom in, out", "+", "-"), press("+++", 0.7, 0.35), press("---", 0.4, 0.2),
        say("quit", "q"), press("q", 0.5),

        say("a paper with an outline and links"), press("pdfview papers/osqp.pdf", 0.3, TYPING), press("\r", 1.2),
        say("table of contents", "c"), press("c", 1.0), press("jjjj", 0.4, 0.15),
        say("filter the titles, then Enter", "/"), press("/", 0), press("solving", 0.8, 0.1), press("\r", 0.4),
        press("\r", 0.9),
        say("fit the width", "w"), press("w", 0.6),
        say("label the links, then type a label", "f"), press("f", 1.4), press("s", 1.3),
        say("back after a jump", "Ctrl-o"), press("\x0f", 0.6), press("j", 0.2),
        say("follow a link", "click"), *click(paper, 7, "GTSJ15", 0.25, 1.3),
        say("back after a jump", "Ctrl-o"), press("\x0f", 0.6),
        say("go to a page", "1", "6", "g"), press("16g", 0.5, 0.12),
        say("copy a web link;  Cmd-click opens it in the browser", "click"), *click(paper, 16, "osqp.org", 0, 1.9),
        say("the page's text, to select and copy", "t"), press("t", 1.6), press("q", 0.4),
        say("which file is this?", "Ctrl-g"), press("\x07", 1.4),
        say("quit", "q"), press("q", 1.0),
    ]


def main():
    missing = [str(p) for p in (BOOK, PAPER) if not p.exists()]
    if missing or not shutil.which("ffmpeg"):
        raise SystemExit(f"missing: {', '.join(missing) or 'ffmpeg'} (see {HERE / 'README.md'})")
    home = OUT / "home"                                    # what `~` is in the recording
    for source, folder in ((BOOK, "books"), (PAPER, "papers")):
        (home / folder).mkdir(parents=True, exist_ok=True)
        shutil.copy(source, home / folder / source.name)
    print("recording, about a minute ...")
    path = f"{os.path.dirname(sys.executable)}:/usr/bin:/bin"          # this checkout's pdfview
    states, end, terminal = recorder.record(storyboard(Document(str(PAPER))), str(home), path)
    if terminal.lost or terminal.clipboard != "https://osqp.org":
        raise SystemExit(f"the recording went wrong: {terminal.lost} lost images, clipboard {terminal.clipboard!r}")
    recorder.save_sheet(states, end, OUT / "sheet.png")
    recorder.save_gif(states, end, OUT / "demo.gif")
    size = os.path.getsize(OUT / "demo.gif") / 1e6
    print(f"{OUT / 'demo.gif'}: {end:.0f} s, {size:.1f} MB\n{OUT / 'sheet.png'}: every view, to look over first")


if __name__ == "__main__":
    main()
