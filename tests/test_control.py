import json
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import pytest

from lastswitch import control, profile
from lastswitch.cli import main
from lastswitch.simulator import SimulatedPlug
from lastswitch.web import LocalPage


def find(wemo, port):
    return control.find(wemo, interface="127.0.0.1", seconds=0.6, port=port)


def test_find_read_and_switch(wemo, plug, ssdp_port):
    device, = find(wemo, ssdp_port)
    assert device.name == "Simulated Wemo plug" and device.id == plug.udn
    assert device.is_on() is False
    assert control.set_power(device, True) == "Simulated Wemo plug is now on."
    assert plug.on is True and device.is_on() is True
    assert control.set_power(device, False) == "Simulated Wemo plug is now off."
    assert plug.on is False


def test_finding_and_reading_never_change_the_device(wemo, plug, ssdp_port):
    device, = find(wemo, ssdp_port)
    device.is_on()
    assert {action for action, _ in plug.log} == {"GetBinaryState"}


def test_already_on_sends_nothing(wemo, plug, ssdp_port):
    plug.on = True
    assert "already on" in control.set_power(find(wemo, ssdp_port)[0], True)
    assert "SetBinaryState" not in [action for action, _ in plug.log]


def test_newer_plug_that_answers_8_for_on(wemo):
    with SimulatedPlug(on_value="8", ssdp_port=0) as plug:
        device = control.open_upnp(wemo, plug.location)
        control.set_power(device, True)
        assert device.is_on() and device.raw_state() == "8"


def test_wrong_service_guess_is_corrected_by_the_device(wemo, plug):
    wemo["switch"]["service"] = "urn:Belkin:service:rules:1"
    device = control.open_upnp(wemo, plug.location)
    assert device.service == "urn:Belkin:service:basicevent:1"
    control.set_power(device, True)
    assert plug.on


def test_wrong_service_guess_in_a_whole_search(wemo, plug, ssdp_port):
    """Nobody answers to the wrong name, so scanner-made profiles also ask for every device."""
    wemo["switch"]["service"] = "urn:Belkin:service:rules:1"
    wemo["search"] = ["urn:Belkin:service:rules:1", "upnp:rootdevice"]
    device, = find(wemo, ssdp_port)
    assert device.service == "urn:Belkin:service:basicevent:1"


def test_commands_the_device_does_not_have_are_never_sent(wemo, plug):
    wemo["switch"]["set"] = "SelfDestruct"
    with pytest.raises(control.DeviceError, match="does not offer"):
        control.open_upnp(wemo, plug.location)
    assert plug.log == []


def test_two_plugs(wemo, ssdp_port):
    with SimulatedPlug(ssdp_port=ssdp_port, name="Lamp"), SimulatedPlug(
            ssdp_port=ssdp_port, name="Fan & heater", serial="SIM2") as fan:
        devices = find(wemo, ssdp_port)
        # Two programs share one port here, so the search may reach either or both.
        assert {d.name for d in devices} <= {"Lamp", "Fan & heater"} and devices
        assert control.open_upnp(wemo, fan.location).name == "Fan & heater"


def test_a_plug_that_ignores_us_is_reported(wemo, plug, monkeypatch):
    monkeypatch.setattr(control.time, "sleep", lambda _: None)
    device = control.open_upnp(wemo, plug.location)
    monkeypatch.setattr(plug, "soap", lambda service, action, values: "<BinaryState>0</BinaryState>")
    with pytest.raises(control.DeviceError, match="did not turn on"):
        control.set_power(device, True)


@pytest.mark.parametrize("address", ["http://8.8.8.8/setup.xml", "http://example.com/setup.xml",
                                     "https://192.168.1.2/", "file:///etc/passwd", "http://239.1.1.1/",
                                     "http://127.0.0.1@8.8.8.8/", "http://[bad/", "http://192.168.1.5:99999/",
                                     "http://192.168.1.5:abc/"])
def test_only_home_addresses_are_contacted(wemo, address, monkeypatch):
    def no_network(*_, **__):
        raise AssertionError("tried to connect")
    monkeypatch.setattr(control.http.client.HTTPConnection, "request", no_network)
    with pytest.raises(control.DeviceError):
        control.open_upnp(wemo, address)


# --- devices with plain web addresses, and badly behaved ones ---------------------------

