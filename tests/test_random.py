"""Random, strange input at every entrance. Each may be refused, but only in the polite way.

Every run uses the same inputs. For a longer search: LASTSWITCH_ROUNDS=50 pytest tests/test_random.py
"""

import json
import os
import random
import socket
import sys
import threading
import xml.etree.ElementTree as ET
from urllib.request import urlopen

import pytest
from conftest import WEMO
from fakeapp import ACME_LAMP, make_app

from lastswitch import control, profile, simulator, speaker
from lastswitch.appfile import AppFileError
from lastswitch.detect import Clues, scan_binary, scan_text
from lastswitch.scan import scan
from lastswitch.web import LocalPage

ROUNDS = int(os.environ.get("LASTSWITCH_ROUNDS", "1"))
HTTP = {"format": 1, "route": "http", "address": "http://192.168.1.5", "name": "Lamp", "switch": {
    "on": {"path": "/on", "method": "POST", "body": "x", "type": "text/plain"}, "off": {"path": "/off"},
    "read": {"path": "/", "on_if_contains": "yes", "off_if_contains": "no"}}}
ODD = [None, True, 0, -1, 1.5, "", " ", "a", "é", "\0", "\r\n", "1", [], {}, [None], {"a": 1}, "x" * 5000,
       "\ud800", "http://[", "http://192.168.1.5:99999",
       "//", "/\r\nX: y", "../", "%s", "{0}", "<a>", "&amp;", "]]>"]


def damage(rnd: random.Random, data: bytes) -> bytes:
    out = bytearray(data)
    for _ in range(rnd.choice([1, 2, 5, 30])):
        at = rnd.randrange(len(out) or 1)
        change = rnd.randrange(5)
        if change == 0:
            out[at:at + 1] = bytes([rnd.randrange(256)])
        elif change == 1:
            del out[at:at + rnd.randrange(1, 60)]
        elif change == 2:
            out[at:at] = out[at:at + rnd.randrange(1, 60)]
        elif change == 3:
            out[at:at + 4] = rnd.choice([b"\xff\xff\xff\xff", b"\0\0\0\0", b"\xff\xff\xff\x7f", b"\1\0\0\0"])
        else:
            out[at:at] = rnd.choice([x for x in ODD if isinstance(x, str) and x != "\ud800"]).encode()
    return bytes(out)


def alter(rnd: random.Random, value):
    """Change one random spot in a JSON-like value."""
    if isinstance(value, dict) and value and rnd.random() < 0.85:
        key = rnd.choice(list(value))
        if rnd.random() < 0.15:
            return {k: v for k, v in value.items() if k != key}
        return {**value, key: alter(rnd, value[key])}
    return rnd.choice(ODD)


@pytest.mark.parametrize("seed", range(4))
def test_damaged_app_files(tmp_path, seed):
    rnd = random.Random(seed)
    good = make_app(tmp_path / "x.apk", ACME_LAMP, files={
        "a.js": b"x.publish('a/b')", "b.so": b"\0urn:a:service:b:1\0"})
    with open(good, "rb") as handle:
        data = handle.read()
    for _ in range(60 * ROUNDS):
        with open(good, "wb") as handle:
            handle.write(damage(rnd, data))
        try:
            json.dumps(scan(good).to_dict())
        except AppFileError:
            pass


def test_random_text():
    rnd = random.Random(1)
    bits = ["urn:", "service:", "_a._tcp", "239.255.255.250", "://", "http", "%s:80", "ST: ", "'Get", "'Set",
            "On'", "/", ".", "subscribe(", "publish('", "udp(", ".255'", ",",
            "80", "\"", "{", "}", "local_key", "\n",
            " ", "é", "\0", "10.0.0.1"]
    for _ in range(3000 * ROUNDS):
        text = "".join(rnd.choices(bits, k=rnd.randrange(1, 40)))
        clues = Clues()
        scan_text("a.js", text.encode(), clues)
        scan_binary("a.so", text.encode(), clues)
        json.dumps([[c.kind, c.value, c.detail, c.places] for c in clues.all()])


def test_random_profiles(monkeypatch):
    """Whatever passes the check must also be safe to use."""
    rnd = random.Random(2)
    replies = [b"yes", b"no", b"", b"\xff"]
    sent = []

    class Connection:
        def __init__(self, host, port, timeout):
            assert host == "192.168.1.5"
            self.sock = None

        def connect(self):
            pass

        def request(self, method, path, body=None, headers=None):
            assert method in ("GET", "POST", "PUT") and "\r" not in path and "\n" not in path
            assert not any(c in v for v in headers.values() for c in "\r\n")
            sent.append(method)

        def getresponse(self):
            return type("Reply", (), {"status": rnd.choice([200, 200, 401, 500]),
                                      "read": lambda *_: rnd.choice(replies)})

        def close(self):
            pass

    monkeypatch.setattr(control.http.client, "HTTPConnection", Connection)
    monkeypatch.setattr(control.time, "sleep", lambda _: None)
    for _ in range(3000 * ROUNDS):
        made = rnd.choice([HTTP, WEMO])
        for _ in range(rnd.choice([1, 1, 2, 3])):
            made = alter(rnd, made) if isinstance(made, dict) else made
        try:
            profile.check(made)
            for device in control.find(made, None if made["route"] == "http" else "http://192.168.1.5/setup.xml"):
                control.set_power(device, rnd.random() < 0.5)
        except (profile.ProfileError, control.DeviceError):
            pass
    assert len(sent) > 100


