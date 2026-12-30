import threading
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import urlopen

import pytest
from conftest import free_port

from lastswitch import cli, speaker
from lastswitch.simulator import SimulatedSpeaker
from lastswitch.web import SpeakerPage

@pytest.fixture(name="free_port")
def _free_port():
    return free_port()


HERE = ["speaker", "web", "--open", "--this-computer", "--seconds", "0.3"]


@pytest.fixture(autouse=True)
def only_here(monkeypatch, ssdp_port):
    search = speaker.find_speakers
    monkeypatch.setattr(speaker, "find_speakers",
                        lambda *args, **more: search(*args, **{**more, "port": ssdp_port}))


@pytest.fixture
def browser(monkeypatch, tmp_path):
    """Instead of a browser: read the page, then press Quit."""
    seen = []

    def visit(address):
        def go():
            with urlopen(address, timeout=20) as reply:
                seen.append(reply.read().decode())
            token = seen[-1].split('name="token" value="')[1].split('"')[0]
            with urlopen(address + "quit", urlencode({"token": token}).encode(), timeout=20) as reply:
                seen.append(reply.read().decode())
        threading.Thread(target=go).start()

    monkeypatch.setattr(cli.webbrowser, "open", visit)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    return seen


def test_it_opens_the_page_with_the_music_folder_and_quits(browser, ssdp_port, free_port, tmp_path):
    (tmp_path / "Music").mkdir()
    (tmp_path / "Music" / "Rain.mp3").write_bytes(b"x")
    with SimulatedSpeaker(ssdp_port=ssdp_port, name="Kitchen"):
        assert cli.main([*HERE, "--port", str(free_port)]) == 0
    page, goodbye = browser
    assert "Kitchen" in page and ">Rain<" in page
    assert "LastSwitch is closed" in goodbye and "<button" not in goodbye


def test_no_speaker_and_no_music_is_not_an_error(browser, ssdp_port, free_port, tmp_path):
    assert cli.main([*HERE, "--port", str(free_port)]) == 0
    assert "No speakers found" in browser[0]


def test_other_makers_are_found_if_there_is_no_jongo(browser, monkeypatch, free_port):
    asked = []
    monkeypatch.setattr(cli, "_find_speakers", lambda args, remembered=False: asked.append(
        "remembered" if remembered else args.any_maker) or [])
    assert cli.main([*HERE, "--port", str(free_port)]) == 0
    assert asked == ["remembered", False, True]


def test_a_second_double_click_shows_the_page_that_is_open(monkeypatch, free_port, capsys):
    shown = []
    monkeypatch.setattr(cli.webbrowser, "open", shown.append)
    page = SpeakerPage(lambda: [], free_port)
    threading.Thread(target=page.server.serve_forever, args=(0.05,), daemon=True).start()
    try:
        assert cli.main([*HERE, "--port", str(free_port)]) == 0
    finally:
        page.server.shutdown()
        page.close()
    assert shown == [f"http://127.0.0.1:{free_port}/"] and "already open" in capsys.readouterr().out


def test_another_program_on_the_port(browser, ssdp_port, free_port):
    import http.server
    other = http.server.HTTPServer(("127.0.0.1", free_port), http.server.BaseHTTPRequestHandler)
    threading.Thread(target=other.serve_forever, args=(0.05,), daemon=True).start()
    try:
        assert cli.main([*HERE, "--port", str(free_port)]) == 0
    finally:
        other.shutdown()
        other.server_close()
    assert "My speakers" in browser[0]


def test_only_our_own_page_can_quit(browser):
    page = SpeakerPage(lambda: [], 0)
    threading.Thread(target=page.server.serve_forever, args=(0.05,), daemon=True).start()
    with pytest.raises(HTTPError) as error:
        urlopen(f"http://127.0.0.1:{page.port}/quit", b"token=x", timeout=5)
    assert error.value.code == 403
    assert urlopen(f"http://127.0.0.1:{page.port}/", timeout=5).status == 200
    page.server.shutdown()
    page.close()


def test_what_a_download_does_with_its_arguments(monkeypatch, tmp_path):
    ran = []
    monkeypatch.setattr(cli, "main", lambda arguments: ran.append(arguments) or 0)
    for arguments in ([], [str(tmp_path)], ["speaker", "find"], ["--version"]):
        cli.double_clicked(arguments)
    assert ran == [["speaker", "web", "--open"], ["speaker", "web", "--open", str(tmp_path)],
                   ["speaker", "find"], ["--version"]]