class _Fake(BaseHTTPRequestHandler):
    def do_GET(self):
        status, body = self.server.answer(self.path)
        self.send_response(status)
        if status == 302:
            self.send_header("Location", "http://8.8.8.8/")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_):
        pass


@pytest.fixture
def web_device():
    server = HTTPServer(("127.0.0.1", 0), _Fake)
    server.answer = lambda path: (404, b"")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server, f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


HTTP = {"format": 1, "route": "http", "name": "Lamp", "switch": {
    "on": {"path": "/relay?turn=on"}, "off": {"path": "/relay?turn=off"},
    "read": {"path": "/relay", "on_if_contains": '"on":true', "off_if_contains": '"on":false'}}}


def test_hand_written_profile_for_a_plain_web_device(web_device):
    server, address = web_device
    lamp = {"on": False}

    def answer(path):
        if "turn=" in path:
            lamp["on"] = path.endswith("=on")
        return 200, b'{"on":true}' if lamp["on"] else b'{"on":false}'
    server.answer = answer
    device, = control.find(HTTP, address=address, interface="127.0.0.1")
    assert not device.is_on()
    control.set_power(device, True)
    assert lamp["on"]


def test_a_device_that_wants_a_password_is_left_alone(web_device):
    server, address = web_device
    asked = []
    server.answer = lambda path: (asked.append(path), (401, b""))[1]
    with pytest.raises(control.DeviceError, match="locked"):
        control.set_power(control.find(HTTP, address=address, interface="127.0.0.1")[0], True)
    assert asked == ["/relay"]


def _service(kind, path):
    return (f"<root><device><serviceList><service><serviceType>{kind}</serviceType><controlURL>{path}</controlURL>"
            f"<SCPDURL>{path}</SCPDURL></service></serviceList></device></root>").encode()


DOCTYPE = '<!DOCTYPE r [<!ENTITY a "b">]><root>&a;</root>'


@pytest.mark.parametrize("answer, reason", [
    ((200, b"not xml"), "could not be read"), ((500, b""), "error 500"), ((302, b""), "error 302"),
    ((200, b"<root/>"), "not a device description"), ((200, b"x" * 1_100_000), "too much data"),
    ((200, DOCTYPE.encode()), "unsafe"),
    ((200, ('<?xml version="1.0" encoding="utf-16"?>' + DOCTYPE).encode("utf-16")), "unsafe"),
    ((200, b'<?xml version="1.0" encoding="made-up"?><root/>'), "could not be read"),
    ((200, b'<?xml version="1.0" encoding="shift_jis"?><root/>'), "could not be read"),
    ((200, _service("x", "http://[bad/")), "does not offer"),
    ((200, _service("x", "/caf\u00e9")), "does not offer"),
    ((200, _service("a&#10;b", "/c")), "does not offer")])
def test_strange_descriptions_are_refused(wemo, web_device, answer, reason):
    server, address = web_device
    server.answer = lambda path: answer
    with pytest.raises(control.DeviceError, match=reason):
        control.open_upnp(wemo, address + "/setup.xml")


def _pages(server, scpd, control_url="/c"):
    """A device whose service list we choose; returns the paths that were asked for."""
    asked = []
    pages = {"/setup.xml": _service("urn:x:service:y:1", "/s").replace(
        b"<controlURL>/s", b"<controlURL>" + control_url.encode()), "/s": scpd}
    server.answer = lambda path: (asked.append(path), (200, pages.get(path, b"")))[1]
    return asked


def _action(name, *inputs):
    return (f"<action><name>{name}</name><argumentList>" + "".join(
        f"<argument><name>{i}</name><direction>in</direction></argument>" for i in inputs)
        + "</argumentList></action>").encode()


GET, SET = _action("GetBinaryState"), _action("SetBinaryState", "BinaryState")


@pytest.mark.parametrize("actions, control_url, reason", [
    (GET + SET, "/c", None), (GET, "/c", "does not offer"), (SET, "/c", "does not offer"),
    (GET + _action("SetBinaryState", "Other"), "/c", "does not take BinaryState"),
    (_action("GetBinaryState", "Reboot") + SET, "/c", "not a plain question"),
    (GET + SET, "http://127.0.0.1:1/c", "does not offer")])
def test_the_device_must_list_our_commands(wemo, web_device, actions, control_url, reason):
    server, address = web_device
    asked = _pages(server, b"<scpd>" + actions + b"</scpd>", control_url)
    if reason is None:
        assert control.open_upnp(wemo, address + "/setup.xml").control_url == address + "/c"
        return
    with pytest.raises(control.DeviceError, match=reason):
        control.open_upnp(wemo, address + "/setup.xml")
    if control_url != "/c":
        assert asked == ["/setup.xml"]  # a service that points elsewhere is not even read


