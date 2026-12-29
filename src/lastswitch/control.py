"""Find devices on the home network, read them, and switch them on and off.

Safety rules, always on:
  * only addresses inside the home are ever contacted, never the internet;
  * a UPnP device must itself say it has the commands before any is sent (a plain
    web device cannot say, so it gets exactly what the hand-written profile says);
  * nothing is sent to change a device except by set_power().
"""

from __future__ import annotations

import http.client
import ipaddress
import re
import socket
import threading
import time
import xml.etree.ElementTree as ET
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit
from xml.sax.saxutils import escape

from .profile import ProfileError, check

GROUP, SSDP_PORT = "239.255.255.250", 1900
TIMEOUT = 5.0         # longest silence
LONGEST = 8.0         # longest whole answer, however slowly it drips in
PATIENCE = 12.0       # longest wait for all devices together
MAX_SERVICES = 30     # real devices have about ten
MAX_REPLY = 1_000_000
MAX_FOUND = 60          # addresses taken from one search
MAX_FOUND_PER_SENDER = 8


class DeviceError(RuntimeError):
    """The device could not be used. The text says why, in plain words."""

    def __init__(self, text: str, code: int = 0):
        super().__init__(text)
        self.code = code  # the device's own UPnP error number, if it gave one


def one_line(text: str) -> str:
    """Text from a device or an app, made safe to print: no line breaks, no terminal codes."""
    return "".join(c if c.isprintable() else "?" for c in text)[:300]


def _home_address(host: str) -> str:
    try:
        address = ipaddress.IPv4Address(host)
    except ValueError as err:
        raise DeviceError(f"{host} is not a home network address (use numbers, like 192.168.1.50)") from err
    if not (address.is_private or address.is_link_local) or address.is_multicast or address.is_unspecified:
        raise DeviceError(f"{host} is not inside your home network, so it was not contacted")
    return str(address)


def request(method: str, url: str, body: str | None = None,
            headers: dict[str, str] | None = None) -> tuple[int, bytes]:
    """One plain request to a home address. Redirects are never followed."""
    try:
        parts = urlsplit(url)
        port = parts.port or 80
    except ValueError as err:
        raise DeviceError(f"{url} is not a proper address ({err})") from err
    if parts.scheme != "http" or not parts.hostname:
        raise DeviceError(f"{url} is not an address this tool can use (it must start with http://)")
    host = _home_address(parts.hostname)
    path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    connection = http.client.HTTPConnection(host, port, timeout=TIMEOUT)
    too_slow = threading.Event()
    line: list[socket.socket] = []  # http.client forgets its socket early, so keep our own

    def give_up() -> None:
        too_slow.set()
        try:
            line[0].shutdown(socket.SHUT_RDWR)
        except (IndexError, OSError):
            pass  # already closed

    timer = threading.Timer(LONGEST, give_up)
    timer.daemon = True
    timer.start()
    try:
        connection.connect()
        line.append(connection.sock)
        connection.request(method, path, body=body.encode("utf-8") if body is not None else None,
                           headers={"Connection": "close", **(headers or {})})
        reply = connection.getresponse()
        data = reply.read(MAX_REPLY + 1)
    except (OSError, http.client.HTTPException, ValueError) as err:
        why = "it took too long" if too_slow.is_set() else str(err)[:100] or type(err).__name__
        raise DeviceError(f"no proper answer from {parts.netloc} ({why})") from err
    finally:
        timer.cancel()
        connection.close()
    if too_slow.is_set():
        raise DeviceError(f"no proper answer from {parts.netloc} (it took too long)")
    if len(data) > MAX_REPLY:
        raise DeviceError(f"{parts.netloc} sent far too much data")
    return reply.status, data


def together(work: Callable, items: list, patience: float | None = None) -> list:
    """Do the same for several devices at once. Whoever is not ready in time gives None,
    and is left behind: one bad device must not hold up the others, or the end of the program."""
    results = [None] * len(items)

    def run(n: int) -> None:
        results[n] = work(items[n])

    threads = [threading.Thread(target=run, args=(n,), daemon=True) for n in range(len(items))]
    end = time.monotonic() + (PATIENCE if patience is None else patience)
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(max(0.0, end - time.monotonic()))
    return list(results)


