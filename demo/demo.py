# /// script
# requires-python = ">=3.11"
# dependencies = ["pdfview", "pyte>=0.8"]
# [tool.uv.sources]
# pdfview = { path = "..", editable = true }
# ///
"""The demo in the README: what is pressed, when, and what the caption says. See README.md here.

  uv run demo/demo.py      writes demo/out/demo.gif, demo/out/latex.gif, and demo/out/sheet.png
"""
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import recorder

from pdfview import layout
from pdfview.document import Document

HERE = Path(__file__).resolve().parent
OUT = HERE / "out"
BOOK, PAPER, VIMTEX = OUT / "cvxbook.pdf", OUT / "osqp.pdf", OUT / "vimtex"
SPLIT = 47                   # columns for Neovim; pdfview gets the rest
TYPING = 0.065               # seconds between the letters of a command
SELECTED = "We will refer", "strong convexity"             # from, to: in the paper, on page 7


def say(text, *keys):
    """Change the caption: the keys, then what they do."""
    return {"caption": (keys, text), "hold": 0.25}


def press(keys, hold, every=0.08):
    return {"keys": keys, "hold": hold, "every": every}


def swipe(events, hold, every=0.04):
    """Scroll with the mouse wheel or a trackpad: so many events down, or up when negative."""
    return press([f"\x1b[<{65 if events > 0 else 64};40;15M"] * abs(events), hold, every)


def place(doc, page, box, cols=recorder.COLS, **view):
    """The middle of a box on a page, in cells from the top left corner of the pane."""
    width, height = doc.size(page)
    lay = layout.compute(cols, recorder.LINES, (recorder.CELL_H, recorder.CELL_W), (width, height), **view)
    x, y = (box[0] + box[2]) / 2 / width, (box[1] + box[3]) / 2 / height
    return (lay.col0 - 1 + (x - lay.ox) * lay.full_w / lay.view_w * lay.box_cols,
            lay.row0 - 1 + (y - lay.oy) * lay.full_h / lay.view_h * lay.box_rows)


def click(doc, page, text, pan, hold):
    """Point at the link with this text and click it. The page must be at fit-width, scrolled down by pan (0 to 1)."""
    height = doc.size(page)[1]
    for link in doc.links(page):
        x0, y0, x1, y1 = link.rect
        if text in doc.textpage(page).get_text_bounded(x0, height - y1, x1, height - y0):
            break
    else:
        raise SystemExit(f"no link with the text {text!r} on page {page}")
    return [{"pointer": place(doc, page, link.rect, fit_width=True, oy=pan), "hold": 0.9},
            {"press": True, "hold": 0.12}, {"press": False, "hold": hold}, {"pointer": None}]


def drag(doc, page, first, last, pan, hold, moves=45, every=0.04):
    """Select from the start of one text to the end of another. The page must be at fit-width, scrolled down by pan."""
    (x0, y0, _, y1), (_, v0, u1, v1) = (doc.matches(page, text)[0][0] for text in (first, last))
    start, end = (place(doc, page, box, fit_width=True, oy=pan) for box in ((x0, y0, x0, y1), (u1, v0, u1, v1)))

    def at(part):                                          # slow at both ends, like a hand
        part = part * part * (3 - 2 * part)
        return tuple(a + (b - a) * part for a, b in zip(start, end, strict=True))

    return [{"pointer": start, "hold": 0.7}, {"press": True, "hold": 0.15},
            *({"pointer": at(k / moves), "hold": every} for k in range(1, moves + 1)),
            {"hold": 0.3}, {"press": False, "hold": hold}, {"pointer": None}]


def double_click(doc, page, text, hold):
    """Point at a text in the right pane and double-click it. The whole page must show."""
    found = doc.matches(page, text)
    if not found:
        raise SystemExit(f"no text {text!r} on page {page}")
    at = place(doc, page, found[0][0], cols=recorder.COLS - SPLIT - 1)
    return [{"pane": 1, "pointer": at, "hold": 1.0}, {"press": True, "hold": 0.09}, {"press": False, "hold": 0.09},
            {"press": True, "hold": 0.09}, {"press": False, "hold": hold}]


