"""Play music on a network speaker whose maker switched off its service.

Made for Pure Jongo speakers. They use the public UPnP "media renderer" commands for
playing, and commands of their own for playing together. Where this knowledge is from:

  * devicecast (MIT), descriptions recorded from a real Jongo S3, T4 and T6;
  * Rygel, the open-source player inside a Jongo: how it answers and what it refuses;
  * FHEM's DLNARenderer module, for the order of the "playing together" commands.

The same rules as for other devices: only home addresses, and only commands that the
speaker itself lists.
"""

from __future__ import annotations

import re
import time
import xml.etree.ElementTree as ET
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING
from urllib.parse import urlsplit
from xml.sax.saxutils import escape

from .control import (
    MAX_SERVICES,
    PATIENCE,
    SSDP_PORT,
    DeviceError,
    Service,
    _all,
    _text,
    describe,
    not_this_computer,
    one_line,
    open_service,
    search,
    soap,
    still_there,
    together,
)

if TYPE_CHECKING:
    from .music import MusicFile

RENDERER = "urn:schemas-upnp-org:device:MediaRenderer:1"
PURE = "urn:schemas-pure-com:service:"
_WANTED = re.compile(r"urn:(?:schemas-upnp-org:service:(AVTransport|RenderingControl|ConnectionManager)"
                     r"|schemas-pure-com:service:(SessionManagement)):\d+")
START = 15.0  # longest wait for the music to begin
LOOK_AGAIN = 2.0  # seconds between looks while a song plays
NEAR_THE_END = 10.0  # a song that stops this close to its end has simply ended
ENOUGH = 3  # songs in a row that fail before we give up on a folder
SILENT = ("STOPPED", "NO_MEDIA_PRESENT")
_WORDS = {"PLAYING": "playing", "PAUSED_PLAYBACK": "paused", "STOPPED": "stopped",
          "NO_MEDIA_PRESENT": "stopped", "TRANSITIONING": "getting ready"}
_WHY = {701: "it cannot do that right now", 714: "it cannot play this kind of music",
        716: "it could not reach the music"}


