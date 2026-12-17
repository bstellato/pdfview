"""Record terminal programs that show kitty-graphics images, and save them as a GIF.

Each program runs in a pty, side by side when there are two. `Terminal` answers it like a real
terminal and keeps what is on screen, `record` presses the keys and stores every state with its time, and `save_gif` and
`save_sheet` draw those states. Nothing is captured from a display. macOS only, for the fonts.
"""
import base64
import collections
import fcntl
import functools
import io
import os
import pty
import re
import select
import struct
import subprocess
import tempfile
import termios
import time

import pyte
from PIL import Image, ImageDraw, ImageFont

COLS, LINES = 96, 30
CELL_H, CELL_W = 26, 12                  # pixels, in the GIF
TOP, BOTTOM, PAD = 38, 58, 12            # title bar, caption bar, margin at the sides
WIDTH, HEIGHT = COLS * CELL_W + 2 * PAD, TOP + LINES * CELL_H + BOTTOM + 6

PAPER, INK = (23, 25, 29), (210, 212, 217)                 # the terminal's colors: Herdr graphite
BAR, EDGE, KEY, DIM = (32, 35, 41), (48, 52, 60), (150, 178, 215), (163, 167, 176)
BUTTONS = ((236, 106, 94), (245, 191, 79), (98, 197, 84))
ANSI = {"black": (40, 42, 48), "red": (220, 140, 149), "green": (166, 189, 145), "blue": KEY, "white": INK}
PROMPT = r"\[\e[38;2;150;178;215m\]\w\[\e[38;2;166;189;145m\] ❯\[\e[0m\] "

# What pyte does not handle: graphics (1, 2), OSC (3), private modes (4, 5), queries, and what Neovim tries.
_SEQUENCE = re.compile(rb"\x1b_G([^;\x1b]*);?([^\x1b]*)\x1b\\|\x1b\]([^\x07\x1b]*)(?:\x07|\x1b\\)"
                       rb"|\x1b\[\?([0-9;]+)([hl])|\x1b\[(?:16t|2[23];2t)"
                       rb"|\x1b\[\?(?P<asked>\d+)\$p|\x1bP[^\x1b]*\x1b\\|\x1b\[[0-9;]*(?: q|t)"
                       rb"|\x1b\[[<=>?][0-9;]*[a-zA-Z]")
_CUT_OFF = re.compile(rb"\x1b(?:[_P][^\x1b]*\x1b?|\][^\x07\x1b]*\x1b?|\[[<=>?0-9;]*[ $]?)?$")


