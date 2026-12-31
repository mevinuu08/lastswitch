"""A pretend Wemo plug and a pretend Jongo speaker, to try everything without hardware.

The plug is built from what independent projects recorded from real plugs, not from anything
our scanner found, so that testing the scanner against it means something:

  * pywemo (MIT), recorded replies in tests/vcr: the shape of setup.xml and
    eventservice.xml, addresses, reply headers, and "Error" when the plug is told to
    go to the state it is already in.
  * dibby-wemo-manager (MIT): newer plugs may answer 8 (on, but idle) as well as 1.

Only the on/off service is imitated. A real plug has many more.

The speaker is built from:

  * devicecast (MIT), descriptions recorded from a real Jongo S3, T4 and T6: the
    services, their addresses, and the error for music it cannot play;
  * Rygel, the open-source player inside a Jongo: the commands with their values, when
    "play" is refused, and that it checks the kind of music before accepting an address.

How a Jongo names the values of its own "playing together" commands was not recorded
anywhere we could find, so those names are made up here.
"""

from __future__ import annotations

import http.client
import re
import socket
import struct
import sys
import threading
import time
import xml.etree.ElementTree as ET
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit
from xml.sax.saxutils import escape

from .control import DeviceError, _home_address

BASIC = "urn:Belkin:service:basicevent:1"
GROUP, SSDP_PORT = "239.255.255.250", 1900

_SETUP = """<?xml version="1.0"?>
<root xmlns="urn:Belkin:device-1-0">
  <specVersion><major>1</major><minor>0</minor></specVersion>
  <device>
    <deviceType>urn:Belkin:device:controllee:1</deviceType>
    <friendlyName>{name}</friendlyName>
    <manufacturer>Belkin International Inc.</manufacturer>
    <manufacturerURL>http://www.belkin.com</manufacturerURL>
    <modelDescription>Belkin Plugin Socket 1.0</modelDescription>
    <modelName>Socket</modelName>
    <modelNumber>1.0</modelNumber>
    <modelURL>http://www.belkin.com/plugin/</modelURL>
    <serialNumber>{serial}</serialNumber>
    <UDN>uuid:Socket-1_0-{serial}</UDN>
    <UPC>123456789</UPC>
    <macAddress>001122334455</macAddress>
    <firmwareVersion>SIMULATED_BY_LASTSWITCH</firmwareVersion>
    <binaryState>{state}</binaryState>
    <serviceList>
      <service>
        <serviceType>urn:Belkin:service:basicevent:1</serviceType>
        <serviceId>urn:Belkin:serviceId:basicevent1</serviceId>
        <controlURL>/upnp/control/basicevent1</controlURL>
        <eventSubURL>/upnp/event/basicevent1</eventSubURL>
        <SCPDURL>/eventservice.xml</SCPDURL>
      </service>
    </serviceList>
    <presentationURL>/pluginpres.html</presentationURL>
  </device>
</root>
"""


def _action(name: str, *arguments: tuple[str, str]) -> str:
    items = "".join(
        f"<argument><retval/><name>{arg}</name><relatedStateVariable>{arg}</relatedStateVariable>"
        f"<direction>{way}</direction></argument>" for arg, way in arguments)
    return f"<action><name>{name}</name><argumentList>{items}</argumentList></action>"


_EVENTS = (
    '\ufeff<?xml version="1.0"?>\n<scpd xmlns="urn:Belkin:service-1-0">'
    "<specVersion><major>1</major><minor>0</minor></specVersion><actionList>"
    + _action("SetBinaryState", ("BinaryState", "in"))
    + _action("GetBinaryState", ("BinaryState", "out"))
    + _action("GetFriendlyName", ("FriendlyName", "out"))
    + '</actionList><serviceStateTable><stateVariable sendEvents="yes"><name>BinaryState</name>'
      "<dataType>Boolean</dataType><defaultValue>0</defaultValue></stateVariable>"
      '<stateVariable sendEvents="yes"><name>FriendlyName</name><dataType>string</dataType>'
      "<defaultValue>0</defaultValue></stateVariable></serviceStateTable></scpd>")

_REPLY = (
    '<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
    's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/"><s:Body>\n'
    '<u:{action}Response xmlns:u="{service}">\r\n{body}</u:{action}Response>\r\n</s:Body> </s:Envelope>')

