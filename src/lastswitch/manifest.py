"""Read the few facts we need from AndroidManifest.xml (Android's binary XML)."""

from __future__ import annotations

import struct
from dataclasses import dataclass, field

MAX_PERMISSIONS = 2000
MAX_SIZE = 10_000_000  # real ones stay far below 1 MB
_VERSION_CODE, _VERSION_NAME, _NAME = 0x0101021B, 0x0101021C, 0x01010003


@dataclass
class Manifest:
    package: str = ""
    version_name: str = ""
    version_code: int = 0
    permissions: list[str] = field(default_factory=list)


def _string_pool(data: bytes, base: int) -> list[str]:
    size, count, _, flags, start = struct.unpack_from("<5I", data, base + 4)
    if 28 + 4 * count > size:
        raise IndexError("the string table is larger than its part of the file")
    utf8 = bool(flags & 0x100)
    out = []
    left = 2 * len(data)  # real files never use the same bytes for many strings
    for i in range(count):
        pos = base + start + struct.unpack_from("<I", data, base + 28 + 4 * i)[0]
        if utf8:
            pos += 2 if data[pos] & 0x80 else 1
            size = data[pos]
            pos += 1
            if size & 0x80:
                size = (size & 0x7F) << 8 | data[pos]
                pos += 1
            out.append(data[pos:pos + size].decode("utf-8", "replace"))
        else:
            size = struct.unpack_from("<H", data, pos)[0]
            pos += 2
            if size & 0x8000:
                size = (size & 0x7FFF) << 16 | struct.unpack_from("<H", data, pos)[0]
                pos += 2
            size *= 2
            out.append(data[pos:pos + size].decode("utf-16-le", "replace"))
        left -= size
        if left < 0:
            raise IndexError("strings overlap")
    return out


def parse_manifest(data: bytes) -> Manifest:
    """Never raises on damaged input: missing facts are simply left empty."""
    found = Manifest()
    strings: list[str] = []
    ids: tuple[int, ...] = ()
    if len(data) > MAX_SIZE:
        return found
    try:
        pos = struct.unpack_from("<H", data, 2)[0]
        while pos + 8 <= len(data):
            kind, header, size = struct.unpack_from("<HHI", data, pos)
            if size < 8:
                break
            if kind == 0x0001 and not strings:  # there is only one
                strings = _string_pool(data, pos)
            elif kind == 0x0180:
                ids = struct.unpack_from(f"<{(size - header) // 4}I", data, pos + header)
            elif kind == 0x0102:
                _element(data, pos + header, pos + size, strings, ids, found)
            pos += size
    except (struct.error, IndexError):
        pass
    return found


def _element(data: bytes, pos: int, end: int, strings: list[str], ids: tuple[int, ...],
             found: Manifest) -> None:
    _, name, start, size, count = struct.unpack_from("<IIHHH", data, pos)
    if count and (size < 20 or pos + start + size * count > end):
        raise IndexError("attributes run past their element")
    tag = strings[name]
    if tag not in ("manifest", "uses-permission", "uses-permission-sdk-23"):
        return
    for i in range(count):
        _, attr, raw, _, _, kind, value = struct.unpack_from(
            "<IIIHBBI", data, pos + start + size * i)
        text = strings[value] if kind == 3 else strings[raw] if raw < len(strings) else ""
        res = ids[attr] if attr < len(ids) else 0
        if tag != "manifest":
            if (res == _NAME or strings[attr] == "name") and text not in found.permissions \
                    and len(found.permissions) < MAX_PERMISSIONS:
                found.permissions.append(text)
        elif strings[attr] == "package":
            found.package = text
        elif res == _VERSION_CODE:
            found.version_code = value
        elif res == _VERSION_NAME:
            found.version_name = text
