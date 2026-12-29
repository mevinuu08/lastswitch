"""Scan an app file: read it, collect clues, decide, and describe the result."""

from __future__ import annotations

import hashlib
import re
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass

from . import __version__
from .appfile import AppFileError, read_members
from .detect import MAX_PLACES, Clues, scan_binary, scan_dex, scan_text
from .dex import Dex, DexError
from .manifest import Manifest, parse_manifest
from .verdict import Verdict, decide

_TEXT = (".js", ".html", ".htm", ".json", ".xml", ".txt", ".jsbundle", ".bundle", ".lua", ".properties")
_HERMES = bytes.fromhex("c61fbc03c103191f")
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


def scan(path: str, workers: int | None = None) -> Report:
    skipped: list[str] = []
    blind: list[str] = []
    clues = Clues()
    app = Manifest()
    dex_jobs: list[tuple[str, bytes]] = []
    size = 0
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
            dex_jobs.append((name, data))
            size += len(data)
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
            if re.search(r"assembl(?:y|ies).*\.(?:blob|dll|so)$", lower):
                note = "the app's main code is .NET; it was not searched"
                if note not in blind:
                    blind.append(note)
            scan_binary(name, data, clues)
    if not dex_jobs and not app.package:
        raise AppFileError("this file has no Android app inside")
    if not dex_jobs:
        blind.append("no readable program code was found in this file")

    # Big apps have many code files: read them at the same time.
    if len(dex_jobs) > 1 and size > 12_000_000 and workers != 1:
        with ProcessPoolExecutor(max_workers=min(len(dex_jobs), workers or 4)) as pool:
            results = list(pool.map(_dex_job, dex_jobs))
    else:
        results = [_dex_job(job) for job in dex_jobs]
    for found_clues, problem in results:
        clues.merge(found_clues)
        if problem:
            blind.append(problem)

    if clues.of("framework", library=True) and not any("libapp.so" in b for b in blind + skipped):
        blind.append("a part made with Flutter is not in this file; it may be in another part of the download")

    with open(path, "rb") as handle:
        digest = hashlib.file_digest(handle, "sha256").hexdigest()
    return Report(path.replace("\\", "/").rsplit("/", 1)[-1], digest, app,
                  decide(clues, app, blind + skipped), clues, blind, skipped)