def storyboard(paper):
    return [
        say("PDFs in the terminal"), press("pdfview books/cvxbook.pdf", 0.3, TYPING), press("\r", 1.4),
        say("go to a page", "4", "0", "g"), press("40", 0, 0.18), press("g", 1.1),
        say("next, previous page", "n", "p"), press("nnnnnnnnn", 1.1, 0.17),
        say("fit the width", "w"), press("w", 1.0),
        say("scroll from page to page", "mouse wheel", "trackpad"), swipe(14, 0.9),
        say("dark page", "d"), press("d", 1.2), press("d", 0.4),
        say("search", "/"), press("/", 0), press("Slater", 0.3, 0.09), press("\r", 1.4),
        say("next, previous match", "n", "N"), press("nnn", 0.8, 0.55), press("N", 1.1),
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
        say("select text, and copy it", "drag"), *drag(paper, 7, *SELECTED, 0.25, 1.9), press("\x1b", 0.4),
        say("go to a page", "1", "6", "g"), press("16g", 0.5, 0.12),
        say("copy a web link;  Cmd-click opens it in the browser", "click"), *click(paper, 16, "osqp.org", 0, 1.9),
        say("which file is this?", "Ctrl-g"), press("\x07", 1.4),
        say("quit", "q"), press("q", 1.0),
    ]


def latex_setup():
    return [{"pane": 0, **press("nvim main.tex\r", 2.5, 0.01)}]


def latex_storyboard(note):
    """Neovim on the left, pdfview on the right."""
    return [
        say("LaTeX: open the PDF next to Neovim"),
        {"pane": 1, **press("pdfview main.pdf", 0.3, TYPING)}, press("\r", 1.6),
        say("from the source to the page, with vimtex", "\\", "l", "v"),
        {"pane": 0, **press("}}}}}}}}jj", 0.5, 0.16)}, press("\\lv", 2.2, 0.1),
        press("{{{{j", 0.5, 0.2), press("\\lv", 2.2, 0.1),
        say("from the page to the source", "double-click"),
        *double_click(note, 1, "differentiable", 2.0), {"pointer": None, **press("n", 0.9)},
        *double_click(note, 2, "convexity", 2.2), {"pointer": None},
    ]


def compile_note(home):
    """The example paper, with its PDF and SyncTeX file, and the config of the Neovim that shows it."""
    folder, config = home / "note", home / ".config" / "nvim"
    for source, target in (("main.tex", folder), ("init.lua", config)):
        target.mkdir(parents=True, exist_ok=True)
        shutil.copy(HERE / "latex" / source, target)
    subprocess.run(["latexmk", "-pdf", "-synctex=1", "-interaction=nonstopmode", "-silent", "main.tex"],
                   cwd=folder, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return Document(str(folder / "main.pdf"))


def main():
    missing = [str(p) for p in (BOOK, PAPER, VIMTEX) if not p.exists()]
    missing += [tool for tool in ("ffmpeg", "nvim", "latexmk", "synctex") if not shutil.which(tool)]
    if missing:
        raise SystemExit(f"missing: {', '.join(missing)} (see {HERE / 'README.md'})")
    home = OUT / "home"                                    # what `~` is in the recording
    for source, folder in ((BOOK, "books"), (PAPER, "papers")):
        (home / folder).mkdir(parents=True, exist_ok=True)
        shutil.copy(source, home / folder / source.name)
    note = compile_note(home)
    tools = dict.fromkeys(os.path.dirname(shutil.which(tool)) for tool in ("nvim", "synctex"))
    path = ":".join([os.path.dirname(sys.executable), "/usr/bin", "/bin", *tools])      # this checkout's pdfview first

    print("recording, about a minute ...")
    states, end, (terminal,) = recorder.record(storyboard(Document(str(PAPER))), home, {"PATH": path})
    with tempfile.TemporaryDirectory(dir="/tmp") as sockets:                  # a socket's path must be short
        env = {"PATH": path, "VIMTEX": str(VIMTEX), "XDG_STATE_HOME": sockets, "TMPDIR": sockets}
        latex, latex_end, panes = recorder.record(latex_storyboard(note), home / "note", env | {"HOME": str(home)},
                                                  split=SPLIT, setup=latex_setup())
    lost = sum(t.lost for t in (terminal, *panes))
    text, *links = terminal.copied or [""]
    if lost or links != ["https://osqp.org"] or not (text.startswith(SELECTED[0]) and text.endswith(SELECTED[1])):
        raise SystemExit(f"the recording went wrong: {lost} lost images, copied {terminal.copied}")

    both = states + [(end + at, state) for at, state in latex]
    recorder.save_sheet(both, end + latex_end, OUT / "sheet.png")
    recorder.save_gif(both, end + latex_end, OUT / "demo.gif")
    recorder.save_gif(latex, latex_end, OUT / "latex.gif")
    for name, seconds in (("demo.gif", end + latex_end), ("latex.gif", latex_end)):
        print(f"{OUT / name}: {seconds:.0f} s, {os.path.getsize(OUT / name) / 1e6:.1f} MB")
    print(f"{OUT / 'sheet.png'}: every view, to look over first")


if __name__ == "__main__":
    main()
