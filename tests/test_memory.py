import json
import os
import sys

import pytest

from lastswitch import cli, control, memory, speaker
from lastswitch.simulator import SimulatedSpeaker


@pytest.fixture
def searches(ssdp_port, monkeypatch):
    """Every search of the network, kept on this test's own port."""
    done = []
    real = control.search

    def search(targets, interface=None, seconds=3.0, port=None):
        done.append(targets)
        return real(targets, interface, 0.4, ssdp_port)
    monkeypatch.setattr(control, "search", search)
    monkeypatch.setattr(speaker, "search", search)
    return done


@pytest.fixture
def jongo(ssdp_port):
    with SimulatedSpeaker(ssdp_port=ssdp_port, name="Kitchen", number=1) as running:
        yield running


def say(capsys, *words):
    code = cli.main([*words, "--this-computer"])
    said = capsys.readouterr()
    return code, said.out + said.err


def test_the_second_command_does_not_search(jongo, searches, capsys):
    assert say(capsys, "speaker", "volume", "11")[0] == 0
    assert say(capsys, "speaker", "volume", "12", "--device", "kitchen")[0] == 0
    assert jongo.volume == 12 and len(searches) == 1


def test_find_and_everywhere_always_search(jongo, searches, capsys):
    say(capsys, "speaker", "find")
    say(capsys, "speaker", "find")
    say(capsys, "speaker", "status", "--everywhere")
    assert len(searches) == 3


def test_the_plug_is_remembered_too(plug, wemo, searches, tmp_path, capsys):
    path = tmp_path / "wemo.json"
    path.write_text(json.dumps(wemo))
    for word in ("on", "off", "on"):
        assert say(capsys, word, str(path))[0] == 0
    assert plug.on and len(searches) == 1
    path.write_text(json.dumps({**wemo, "search": ["upnp:rootdevice"]}))  # another profile, another search
    say(capsys, "status", str(path))
    assert len(searches) == 2


def test_another_device_at_the_old_address_is_not_used(jongo, searches, capsys):
    say(capsys, "speaker", "status")
    file = memory._file()
    known = json.loads(file.read_text())
    next(iter(known.values()))["found"][0][0] = "uuid:the-one-that-was-there-before"
    file.write_text(json.dumps(known))
    assert say(capsys, "speaker", "stop")[0] == 0
    assert len(searches) == 2


def test_a_moved_speaker_is_searched_for(ssdp_port, searches, capsys):
    with SimulatedSpeaker(ssdp_port=ssdp_port, name="Kitchen"):
        say(capsys, "speaker", "status")
    with SimulatedSpeaker(ssdp_port=ssdp_port, name="Kitchen") as moved:
        assert say(capsys, "speaker", "volume", "9")[0] == 0
        assert moved.volume == 9 and len(searches) == 2


def test_a_new_speaker_is_searched_for_once(jongo, ssdp_port, searches, capsys):
    say(capsys, "speaker", "status")
    with SimulatedSpeaker(ssdp_port=ssdp_port, name="Attic", number=2) as attic:
        assert say(capsys, "speaker", "volume", "8", "--device", "Attic")[0] == 0
        assert attic.volume == 8 and jongo.volume == 30 and len(searches) == 2
    code, said = say(capsys, "speaker", "stop", "--device", "Garage")
    assert code == 2 and "no speaker is called Garage" in said and len(searches) == 3


def test_if_one_of_two_is_gone_the_network_is_searched(jongo, ssdp_port, searches, capsys):
    """Otherwise a command without a name could go to the wrong one of the two."""
    with SimulatedSpeaker(ssdp_port=ssdp_port, name="Attic", number=2):
        assert "more than one" in say(capsys, "speaker", "stop")[1]
    before = len(searches)
    assert say(capsys, "speaker", "volume", "7")[0] == 0
    assert jongo.volume == 7 and len(searches) == before + 1


@pytest.mark.parametrize("hours", [25, -2])
def test_old_memories_are_forgotten(jongo, searches, capsys, monkeypatch, hours):
    say(capsys, "speaker", "status")
    now = memory.time.time()
    monkeypatch.setattr(memory.time, "time", lambda: now + hours * 3600)
    say(capsys, "speaker", "status")
    assert len(searches) == 2


@pytest.mark.parametrize("damage", [
    "", "{", "[]", "null", '{"a": 1}', "[" * 100_000, "KEY:{}", 'KEY:{"time": "x", "found": []}',
    'KEY:{"time": NOW, "found": [["a"]]}', 'KEY:{"time": NOW, "found": [[1, 2]]}', 'KEY:{"time": NOW, "found": 5}',
    'KEY:{"time": NOW, "found": [["a", "http://8.8.8.8/x.xml"]]}', 'KEY:{"time": NOW, "found": [["a", "http://["]]}',
])
def test_a_damaged_memory_is_no_problem(jongo, searches, capsys, damage):
    say(capsys, "speaker", "status")
    file = memory._file()
    key = next(iter(json.loads(file.read_text())))
    if damage.startswith("KEY:"):
        damage = f'{{"{key}": {damage[4:].replace("NOW", str(memory.time.time()))}}}'
    file.write_text(damage)
    assert say(capsys, "speaker", "status") == (0, "Kitchen is stopped, volume 30\n")
    assert len(searches) == 2


def test_nothing_private_is_kept(jongo, searches, capsys):
    say(capsys, "speaker", "status")
    file = memory._file()
    entry, = json.loads(file.read_text()).values()
    assert entry["found"] == [[jongo.udn, jongo.location]] and "Kitchen" not in file.read_text()
    assert [p.name for p in file.parent.iterdir()] == ["seen.json"]
    if sys.platform != "win32":
        assert os.stat(file).st_mode & 0o777 == 0o600


def test_a_folder_that_cannot_be_written(jongo, searches, capsys, monkeypatch, tmp_path):
    (tmp_path / "file").write_text("")
    monkeypatch.setattr(memory, "_file", lambda: tmp_path / "file" / "seen.json")
    assert say(capsys, "speaker", "status")[0] == 0
