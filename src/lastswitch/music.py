"""Hand one music file from this computer to a speaker.

A speaker fetches its music itself, so for a moment this computer has to offer the file.
Only that one file, only to the chosen speakers, only at a secret address, and only
until the music ends.
"""

from __future__ import annotations

import os
import re
import secrets
import socket
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .control import DeviceError

# Each kind of file, and the names speakers use for it.
KINDS = {
    ".mp3": ("audio/mpeg", "audio/mp3", "audio/x-mp3", "audio/mpeg3"),
    ".m4a": ("audio/mp4", "audio/x-m4a", "audio/m4a", "audio/aac"),
    ".aac": ("audio/aac", "audio/x-aac", "audio/aacp", "audio/vnd.dlna.adts"),
    ".flac": ("audio/flac", "audio/x-flac"),
    ".wav": ("audio/wav", "audio/x-wav", "audio/wave"),
    ".ogg": ("audio/ogg", "application/ogg", "audio/x-vorbis+ogg", "audio/x-vorbis"),
    ".wma": ("audio/x-ms-wma", "audio/wma"),
}

MAX_SONGS = 1000


def kind_for(path: str, accepted: set[str]) -> str:
    """The name for this file that the speaker understands."""
    ending = os.path.splitext(path)[1].lower()
    names = KINDS.get(ending)
    if not names:
        raise DeviceError(f"{os.path.basename(path)} is not a music file this tool knows ("
                          + ", ".join(k[1:] for k in KINDS) + ")")
    if not accepted:
        return names[0]
    for name in names:
        if name in accepted:
            return name
    can = [k[1:] for k, others in KINDS.items() if accepted & set(others)]
    raise DeviceError(f"the speaker does not play {ending[1:]} files"
                      + (f" (it plays {', '.join(can)})" if can else ""))


def can_play(path: str, accepted: set[str]) -> bool:
    try:
        return bool(kind_for(path, accepted)) and os.path.isfile(path)
    except DeviceError:
        return False


def _in_order(name: str) -> tuple:
    """Sorts names the way people count: song 2 comes before song 10."""
    parts = re.split(r"([0-9]+)", name.casefold())
    return [int(part) if n % 2 else part for n, part in enumerate(parts)], name


def music_in(folder: str) -> list[str]:
    """The music files in a folder and the folders inside it, in the order to play them."""
    if not os.path.isdir(folder):
        raise DeviceError(f"there is no folder called {folder}")
    found: list[str] = []
    for place, folders, files in os.walk(folder):
        folders.sort(key=_in_order)
        found += [os.path.join(place, name) for name in sorted(files, key=_in_order)
                  if os.path.splitext(name)[1].lower() in KINDS and not name.startswith(".")]
        if len(found) >= MAX_SONGS:
            break
    return found[:MAX_SONGS]


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    listeners: frozenset[str] = frozenset()

    def verify_request(self, request: object, client_address: tuple) -> bool:
        return client_address[0] in self.listeners

    def handle_error(self, request: object, client_address: object) -> None:
        if not isinstance(sys.exception(), OSError):  # a speaker that hangs up early is normal
            super().handle_error(request, client_address)


class MusicFile:
    """Use as `with MusicFile(path, kind, ["192.168.1.9"]) as music:` and play music.url."""

    def __init__(self, path: str, kind: str, listeners: list[str]):
        if not os.path.isfile(path):
            raise DeviceError(f"there is no file called {path}")
        with open(path, "rb"):
            pass  # complain now, not when the speaker asks
        self.path, self.kind = path, kind
        self.reached = 0.0  # how much of the file a speaker has fetched so far, 0 to 1
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect((listeners[0], 9))  # sends nothing; tells which of our addresses the speaker sees
            here = probe.getsockname()[0]
        self.page = f"/{secrets.token_urlsafe(16)}/music{os.path.splitext(path)[1].lower()}"
        music = self

        class Handler(_Handler):
            owner = music

        self._server = _Server((here, 0), Handler)
        self._server.listeners = frozenset(listeners)
        self.url = f"http://{here}:{self._server.server_address[1]}{self.page}"

    def __enter__(self) -> MusicFile:
        threading.Thread(target=self._server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True).start()
        return self

    def __exit__(self, *_: object) -> None:
        self._server.shutdown()
        self._server.server_close()


class _Handler(BaseHTTPRequestHandler):
    owner: MusicFile
    timeout = 10

    def do_GET(self) -> None:
        self._answer(True)

    def do_HEAD(self) -> None:
        self._answer(False)

    def _answer(self, with_music: bool) -> None:
        if not secrets.compare_digest(self.path.encode("latin-1", "replace"), self.owner.page.encode()):
            self.send_error(404)
            return
        with open(self.owner.path, "rb") as file:
            size = os.fstat(file.fileno()).st_size
            first, last, status = 0, size - 1, 200
            asked = re.fullmatch(r"bytes=(\d{0,18})-(\d{0,18})", self.headers.get("Range", ""), re.ASCII)
            if asked and (asked[1] or asked[2]):
                if asked[1]:
                    first, last = int(asked[1]), min(int(asked[2] or last), last)
                else:
                    first = max(0, size - int(asked[2]))
                status = 206
                if first > last:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
            self.send_response(status)
            self.send_header("Content-Type", self.owner.kind)
            self.send_header("Content-Length", str(last - first + 1))
            self.send_header("Accept-Ranges", "bytes")
            if status == 206:
                self.send_header("Content-Range", f"bytes {first}-{last}/{size}")
            self.send_header("transferMode.dlna.org", "Streaming")
            self.end_headers()
            if not with_music:
                return
            self.connection.settimeout(3600)  # a paused speaker stops taking music for a while
            file.seek(first)
            left = last - first + 1
            while left > 0 and (piece := file.read(min(65536, left))):
                self.wfile.write(piece)
                left -= len(piece)
                self.owner.reached = max(self.owner.reached, (last + 1 - left) / size)

    def log_message(self, *_: object) -> None:
        pass
