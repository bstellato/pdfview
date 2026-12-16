"""Forward search: from the output of TeX's synctex command to a place, and the mailbox of a running viewer."""
import os
import socket
import time

import pytest

from pdfview import cli, remote, synctex
from pdfview.synctex import Place

HEAD = "This is SyncTeX command line utility, version 1.5\n"


def answer(*records):
    """What `synctex view` prints for (page, x0, y0, x1, y1) boxes."""
    if not records:
        return HEAD
    body = "".join(f"Output:main.pdf\nPage:{page}\nx:{x0}\ny:{y1}\nh:{x0}\nv:{y1}\nW:{x1 - x0}\nH:{y1 - y0}\n"
                   "before:\noffset:0\nmiddle:\nafter:\n" for page, x0, y0, x1, y1 in records)
    return HEAD + "SyncTeX result begin\n" + body + "SyncTeX result end\n"


@pytest.fixture
def pdf(tmp_path):
    (tmp_path / "main.synctex.gz").touch()
    (tmp_path / "main.pdf").touch()
    return str(tmp_path / "main.pdf")


# --- the position an editor gives -----------------------------------------------
def test_parse_position():
    assert synctex.parse_position("12:3:/a/b: c.tex") == (12, 3, "/a/b: c.tex")
    for bad in ("12", "12:3", "12:3:", "x:3:a.tex", "a.tex:12:3", ""):
        with pytest.raises(ValueError, match="LINE:COL:FILE"):
            synctex.parse_position(bad)


# --- which boxes count ------------------------------------------------------------
@pytest.mark.parametrize("records, page, box", [
    # two lines of a paragraph, listed twice and in any order
    ([(3, 100, 112, 500, 124), (3, 100, 100, 500, 112), (3, 100, 112, 500, 124)], 3, (100, 100, 500, 124)),
    # the paragraph's own box and the whole page around the line are left out
    ([(1, 100, 300, 500, 312), (1, 90, 280, 510, 600), (1, 0, 0, 612, 792)], 1, (100, 300, 500, 312)),
    # ... also when the best match is the box around the lines
    ([(1, 90, 280, 510, 600), (1, 100, 300, 500, 312)], 1, (100, 300, 500, 312)),
    # the line that ended the page also made its footer
    ([(2, 100, 690, 500, 702), (2, 100, 750, 500, 762)], 2, (100, 690, 500, 702)),
    # the neighbor column is not part of the paragraph
    ([(1, 50, 100, 290, 112), (1, 310, 100, 550, 112), (1, 50, 112, 290, 124)], 1, (50, 100, 290, 124)),
    # a paragraph that goes on overleaf: where it starts
    ([(4, 100, 700, 500, 712), (5, 100, 80, 500, 92)], 4, (100, 700, 500, 712)),
    # boxes without a size are not text
    ([(1, 72, 72, 72, 72), (1, 100, 39, 500, 39), (6, 100, 200, 500, 212)], 6, (100, 200, 500, 212)),
    # lines joined one by one, each next to the one before
    ([(1, 100, 100, 500, 112), (1, 100, 140, 500, 152), (1, 100, 120, 500, 132)], 1, (100, 100, 500, 152)),
    # the first line of a proof: "Proof." has a box of its own inside the line
    ([(2, 20, 109, 315, 121), (2, 20, 111, 60, 121)], 2, (20, 109, 315, 121)),
    # ... also when the box inside is the best match, and with the page around both
    ([(2, 20, 111, 60, 121), (2, 20, 109, 315, 121), (2, 0, 0, 612, 792)], 2, (20, 109, 315, 121)),
    # a caption does not pull in the figure above it
    ([(1, 100, 400, 500, 410), (1, 100, 412, 500, 422), (1, 100, 50, 700, 395)], 1, (100, 400, 500, 422)),
    # ... but a figure is found by its own line
    ([(1, 100, 50, 500, 395)], 1, (100, 50, 500, 395)),
])
def test_box_of_a_source_line(pdf, synctex_command, records, page, box):
    synctex_command(answer(*records))
    place = synctex.forward(pdf, 12, 3, "/src/main.tex")
    assert (place.page, place.source) == (page, "main.tex:12") and place.box == pytest.approx(box)


