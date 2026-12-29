"""Turn clues into one of four plain answers.

The rules are deliberately cautious. "Likely" needs a complete path: a way to
find the device, a way to address it, and a command to send. Anything less is
"not enough evidence", never a guess.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .detect import Clue, Clues
from .manifest import Manifest

LIKELY = "likely_controllable_at_home"
CLOUD = "needs_the_cloud"
LOCKED = "locked"
UNKNOWN = "not_enough_evidence"

HEADLINES = {
    LIKELY: "LIKELY YES - this device can probably be controlled at home, without the maker's servers.",
    CLOUD: "PROBABLY NOT - everything we found goes through the maker's servers.",
    LOCKED: "LOCKED - the app seems to need a secret key to talk to the device. This tool stops there.",
    UNKNOWN: "NOT ENOUGH EVIDENCE - we could not tell from this app.",
}
_WITH_HINTS = "NOT ENOUGH EVIDENCE - there are hints of a direct link, but not a complete path."

_SWITCHY = ("BinaryState", "Target", "Power", "PowerState", "OnOff", "SwitchState", "Switch",
            "RelayState", "Relay", "State", "Status")
_CONTROL_WORDS = {"power", "state", "status", "switch", "relay", "on", "off", "onoff", "toggle", "control",
                  "command", "cmd", "set"}
# Commands every TV or speaker has. They do not show that the maker's own device is meant.
_MEDIA = re.compile(r"(?:Get|Set)(?:Volume|VolumeDB|Mute|Loudness|AVTransport|AVTransportURI|PlayMode|MediaInfo|"
                    r"PositionInfo|TransportInfo|TransportSettings|DeviceCapabilities|ProtocolInfo|"
                    r"NextAVTransportURI|CurrentTransportActions|CurrentConnectionI\w+|SearchCapabilities|"
                    r"SortCapabilities|SystemUpdateID|VolumeDBRange)$")


@dataclass
class Verdict:
    answer: str
    reasons: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    cautions: list[str] = field(default_factory=list)
    route: str | None = None                 # "upnp" or "http" when likely
    services: list[str] = field(default_factory=list)
    switch: dict | None = None               # best guess at the on/off command
    hints: list[str] = field(default_factory=list)  # signs of a direct link, if not conclusive

    @property
    def headline(self) -> str:
        if self.answer == UNKNOWN and self.hints:
            return _WITH_HINTS
        return HEADLINES[self.answer]


def _is_control(path: str) -> bool:
    """Whole words only: /relay?turn=on and /setPower count, /assets/logo does not."""
    return any(w.lower() in _CONTROL_WORDS for w in re.findall(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])", path))


def _own(clues: list[Clue]) -> list[Clue]:
    return [c for c in clues if not c.detail.get("standard")]


def pick_switch(clues: Clues) -> dict | None:
    """The command pair most likely to mean on/off, and the service it belongs to."""
    commands = {c.value: c for c in clues.of("command")}
    best = None
    for name, setter in commands.items():
        getter = commands.get("Get" + name[3:])
        if not name.startswith("Set") or getter is None:
            continue
        if not (setter.detail.get("confirmed") or getter.detail.get("confirmed")):
            continue
        noun = name[3:]
        rank = _SWITCHY.index(noun) if noun in _SWITCHY else len(_SWITCHY)
        if rank == len(_SWITCHY):
            continue
        if best is None or rank < best[0]:
            best = (rank, noun, getter, setter)
    if best is None:
        return None
    _, noun, getter, setter = best
    near = _nearest_service(clues, getter, setter)
    return {"set": setter.value, "get": getter.value, "argument": noun,
            "service": near[0] if near else None, "service_reason": near[1] if near else None}


def _nearest_service(clues: Clues, *commands: Clue) -> tuple[str, str] | None:
    """Which service do these commands most likely belong to? Only answer with a reason.

    Many apps never say: they ask the device for its list of services and look through
    it. That is why the controller always checks this answer with the device itself.
    """
    services = _own(clues.of("upnp_service"))
    if len(services) == 1:
        return services[0].value, "it is the only service of this maker in the app"

    def spots(clue: Clue) -> set[str]:
        return clue.classes | {p["file"] for p in clue.places if "class" not in p}

    command_spots = set().union(*(spots(c) for c in commands))
    for reason, score in (
            ("it is used in the same part of the app as the command",
             lambda s: len(spots(s) & command_spots)),
            ("it is the service the app uses in the most places", lambda s: len(spots(s)))):
        ranked = sorted(services, key=score, reverse=True)
        if score(ranked[0]) > score(ranked[1]):
            return ranked[0].value, reason
    return None


def decide(clues: Clues, app: Manifest, blind_spots: list[str]) -> Verdict:
    permissions = app.permissions
    services = _own(clues.of("upnp_service"))
    commands = [c for c in clues.of("command") if c.detail.get("confirmed")]
    own_commands = [c for c in commands if not _MEDIA.match(c.value)]
    discovery = _own(clues.of("mdns")) + _own(clues.of("ssdp_target"))
    # Scrambled apps often bundle their UPnP library under a random name, so a network
    # search found in *any* code counts once the maker's own service names are present.
    search = clues.of("ssdp", library=True)
    endpoints = [c for c in clues.of("local_url") if not c.detail.get("fixed_address")]
    control = [c for c in endpoints if _is_control(c.detail.get("path") or "")]
    udp = clues.of("udp_broadcast")
    cautions = _cautions(clues, commands + control + endpoints)
    tied = _tied_encryption(clues, commands + control + endpoints + discovery + services)

    if services and own_commands and search:
        reasons = [
            f"The app looks for the device on your own Wi-Fi ({search[0].value}).",
            f"It knows {len(services)} home-network service(s) of this maker, such as {services[0].value}.",
            f"It calls {len(own_commands)} device command(s) by name, such as "
            + ", ".join(c.value for c in own_commands[:3]) + ".",
        ]
        if tied:
            return Verdict(LOCKED, reasons + [_tied_text(tied)], cautions=cautions)
        return Verdict(LIKELY, reasons, cautions=cautions, route="upnp",
                       services=sorted(c.value for c in services), switch=pick_switch(clues))

    if discovery and control:
        reasons = [
            f"The app looks for the device on your own Wi-Fi ({discovery[0].value}).",
            f"It sends commands straight to the device's address ({control[0].value}).",
        ]
        if tied:
            return Verdict(LOCKED, reasons + [_tied_text(tied)], cautions=cautions)
        return Verdict(LIKELY, reasons, cautions=cautions, route="http")

    hints = []
    if services:
        hints.append(f"home-network service names ({services[0].value})")
    if discovery:
        hints.append(f"it searches your Wi-Fi for {discovery[0].value}")
    if endpoints:
        hints.append(f"it opens a direct address like {endpoints[0].value}")
    if udp:
        hints.append(f"it sends messages to everything on your Wi-Fi ({udp[0].value})")
    maker = ".".join(app.package.split(".")[:2]) + "."
    bluetooth = [c for c in _own(clues.of("bluetooth_id"))
                 if any(cls.startswith(maker) for cls in c.classes)]
    if bluetooth and any("BLUETOOTH" in p for p in permissions):
        hints.append(f"it has {len(bluetooth)} Bluetooth ID(s) of its own")

    if hints and tied:
        return Verdict(LOCKED, ["Signs of a direct link: " + "; ".join(hints) + ".", _tied_text(tied)],
                       cautions=cautions)

    # Message topics alone prove nothing: chat apps use them too.
    cloud = clues.of("iot_cloud") + [c for c in clues.of("mqtt_topic") if c.value.startswith("$aws/things")]
    # Too weak to be a hint, but enough to forbid "probably not".
    traces = (commands + search + clues.of("upnp_library", library=True)
              + [c for c in clues.of("local_url")
                 if c.detail.get("fixed_address") and not c.detail.get("loopback")])
    adds_devices = any("CHANGE_WIFI_STATE" in p or "BLUETOOTH" in p for p in permissions)
    if cloud and adds_devices and not hints and not traces and not blind_spots:
        return Verdict(CLOUD, [
            f"Device messages go through an online service ({cloud[0].value}).",
            "We found no sign of a direct link to the device on your home network.",
        ], cautions=cautions)

    missing = []
    if hints:
        missing.append("There are hints of a direct link: " + "; ".join(hints) + ".")
        if not (discovery or (services and search)):
            missing.append("We did not see how the app finds the device at home.")
        if not (commands or control):
            missing.append("We did not see a command it sends directly to the device.")
    elif cloud and adds_devices:
        why = (f"it also has traces of home-network control ({traces[0].value})" if traces
               else "parts of the app could not be read")
        missing.append(f"The app uses an online device service ({cloud[0].value}), but {why}, "
                       "so a direct link cannot be ruled out.")
    else:
        cautions = []  # nothing here concerns a device, so warnings would only confuse
        missing.append("We found no sign that this app talks directly to a device in your home. Either it "
                       "goes through the maker's servers in a way we cannot see, or it is not a device app.")
    return Verdict(UNKNOWN, missing=missing, cautions=cautions, hints=hints)


def _tied_encryption(clues: Clues, local: list[Clue]) -> list[Clue]:
    """Encryption, or a per-device key, used in the very same class that talks to the device."""
    where = set().union(*(c.classes for c in local)) if local else set()
    return [c for c in clues.of("encryption") + clues.of("key_word") if c.classes & where]


def _tied_text(tied: list[Clue]) -> str:
    return (f"The same code that talks to the device also uses encryption or a key ({tied[0].value}), "
            "so the device probably expects a secret.")


def _cautions(clues: Clues, local: list[Clue]) -> list[str]:
    out = []
    tied = _tied_encryption(clues, local)
    other = [c for c in clues.of("encryption") if c not in tied]
    if other:
        cls = sorted(other[0].classes)
        out.append(f"The app uses encryption ({other[0].value}) somewhere else"
                   + (f", in {cls[0]}" if cls else "")
                   + ". It may be for Wi-Fi setup or the online account; we could not tell.")
    if any(c.value == "_hap._tcp" for c in clues.of("mdns")):
        out.append("The app also mentions Apple HomeKit. If your device has a HomeKit code, "
                   "that may be another way to keep using it.")
    security = [c.value for c in clues.of("command")
                if c.detail.get("confirmed") and re.search(r"Security|Lock|Password|Pin$", c.value)]
    if security:
        out.append("Some commands sound like security settings (" + ", ".join(security[:3])
                   + "). A newer device may refuse commands from other apps.")
    return out
