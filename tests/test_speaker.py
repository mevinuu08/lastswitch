import http.client
import os
import re
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from lastswitch import cli, control, speaker
from lastswitch.control import DeviceError
from lastswitch.music import MusicFile, kind_for, music_in
from lastswitch.simulator import AV, RENDERING, SESSION, SimulatedSpeaker

HERE = "127.0.0.1"
QUESTIONS = {"GetTransportInfo", "GetVolume", "GetProtocolInfo", "GetSession"}


@pytest.fixture
def jongo(ssdp_port):
    with SimulatedSpeaker(ssdp_port=ssdp_port) as running:
        yield running


@pytest.fixture
def pair(ssdp_port):
    with (SimulatedSpeaker(ssdp_port=ssdp_port, name="Kitchen", number=1) as one,
          SimulatedSpeaker(ssdp_port=ssdp_port, name="Bedroom", number=2) as two):
        yield one, two


@pytest.fixture
def song(tmp_path):
    path = tmp_path / "Tom & Jerry.mp3"
    path.write_bytes(bytes(range(256)) * 1000)
    return str(path)


def opened(*simulated):
    return [speaker.open_speaker(s.location) for s in simulated]


def changes(simulated):
    return [entry for entry in simulated.log if entry[0] not in QUESTIONS]


def find(port, **more):
    return speaker.find_speakers(interface=HERE, seconds=0.6, port=port, **more)


# --- one speaker --------------------------------------------------------------------------

def test_looking_changes_nothing(jongo, ssdp_port):
    one, = find(ssdp_port)
    assert (one.name, one.id, one.model, one.is_pure) == ("Simulated Jongo", jongo.udn, "Jongo S3", True)
    assert one.status() == "stopped, volume 30"
    assert changes(jongo) == []


def test_play_pause_and_stop(jongo, song):
    one, = opened(jongo)
    kind = kind_for(song, one.accepts())
    with MusicFile(song, kind, [HERE]) as music:
        speaker.play([one], music.url, "Tom & <Jerry>", kind)
        assert one.status() == "playing, volume 30"
        assert jongo.uri == music.url and "Tom &amp; &lt;Jerry&gt;" in jongo.about
        for _ in range(50):
            if jongo.heard == os.path.getsize(song):
                break
            time.sleep(0.05)
        assert jongo.heard == os.path.getsize(song)
    one.pause()
    assert one.state()[0] == "PAUSED_PLAYBACK"
    one.resume()
    with pytest.raises(DeviceError, match="not paused"):
        one.resume()
    one.stop()
    with pytest.raises(DeviceError, match="cannot do that right now"):
        one.pause()
    assert [c[0] for c in changes(jongo)] == ["SetAVTransportURI", "Play", "Pause", "Play", "Stop", "Pause"]


def test_new_music_replaces_the_old(jongo):
    """A real one refuses "play" while it is playing, so it has to be stopped first."""
    one, = opened(jongo)
    speaker.play([one], "http://radio.example/a", "a")
    speaker.play([one], "http://radio.example/b", "b")
    assert jongo.uri.endswith("/b") and jongo.state == "PLAYING"
    assert [c[0] for c in changes(jongo)][2:] == ["Stop", "SetAVTransportURI", "Play"]


@pytest.mark.parametrize(("loudest", "percent", "raw"), [(100, 25, 25), (32, 50, 16), (32, 100, 32), (100, 0, 0)])
def test_volume_uses_the_speakers_own_scale(jongo, loudest, percent, raw):
    jongo.loudest = loudest
    one, = opened(jongo)
    one.set_volume(percent)
    assert jongo.volume == raw and one.volume() == percent


@pytest.mark.parametrize("percent", [-1, 101])
def test_impossible_volumes_are_not_sent(jongo, percent):
    with pytest.raises(DeviceError, match="0 to 100"):
        opened(jongo)[0].set_volume(percent)
    assert changes(jongo) == []


def test_a_speaker_that_cannot_play_it_says_so(jongo, monkeypatch):
    one, = opened(jongo)
    recorded = "X_PURE.COM_ERROR_STREAM_NOT_SUPPORTED"  # by devicecast, from a real Jongo S3
    monkeypatch.setattr(jongo, "_Play", lambda *_: setattr(jongo, "trouble", recorded))
    with pytest.raises(DeviceError, match="cannot play this kind of music"):
        speaker.play([one], "http://radio.example/a", "a")
    assert changes(jongo)[-1][0] == "Stop"


