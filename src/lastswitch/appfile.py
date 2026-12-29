"""Open an .apk or .xapk safely.

App files come from strangers, so: nothing is written to disk, nothing is run,
and there are limits on how much we are willing to unpack into memory.
"""

from __future__ import annotations

import io
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass
from typing import BinaryIO

MAX_FILE = 300 * 1024 * 1024
MAX_TOTAL = 3 * 1024 * 1024 * 1024
MAX_ENTRIES = 200_000
MAX_DEPTH = 3
MAX_LIST = 16 * 1024 * 1024  # size of an archive's own list of files; Python reads it whole

_PACKAGES = (".apk", ".xapk", ".apks", ".apkm", ".zip")
# Pictures, sound and fonts cannot tell us how the app talks to a device.
_SKIP = (".png", ".jpg", ".jpeg", ".webp", ".gif", ".mp3", ".mp4", ".ogg", ".wav", ".m4a",
         ".webm", ".ttf", ".otf", ".woff", ".woff2", ".eot", ".riv", ".tflite", ".rsa", ".sf",
         ".ico", ".svg", ".css", ".dm", ".prof", ".profm")


class AppFileError(ValueError):
    """The file cannot be read as an Android app."""


@dataclass
class Member:
    path: str    # "base.apk!classes.dex" when nested
    data: bytes


class _Budget:
    def __init__(self) -> None:
        self.bytes = MAX_TOTAL
        self.entries = MAX_ENTRIES


def read_members(path: str, skipped: list[str]) -> Iterator[Member]:
    """Yield every useful file inside the app. Unreadable ones go to `skipped`."""
    try:
        with open(path, "rb") as handle:
            _check_list(handle)
        with zipfile.ZipFile(path) as archive:
            yield from _walk(archive, "", 0, _Budget(), skipped)
    except (zipfile.BadZipFile, NotImplementedError, ValueError) as err:
        if isinstance(err, AppFileError):
            raise
        raise AppFileError("this is not a readable .apk or .xapk file") from err


def _check_list(handle: BinaryIO) -> None:
    """Refuse a huge list of files before Python loads it."""
    size = handle.seek(0, io.SEEK_END)
    handle.seek(max(0, size - 65_557))
    tail = handle.read()
    # Where Python looks for the end record: the last 22 bytes, else the last mark before that.
    at = len(tail) - 22
    if tail[max(0, at):][:4] != b"PK\5\6" or tail[-2:] != b"\0\0":
        at = tail.rfind(b"PK\5\6")
    if at < 0 or len(tail) - at < 22:
        raise zipfile.BadZipFile("no list of files")
    if tail[max(0, at - 20):at].startswith(b"PK\6\7"):  # only for files over 4 GB
        raise zipfile.BadZipFile("unusual archive")
    if int.from_bytes(tail[at + 12:at + 16], "little") > MAX_LIST:
        raise AppFileError("this file has too many entries to be a normal app")


def _read(archive: zipfile.ZipFile, info: zipfile.ZipInfo) -> bytes:
    """Never unpack more than the declared size, so an entry that lies cannot fill the memory.

    Android itself only allows these two methods, and only they can be stopped in time."""
    if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
        raise ValueError("unusual compression")
    with archive.open(info) as handle:
        return handle.read(info.file_size)


def _walk(archive: zipfile.ZipFile, prefix: str, depth: int, budget: _Budget,
          skipped: list[str]) -> Iterator[Member]:
    for info in archive.infolist():
        budget.entries -= 1
        if budget.entries < 0:
            raise AppFileError("this file has too many entries to be a normal app")
        name = info.filename
        lower = name.lower()
        if info.is_dir() or lower.endswith(_SKIP):
            continue
        if info.file_size > MAX_FILE or info.file_size > budget.bytes:
            skipped.append(f"{prefix}{name} (too large)")
            continue
        budget.bytes -= info.file_size
        try:
            data = _read(archive, info)
        except (zipfile.BadZipFile, RuntimeError, NotImplementedError, OSError,
                EOFError, ValueError) as err:
            skipped.append(f"{prefix}{name} ({err})")
            continue
        except Exception as err:  # zlib.error and friends: damaged entry
            skipped.append(f"{prefix}{name} ({type(err).__name__})")
            continue
        if lower.endswith(_PACKAGES) and data[:2] == b"PK":
            if depth >= MAX_DEPTH:
                skipped.append(f"{prefix}{name} (nested too deeply)")
                continue
            try:
                _check_list(io.BytesIO(data))
                with zipfile.ZipFile(io.BytesIO(data)) as inner:
                    yield from _walk(inner, f"{prefix}{name}!", depth + 1, budget, skipped)
            except (zipfile.BadZipFile, NotImplementedError, ValueError):
                skipped.append(f"{prefix}{name} (damaged)")
            continue
        yield Member(prefix + name, data)
