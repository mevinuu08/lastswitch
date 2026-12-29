import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import pytest

from device_reviver import control, profile
from device_reviver.simulator import SimulatedPlug
from device_reviver.web import LocalPage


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
    monkeypatch.setattr(plug, "soap", lambda action, values: "<BinaryState>0</BinaryState>")
    with pytest.raises(control.DeviceError, match="did not turn on"):
        control.set_power(device, True)


@pytest.mark.parametrize("address", ["http://8.8.8.8/setup.xml", "http://example.com/setup.xml",
                                     "https://192.168.1.2/", "file:///etc/passwd", "http://239.1.1.1/"])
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
    "read": {"path": "/relay", "on_if_contains": '"on":true'}}}


def test_hand_written_profile_for_a_plain_web_device(web_device):
    server, address = web_device
    lamp = {"on": False}

    def answer(path):
        if "turn=" in path:
            lamp["on"] = path.endswith("=on")
        return 200, b'{"on":true}' if lamp["on"] else b'{"on":false}'
    server.answer = answer
    device, = control.find(HTTP, address=address)
    assert not device.is_on()
    control.set_power(device, True)
    assert lamp["on"]


def test_a_device_that_wants_a_password_is_left_alone(web_device):
    server, address = web_device
    asked = []
    server.answer = lambda path: (asked.append(path), (401, b""))[1]
    with pytest.raises(control.DeviceError, match="locked"):
        control.set_power(control.find(HTTP, address=address)[0], True)
    assert asked == ["/relay"]


@pytest.mark.parametrize("answer", [
    (200, b"not xml"), (500, b""), (302, b""), (200, b"<root/>"), (200, b"x" * 1_100_000),
    (200, b'<!DOCTYPE r [<!ENTITY a "b">]><root>&a;</root>'),
    (200, b"<root><device><serviceList><service><serviceType>x</serviceType><controlURL>http://8.8.8.8/</controlURL>"
          b"<SCPDURL>http://8.8.8.8/</SCPDURL></service></serviceList></device></root>")])
def test_strange_descriptions_are_refused(wemo, web_device, answer):
    server, address = web_device
    server.answer = lambda path: answer
    with pytest.raises(control.DeviceError):
        control.open_upnp(wemo, address + "/setup.xml")


def test_profiles_with_mistakes(wemo):
    for change in ({"route": "magic"}, {"format": 2}, {"search": []}, {"search": ["a\r\nb"]}, {"switch": None}):
        with pytest.raises(profile.ProfileError):
            profile.check({**wemo, **change})
    wemo["switch"]["set"] = "Set><Evil"
    with pytest.raises(profile.ProfileError):
        profile.check(wemo)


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
    html = press(page, token=page.token, id=plug.udn, power="on")
    assert plug.on and "is now on" in html and "Simulated Wemo plug" in html
    press(page, token=page.token, id=plug.udn, power="off")
    assert not plug.on


@pytest.mark.parametrize("bad", [{"token": "guess"}, {"host": "evil.example"}])
def test_other_websites_cannot_press_the_buttons(page, plug, bad):
    with pytest.raises(HTTPError) as error:
        press(page, **{"token": page.token, "id": plug.udn, "power": "on", **bad})
    assert error.value.code == 403 and not plug.on


def test_names_from_devices_cannot_add_code_to_the_page(wemo):
    with SimulatedPlug(name="<script>alert(1)</script>", ssdp_port=0) as plug:
        page = LocalPage(lambda: [control.open_upnp(wemo, plug.location)], port=0)
        assert "<script>" not in page.html() and "&lt;script&gt;" in page.html()
        page.server.server_close()
