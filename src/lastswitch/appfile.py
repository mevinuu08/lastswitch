"""Open an .apk or .xapk safely.

App files come from strangers, so: nothing is written to disk, nothing is run,
and there are limits on how much we are willing to unpack into memory.
"""

from __future__ import annotations

import io
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass

MAX_FILE = 400 * 1024 * 1024
MAX_TOTAL = 3 * 1024 * 1024 * 1024
MAX_ENTRIES = 200_000
MAX_DEPTH = 3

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
        with zipfile.ZipFile(path) as archive:
            yield from _walk(archive, "", 0, _Budget(), skipped)
    except (zipfile.BadZipFile, NotImplementedError, ValueError) as err:
        if isinstance(err, AppFileError):
            raise
        raise AppFileError("this is not a readable .apk or .xapk file") from err


def _read(archive: zipfile.ZipFile, info: zipfile.ZipInfo) -> bytes:
    """Unpack in small steps, so an entry that lies about its size cannot fill the memory.

    Android itself only allows these two methods, and only they can be unpacked in steps."""
    if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
        raise ValueError("unusual compression")
    out = bytearray()
    with archive.open(info) as handle:
        while piece := handle.read(1 << 20):
            out += piece
    return bytes(out)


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
                with zipfile.ZipFile(io.BytesIO(data)) as inner:
                    yield from _walk(inner, f"{prefix}{name}!", depth + 1, budget, skipped)
            except (zipfile.BadZipFile, NotImplementedError):
                skipped.append(f"{prefix}{name} (damaged)")
            continue
        yield Member(prefix + name, data)