class Terminal:
    """Reads what the program writes to fd, answers its questions, and knows what is on screen."""

    def __init__(self, fd, at=0, cols=COLS):
        self.fd, self.rest = fd, b""
        self.at, self.cols = at, cols                      # first column in the window, and how many
        self.screens = [self.screen()]                     # and the alternate one while it is in use
        self.images, self.placed, self.part = {}, {}, None
        self.title = self.saved_title = "~"
        self.cursor, self.drawing = True, False
        self.copied = []                                   # everything that went to the clipboard
        self.pixels = False                                # the mouse reports pixels, not cells
        self.lost = 0                                      # images named but never received

    def screen(self):
        screen = pyte.Screen(self.cols, LINES)
        screen.write_process_input = lambda answer: os.write(self.fd, answer.encode())     # cursor, status, kind
        return screen

    def feed(self, data):
        data, self.rest = self.rest + data, b""
        if cut := _CUT_OFF.search(data):
            data, self.rest = data[:cut.start()], data[cut.start():]
        at = 0
        for m in _SEQUENCE.finditer(data):
            self.text(data[at:m.start()])
            at = m.end()
            if m[1] is not None:
                self.graphics(m[1].decode(), m[2])
            elif m[3] is not None:
                self.osc(m[3])
            elif m[4]:
                for mode in m[4].split(b";"):
                    self.mode(int(mode), m[5] == b"h")
            elif m[0] == b"\x1b[16t":
                os.write(self.fd, b"\x1b[6;%d;%dt" % (CELL_H, CELL_W))
            elif m[0] == b"\x1b[22;2t":
                self.saved_title = self.title
            elif m[0] == b"\x1b[23;2t":
                self.title = self.saved_title
            elif m["asked"] == b"1016":
                os.write(self.fd, b"\x1b[?1016;2$y")
        self.text(data[at:])

    def text(self, data):
        if b"\x1b[2J" in data:                             # clearing the screen drops the images too
            self.placed.clear()
            self.images.clear()
        if data:
            pyte.ByteStream(self.screens[-1]).feed(data)

    def osc(self, text):
        if text in (b"10;?", b"11;?"):
            color = "/".join(f"{v:02x}{v:02x}" for v in (INK if text[:2] == b"10" else PAPER))
            os.write(self.fd, b"\x1b]%s;rgb:%s\x1b\\" % (text[:2], color.encode()))
        elif text[:2] in (b"0;", b"2;"):
            self.title = text[2:].decode()
        elif text[:3] == b"52;":
            self.copied.append(base64.b64decode(text.split(b";")[2]).decode())

    def mode(self, number, on):
        if number == 2026:
            self.drawing = on
        elif number == 25:
            self.cursor = on
        elif number == 1016:
            self.pixels = on
        elif number == 1049 and on and len(self.screens) == 1:
            self.screens.append(self.screen())
        elif number == 1049 and not on and len(self.screens) == 2:
            self.screens.pop()

    def graphics(self, control, data):
        values = dict(pair.split("=") for pair in control.split(",") if pair)
        if self.part and "a" not in values:
            self.part[1].append(data)                      # one more piece of the same image
        else:
            self.part = values, [data]
        if values.get("m") == "1":
            return
        (values, pieces), self.part = self.part, None
        action, name = values.get("a", "t"), int(values.get("i", 0))
        if action == "q":
            os.write(self.fd, b"\x1b_Gi=%d;OK\x1b\\" % name)
        elif action == "d" and values["d"] in "aA":
            self.placed.clear()
        elif action == "d":
            self.placed.pop(name, None)
        if action in "tT":
            self.images[name] = base64.b64decode(b"".join(pieces))
        if action in "pT":
            if name in self.images:
                cursor = self.screens[-1].cursor
                part = tuple(int(values[k]) for k in "xywh") if "w" in values else None
                self.placed[name] = (cursor.x, cursor.y, int(values["c"]), int(values["r"]), self.images[name], part,
                                     int(values.get("z", 0)))
            else:
                self.lost += 1
                os.write(self.fd, b"\x1b_Gi=%d;ENOENT\x1b\\" % name)

    def mouse(self, x, y, press, button=0):
        """What the left button sends at a place given in cells from the top left corner. button 32: it moved there."""
        x, y = (round(x * CELL_W), round(y * CELL_H)) if self.pixels else (int(x) + 1, int(y) + 1)
        return b"\x1b[<%d;%d;%d%s" % (button, x, y, b"M" if press else b"m")

    def state(self):
        screen = self.screens[-1]
        rows = [[(c.data, c.fg, c.bg, c.bold, c.reverse, c.underscore)
                 for c in (screen.buffer[y][x] for x in range(self.cols))] for y in range(LINES)]
        return {"at": self.at, "rows": rows, "images": sorted(self.placed.values(), key=lambda image: image[-1]),
                "cursor": (screen.cursor.x, screen.cursor.y) if self.cursor else None}


def start_shell(home, env, at, cols):
    """A shell in a pane of its own, as a Terminal."""
    pid, fd = pty.fork()
    if pid == 0:
        os.chdir(home)
        os.execve("/bin/bash", ["bash", "--norc", "--noprofile", "-i"],
                  {"HOME": str(home), "PS1": PROMPT, "TERM": "xterm-256color", "LANG": "en_US.UTF-8",
                   "LESSHISTFILE": "-", "BASH_SILENCE_DEPRECATION_WARNING": "1", **env})
    os.set_inheritable(fd, False)                          # or the next shell keeps this one from hanging up
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", LINES, cols, 0, 0))
    terminal = Terminal(fd, at, cols)
    terminal.pid = pid
    return terminal