_FAULT = (
    '<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/"><s:Body><s:Fault>'
    "<faultcode>s:Client</faultcode><faultstring>UPnPError</faultstring><detail>"
    '<UPnPError xmlns="urn:schemas-upnp-org:control-1-0"><errorCode>{code}</errorCode>'
    "<errorDescription>{text}</errorDescription></UPnPError></detail></s:Fault></s:Body></s:Envelope>")


class _Simulated:
    """What every pretend device needs: it can be found, read and given commands."""

    server = "UPnP/1.0"
    targets: tuple[str, ...] = ()   # what it answers to in a search
    controls: dict[str, str] = {}   # address -> service
    udn = location = ""

    def __init__(self, host: str, port: int, name: str, ssdp_port: int):
        self.host, self.name, self.ssdp_port = host, name, ssdp_port
        self.log: list[tuple] = []  # what was asked of the device, for tests
        self._stop = threading.Event()
        device = self

        class Handler(_Handler):
            owner = device

        self._http = ThreadingHTTPServer((host, port), Handler)
        self.port = self._http.server_address[1]
        self._threads: list[threading.Thread] = []

    def page(self, path: str) -> str | None:
        raise NotImplementedError

    def soap(self, service: str, action: str, values: dict[str, str]) -> str | int | None:
        """The answer, or an error number, or None for an unknown command."""
        raise NotImplementedError

    def __enter__(self):
        self._ssdp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._ssdp.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if sys.platform == "darwin":  # a Mac also wants this, or any other program using the port blocks us
            self._ssdp.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        self._ssdp.bind(("", self.ssdp_port))
        self._ssdp.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP,
                              struct.pack("4s4s", socket.inet_aton(GROUP), socket.inet_aton(self.host)))
        self._ssdp.settimeout(0.2)
        for target in (lambda: self._http.serve_forever(0.05), self._answer_searches):
            thread = threading.Thread(target=target, daemon=True)
            thread.start()
            self._threads.append(thread)
        return self

    def __exit__(self, *_: object) -> None:
        self._stop.set()
        self._http.shutdown()
        self._http.server_close()
        for thread in self._threads:
            thread.join(timeout=2)
        self._ssdp.close()

    def _answer_searches(self) -> None:
        while not self._stop.is_set():
            try:
                message, sender = self._ssdp.recvfrom(2048)
            except (TimeoutError, OSError):
                continue
            text = message.decode("ascii", "replace")
            wanted = re.search(r"(?im)^ST:\s*(\S+)", text)
            if not text.startswith("M-SEARCH * HTTP/1.1") or '"ssdp:discover"' not in text or not wanted:
                continue
            # A real plug is only reachable from its own network; ours only from this computer.
            if self.host.startswith("127.") and not sender[0].startswith("127."):
                continue
            target = wanted.group(1)
            if target == "ssdp:all":
                target = "upnp:rootdevice"
            if target not in (*self.targets, self.udn):
                continue
            usn = self.udn if target == self.udn else f"{self.udn}::{target}"
            reply = "\r\n".join([
                "HTTP/1.1 200 OK", "CACHE-CONTROL: max-age=86400", "EXT:",
                f"LOCATION: {self.location}", 'OPT: "http://schemas.upnp.org/upnp/1/0/"; ns=01',
                f"SERVER: {self.server}", "X-User-Agent: redsonic",
                f"ST: {target}", f"USN: {usn}", "", ""])
            self._ssdp.sendto(reply.encode("ascii"), sender)


class SimulatedPlug(_Simulated):
    """Use as `with SimulatedPlug() as plug:`; it stays on this computer by default."""

    server = "Unspecified, UPnP/1.0, Unspecified"
    targets = ("upnp:rootdevice", BASIC, "urn:Belkin:device:**", "urn:Belkin:device:controllee:1")
    controls = {"/upnp/control/basicevent1": BASIC}

    def __init__(self, host: str = "127.0.0.1", port: int = 0, name: str = "Simulated Wemo plug",
                 serial: str = "SIM000000001", on_value: str = "1", ssdp_port: int = SSDP_PORT):
        super().__init__(host, port, name, ssdp_port)
        self.serial, self.on_value = serial, on_value
        self.on = False

    @property
    def location(self) -> str:
        return f"http://{self.host}:{self.port}/setup.xml"

    @property
    def udn(self) -> str:
        return f"uuid:Socket-1_0-{self.serial}"

    @property
    def state(self) -> str:
        return self.on_value if self.on else "0"

    def page(self, path: str) -> str | None:
        if path == "/setup.xml":
            return _SETUP.format(name=escape(self.name), serial=self.serial, state=self.state)
        return _EVENTS if path == "/eventservice.xml" else None

    def soap(self, service: str, action: str, values: dict[str, str]) -> str | int | None:
        self.log.append((action, values.get("BinaryState", "")))
        if action == "GetBinaryState":
            return f"<BinaryState>{self.state}</BinaryState>\r\n"
        if action == "GetFriendlyName":
            return f"<FriendlyName>{escape(self.name)}</FriendlyName>\r\n"
        if action == "SetBinaryState":
            wanted = values.get("BinaryState", "")
            if wanted not in ("0", "1") or (wanted == "1") == self.on:
                return "<BinaryState>Error</BinaryState>\r\n"
            self.on = wanted == "1"
            return (f"<BinaryState>{wanted}</BinaryState>\r\n<CountdownEndTime>0</CountdownEndTime>\r\n"
                    "<deviceCurrentTime>1611389017</deviceCurrentTime>\r\n")
        return None


