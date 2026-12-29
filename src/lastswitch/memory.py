"""Remember for a day where the last search found devices, so commands need not search again.

Only a hint. Every device must answer at its old address with its own id before it is
used; if even one does not, the caller searches the network as usual. Only ids and home
addresses are kept, in a file that only this user can read.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import time
from collections.abc import Callable
from pathlib import Path

from .control import MAX_FOUND, DeviceError, together

DAY = 24 * 3600
QUICK = 2.5  # longest wait for all remembered devices together


def _file() -> Path:
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local"
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Caches"
    else:
        base = os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache"
    return Path(base) / "lastswitch" / "seen.json"


def _read() -> dict:
    """What is still fresh. A missing or damaged file is the same as an empty one."""
    try:
        with open(_file(), encoding="utf-8") as handle:
            known = json.loads(handle.read(1_000_000))
        return {key: entry for key, entry in known.items()
                if 0 <= time.time() - entry["time"] < DAY and entry["found"] and len(entry["found"]) <= MAX_FOUND
                and all(isinstance(text, str) for pair in entry["found"] for text in pair)
                and all(len(pair) == 2 for pair in entry["found"])}
    except (OSError, RuntimeError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
        return {}


def key(*what: object) -> str:
    """A name for one kind of search."""
    return hashlib.sha256(json.dumps(what, sort_keys=True).encode()).hexdigest()


def recall(name: str, open_one: Callable) -> list:
    """The devices of the last search, if every one of them is still where it was. Otherwise nothing."""
    entry = _read().get(name)
    if not entry:
        return []

    def attempt(pair: list[str]) -> object | None:
        try:
            device = open_one(pair[1])
        except DeviceError:
            return None
        return device if device.id == pair[0] else None

    devices = together(attempt, entry["found"], QUICK)
    return devices if all(devices) else []


def keep(name: str, devices: list) -> None:
    known = _read()
    known.pop(name, None)
    if devices:
        known[name] = {"time": time.time(), "found": [[d.id, d.address] for d in devices]}
    try:
        target = _file()
        target.parent.mkdir(parents=True, exist_ok=True)
        draft = target.with_name(f"seen-{os.getpid()}.tmp")
        with os.fdopen(os.open(draft, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as out:
            json.dump(known, out)
        os.replace(draft, target)
    except (OSError, RuntimeError):
        pass  # the next command simply searches again
