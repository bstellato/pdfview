"""Command line entry point."""
import argparse
import getpass
import os
import subprocess
import sys
from importlib.metadata import PackageNotFoundError, version

from .document import Document


def package_version():
    try:
        return version("pdfview")
    except PackageNotFoundError:
        return "unknown"


def parser():
    p = argparse.ArgumentParser(prog="pdfview", description="PDF viewer for terminals that show kitty-graphics images.",
                                epilog="Press ? in the viewer for the keys.")
    p.add_argument("file", nargs="?", help="PDF file to open")
    p.add_argument("page", nargs="?", type=int, default=1, help="page to start on (default 1)")
    p.add_argument("--synctex-forward", metavar="LINE:COL:TEX",
                   help="for editors: show this line of LaTeX source in the pdfview that has the file open, and exit")
    p.add_argument("--check-terminal", action="store_true",
                   help="test what this terminal supports (images, mouse, clipboard) and save the answers")
    p.add_argument("--version", action="version", version=f"pdfview {package_version()}")
    return p


def open_document(path, ask=getpass.getpass):
    """Open a PDF, asking for the password when it needs one."""
    try:
        return Document(path)
    except ValueError as e:
        if "password-protected" not in str(e):
            raise
    for _ in range(3):
        try:
            return Document(path, password=ask(f"Password for {path}: "))
        except ValueError as e:
            if "password-protected" not in str(e):
                raise
    raise ValueError(f"wrong password for {path}")


def tell_editor(message):
    """Show a message in the Neovim that started us, if one did: it hides what its jobs print."""
    server = os.environ.get("NVIM")
    if server:
        text = message.replace("'", "''")
        try:
            subprocess.run(["nvim", "--server", server, "--remote-expr",
                            f"luaeval('vim.notify(_A, vim.log.levels.WARN)', '{text}')"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5, check=False)
        except (OSError, subprocess.TimeoutExpired):
            pass                                      # the message is on stderr too


def synctex_forward(position, pdf):
    """Forward search: show a line of source in the viewer that is already open."""
    from . import remote, synctex
    try:
        place = synctex.forward(pdf, *synctex.parse_position(position))
        if not remote.post(pdf, place):
            raise ValueError(f"{os.path.basename(pdf)} is not open in pdfview")
    except ValueError as e:
        tell_editor(f"pdfview: {e}")
        sys.exit(f"pdfview: {e}")
    return 0


def main(argv=None):
    args = parser().parse_args(argv)
    if args.check_terminal:
        from . import check
        return check.main()
    if not args.file:
        parser().error("the following arguments are required: file")
    if args.synctex_forward:
        return synctex_forward(args.synctex_forward, args.file)
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        sys.exit("pdfview: needs a terminal on stdin and stdout")
    try:
        doc = open_document(args.file)
    except (ValueError, KeyboardInterrupt, EOFError) as e:
        sys.exit(f"pdfview: {e}" if str(e) else "pdfview: cancelled")
    from .viewer import Viewer
    Viewer(doc, args.page).run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
