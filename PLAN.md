# Plan and design notes

What comes next, then what was done and why, with the measurements behind each decision.
Each piece of work is one pull request with CI green. `CHANGELOG.md` has what each release
brought.

## Open

- [ ] **Bands full of photos.** A sharp band of a slide full of photos can pass 1.5 MB. One
  slide on screen then holds more than the 2.5 MB pdfview lets Herdr hold, and nothing is
  sent ahead. A cap on the size of a band, rendering it coarser, would fix it.
- [ ] **Report upstream.** What is left for Herdr: the pane's pixel size is 0x0,
  images over about 3 MB are dropped, and attached clients get no image replay
  (check this one in the app first). None of it blocks us now. Workarounds to drop once Herdr
  is fixed:
  - Images over about 3 MB are dropped: `MAX_PNG` and `HELD_BYTES` in `viewer.py`.
  - The oldest hidden images are dropped once it holds 128 MiB: `HELD_PIXELS`.
  - An edge drawn a fraction of a pixel short, or a frame shown half done: bands overlap by a
    row (`layout.py`, 9% more data on every terminal), and `show()` places pictures in the
    order the page moves.
  - The color of the cells on the edge stretched into the pane's border: `paper_cells()`
    keeps off them.
- [ ] **homebrew-core.** Core asks for a stable release history and a
  minimum of public interest (stars, forks, watchers), and it builds every
  dependency from source. Apply once the tool has both; until then the tap is
  the supported route. Core has no PDFium formula, so getting in would mean
  packaging PDFium there first or a core-only build on another engine.
- Smaller ones, noted below where they came up:
  - Scrolling (3): pick half resolution from the speed of a glide and the size of its bands,
    before a receipt says the link is slow. Time the link without pdfview's own delay: it
    reads high, and under about 1.4 MB/s glides go back to half resolution. Render in a
    background thread, for slides full of pictures.
  - Forward search (6): about 2% of the source lines end a page, and for those the highlight
    lands on the footer.
  - Selecting (7): scroll by dragging to the edge of the pane, and select a word (a
    double-click opens the LaTeX source now).

## Later, not planned yet

- Two-page layout.
- A hook in the dotfiles (Brewfile entry, opener for PDF links agents print).

## 1. Continuous integration

- [x] GitHub Actions workflow (`.github/workflows/ci.yml`) on every push to
  `main` and every pull request.
  - Matrix: `ubuntu-latest` and `macos-latest`; Python 3.11 and 3.15 (oldest
    supported and newest).
  - Steps: `uv sync --locked`, `uv run ruff check`, `uv run pytest --cov`.
  - The pty tests need no real terminal, so they run on the hosted runners.
    They wait on conditions with a 10 s timeout, not on fixed sleeps.
- [x] Weekly scheduled run (Mondays) with the newest dependencies
  (`uv sync --upgrade`), so an upstream release that breaks rendering or links
  shows up within a week. GitHub pauses schedules after 60 days without
  repository activity; the run's failure email is the signal to look.
- [x] Coverage in the job summary, including the viewer process the pty tests
  start. Floor at 75% (measured 80%); raise it in step 2.
- [x] `main` requires the `ci` check; work goes through pull requests. The rule
  does not bind the repository admin, so an emergency push stays possible.

## 1b. PDF engine: PyMuPDF to pypdfium2

- [x] Replace PyMuPDF with pypdfium2 (PDFium) plus Pillow for drawing.

Why: PyMuPDF 2.x (October 2026 on) hard-depends on onnxruntime, numpy, and its
layout and LLM packages. That is a 257 MB install with no Python 3.15 wheels,
and staying on the 1.x line meant depending on a branch with an unknown future.
pypdfium2 has no dependencies and one wheel for every Python version.

What it took: links are read through PDFium's low-level API, and labels,
highlights, and the dark page are drawn with Pillow. `document.py` hands out
all geometry in view space (top-left origin, rotation applied), and a test
checks a link on a rotated page against the ink under it. On the 37-page test
document both engines find the same 418 links.

Known differences: the `t` text view is in file order (PyMuPDF could sort by
position); only PDF is supported (no EPUB or comic archives); page PNGs are
about 40% larger than MuPDF's encoder made them, which step 3 addresses.

## 2. Unit tests