def test_command_line(pdf, synctex_command):
    args = synctex_command(answer((1, 1, 1, 2, 2)))
    synctex.forward(pdf, 12, 3, "/src/it's a file.tex")
    assert args.read_text().splitlines() == ["view", "-i", "12:3:/src/it's a file.tex", "-o", pdf]


# --- what can go wrong ---------------------------------------------------------------
def test_line_without_output(pdf, synctex_command):
    synctex_command(answer())
    with pytest.raises(ValueError, match="main.tex:2 is not in the PDF"):
        synctex.forward(pdf, 2, 1, "main.tex")


def test_not_compiled_with_synctex(tmp_path):
    with pytest.raises(ValueError, match="no paper.synctex.gz"):
        synctex.forward(str(tmp_path / "paper.pdf"), 2, 1, "main.tex")


def test_no_synctex_command(pdf, monkeypatch, tmp_path):
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(ValueError, match="synctex command is missing"):
        synctex.forward(pdf, 2, 1, "main.tex")


def test_synctex_command_hangs(pdf, monkeypatch):
    def hang(*args, **kw):
        raise synctex.subprocess.TimeoutExpired("synctex", 20)
    monkeypatch.setattr(synctex.subprocess, "run", hang)
    with pytest.raises(ValueError, match="does not answer"):
        synctex.forward(pdf, 2, 1, "main.tex")


# --- the mailbox --------------------------------------------------------------------
PLACE = Place(3, (1.0, 2.0, 3.0, 4.0), "main.tex:12")


@pytest.fixture
def box(pdf):
    mailbox = remote.Mailbox(pdf)
    yield mailbox
    mailbox.close()


def test_post_reaches_the_viewer_of_this_file_only(box, pdf, tmp_path):
    other = remote.Mailbox(str(tmp_path / "other.pdf"))
    assert box.receive() is None
    assert remote.post(pdf, PLACE) == 1 and box.receive() == PLACE
    assert box.receive() is None and other.receive() is None
    other.close()


def test_post_finds_the_file_under_another_name(box, pdf, tmp_path, monkeypatch):
    os.symlink(tmp_path, tmp_path / "link")
    assert remote.post(str(tmp_path / "link" / "main.pdf"), PLACE) == 1
    monkeypatch.chdir(tmp_path)
    assert remote.post("main.pdf", PLACE) == 1


def test_the_newest_place_wins(box, pdf):
    remote.post(pdf, PLACE)
    remote.post(pdf, Place(5, PLACE.box, "main.tex:99"))
    assert box.receive().page == 5 and box.receive() is None


def test_only_the_user_can_reach_the_mailbox(box):
    assert os.stat(remote.folder()).st_mode & 0o777 == 0o700


def test_closed_and_crashed_viewers_do_not_count(box, pdf):
    crashed = f"{box.path}9"
    s = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    s.bind(crashed)
    s.close()                                         # the file stays, nobody listens
    assert remote.post(pdf, PLACE) == 1 and not os.path.exists(crashed)
    box.close()
    assert remote.post(pdf, PLACE) == 0 and os.listdir(remote.folder()) == []


def test_a_file_left_by_a_crash_is_replaced(box, pdf):
    again = remote.Mailbox(pdf)                       # the same process id, so the same path
    assert remote.post(pdf, PLACE) == 1 and again.receive() == PLACE


def test_a_full_mailbox_counts_as_open(box, pdf):
    for _ in range(2000):                             # the viewer is in the pager and reads nothing
        assert remote.post(pdf, PLACE) == 1


@pytest.mark.parametrize("message", [b"", b"hello", b"[]", b'{"page": 1}', b'{"page":1,"box":[1,2],"source":""}',
                                     b'{"page":"x","box":[1,2,3,4],"source":""}', b"\xff\xfe"])
def test_other_messages_are_ignored(box, pdf, message):
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
        s.sendto(message, box.path)
    remote.post(pdf, PLACE)
    assert box.receive() == PLACE


# --- the command editors run ------------------------------------------------------------
def test_synctex_forward(box, pdf, synctex_command):
    synctex_command(answer((3, 1, 2, 3, 4)))
    assert cli.main(["--synctex-forward", "12:1:/src/main.tex", pdf]) == 0
    assert box.receive() == PLACE


