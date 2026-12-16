"""The bar, in the shape and colors of the nvim lualine bar, and the message row below it. Pure text in, text out."""
import unicodedata
from dataclasses import dataclass

from . import term

# The Herdr palettes, as in the dotfiles' nvim/lua/plugins/ui.lua (base16 names).
PALETTES = {
    "dark": dict(base00="17191d", base01="202329", base03="818793", base04="a3a7b0", base05="d2d4d9",
                 base08="dc8c95", base0A="d8be87", base0B="a6bd91", base0D="96b2d7", base0E="b5a2ce"),
    "light": dict(base00="ffffff", base01="f3f4f6", base03="7b7e87", base04="5f6068", base05="25272c",
                  base08="c62a2a", base0A="8f5d00", base0B="1a7f37", base0D="1f62d0", base0E="7a45c8"),
}
MODES = {"NORMAL": "base0D", "COMMAND": "base0A", "SEARCH": "base0E", "LINK": "base0B",
         "CONTENTS": "base0B"}
CURSOR = "█"
BAR = "│"


@dataclass(frozen=True)
class Status:
    mode: str              # a key of MODES
    text: str              # for the message row: a message or what is being typed
    page: int
    pages: int
    zoom: float
    fit_width: bool = False
    dark_page: bool = False
    dark_pane: bool = True
    section: str = ""      # in the bar, shortened to the room there is
    url: str = ""          # if it appears in text, it becomes a terminal hyperlink


def rgb(hexstr):
    return tuple(int(hexstr[i:i + 2], 16) for i in (0, 2, 4))


def is_dark(color):
    return sum(color) < 384


def sgr(fg, bg, bold=False):
    r, g, b = rgb(fg)
    br, bg_, bb = rgb(bg)
    return f"\x1b[0;{'1;' if bold else ''}38;2;{r};{g};{b};48;2;{br};{bg_};{bb}m"


def cells(text):
    """Terminal columns a text takes: two for wide characters, none for combining ones."""
    return len(text) if text.isascii() else sum(
        0 if unicodedata.combining(ch) else 2 if unicodedata.east_asian_width(ch) in "WF" else 1 for ch in text)


def fit(text, n):
    """The text, cut with an ellipsis when it takes more than n columns."""
    if cells(text) <= n:
        return text
    while text and cells(text) > n - 1:
        text = text[:-1]
    return text + "\u2026" if n > 0 else ""


def shorten(url, n):
    """The URL cut in the middle to n characters: the host and the end stay readable."""
    if len(url) <= n:
        return url
    if n < 4:
        return url[:max(0, n)]
    tail = min(12, n // 3)
    return url[:n - 1 - tail] + "\u2026" + url[len(url) - tail:]


def width(parts):
    return sum(cells(text) for _, text in parts)


def segments(s, cols):
    """The bar as (style, text) pairs: 'a' mode block, 'b' percent block, 'c' plain. Exactly cols wide."""
    view = f"fit-{'width' if s.fit_width else 'page'} {BAR} {round(s.zoom * 100)}%"
    if s.dark_page:
        view = f"dark {BAR} {view}"
    left = [("a", f" {s.mode} ")]
    right = [("c", f"{view} "), ("b", f" {round(100 * s.page / s.pages)}% "), ("a", f" {s.page}:{s.pages} ")]
    if cols - width(left + right[1:]) < 10:                        # narrow pane: mode, percent, page
        right = right[1:]
        while width(left + right) > cols and right:
            right = right[1:]
        if width(left) > cols:
            left = [("a", left[0][1][:cols])]
    else:
        if cols - width(left + right) < min(12, cells(s.section)) + 2:
            right = right[1:]                                      # the view goes before most of the section does
        left.append(("c", f" {fit(s.section, cols - width(left + right) - 2)}"))
    return left + [("c", " " * (cols - width(left + right)))] + right


def message(s, cols):
    """The row below the bar: a message or what is being typed, like Neovim's. Exactly cols wide.

    A URL that does not fit is shortened in the middle, never cut off: what shows is a hyperlink
    to the whole URL, and the terminal would open a cut-off one as it reads."""
    before, url, after = s.text.partition(s.url) if s.url else (s.text, "", "")
    room = cols - cells(before + after)
    if url and room >= min(8, len(url)):
        label = shorten(url, room)
        text = before + term.hyperlink(url, f"\x1b[4m{label}\x1b[24m") + after
        used = cols - room + len(label)
    else:
        text = s.text
        while text.endswith(CURSOR) and cells(text) > cols:
            text = text[1:]                                        # typing: the end is what matters
        text = fit(text, cols)
        used = cells(text)
    return "\x1b[m" + text + " " * (cols - used)


def render(s, cols):
    """The bar with colors, ready to write at the start of its row."""
    p = PALETTES["dark" if s.dark_pane else "light"]
    styles = {"a": sgr(p["base00"], p[MODES[s.mode]], True), "b": sgr(p["base05"], p["base01"]),
              "c": sgr(p["base04"], p["base00"])}
    return "".join(styles[style] + text for style, text in segments(s, cols)) + "\x1b[m"