def record(steps, home, env, split=0, setup=()):
    """Run the steps in a shell that starts in home. Returns ([(time, state)], end time, terminals).

    With split, there are two shells: one in that many columns on the left, one in the rest.
    The setup steps run first and are not recorded.
    A step is a dict: "keys" to press, "every" so many seconds, then "hold" seconds of waiting;
    "pane" (0 or 1) gets this and all later input; "caption" (keys, text), "pointer" (x, y in cells
    of the pane) and "press" (the mouse button, True or False) stay on screen until changed. A pointer
    that moves while the button is down drags."""
    if split:
        terminals = [start_shell(home, env, 0, split), start_shell(home, env, split + 1, COLS - split - 1)]
    else:
        terminals = [start_shell(home, env, 0, COLS)]
    by_fd, states, active = {t.fd: t for t in terminals}, [], terminals[0]
    overlay = {"caption": None, "pointer": None, "press": False}

    def keep():
        if any(t.drawing or t.rest for t in terminals):
            return                                         # halfway through an update
        state = {"panes": [t.state() for t in terminals], "title": active.title, **overlay}
        if not states or state != states[-1][1]:
            states.append((time.monotonic(), state))

    def run(seconds):
        end, changed = time.monotonic() + seconds, False
        while (left := end - time.monotonic()) > 0:
            for fd in select.select(by_fd, [], [], min(left, 0.012))[0]:
                by_fd[fd].feed(os.read(fd, 1 << 20))
                changed = True
            if changed and (any(t.placed for t in terminals) or not select.select(by_fd, [], [], 0)[0]):
                keep()
                changed = False
        keep()

    def play(step):
        nonlocal active
        active = terminals[step.get("pane", terminals.index(active))]
        overlay.update({k: step[k] for k in ("caption", "press") if k in step})
        if "pointer" in step:
            overlay["pointer"] = step["pointer"] and (active.at + step["pointer"][0], step["pointer"][1])
            if overlay["press"] and step["pointer"]:
                os.write(active.fd, active.mouse(*step["pointer"], True, button=32))
        if "press" in step:
            x, y = overlay["pointer"]
            os.write(active.fd, active.mouse(x - active.at, y, step["press"]))
        keep()
        for key in step.get("keys", ()):
            os.write(active.fd, key.encode())
            run(step.get("every", 0.08))
        run(step.get("hold", 0))

    run(0.5)                                               # the shells start
    for step in setup:
        play(step)
    states.clear()
    start = time.monotonic()
    for step in steps:
        play(step)
    end = time.monotonic() - start
    for terminal in terminals:
        os.close(terminal.fd)                              # hangs up, which ends the shell and what it runs
        os.waitpid(terminal.pid, 0)
    return [(t - start, state) for t, state in states], end, terminals


# --- drawing --------------------------------------------------------------------
def _font(size, *choices):
    """The first of these fonts that is installed: file, or (file, index)."""
    for choice in choices:
        file, index = choice if isinstance(choice, tuple) else (choice, 0)
        for folder in ("~/Library/Fonts", "/Library/Fonts", "/System/Library/Fonts"):
            path = os.path.join(os.path.expanduser(folder), file)
            if os.path.exists(path):
                return ImageFont.truetype(path, size, index=index)
    raise SystemExit(f"none of these fonts is installed: {choices}")


@functools.cache
def fonts():
    menlo = "Menlo.ttc"
    return {"text": _font(19, "FiraCode-Regular.ttf", menlo), "bold": _font(19, "FiraCode-SemiBold.ttf", (menlo, 1)),
            "key": _font(17, "FiraCode-Medium.ttf", menlo), "title": _font(17, ("HelveticaNeue.ttc", 10)),
            "caption": _font(21, "HelveticaNeue.ttc"),
            "more": (_font(19, menlo), _font(17, "ZapfDingbats.ttf"))}