def test_a_speaker_that_never_starts(jongo, monkeypatch):
    one, = opened(jongo)
    monkeypatch.setattr(speaker, "START", 0.4)
    monkeypatch.setattr(jongo, "_Play", lambda *_: None)
    with pytest.raises(DeviceError, match="did not start"):
        speaker.play([one], "http://radio.example/a", "a")


def test_unusual_commands_are_not_used(jongo):
    jongo.commands[AV]["Play"] = [*jongo.commands[AV]["Play"], ("EraseEverything", "in")]
    del jongo.commands[RENDERING]["SetVolume"]
    one, = opened(jongo)
    with pytest.raises(DeviceError, match="unusual Play"):
        speaker.play([one], "http://radio.example/a", "a")
    with pytest.raises(DeviceError, match="does not offer SetVolume"):
        one.set_volume(10)
    assert "Play" not in [c[0] for c in changes(jongo)]


def test_other_makers_only_when_asked(jongo, ssdp_port, monkeypatch):
    page = jongo.page
    monkeypatch.setattr(jongo, "page",
                        lambda path: (page(path) or "").replace("schemas-pure-com", "other") or None)
    assert find(ssdp_port) == []
    one, = find(ssdp_port, any_maker=True)
    assert not one.is_pure
    speaker.play([one], "http://radio.example/a", "a")
    one.stop()
    assert "GetSession" not in [entry[0] for entry in jongo.log]


# --- several speakers ---------------------------------------------------------------------

def test_two_speakers_play_together(pair):
    kitchen, bedroom = pair
    speaker.play(opened(*pair), "http://radio.example/a", "a")
    session = kitchen.session
    assert session and kitchen.units == [bedroom.udn.removeprefix("uuid:")]
    assert [c[0] for c in changes(kitchen)] == [
        "SetAVTransportURI", "CreateSession", "AddUnitToSession", "SyncPlay"]
    assert changes(kitchen)[-1][1:] == ("0", "1", "REL_TIME", "", "", "PUREDEVICECLOCK1")
    assert changes(bedroom) == []
    opened(kitchen)[0].stop()
    assert (kitchen.state, kitchen.session, kitchen.units) == ("STOPPED", "", [])


def test_a_later_song_on_one_speaker_leaves_the_group(pair):
    speaker.play(opened(*pair), "http://radio.example/a", "a")
    speaker.play(opened(pair[0]), "http://radio.example/b", "b")
    assert pair[0].state == "PLAYING" and not pair[0].units


def test_an_old_group_does_not_join_in(pair):
    """The music has ended, but the group is still there."""
    speaker.play(opened(*pair), "http://radio.example/a", "a")
    pair[0].state = "STOPPED"
    speaker.play(opened(pair[0]), "http://radio.example/b", "b")
    assert not pair[0].session and not pair[0].units


def test_the_speaker_names_its_own_values(pair):
    """Another project sends seven values with SyncPlay, the public standard has six."""
    names = ["InstanceID", "Speed", "PositionUnits", "Position", "PresentationTime", "Other", "ClockID"]
    pair[0].commands[AV]["SyncPlay"] = [(n, "in") for n in names]
    pair[0].commands[SESSION]["AddUnitToSession"] = [("Group", "in"), ("Who", "in")]
    speaker.play(opened(*pair), "http://radio.example/a", "a")
    assert changes(pair[0])[-1][1:] == ("0", "1", "REL_TIME", "", "", "", "PUREDEVICECLOCK1")


@pytest.mark.parametrize(("service", "action", "values"), [
    (AV, "SyncPlay", [("InstanceID", "in"), ("Speed", "in")]),
    (SESSION, "AddUnitToSession", [("SessionID", "in"), ("UnitUUID", "in"), ("Reset", "in")]),
    (SESSION, "CreateSession", [("SessionID", "out")]),
])
def test_unusual_group_commands_leave_nothing_behind(pair, service, action, values):
    pair[0].commands[service][action] = values
    with pytest.raises(DeviceError, match=f"unusual {action}"):
        speaker.play(opened(*pair), "http://radio.example/a", "a")
    assert pair[0].state != "PLAYING" and not pair[0].session


def test_speakers_that_cannot_play_together_are_left_alone(pair):
    pair[0].state = "PLAYING"
    del pair[1].commands[SESSION]["CreateSession"]
    with pytest.raises(DeviceError, match="Bedroom does not offer CreateSession"):
        speaker.play(opened(*pair), "http://radio.example/a", "a")
    assert changes(pair[0]) == [] and pair[0].state == "PLAYING"


# --- offering the file --------------------------------------------------------------------

