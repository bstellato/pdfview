# pdfview

Read PDFs in the terminal. Made for [Herdr](https://herdr.dev) panes, also with the app
on another machine.

![pdfview turning pages, searching, zooming, and following links in a terminal](https://github.com/user-attachments/assets/9efe7c29-0515-4b74-8dd7-7f5b48e175b1)

<sub>On screen: [Convex Optimization](https://web.stanford.edu/~boyd/cvxbook/) by Boyd and
Vandenberghe, and the [OSQP paper](https://arxiv.org/abs/1711.08013).</sub>

## Features

- **Fast page turns.** The next ten pages are sent ahead while you read. Scroll fast and
  you see rough pages, which sharpen when you stop.
- **Links.** Click to follow one, Cmd-click to open a web link in the browser, or label
  them all with `f` and type. `Ctrl-o` goes back.
- **Table of contents** with folding and a filter. The bottom line names the section you
  are reading.
- **Search** with highlighted matches; `n` and `N` step through them.
- **Dark pages** in the colors of your terminal.
- **Live reload** when the file changes, for example after a LaTeX build.
- **LaTeX, both ways.** From a line in your editor to its place in the PDF, highlighted, and
  with a double-click from the PDF to the source line.
- Zoom, fit to width, and the page's text in `less` to select and copy.
- Vim-like keys and a bottom line like Neovim's lualine.

## Compatibility

pdfview draws each page as an image with the
[kitty graphics protocol](https://sw.kovidgoyal.net/kitty/graphics-protocol/). It works in
Herdr, where fancy-cat and tdf [do not](#related-projects), because it asks little of the
terminal:

- It does not need an answer to the graphics capability query.
- It reads the size of a cell (`CSI 16 t`), not the pixel size of the window.
- It sends each page as one compressed PNG and keeps it under 2.5 MB, rendering coarser
  when needed.

Other terminals with this protocol, such as kitty and Ghostty, should work too but are not
tested. `pdfview --check-terminal` [shows what yours can do](#checking-a-terminal).

## Install

On a Mac with Apple silicon:

```sh
brew install bstellato/tap/pdfview
pdfview paper.pdf [page]
```

Anywhere else, or for the newest code on `main`:

```sh
uv tool install git+https://github.com/bstellato/pdfview
```

From a checkout: `uv tool install -e .`, or `uv run pdfview paper.pdf`.

## Keys

| Keys | Action |
|---|---|
| `n` `p`, space, arrows, PgUp/PgDn | next / previous page |
| `12` then Enter or `g`; `g`, `G` | go to page; first, last |
| `+` `-` (or `i` `o`), `0` | zoom in, out, reset |
| `w` | fit width / fit page |
| `h` `j` `k` `l`, mouse wheel | pan; `j`/`k` turn the page at the edge |
| click | follow a link |
| Cmd-click | open a web link in the browser |
| double-click | open the LaTeX source of this spot in the editor |
| `f` | label the links on the page, then type a label |
| `c` | table of contents (also `:toc`) |
| `Ctrl-o`, `Tab` | back, forward after a jump |
| `/`, then `n` `N` | search, next / previous match; `:noh` ends it, and `n` turns pages again |
| `d` | dark page: recolor paper and ink to the pane's colors |
| `t` | page text in `less`, to select and copy |
| `r` | reload; also automatic when the file changes |
| `Ctrl-g` | show the file's path and page count (also `:f`) |
| `:` | command line: `:12`, `:150%`, `:noh` (no highlights), `:help`, `:q` |
| `q` | quit |

A click on a link inside the document jumps to its target. A web link opens in
your browser with Cmd-click, right on the page (Ctrl-click in some terminals):
the cells under the image carry it as a terminal hyperlink (OSC 8). That works
also when the viewer runs on another machine. A plain click copies the link to
the clipboard (OSC 52) and shows it on the bottom line.

The table of contents takes the place of the page. `j`/`k`, `g`/`G`, PgUp/PgDn, and
the wheel move; `h`/`l` fold and unfold; `/` filters by words in the title. Enter or
a click jumps to the section, `q` closes. It opens on the section you are in, which
the bottom line names while you read. A long outline starts folded except around
that section.

The bottom line uses Herdr's graphite or paper colors, whichever fits the pane's background.

## LaTeX: between the source and the page

With [vimtex](https://github.com/lervag/vimtex), `:VimtexView` (`\lv`) shows the line under
the cursor in the pdfview that has the PDF open. In Neovim's `init.lua`:

```lua
vim.g.vimtex_view_method = 'general'
vim.g.vimtex_view_general_viewer = 'pdfview'
vim.g.vimtex_view_general_options = '--synctex-forward @line:@col:@tex @pdf'
```

Open the PDF in a pane next to the editor first: pdfview cannot open one by itself. `Ctrl-o`
goes back to where you were, `:noh` removes the highlight. When something is missing, Neovim
shows why.

Double-click in the PDF to go the other way: the Neovim that has the project open jumps to
the source line. This needs no setup with vimtex. You switch to the editor's pane yourself.

Any other editor can run the same command:

```sh
pdfview --synctex-forward LINE:COLUMN:FILE.tex FILE.pdf
```

and `PDFVIEW_EDITOR` sets what a double-click runs, with `%l` for the line and `%f` for the
file, for example `PDFVIEW_EDITOR='code --goto %f:%l'`.

It needs the `synctex` command, which TeX Live has, and a PDF compiled with `-synctex=1`,
which vimtex does by default. The editor and pdfview must run on the same machine. On
`pdflscape` pages you get the page without a highlight, and a double-click finds nothing,
because SyncTeX does not know that the text is turned. A source line on which TeX ended a page may show that page's footer.

## Known limits

- The first view of a page you jump to still has to travel. The next ten pages and
  the previous one are sent while you read, so turning to them sends nothing. The
  far ones are rough and sharpen when you stop. On a slow link, pages you scroll
  past may be skipped.
- If the screen ever looks wrong, `r` redraws it from scratch. `PDFVIEW_AHEAD=0`
  turns sending ahead off.
- `PDFVIEW_QUALITY` sets image pixels per display pixel. The default is 1 on a
  high-density display, where the page then shows pixel for pixel, and 2 otherwise.
- No text selection on the page itself; use `t`.

## Checking a terminal

```sh
pdfview --check-terminal
```

This shows a few images (one step, uploaded then placed, 2, 5, and 12 MB), asks
for a click, and tries the clipboard and a hyperlink. After each it asks whether
it worked. The answers go to `~/.local/state/pdfview/terminal-check.json`. Run it
after a Herdr update to see which limits have lifted.

A password-protected file asks for its password at start.

## Development

```sh
uv run ruff check
uv run pytest --cov
```

CI runs both on Linux and macOS for every pull request, and weekly against the
newest dependencies.

The code is split so that most of it is tested without a terminal: `layout.py`
(geometry), `term.py` (escape sequences and input parsing), `statusline.py`
(the bottom line), `document.py` (PDFium), `synctex.py` (source lines), `remote.py` (messages
from editors), and `viewer.py` (state and keys, with
output and pane size passed in). `tests/test_keys.py` drives the viewer as a
state machine. `tests/test_viewer.py` runs the real program in a pty and reads
the escape sequences it writes. `tests/pdfgen.py` writes the test PDFs by hand,
so every link, rotation, and outline entry is known. CI fails under 90% coverage.

`bench/bench.py` measures render time and image size. `PDFVIEW_TRACE=file` logs
every image a session sends.

[demo/](demo/README.md) has the script that makes the GIF at the top, and how to publish a new one.

To release: set the version with `uv version X.Y.Z`, add its section to
[CHANGELOG.md](CHANGELOG.md), and merge that. Then tag the commit on `main`
(`git tag vX.Y.Z && git push origin vX.Y.Z`). A workflow tests the tag, builds it, and
publishes the GitHub release with the changelog section as its notes. The
[Homebrew tap](https://github.com/bstellato/homebrew-tap) picks it up within a day, or
at once with `gh workflow run update.yml --repo bstellato/homebrew-tap`.

The roadmap is in [PLAN.md](PLAN.md).

## Related projects

[fancy-cat](https://github.com/freref/fancy-cat) and [tdf](https://github.com/itsjunetime/tdf)
are PDF viewers for terminals such as kitty and Ghostty. In a Herdr pane neither shows
a readable page: fancy-cat 0.6.0 stops at the start, and tdf 0.5.0 falls back to block
characters. The causes are limits of Herdr, not bugs in the viewers. Measured on 2026-12-15
with herdr-core 0.1.23:

1. The core does not answer the kitty graphics capability query, so a viewer that asks
   concludes that there are no graphics.
2. The core reports the pane's size in pixels as 0x0.
3. Large images are dropped: a 3 MB image showed, a 12 MB one did not and removed the
   images already on screen. fancy-cat sends about 10 MB of raw pixels per page.

A later Herdr may lift them.

## License

MIT, see [LICENSE](LICENSE).

pdfview renders with [PDFium](https://pdfium.googlesource.com/pdfium/) through
[pypdfium2](https://github.com/pypdfium2-team/pypdfium2) and draws with
[Pillow](https://python-pillow.org); both are permissively licensed.