def _replies(*messages):
    """Pretend network: these datagrams arrive after a search."""
    class Socket:
        waiting = list(messages)

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def setsockopt(self, *_):
            pass

        bind = sendto = settimeout = setsockopt

        def recvfrom(self, _):
            if self.waiting:
                where, sender = self.waiting.pop(0)
                return f"HTTP/1.1 200 OK\r\nLOCATION: {where}\r\n\r\n".encode(), (sender, 1900)
            raise TimeoutError
    return lambda *_: Socket()


def test_search_replies_must_point_at_their_sender(monkeypatch):
    good = "http://192.168.1.5:80/a"
    monkeypatch.setattr(control.socket, "socket", _replies(
        ("http://192.168.1.9/a", "192.168.1.66"), ("http://8.8.8.8/a", "192.168.1.66"),
        ("http://[bad/", "192.168.1.66"), ("http://192.168.1.66/#\x1b[2J", "192.168.1.66"),
        (good, "192.168.1.5"), (good, "192.168.1.5")))
    assert control.search(["x"], "127.0.0.1", 0.05) == [good]


def test_one_sender_cannot_flood_the_search(monkeypatch):
    monkeypatch.setattr(control.socket, "socket", _replies(
        *[(f"http://192.168.1.66/{n}", "192.168.1.66") for n in range(50)],
        ("http://192.168.1.5/a", "192.168.1.5")))
    found = control.search(["x"], "127.0.0.1", 0.2)
    assert len(found) == control.MAX_FOUND_PER_SENDER + 1 and found[-1] == "http://192.168.1.5/a"


def test_a_bad_neighbour_does_not_hide_the_good_plug(wemo, plug, web_device, monkeypatch):
    server, bad = web_device
    server.answer = lambda path: (200, b'<?xml version="1.0" encoding="klingon"?><root/>')
    monkeypatch.setattr(control, "search", lambda *_: [
        bad + "/x", "http://127.0.0.1:99999/x", "http://127.0.0.1/caf\u00e9", plug.location])
    assert [d.address for d in control.find(wemo)] == [plug.location]


def test_two_devices_with_one_id_are_both_shown(wemo, monkeypatch):
    places = ["http://10.0.0.1/a", "http://10.0.0.1/b", "http://10.0.0.2/a"]
    monkeypatch.setattr(control, "search", lambda *_: places)
    monkeypatch.setattr(control, "open_upnp",
                        lambda _, where: control.UpnpDevice("x", "same", where, "s", "c", {}))
    assert [d.address for d in control.find(wemo)] == ["http://10.0.0.1/a", "http://10.0.0.2/a"]


@pytest.mark.parametrize("said, on", [
    ("1", True), ("8|123", True), ("ON", True), ("0", False), ("false", False),
    ("Error", None), ("", None), ("unknown", None), ("-1", None), ("standby", None)])
def test_only_clear_answers_count_as_on_or_off(wemo, plug, monkeypatch, said, on):
    device = control.open_upnp(wemo, plug.location)
    monkeypatch.setattr(plug, "soap", lambda service, action, values: f"<BinaryState>{said}</BinaryState>")
    if on is None:
        with pytest.raises(control.DeviceError, match="did not say"):
            device.is_on()
    else:
        assert device.is_on() is on


def test_the_profile_may_say_that_0_means_on(wemo, plug):
    wemo["switch"].update({"on": "0", "off": "1"})
    assert control.open_upnp(wemo, plug.location).is_on()


def test_unclear_answer_from_a_plain_web_device(web_device):
    server, address = web_device
    asked = []
    server.answer = lambda path: (asked.append(path), (200, b'{"error":"busy"}'))[1]
    with pytest.raises(control.DeviceError, match="did not say"):
        control.set_power(control.find(HTTP, address=address, interface="127.0.0.1")[0], False)
    assert asked == ["/relay"]


@pytest.mark.parametrize("head", ["HTTP/1.1 200 OK\r\nContent-Length: 999\r\n\r\n", "HTTP/1.0 200 OK\r\n\r\n",
                                  "HTTP/1.1 200 OK\r\nConnection: close\r\n\r\n", "HTTP/1.1 200 OK\r\nX: "])