@functools.cache
def font_for(char, bold):
    """The terminal font, or another one when it does not have this character."""
    def shape(font, c):
        mask = font.getmask(c)
        return mask.size, bytes(mask)

    first = fonts()["bold" if bold else "text"]
    return next((f for f in (first, *fonts()["more"]) if shape(f, char) != shape(f, "\U0010fffe")), first)


@functools.lru_cache(64)
def picture(png, width, height, part=None):
    image = Image.open(io.BytesIO(png)).convert("RGBA")
    if part:
        image = image.crop((part[0], part[1], part[0] + part[2], part[1] + part[3]))
    return image.resize((width, height), Image.Resampling.LANCZOS)


def color(name, default):
    if re.fullmatch("[0-9a-f]{6}", name):
        return tuple(bytes.fromhex(name))
    return ANSI.get(name, default)


def draw(state):
    """One state as an image: title bar, terminals, caption bar, and the mouse pointer."""
    image = Image.new("RGB", (WIDTH, HEIGHT), PAPER)
    d = ImageDraw.Draw(image)
    d.rectangle((0, 0, WIDTH, TOP - 1), fill=BAR)
    for i, fill in enumerate(BUTTONS):
        d.ellipse((16 + 22 * i, 13, 28 + 22 * i, 25), fill=fill)
    d.text((WIDTH / 2, TOP / 2), state["title"], fill=DIM, font=fonts()["title"], anchor="mm")

    def corner(col, row):
        return PAD + col * CELL_W, TOP + 3 + row * CELL_H

    def block(col, row, fill):
        x, y = corner(col, row)
        d.rectangle((x, y + 3, x + CELL_W - 1, y + CELL_H - 4), fill=fill)

    for pane in state["panes"]:
        at = pane["at"]
        if at:                                             # the line between two panes
            x = corner(at - 0.5, 0)[0]
            d.line((x, TOP, x, HEIGHT - BOTTOM), fill=EDGE, width=2)
        for row, cells in enumerate(pane["rows"]):
            for col, (char, ink, paper, bold, reverse, underline) in enumerate(cells, at):
                ink, paper = color(ink, INK), color(paper, PAPER)
                if reverse:
                    ink, paper = paper, ink
                x, y = corner(col, row)
                if paper != PAPER:
                    d.rectangle((x, y, x + CELL_W - 1, y + CELL_H - 1), fill=paper)
                if char == "█":
                    block(col, row, ink)
                elif char.strip():
                    d.text((x + CELL_W / 2, y + 19), char, fill=ink, font=font_for(char, bold), anchor="ms")
                    if underline:
                        d.line((x, y + 22, x + CELL_W - 1, y + 22), fill=ink)
        if pane["cursor"]:
            block(at + pane["cursor"][0], pane["cursor"][1], DIM)
        for col, row, cols, rows, png, part, _ in pane["images"]:
            shown = picture(png, cols * CELL_W, rows * CELL_H, part)
            image.paste(shown, corner(at + col, row), shown)

    d.rectangle((0, HEIGHT - BOTTOM, WIDTH, HEIGHT), fill=BAR)
    d.line((0, HEIGHT - BOTTOM, WIDTH, HEIGHT - BOTTOM), fill=EDGE)
    if state["caption"]:
        keys, text = state["caption"]
        x, middle = 18, HEIGHT - BOTTOM / 2
        for key in keys:
            width = max(30, d.textlength(key, font=fonts()["key"]) + 18)
            d.rounded_rectangle((x, middle - 15, x + width, middle + 15), 6, fill=EDGE, outline=(92, 98, 110))
            d.text((x + width / 2, middle + 1), key, fill=KEY, font=fonts()["key"], anchor="mm")
            x += width + 8
        d.text((x + (6 if keys else 0), middle + 1), text, fill=INK, font=fonts()["caption"], anchor="lm")
    if state["pointer"]:
        x, y = corner(*state["pointer"])
        if state["press"]:
            d.ellipse((x - 17, y - 17, x + 17, y + 17), outline=KEY, width=4)
        arrow = ((0, 0), (0, 25), (6, 19.5), (10, 29), (14, 27), (10, 18), (18, 18))
        d.polygon([(x + dx, y + dy) for dx, dy in arrow], fill=(20, 20, 20), outline=(255, 255, 255), width=2)
    return image


