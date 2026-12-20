# Changelog

Versions follow [semantic versioning](https://semver.org); before 1.0, a minor
version may change keys or defaults. One line per item: GitHub keeps line breaks in release notes.

## 0.6.0 (2026-12-19)

- Smoother scrolling: a glide keeps a steady speed, stops within a quarter of a second of the last wheel step, and moves on every refresh of a 60 Hz display.
- No more thin lines across the page while it scrolls. On a link faster than about 1.5 MB/s, pictures are no longer at half resolution while they glide. The pictures of a page also overlap by a row, so no gap shows where they meet.
- No more black bands where the page comes in during a fast swipe, on a terminal far away or right after the pane regains focus. A swipe faster than the link can carry shows blank paper there until the page arrives, as Preview does.
- Zoomed in past the pane, a fast swipe in Herdr no longer leaves black regions. pdfview keeps at most 30 million pixels in the terminal, under the 128 MiB Herdr holds.
- The ten pages sent ahead are all in 15 shades or colors, so a glide never shows a rough one. At fit width or in a large pane, only about 4 of them fit: flipping quickly past them, each turn waits for its page, about 50 ms in Herdr.
- `bench/scroll.py` says how smooth scrolling is, from a `PDFVIEW_TRACE` log or a swipe it makes itself.

## 0.5.0 (2026-12-17)

- Select text on the page with the mouse: drag over it, and it is on the clipboard when you let go. `Esc` or a click removes the highlight.

## 0.4.1 (2026-12-17)

- kitty and Ghostty are tested now, on Linux. The README lists [the keys that open a web link](https://github.com/bstellato/pdfview#web-links) in each terminal.
- pdfview is on PyPI: `uv tool install pdfview` or `pipx install pdfview`, on Linux and macOS.

## 0.4.0 (2026-12-16)

- Smooth scrolling: the mouse wheel and the trackpad glide through the document, and one page follows the other. Before, every step jumped by a quarter of the page or turned it. `j` and `k` glide down the page too.
- The wheel and the trackpad also scroll sideways when the page is wider than the pane.
- On a slow link, a page turn no longer waits for one large image: pages go out in bands of ten rows.

## 0.3.1 (2026-12-16)

- Messages, copied links, and what you type now show in a row of their own below the bar, as in Neovim. The bar always names the section, and it lines up with Neovim's in a pane next to it.
- Forward search highlights the whole line where it marked only a part: the first line of a proof, and many lines of equations and tables. A caption no longer highlights its whole figure.
- A double-click no longer leaves a hidden Neovim running when vimtex is not loaded.

## 0.3.0 (2026-12-16)

- LaTeX forward search: from the line under the cursor in your editor to its place in the PDF, highlighted. The editor runs `pdfview --synctex-forward LINE:COLUMN:FILE.tex FILE.pdf`.
- LaTeX backward search: a double-click opens the source line in the Neovim that has the project open with vimtex, or in the editor that `PDFVIEW_EDITOR` names.
- The README explains [how to set up both](https://github.com/bstellato/pdfview#latex-forward-and-backward-search), with vimtex and other editors.
- Changed keys: during a search, `n` goes to the next match and `N` to the one before, also within a page. `:noh` ends the search, and `n` turns pages again. Until now `n` always turned the page, and `N` went to the next page with a match.
- Search matches are light blue instead of yellow, the current one is darker, and the text under them keeps its contrast.
- Clicks are exact to the pixel in terminals that report it (Herdr does), instead of to the cell.
- Memory no longer grows with every page visited: a long scanned document could take several gigabytes.

## 0.2.1 (2026-12-16)

- The license is MIT now. Version 0.2.0 was released under AGPL-3.0-or-later.
- Quitting after `t` (page text) brings back what the terminal showed before pdfview, as it already did otherwise.
- Page text joins words hyphenated at a line end, and shows `�` instead of control codes like `^W` for symbols whose font does not name them.

## 0.2.0 (2026-12-16)

The first release.

- Shows PDF pages as images through the kitty graphics protocol, made for Herdr panes, also when the app runs on another machine.
- Turning a page is instant: up to ten pages are sent ahead in the direction of reading. Scrolling fast shows rough pages that sharpen when you stop, and a slow link skips pages instead of falling behind.
- Table of contents (`c`) with folding and a filter. The bottom line names the section you are in.
- Links: a click follows a link inside the document, Cmd-click opens a web link in the browser, `f` labels the links for the keyboard, and `Ctrl-o` goes back.
- Search (`/`), zoom, fit to width, page text in `less` (`t`), dark pages (`d`), and automatic reload when the file changes.
- `pdfview --check-terminal` tests what a terminal supports.
