"""A pretend Wemo plug, so everything can be tried without hardware.

Built from what independent projects recorded from real plugs, not from anything
our scanner found, so that testing the scanner against it means something:

  * pywemo (MIT), recorded replies in tests/vcr: the shape of setup.xml and
    eventservice.xml, addresses, reply headers, and "Error" when the plug is told to
    go to the state it is already in.
  * dibby-wemo-manager (MIT): newer plugs may answer 8 (on, but idle) as well as 1.

Only the on/off service is imitated. A real plug has many more.
"""

from __future__ import annotations

import re
import socket
import struct
import sys
import threading
import xml.etree.ElementTree as ET
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from xml.sax.saxutils import escape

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
    '<UPnPError xmlns="urn:schemas-upnp-org:control-1-0"><errorCode>401</errorCode>'
    "<errorDescription>Invalid Action</errorDescription></UPnPError></detail></s:Fault></s:Body></s:Envelope>")


class SimulatedPlug:
    """Use as `with SimulatedPlug() as plug:`; it stays on this computer by default."""

    def __init__(self, host: str = "127.0.0.1", port: int = 0, name: str = "Simulated Wemo plug",
                 serial: str = "SIM000000001", on_value: str = "1", ssdp_port: int = SSDP_PORT):
        self.host, self.name, self.serial = host, name, serial
        self.on_value, self.ssdp_port = on_value, ssdp_port
        self.on = False
        self.log: list[tuple[str, str]] = []  # what was asked of the plug, for tests
        self._stop = threading.Event()
        plug = self

        class Handler(_Handler):
            owner = plug

        self._http = ThreadingHTTPServer((host, port), Handler)
        self.port = self._http.server_address[1]
        self._threads: list[threading.Thread] = []

    @property
    def location(self) -> str:
        return f"http://{self.host}:{self.port}/setup.xml"

    @property
    def udn(self) -> str:
        return f"uuid:Socket-1_0-{self.serial}"

    @property
    def state(self) -> str:
        return self.on_value if self.on else "0"

    def __enter__(self) -> SimulatedPlug:
        self._ssdp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._ssdp.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if sys.platform == "darwin":  # a Mac also wants this, or any other program using the port blocks us
            self._ssdp.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        self._ssdp.bind(("", self.ssdp_port))
        self._ssdp.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP,
                              struct.pack("4s4s", socket.inet_aton(GROUP), socket.inet_aton(self.host)))
        self._ssdp.settimeout(0.2)
        for target in (self._http.serve_forever, self._answer_searches):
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
            if target not in ("upnp:rootdevice", self.udn, BASIC, "urn:Belkin:device:**",
                              "urn:Belkin:device:controllee:1"):
                continue
            usn = self.udn if target == self.udn else f"{self.udn}::{target}"
            reply = "\r\n".join([
                "HTTP/1.1 200 OK", "CACHE-CONTROL: max-age=86400", "EXT:",
                f"LOCATION: {self.location}", 'OPT: "http://schemas.upnp.org/upnp/1/0/"; ns=01',
                "SERVER: Unspecified, UPnP/1.0, Unspecified", "X-User-Agent: redsonic",
                f"ST: {target}", f"USN: {usn}", "", ""])
            self._ssdp.sendto(reply.encode("ascii"), sender)

    def soap(self, action: str, values: dict[str, str]) -> str | None:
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


class _Handler(BaseHTTPRequestHandler):
    owner: SimulatedPlug

    def do_GET(self) -> None:
        plug = self.owner
        if self.path == "/setup.xml":
            self._send(200, _SETUP.format(name=escape(plug.name), serial=plug.serial, state=plug.state))
        elif self.path == "/eventservice.xml":
            self._send(200, _EVENTS)
        else:
            self._send(404, "")

    def do_POST(self) -> None:
        body = self.rfile.read(min(int(self.headers.get("Content-Length", 0)), 65536))
        header = self.headers.get("SOAPACTION", "").strip('"')
        service, _, action = header.partition("#")
        if self.path != "/upnp/control/basicevent1":
            return self._send(404, "")
        try:
            call = ET.fromstring(body)[0][0]
        except (ET.ParseError, IndexError):
            return self._send(500, _FAULT)
        values = {child.tag.split("}")[-1]: child.text or "" for child in call}
        # The header and the body must agree, as on a real plug.
        answer = (self.owner.soap(action, values)
                  if service == BASIC and call.tag == f"{{{BASIC}}}{action}" else None)
        if answer is None:
            return self._send(500, _FAULT)
        self._send(200, _REPLY.format(action=action, service=BASIC, body=answer))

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