def test_a_device_that_answers_drop_by_drop_is_given_up_on(wemo, monkeypatch, head):
    monkeypatch.setattr(control, "LONGEST", 0.5)
    with socket.create_server(("127.0.0.1", 0)) as server:
        def drip():
            client, _ = server.accept()
            with client:
                try:
                    client.sendall(head.encode())
                    for _ in range(30):
                        client.sendall(b"x")
                        time.sleep(0.1)
                except OSError:
                    pass
        threading.Thread(target=drip, daemon=True).start()
        started = time.monotonic()
        with pytest.raises(control.DeviceError, match="too long"):
            control.open_upnp(wemo, f"http://127.0.0.1:{server.getsockname()[1]}/setup.xml")
        assert time.monotonic() - started < 2


def test_a_device_with_endless_services(wemo, web_device):
    server, address = web_device
    asked = []
    one = "<service><serviceType>x</serviceType><controlURL>/c</controlURL><SCPDURL>/s</SCPDURL></service>"
    page = f"<root><device>{one * 5000}</device></root>".encode()
    server.answer = lambda path: (asked.append(path), (200, page if path == "/setup.xml" else b"<scpd/>"))[1]
    with pytest.raises(control.DeviceError, match="does not offer"):
        control.open_upnp(wemo, address + "/setup.xml")
    assert len(asked) <= control.MAX_SERVICES + 1


def test_a_slow_device_with_many_services(wemo, web_device, monkeypatch):
    monkeypatch.setattr(control, "PATIENCE", 0.5)
    server, address = web_device
    one = "<service><serviceType>x</serviceType><controlURL>/c</controlURL><SCPDURL>/s</SCPDURL></service>"
    page = f"<root><device>{one * 30}</device></root>".encode()
    server.answer = lambda path: (200, page) if path == "/setup.xml" else (time.sleep(0.2), (200, b"<scpd/>"))[1]
    with pytest.raises(control.DeviceError, match="too long"):
        control.open_upnp(wemo, address + "/setup.xml")


def test_a_stuck_device_does_not_hold_up_the_others(wemo, plug, monkeypatch):
    monkeypatch.setattr(control, "PATIENCE", 1.0)
    real = control.open_upnp
    monkeypatch.setattr(control, "open_upnp",
                        lambda p, where: time.sleep(5) if where == "stuck" else real(p, where))
    monkeypatch.setattr(control, "search", lambda *_: ["stuck", plug.location])
    started = time.monotonic()
    assert [d.address for d in control.find(wemo)] == [plug.location]
    assert time.monotonic() - started < 3


def test_profiles_with_mistakes(wemo):
    for change in ({"route": "magic"}, {"format": 2}, {"search": []}, {"search": ["a\r\nb"]}, {"switch": None}):
        with pytest.raises(profile.ProfileError):
            profile.check({**wemo, **change})
    for part, change in (("read", {"method": "DELETE"}), ("read", {"on_if_contains": True}),
                         ("read", {"off_if_contains": None}), ("on", {"body": {"on": True}}),
                         ("on", {"type": "a\r\nb"}), ("on", {"method": "DELETE"})):
        with pytest.raises(profile.ProfileError):
            profile.check({**HTTP, "switch": {**HTTP["switch"], part: {**HTTP["switch"][part], **change}}})
    with pytest.raises(profile.ProfileError):
        profile.check({**HTTP, "address": 5})
    for key, word in (("get", "ForceTermination"), ("get", "SetBinaryState"), ("set", "Reboot")):
        with pytest.raises(profile.ProfileError, match="must start with"):
            profile.check({**wemo, "switch": {**wemo["switch"], key: word}})
    wemo["switch"]["set"] = "Set><Evil"
    with pytest.raises(profile.ProfileError):
        profile.check(wemo)


def test_a_strangers_profile_cannot_reach_this_computer(wemo, web_device, tmp_path, monkeypatch, capsys):
    server, address = web_device
    asked = []
    server.answer = lambda path: (asked.append(path), (200, b'{"on":true}'))[1]
    for made in (HTTP, wemo):
        with pytest.raises(control.DeviceError, match="this computer itself"):
            control.find(made, address=address)
    # Even with --this-computer, a plain web profile is shown and confirmed first.
    path = tmp_path / "p.json"
    path.write_text(json.dumps(HTTP))
    command = ["find", str(path), "--this-computer", "--address", address]
    monkeypatch.setattr("builtins.input", lambda _: "no")
    assert main(command) == 2
    assert not asked and "GET /relay?turn=on" in capsys.readouterr().out
    monkeypatch.setattr("builtins.input", lambda _: "yes")
    assert main(command) == 0 and asked == ["/relay"]
    monkeypatch.setattr("builtins.input", lambda _: pytest.fail("asked although --yes was given"))
    assert main([*command, "--yes"]) == 0