Done on 2026-12-15: 309 tests, 97% coverage, 27 s (the pty tests take most of it).
Before, most logic sat inside `Viewer`, next to the terminal I/O, so it could only
be tested through a pty.

- [x] Split the pure logic out of `Viewer`, with no behavior change:
  - `layout.py`: pane size, cell size, page size, zoom, pan in; box and clip out.
  - `term.py`: kitty image framing, reply parsing, key tokenizing, mouse events.
  - `statusline.py`: bar text and colors from a plain state record.
  - `Viewer` keeps state, key handling, and the event loop.
- [x] Unit tests on those modules (fast, no pty):
  - Layout: fit page and fit width, zoom limits, pan clamping, pages wider or
    taller than the pane, one-cell panes.
  - Click mapping: screen cell to page point and back, at every zoom and pan.
  - Image framing: 4096-byte chunks, `m=1`/`m=0` flags, and that the chunks
    decode back to the same PNG. Only the one-step `a=T` form may appear; that
    is the Herdr compatibility contract and gets its own test.
  - Size guard: a page over the 2.5 MB limit is rendered coarser.
  - Reply parsing: cell size, colors, theme change, also mixed with key presses
    in one read and split across two reads.
  - Status bar: every mode, truncation at narrow widths, both palettes, the
    hyperlink wrapper.
  - Key handling as a state machine: counts, jump history, hints with more than
    26 links, command parsing.
- [x] Document tests: rotated pages, named destinations, links to other files,
  encrypted and damaged files, a file replaced while open, search across pages.
- [x] More pty tests for what only the full program shows: resize, reload on
  file change, the pager and return from it, clean terminal state after SIGTERM,
  the password prompt.
- [x] Target: 90% line coverage, measured in CI (`fail_under = 90`).

What CI cannot test is Herdr itself. For that:

- [x] `pdfview --check-terminal`: shows a few image variants and asks y/n after
  each (one-step PNG, upload then place, large image, mouse click, clipboard,
  hyperlink). It saves the answers to a file. Run it after a Herdr update to
  learn which limits have lifted.

Found while writing the tests, and fixed: a file rewritten while open (a LaTeX
rebuild) broke the next page turn, because PDFium reads lazily. The document is
now read whole, and a failed reload keeps the open document. Links into other
files were treated as links to a page of this one; they are skipped now.

## 3. Speed

Done on 2026-12-15. Measured through herdr-core with an attached client, 97x40
cells of 18x41 pixels, on a color document of mixed text and figures:

| Step | Before | After |
|---|---|---|
| Page turn after a pause | 800 kB | 0.4 kB (the image went out during the pause) |
| Back to the page before | 800 kB | 0.4 kB |
| 10 turns, 30 ms apart | 7.9 MB | 3.2 MB |
| Render and encode, per page | 34 ms | 13 ms |

- [x] **Measure first.** `PDFVIEW_TRACE=file` and `bench/bench.py`.
- [x] **Send the next page ahead.** The earlier blank pages came from clearing the
  screen between upload and place, which drops every image. Page turns no longer
  clear. The core forwards an upload at once and a later `place` is 76 bytes.
  It does not replay images to a client that attaches later (`hc attach`), so
  uploads are forgotten when the pane regains focus and after two minutes.
- [x] **Send less.** One image pixel per display pixel instead of three, rendered
  to exactly the box so nothing is resampled. Grayscale for pages without color.
  Row filters made files 10 to 15% larger, so rows stay unfiltered.
- [x] **Show something at once.** While pages flip by, half resolution; the sharp
  page follows when the keys rest.
- [x] **Drop stale work.** Keys that queue up during a draw are handled together,
  then drawn once.
- [x] **Scroll fast without falling behind** (2026-12-16). One page ahead was not
  enough for a burst of turns, and on a slow link (a Tailscale relay, for example)
  the sharp pages sent in between queued up in front of the next key press.
  - Ten pages go ahead in the direction of reading, the far ones rough: half
    resolution in 16 colors, 39 kB instead of 112 kB.
  - Only the app answers a graphics query, not the core, so a query after each image
    is a receipt. At most about 100 kB is on its way at a time; when the link cannot
    keep up, pages are skipped and the page number still follows at once.
  - Sharp pages wait until the keys have rested for 0.3 s.
  - A `place` of an image the terminal has lost reports it, and the page is sent again.

  Waiting time per turn, worst in the run, through herdr-core with a slowed client:

  | Link | Turns | Before | After |
  |---|---|---|---|
  | 2.5 MB/s | 8, 200 ms apart | 186 ms | 1 ms |
  | 2.5 MB/s | 15, 33 ms apart | 461 ms | 1 ms |
  | 1 MB/s | 8, 200 ms apart | 2003 ms | 1 ms |
  | 1 MB/s | 15, 33 ms apart | 1836 ms | 181 ms |
