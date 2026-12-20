# Roadmap

What to fix or do next, most useful first. Each piece is one pull request with CI green.
[PLAN.md](PLAN.md) has what was done, and why.

## Next

1. **Slides full of photos.** A sharp band of such a slide can pass 1.5 MB. One slide on
   screen then holds more than the 2.5 MB of pictures pdfview lets Herdr hold (`HELD_BYTES`),
   and nothing is sent ahead. That limit came from Herdr losing pictures after a large one,
   which was probably its 128 MiB pixel limit (`HELD_PIXELS`): in a test it kept 12 pictures
   of 3.25 MB in all, and lost none. First check in Herdr whether it limits bytes at all. If
   not, raise `HELD_BYTES`. If it does, render such bands coarser.
2. **Read the link's speed correctly.** It reads 0.8 to 0.9 s per MB on a link of 0.625,
   because the time pdfview takes to read the answer counts too. Herdr's link then sits 10
   to 20% under `SLOW`. Below about 1.4 MB/s, glides go back to half resolution, and the thin
   lines come back with them. Time each picture without pdfview's own delay. Better still,
   pick half resolution from the speed of the glide and the size of its bands, before a
   receipt says the link is slow.
3. **Report to Herdr.** None of it blocks us, and each fix lets a workaround go:
   - The pane's pixel size is 0x0.
   - Images over about 3 MB are dropped: `MAX_PNG` in `viewer.py`.
   - Once it holds 128 MiB, the oldest hidden images are dropped without a word:
     `HELD_PIXELS`.
   - An edge drawn a fraction of a pixel short, or a frame shown half done: bands overlap by
     a row (`layout.py`, 9% more data on every terminal), and `show()` places pictures in the
     order the page moves.
   - The color of the cells on the edge stretches into the pane's border: `paper_cells()`
     keeps off them.
   - A client that attaches later gets no images (check this one in the app first). Uploads
     are forgotten when the pane regains focus, and after two minutes (`HELD_SECONDS`).

## Smaller

- Render in a background thread. A band of a slide full of pictures takes up to 45 ms, and
  the odd frame of a swipe comes late.
- Forward search: about 2% of the source lines end a page, and for those the highlight lands
  on the footer.
- Selecting text: scroll by dragging to the edge of the pane, and select a word (a
  double-click opens the LaTeX source now).

## Later

- homebrew-core, once the tool has a release history and some public interest (stars,
  forks, watchers). Core builds every dependency from source and has no PDFium formula, so
  it means packaging PDFium there first, or a core-only build on another engine. Until then
  the tap is the supported route.
- Two-page layout.
- A hook in the dotfiles (Brewfile entry, opener for PDF links agents print).