def test_nothing_printed_can_control_the_terminal(web_device, tmp_path, capsys):
    server, address = web_device
    server.answer = lambda path: (200, b'{"on":true}')
    path = tmp_path / "p.json"
    path.write_text(json.dumps({**HTTP, "name": "Lamp\x1b[2J\nLamp is off"}))
    assert main(["status", str(path), "--this-computer", "--address", address, "--yes"]) == 0
    assert capsys.readouterr().out == "Lamp?[2J?Lamp is off is on.\n"


def test_profiles_saved_by_windows_editors(wemo, tmp_path):
    path = tmp_path / "p.json"
    path.write_text(json.dumps(wemo), encoding="utf-8-sig")
    assert profile.load(str(path)) == wemo
    path.write_text(json.dumps(wemo), encoding="utf-16")
    with pytest.raises(profile.ProfileError, match="UTF-8"):
        profile.load(str(path))


# --- the web page -------------------------------------------------------------------------

@pytest.fixture
def page(wemo, plug):
    page = LocalPage(lambda: [control.open_upnp(wemo, plug.location)], port=0)
    threading.Thread(target=page.server.serve_forever, daemon=True).start()
    yield page
    page.server.shutdown()
    page.server.server_close()


def press(page, host=None, **form):
    request = Request(f"http://127.0.0.1:{page.port}/switch", urlencode(form).encode())
    if host:
        request.add_header("Host", host)
    return urlopen(request, timeout=5).read().decode()


def test_buttons_on_the_page(page, plug):
    html = press(page, token=page.token, address=plug.location, power="on")
    assert plug.on and "is now on" in html and "Simulated Wemo plug" in html
    press(page, token=page.token, address=plug.location, power="off")
    assert not plug.on


@pytest.mark.parametrize("bad", [{"token": "guess"}, {"host": "evil.example"}])
def test_other_websites_cannot_press_the_buttons(page, plug, bad):
    with pytest.raises(HTTPError) as error:
        press(page, **{"token": page.token, "address": plug.location, "power": "on", **bad})
    assert error.value.code == 403 and not plug.on


@pytest.mark.parametrize("site, status", [
    ("cross-site", 403), ("same-site", 403), ("same-origin", 200), ("none", 200)])
def test_other_websites_cannot_even_load_the_page(page, plug, site, status):
    """Loading it makes the devices work, so a page full of pictures "from here" could keep them busy."""
    before = len(plug.log)
    request = Request(f"http://127.0.0.1:{page.port}/", headers={"Sec-Fetch-Site": site})
    try:
        got = urlopen(request, timeout=5).status
    except HTTPError as err:
        got = err.code
    assert got == status and (len(plug.log) > before) == (status == 200)


def test_unfinished_requests_are_dropped(page, monkeypatch):
    monkeypatch.setattr(page.server.RequestHandlerClass, "timeout", 0.3)
    with socket.create_connection(("127.0.0.1", page.port), timeout=5) as client:
        client.sendall(f"POST / HTTP/1.1\r\nHost: 127.0.0.1:{page.port}\r\nContent-Length: 99\r\n\r\nx".encode())
        assert client.recv(10) == b""


def test_names_from_devices_cannot_add_code_to_the_page(wemo):
    with SimulatedPlug(name="<script>alert(1)</script>", ssdp_port=0) as plug:
        page = LocalPage(lambda: [control.open_upnp(wemo, plug.location)], port=0)
        assert "<script>" not in page.html() and "&lt;script&gt;" in page.html()
        page.server.server_close()


def test_the_button_never_switches_another_device(page, plug):
    """The router gave the lamp's address to something else in the meantime."""
    plug.serial, plug.name = "HEATER", "Heater"
    html = press(page, token=page.token, address=plug.location, power="on")
    assert not plug.on and "another device" in html


def test_the_page_survives_a_lost_network(page):
    def broken():
        raise OSError("network is unreachable")
    page._finder = broken
    page.search()
    assert "unreachable" in page.html()
