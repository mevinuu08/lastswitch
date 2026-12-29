"""A small read-only reader for Android's compiled code files (classes.dex).

It does two things and no more:
  * list every text string in the file;
  * for chosen strings, say which class and method uses them, and what they are
    handed to ("SetBinaryState" -> passed to Device.getAction).

Nothing is ever executed or decompiled. The format is documented at
https://source.android.com/docs/core/runtime/dex-format
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field

MAX_NAME = 300       # longer class or function names are cut
MAX_USES = 400_000   # places remembered per file
MAX_PASSED = 4       # functions remembered per place

# Length of every Dalvik instruction in 16-bit units, indexed by opcode.
_UNITS = [1] * 256


def _set_units(units: int, *ranges: tuple[int, int]) -> None:
    for first, last in ranges:
        for opcode in range(first, last + 1):
            _UNITS[opcode] = units


_set_units(2, (0x02, 0x02), (0x05, 0x05), (0x08, 0x08), (0x13, 0x13), (0x15, 0x16),
           (0x19, 0x1A), (0x1C, 0x1C), (0x1F, 0x20), (0x22, 0x23), (0x29, 0x29),
           (0x2D, 0x3D), (0x44, 0x6D), (0x90, 0xAF), (0xD0, 0xE2), (0xFE, 0xFF))
_set_units(3, (0x03, 0x03), (0x06, 0x06), (0x09, 0x09), (0x14, 0x14), (0x17, 0x17),
           (0x1B, 0x1B), (0x24, 0x26), (0x2A, 0x2C), (0x6E, 0x72), (0x74, 0x78),
           (0xFC, 0xFD))
_set_units(4, (0xFA, 0xFB))
_set_units(5, (0x18, 0x18))


class DexError(ValueError):
    """The file is not a dex file this reader understands."""


@dataclass(slots=True)
class Use:
    """One place in the code where a string appears."""

    cls: str                                   # com.example.Foo
    method: str                                # doThing, or "field NAME"
    passed_to: list[str] = field(default_factory=list)  # com.lib.Device.getAction


def _uleb(data: bytes, pos: int) -> tuple[int, int]:
    result = shift = 0
    while True:
        byte = data[pos]
        pos += 1
        result |= (byte & 0x7F) << shift
        if byte < 0x80:
            return result, pos
        shift += 7
        if shift > 35:
            raise DexError("bad number in file")


def _pretty(descriptor: str) -> str:
    if descriptor.startswith("L") and descriptor.endswith(";"):
        return descriptor[1:-1].replace("/", ".")
    return descriptor


class Dex:
    def __init__(self, data: bytes):
        if data[:4] != b"dex\n" or len(data) < 0x70:
            raise DexError("not a dex file")
        self.data = data
        self._budget = 4 * len(data)  # a hostile file could make us read the same code for ever
        try:
            (self._nstr, self._ostr, self._ntype, self._otype, _, self._oproto, self._nfield,
             self._ofield, self._nmeth, self._ometh, self._ncls, self._ocls
             ) = struct.unpack_from("<12I", data, 0x38)
            for count, start, size in ((self._nstr, self._ostr, 4), (self._ntype, self._otype, 4),
                                       (self._nfield, self._ofield, 8), (self._nmeth, self._ometh, 8),
                                       (self._ncls, self._ocls, 32)):
                if start + count * size > len(data):
                    raise DexError("damaged dex file: a table is larger than the file")
            self.strings = []
            # Real files never use the same bytes for many strings. The 40 is what Python adds to each.
            left = 3 * len(data) + 100_000
            for i in range(self._nstr):
                self.strings.append(self._read_string(i))
                left -= len(self.strings[-1]) + 40
                if left < 0:
                    raise DexError("damaged dex file: the strings overlap")
            self._names: dict[int, str] = {}
            self._uses = 0
            self.damaged = 0  # classes that could not be read
            self.lookups: set[str] = set()  # see _is_lookup; filled by find_uses
            self._types = struct.unpack_from(f"<{self._ntype}I", data, self._otype)
        except DexError:
            raise
        except (struct.error, IndexError, ValueError) as err:
            raise DexError(f"damaged dex file: {err}") from err

    def _read_string(self, index: int) -> str:
        data = self.data
        pos = struct.unpack_from("<I", data, self._ostr + 4 * index)[0]
        while data[pos] & 0x80:
            pos += 1
        pos += 1
        return data[pos:data.index(b"\0", pos)].decode("utf-8", "replace")

    def type_name(self, index: int) -> str:
        name = self._names.get(index)
        if name is None:
            name = self._names[index] = _pretty(self.strings[self._types[index]][:MAX_NAME])
        return name

    def class_names(self) -> list[str]:
        names = []
        for i in range(self._ncls):
            try:
                names.append(self.type_name(struct.unpack_from("<I", self.data, self._ocls + 32 * i)[0]))
            except (struct.error, IndexError):
                break  # damaged table; find_uses counts what is lost
        return names

    def _method(self, index: int) -> tuple[str, str]:
        cls, _, name = struct.unpack_from("<HHI", self.data, self._ometh + 8 * index)
        return self.type_name(cls), self.strings[name][:MAX_NAME]

    def _is_lookup(self, index: int) -> bool:
        """Does this method take exactly one text and give back one of the app's own
        objects? That is the shape of "find me the command called X"."""
        proto = struct.unpack_from("<H", self.data, self._ometh + 8 * index + 2)[0]
        _, returns, params = struct.unpack_from("<III", self.data, self._oproto + 12 * proto)
        result = self.strings[self._types[returns]]
        if not params or not result.startswith("L") or result.startswith(
                ("Ljava/", "Landroid/", "Lkotlin/", "Lorg/json/")):
            return False
        count = struct.unpack_from("<I", self.data, params)[0]
        return count == 1 and self.type_name(
            struct.unpack_from("<H", self.data, params + 4)[0]) == "java.lang.String"

    def _field(self, index: int) -> tuple[str, str]:
        cls, _, name = struct.unpack_from("<HHI", self.data, self._ofield + 8 * index)
        return self.type_name(cls), self.strings[name][:MAX_NAME]

    def find_uses(self, wanted: set[int]) -> dict[int, list[Use]]:
        """Where are these string numbers used? Damaged classes are skipped and counted."""
        uses: dict[int, list[Use]] = {}
        if not wanted:
            return uses
        for i in range(self._ncls):
            try:
                cls, _, _, _, _, _, class_data, statics = struct.unpack_from(
                    "<8I", self.data, self._ocls + 32 * i)
                if not class_data:
                    continue
                self._walk_class(self.type_name(cls), class_data, statics, wanted, uses)
            except (struct.error, IndexError, DexError):
                self.damaged += 1
        return uses

    def _spend(self, amount: int) -> None:
        self._budget -= amount
        if self._budget < 0:
            raise DexError("this file sends the reader in circles")

    def _remember(self, uses: dict[int, list[Use]], string: int, use: Use) -> None:
        self._uses += 1
        if self._uses > MAX_USES:
            raise DexError("far too many texts in the code")
        uses.setdefault(string, []).append(use)

    def _walk_class(self, cls: str, pos: int, statics: int, wanted: set[int],
                    uses: dict[int, list[Use]]) -> None:
        data = self.data
        counts = []
        for _ in range(4):
            value, pos = _uleb(data, pos)
            counts.append(value)
        static_fields = []
        for group in range(2):
            index = 0
            for _ in range(counts[group]):
                self._spend(2)
                delta, pos = _uleb(data, pos)
                _, pos = _uleb(data, pos)
                index += delta
                if group == 0:
                    static_fields.append(index)
        if statics:
            self._static_strings(cls, statics, static_fields, wanted, uses)
        for group in (2, 3):
            index = 0
            for _ in range(counts[group]):
                self._spend(3)
                delta, pos = _uleb(data, pos)
                _, pos = _uleb(data, pos)
                code, pos = _uleb(data, pos)
                index += delta
                if code:
                    self._walk_code(cls, index, code, wanted, uses)

    def _static_strings(self, cls: str, pos: int, fields: list[int], wanted: set[int],
                        uses: dict[int, list[Use]]) -> None:
        """static final String X = "..." lives outside any method."""
        data = self.data
        count, pos = _uleb(data, pos)
        for n in range(min(count, len(fields))):
            head = data[pos]
            kind, size = head & 0x1F, (head >> 5) + 1
            pos += 1
            if kind in (0x1C, 0x1D):  # nested array/annotation: rare, stop here
                return
            if kind in (0x1E, 0x1F):  # null / boolean carry no extra bytes
                continue
            if kind == 0x17:
                string = int.from_bytes(data[pos:pos + size], "little")
                if string in wanted:
                    name = self._field(fields[n])[1]
                    self._remember(uses, string, Use(cls, f"field {name}"))
            pos += size

    def _walk_code(self, cls: str, method: int, code: int, wanted: set[int],
                   uses: dict[int, list[Use]]) -> None:
        data = self.data
        length = struct.unpack_from("<I", data, code + 12)[0]
        start = code + 16
        end = start + 2 * length
        if end > len(data):
            raise DexError("code runs past the end of the file")
        self._spend(2 * length)
        if not self._maybe_mentions(start, end, wanted):
            return
        name = self._method(method)[1]
        held: dict[int, Use] = {}  # register -> the string use it currently holds
        pos = start
        while pos < end:
            op = data[pos]
            if op == 0x00 and data[pos + 1] in (1, 2, 3):  # switch / array tables
                size = struct.unpack_from("<H", data, pos + 2)[0]
                if data[pos + 1] == 1:
                    pos += 2 * (size * 2 + 4)
                elif data[pos + 1] == 2:
                    pos += 2 * (size * 4 + 2)
                else:
                    items = struct.unpack_from("<I", data, pos + 4)[0]
                    pos += 2 * ((size * items + 1) // 2 + 4)
                continue
            if op in (0x1A, 0x1B):
                string = struct.unpack_from("<H" if op == 0x1A else "<I", data, pos + 2)[0]
                held.pop(data[pos + 1], None)
                if string in wanted:
                    use = Use(cls, name)
                    self._remember(uses, string, use)
                    held[data[pos + 1]] = use
            elif held and (0x6E <= op <= 0x72 or 0x74 <= op <= 0x78):
                target = struct.unpack_from("<H", data, pos + 2)[0]
                if op <= 0x72:
                    b1, b4, b5 = data[pos + 1], data[pos + 4], data[pos + 5]
                    regs = [b4 & 15, b4 >> 4, b5 & 15, b5 >> 4, b1 & 15][:b1 >> 4]
                else:
                    first = struct.unpack_from("<H", data, pos + 4)[0]
                    regs = range(first, first + data[pos + 1])
                    self._spend(len(regs))
                for reg in regs:
                    if reg in held and len(held[reg].passed_to) < MAX_PASSED:
                        called = ".".join(self._method(target))
                        held[reg].passed_to.append(called)
                        if called not in self.lookups and self._is_lookup(target):
                            self.lookups.add(called)
            elif held and op in (0x5B, 0x69):  # stored into an object / static field
                reg = data[pos + 1] & 15 if op == 0x5B else data[pos + 1]
                if reg in held and len(held[reg].passed_to) < MAX_PASSED:
                    owner, field_name = self._field(
                        struct.unpack_from("<H", data, pos + 2)[0])
                    held[reg].passed_to.append(f"{owner}.{field_name} (field)")
            pos += 2 * _UNITS[op]

    def _maybe_mentions(self, start: int, end: int, wanted: set[int]) -> bool:
        """Cheap pre-check so that most methods never need a full walk."""
        data = self.data
        for op, width in ((b"\x1a", 2), (b"\x1b", 4)):
            pos = data.find(op, start, end)
            while pos != -1:
                if not (pos - start) & 1 and int.from_bytes(
                        data[pos + 2:pos + 2 + width], "little") in wanted:
                    return True
                pos = data.find(op, pos + 1, end)
        return False