AV, RENDERING, CONNECTION = (f"urn:schemas-upnp-org:service:{n}" for n in (
    "AVTransport:1", "RenderingControl:3", "ConnectionManager:1"))
SPEAKERS, SESSION = (f"urn:schemas-pure-com:service:{n}:1" for n in ("SpeakerManagement", "SessionManagement"))
_KNOWN_MUSIC = ("audio/mpeg", "audio/mp4", "audio/x-ms-wma", "audio/x-flac", "audio/x-wav", "audio/ogg")

_ID = ("InstanceID", "in")
_JONGO = {  # service: (its page, its control address, its commands)
    CONNECTION: ("ConnectionManager", "RygelSinkConnectionManager", {
        "GetProtocolInfo": [("Source", "out"), ("Sink", "out")]}),
    AV: ("AVTransport2", "RygelAVTransport", {
        "SetAVTransportURI": [_ID, ("CurrentURI", "in"), ("CurrentURIMetaData", "in")],
        "GetTransportInfo": [_ID, ("CurrentTransportState", "out"), ("CurrentTransportStatus", "out"),
                             ("CurrentSpeed", "out")],
        "GetPositionInfo": [_ID, ("Track", "out"), ("TrackDuration", "out"), ("TrackMetaData", "out"),
                            ("TrackURI", "out"), ("RelTime", "out"), ("AbsTime", "out"), ("RelCount", "out"),
                            ("AbsCount", "out")],  # not recorded; as in Rygel
        "Stop": [_ID], "Pause": [_ID], "Play": [_ID, ("Speed", "in")],
        "SyncPlay": [_ID, ("Speed", "in"), ("ReferencePositionUnits", "in"), ("ReferencePosition", "in"),
                     ("ReferencePresentationTime", "in"), ("ReferenceClockId", "in")]}),
    RENDERING: ("RenderingControl2", "RygelRenderingControl", {
        "GetVolume": [_ID, ("Channel", "in"), ("CurrentVolume", "out")],
        "SetVolume": [_ID, ("Channel", "in"), ("DesiredVolume", "in")]}),
    SPEAKERS: ("SpeakerManagement", "RygelSpeakerManagement", {}),
    SESSION: ("SessionManagement", "RygelSessionManagement", {
        "GetSession": [("SessionID", "out")],
        "CreateSession": [("SessionName", "in"), ("SessionID", "out")],
        "DestroySession": [("SessionID", "in")],
        "AddUnitToSession": [("SessionID", "in"), ("UnitUUID", "in")],
        "RemoveUnitFromSession": [("SessionID", "in"), ("UnitUUID", "in")]}),
}