def test_random_device_replies(monkeypatch):
    rnd = random.Random(3)
    base = "http://192.168.1.5:49153"
    setup = simulator._SETUP.format(name="Plug", serial="1", state="0").encode()
    answer = simulator._REPLY.format(action="GetBinaryState", service=simulator.BASIC,
                                     body="<BinaryState>1</BinaryState>").encode()
    opened = 0

    def request(method, url, body=None, headers=None):
        assert url.startswith(base)  # never sent anywhere else, whatever the device says
        page = setup if url.endswith("/setup.xml") else simulator._EVENTS.encode() if method == "GET" else answer
        return rnd.choice([200] * 9 + [500]), damage(rnd, page) if rnd.random() < 0.5 else page

    monkeypatch.setattr(control, "request", request)
    for _ in range(1500 * ROUNDS):
        try:
            device = control.open_upnp(WEMO, base + "/setup.xml")
            opened += 1
            device.check_same()
            assert device.is_on() in (True, False)
        except control.DeviceError:
            pass
    assert opened > 100


def test_random_speaker_replies(monkeypatch):
    rnd = random.Random(8)
    jongo = simulator.SimulatedSpeaker()  # only asked for its answers, never started
    jongo._http.server_close()
    jongo._listen = lambda song: None
    monkeypatch.setattr(speaker, "START", 0.05)
    played = 0

    def request(method, url, body=None, headers=None):
        assert url.startswith(f"http://127.0.0.1:{jongo.port}/")
        path = url.split(str(jongo.port), 1)[1]
        if method == "GET":
            page, status = jongo.page(path) or "", 200
        else:
            service, action = headers["SOAPACTION"].strip('"').split("#")
            values = {v.tag: v.text or "" for v in ET.fromstring(body)[0][0]}
            said = jongo.soap(service, action, values)
            page = (simulator._FAULT.format(code=said or 401, text="Error") if not isinstance(said, str)
                    else simulator._REPLY.format(action=action, service=service, body=said))
            status = 200 if isinstance(said, str) else 500
        data = page.encode()
        return status, damage(rnd, data) if rnd.random() < 0.15 else data

    monkeypatch.setattr(control, "request", request)
    for _ in range(300 * ROUNDS):
        try:
            one = speaker.open_speaker(jongo.location)
            assert one.name.isprintable()
            one.accepts()
            assert one.status().isprintable()
            one.set_volume(rnd.randrange(101))
            speaker.play([one, one] if rnd.random() < 0.5 else [one], "http://radio.example/", "x")
            played += 1
            one.stop()
        except control.DeviceError:
            pass
    assert played > 20 * ROUNDS


def test_random_search_replies(monkeypatch):
    rnd = random.Random(4)
    good = b"HTTP/1.1 200 OK\r\nLOCATION: http://192.168.1.5:80/a\r\nST: x\r\n\r\n"

    class Socket:
        def __init__(self, *_):
            self.left = 500 * ROUNDS

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def setsockopt(self, *_):
            pass

        bind = sendto = settimeout = setsockopt

        def recvfrom(self, _):
            if not self.left:
                raise TimeoutError
            self.left -= 1
            return damage(rnd, good), ("192.168.1.5", 1900)

    monkeypatch.setattr(control.socket, "socket", Socket)
    for where in control.search(["x"], "127.0.0.1", 0.5):
        assert where.startswith(("http://192.168.1.5", "http://", "h")) and "\n" not in where


def test_random_requests_to_the_page():
    """No nonsense may switch the plug or stop the page."""
    rnd = random.Random(5)
    with simulator.SimulatedPlug(ssdp_port=0) as plug:
        page = LocalPage(lambda: [control.open_upnp(WEMO, plug.location)], port=0)
        crashes = []
        page.server.handle_error = lambda *_: crashes.append(sys.exception())
        threading.Thread(target=page.server.serve_forever, daemon=True).start()
        body = f"token=wrong&address={plug.location}&power=on"
        good = (f"POST /switch HTTP/1.1\r\nHost: 127.0.0.1:{page.port}\r\nContent-Length: {len(body)}\r\n"
                f"Content-Type: application/x-www-form-urlencoded\r\n\r\n{body}").encode()
        for _ in range(150 * ROUNDS):
            with socket.create_connection(("127.0.0.1", page.port), timeout=5) as client:
                try:
                    client.sendall(damage(rnd, good))
                    client.shutdown(socket.SHUT_WR)
                    client.recv(100)
                except OSError:
                    pass
        assert urlopen(f"http://127.0.0.1:{page.port}/", timeout=5).status == 200
        assert not [c for c in crashes if not isinstance(c, OSError)]
        assert not plug.on and not any(action.startswith("Set") for action, _ in plug.log)
        page.server.shutdown()
        page.server.server_close()
