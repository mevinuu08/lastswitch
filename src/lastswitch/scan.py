"""Scan an app file: read it, collect clues, decide, and describe the result."""

from __future__ import annotations

import hashlib
import re
from concurrent.futures import Future, ProcessPoolExecutor
from dataclasses import dataclass

from . import __version__
from .appfile import AppFileError, read_members
from .detect import MAX_PLACES, Clues, scan_binary, scan_dex, scan_text
from .dex import Dex, DexError
from .manifest import Manifest, parse_manifest
from .verdict import Verdict, decide

_TEXT = (".js", ".html", ".htm", ".json", ".xml", ".txt", ".jsbundle", ".bundle", ".lua", ".properties")
_HERMES = bytes.fromhex("c61fbc03c103191f")
MAX_CODE = 300 * 1024 * 1024  # code files stay in memory until the end
_CODE = re.compile(r"(?:^|[/!])classes\d*\.dex$")


@dataclass
class Report:
    file: str
    sha256: str
    app: Manifest
    verdict: Verdict
    clues: Clues
    blind_spots: list[str]
    skipped: list[str]

    def to_dict(self) -> dict:
        v = self.verdict
        return {
            "tool": f"lastswitch {__version__}",
            "format": 1,
            "app": {"file": self.file, "sha256": self.sha256, "package": self.app.package,
                    "version": self.app.version_name, "build": self.app.version_code},
            "answer": v.answer,
            "headline": v.headline,
            "reasons": v.reasons,
            "hints": v.hints,
            "missing": v.missing,
            "cautions": v.cautions,
            "route": v.route,
            "switch": v.switch,
            "could_not_read": self.blind_spots + self.skipped,
            "evidence": [{"kind": c.kind, "value": c.value, "library": c.library, "detail": c.detail,
                          "places": c.places[:MAX_PLACES]} for c in self.clues.all()],
        }


def _dex_job(job: tuple[str, bytes]) -> tuple[Clues, str | None]:
    """The clues in one code file, and what could not be read, if anything."""
    path, data = job
    clues = Clues()
    try:
        dex = Dex(data)
        scan_dex(path, dex, clues)
    except DexError as err:
        return clues, f"{path} ({err})"
    return clues, f"{path}: {dex.damaged} damaged part(s) were skipped" if dex.damaged else None


class _CodeReader:
    """Reads the code files. In a big app they are read by other processes, while this
    one goes on with the rest of the app."""

    def __init__(self, workers: int | None):
        self._workers = workers or 4
        self._waiting: list[tuple[str, bytes]] = []
        self._size = 0
        self._pool: ProcessPoolExecutor | None = None
        self._started: list[Future] = []
        self.found = False
        self.problems: list[str] = []

    def add(self, name: str, data: bytes) -> None:
        self.found = True
        if data[:4] != b"dex\n":
            self.problems.append(f"{name} (not a dex file)")
            return
        if self._size + len(data) > MAX_CODE:
            self.problems.append(f"{name} (too much code)")
            return
        self._waiting.append((name, data))
        self._size += len(data)
        if self._workers > 1 and self._size > 12_000_000:
            self._pool = self._pool or ProcessPoolExecutor(self._workers)
            self._started += [self._pool.submit(_dex_job, job) for job in self._waiting]
            self._waiting.clear()

    def results(self) -> list[tuple[Clues, str | None]]:
        return [job.result() for job in self._started] + [_dex_job(job) for job in self._waiting]

    def close(self) -> None:
        if self._pool:
            self._pool.shutdown(cancel_futures=True)


def scan(path: str, workers: int | None = None) -> Report:
    code = _CodeReader(workers)
    try:
        return _scan(path, code)
    finally:
        code.close()


def _scan(path: str, code: _CodeReader) -> Report:
    skipped: list[str] = []
    blind: list[str] = []
    clues = Clues()
    app = Manifest()
    for member in read_members(path, skipped):
        name, data = member.path, member.data
        lower = name.lower()
        if name.split("!")[-1] == "AndroidManifest.xml":
            found = parse_manifest(data)
            if found.package and not app.package:
                app = found
            else:
                app.permissions += [p for p in found.permissions if p not in app.permissions]
        elif _CODE.search(name) or data[:4] == b"dex\n":  # some apps hide code under another name
            code.add(name, data)
        elif data[:8] == _HERMES:
            blind.append(f"{name}: compiled React Native code; only plain text inside it was searched")
            scan_binary(name, data, clues)
        elif lower.endswith(_TEXT):
            scan_text(name, data, clues)
        else:
            if lower.endswith("/libapp.so"):
                note = "the app's main code is Flutter (libapp.so); only plain text inside it was searched"
                if note not in blind:
                    blind.append(note)
            if lower.endswith((".blob", ".dll", ".so")) and ("assembly" in lower or "assemblies" in lower):
                note = "the app's main code is .NET; it was not searched"
                if note not in blind:
                    blind.append(note)
            scan_binary(name, data, clues)
    if not code.found and not app.package:
        raise AppFileError("this file has no Android app inside")
    if not code.found:
        blind.append("no readable program code was found in this file")

    for found_clues, problem in code.results():
        clues.merge(found_clues)
        if problem:
            blind.append(problem)
    blind += code.problems

    if clues.of("framework", library=True) and not any("libapp.so" in b for b in blind + skipped):
        blind.append("a part made with Flutter is not in this file; it may be in another part of the download")

    with open(path, "rb") as handle:
        digest = hashlib.file_digest(handle, "sha256").hexdigest()
    return Report(path.replace("\\", "/").rsplit("/", 1)[-1], digest, app,
                  decide(clues, app, blind + skipped), clues, blind, skipped)
