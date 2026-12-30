import http.client
import random
import threading
import time
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import pytest

from lastswitch import cli, speaker
from lastswitch.music import music_in
from lastswitch.simulator import SimulatedSpeaker
from lastswitch.web import SpeakerPage


@pytest.fixture
def pair(ssdp_port):
    with (SimulatedSpeaker(ssdp_port=ssdp_port, name="Kitchen", number=1) as one,
          SimulatedSpeaker(ssdp_port=ssdp_port, name="Bed <b>", number=2) as two):
        yield one, two


@pytest.fixture
def folder(tmp_path):
    music = tmp_path / "music"
    (music / "Album").mkdir(parents=True)
    for name in ("Album/One.mp3", "Two & a half.wav", "notes.txt", ".hidden.mp3"):
        (music / name).write_bytes(b"x" * 5000)
    return str(music)


@pytest.fixture
def page(pair, folder, monkeypatch):
    monkeypatch.setattr(speaker, "LOOK_AGAIN", 0.05)
    page = SpeakerPage(lambda: [speaker.open_speaker(s.location) for s in pair], 0, music_in(folder))
    threading.Thread(target=page.server.serve_forever, args=(0.05,), daemon=True).start()
    yield page
    page.server.shutdown()
    page.close()


def press(page, where, headers=None, **form):
    data = urlencode({"token": page.token, **form}, doseq=True).encode()
    with urlopen(Request(f"http://127.0.0.1:{page.port}{where}", data, headers or {}), timeout=10) as reply:
        return reply.read().decode()


def until(condition):
    for _ in range(100):
        if condition():
            return True
        time.sleep(0.05)
    return False


def test_play_a_song_then_control_it(page, pair):
    kitchen, bedroom = pair
    html = press(page, "/play", speaker=kitchen.location, song="0", what="song")
    assert "Kitchen: playing Two &amp; a half." in html and ">Playing: Two &amp; a half<" in html
    assert html.count('class="lit"') == 1 and html.count('aria-current="true"') == 1
    assert kitchen.state == "PLAYING" and until(lambda: kitchen.heard == 5000)
    control = {"address": kitchen.location}
    press(page, "/control", what="louder", **control)
    press(page, "/control", what="louder", **control)
    press(page, "/control", what="quieter", **control)
    assert kitchen.volume == 35
    assert "Volume <b>35</b>" in page.html()
    html = press(page, "/control", what="pause", **control)
    assert "paused" in html and 'value="resume"' in html and 'value="pause"' not in html
    assert 'class="lit"' not in html and "<span>Paused</span>" in html
    html = press(page, "/control", what="resume", **control)
    assert "playing" in html and 'value="pause"' in html and 'value="resume"' not in html
    html = press(page, "/control", what="stop", **control)
    assert 'value="stop"' not in html and "aria-current" not in html.split("</style>")[1]
    assert kitchen.state == "STOPPED" and not page._offered
    assert not [c for c in bedroom.log if c[0] in ("Play", "Stop", "Pause", "SetVolume", "SetAVTransportURI")]


def test_radio_on_both(page, pair):
    address = " http://radio.example/a?b=1&c=2 "
    html = press(page, "/play", speaker=[s.location for s in pair], radio=address, what="radio")
    assert "playing the radio" in html and html.count(" checked") == 2
    assert pair[0].uri == "http://radio.example/a?b=1&c=2" and pair[0].units
    assert 'value="http://radio.example/a?b=1&amp;c=2"' in html
    assert html.count("Together with ") == 1
    assert "Together with Kitchen: pause and stop it there<" in html
    assert html.count('class="lit"') == 2 and html.count('value="stop"') == 1  # only the leader can stop it
    assert "Together" not in press(page, "/control", address=pair[0].location, what="stop")


def test_after_choosing_a_song_the_list_stays_where_it_was(page, pair):
    line = http.client.HTTPConnection("127.0.0.1", page.port, timeout=5)
    for form, place in (({"song": "1"}, "/#now"), ({"what": "radio", "radio": "http://radio.example/"}, "/"),
                        ({"song": "99"}, "/")):
        line.request("POST", "/play", urlencode({"token": page.token, "speaker": pair[0].location, **form}))
        reply = line.getresponse()
        reply.read()
        assert (reply.status, reply.headers["Location"]) == (303, place)
        assert page.html().count(' id="now"') == (place == "/#now")


def test_a_speaker_in_an_unknown_state_can_still_be_stopped(page, pair):
    pair[0].state = "CUSTOM"
    html = page.html()
    assert "Unknown (it said &quot;CUSTOM&quot;)" in html and 'value="stop"' in html and 'value="pause"' in html


def test_enter_in_the_radio_box_plays_the_radio(page):
    """A browser then presses the first button of the form."""
    form = page.html().split('action="/play"')[1].split("</form>")[0]
    assert form.split("<button ")[1].startswith('name="what" value="radio"')


