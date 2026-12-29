"""A device profile: the short file that tells the controller how to talk to a device.

The scanner writes one when it finds a complete path. A person can also write or
correct one by hand; docs/profiles.md explains every line.
"""

from __future__ import annotations

import json
import re

from .scan import Report
from .verdict import LIKELY


class ProfileError(ValueError):
    """The profile is missing something or has a mistake. The text says what."""


def from_report(report: Report) -> dict | None:
    """Build a starting profile, or None when the scanner did not find enough."""
    verdict = report.verdict
    if verdict.answer != LIKELY:
        return None
    profile: dict = {
        "format": 1,
        "name": report.app.package or report.file,
        "made_from": {"app": report.app.package, "version": report.app.version_name,
                      "sha256": report.sha256},
        "tested_on_real_device": False,
        "route": verdict.route,
    }
    if verdict.route == "upnp":
        switch = verdict.switch
        if switch is None:
            profile["todo"] = ("No on/off command was recognised. Fill in 'switch' by hand; the "
                               "commands the app uses are in the scan report.")
            switch = {"service": None, "get": None, "set": None, "argument": None}
        service = switch["service"]
        # The service is only a best guess, so ask for the maker's other ones too, and then for
        # every UPnP device. The controller keeps only devices that really have the commands.
        names = ([service] if service else []) + [s for s in verdict.services if s != service]
        profile["search"] = names[:5] + ["upnp:rootdevice"]
        profile["switch"] = {k: switch[k] for k in ("service", "get", "set", "argument")}
        profile["switch"].update({"on": "1", "off": "0"})
        profile["notes"] = [
            "on = 1 and off = 0 is the usual UPnP convention. It was assumed, not found in the app.",
            "The name of the value (switch.argument) was taken from the command's name.",
            "The controller checks the service and commands with the device before using them.",
        ]
        if switch.get("service_reason"):
            profile["notes"].insert(0, f"The service was chosen because {switch['service_reason']}.")
    else:
        urls = [c for c in report.clues.of("local_url") if c.detail.get("path")]
        profile["address"] = None
        profile["switch"] = {"on": {"method": "GET", "path": None},
                             "off": {"method": "GET", "path": None},
                             "read": {"path": None, "on_if_contains": None, "off_if_contains": None}}
        profile["todo"] = "Fill in the empty lines. Addresses seen in the app: " + ", ".join(
            c.value for c in urls[:10])
    return profile


def load(path: str) -> dict:
    try:
        with open(path, encoding="utf-8-sig") as handle:
            profile = json.load(handle)
    except json.JSONDecodeError as err:
        raise ProfileError(f"{path} is not valid JSON (line {err.lineno}: {err.msg})") from err
    except (UnicodeDecodeError, RecursionError) as err:
        raise ProfileError(f"{path} is not a plain text file; save it as UTF-8") from err
    check(profile)
    return profile


def check(profile: object) -> None:
    if not isinstance(profile, dict) or profile.get("format") != 1:
        raise ProfileError("this is not a device profile (it needs \"format\": 1)")
    switch = profile.get("switch")
    if not isinstance(switch, dict):
        raise ProfileError("the profile has no 'switch' section")
    if profile.get("route") == "upnp":
        for key in ("get", "set", "argument", "on", "off"):
            value = switch.get(key)
            if not isinstance(value, str) or not value:
                raise ProfileError(f"the profile still needs switch.{key}")
        for key in ("get", "set", "argument"):
            if not re.fullmatch(r"[A-Za-z_][\w.-]*", switch[key]):
                raise ProfileError(f"switch.{key} should be a single word, not {switch[key]!r}")
        # A shared profile must not smuggle in a command that changes something as a "question".
        if not re.fullmatch(r"Get[A-Z]\w*", switch["get"]) or not re.fullmatch(r"Set[A-Z]\w*", switch["set"]):
            raise ProfileError("switch.get must start with Get, and switch.set with Set")
        search = profile.get("search")
        if not isinstance(search, list) or not search or not all(
                isinstance(s, str) and re.fullmatch(r"[!-~]+", s) for s in search):
            raise ProfileError("the profile needs a 'search' list of names to look for")
    elif profile.get("route") == "http":
        for key in ("on", "off", "read"):
            part = switch.get(key)
            path = part.get("path") if isinstance(part, dict) else None
            if not isinstance(path, str) or not re.fullmatch(r"/[!-~]*", path):
                raise ProfileError(f"the profile still needs switch.{key}.path, such as \"/light?turn=on\"")
            if key == "read" and part.get("method", "GET") != "GET":
                raise ProfileError("switch.read.method must be GET, because reading must not change anything")
            if part.get("method", "GET") not in ("GET", "POST", "PUT"):
                raise ProfileError(f"switch.{key}.method must be GET, POST or PUT")
            for extra in ("body", "type"):
                if not isinstance(part.get(extra, ""), str):
                    raise ProfileError(f"switch.{key}.{extra} must be text in quotes")
            if not re.fullmatch(r"[ -~]*", part.get("type", "")):
                raise ProfileError(f"switch.{key}.type should look like \"application/json\"")
        for key in ("on_if_contains", "off_if_contains"):
            if not isinstance(switch["read"].get(key), str) or not switch["read"][key]:
                raise ProfileError(f"the profile still needs switch.read.{key}, as text in quotes")
        for key in ("address", "name"):
            if not isinstance(profile.get(key) or "", str):
                raise ProfileError(f"'{key}' must be text in quotes")
    else:
        raise ProfileError("'route' must be \"upnp\" or \"http\"")
