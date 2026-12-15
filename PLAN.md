# Development plan

Status on 2026-12-15: version 0.1.0 pages, zooms, searches, and follows links.
It has 17 tests and no CI. This plan covers four pieces of work, in the order
they should land. Each step is one pull request with CI green.

## Order and reasons

1. **Continuous integration.** First, so every later step is checked.
2. **Unit tests, with the refactor they need.** Before the speed work, because
   the speed work changes the drawing code that is hardest to check by eye.
3. **Speed.**
4. **Table of contents view.**
5. **Homebrew package.**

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

Measured on one 1855x2400 page: render plus PNG encode takes about 30 ms. The
rest of a page turn is the image travelling through herdr-core to the app and
being decoded there. So the work is about sending less and sending earlier,
not about a faster language. A Rust rewrite is not planned; revisit only if
the measurements below say local time matters.

- [ ] **Measure first.** `PDFVIEW_TRACE=file` logs render, encode, and write
  time and bytes per draw. A `bench/` script reports the same for three sample
  documents (text, scanned, figure-heavy). Numbers go into this file.
- [ ] **Send less.**
  - Grayscale for pages without color (measured with PDFium: 294 kB instead
    of 650 kB for a text page, 837 kB instead of 1521 kB for a scan).
  - PNG row filters and palette PNGs for text pages; our encoder writes
    unfiltered rows today.
- [ ] **Show something at once.** Draw the page at half resolution right away
  (about a quarter of the data) and replace it with the sharp one after a short
  idle. Holding `n` then never waits for sharp pages nobody reads.
- [ ] **Drop stale work.** When several keys are queued, draw only the last state.
- [ ] **Render ahead in the background.** A worker with its own document handle
  renders the next pages while the current one is read, so the main loop never
  blocks on rendering. Today this happens in the main loop between key presses.
- [ ] **Retry upload-ahead.** Sending the next page before it is needed made
  turns instant, but Herdr showed blank pages for an image uploaded first and
  placed later. Try the variants with `--check-terminal` (place at once in a
  hidden one-cell box, no screen clear between upload and place, other delete
  commands). If one works, enable it only where the check passed.
- [ ] **Report upstream.** File a herdr-core issue with a minimal script for
  the three gaps in the README. If the core fixes them, most of this section
  becomes unnecessary.

## 4. Table of contents view

- [ ] `o` or `:toc` opens the outline as a full-pane text list, drawn with
  plain text so it is instant.
  - `j`/`k` move, `Enter` jumps (and records the jump for `Ctrl-o`),
    `h`/`l` fold and unfold a level, `/` filters, `q` or `Esc` closes.
  - Opens with the current section selected.
- [ ] The status bar shows the current section title in its middle part.
- [ ] Documents without an outline get a clear message.
- [ ] Unit tests for the outline model (nesting, folding, current section for a
  page) and pty tests for open, move, jump, close.

## 5. Homebrew package

Goal: `brew install pdfview` works on a Mac with nothing else set up.

- [ ] **Releases first.** Tag versions (`v0.2.0`, ...), keep a `CHANGELOG.md`,
  and let a workflow build the release from the tag. A formula needs a fixed
  version and checksum to point at.
- [ ] **Own tap.** A `bstellato/homebrew-tap` repository with a `pdfview`
  formula: `brew install bstellato/tap/pdfview`. The formula installs into its
  own Python environment, so it does not depend on `uv` or the user's Python.
- [ ] **Formula checks in CI.** `brew audit --strict`, `brew install` from the
  formula, and `brew test` (open a generated PDF, check the first frame) on a
  macOS runner, on every change to the formula and on every release.
- [ ] **Automatic bumps.** The release workflow opens a pull request on the tap
  with the new version and checksum.
- [ ] **homebrew-core later.** Core asks for a stable release history and a
  minimum of public interest (stars, forks, watchers), and it builds every
  dependency from source. Apply once the tool has both; until then the tap is
  the supported route. Core has no PDFium formula, so getting in would mean
  packaging PDFium there first or a core-only build on another engine.
- [ ] Decide whether to publish on PyPI too. The names `pdfview` on PyPI and in
  Homebrew were both free on 2026-12-15.

## Later, not planned yet

- Text selection on the page.
- Two-page and continuous-scroll layouts.
- A hook in the dotfiles (Brewfile entry once the tap exists, opener for PDF links agents print).