@dataclass
class Speaker:
    name: str
    id: str
    address: str
    model: str
    is_pure: bool
    services: dict[str, Service] = field(repr=False)

    # --- sending commands ---

    def _inputs(self, service: str, action: str) -> list[str]:
        known = self.services.get(service)
        if known is None or action not in known.actions:
            raise DeviceError(f"{self.name} does not offer {action}")
        return [name for name, way in known.actions[action] if way != "out"]

    def _send(self, service: str, action: str, values: dict[str, str]) -> dict[str, str]:
        known = self.services[service]
        try:
            return soap(self.name, known.kind, known.control_url, action, values)
        except DeviceError as err:
            if err.code in _WHY:
                raise DeviceError(f"{self.name} said no to {action}: {_WHY[err.code]}", err.code) from err
            raise

    def _call(self, service: str, action: str, **values: str) -> dict[str, str]:
        """A public command. The speaker's own list must agree with the names we know."""
        values = {"InstanceID": "0", **values} if service != "ConnectionManager" else values
        names = self._inputs(service, action)
        if set(names) != set(values):
            raise DeviceError(f"{self.name} has an unusual {action}, so it was not used")
        return self._send(service, action, {name: values[name] for name in names})

    def _pure(self, action: str, *values: str) -> dict[str, str]:
        """One of Pure's own commands. Only their order is known, so the speaker gives the names."""
        names = self._inputs("SessionManagement", action)
        if len(names) != len(values):
            raise DeviceError(f"{self.name} has an unusual {action}, so it was not used")
        return self._send("SessionManagement", action, dict(zip(names, values, strict=True)))

    # --- one speaker ---

    def check_same(self) -> None:
        still_there(self.name, self.id, self.address)

    def state(self) -> tuple[str, str]:
        answer = self._call("AVTransport", "GetTransportInfo")
        return answer.get("CurrentTransportState", ""), answer.get("CurrentTransportStatus", "")

    def position(self) -> tuple[float | None, float | None, str]:
        """How far it is, how long the song is (both in seconds), and the address it plays, as far as it says."""
        try:
            answer = self._call("AVTransport", "GetPositionInfo")
        except DeviceError:
            return None, None, ""
        return (_seconds(answer.get("RelTime", "")), _seconds(answer.get("TrackDuration", "")) or None,
                answer.get("TrackURI", ""))

    def status(self) -> str:
        word = self.state()[0]
        text = _WORDS.get(word) or f"unknown (it said \"{one_line(word)[:40]}\")"
        try:
            return f"{text}, volume {self.volume()}"
        except DeviceError:
            return text

    def _loudest(self) -> int:
        """Most speakers count to 100, but each may say otherwise."""
        service = self.services.get("RenderingControl")
        for variable in _all(service.page, "stateVariable") if service else []:
            if _text(variable, "name") == "Volume":
                for limits in _all(variable, "allowedValueRange"):
                    if re.fullmatch(r"[1-9]\d{0,4}", _text(limits, "maximum"), re.ASCII):
                        return int(_text(limits, "maximum"))
        return 100

    def volume(self) -> int:
        said = self._call("RenderingControl", "GetVolume", Channel="Master").get("CurrentVolume", "")
        if not re.fullmatch(r"\d{1,5}", said, re.ASCII):
            raise DeviceError(f"{self.name} did not say how loud it is")
        return round(int(said) * 100 / self._loudest())

    def set_volume(self, percent: int) -> None:
        if not 0 <= percent <= 100:
            raise DeviceError("the volume goes from 0 to 100")
        self._call("RenderingControl", "SetVolume", Channel="Master",
                   DesiredVolume=str(round(percent * self._loudest() / 100)))

    def pause(self) -> None:
        self._call("AVTransport", "Pause")

    def resume(self) -> None:
        if self.state()[0] != "PAUSED_PLAYBACK":  # the speaker refuses "play" while it is playing
            raise DeviceError(f"{self.name} is not paused")
        self._start()

    def stop(self) -> None:
        self._call("AVTransport", "Stop")
        self.leave_group()

    def _start(self) -> None:
        self._call("AVTransport", "Play", Speed="1")

    def accepts(self) -> set[str]:
        """The kinds of music the speaker says it can play. Empty if it does not say."""
        try:
            sink = self._call("ConnectionManager", "GetProtocolInfo").get("Sink", "")
        except DeviceError:
            return set()
        kinds = {part.split(":")[2].strip().lower() for part in sink.split(",") if part.count(":") >= 3}
        return set() if "*" in kinds else {k.split(";")[0] for k in kinds}

    # --- several speakers ---

    def group(self) -> str:
        """The number of the group this speaker is in, or nothing."""
        return self._pure("GetSession").get("SessionID", "")

    def leave_group(self) -> None:
        if "SessionManagement" in self.services and (session := self.group()):
            self._pure("DestroySession", session)

    def after_the_music(self) -> None:
        """Our music has stopped: leave the group, unless somebody already plays something else."""
        self.check_same()  # a long time may have passed
        if self.state()[0] in SILENT:
            self.leave_group()

    def _lead(self, others: list[Speaker]) -> None:
        session = self._pure("CreateSession", "LastSwitch").get("SessionID", "")
        if not session:
            raise DeviceError(f"{self.name} could not start a group")
        for other in others:
            self._pure("AddUnitToSession", session, other.id.removeprefix("uuid:"))

    def _start_group(self) -> None:
        # Known only from another project's working code, by order and purpose.
        def value(name: str) -> str:
            low = name.lower()
            for part, text in (("instanceid", "0"), ("speed", "1"), ("units", "REL_TIME"),
                               ("clock", "PUREDEVICECLOCK1")):
                if part in low:
                    return text
            return ""

        values = {name: value(name) for name in self._inputs("AVTransport", "SyncPlay")}
        if sorted(v for v in values.values() if v) != ["0", "1", "PUREDEVICECLOCK1", "REL_TIME"]:
            raise DeviceError(f"{self.name} has an unusual SyncPlay, so it was not used")
        self._send("AVTransport", "SyncPlay", values)


def play(speakers: list[Speaker], url: str, title: str, kind: str = "*") -> None:
    """Play one address on exactly these speakers. The first one leads."""
    leader, *others = speakers
    for speaker in speakers if others else ():  # can they all do it? Ask before anything is changed
        for service, action in (("SessionManagement", "CreateSession"), ("AVTransport", "SyncPlay")):
            speaker._inputs(service, action)
    for speaker in speakers:
        if speaker.state()[0] not in SILENT:
            speaker.stop()
        else:
            speaker.leave_group()
    about = ('<DIDL-Lite xmlns="urn:schemas-upnp-org:metadata-1-0/DIDL-Lite/" '
             'xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:upnp="urn:schemas-upnp-org:metadata-1-0/upnp/">'
             f'<item id="1" parentID="0" restricted="1"><dc:title>{escape(one_line(title))}</dc:title>'
             "<upnp:class>object.item.audioItem.musicTrack</upnp:class>"
             f'<res protocolInfo="http-get:*:{kind}:*">{escape(url)}</res></item></DIDL-Lite>')
    leader._call("AVTransport", "SetAVTransportURI", CurrentURI=url, CurrentURIMetaData=about)
    try:
        if others:
            leader._lead(others)
        if leader.state()[0] in ("PAUSED_PLAYBACK", *SILENT):
            leader._start_group() if others else leader._start()
        _wait_for_music(leader)
    except DeviceError:
        try:
            leader.stop()  # leave nothing half done
        except DeviceError:
            pass
        raise