- Dropped: rendering in a background worker. At 13 ms per page it would not show.

- [x] **Smooth scrolling** (2026-12-16). Scrolling sends no images, only which part of them
  to show where, 60 times a second.
  - The protocol handles everything in order, so a frame waits for the picture sent before it.
    In a session in Herdr, a 230 kB picture took 143 ms, and the glide stopped for as long.
    Pages are cut into bands of ten rows for that reason.
  - An image can only be placed on whole cells. Bands have a row in common, and pages an
    empty row around them, so two pictures always meet between two rows (`layout.py`).
  - Bands are as wide as the page, up to three times the pane. As wide as the pane, a step
    sideways replaced all of them, and in Herdr the edges between them showed.
  - While it glides, one picture at a time is on its way, and at most one is drawn per frame
    (under 10 ms for a paper; 38 ms for the slowest 3% of the bands in 60 large files).
    On a link that takes more than 0.5 s per MB, that picture is a rough one.

  Longest stop in a swipe of 90 events, at full width, with the far end slowed down:

  | Link | One picture per page | Bands | Also by link speed |
  |---|---|---|---|
  | 1.6 MB/s | 131 ms | 68 ms | 33 ms |
  | 10 MB/s | 30 ms | 27 ms | 29 ms |

- [x] **Smoother scrolling, and no lines across the page** (2026-12-18). `bench/scroll.py`
  measures it, from a `PDFVIEW_TRACE` log of a real swipe or with a terminal played in a pty.
  - The glide eased toward its target with a lag that decayed by e every 0.11 s. Each wheel
    event set off a new burst, so at 10 events a second the speed swung between 740 and
    1760 px/s, and the page crept on for 0.6 to 0.9 s after the last one. Each step now has
    its own curve: it starts at the speed the screen has, ends at rest on its target, and lasts
    three times the usual gap between steps (0.1 to 0.25 s). The speed holds within 1180 and
    1260 px/s, and the page stops 0.1 to 0.25 s after the last step. Steps that arrive
    together (a trackpad flick) count as one.
  - Frames were timed from the frame before, so they came every 18 to 19 ms, out of step with
    a 60 Hz display. They are on a fixed beat now. macOS also woke pdfview up to half a
    timeout late (timer coalescing): 5% of the frames came after 23 to 25 ms. Short waits go
    in shrinking steps, and the worst frame comes after 17.5 ms.
  - The lines were not in the pictures: each band is the same as the page rendered whole, to
    2/255. Two things drew them. A half-resolution band next to a sharp one shows its edge;
    while it glides, a picture on screen is now sharp on a link under 0.1 s per MB, in 15
    shades (or 16 colors) under 1 s per MB, and at half resolution only beyond. Half
    resolution frames in a fast swipe at 1.6 MB/s: 36 to 74 before, none now. The 15-shade
    seam is not visible at 1 pixel per pixel. And a terminal that shows a frame half done
    leaves a gap of a row between a band that moved and one that did not yet. Each frame now
    places its pictures in the order the page moves, so the gap is covered by the band before.
  - While it glides, only what shows and the pane after it are sent. Rough pages for page turns
    went too, and held up frames behind them: in a fast swipe at 1.6 MB/s, 620 kB went out
    instead of 387.
  - Thin lines still flashed in Herdr, so bands now overlap by a row on screen: each has the
    first two rows of the next one (9% more data), and its picture covers the first row of the
    next band. Where two pictures meet, one is always under the other, and an edge drawn a
    fraction of a pixel short shows no background. A selection's tint keeps to its own rows.
  - Empty bands flashed where the page came in, at the bottom or the top, more often in fast
    swipes. `bench/scroll.py --delay 30 --cold` shows them: answers that take 30 ms, and a swipe
    right after the pane regains focus, when nothing sent ahead counts. A glide sent one picture
    and waited for its answer before the next, about 20 a second, and a fast flick outran that.
    It now keeps up to a frame of the link busy whatever the answers do, and sends what comes
    next. (Asking first for what is missing on screen did nothing measurable: the frame that
    shows it sends it.) The link's speed was also timed from
    the last answer instead of from the send, and read 3.2 s per MB on a link of 0.6: pictures
    went out at half resolution again. Each is now timed from its own send.

    Frames per swipe, at 1.6 MB/s with answers 30 ms late, in the bench's six swipes. 0.5.0 was
    measured with trace lines added to it and nothing else changed:

    | | 0.5.0 | Now |
    |---|---|---|
    | With a half-resolution band | 392 to 399 | 0 |
    | Same, right after focus | 560 to 573 | 0 |
    | With an empty band, fast flicks right after focus | 78 to 81 | 8 to 28 |
    | Slowest 5% of the time between frames, as written | 24 to 25 ms | 17 ms |
    | Same, at the terminal | 23 to 25 ms | 17 ms down, 30 to 37 up and after focus |
    | Image data sent, without focus changes | 3.2 MB | 4.6 to 4.9 MB |

    Bands in 15 shades at full resolution carry half as much again as half-resolution ones,
    and a frame waits behind them on the link: scrolling up, or right after focus, the slowest
    frames reach the terminal later than before.

    A flick of 12,000 px/s right after focus still outruns a 1.6 MB/s link: it needs about
    37 bands a second in 15 colors. A frame also waits for each picture sent before it, 12 to
    25 ms on that link, so frames come less evenly while pictures go out.
  - Large files: a 714-page book, a thesis, and two slide decks of 20 and 189 pages full of
    pictures. Frames keep the beat (the slowest 5% within 17 ms). On the decks a band in 15
    colors takes 17 ms to render, up to 45, and the odd frame of a swipe comes 25 to 90 ms late.
    Sending all ten pages ahead in 15 colors, instead of three and the rest at half
    resolution, keeps those late frames rarer: the half-resolution bands had to be rendered
    again mid-swipe. It takes twice the pixels, and under Herdr's limit (below) only about 4
    pages fit ahead at fit width or in a large pane, 10 at fit page. Flipping quickly past them,
    each turn waits for its page (80 kB, 50 ms on Herdr's link). Tried: three pages sharp and
    the rest rough, as before; then the slowest 5% of the frames of a fast swipe at fit page
    reach the terminal after 30 to 39 ms instead of 17. Also tried: rough pages first, then 15
    colors while there is room. No turn waits, but a swipe back up shows the rough ones left
    behind (56 half-resolution frames in one).
  - Zoomed in past the pane, fast swipes in Herdr showed large black regions. Replaying
    pdfview's own output into Herdr showed why: once it holds about 128 MiB of pictures, at 4
    bytes a pixel, Herdr drops the oldest ones not on screen without a word. pdfview kept up to
    60 million pixels, sized for kitty and Ghostty. It keeps 30 million now (`HELD_PIXELS`).
  - Faster than the link. In Herdr, swipes that peak at 25,000 to 47,000 px/s uncover a band
    every frame or two, and a band of a page with figures is 60 to 70 kB in 15 colors: the link
    carries one in 40 ms. Until the next receipt says the link is slow, and half resolution
    follows, up to five bands wait. Their cells now take the color of the paper, learned from
    the pictures drawn so far, so they show blank paper instead of the pane's black. Not done:
    picking half resolution from the speed of the glide and the size of its bands, before a
    receipt says so. The link's speed also reads high, 0.8 to 0.9 s per MB on a link of 0.625,
    since the time pdfview takes to read the answer counts too: under about 1.4 MB/s, glides
    go back to half resolution.
  - Not done: 120 frames a second (Herdr would carry twice the placements, and most displays
    are 60 Hz), and rendering in a background thread (a band takes 2 to 4 ms on a paper; it
    would help on slides full of pictures).

## 4. Table of contents view

Done on 2026-12-16.

- [x] `c` or `:toc` opens the outline as a full-pane text list (`o` was taken by zoom
  out). Opening takes 0.2 ms and 4 kB on a book with 216 entries.
  - `j`/`k` move, `Enter` or a click jumps (and records the jump for `Ctrl-o`),
    `h`/`l` fold and unfold a level, `/` filters, `q`, `c`, or `Esc` closes.
  - Opens with the current section selected. An outline longer than the pane starts
    folded, except around that section.
  - The page's image stays in the terminal, so closing sends nothing. The page of the
    selected section goes ahead once the cursor rests on it.
- [x] The bottom line names the current section. A long title is shortened before any
  other part has to go.
- [x] Documents without an outline get a clear message.
- [x] The list is its own module, `toc.py`, without I/O. Unit tests for nesting, folding,
  filter, scrolling, and the current section of a page; pty test for open, jump, back,
  close. The random-key test against the terminal model includes the list.

## 5. Homebrew package

Goal: `brew install pdfview` works on a Mac with nothing else set up.

- [x] **Releases first.** Tag versions (`v0.2.0`, ...), keep a `CHANGELOG.md`,
  and let a workflow build the release from the tag (`release.yml`). A formula needs
  a fixed version and checksum to point at. Pull requests that touch the version or
  the changelog run the build too, without publishing.
- [x] **Own tap.** [bstellato/homebrew-tap](https://github.com/bstellato/homebrew-tap)
  with a `pdfview` formula: `brew install bstellato/tap/pdfview`. It installs into
  its own Python environment, so it does not depend on `uv` or the user's Python.
  The formula names the wheels that the release's `uv.lock` names: pypdfium2's source
  package would download PDFium during the build. Apple silicon only, because Homebrew
  has no prebuilt Python for Intel Macs anymore.
- [x] **Formula checks in CI.** `brew style`, `brew audit --strict`, `brew install`, and
  `brew test` (open a PDF, wait for the first page) on a macOS runner, on every change
  to the tap and weekly.
- [x] **Automatic updates.** The tap looks for a new release once a day and commits the
  new formula when it installs and passes its test. No pull request and no token: the
  tag is the decision. GitHub pauses schedules after 60 quiet days; then start the
  Update workflow by hand.
- [x] **PyPI**, for Linux and Intel Macs. The release workflow publishes there without a
  token: PyPI trusts the workflow (trusted publishing).

## 6. SyncTeX

Issue #21: forward and backward search with Neovim and vimtex.

- [x] **Forward search.** `--synctex-forward` asks TeX's `synctex` for the place and sends
  it to the running viewer through a Unix socket (`remote.py`). No plugin: vimtex's "general"
  viewer runs the command. On a 50-page paper, 0.2 s from `:VimtexView` to the new page.
  - `synctex` lists more than the line: boxes up to the whole page, and the footer when the
    page ended there. The highlight starts from the best match and grows over the lines that touch it.
  - Left: about 2% of the source lines in that paper end a page, and for those the best
    match is the footer.
- [x] **Backward search.** A double-click beside links opens its source line, through
  `:VimtexInverseSearch` (it finds the right Neovim) or `PDFVIEW_EDITOR`. Under 0.2 s.
  - A cell is almost two lines of text high with the whole page in a 40-row pane, so clicks
    are read in pixels (mode 1016) where the terminal says that it can. Herdr does.
  - Herdr's `hc` has no way to focus another pane (0.1.23), so the user switches panes.

## 7. Selecting text

Done on 2026-12-17.

- [x] **Drag to select, let go to copy** (OSC 52, as for links). Moving by less than a cell is still
  a click, so links and the double-click to the source work as before. `Esc` or a click removes it.
  - The selection is a see-through picture over the page's (kitty layers, `z=1`), about 1 KB. A mouse
    move takes 1.2 ms and sends 0.6 KB; drawing the page again would send 70 KB for every one.
    It is cut into bands like the page, so it scrolls with it and nothing is sent again.
  - A point belongs to the nearest line, where up and down count double and a line reaches as far as
    the ones next to it. That keeps a drag in its column, also beside the short end of a paragraph.
  - Mouse mode 1002 (moves with a button down) instead of 1000.
  - Tested with a real mouse in kitty 0.45 and Ghostty 1.3 on Linux.
- Not done: scrolling by dragging to the edge of the pane (the wheel works during a drag), and
  selecting a word with a double-click, which opens the LaTeX source.
