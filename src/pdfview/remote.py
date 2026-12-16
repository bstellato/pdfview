"""How another program, such as an editor, tells a running viewer to show a place.

Every viewer has a mailbox: a Unix datagram socket in a folder only the user can open,
named after the file it shows. A message is one Place as JSON."""
import contextlib
import glob
import hashlib
import json
import os
import socket
from dataclasses import asdict

from .synctex import Place


def folder():
    base = os.environ.get("XDG_STATE_HOME") or os.path.join(os.path.expanduser("~"), ".local", "state")
    return os.path.join(base, "pdfview", "open")


def _address(pdf):
    """The start of the socket's path. Short, because a socket's path may have only about 100 characters."""
    return os.path.join(folder(), hashlib.sha256(os.path.realpath(pdf).encode()).hexdigest()[:16])


class Mailbox:
    def __init__(self, pdf):
        os.makedirs(folder(), mode=0o700, exist_ok=True)
        self.path = f"{_address(pdf)}-{os.getpid()}"
        with contextlib.suppress(FileNotFoundError):
            os.unlink(self.path)                       # left by a crashed viewer that had our process id
        self.socket = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        try:
            self.socket.bind(self.path)
        except OSError:
            self.socket.close()
            raise
        self.socket.setblocking(False)

    def fileno(self):                                  # so select() takes it
        return self.socket.fileno()

    def receive(self):
        """The newest Place that has arrived, or None."""
        place = None
        while True:
            try:
                message = json.loads(self.socket.recv(65536))
                x0, y0, x1, y1 = map(float, message["box"])
                place = Place(int(message["page"]), (x0, y0, x1, y1), str(message["source"]))
            except BlockingIOError:
                return place
            except (ValueError, KeyError, TypeError):
                continue                               # not from us

    def close(self):
        self.socket.close()
        with contextlib.suppress(FileNotFoundError):
            os.unlink(self.path)


def post(pdf, place):
    """Send a Place to every viewer that shows this file. Returns how many there are."""
    reached = 0
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as out:
        out.setblocking(False)
        for path in glob.glob(glob.escape(_address(pdf)) + "-*"):
            try:
                out.sendto(json.dumps(asdict(place)).encode(), path)
            except ConnectionRefusedError:             # a viewer that crashed
                with contextlib.suppress(FileNotFoundError):
                    os.unlink(path)
                continue
            except FileNotFoundError:
                continue                               # it quit just now
            except OSError:
                pass                                   # its mailbox is full: it is busy, but it is there
            reached += 1
    return reached