def ask(url, method="GET", path=None, **headers):
    parts = urlsplit(url)
    line = http.client.HTTPConnection(parts.hostname, parts.port, timeout=5)
    line.request(method, path or parts.path, headers=headers)
    reply = line.getresponse()
    return reply.status, reply.read(), reply.headers


def test_only_the_one_file_is_offered(song):
    with MusicFile(song, "audio/mpeg", [HERE]) as music:
        data = Path(song).read_bytes()
        assert ask(music.url)[:2] == (200, data)
        status, body, headers = ask(music.url, "HEAD")
        assert (status, body, headers["Content-Type"], headers["Content-Length"]) == (
            200, b"", "audio/mpeg", str(len(data)))
        for path in ("/", "/music.mp3", urlsplit(music.url).path + "/../../etc/passwd", "/Tom"):
            assert ask(music.url, path=path)[0] == 404
        assert "Tom" not in music.url
        parts = urlsplit(music.url)
        with socket.create_connection((parts.hostname, parts.port), timeout=5) as line:
            line.sendall(f"HEAD {parts.path} HTTP/1.0\r\n\r\n".encode())
            assert b"".join(iter(lambda: line.recv(65536), b"")).endswith(b"\r\n\r\n")  # no music
    with pytest.raises(OSError):
        ask(music.url)


@pytest.mark.parametrize(("wanted", "status", "part"), [
    ("bytes=0-9", 206, slice(0, 10)), ("bytes=255990-", 206, slice(255990, None)),
    ("bytes=-5", 206, slice(-5, None)), ("bytes=10-9999999999", 206, slice(10, None)),
    ("bytes=256000-", 416, slice(0, 0)), ("bytes=9-3", 416, slice(0, 0)),
    ("bytes=-", 200, slice(None)), ("lines=1-2", 200, slice(None)), ("bytes=1-2,5-6", 200, slice(None)),
])
def test_parts_of_the_file(song, wanted, status, part):
    with MusicFile(song, "audio/mpeg", [HERE]) as music:
        assert ask(music.url, Range=wanted)[:2] == (status, Path(song).read_bytes()[part])


def test_nobody_else_can_fetch_the_file(song):
    with MusicFile(song, "audio/mpeg", [HERE]) as music:
        music._server.listeners = frozenset(["192.168.1.9"])
        with pytest.raises((OSError, http.client.HTTPException)):
            ask(music.url)


def test_the_file_must_be_music_the_speaker_plays(tmp_path):
    assert kind_for("a.FLAC", {"audio/x-flac"}) == "audio/x-flac"
    assert kind_for("a.mp3", set()) == "audio/mpeg"
    with pytest.raises(DeviceError, match=r"does not play ogg files \(it plays mp3\)"):
        kind_for("a.ogg", {"audio/mpeg"})
    with pytest.raises(DeviceError, match="not a music file"):
        kind_for("passwords.txt", set())
    with pytest.raises(DeviceError, match="no file"):
        MusicFile(str(tmp_path / "none.mp3"), "audio/mpeg", [HERE])


# --- the commands people type -------------------------------------------------------------

def run(capsys, *words):
    code = cli.main(["speaker", *words, "--this-computer"])
    said = capsys.readouterr()
    return code, said.out + said.err


def test_a_whole_song_from_the_command_line(jongo, song, capsys, monkeypatch):
    monkeypatch.setattr(speaker, "LOOK_AGAIN", 0.1)
    jongo.seconds = 0.5
    code, said = run(capsys, "play", song, "--address", jongo.location)
    assert code == 0 and "playing Tom & Jerry" in said and "has ended" in said


@pytest.fixture
def album(tmp_path):
    folder = tmp_path / "Album"
    folder.mkdir()
    for name in ("10 Last.mp3", "2 Second.mp3", "1 First.mp3", "3 Third.aac", "cover.jpg"):
        (folder / name).write_bytes(b"x" * 1000)
    return str(folder)


def test_a_folder_from_the_command_line(jongo, album, capsys, monkeypatch):
    monkeypatch.setattr(speaker, "LOOK_AGAIN", 0.05)
    jongo.seconds = 0.3
    assert run(capsys, "play", album, "--address", jongo.location) == (0, "\n".join((
        "Songs to play: 3. Keep this window open. Press Ctrl+C to stop.",
        "Simulated Jongo cannot play the other 1.",
        "Simulated Jongo: playing 1 First (1 of 3).", "Simulated Jongo: playing 2 Second (2 of 3).",
        "Simulated Jongo: playing 10 Last (3 of 3).", "The music has ended.", "")))