class SimulatedSpeaker(_Simulated):
    """A pretend Jongo. It fetches the music like a real one, but makes no sound."""

    server = "Linux/2.6 UPnP/1.0 GUPnP/0.18"
    targets = ("upnp:rootdevice", "urn:schemas-upnp-org:device:MediaRenderer:1", *_JONGO)
    controls = {f"/Control/org.mpris.MediaPlayer2.mansion/{where}": service
                for service, (_, where, _) in _JONGO.items()}

    def __init__(self, host: str = "127.0.0.1", port: int = 0, name: str = "Simulated Jongo",
                 number: int = 1, ssdp_port: int = SSDP_PORT, seconds: float = 20.0):
        super().__init__(host, port, name, ssdp_port)
        self.udn = f"uuid:00000000-0000-4000-8000-{number:012d}"
        self.seconds = seconds       # how long every song lasts
        self.state, self.trouble = "NO_MEDIA_PRESENT", "OK"
        self.volume, self.loudest = 30, 100
        self.uri = self.about = ""
        self.heard = 0               # how much of the music arrived
        self.session = ""
        self.units: list[str] = []   # the other speakers in the group
        self.commands = {service: dict(parts[2]) for service, parts in _JONGO.items()}
        self._song = 0
        self._played = 0.0           # seconds of this song

    @property
    def location(self) -> str:
        return f"http://{self.host}:{self.port}/{self.udn[5:]}.xml"

    def page(self, path: str) -> str | None:
        if path == urlsplit(self.location).path:
            services = "".join(
                f"<service><serviceType>{service}</serviceType>"
                f"<serviceId>{service.replace('schemas-', '').replace('service', 'serviceId').rpartition(':')[0]}"
                f"</serviceId><SCPDURL>/xml/{page}.xml</SCPDURL>"
                f"<eventSubURL>/Event/org.mpris.MediaPlayer2.mansion/{where}</eventSubURL>"
                f"<controlURL>/Control/org.mpris.MediaPlayer2.mansion/{where}</controlURL></service>"
                for service, (page, where, _) in _JONGO.items())
            return ('<?xml version="1.0" encoding="UTF-8"?>\n<root xmlns="urn:schemas-upnp-org:device-1-0">'
                    "<specVersion><major>1</major><minor>0</minor></specVersion><device>"
                    "<deviceType>urn:schemas-upnp-org:device:MediaRenderer:1</deviceType>"
                    f"<friendlyName>{escape(self.name)}</friendlyName><manufacturer>Pure</manufacturer>"
                    "<manufacturerURL>http://www.pure.com</manufacturerURL><modelDescription>Jongo S3"
                    "</modelDescription><modelName>Jongo S3</modelName><modelNumber/>"
                    f"<UDN>{self.udn}</UDN><serviceList>{services}</serviceList><X_PureDevice>"
                    "<firmwareVersion>SIMULATED_BY_LASTSWITCH</firmwareVersion></X_PureDevice></device></root>")
        for service, (page, _, _) in _JONGO.items():
            if path == f"/xml/{page}.xml":
                actions = "".join(_action(name, *values) for name, values in self.commands[service].items())
                variables = "".join(
                    f'<stateVariable sendEvents="no"><name>{name}</name><dataType>string</dataType>'
                    "</stateVariable>"
                    for name in sorted({name for values in self.commands[service].values() for name, _ in values}))
                limits = ("<allowedValueRange><minimum>0</minimum>"
                          f"<maximum>{self.loudest}</maximum><step>1</step></allowedValueRange>")
                return ('<?xml version="1.0" encoding="UTF-8"?>\n<scpd xmlns="urn:schemas-upnp-org:service-1-0">'
                        f"<specVersion><major>1</major><minor>0</minor></specVersion><actionList>{actions}"
                        '</actionList><serviceStateTable><stateVariable sendEvents="no"><name>Volume</name>'
                        f"<dataType>ui2</dataType>{limits}</stateVariable>{variables}</serviceStateTable></scpd>")
        return None

    def soap(self, service: str, action: str, values: dict[str, str]) -> str | int | None:
        expected = self.commands[service].get(action)
        if expected is None:
            return None
        self.log.append((action, *values.values()))
        if list(values) != [name for name, way in expected if way == "in"]:
            return 402
        if values.get("InstanceID", "0") != "0":
            return 718
        answer = getattr(self, f"_{action}")(*values.values())
        if isinstance(answer, int):
            return answer
        names = [name for name, way in expected if way == "out"]
        return "".join(f"<{name}>{escape(text)}</{name}>" for name, text in zip(names, answer or (), strict=True))

    def _GetProtocolInfo(self) -> tuple:
        return "", ",".join(f"http-get:*:{kind}:*" for kind in _KNOWN_MUSIC)

    def _GetTransportInfo(self, _id: str) -> tuple:
        return self.state, self.trouble, "1"

    def _GetPositionInfo(self, _id: str) -> tuple:
        def clock(seconds: float) -> str:
            return f"{int(seconds) // 3600}:{int(seconds) // 60 % 60:02d}:{int(seconds) % 60:02d}"
        at = clock(self._played)
        return "1", clock(self.seconds), self.about, self.uri, at, at, "0", "0"

    def _GetVolume(self, _id: str, _channel: str) -> tuple:
        return (str(self.volume),)

    def _SetVolume(self, _id: str, _channel: str, wanted: str) -> int | None:
        if not wanted.isdigit() or int(wanted) > self.loudest:
            return 501
        self.volume = int(wanted)
        return None

    def _SetAVTransportURI(self, _id: str, uri: str, about: str) -> int | None:
        kind = self._fetch(uri, "HEAD")
        if kind is None:
            return 716
        if kind.split(";")[0].strip().lower() not in _KNOWN_MUSIC:
            return 714
        self.uri, self.about, self.trouble, self.heard = uri, about, "OK", 0
        if self.state == "NO_MEDIA_PRESENT":
            self.state = "STOPPED"
        return None

    def _Play(self, _id: str, speed: str) -> int | None:
        if speed != "1":
            return 717
        if self.state not in ("STOPPED", "PAUSED_PLAYBACK"):
            return 701
        if self.state == "STOPPED":
            self._song += 1
            threading.Thread(target=self._listen, args=(self._song,), daemon=True).start()
        self.state = "PLAYING"
        return None

    def _SyncPlay(self, _id: str, speed: str, *_: str) -> int | None:
        return self._Play(_id, speed) if self.session else 701

    def _Pause(self, _id: str) -> int | None:
        if self.state != "PLAYING":
            return 701
        self.state = "PAUSED_PLAYBACK"
        return None

    def _Stop(self, _id: str) -> None:
        if self.state != "NO_MEDIA_PRESENT":
            self.state = "STOPPED"
        self._song += 1

    def _GetSession(self) -> tuple:
        return (self.session,)

    def _CreateSession(self, _name: str) -> tuple:
        self.session = f"session-{len(self.log)}"
        return (self.session,)

    def _DestroySession(self, session: str) -> int | None:
        if session != self.session:
            return 402
        self.session, self.units = "", []
        return None

    def _AddUnitToSession(self, session: str, unit: str) -> int | None:
        if not session or session != self.session:
            return 402
        self.units.append(unit)
        return None

    def _RemoveUnitFromSession(self, session: str, unit: str) -> int | None:
        if session != self.session or unit not in self.units:
            return 402
        self.units.remove(unit)
        return None

    def _listen(self, song: int) -> None:
        self._fetch(self.uri, "GET")
        self._played = 0.0
        while self._played < self.seconds and song == self._song:
            time.sleep(0.05)
            self._played += 0.05 if self.state == "PLAYING" else 0
        if song == self._song:
            self.state = "STOPPED"

    def _fetch(self, uri: str, method: str) -> str | None:
        """Get the music and say what kind it is. Never from the internet: that is only pretended."""
        try:
            parts = urlsplit(uri)
            if parts.scheme not in ("http", "https"):
                return None
            _home_address(parts.hostname or "")
            line = http.client.HTTPConnection(parts.hostname, parts.port or 80, timeout=5)
            line.request(method, parts.path)
            reply = line.getresponse()
            while piece := reply.read(65536):
                self.heard += len(piece)
            line.close()
            return reply.headers.get("Content-Type", "") if reply.status == 200 else None
        except DeviceError:
            return "audio/mpeg"
        except (OSError, http.client.HTTPException, ValueError):
            return None


