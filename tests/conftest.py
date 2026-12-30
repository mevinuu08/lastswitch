import random
import socket

import pytest

from lastswitch import memory
from lastswitch.simulator import SimulatedPlug

WEMO = {
    "format": 1, "name": "Wemo plug", "route": "upnp", "search": ["urn:Belkin:service:basicevent:1"],
    "switch": {"service": "urn:Belkin:service:basicevent:1", "get": "GetBinaryState",
               "set": "SetBinaryState", "argument": "BinaryState", "on": "1", "off": "0"},
}


@pytest.fixture(autouse=True)
def own_memory(tmp_path, monkeypatch):
    """Tests never touch what the tool remembers for the person running them."""
    monkeypatch.setattr(memory, "_file", lambda: tmp_path / "memory" / "seen.json")


@pytest.fixture
def wemo():
    return {**WEMO, "switch": dict(WEMO["switch"])}


def free_port():
    """From a range that no system hands out by itself, or another program could get it before the test does."""
    while True:
        port = random.SystemRandom().randrange(20_000, 32_000)
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            try:
                s.bind(("", port))
                return port
            except OSError:
                continue  # in use


@pytest.fixture
def ssdp_port():
    """A free port, so tests never meet other network software on this computer."""
    return free_port()


@pytest.fixture
def plug(ssdp_port):
    with SimulatedPlug(ssdp_port=ssdp_port) as running:
        yield running
