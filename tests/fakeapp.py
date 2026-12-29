"""Builds tiny made-up Android apps for the tests, so no real app has to be stored here."""

from __future__ import annotations

import struct
import zipfile

# One step in a method: a text, and optionally the function it is handed to:
# ("SetLamp", ("com.acme.Upnp", "getAction", "com.acme.Action"))
Step = tuple[str, tuple[str, str, str] | None]


def _uleb(value: int) -> bytes:
    out = bytearray()
    while value > 0x7F:
        out.append(value & 0x7F | 0x80)
        value >>= 7
    out.append(value)
    return bytes(out)


def _type(name: str) -> str:
    return name if name in ("V", "I") else f"L{name.replace('.', '/')};"


def make_dex(classes: dict[str, dict[str, list[Step]]]) -> bytes:
    strings: list[str] = []
    types: list[int] = []
    protos: list[tuple[int, int | None]] = []
    methods: list[tuple[int, int, int]] = []

    def ref(table: list, item) -> int:
        if item not in table:
            table.append(item)
        return table.index(item)

    def type_ref(name: str) -> int:
        return ref(types, ref(strings, _type(name)))

    def method_ref(cls: str, name: str, returns: str, takes: str | None) -> int:
        proto = ref(protos, (type_ref(returns), type_ref(takes) if takes else None))
        return ref(methods, (type_ref(cls), proto, ref(strings, name)))

    own = {c: {m: method_ref(c, m, "V", None) for m in ms} for c, ms in classes.items()}
    code: dict[int, bytes] = {}
    for cls, body in classes.items():
        for name, steps in body.items():
            out = b""
            for text, target in steps:
                out += struct.pack("<BBH", 0x1A, 0, ref(strings, text))
                if target:
                    out += struct.pack("<BBHH", 0x71, 0x10, method_ref(
                        target[0], target[1], target[2], "java.lang.String"), 0)
            code[own[cls][name]] = out + b"\x0e\x00"

    pos = 0x70
    layout = {}
    for key, count, size in (("s", len(strings), 4), ("t", len(types), 4), ("p", len(protos), 12),
                             ("m", len(methods), 8), ("c", len(classes), 32)):
        layout[key] = pos
        pos += count * size
    data = bytearray()

    def put(blob: bytes) -> int:
        while (pos + len(data)) % 4:
            data.append(0)
        at = pos + len(data)
        data.extend(blob)
        return at

    string_at = [put(_uleb(len(s)) + s.encode() + b"\0") for s in strings]
    params = {p: put(struct.pack("<IHH", 1, p[1], 0)) for p in protos if p[1] is not None}
    code_at = {m: put(struct.pack("<4HII", 1, 0, 1, 0, 0, len(b) // 2) + b) for m, b in code.items()}
    class_rows = b""
    for cls, body in own.items():
        blob, last = _uleb(0) * 2 + _uleb(len(body)) + _uleb(0), 0
        for index in sorted(body.values()):
            blob += _uleb(index - last) + _uleb(9) + _uleb(code_at[index])
            last = index
        class_rows += struct.pack("<8I", type_ref(cls), 1, 0, 0, 0, 0, put(blob), 0)
    rows = b"".join(struct.pack("<I", a) for a in string_at)
    rows += b"".join(struct.pack("<I", t) for t in types)
    rows += b"".join(struct.pack("<III", 0, p[0], params.get(p, 0)) for p in protos)
    rows += b"".join(struct.pack("<HHI", *m) for m in methods) + class_rows
    head = b"dex\n035\0" + bytes(24) + struct.pack("<6I", 0, 0x70, 0x12345678, 0, 0, 0)
    head += struct.pack("<12I", len(strings), layout["s"], len(types), layout["t"], len(protos),
                        layout["p"], 0, 0, len(methods), layout["m"], len(classes), layout["c"])
    return (head + bytes(0x70 - len(head)) + rows + bytes(data))


def make_manifest(package: str, permissions: tuple[str, ...] = ()) -> bytes:
    strings = ["manifest", "package", package, "uses-permission", "name", *permissions]
    offsets, blob = [], b""
    for s in strings:
        offsets.append(len(blob))
        blob += struct.pack("<H", len(s)) + s.encode("utf-16-le") + b"\0\0"
    blob += bytes(-len(blob) % 4)
    start = 28 + 4 * len(strings)
    pool = struct.pack("<HHI5I", 1, 28, start + len(blob), len(strings), 0, 0, start, 0)
    pool += b"".join(struct.pack("<I", o) for o in offsets) + blob

    def element(tag: int, attribute: int, value: int) -> bytes:
        body = struct.pack("<IIHHHHHH", 0xFFFFFFFF, tag, 20, 20, 1, 0, 0, 0)
        body += struct.pack("<IIIHBBI", 0xFFFFFFFF, attribute, value, 8, 0, 3, value)
        return struct.pack("<HHIII", 0x102, 16, 16 + len(body), 1, 0xFFFFFFFF) + body

    rest = pool + element(0, 1, 2) + b"".join(element(3, 4, 5 + i) for i in range(len(permissions)))
    return struct.pack("<HHI", 3, 8, 8 + len(rest)) + rest


def make_app(path, classes, package: str = "com.acme.lamp", permissions: tuple[str, ...] = (),
             files: dict[str, bytes] | None = None) -> str:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("AndroidManifest.xml", make_manifest(package, permissions))
        archive.writestr("classes.dex", make_dex(classes))
        for name, data in (files or {}).items():
            archive.writestr(name, data)
    return str(path)


LOOKUP = ("x.y.Z", "q", "x.y.A")  # a scrambled "getAction": one text in, one object out

ACME_LAMP = {
    "x.y.Search": {"run": [("M-SEARCH * HTTP/1.1", None)]},
    "a.b.C": {
        "find": [("urn:acme-home:service:lamp:2", ("java.lang.String", "equals", "I"))],
        "go": [(w, LOOKUP) for w in ("SetPower", "GetPower", "SetColour", "GetColour", "GetFirmware")],
    },
    "a.b.Log": {"tag": [("GetPowerResponseParser", ("a.b.Log", "d", "V"))]},
}