class _Handler(BaseHTTPRequestHandler):
    owner: _Simulated

    def do_GET(self) -> None:
        page = self.owner.page(self.path)
        self._send(404 if page is None else 200, page or "")

    def do_POST(self) -> None:
        body = self.rfile.read(min(int(self.headers.get("Content-Length", 0)), 65536))
        header = self.headers.get("SOAPACTION", "").strip('"')
        service, _, action = header.partition("#")
        here = self.owner.controls.get(self.path)
        if here is None:
            return self._send(404, "")
        try:
            call = ET.fromstring(body)[0][0]
        except (ET.ParseError, IndexError):
            return self._send(500, _FAULT.format(code=401, text="Invalid Action"))
        values = {child.tag.split("}")[-1]: child.text or "" for child in call}
        # The header and the body must agree, as on a real device.
        answer = (self.owner.soap(service, action, values)
                  if service == here and call.tag == f"{{{here}}}{action}" else None)
        if answer is None:
            return self._send(500, _FAULT.format(code=401, text="Invalid Action"))
        if isinstance(answer, int):
            return self._send(500, _FAULT.format(code=answer, text="Error"))
        self._send(200, _REPLY.format(action=action, service=here, body=answer))

    def _send(self, status: int, text: str) -> None:
        data = text.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", 'text/xml; charset="utf-8"')
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(data)
        self.close_connection = True

    def log_message(self, *_: object) -> None:
        pass