@pytest.mark.parametrize(("form", "said"), [
    ({"song": "0", "what": "song"}, "at least one speaker"),
    ({"speaker": "http://192.168.1.99/", "song": "0", "what": "song"}, "no longer listed"),
    ({"speaker": "K", "song": "99", "what": "song"}, "Choose a song"),
    ({"speaker": "K", "song": "../../etc/passwd", "what": "song"}, "Choose a song"),
    ({"speaker": "K", "song": "-1", "what": "song"}, "Choose a song"),
    ({"speaker": "K", "radio": "file:///etc/passwd", "what": "radio"}, "not a proper web address"),
])
def test_wrong_choices_change_nothing(page, pair, form, said):
    if form.get("speaker") == "K":
        form = {**form, "speaker": pair[0].location}
    assert said in press(page, "/play", **form)
    assert not {c[0] for s in pair for c in s.log} & {"SetAVTransportURI", "Play", "Stop"}


def test_volume_stays_between_0_and_100(page, pair):
    for start, what, end in ((98, "louder", 100), (2, "quieter", 0)):
        pair[0].volume = start
        press(page, "/control", address=pair[0].location, what=what)
        assert pair[0].volume == end


def test_a_file_is_no_longer_offered_after_the_song(page, pair):
    pair[0].seconds = 0.3
    press(page, "/play", speaker=[s.location for s in pair], song="0", what="song")
    address = pair[0].uri
    assert until(lambda: not page._offered) and until(lambda: not pair[0].session)
    with pytest.raises(OSError):
        urlopen(address, timeout=2)


def test_a_refused_song_is_not_offered_any_longer(page, pair, monkeypatch):
    monkeypatch.setattr(pair[0], "_Play", lambda *_: 501)
    assert "did not accept Play" in press(page, "/play", speaker=pair[0].location, song="0", what="song")
    assert pair[0].uri and not page._offered
    with pytest.raises(OSError):
        urlopen(pair[0].uri, timeout=2)


def test_the_next_song_replaces_the_offered_file(page, pair):
    press(page, "/play", speaker=pair[0].location, song="0", what="song")
    first = pair[0].uri
    press(page, "/play", speaker=pair[0].location, song="1", what="song")
    assert len(page._offered) == 1 and pair[0].uri != first
    with pytest.raises(OSError):
        urlopen(first, timeout=2)
    assert urlopen(pair[0].uri, timeout=2).status == 200


def test_closing_the_page_stops_its_music(pair, folder):
    page = SpeakerPage(lambda: [speaker.open_speaker(pair[0].location)], 0, music_in(folder))
    page._play({"speaker": [pair[0].location], "song": ["0"], "what": ["song"]})
    assert pair[0].state == "PLAYING"
    page.close()
    assert pair[0].state == "STOPPED" and not page._offered


def test_other_websites_cannot_play_or_stop(page, pair):
    form = {"speaker": pair[0].location, "radio": "http://radio.example/", "what": "radio"}
    for headers, extra in (
            ({"Sec-Fetch-Site": "cross-site"}, {}), ({"Host": "evil.example"}, {}), ({}, {"token": "x"})):
        with pytest.raises(HTTPError) as error:
            press(page, "/play", headers, **{**form, **extra})
        assert error.value.code == 403
    assert "SetAVTransportURI" not in [c[0] for c in pair[0].log]


def test_nonsense_never_reaches_a_speaker_as_a_command(page, pair):
    rnd = random.Random(4)
    odd = ["", "0", "-1", "9" * 30, "song", "radio", "stop", "\0", "\ud800".encode("utf-8", "replace").decode(), "http://",
           "http://[", "http://a b", "é" * 50, "%00", pair[0].location + "x", "../..", "٣"]
    for _ in range(150):
        keys = ("speaker", "address", "song", "radio", "what", "x")
        form = {key: rnd.choice(odd) for key in keys if rnd.random() < 0.8}
        press(page, rnd.choice(["/play", "/control"]), **form)
    assert not {c[0] for s in pair for c in s.log} & {"SetAVTransportURI", "Play", "Stop", "Pause", "SetVolume"}


def test_far_too_many_fields(page):
    line = http.client.HTTPConnection("127.0.0.1", page.port, timeout=5)
    line.request("POST", "/play", "&".join(f"a{n}=1" for n in range(500)))
    assert line.getresponse().status == 400


def test_names_cannot_add_code(page):
    html = page.html()
    assert "Bed &lt;b&gt;" in html and "Bed <b>" not in html and "<script" not in html
    assert ">Album/One<" in html.replace("\\", "/") and "notes" not in html and ".hidden" not in html


def test_the_address_now_belongs_to_something_else(page, pair):
    pair[0].udn = "uuid:something-else"
    path, pair_page = pair[0].location, pair[0].page
    old = next(d for d in page.devices if d.name == "Kitchen").address
    pair[0].page = lambda where: pair_page("/something-else.xml")
    assert path != old and "another device now answers" in press(page, "/control", address=old, what="stop")
    assert "another device now answers" in press(
        page, "/play", speaker=old, radio="http://radio.example/", what="radio")
    assert not {"Stop", "SetAVTransportURI"} & {c[0] for c in pair[0].log}


def test_a_folder_without_music(tmp_path, capsys):
    for folder in (tmp_path, tmp_path / "missing"):
        assert cli.main(["speaker", "web", str(folder)]) == 2
    assert "no music in" in capsys.readouterr().err