# --- saving ---------------------------------------------------------------------
def palette(images):
    """255 colors for all images together. Pages are nearly all grey, so greys and colors get their own share."""
    count = collections.Counter()
    for image in images:
        for n, rgb in image.getcolors(WIDTH * HEIGHT):
            count[rgb] += n

    def share(colors, n):
        flat = b"".join(bytes(c) * max(1, round(count[c] ** 0.5 / 4)) for c in colors)      # rare shades keep a place
        few = Image.frombytes("RGB", (len(flat) // 3, 1), flat).quantize(n, method=Image.Quantize.MEDIANCUT)
        values = few.getpalette()
        return [tuple(values[i:i + 3]) for i in range(0, len(values), 3)]

    grey = [c for c in count if max(c) - min(c) <= 12]
    colored = [c for c in count if max(c) - min(c) > 12]
    exact = [*BUTTONS, *(c for c, _ in count.most_common(21))]
    return list(dict.fromkeys(exact + share(grey, 85) + share(colored, 255 - 85 - len(exact))))[:255]


def save_gif(states, end, path, last=1.8):
    """Write the states as a GIF that shows the last one for `last` seconds."""
    kept = []                                              # (time in 1/100 s, state), at least 3/100 s apart
    for at, state in states:
        if kept and round(at * 100) - kept[-1][0] < 3:
            kept[-1] = kept[-1][0], state
        else:
            kept.append((round(at * 100), state))
    images = [draw(state) for _, state in kept]
    with tempfile.TemporaryDirectory() as folder:
        names = [f"{i:04}.png" for i in range(len(images))]
        for name, image in zip(names, images, strict=True):
            image.save(os.path.join(folder, name), compress_level=1)
        times = [at for at, _ in kept] + [round(end * 100)]
        entries = [f"file '{name}'\noption framerate 100\nduration {(b - a) / 100:.2f}\n"
                   for name, a, b in zip(names, times, times[1:], strict=False)]
        with open(os.path.join(folder, "list.txt"), "w") as f:
            f.write("ffconcat version 1.0\n" + "".join(entries))
        colors = palette(images)
        swatch = Image.new("RGBA", (16, 16))               # the last color stays transparent, for unchanged pixels
        for i in range(255):
            swatch.putpixel((i % 16, i // 16), (*colors[min(i, len(colors) - 1)], 255))
        swatch.save(os.path.join(folder, "palette.png"))
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-safe", "0", "-f", "concat", "-i", "list.txt",
                        "-i", "palette.png", "-fps_mode", "passthrough", "-filter_complex",
                        "[0:v]settb=1/100[v];[v][1:v]paletteuse=dither=none:diff_mode=rectangle",
                        "-final_delay", str(round(last * 100)), os.path.abspath(path)], check=True, cwd=folder)


def save_sheet(states, end, path, longer_than=0.38, across=5, width=560):
    """Write every state that stays on screen for a while into one picture, to look over before publishing."""
    times = [at for at, _ in states] + [end]
    shown = [(a, state) for (a, state), b in zip(states, times[1:], strict=True) if b - a > longer_than]
    height = round(HEIGHT * width / WIDTH)
    sheet = Image.new("RGB", (across * (width + 6), -(-len(shown) // across) * (height + 6)), (200, 60, 120))
    for i, (at, state) in enumerate(shown):
        small = draw(state).resize((width, height), Image.Resampling.LANCZOS)
        ImageDraw.Draw(small).text((width - 8, 4), f"{at:.1f} s", fill=BUTTONS[1], anchor="ra")
        sheet.paste(small, (i % across * (width + 6), i // across * (height + 6)))
    sheet.save(path)