def _wait_for_music(speaker: Speaker) -> None:
    end = time.monotonic() + START
    while time.monotonic() < end:
        state, trouble = speaker.state()
        if "NOT_SUPPORTED" in trouble:
            raise DeviceError(f"{speaker.name} cannot play this kind of music")
        if "ERROR" in trouble:
            raise DeviceError(f"{speaker.name} could not play it (it said {one_line(trouble)[:60]})")
        if state == "PLAYING":
            return
        time.sleep(0.3)
    raise DeviceError(f"{speaker.name} accepted the music but did not start playing")


def _seconds(text: str) -> float | None:
    """0:03:25 or 00:03:25.000 in seconds. Speakers that do not know say something else."""
    match = re.match(r"(\d{1,4}):(\d\d):(\d\d)(?!\d)", text.strip(), re.ASCII)
    return int(match[1]) * 3600 + int(match[2]) * 60 + int(match[3]) if match else None


def wait_for_the_end(speaker: Speaker, music: MusicFile, wanted: Callable[[], bool] = lambda: True) -> bool:
    """Wait until the music has stopped, or until nobody wants to know any more.

    True if the song simply ended. False if there is a sign that somebody stopped it or chose other
    music, with the speaker's own buttons or another app: then the next song must not start by itself.
    """
    silent, paused, left = 0, False, None
    played, before = 0.0, time.monotonic()  # our own count, for speakers that always say 0:00:00
    while wanted():
        try:
            state = speaker.state()[0]
            if state in SILENT:
                early = left is not None and left > time.monotonic() + NEAR_THE_END
                return not (paused or early or music.reached < 0.9)
            at, length, address = speaker.position()
            if address and music.page not in address:
                return False
            now = time.monotonic()
            played, before = played + (0 if paused else now - before), now
            paused = state == "PAUSED_PLAYBACK"
            left = None if at is None or length is None else now + length - max(at, played)
            silent = 0
        except DeviceError:
            silent += 1  # Wi-Fi hiccups are normal
            if silent == 5:
                raise
        time.sleep(LOOK_AGAIN)
    return False


def open_speaker(address: str) -> Speaker:
    root = describe(address)
    device: ET.Element = _all(root, "device")[0]
    services: dict[str, Service] = {}
    listed = _all(root, "service")[:MAX_SERVICES]
    end = time.monotonic() + PATIENCE
    for element in listed:
        match = _WANTED.fullmatch(_text(element, "serviceType"))
        if not match or (match[1] or match[2]) in services:
            continue
        if time.monotonic() > end:
            raise DeviceError(f"the device at {address} took too long")
        try:
            service = open_service(address, element)
        except DeviceError:
            continue  # the others may still be useful
        if service:
            services[match[1] or match[2]] = service
    if "AVTransport" not in services:
        raise DeviceError(f"the device at {address} is not a speaker we can use")
    return Speaker(one_line(_text(device, "friendlyName")) or "Unnamed speaker", _text(device, "UDN") or address,
                   address, one_line(_text(device, "modelName")),
                   any(_text(s, "serviceType").startswith(PURE) for s in listed), services)


def find_speakers(address: str | None = None, interface: str | None = None, seconds: float = 5.0,
                  any_maker: bool = False, port: int = SSDP_PORT) -> list[Speaker]:
    """Jongo speakers on the home network; with any_maker, other UPnP players and TVs too."""
    if address:
        try:
            not_this_computer(urlsplit(address).hostname or "", interface)
        except ValueError as err:
            raise DeviceError(f"{address} is not a proper address ({err})") from err
        return [open_speaker(address)]

    def attempt(location: str) -> Speaker | None:
        try:
            return open_speaker(location)
        except DeviceError:
            return None

    speakers: dict[tuple, Speaker] = {}
    for speaker in together(attempt, search([PURE + "SpeakerManagement:1", RENDERER], interface, seconds, port)):
        if speaker and (speaker.is_pure or any_maker):
            speakers.setdefault((speaker.id, urlsplit(speaker.address).hostname), speaker)
    return sorted(speakers.values(), key=lambda s: (s.name, s.address))
