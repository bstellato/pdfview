# The demo in the README

`demo.py` makes the GIF at the top of the main README, and the one in its LaTeX section, which
is the last part of the first. It runs this checkout's pdfview in a shell, presses the keys of a storyboard, and draws what comes out in a plain terminal window.
Nothing is captured from a display, so the machine can be used meanwhile, also over SSH.

It needs a Mac (for the fonts), `ffmpeg`, Neovim, TeX Live, and Fira Code (`brew install ffmpeg
neovim` and `brew install --cask font-fira-code`; without Fira Code it uses Menlo).

## Record

Once, get the two documents it shows, and vimtex:

```sh
mkdir -p demo/out
curl -L -o demo/out/cvxbook.pdf https://web.stanford.edu/~boyd/cvxbook/bv_cvxbook.pdf
curl -L -o demo/out/osqp.pdf https://arxiv.org/pdf/1711.08013
git clone --depth 1 https://github.com/lervag/vimtex demo/out/vimtex
```

Then, for every take:

```sh
uv run demo/demo.py
```

This writes `demo/out/demo.gif` (about 75 seconds, 8 MB), `demo/out/latex.gif` (its last 20
seconds), and `demo/out/sheet.png`, a picture of every view with its time. Look at the sheet first: it shows at a glance whether
a step went wrong. `demo/out` is not in git.

## Change it

The storyboard is a list in `demo.py`. `say` sets the caption, `press` presses keys and then
waits, `swipe` scrolls, `click` clicks the link with a given text, and `drag` selects from one
text to another. Frames of a scroll are large, so keep those short:

```python
say("search", "/"), press("/", 0), press("Slater", 0.3, 0.09), press("\r", 1.4),
```

Here `0.09` is the time between two letters and `0.3` the wait after the last one, in seconds.
The window size and colors are at the top of `recorder.py`.

The LaTeX part has two panes, and `"pane"` in a step says which one gets the keys. Its paper and
its Neovim config are in `demo/latex`; your own config is not used.

The GIF is public and cannot be taken back reliably, so show only documents that may be
shown, and no private file names. The paths on screen start in `demo/out/home`.

## Publish

The GIFs are uploaded to GitHub, not committed: git would keep every take forever.

1. Attach each to a pull request, for example the one that changes the README. This needs a
   recent `gh` (2.107 has `--attach`):

   ```sh
   gh pr comment <number> --body "New demo" --attach 'demo/out/demo.gif#pdfview in a terminal'
   ```

2. Get its link, which starts with `https://github.com/user-attachments/assets/`:

   ```sh
   gh pr view <number> --json comments --jq '.comments[-1].body'
   ```

3. Put the link in place of the old one at the top of the main README. It can take half a
   minute to work; this prints 200 when it does:

   ```sh
   curl -sL -o /dev/null -w '%{http_code}\n' <link>
   ```

Keep the comment: the file may go away with it.
