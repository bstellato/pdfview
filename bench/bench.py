"""Time and size of a page turn's local work, all its bands together: render, PNG encode, bytes to send.

    uv run python bench/bench.py FILE.pdf [FILE.pdf ...] [--cell 41x18] [--pane 97x40] [--pages 8]

The pane and cell sizes default to a Herdr pane on a 2x display (measured 2026-12-15).
What it cannot measure is the trip to the terminal; bytes are the stand-in for that.
"""
import argparse
import statistics
import time

from pdfview import layout, viewer
from pdfview.document import Document, png_size


def measure(doc, pages, cols, lines, cell, quality, **render_args):
    rows = []
    for n in pages:
        lay = layout.compute(cols, lines, cell, doc.size(n))
        size, seconds, count, pixels = doc.size(n), 0.0, 0, 0
        for band in lay.bands():
            q = lay.quality(band, quality, viewer.MAX_PIXELS)
            start = time.perf_counter()
            png = doc.render(n, lay.scale(*size, q), lay.clip(band, *size), **render_args)
            seconds += time.perf_counter() - start
            width, height = png_size(png)
            count, pixels = count + len(png), pixels + width * height
        rows.append((seconds, count, pixels))
    return rows


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("files", nargs="+")
    p.add_argument("--cell", default="41x18", help="cell height x width in pixels")
    p.add_argument("--pane", default="97x40", help="columns x lines")
    p.add_argument("--pages", type=int, default=8, help="pages sampled per file, spread evenly")
    args = p.parse_args()
    cell = tuple(int(v) for v in args.cell.split("x"))
    cols, lines = (int(v) for v in args.pane.split("x"))
    print(f"{'file':28} {'quality':>7} {'Mpixel':>7} {'ms/page':>8} {'kB/page':>8} {'max kB':>7}")
    for path in args.files:
        doc = Document(path)
        pages = sorted({1 + round(i * (doc.pages - 1) / max(1, args.pages - 1)) for i in range(args.pages)})
        for quality in (2.0, 1.5, 1.0):
            rows = measure(doc, pages, cols, lines, cell, quality)
            seconds, size, pixels = (statistics.mean(column) for column in zip(*rows, strict=True))
            print(f"{path.rsplit('/', 1)[-1][:28]:28} {quality:7.1f} {pixels / 1e6:7.2f} {1000 * seconds:8.1f} "
                  f"{size / 1000:8.0f} {max(r[1] for r in rows) / 1000:7.0f}")


if __name__ == "__main__":
    main()