def test_a_folder_ends_when_somebody_stops_the_speaker(jongo, album, capsys, monkeypatch):
    monkeypatch.setattr(speaker, "LOOK_AGAIN", 0.05)
    threading.Timer(0.8, jongo._Stop, ["0"]).start()
    code, said = run(capsys, "play", album, "--address", jongo.location)
    assert code == 0 and said.count(": playing") == 1 and said.endswith("Somebody stopped the music.\n")


def test_a_folder_where_nothing_works(jongo, album, tmp_path, capsys, monkeypatch):
    where = ("--address", jongo.location)
    (tmp_path / "empty").mkdir()
    assert "no music in" in run(capsys, "play", str(tmp_path / "empty"), *where)[1]
    monkeypatch.setattr(jongo, "_Play", lambda *_: 501)
    code, said = run(capsys, "play", album, *where)
    assert code == 2 and said.count("Skipped") == 2 and "did not accept Play" in said
    monkeypatch.setattr(jongo, "_GetProtocolInfo", lambda: ("", "http-get:*:audio/ogg:*"))
    assert "cannot play the music in" in run(capsys, "play", album, *where)[1]


@pytest.mark.parametrize(("said", "seconds"), [
    ("0:03:25", 205), ("00:03:25.000", 205), ("1:00:00", 3600), ("NOT_IMPLEMENTED", None), ("", None),
    ("0:3:5", None), ("99999999:00:00", None), ("0:00:001", None), ("٠:٠٣:٢٥", None)])
def test_reading_the_clock_of_a_speaker(said, seconds):
    assert speaker._seconds(said) == seconds


def test_a_speaker_without_a_clock_still_goes_on(jongo, song, monkeypatch):
    """Then only a file that was not fetched to its end tells that somebody stopped it."""
    monkeypatch.setattr(speaker, "LOOK_AGAIN", 0.05)
    del jongo.commands[AV]["GetPositionInfo"]
    one, = opened(jongo)
    for reached, ended in ((1.0, True), (0.4, False)):
        with MusicFile(song, "audio/mpeg", [HERE]) as music:
            speaker.play([one], music.url, "x")
            time.sleep(0.2)
            assert music.reached == 1.0
            music.reached = reached
            jongo._Stop("0")
            assert speaker.wait_for_the_end(one, music) is ended


def test_a_speaker_whose_clock_stands_still_goes_on(jongo, song, monkeypatch):
    monkeypatch.setattr(speaker, "LOOK_AGAIN", 0.05)
    monkeypatch.setattr(speaker, "NEAR_THE_END", 0.5)
    monkeypatch.setattr(jongo, "_GetPositionInfo", lambda _: (
        "1", "0:00:02", "", jongo.uri, "0:00:00", "", "", ""))
    one, = opened(jongo)
    for seconds, ended in ((2, True), (0.6, False)):
        jongo.seconds = seconds
        with MusicFile(song, "audio/mpeg", [HERE]) as music:
            speaker.play([one], music.url, "x")
            assert speaker.wait_for_the_end(one, music) is ended


def test_songs_are_in_the_order_people_count(tmp_path):
    for name in ("b/1.mp3", "10.mp3", "9.mp3", "Track 2.mp3", "track 10.mp3", "B 1.mp3", "a.mp3", "²x.mp3"):
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).write_bytes(b"x")
    names = [str(Path(p).relative_to(tmp_path).as_posix()) for p in music_in(str(tmp_path))]
    assert names == ["9.mp3", "10.mp3", "a.mp3", "B 1.mp3", "Track 2.mp3", "track 10.mp3", "²x.mp3", "b/1.mp3"]


def test_ctrl_c_stops_the_music(jongo, song, capsys, monkeypatch):
    def pressed(*_):
        assert jongo.state == "PLAYING"
        raise KeyboardInterrupt
    monkeypatch.setattr(speaker, "wait_for_the_end", pressed)
    assert run(capsys, "play", song, "--address", jongo.location) == (
        0, "Simulated Jongo: playing Tom & Jerry. Keep this window open. Press Ctrl+C to stop.\nStopped.\n")
    assert jongo.state == "STOPPED"


def test_radio_and_the_other_commands(jongo, capsys):
    where = ("--address", jongo.location)
    assert "playing" in run(capsys, "play", "http://radio.example/live.mp3", *where)[1]
    assert jongo.uri == "http://radio.example/live.mp3"
    assert run(capsys, "volume", "12", *where) == (0, "Simulated Jongo: volume 12.\n")
    assert run(capsys, "pause", *where) == (0, "Simulated Jongo: paused.\n")
    assert run(capsys, "status", *where) == (0, "Simulated Jongo is paused, volume 12\n")
    assert run(capsys, "resume", *where) == (0, "Simulated Jongo: playing.\n")
    assert run(capsys, "stop", *where) == (0, "Simulated Jongo: stopped.\n")
    assert run(capsys, "pause", *where)[0] == 2


