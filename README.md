# pdfview

Read PDFs in the terminal. Made for [Herdr](https://herdr.dev) panes, also with the app
on another machine. Works in kitty and Ghostty too.

![pdfview turning pages, scrolling, searching, selecting text, following links, and jumping between LaTeX source and PDF in a terminal](https://github.com/user-attachments/assets/c5d801f2-c452-46c5-b8c0-de43f9539a76)

<sub>On screen: [Convex Optimization](https://web.stanford.edu/~boyd/cvxbook/) by Boyd and
Vandenberghe, and the [OSQP paper](https://arxiv.org/abs/1711.08013).</sub>

## Features

- **Smooth scrolling** from page to page with the mouse wheel or a trackpad.
- **Fast page turns.** The next ten pages are sent ahead while you read. Go fast and
  you see rough pages, which sharpen when you stop.
- **Links.** Click to follow one, Cmd-click to open a web link in the browser, or label
  them all with `f` and type. `Ctrl-o` goes back.
- **Table of contents** with folding and a filter. The bar names the section you
  are reading.
- **Select and copy text** with the mouse, right on the page.
- **Search** with highlighted matches; `n` and `N` step through them.
- **Dark pages** in the colors of your terminal.
- **Live reload** when the file changes, for example after a LaTeX build.
- **LaTeX, both ways.** From a line in your editor to its place in the PDF, highlighted, and
  with a double-click from the PDF to the source line.
  [Setup for vimtex and other editors](https://github.com/bstellato/pdfview#latex-forward-and-backward-search).
- Zoom, fit to width, and the page's text in `less`.
- Vim-like keys, a bar like Neovim's lualine, and a row for messages below it, so the two line up
  side by side.

## Compatibility

pdfview draws each page as an image with the
[kitty graphics protocol](https://sw.kovidgoyal.net/kitty/graphics-protocol/). It works in
Herdr, where fancy-cat and tdf [do not](https://github.com/bstellato/pdfview#related-projects), because it asks little of the
terminal:

- It does not need an answer to the graphics capability query.
- It reads the size of a cell (`CSI 16 t`), not the pixel size of the window.
- It sends each page as one compressed PNG and keeps it under 2.5 MB, rendering coarser
  when needed.

It also works in kitty and Ghostty: tested on Linux, with kitty 0.45, Ghostty 1.3, and pdfview
0.4.0. Other terminals with this protocol may work but are not tested.
`pdfview --check-terminal` [shows what yours can do](https://github.com/bstellato/pdfview#checking-a-terminal).

## Install

On a Mac with Apple silicon:

```sh
brew install bstellato/tap/pdfview
pdfview paper.pdf [page]
```

On Linux, or on any Mac, with [uv](https://docs.astral.sh/uv/) (or `pipx install pdfview`):

```sh
uv tool install pdfview
```

The newest code on `main`: `uv tool install git+https://github.com/bstellato/pdfview`.

From a checkout: `uv tool install -e .`, or `uv run pdfview paper.pdf`.

## Keys

| Keys | Action |
|---|---|
| `n` `p`, space, arrows, PgUp/PgDn | next / previous page |
| `12` then Enter or `g`; `g`, `G` | go to page; first, last |
| `+` `-` (or `i` `o`), `0` | zoom in, out, reset |
| `w` | fit width / fit page |
| `h` `j` `k` `l` | pan; `j`/`k` turn the page at the edge |
| mouse wheel, trackpad | scroll through the pages; sideways when the page is wider than the pane |
| drag | select text, and copy it when you let go; `Esc` or a click removes the highlight |
| click | follow a link |
| Cmd-click | open a web link in the browser; [other keys](https://github.com/bstellato/pdfview#web-links) in kitty, Ghostty, and on Linux |
| double-click | open the LaTeX source of this spot in the editor |
| `f` | label the links on the page, then type a label |
| `c` | table of contents (also `:toc`) |
| `Ctrl-o`, `Tab` | back, forward after a jump |
| `/`, then `n` `N` | search, next / previous match; `:noh` ends it, and `n` turns pages again |
| `d` | dark page: recolor paper and ink to the pane's colors |
| `t` | page text in `less` |
| `r` | reload; also automatic when the file changes |
| `Ctrl-g` | show the file's path and page count (also `:f`) |
| `:` | command line: `:12`, `:150%`, `:noh` (no highlights), `:help`, `:q` |
| `q` | quit |

A click on a link inside the document jumps to its target.

The bar uses Herdr's graphite or paper colors, whichever fits the pane's background.

### Web links

A plain click on a web link copies it to the clipboard (OSC 52) and shows it on the last line.
To open it in your browser, hold the keys that your terminal uses for links:

| Terminal | Mac | Linux |
|---|---|---|
| Herdr | Cmd-click | Ctrl-click |
| Ghostty | Cmd-Shift-click | Ctrl-Shift-click |
| kitty | Ctrl-Shift-click | Ctrl-Shift-click |

The cells under the image carry the link as a terminal hyperlink (OSC 8), so this also works
when the viewer runs on another machine.

### Table of contents

The table of contents takes the place of the page. `j`/`k`, `g`/`G`, PgUp/PgDn, and
the wheel move; `h`/`l` fold and unfold; `/` filters by words in the title. Enter or
a click jumps to the section, `q` closes. It opens on the section you are in, which
the bar names while you read. A long outline starts folded except around
that section.

## LaTeX: forward and backward search

- **Forward:** from the line under the cursor in your editor to its place in the PDF, highlighted.
- **Backward:** double-click in the PDF, and your editor jumps to the line that made that text.

Both use SyncTeX. You need the `synctex` command, which comes with TeX Live and MacTeX, and
the editor and pdfview must run on the same machine.

![Neovim and pdfview side by side: from a source line to the page, and back with a double-click](https://github.com/user-attachments/assets/4f5a07a0-24fa-4dcb-85c9-eba126a26044)

### Neovim with vimtex

1. Make pdfview the viewer of [vimtex](https://github.com/lervag/vimtex), in `init.lua`:

   ```lua
   vim.g.vimtex_view_method = 'general'
   vim.g.vimtex_view_general_viewer = 'pdfview'
   vim.g.vimtex_view_general_options = '--synctex-forward @line:@col:@tex @pdf'
   ```

   or in `init.vim`:

   ```vim
   let g:vimtex_view_method = 'general'
   let g:vimtex_view_general_viewer = 'pdfview'
   let g:vimtex_view_general_options = '--synctex-forward @line:@col:@tex @pdf'
   ```

   With lazy.nvim, put these lines in vimtex's `init` function and set `lazy = false`.
   Backward search does not work when vimtex is loaded lazily.

2. Open the paper in Neovim and compile it with `\ll`. vimtex turns SyncTeX on by itself.
3. Open the PDF in a pane next to it: `pdfview main.pdf`. pdfview cannot open a pane by itself.
4. **Forward:** `\lv` in Neovim. In pdfview, `Ctrl-o` goes back to where you were and `:noh`
   removes the highlight.
5. **Backward:** double-click a word in pdfview. This needs no setup: vimtex finds the Neovim
   that has the paper open, also when the line is in an `\input` file. You switch to its pane
   yourself.

`\` stands for your local leader key, if you set another one.

With Vim instead of Neovim, forward search is the same. For backward search, set
`PDFVIEW_EDITOR` (below) to the `vim` command in `:help vimtex-synctex-inverse-search`.

### Other editors

Forward: let the editor run this command, with the line and column of the cursor (0 if it does
not know the column). It talks to the pdfview that has the PDF open.

```sh
pdfview --synctex-forward LINE:COLUMN:FILE.tex FILE.pdf
```

Backward: `PDFVIEW_EDITOR` is the command that a double-click runs, with `%l` for the line and
`%f` for the file. Set it where you start pdfview, for example for VS Code:

```sh
export PDFVIEW_EDITOR='code --goto %f:%l'
```

Compile with `-synctex=1`, for example `latexmk -pdf -synctex=1 main.tex`.

### When it does not work

Messages about forward search appear in Neovim, or on stderr. Those about backward search
appear on pdfview's last line.

| You see | What to do |
|---|---|
| `no main.synctex.gz yet` | Compile again: the PDF was made without SyncTeX, or the file was deleted. |
| `main.pdf is not open in pdfview` | Open it in a pane, from the folder where vimtex writes it. |
| `main.tex:12 is not in the PDF` | The line makes no text, for example in the preamble. |
| `... does not exist: compile again` | The paper was moved after it was compiled. |
| The last line shows `main.tex:12`, but the editor stays | No Neovim has the paper open, or vimtex is loaded lazily. |

Two limits come from SyncTeX. On `pdflscape` pages, forward search shows the page without a
highlight and backward search finds nothing. For a source line on which TeX ended a page,
forward search may highlight that page's footer.

## Known limits

- The first view of a page you jump to still has to travel. The next ten pages and
  the previous one are sent while you read, so turning to them sends nothing. The
  far ones are rough and sharpen when you stop. On a slow link, pages you scroll
  past may be skipped.
- If the screen ever looks wrong, `r` redraws it from scratch. `PDFVIEW_AHEAD=0`
  turns sending ahead off, and with it the smooth scrolling.
- `PDFVIEW_QUALITY` sets image pixels per display pixel. The default is 1 on a
  high-density display, where the page then shows pixel for pixel, and 2 otherwise.
- Copied text is what the PDF has: words and paragraphs are fine, but a formula comes out in
  pieces, and a scan without a text layer has nothing to select.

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
(the bar and the messages), `document.py` (PDFium), `synctex.py` (source lines), `remote.py` (messages
from editors), and `viewer.py` (state and keys, with
output and pane size passed in). `tests/test_keys.py` drives the viewer as a
state machine. `tests/test_viewer.py` runs the real program in a pty and reads
the escape sequences it writes. `tests/pdfgen.py` writes the test PDFs by hand,
so every link, rotation, and outline entry is known. CI fails under 90% coverage.

`bench/bench.py` measures render time and image size. `PDFVIEW_TRACE=file` logs
every image a session sends and every frame of a glide. `bench/scroll.py` reads such
a log and says how smooth scrolling was; with `--swipe` it makes its own.

[demo/](https://github.com/bstellato/pdfview/blob/main/demo/README.md) has the script that makes the GIF at the top, and how to publish a new one.

To release: set the version with `uv version X.Y.Z`, add its section to
[CHANGELOG.md](https://github.com/bstellato/pdfview/blob/main/CHANGELOG.md), and merge that. Then tag the commit on `main`
(`git tag vX.Y.Z && git push origin vX.Y.Z`). A workflow tests the tag, builds it, and
publishes it on PyPI and as a GitHub release with the changelog section as its notes. The
[Homebrew tap](https://github.com/bstellato/homebrew-tap) picks it up within a day, or
at once with `gh workflow run update.yml --repo bstellato/homebrew-tap`.

What comes next is in [ROADMAP.md](https://github.com/bstellato/pdfview/blob/main/ROADMAP.md), and the design
notes behind what is done are in [PLAN.md](https://github.com/bstellato/pdfview/blob/main/PLAN.md).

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

MIT, see [LICENSE](https://github.com/bstellato/pdfview/blob/main/LICENSE).

pdfview renders with [PDFium](https://pdfium.googlesource.com/pdfium/) through
[pypdfium2](https://github.com/pypdfium2-team/pypdfium2) and draws with
[Pillow](https://python-pillow.org); both are permissively licensed.
