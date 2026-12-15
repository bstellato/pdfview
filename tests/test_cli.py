import pytest

from pdfview import cli


def test_version(capsys):
    with pytest.raises(SystemExit) as e:
        cli.main(["--version"])
    assert e.value.code == 0 and capsys.readouterr().out.startswith("pdfview ")


def test_file_is_required(capsys):
    with pytest.raises(SystemExit) as e:
        cli.main([])
    assert e.value.code == 2 and "file" in capsys.readouterr().err


def test_page_must_be_a_number(capsys, sample):
    with pytest.raises(SystemExit) as e:
        cli.main([sample, "three"])
    assert e.value.code == 2


def test_needs_a_terminal(sample):
    with pytest.raises(SystemExit) as e:          # under pytest stdin and stdout are not terminals
        cli.main([sample])
    assert "needs a terminal" in str(e.value)
    with pytest.raises(SystemExit) as e:
        cli.main(["--check-terminal"])
    assert "needs a terminal" in str(e.value)


def test_open_document_plain(sample):
    assert cli.open_document(sample, ask=None).pages == 5      # never asks


def test_open_document_asks_for_the_password(encrypted):
    asked = []
    answers = iter(["nope", "secret"])
    doc = cli.open_document(encrypted, ask=lambda prompt: asked.append(prompt) or next(answers))
    assert doc.pages == 2 and len(asked) == 2 and "Password for" in asked[0]


def test_open_document_gives_up_after_three_wrong_passwords(encrypted):
    with pytest.raises(ValueError, match="wrong password"):
        cli.open_document(encrypted, ask=lambda prompt: "nope")


def test_open_document_passes_other_errors_on(tmp_path):
    with pytest.raises(ValueError, match="no such file"):
        cli.open_document(str(tmp_path / "missing.pdf"))


def test_package_version_fallback(monkeypatch):
    def missing(name):
        raise cli.PackageNotFoundError(name)
    monkeypatch.setattr(cli, "version", missing)
    assert cli.package_version() == "unknown"