@pytest.mark.parametrize("music", ["http://", "http://[", "http://a/b c", "http://a/\x1b[2J", "nothing.mp3"])
def test_bad_music_is_refused_before_anything_is_sent(jongo, capsys, music):
    assert run(capsys, "play", music, "--address", jongo.location)[0] == 2
    assert jongo.log == []


def test_choosing_speakers(pair, ssdp_port, capsys, monkeypatch):
    around = find(ssdp_port)
    monkeypatch.setattr(speaker, "find_speakers", lambda *_: around)
    assert "more than one speaker: Bedroom, Kitchen" in run(capsys, "stop")[1]
    assert "no speaker is called Attic" in run(capsys, "stop", "--device", "Attic")[1]
    assert changes(pair[0]) == changes(pair[1]) == []
    assert run(capsys, "volume", "5", "--device", "kitchen")[0] == 0
    assert (pair[0].volume, pair[1].volume) == (5, 30)
    assert run(capsys, "volume", "7", "--everywhere")[0] == 0
    assert (pair[0].volume, pair[1].volume) == (7, 7)
    assert run(capsys, "play", "http://radio.example/", "--device", "Kitchen", "--device", "Bedroom")[0] == 0
    assert pair[0].units and not pair[1].units


def test_names_from_speakers_cannot_control_the_terminal(jongo, capsys):
    jongo.name = "\x9b2JEvil\u202e"
    said = run(capsys, "find", "--address", jongo.location)[1]
    assert "Evil" in said and said.replace("\n", "").isprintable()


def test_this_computer_is_off_limits_by_default(jongo, capsys):
    assert cli.main(["speaker", "stop", "--address", jongo.location]) == 2
    assert "this computer itself" in capsys.readouterr().err and jongo.log == []


# --- things this project did not write ----------------------------------------------------

def test_an_independent_library_controls_the_pretend_speaker(jongo):
    """upnpclient is what a Jongo owner used on real ones (kingdonjon.blogspot.com, 2019)."""
    upnpclient = pytest.importorskip("upnpclient")
    device = upnpclient.Device(jongo.location)
    device.AVTransport.SetAVTransportURI(
        InstanceID="0", CurrentURI="http://radio.example/a", CurrentURIMetaData="")
    device.AVTransport.Play(InstanceID="0", Speed="1")
    assert device.AVTransport.GetTransportInfo(InstanceID="0")["CurrentTransportState"] == "PLAYING"
    device.RenderingControl.SetVolume(InstanceID="0", Channel="Master", DesiredVolume="20")
    device.AVTransport.Stop(InstanceID="0")
    assert (jongo.state, jongo.volume) == ("STOPPED", 20)


def _recorded():
    source = os.environ.get("LASTSWITCH_DEVICECAST_SOURCE")
    return sorted(Path(source).glob("samples/jongo_*.xml")) if source else []


@pytest.mark.skipif(not _recorded(), reason="set LASTSWITCH_DEVICECAST_SOURCE")
@pytest.mark.parametrize("recording", _recorded(), ids=lambda p: p.stem)
def test_descriptions_recorded_from_real_speakers(jongo, recording):
    """The real description, with command pages from our pretend one, which were not recorded."""
    text = recording.read_bytes()

    class Replay(BaseHTTPRequestHandler):
        def do_GET(self):
            path = self.path.replace("_Variant1", "")
            data = text if path == "/real.xml" else (jongo.page(path) or "").encode()
            self.send_response(200 if data else 404)
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *_):
            pass

    server = HTTPServer((HERE, 0), Replay)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        one = speaker.open_speaker(f"http://{HERE}:{server.server_address[1]}/real.xml")
    finally:
        server.shutdown()
        server.server_close()
    assert one.is_pure and one.model.startswith("Jongo ") and re.fullmatch(r"uuid:[0-9a-f-]{36}", one.id)
    assert set(one.services) == {"AVTransport", "RenderingControl", "ConnectionManager", "SessionManagement"}
    # The pretend speaker listens at the same addresses as the real one.
    assert {urlsplit(s.control_url).path: s.kind for s in one.services.values()}.items() <= jongo.controls.items()
    assert control.hostname(one.address) == HERE
