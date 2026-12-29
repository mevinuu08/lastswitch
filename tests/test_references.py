"""Checks against things this project did not write. All optional.

  * the real pywemo library controls our pretend plug        (pip install pywemo)
  * our controller reads replies recorded from real plugs    (LASTSWITCH_PYWEMO_SOURCE=folder of pywemo's source)
  * the scanner reads real apps                              (LASTSWITCH_APPS=folder, see docs/tested-apps.md)
"""

import os
import re
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from lastswitch import control
from lastswitch.profile import from_report
from lastswitch.scan import scan
from lastswitch.verdict import LIKELY, UNKNOWN


def test_pywemo_controls_the_pretend_plug(plug, ssdp_port, monkeypatch):
    pywemo = pytest.importorskip("pywemo")
    from pywemo import ssdp
    # Keep pywemo on this computer: it must never reach a real device from a test.
    monkeypatch.setattr(ssdp, "interface_addresses", lambda: ["127.0.0.1"])
    monkeypatch.setattr(ssdp, "MULTICAST_PORT", ssdp_port)
    if sys.platform == "darwin":  # there pywemo searches through the network card, never on this computer
        devices = [pywemo.device_from_description(plug.location)]
    else:
        devices = pywemo.discover_devices(timeout=1, max_entries=1)
    assert [type(d).__name__ for d in devices] == ["Switch"]
    switch = devices[0]
    assert switch.name == plug.name
    assert switch.get_state(force_update=True) == 0
    switch.on()
    assert plug.on and switch.get_state(force_update=True) == 1
    switch.off()
    assert not plug.on and switch.get_state(force_update=True) == 0


def _recordings():
    source = os.environ.get("LASTSWITCH_PYWEMO_SOURCE")
    if not source:
        return []
    return sorted((Path(source) / "tests/vcr/tests.ouimeaux_device.test_switch").glob("*PVT*.yaml"))


@pytest.mark.skipif(not _recordings(), reason="set LASTSWITCH_PYWEMO_SOURCE")
@pytest.mark.parametrize("recording", _recordings(), ids=lambda p: p.stem)
def test_descriptions_recorded_from_real_plugs(wemo, recording):
    yaml = pytest.importorskip("yaml")
    pages = {}
    for item in yaml.safe_load(recording.read_text())["interactions"]:
        body = item["response"]["body"]["string"]
        path = re.sub(r"^http://[^/]+", "", item["request"]["uri"])
        pages[path] = body.encode() if isinstance(body, str) else body

    class Replay(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200 if self.path in pages else 404)
            self.end_headers()
            self.wfile.write(pages.get(self.path, b""))

        def log_message(self, *_):
            pass

    server = HTTPServer(("127.0.0.1", 0), Replay)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        device = control.open_upnp(wemo, f"http://127.0.0.1:{server.server_address[1]}/setup.xml")
    finally:
        server.shutdown()
        server.server_close()
    assert device.service == "urn:Belkin:service:basicevent:1"
    assert device.control_url.endswith("/upnp/control/basicevent1")


def _app(pattern):
    found = sorted(Path(os.environ.get("LASTSWITCH_APPS", "/nonexistent")).glob(pattern))
    if not found:
        pytest.skip(f"set LASTSWITCH_APPS to a folder with {pattern}")
    return str(found[0])


def test_the_real_wemo_app_leads_to_a_working_profile(plug, ssdp_port):
    """The full journey: company's app -> scanner -> profile -> plug switched."""
    report = scan(_app("**/com.belkin.wemoandroid-1.30.2-*.apk"))
    assert report.verdict.answer == LIKELY
    # Expected values come from pywemo, not from us.
    required = pytest.importorskip("pywemo.ouimeaux_device.switch").Switch(plug.location)._required_services
    required = required() if callable(required) else required  # differs between pywemo versions
    needed = {(s.name, action) for s in required for action in s.actions}
    switch = report.verdict.switch
    short = switch["service"].split(":")[3]
    assert {(short, switch["get"]), (short, switch["set"])} == needed
    device, = control.find(from_report(report), interface="127.0.0.1", seconds=0.6, port=ssdp_port)
    control.set_power(device, True)
    assert plug.on


@pytest.mark.parametrize("pattern", ["**/Flatleaf-*.apk", "**/PipAndPaper-*.apk", "**/com.duolingo-*.apk"])
def test_ordinary_apps_are_not_called_revivable(pattern):
    report = scan(_app(pattern))
    assert report.verdict.answer == UNKNOWN and not report.verdict.hints