def test_synctex_forward_says_what_is_wrong(pdf, synctex_command):
    synctex_command(answer((3, 1, 2, 3, 4)))
    with pytest.raises(SystemExit, match="pdfview: main.pdf is not open in pdfview"):
        cli.main(["--synctex-forward", "12:1:main.tex", pdf])
    with pytest.raises(SystemExit, match="LINE:COL:FILE"):
        cli.main(["--synctex-forward", "main.tex", pdf])


def test_neovim_shows_the_message(pdf, monkeypatch):
    ran = []
    monkeypatch.setenv("NVIM", "/tmp/nvim.sock")
    monkeypatch.setattr(cli.subprocess, "run", lambda args, **kw: ran.append(args))
    cli.tell_editor("pdfview: it's not open")
    assert ran == [["nvim", "--server", "/tmp/nvim.sock", "--remote-expr",
                    "luaeval('vim.notify(_A, vim.log.levels.WARN)', 'pdfview: it''s not open')"]]


def test_neovim_is_gone(monkeypatch, tmp_path):
    monkeypatch.setenv("NVIM", "/tmp/nvim.sock")
    monkeypatch.setenv("PATH", str(tmp_path))
    cli.tell_editor("hello")                          # no error


# --- backward: from a spot to its source line --------------------------------------------
def source(*answers):
    """What `synctex edit` prints for (file, line) answers."""
    return HEAD + "".join(f"SyncTeX result begin\nOutput:main.pdf\nInput:{file}\nLine:{line}\nColumn:-1\nOffset:0\n"
                          "Context:\nSyncTeX result end\n" for file, line in answers)


def test_backward(pdf, synctex_command, tmp_path):
    (tmp_path / "main.tex").touch()
    args = synctex_command(source((f"{tmp_path}/./main.tex", 12), ("other.tex", 99)))
    assert synctex.backward(pdf, 3, 100, 200.126) == (str(tmp_path / "main.tex"), 12)
    assert args.read_text().splitlines() == ["edit", "-o", f"3:100.00:200.13:{pdf}"]


def test_backward_from_a_relative_name(pdf, synctex_command, tmp_path):
    (tmp_path / "parts").mkdir()
    (tmp_path / "parts" / "a b.tex").touch()
    synctex_command(source(("./parts/a b.tex", 3)))
    assert synctex.backward(pdf, 1, 1, 1) == (str(tmp_path / "parts" / "a b.tex"), 3)


def test_backward_without_an_answer(pdf, synctex_command):
    synctex_command(HEAD)
    with pytest.raises(ValueError, match="no source line"):
        synctex.backward(pdf, 1, 1, 1)
    synctex_command(source(("/gone/main.tex", 3)))
    with pytest.raises(ValueError, match="/gone/main.tex does not exist"):
        synctex.backward(pdf, 1, 1, 1)


def wait_for(path):
    end = time.time() + 10
    while not (path.exists() and path.read_text().endswith("end\n")):
        assert time.time() < end, f"{path} was not written"
        time.sleep(0.02)
    return path.read_text().splitlines()[:-1]


def recorder(folder, name):
    """A program that writes its arguments to a file."""
    script = folder / name
    script.write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" end > "{folder}/{name}.args"\n')
    script.chmod(0o755)
    return folder / f"{name}.args"


def test_open_editor(tmp_path, monkeypatch):
    nvim, other = recorder(tmp_path, "nvim"), recorder(tmp_path, "other")
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    synctex.open_editor("/src/a b.tex", 12)
    assert wait_for(nvim) == ["--headless", "-c", "VimtexInverseSearch 12 '/src/a b.tex'", "-c", "qa!"]
    monkeypatch.setenv("PDFVIEW_EDITOR", "other --goto '%f:%l'")
    synctex.open_editor("/src/a b.tex", 12)
    assert wait_for(other) == ["--goto", "/src/a b.tex:12"]


@pytest.mark.parametrize("command", ["no-such-editor %f", "'unbalanced", " "])
def test_editor_that_cannot_run(monkeypatch, command):
    monkeypatch.setenv("PDFVIEW_EDITOR", command)
    with pytest.raises(ValueError, match="cannot run the editor"):
        synctex.open_editor("/src/main.tex", 12)
