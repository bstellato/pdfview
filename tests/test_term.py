import base64
import re

import pytest

from pdfview import term

APC = re.compile(rb"\x1b_G([^;\x1b]*);([^\x1b]*)\x1b\\")


def decode_image(data):
    """(control keys of the first chunk, payload bytes, list of m flags)."""
    chunks = APC.findall(data)
    assert b"".join(b"\x1b_G" + c + b";" + p + b"\x1b\\" for c, p in chunks) == data    # nothing else in there
    flags = [dict(kv.split(b"=") for kv in c.split(b","))[b"m"] for c, _ in chunks]
    first = dict(kv.split(b"=") for kv in chunks[0][0].split(b","))
    return first, base64.b64decode(b"".join(p for _, p in chunks)), flags


@pytest.mark.parametrize("size", [1, 100, 3071, 3072, 3073, 50_000])
def test_image_chunks_decode_back_to_the_png(size):
    png = bytes(range(256)) * (size // 256) + bytes(range(size % 256))
    first, payload, flags = decode_image(term.image(png, 60, 40))
    assert payload == png
    assert flags == [b"1"] * (len(flags) - 1) + [b"0"]                # only the last chunk ends the image
    assert all(len(p) <= term.CHUNK for _, p in APC.findall(term.image(png, 60, 40)))
    assert first[b"c"] == b"60" and first[b"r"] == b"40"


def test_upload_place_and_delete():
    png = b"x" * 10_000
    first, payload, flags = decode_image(term.upload(png, 7))
    assert payload == png and flags[-1] == b"0"
    assert first == {b"a": b"t", b"f": b"100", b"i": b"7", b"q": b"2", b"m": b"1"}      # sent, not shown
    assert term.place(7, 60, 40) == b"\x1b_Ga=p,i=7,p=1,c=60,r=40,C=1,q=2\x1b\\"
    assert term.place(7, 60, 4, (0, 20, 600, 80), report=True) == \
        b"\x1b_Ga=p,i=7,p=1,x=0,y=20,w=600,h=80,c=60,r=4,C=1,q=1\x1b\\"
    assert term.unplace(7) == b"\x1b_Ga=d,d=i,i=7,q=2\x1b\\"           # lower case: the data stays
    assert term.free(7) == b"\x1b_Ga=d,d=I,i=7,q=2\x1b\\"
    assert decode_image(term.image(png, 3, 2, (0, 5, 30, 40)))[0][b"y"] == b"5"


def test_focus_reports_are_events():
    _, keys, events = feed("a\x1b[I\x1b[Ob")
    assert keys == ["a", "b"] and events == [("focus", True), ("focus", False)]


def test_image_in_one_step():
    """Transmit and display together, PNG, cursor kept, no replies."""
    first, _, _ = decode_image(term.image(b"x" * 10_000, 3, 2))
    assert first[b"a"] == b"T" and first[b"f"] == b"100" and first[b"C"] == b"1" and first[b"q"] == b"2"
    assert b"i" not in first                                          # no id: nothing to place later
    later = [c for c, _ in APC.findall(term.image(b"x" * 10_000, 3, 2))][1:]
    assert all(c.startswith(b"m=") and b"a=" not in c for c in later)


def test_move_clipboard_hyperlink():
    assert term.move(3, 7) == b"\x1b[3;7H"
    assert term.clipboard("https://example.org/x") == b"\x1b]52;c;aHR0cHM6Ly9leGFtcGxlLm9yZy94\x07"
    assert term.hyperlink("https://a.b", "text") == "\x1b]8;;https://a.b\x1b\\text\x1b]8;;\x1b\\"


def test_title_is_one_clean_sequence():
    assert term.title("a.pdf \u00b7 3/12") == b"\x1b]2;a.pdf \xc2\xb7 3/12\x1b\\"
    assert term.title("evil\x1b]2;x\x07\nname") == b"\x1b]2;evil ]2;x  name\x1b\\"     # no way out of the title


def test_parse_mouse():
    assert term.parse_mouse("\x1b[<0;43;15M") == term.Mouse(0, 43, 15, True, 42.5, 14.5)
    assert term.parse_mouse("\x1b[<0;43;15m") == term.Mouse(0, 43, 15, False, 42.5, 14.5)
    assert term.parse_mouse("\x1b[<65;1;1M").button == 65
    assert term.parse_mouse("\x1b[<0;909;609M", cell=(40, 20)) == term.Mouse(0, 46, 16, True, 45.45, 15.225)
    assert term.parse_mouse("\x1b[<0;0;0M", cell=(40, 20)) == term.Mouse(0, 1, 1, True, 0, 0)
    assert term.parse_mouse("a") is None and term.parse_mouse("\x1b[A") is None


def feed(*reads):
    inp, keys, events = term.Input(), [], []
    for data in reads:
        k, e = inp.feed(data)
        keys += k
        events += e
    return inp, keys, events


def test_keys_are_tokenized():
    _, keys, events = feed("ab\x1b[A\x1b[6~\r\x1b[<0;4;5M:")
    assert keys == ["a", "b", "\x1b[A", "\x1b[6~", "\r", "\x1b[<0;4;5M", ":"] and events == []


def test_replies_become_events_and_are_not_keys():
    _, keys, events = feed("\x1b[6;18;9t\x1b]11;rgb:1717/1919/1d1d\x1b\\\x1b]10;rgb:d2d2/d4d4/d9d9\x07\x1b[?997;1n")
    assert keys == []
    assert events == [("cell", (18, 9)), ("bg", (0x17, 0x19, 0x1d)), ("fg", (0xd2, 0xd4, 0xd9)), ("theme", None)]


def test_replies_mixed_with_keys_in_one_read():
    _, keys, events = feed("n\x1b[6;20;10tp\x1b]11;rgb:ffff/ffff/ffff\x1b\\q")
    assert keys == ["n", "p", "q"]
    assert events == [("cell", (20, 10)), ("bg", (255, 255, 255))]


@pytest.mark.parametrize("whole", ["\x1b[6;20;10t", "\x1b]11;rgb:1717/1919/1d1d\x1b\\", "\x1b[<0;43;15M", "\x1b[6~"])
def test_a_sequence_split_across_reads_is_put_back_together(whole):
    for cut in range(1, len(whole)):
        inp, keys, events = feed("a" + whole[:cut], whole[cut:] + "b")
        assert not inp.pending
        assert keys in (["a", "b"], ["a", whole, "b"]), (cut, keys)
        assert len(events) + (whole in keys) == 1, (cut, events)


def test_a_lone_escape_is_held_then_flushed_as_a_key():
    inp = term.Input()
    assert inp.feed("\x1b") == ([], []) and inp.pending == "\x1b"
    assert inp.flush() == ["\x1b"] and inp.pending == ""
    assert inp.flush() == []


def test_escape_followed_by_a_key_is_not_held():
    inp, keys, _ = feed("\x1bq")
    assert keys == ["\x1b", "q"] and not inp.pending


def test_short_color_values():
    _, _, events = feed("\x1b]11;rgb:f/8/0\x07")
    assert events == [("bg", (255, 136, 0))]


def test_replies_about_images():
    inp = term.Input()
    assert inp.feed("n\x1b_Gi=1000007;OK\x1b\\\x1b_Gi=12;ENOENT:image not found\x1b\\p") == (
        ["n", "p"], [("receipt", 7), ("lost", 12)])
    assert inp.feed("\x1b_Gi=3,p=1;OK\x1b\\") == ([], [])            # nothing to do
    assert inp.feed("\x1b_Gi=10000") == ([], []) and inp.feed("08;EINVAL\x1b\\") == ([], [("receipt", 8)])
    inp.feed("\x1b_Gi=10")
    assert inp.flush() == []                                      # half a reply must not act as keys: G, i, =


def test_a_receipt_question_is_not_an_image():
    assert term.receipt(7) == b"\x1b_Gi=1000007,s=1,v=1,a=q,t=d,f=24;AAAA\x1b\\"
    assert term.place(5, 10, 4, report=True).endswith(b"q=1\x1b\\") and term.place(5, 10, 4).endswith(b"q=2\x1b\\")


def test_a_url_cannot_break_out_of_its_hyperlink():
    url = "https://a.b/x?q=1&r=[2]#%20~"
    assert term.hyperlink(url, " ") == f"\x1b]8;;{url}\x1b\\ \x1b]8;;\x1b\\"
    assert term.hyperlink("https://a.b/\x1b\\\x07 é", " ").startswith("\x1b]8;;https://a.b/%1B\\%07%20%C3%A9\x1b\\")


def test_pixel_mouse_reply():
    inp = term.Input()
    for answer, able in (("0", False), ("1", True), ("2", True), ("3", True), ("4", False)):
        assert inp.feed(f"a\x1b[?1016;{answer}$yb") == (["a", "b"], [("pixels", able)])
    assert inp.feed("\x1b[?1016;2$") == ([], []) and inp.feed("y") == ([], [("pixels", True)])      # in two reads


def test_a_drag_out_of_the_pane_has_negative_pixels():
    keys, events = term.Input().feed("\x1b[<32;-12;30M\x1b[<0;-12;-3m")
    assert keys == ["\x1b[<32;-12;30M", "\x1b[<0;-12;-3m"] and not events
    mouse = term.parse_mouse(keys[0], (20, 10))
    assert (mouse.button, mouse.press, mouse.x, mouse.y) == (32, True, -1.2, 1.5)
    half = term.Input()
    assert half.feed("\x1b[<32;-") == ([], []) and half.feed("12;30M")[0] == keys[:1]


def test_layers():
    assert b"z=1," in term.place(7, 60, 40, layer=1) and b"z=1," in term.image(b"x", 6, 4, layer=1)