def _xml(data: bytes, what: str) -> ET.Element:
    # A zero byte means UTF-16 or UTF-32, which could hide the words we look for.
    if b"<!DOCTYPE" in data or b"<!ENTITY" in data or b"\0" in data:
        raise DeviceError(f"{what} contains something unsafe, so it was ignored")
    try:
        return ET.fromstring(data.removeprefix(b"\xef\xbb\xbf"))
    except (ET.ParseError, ValueError, LookupError) as err:
        raise DeviceError(f"{what} could not be read") from err


def _text(node: ET.Element, name: str) -> str:
    """Text of a direct child. Makers disagree about namespaces, so they are ignored."""
    for child in node:
        if child.tag.split("}")[-1] == name:
            return (child.text or "").strip()
    return ""


def _all(node: ET.Element, name: str) -> list[ET.Element]:
    return [n for n in node.iter() if n.tag.split("}")[-1] == name]


# --- finding devices ------------------------------------------------------------------

def default_interface() -> str:
    """This computer's own address on the home network (no data is sent)."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        try:
            probe.connect(("192.0.2.1", 9))  # reserved example address
            return probe.getsockname()[0]
        except OSError:
            return "127.0.0.1"


def search(targets: list[str], interface: str | None = None, seconds: float = 3.0,
           port: int = SSDP_PORT) -> list[str]:
    """Ask "who is a ...?" on the network; return the description addresses given back."""
    interface = interface or default_interface()
    found: list[str] = []
    senders: list[str] = []
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(interface))
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
        sock.bind((interface, 0))
        messages = ["\r\n".join(["M-SEARCH * HTTP/1.1", f"HOST: {GROUP}:{port}", 'MAN: "ssdp:discover"',
                                 "MX: 1", f"ST: {target}", "", ""]).encode("ascii") for target in targets]
        end = time.monotonic() + seconds
        resend = [0.0, seconds / 3]  # Wi-Fi loses messages, so ask twice
        started = time.monotonic()
        while (now := time.monotonic()) < end:
            if resend and now - started >= resend[0]:
                resend.pop(0)
                for message in messages:
                    try:
                        sock.sendto(message, (GROUP, port))
                    except OSError as err:
                        raise DeviceError(f"could not search the network ({err})") from err
            sock.settimeout(min(0.2, max(0.01, end - now)))
            try:
                data, sender = sock.recvfrom(4096)
            except TimeoutError:
                continue
            except OSError:
                continue
            match = re.search(r"(?im)^LOCATION:[ \t]*([!-~]+)[ \t\r]*$", data.decode("ascii", "replace"))
            if not match or not data.startswith(b"HTTP/1."):
                continue
            try:
                host = urlsplit(match.group(1)).hostname
            except ValueError:
                continue
            # A reply may only point at the device that sent it.
            if host != sender[0] or match.group(1) in found:
                continue
            if senders.count(host) < MAX_FOUND_PER_SENDER and len(found) < MAX_FOUND:
                senders.append(host)
                found.append(match.group(1))
    return found


# --- talking to UPnP devices ------------------------------------------------------------

@dataclass
class Service:
    """One group of commands, as the device itself describes it."""
    kind: str
    control_url: str
    actions: dict[str, list[tuple[str, str]]]  # command -> its values, in order, as (name, direction)
    page: ET.Element


def describe(address: str) -> ET.Element:
    """The device's own description of itself."""
    status, data = request("GET", address)
    if status != 200:
        raise DeviceError(f"{address} answered with error {status}")
    root = _xml(data, "the device's description")
    if not _all(root, "device"):
        raise DeviceError(f"{address} is not a device description")
    return root


def still_there(name: str, device_id: str, address: str) -> None:
    """Routers hand out addresses again: make sure this is still the device we found."""
    status, data = request("GET", address)
    root = _xml(data, "the device's description") if status == 200 else None
    device = next(iter(_all(root, "device")), None) if root is not None else None
    if device is None or (_text(device, "UDN") or address) != device_id:
        raise DeviceError(f"another device now answers at the address of {name}. Search again")


