"""Try a ready-made download the way a person would: python readymade/try_download.py PROGRAM

Open it, play a song on a pretend speaker, and press Quit. Only a pretend speaker is used.
"""

import os
import subprocess
import sys
import tempfile
import time
import wave
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import urlopen

ADDRESS = "http://127.0.0.1:8771/"


def page(where: str = "", **form: str) -> str:
    data = urlencode(form).encode() if form else None
    with urlopen(ADDRESS + where, data, timeout=30) as reply:
        return reply.read().decode()


def value(html: str, name: str) -> str:
    return html.split(f'name="{name}" value="')[1].split('"')[0]


def wait_for(what: str, check, seconds: float = 60) -> str:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        try:
            if answer := check():
                return answer
        except OSError:
            pass
        time.sleep(0.3)
    sys.exit(f"FAILED: {what}")


def quit_page(program: subprocess.Popen, html: str) -> None:
    assert "LastSwitch is closed" in page("quit", token=value(html, "token"))
    assert program.wait(30) == 0, "it did not end properly"


def main() -> None:
    program = str(Path(sys.argv[1]).resolve())
    subprocess.run([program, "--version"], timeout=120, check=True)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as home:
        music = Path(home, "Music")
        music.mkdir()
        for name in ("Rain.wav", "Sun.wav"):
            with wave.open(str(music / name), "wb") as song:
                song.setparams((1, 2, 8000, 0, "NONE", ""))
                song.writeframes(bytes(16000 * 5))
        said = Path(home, "speaker.txt")
        with open(said, "w", encoding="utf-8") as out:
            speaker = subprocess.Popen([program, "simulate", "--speaker", "--name", "Kitchen"], stdout=out)
        try:
            wait_for("the pretend speaker starts", lambda: "stopped" in said.read_text("utf-8"))
            # A folder and --this-computer: this trial never looks at the network around it.
            ours = subprocess.Popen([program, "speaker", "web", "--open", "--this-computer", str(music)])
            html = wait_for("the page opens", page)
            assert "Kitchen" in html and ">Rain<" in html, html
            html = page("play", token=value(html, "token"), speaker=value(html, "speaker"), song="0")
            assert "Playing: Rain" in html, html
            wait_for("the speaker plays", lambda: "playing" in said.read_text("utf-8"))
            html = page("control", token=value(html, "token"), address=value(html, "address"), what="next")
            assert "Playing: Sun" in html, html
            quit_page(ours, html)
            print("page, songs and Quit: fine")
            if "--double-click" in sys.argv:  # searches the real network, so only where there are no devices
                ours = subprocess.Popen([program], env={**os.environ, "HOME": home, "USERPROFILE": home})
                html = wait_for("a double-click opens the page", page)
                assert "My speakers" in html
                quit_page(ours, html)
                print("double-click: fine")
        finally:
            speaker.terminate()  # not kill: the program has a helper that must end as well
            speaker.wait()


if __name__ == "__main__":
    main()
