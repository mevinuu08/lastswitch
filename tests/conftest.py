import socket

import pytest

from device_reviver.simulator import SimulatedPlug

WEMO = {
    "format": 1, "name": "Wemo plug", "route": "upnp", "search": ["urn:Belkin:service:basicevent:1"],
    "switch": {"service": "urn:Belkin:service:basicevent:1", "get": "GetBinaryState",
               "set": "SetBinaryState", "argument": "BinaryState", "on": "1", "off": "0"},
}


@pytest.fixture
def wemo():
    return {**WEMO, "switch": dict(WEMO["switch"])}


@pytest.fixture
def ssdp_port():
    """A free port, so tests never meet other network software on this computer."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def plug(ssdp_port):
    with SimulatedPlug(ssdp_port=ssdp_port) as running:
        yield running