def open_service(address: str, element: ET.Element) -> Service | None:
    """Read what a service can do. None if it points somewhere else or makes no sense."""
    kind = _text(element, "serviceType")
    try:
        control = urljoin(address, _text(element, "controlURL"))
        details = urljoin(address, _text(element, "SCPDURL"))
        elsewhere = any(urlsplit(u).netloc != urlsplit(address).netloc for u in (control, details))
    except ValueError:
        return None
    if not re.fullmatch(r"[\w:.-]+", kind, re.ASCII) or elsewhere:
        return None
    status, data = request("GET", details)
    if status != 200:
        return None
    page = _xml(data, details)
    actions = {_text(a, "name"): [(_text(v, "name"), _text(v, "direction").lower()) for v in _all(a, "argument")]
               for a in _all(page, "action")}
    return Service(kind, control, actions, page)


def soap(who: str, service: str, control_url: str, action: str, values: dict[str, str]) -> dict[str, str]:
    """Send one command and return the values in the answer."""
    arguments = "".join(f"<{k}>{escape(v)}</{k}>" for k, v in values.items())
    body = ('<?xml version="1.0" encoding="utf-8"?>\n'
            '<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
            's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/"><s:Body>'
            f'<u:{action} xmlns:u="{escape(service)}">{arguments}</u:{action}>'
            "</s:Body></s:Envelope>")
    status, data = request("POST", control_url, body, {
        "Content-Type": 'text/xml; charset="utf-8"', "SOAPACTION": f'"{service}#{action}"'})
    if status in (401, 403):
        raise DeviceError(f"{who} refused the command. It is probably locked.")
    if status != 200:
        code = re.search(rb"<(?:\w+:)?errorCode>\s*(\d{3})\s*<", data)
        raise DeviceError(f"{who} did not accept {action} (error {status})", int(code[1]) if code else 0)
    answer = next((n for n in _xml(data, "the device's answer").iter()
                   if n.tag.split("}")[-1] == f"{action}Response"), None)
    if answer is None:
        raise DeviceError(f"{who} gave an answer we do not understand")
    return {child.tag.split("}")[-1]: (child.text or "").strip() for child in answer}


# --- devices --------------------------------------------------------------------------

@dataclass
class UpnpDevice:
    name: str
    id: str
    address: str      # the description address
    service: str
    control_url: str
    switch: dict

    def _call(self, action: str, values: dict[str, str]) -> dict[str, str]:
        return soap(self.name, self.service, self.control_url, action, values)

    def raw_state(self) -> str:
        answer = self._call(self.switch["get"], {})
        if self.switch["argument"] in answer:
            return answer[self.switch["argument"]]
        if len(answer) == 1:  # some devices name the reply differently
            return next(iter(answer.values()))
        raise DeviceError(f"{self.name} did not say whether it is on or off")

    def is_on(self) -> bool:
        value = self.raw_state().split("|")[0].strip().lower()
        # The profile has the last word; then the usual words. 8 is "on, but idle" on some Wemo plugs.
        for words, meaning in (((self.switch["on"].lower(),), True), ((self.switch["off"].lower(),), False),
                               (("1", "8", "on", "true"), True), (("0", "off", "false"), False)):
            if value in words:
                return meaning
        raise DeviceError(f"{self.name} did not say whether it is on or off (it said \"{one_line(value)[:40]}\")")

    def check_same(self) -> None:
        still_there(self.name, self.id, self.address)

    def _send_power(self, on: bool) -> None:
        self._call(self.switch["set"], {self.switch["argument"]: self.switch["on" if on else "off"]})


@dataclass
class HttpDevice:
    name: str
    id: str
    address: str
    switch: dict

    def _ask(self, part: dict) -> str:
        status, data = request(part.get("method", "GET"), self.address + part["path"], part.get("body"),
                               {"Content-Type": part["type"]} if part.get("type") else None)
        if status in (401, 403):
            raise DeviceError(f"{self.name} asks for a password or key. It is locked, so we stop here.")
        if not 200 <= status < 300:
            raise DeviceError(f"{self.name} did not accept the request (error {status})")
        return data.decode("utf-8", "replace")

    def raw_state(self) -> str:
        return self._ask(self.switch["read"])[:200]

    def is_on(self) -> bool:
        answer = self._ask(self.switch["read"])
        on, off = (self.switch["read"][key] in answer for key in ("on_if_contains", "off_if_contains"))
        if on == off:
            raise DeviceError(f"{self.name} did not say whether it is on or off")
        return on

    def check_same(self) -> None:
        """A plain web device has no id to check."""

    def _send_power(self, on: bool) -> None:
        self._ask(self.switch["on" if on else "off"])


