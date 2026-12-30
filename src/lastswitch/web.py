"""Two tiny local web pages: on/off buttons, and buttons for speakers. No scripts, no outside files.

It listens on this computer only. Every button carries a secret made at start-up and
the Host header is checked, so another website open in the same browser cannot press them.
"""

from __future__ import annotations

import os
import re
import secrets
import sys
import threading
from collections.abc import Callable
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs

from . import speaker
from .control import Device, DeviceError, hostname, is_web_address, one_line, set_power, together
from .music import MusicFile, kind_for
from .speaker import Speaker

_DONE = {"pause": "paused", "resume": "playing", "stop": "stopped"}

_PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light dark">
<title>{title}</title>
<style>
:root {{
  color-scheme: light dark; font: 1.0625rem/1.5 system-ui, sans-serif;
  --page: #f3f5fa; --card: #fff; --text: #16213a; --quiet: #525f79; --edge: #d5dbe8; --line: #7b88a3;
  --soft: #fff3df; --link: #9a5b00; --press: #eaeef6;
}}
@media (prefers-color-scheme: dark) {{
  :root {{
    --page: #0d1424; --card: #16213a; --text: #eef2fb; --quiet: #b0bbd0; --edge: #2b3957; --line: #7486aa;
    --soft: #3a3024; --link: #ffb84d; --press: #22304f;
  }}
}}
body {{
  max-width: 36rem; margin: 0 auto; padding: 1.5rem 1rem 3rem; background: var(--page); color: var(--text);
}}
header {{ display: flex; align-items: center; gap: .75rem; }}
header svg {{ width: 3rem; flex: none; }}
h1 {{ margin: 0; font-size: 1.75rem; line-height: 1.2; }}
h2 {{ margin: 0; font-size: 1.2rem; overflow-wrap: anywhere; }}
p {{ margin: .25rem 0 .75rem; }}
ul {{ list-style: none; margin: 0; padding: 0; }}
li, section {{
  background: var(--card); border: 1px solid var(--edge); border-radius: 1rem; padding: 1.25rem; margin: 1rem 0;
}}
[role=status] {{
  margin: 1rem 0; padding: .75rem 1.25rem; border-radius: 1rem; background: var(--soft); overflow-wrap: anywhere;
}}
[role=status]:empty {{ display: none; }}
.state {{ color: var(--quiet); overflow-wrap: anywhere; }}
.state::before {{
  content: ""; display: inline-block; width: .5rem; height: .5rem; margin-right: .5rem; border-radius: 50%;
  border: 2px solid var(--line); vertical-align: .05em;
}}
.state.busy::before {{ background: #ffb84d; border-color: var(--link); }}
.buttons {{ display: flex; flex-wrap: wrap; gap: .5rem; }}
button {{
  font: inherit; font-weight: 600; min-height: 2.75rem; padding: .4rem 1rem; cursor: pointer;
  color: var(--text); background: transparent; border: 1px solid var(--line); border-radius: .625rem;
}}
button:hover {{ background: var(--press); }}
button.main {{ color: #16213a; background: #ffb84d; border-color: #b97a1c; }}
button.main:hover {{ background: #ffc977; }}
button:active {{ translate: 0 1px; }}
fieldset {{ display: flex; flex-wrap: wrap; gap: .5rem; border: 0; margin: .75rem 0 0; padding: 0; }}
legend {{ padding: 0; margin-bottom: .25rem; }}
legend, .field label {{ font-size: .9375rem; color: var(--quiet); }}
.pick {{
  display: flex; align-items: center; gap: .5rem; min-height: 2.75rem; box-sizing: border-box; padding: 0 1rem;
  border: 1px solid var(--line); border-radius: .625rem; cursor: pointer; overflow-wrap: anywhere;
}}
.pick:has(:checked) {{ background: var(--soft); border-color: var(--link); }}
.pick input {{ width: 1.1rem; height: 1.1rem; margin: 0; flex: none; accent-color: var(--link); }}
.field {{ display: grid; grid-template-columns: 1fr auto; gap: .25rem .5rem; margin: 1rem 0 0; }}
.field label {{ grid-column: 1 / -1; }}
.field :is(input, select) {{
  font: inherit; min-width: 0; width: 100%; min-height: 2.75rem; box-sizing: border-box; padding: .4rem .75rem;
  color: var(--text); background: var(--page); border: 1px solid var(--line); border-radius: .625rem;
}}
:focus-visible {{ outline: 3px solid var(--link); outline-offset: 2px; }}
</style>
</head>
<body>
<header>
<svg viewBox="0 0 64 64" aria-hidden="true"><rect width="64" height="64" rx="14" fill="#16213a"/>
<path d="M11 31 32 13l21 18M16 28v22h32V28" fill="none" stroke="#ffb84d" stroke-width="4" stroke-linecap="round"
stroke-linejoin="round"/><rect x="21" y="31" width="22" height="12" rx="6" fill="#ffb84d"/>
<circle cx="37" cy="37" r="4" fill="#fff"/></svg>
<h1>{title}</h1>
</header>
<p role="status">{message}</p>
{content}
<form method="post" action="/search"><input type="hidden" name="token" value="{token}">
<button>Search again</button></form>
</body>
</html>
"""


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request: object, client_address: object) -> None:
        if not isinstance(sys.exception(), OSError):  # a browser that hangs up early is normal
            super().handle_error(request, client_address)


def _state(device: Device) -> str:
    try:
        return "On" if device.is_on() else "Off"
    except DeviceError as err:
        return f"Not answering: {err}"


def _state_line(state: str | None) -> str:
    busy = " busy" if (state or "").startswith(("On", "Playing", "Together")) else ""
    return f'<p class="state{busy}">{escape(state or "Not answering")}</p>'


class Page:
    """What both pages share: one lock, one secret, one message, and buttons that only we can press."""

    title = ""
    nothing = ""

    def __init__(self, finder: Callable[[], list], port: int):
        self._finder = finder
        self._lock = threading.Lock()  # small devices cope badly with several requests at once
        self.token = secrets.token_urlsafe(24)
        self.message = ""
        self.devices: list = []
        self.actions: dict[str, Callable[[dict[str, list[str]]], None]] = {"/search": lambda form: self.search()}
        page = self

        class Handler(_Handler):
            owner = page

        self.server = _Server(("127.0.0.1", port), Handler)
        self.port = self.server.server_address[1]
        self.search()

    def search(self) -> None:
        with self._lock:
            try:
                self.devices = self._finder()
                self.message = "" if self.devices else self.nothing
            except (DeviceError, ValueError, OSError) as err:
                self.message = str(err)

    def device(self, address: str) -> object:
        for device in self.devices:
            if device.address == address:
                return device
        raise DeviceError("That device is no longer listed. Search again")

    def html(self) -> str:
        with self._lock:
            return _PAGE.format(title=self.title, message=escape(self.message), content=self.content(),
                                token=self.token)

    def content(self) -> str:
        raise NotImplementedError

    def hidden(self, address: str = "") -> str:
        """What every form carries: our secret, and which device it is for."""
        return (f'<input type="hidden" name="token" value="{self.token}">'
                + (f'<input type="hidden" name="address" value="{escape(address)}">' if address else ""))

    def close(self) -> None:
        self.server.server_close()


class LocalPage(Page):
    """On/off buttons."""

    title = "My devices"
    nothing = "No devices found. Is it plugged in and on this Wi-Fi?"

    def __init__(self, finder: Callable[[], list[Device]], port: int = 8770):
        super().__init__(finder, port)
        self.actions["/switch"] = self._switch

    def _switch(self, form: dict[str, list[str]]) -> None:
        power = form.get("power", [""])[0]
        if power not in ("on", "off"):
            return
        with self._lock:
            try:
                self.message = set_power(self.device(form.get("address", [""])[0]), power == "on")
            except DeviceError as err:
                self.message = str(err)

    def content(self) -> str:
        rows = []
        for device, state in zip(self.devices, together(_state, self.devices), strict=True):
            name = escape(device.name)
            rows.append(
                f"<li><h2>{name}</h2>{_state_line(state)}"
                f'<form method="post" action="/switch">{self.hidden(device.address)}'
                '<div class="buttons">'
                f'<button name="power" value="on" class="main" aria-label="Turn on {name}">Turn on</button>'
                f'<button name="power" value="off" aria-label="Turn off {name}">Turn off</button>'
                "</div></form></li>")
        return f"<ul>{''.join(rows)}</ul>"


class SpeakerPage(Page):
    """Play, pause, stop and volume."""

    title = "My speakers"
    nothing = "No speakers found. Are they switched on and on this Wi-Fi? Searching again often helps."
    STEP = 5  # how much one press of "Louder" changes, out of 100

    def __init__(self, finder: Callable[[], list[Speaker]], port: int = 8771, songs: list[str] | None = None):
        self.songs = songs or []
        self._names = _short_names(self.songs)
        self._chosen: list[str] = []  # so that the form comes back the way it was sent
        self._song = self._radio = ""
        self._leader: dict[str, str] = {}  # a speaker that plays along -> the speaker that leads
        self._offered: dict[str, MusicFile] = {}  # leading speaker -> the file it is playing
        super().__init__(finder, port)
        self.actions.update({"/play": self._play, "/control": self._control})

    # --- buttons ---

    def _play(self, form: dict[str, list[str]]) -> None:
        with self._lock:
            self._chosen = form.get("speaker", [])
            self._song, self._radio = form.get("song", [""])[0], form.get("radio", [""])[0].strip()
            try:
                speakers = [self.device(address) for address in dict.fromkeys(self._chosen)]
                if not speakers:
                    raise DeviceError("Choose at least one speaker")
                for one in speakers:
                    one.check_same()
                names = " and ".join(s.name for s in speakers)
                if form.get("what") == ["radio"]:
                    if not is_web_address(self._radio):
                        raise DeviceError("That is not a proper web address. It should start with http://")
                    speaker.play(speakers, self._radio, "Radio")
                    self._withdraw(speakers)
                    self.message = f"{names}: playing the radio."
                else:
                    self.message = f"{names}: playing {self._play_song(speakers)}."
                self._ungroup(speakers)
                self._leader.update({one.address: speakers[0].address for one in speakers[1:]})
            except (DeviceError, OSError) as err:
                self.message = str(err)

    def _play_song(self, speakers: list[Speaker]) -> str:
        if not re.fullmatch(r"\d{1,4}", self._song, re.ASCII) or int(self._song) >= len(self.songs):
            raise DeviceError("Choose a song")
        path = self.songs[int(self._song)]
        kind = kind_for(path, speakers[0].accepts())
        title = os.path.splitext(os.path.basename(path))[0]
        music = MusicFile(path, kind, [hostname(s.address) for s in speakers])
        music.__enter__()
        try:
            speaker.play(speakers, music.url, title, kind)
        except BaseException:
            music.__exit__()
            raise
        self._withdraw(speakers)
        self._offered[speakers[0].address] = music
        threading.Thread(target=self._after, args=(speakers[0], music), daemon=True).start()
        return one_line(title)

    def _ungroup(self, speakers: list[Speaker]) -> None:
        changed = {one.address for one in speakers}
        self._leader = {follower: leader for follower, leader in self._leader.items()
                        if not {follower, leader} & changed}

    def _withdraw(self, speakers: list[Speaker]) -> None:
        """Stop offering the files these speakers were playing before."""
        for one in speakers:
            if old := self._offered.pop(one.address, None):
                old.__exit__()

    def _after(self, leader: Speaker, music: MusicFile) -> None:
        """When the song has ended, its file is no longer offered."""
        try:
            speaker.wait_for_the_end(leader, lambda: self._offered.get(leader.address) is music)
        except DeviceError:
            pass
        with self._lock:
            if self._offered.get(leader.address) is music:
                self._withdraw([leader])
                try:
                    leader.leave_group()
                except DeviceError:
                    pass

    def _control(self, form: dict[str, list[str]]) -> None:
        what = form.get("what", [""])[0]
        with self._lock:
            try:
                one = self.device(form.get("address", [""])[0])
                one.check_same()
                if what in ("quieter", "louder"):
                    step = self.STEP if what == "louder" else -self.STEP
                    one.set_volume(max(0, min(100, one.volume() + step)))
                    self.message = ""
                elif what in _DONE:
                    {"pause": one.pause, "resume": one.resume, "stop": one.stop}[what]()
                    self.message = f"{one.name}: {_DONE[what]}."
                    if what == "stop":
                        self._withdraw([one])
                        self._ungroup([one])
            except DeviceError as err:
                self.message = str(err)

    def close(self) -> None:
        super().close()
        with self._lock:
            for one in self.devices:
                if one.address in self._offered:  # it could not get the rest of the song anyway
                    try:
                        one.stop()
                    except DeviceError:
                        pass
                    self._withdraw([one])

    # --- the page ---

    def content(self) -> str:
        if not self.devices:
            return ""
        rows = []
        states = [state or "Not answering" for state in together(_speaker_state, self.devices)]
        busy = {one.address: one.name for one, state in zip(self.devices, states, strict=True)
                if state.startswith(("Playing", "Paused"))}
        for n, (one, state) in enumerate(zip(self.devices, states, strict=True)):
            if (leader := busy.get(self._leader.get(one.address, ""))) and state.startswith("Stopped"):
                # We cannot be sure what a real speaker says while it plays along, so say what we asked for.
                state = f"Together with {leader}: pause and stop it there" + state.removeprefix("Stopped")
            name = escape(one.name)
            buttons = "".join(
                '<div class="buttons">' + "".join(
                    f'<button name="what" value="{text.lower()}" aria-label="{text} {name}">{text}</button>'
                    for text in group) + "</div>"
                for group in (("Pause", "Resume", "Stop"), ("Quieter", "Louder")))
            rows.append(f'<li><h2 id="s{n}">{name}</h2>{_state_line(state)}'
                        f'<form method="post" action="/control" aria-labelledby="s{n}">'
                        f"{self.hidden(one.address)}<div class='buttons'>{buttons}</div></form></li>")
        return self._play_form() + f"<ul>{''.join(rows)}</ul>"

    def _play_form(self) -> str:
        if len(self.devices) == 1:
            where = f'<input type="hidden" name="speaker" value="{escape(self.devices[0].address)}">'
        else:
            where = "<fieldset><legend>Where to play</legend>" + "".join(
                f'<label class="pick"><input type="checkbox" name="speaker" value="{escape(one.address)}"'
                f'{" checked" if one.address in self._chosen else ""}> '
                f'{escape(one.name)}</label>'
                for one in self.devices) + "</fieldset>"
        songs = ""
        if self.songs:
            options = "".join(
                f'<option value="{n}"{" selected" if str(n) == self._song else ""}>{escape(name)}</option>'
                for n, name in enumerate(self._names))
            songs = ('<p class="field"><label for="song">Song</label>'
                     f'<select id="song" name="song">{options}</select>'
                     '<button name="what" value="song" class="main">Play song</button></p>')
        return (f'<section><h2 id="play">Play music</h2><form method="post" action="/play" aria-labelledby="play">'
                f"{self.hidden()}{where}"
                '<p class="field"><label for="radio">Internet radio address (http://...)</label>'
                f'<input id="radio" name="radio" inputmode="url" autocapitalize="none" autocorrect="off" '
                f'spellcheck="false" value="{escape(self._radio)}">'
                # The first button of the form, so that Enter in this box plays the radio.
                '<button name="what" value="radio" class="main">Play radio</button></p>'
                f"{songs}</form></section>")


def _short_names(songs: list[str]) -> list[str]:
    """Names for the list, without the part of the path that they all share."""
    if not songs:
        return []
    shared = os.path.commonpath([os.path.dirname(s) for s in songs])
    return [one_line(os.path.splitext(os.path.relpath(s, shared))[0]) for s in songs]


def _speaker_state(one: Speaker) -> str:
    try:
        text = one.status()
        return text[0].upper() + text[1:]
    except DeviceError as err:
        return f"Not answering: {err}"


class _Handler(BaseHTTPRequestHandler):
    owner: Page
    timeout = 10  # seconds of silence before a connection is dropped

    def _allowed(self) -> bool:
        """Only our own page, opened by hand: no other site, not even to load a picture from us."""
        if self.headers.get("Sec-Fetch-Site", "none") not in ("none", "same-origin"):
            return False
        port = self.owner.port
        return self.headers.get("Host") in (f"127.0.0.1:{port}", f"localhost:{port}")

    def do_GET(self) -> None:
        if not self._allowed():
            return self._send(403, "Not allowed")
        if self.path != "/":
            return self._send(404, "Not found")
        self._send(200, self.owner.html(), "text/html")

    def do_POST(self) -> None:
        if not self._allowed():
            return self._send(403, "Not allowed")
        try:
            size = int(self.headers.get("Content-Length", 0))
        except ValueError:
            size = -1
        if not 0 <= size <= 10_000:
            return self._send(400, "Bad request")
        try:
            form = parse_qs(self.rfile.read(size).decode("utf-8", "replace"), max_num_fields=100)
        except ValueError:
            return self._send(400, "Bad request")
        if not secrets.compare_digest(
                form.get("token", [""])[0].encode(), self.owner.token.encode()):
            return self._send(403, "Not allowed. Open the page again.")
        action = self.owner.actions.get(self.path)
        if action is None:
            return self._send(404, "Not found")
        action(form)
        self.send_response(303)
        self.send_header("Location", "/")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _send(self, status: int, text: str, kind: str = "text/plain") -> None:
        data = text.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", f"{kind}; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "same-origin")
        self.send_header("Content-Security-Policy",
                         "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; "
                         "base-uri 'none'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *_: object) -> None:
        pass