Device = UpnpDevice | HttpDevice


def set_power(device: Device, on: bool) -> str:
    """Switch, then read back, because only the device's own word counts."""
    word = "on" if on else "off"
    device.check_same()
    if device.is_on() == on:
        return f"{device.name} was already {word}."
    device._send_power(on)
    for wait in (0, 0.3, 1.0):
        time.sleep(wait)
        if device.is_on() == on:
            return f"{device.name} is now {word}."
    raise DeviceError(f"{device.name} accepted the command but did not turn {word}")


def open_upnp(profile: dict, address: str) -> UpnpDevice:
    """Read the device's own description and check that it has our commands."""
    root = describe(address)
    device = _all(root, "device")[0]
    switch = profile["switch"]
    services = _all(root, "service")
    # Expected service first, then the others, as the original apps do.
    services.sort(key=lambda s: _text(s, "serviceType") != switch.get("service"))
    problem = ""
    end = time.monotonic() + PATIENCE
    for element in services[:MAX_SERVICES]:
        if time.monotonic() > end:
            raise DeviceError(f"the device at {address} took too long")
        try:
            service = open_service(address, element)
        except DeviceError as err:
            problem = f" ({err})"
            continue
        if service and switch["get"] in service.actions and switch["set"] in service.actions:
            if any(way == "in" for _, way in service.actions[switch["get"]]):
                problem = f" ({switch['get']} is not a plain question)"
                continue
            if switch["argument"] not in [name for name, way in service.actions[switch["set"]] if way != "out"]:
                problem = f" ({switch['set']} does not take {switch['argument']})"
                continue
            return UpnpDevice(one_line(_text(device, "friendlyName")) or "Unnamed device",
                              _text(device, "UDN") or address, address, service.kind, service.control_url, switch)
    raise DeviceError(f"the device at {address} does not offer {switch['get']} and {switch['set']}{problem}")


def hostname(url: str) -> str:
    """The host in an address, or nothing if it is not a proper address."""
    try:
        return urlsplit(url).hostname or ""
    except ValueError:
        return ""


def is_web_address(text: str) -> bool:
    return bool(re.fullmatch(r"(?i)https?://[!-~]{1,2000}", text) and hostname(text))


def not_this_computer(host: str, interface: str | None) -> None:
    """A profile from a stranger must not talk to other programs on this computer."""
    if host.startswith("127.") and not (interface or "").startswith("127."):
        raise DeviceError(f"{host} is this computer itself; add --this-computer if you mean that")


def find(profile: dict, address: str | None = None, interface: str | None = None,
         seconds: float = 3.0, port: int = SSDP_PORT) -> list[Device]:
    check(profile)
    if profile["route"] == "http":
        where = address or profile.get("address")
        if not where:
            raise ProfileError("this kind of device cannot be searched for: give its address, "
                               "for example --address http://192.168.1.50")
        where = where.rstrip("/")
        try:
            host = urlsplit(where).hostname
        except ValueError as err:
            raise DeviceError(f"{where} is not a proper address ({err})") from err
        not_this_computer(_home_address(host or where), interface)
        return [HttpDevice(one_line(profile.get("name") or where), where, where, profile["switch"])]
    if address:
        try:
            not_this_computer(urlsplit(address).hostname or "", interface)
        except ValueError as err:
            raise DeviceError(f"{address} is not a proper address ({err})") from err
        return [open_upnp(profile, address)]

    def attempt(location: str) -> UpnpDevice | None:
        try:
            return open_upnp(profile, location)
        except DeviceError:
            return None  # something else on the network answered

    opened = together(attempt, search(profile["search"], interface, seconds, port))
    devices: dict[tuple, Device] = {}
    for device in opened:
        if device:  # two devices that claim the same id are both shown
            devices.setdefault((device.id, urlsplit(device.address).hostname), device)
    return list(devices.values())
