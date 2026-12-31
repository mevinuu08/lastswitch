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
import time
from collections.abc import Callable
from dataclasses import dataclass
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs

from . import speaker
from .control import Device, DeviceError, hostname, is_web_address, one_line, set_power, together
from .music import MusicFile, can_play, kind_for
from .speaker import Speaker

_DONE = {"pause": "paused", "resume": "playing", "stop": "stopped"}

_HEAD = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light dark">
{again}<title>{title}</title>
<style>
/* One idea: whatever is on is lit, like a lamp. Everything else stays plain. */
:root {{
  color-scheme: light dark; font: 1rem/1.45 "Helvetica Neue", Arial, "Liberation Sans", sans-serif;
  --page: #fff; --ink: #161616; --quiet: #5a5a5a; --rule: #d4d4d4; --key: #e9e9e9; --press: #d8d8d8;
}}
@media (prefers-color-scheme: dark) {{
  :root {{
    --page: #171717; --ink: #f1f1f1; --quiet: #ababab; --rule: #3b3b3b; --key: #303030; --press: #424242;
  }}
}}
body {{ max-width: 34rem; margin: 0 auto; padding: 1.25rem 0 3rem; background: var(--page); color: var(--ink); }}
body:has(.music) {{ max-width: 68rem; }}
header {{ display: flex; align-items: center; justify-content: space-between; gap: 1rem; padding: 0 1.25rem; }}
header form {{ display: flex; gap: 2px; }}
h1 {{ margin: 0; font-size: 1rem; }}
h2, h3 {{ margin: 0; line-height: 1.15; overflow-wrap: anywhere; }}
h2 {{ font-size: 1.25rem; }}
h3 {{ font-size: 1rem; }}
p {{ margin: 0; overflow-wrap: anywhere; }}
ul {{ list-style: none; margin: 0; padding: 0; }}
[role=status] {{ padding: 1rem 1.25rem 0; }}
[role=status]:empty {{ display: none; }}
button {{
  font: inherit; font-weight: 700; min-width: 2.75rem; min-height: 2.75rem; padding: .25rem 1rem; cursor: pointer;
  color: var(--ink); background: var(--key); border: 0; border-radius: 3px;
}}
button:hover {{ background: var(--press); }}
button.main {{ color: var(--page); background: var(--ink); }}
:focus-visible {{ outline: 3px solid var(--ink); outline-offset: 2px; }}
.devices {{ margin-top: 1.25rem; border-bottom: 1px solid var(--rule); }}
.devices > li {{
  display: flex; flex-wrap: wrap; align-items: center; gap: 1rem; padding: 1.25rem;
  border-top: 1px solid var(--rule);
}}
.devices h2 {{ font-size: 2.125rem; letter-spacing: -.02em; }}
.devices > .lit {{
  --page: #ffd83d; --ink: #161616; --quiet: #3a3520; --rule: #ffd83d; --key: #e8bf1c; --press: #d6ae0c;
  color-scheme: light; color: var(--ink); background: var(--page);
}}
.devices label {{ display: flex; align-items: center; gap: .75rem; cursor: pointer; }}
.devices label input {{ width: 1.5rem; height: 1.5rem; margin: 0; flex: none; accent-color: var(--ink); }}
.state {{ margin-top: .25rem; color: var(--quiet); }}
.keys {{ display: flex; flex: 1 1 auto; flex-wrap: wrap; gap: .75rem 1rem; }}
.keys > :last-child {{ margin-inline-start: auto; }}
.keys > * {{ display: flex; align-items: center; gap: 2px; }}
.keys button {{ border-radius: 0; }}
.keys > * > :first-child {{ border-radius: 3px 0 0 3px; }}
.keys > * > :last-child {{ border-radius: 0 3px 3px 0; }}
.keys > * > :only-child {{ border-radius: 3px; }}
.level {{
  display: flex; align-items: center; justify-content: space-between; box-sizing: border-box; width: 7rem;
  height: 2.75rem; padding: 0 .5rem; background: var(--key);
}}
.level b {{ font-variant-numeric: tabular-nums; }}
.volume button {{ font-size: 1.375rem; line-height: 1; }}
.music {{ padding: 2rem 1.25rem 0; }}
.field {{ display: grid; grid-template-columns: 1fr auto; gap: .5rem 2px; margin: 1.25rem 0 1.75rem; }}
.field > :first-child {{ grid-column: 1 / -1; }}
.field input {{
  font: inherit; min-width: 0; min-height: 2.75rem; box-sizing: border-box; padding: .25rem .75rem;
  color: var(--ink); background: transparent; border: 1px solid var(--quiet); border-radius: 3px 0 0 3px;
}}
.field input::placeholder {{ color: var(--quiet); opacity: 1; }}
.field button {{ border-radius: 0 3px 3px 0; }}
.songs {{ margin-top: .5rem; border-top: 1px solid var(--rule); }}
.songs li {{ border-bottom: 1px solid var(--rule); }}
.songs button {{
  display: flex; justify-content: space-between; gap: 1rem; width: 100%; padding: .625rem .75rem; border-radius: 0;
  font-weight: 400; text-align: start; overflow-wrap: anywhere; background: none;
}}
.songs button:hover {{ background: var(--key); }}
.songs button:focus-visible {{ outline-offset: -3px; }}
.songs [aria-current] {{ font-weight: 700; scroll-margin: 40vh; }}
footer {{ padding: 2rem 1.25rem 0; color: var(--quiet); }}
footer a {{ color: var(--ink); font-weight: 700; }}
@media (min-width: 52rem) {{
  main:has(.music) {{ display: grid; grid-template-columns: 1fr 1fr; gap: 3rem; align-items: start; }}
  .music {{ padding-top: 1.25rem; }}
  .songs {{ max-height: max(20rem, 100vh - 20rem); overflow-y: auto; }}
}}
</style>
</head>
<body>
"""
_PAGE = _HEAD + """<header>
<h1>{title}</h1>
<form method="post" action="/search"><input type="hidden" name="token" value="{token}">
<button>Search again</button><button formaction="/quit">Quit</button></form>
</header>
<p role="status">{message}</p>
<main>
{content}
</main>
<footer>Built with <a href="https://github.com/webbingerteam-design" rel="noreferrer">Webbinger Team</a></footer>
</body>
</html>
"""
_GOODBYE = _HEAD + """<header><h1>{title}</h1></header>
<p role="status">You can close this tab now.</p>
</body>
</html>
"""


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = sys.platform != "win32"  # on Windows it would let two programs share one port

    def handle_error(self, request: object, client_address: object) -> None:
        if not isinstance(sys.exception(), OSError):  # a browser that hangs up early is normal
            super().handle_error(request, client_address)


def _state(device: Device) -> str:
    try:
        return "On" if device.is_on() else "Off"
    except DeviceError as err:
        return f"Not answering: {err}"


def _row(state: str, heading: str, text: str, form: str) -> str:
    """One device. It is lit when it is on."""
    lit = ' class="lit"' if state.startswith(("On", "Playing", "Together")) else ""
    return f'<li{lit}><div>{heading}<p class="state">{escape(text)}</p></div>{form}</li>'


def _button(name: str, value: str, label: str, text: str, main: bool) -> str:
    look = ' class="main"' if main else ""
    return f'<button name="{name}" value="{value}"{look} aria-label="{escape(label)}">{text}</button>'


class Page:
    """What both pages share: one lock, one secret, one message, and buttons that only we can press."""

    title = ""
    nothing = ""

    def __init__(self, finder: Callable[[], list], port: int):
        self._finder = finder
        self._lock = threading.Lock()  # small devices cope badly with several requests at once
        self.token = secrets.token_urlsafe(24)
        self.message = ""
        self.again = 0  # the browser loads the page again after so many seconds; 0 is never
        self._loads = 0
        self.devices: list = []
        self.actions: dict[str, Callable[[dict[str, list[str]]], str | None]] = {
            "/search": lambda form: self.search()}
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
            self.again = 0
            content = self.content()
            self._loads += 1  # in the address, or a browser at /#now would only jump and not load
            again = (f'<meta http-equiv="refresh" content="{self.again}; url=/?{self._loads}#now">\n'
                     if self.again else "")
            return _PAGE.format(title=self.title, message=escape(self.message), content=content,
                                token=self.token, again=again)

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
            name, state = escape(device.name), state or "Not answering"
            keys = "".join(
                _button("power", power.lower(), f"Turn {power.lower()} {device.name}", power, state == power)
                for power in ("On", "Off"))
            rows.append(_row(
                state, f"<h2>{name}</h2>", state, '<form method="post" action="/switch" class="keys">'
                f"{self.hidden(device.address)}<div>{keys}</div></form>"))
        return '<ul class="devices">' + "".join(rows) + "</ul>"


@dataclass(eq=False)
class _Playing:
    """A song from this computer that is playing now."""

    n: int  # its place in the list
    music: MusicFile
    speakers: list[Speaker]  # the first one leads
    accepted: set[str]


class SpeakerPage(Page):
    """Play, pause, next, stop and volume. After a song, the next one in the list follows."""

    title = "My speakers"
    nothing = "No speakers found. Are they switched on and on this Wi-Fi? Searching again often helps."
    STEP = 5  # how much one press of "Louder" changes, out of 100

    def __init__(self, finder: Callable[[], list[Speaker]], port: int = 8771, songs: list[str] | None = None,
                 folder: str = ""):
        self.songs = songs or []
        self._folder = folder  # where we looked for songs, to say so if there are none
        self._names = _short_names(self.songs)
        self._chosen: list[str] = []  # so that the form comes back the way it was sent
        self._radio = ""
        self._leader: dict[str, str] = {}  # a speaker that plays along -> the speaker that leads
        self._offered: dict[str, _Playing] = {}  # leading speaker -> the song it is playing
        super().__init__(lambda: self._keep_playing(finder()), port)
        self.actions.update({"/play": self._play, "/control": self._control})

    def _keep_playing(self, found: list[Speaker]) -> list[Speaker]:
        """A search can miss a speaker. While it plays our music it stays on the page, to be stopped there."""
        here = {one.address for one in found}
        missed = {one.address: one for playing in self._offered.values() for one in self._members(playing)
                  if one.address not in here}
        return sorted([*found, *missed.values()], key=lambda one: (one.name, one.address)) if missed else found

    # --- buttons ---

    def _play(self, form: dict[str, list[str]]) -> str:
        """Returns the place on the page to go back to."""
        speakers: list[Speaker] = []
        with self._lock:
            self._chosen = form.get("speaker", [])
            self._radio = form.get("radio", [""])[0].strip()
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
                    self.message, place = f"{names}: playing the radio.", ""
                else:
                    song = form.get("song", [""])[0]
                    if not re.fullmatch(r"\d{1,4}", song, re.ASCII) or int(song) >= len(self.songs):
                        raise DeviceError("Choose a song")
                    title = self._play_song(speakers, int(song))
                    self.message, place = f"{names}: playing {title}.", "#now"
                self._ungroup(speakers)
                self._leader.update({one.address: speakers[0].address for one in speakers[1:]})
                return place
            except (DeviceError, OSError) as err:
                self.message = str(err)
                self._after_a_failure(speakers)
                return ""

    def _play_song(self, speakers: list[Speaker], n: int) -> str:
        path, accepted = self.songs[n], speakers[0].accepts()
        kind = kind_for(path, accepted)
        title = os.path.splitext(os.path.basename(path))[0]
        music = MusicFile(path, kind, [hostname(s.address) for s in speakers])
        music.__enter__()
        try:
            speaker.play(speakers, music.url, title, kind)
        except BaseException:
            music.__exit__()
            raise
        self._withdraw(speakers)
        playing = self._offered[speakers[0].address] = _Playing(n, music, speakers, accepted)
        threading.Thread(target=self._follow, args=(playing,), daemon=True).start()
        return one_line(title)

    def _members(self, playing: _Playing) -> list[Speaker]:
        """The speakers that still play this together: some may have been given other music since."""
        leader, *others = playing.speakers
        return [leader, *(one for one in others if self._leader.get(one.address) == leader.address)]

    def _next(self, playing: _Playing, n: int) -> int | None:
        """The first song after song n that this speaker can play."""
        return next((m for m in range(n + 1, len(self.songs)) if can_play(self.songs[m], playing.accepted)), None)

    def _after_a_failure(self, speakers: list[Speaker]) -> None:
        """New music did not start. If the old music is gone too, nothing more should follow it."""
        for one in speakers:
            if one.address in self._offered:
                try:
                    if one.state()[0] in speaker.SILENT:
                        self._withdraw([one])
                except DeviceError:
                    pass

    def _ungroup(self, speakers: list[Speaker]) -> None:
        changed = {one.address for one in speakers}
        self._leader = {follower: leader for follower, leader in self._leader.items()
                        if not {follower, leader} & changed}

    def _withdraw(self, speakers: list[Speaker]) -> None:
        """Stop offering the files these speakers were playing before."""
        for one in speakers:
            if old := self._offered.pop(one.address, None):
                old.music.__exit__()

    def _follow(self, playing: _Playing) -> None:
        """When the song has ended, play the next one. After the last one its file is no longer offered."""
        leader = playing.speakers[0]

        def wanted() -> bool:
            return self._offered.get(leader.address) is playing

        try:
            ended = speaker.wait_for_the_end(leader, playing.music, wanted)
        except DeviceError:
            ended = False
        n, troubles, note = playing.n, 0, ""
        while wanted():
            with self._lock:  # not for the whole loop, so that a button can come in between
                if not wanted():
                    return
                following = self._next(playing, n) if ended and troubles < speaker.ENOUGH else None
                if following is None:
                    self._withdraw([leader])
                    self.message = self.message if troubles else ""
                    try:
                        leader.after_the_music()
                    except DeviceError:
                        pass
                    return
                try:
                    speakers = self._members(playing)
                    for one in speakers:
                        one.check_same()  # a long time may have passed
                    n = following
                    self._play_song(speakers, n)
                    self.message = note
                except (DeviceError, OSError) as err:
                    troubles += 1
                    if n == following:
                        note = f"Skipped {_title(self.songs[n])}: {err}"
                    self.message = note or str(err)
            time.sleep(0.1)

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
                elif what == "next":
                    playing = self._offered.get(one.address)
                    following = self._next(playing, playing.n) if playing else None
                    if following is None:
                        raise DeviceError("There is no next song")
                    speakers = self._members(playing)
                    try:
                        self._play_song(speakers, following)
                        self.message = ""
                    except (DeviceError, OSError):
                        self._after_a_failure(speakers)
                        raise
            except (DeviceError, OSError) as err:
                self.message = str(err)

    def close(self) -> None:
        super().close()
        with self._lock:
            for playing in list(self._offered.values()):  # they could not get the rest of the song anyway
                try:
                    playing.speakers[0].stop()
                except DeviceError:
                    pass
                self._withdraw(playing.speakers[:1])

    # --- the page ---

    def _over_in(self, playing: _Playing, state: str) -> list[int]:
        """Songs change by themselves. So the page loads itself again when this one should be over."""
        if state == "Stopped":  # the next one is about to start
            return [5]
        at, length, _ = playing.speakers[0].position()
        if state != "Playing" or at is None or length is None:
            return []
        return [max(5, round(length - at + speaker.LOOK_AGAIN + 2))]

    def content(self) -> str:
        if not self.devices:
            return ""
        rows, now, waits = [], {}, []
        states = [state or "Not answering" for state in together(_speaker_state, self.devices)]
        busy = {one.address: one.name for one, state in zip(self.devices, states, strict=True)
                if state.startswith(("Playing", "Paused"))}
        for n, (one, state) in enumerate(zip(self.devices, states, strict=True)):
            state, _, volume = state.partition(", volume ")
            text, keys = state, ("Pause", "Stop")
            if state == "Paused":
                keys = ("Resume", "Stop")
            elif state == "Stopped":
                keys = ()
                if leader := busy.get(self._leader.get(one.address, "")):
                    # We cannot be sure what a real speaker says while it plays along: say what we asked for.
                    state = text = f"Together with {leader}: pause and stop it there"
            main = keys[0] if state in ("Playing", "Paused") else ""
            playing = self._offered.get(one.address)
            if playing:
                waits += self._over_in(playing, state)
            if playing and state in ("Playing", "Paused"):
                text = f"{state}: {_title(playing.music.path)}"
                now[playing.music.path] = state
                if self._next(playing, playing.n) is not None:
                    keys = (keys[0], "Next", "Stop")
            rows.append(_row(state, self._heading(n, one), text, self._keys(n, one, keys, main, volume or "?")))
        self.again = min(waits, default=0)
        return '<ul class="devices">' + "".join(rows) + "</ul>" + self._play_form(now)

    def _heading(self, n: int, one: Speaker) -> str:
        """The name. With several speakers it is also where you tick the ones to play on."""
        name = escape(one.name)
        if len(self.devices) > 1:
            ticked = " checked" if one.address in self._chosen else ""
            name = ('<label><input type="checkbox" form="play" name="speaker" '
                    f'value="{escape(one.address)}"{ticked}>{name}</label>')
        return f'<h2 id="s{n}">{name}</h2>'

    def _keys(self, n: int, one: Speaker, keys: tuple[str, ...], main: str, volume: str) -> str:
        def key(value: str, text: str = "") -> str:
            label = f"{value} song on {one.name}" if value == "Next" else f"{value} {one.name}"
            return _button("what", value.lower(), label, text or value, value == main)
        return (f'<form method="post" action="/control" class="keys" aria-labelledby="s{n}">'
                + self.hidden(one.address) + (f"<div>{''.join(map(key, keys))}</div>" if keys else "")
                + '<div class="volume">' + key("Quieter", "&minus;")
                + f'<span class="level">Volume <b>{escape(volume)}'
                f'</b></span>' + key("Louder", "+") + "</div></form>")

    def _play_form(self, now: dict[str, str]) -> str:
        where, heading = "", "Play on the ticked speakers"
        if len(self.devices) == 1:
            where = f'<input type="hidden" name="speaker" value="{escape(self.devices[0].address)}">'
            heading = "Play music"
        songs = ""
        if self.songs:
            rows, place = [], ' id="now"'
            for n, (path, name) in enumerate(zip(self.songs, self._names, strict=True)):
                mark = text = ""
                if path in now:
                    mark, text, place = f'{place} aria-current="true"', f"<span>{now[path]}</span>", ""
                rows.append(f'<li><button name="song" value="{n}"{mark}><span>{escape(name)}</span>{text}'
                            "</button></li>")
            songs = ('<h3 id="songs">Songs</h3><p class="state">Choose one. The rest follow.</p>'
                     '<ul class="songs" aria-labelledby="songs">' + "".join(rows) + "</ul>")
        elif self._folder:
            songs = f'<h3>Songs</h3><p class="state">There is no music in {escape(self._folder)}.</p>'
        return ('<form method="post" action="/play" id="play" class="music" aria-labelledby="music">'
                f'{self.hidden()}{where}<h2 id="music">{heading}</h2>'
                '<div class="field"><h3><label for="radio">Internet radio</label></h3>'
                '<input id="radio" name="radio" inputmode="url" autocapitalize="none" autocorrect="off" '
                f'spellcheck="false" placeholder="http://" value="{escape(self._radio)}">'
                # The first button of the form, so that Enter in this box plays the radio.
                '<button name="what" value="radio" class="main" aria-label="Play radio">Play</button></div>'
                f"{songs}</form>")


def _title(path: str) -> str:
    return one_line(os.path.splitext(os.path.basename(path))[0])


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
        if not re.fullmatch(r"/(\?\d{1,9})?", self.path, re.ASCII):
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
        if self.path == "/quit":
            self._send(200, _GOODBYE.format(title="LastSwitch is closed", again=""), "text/html")
            return self.server.shutdown()  # from this thread that is safe: another one runs the server
        action = self.owner.actions.get(self.path)
        if action is None:
            return self._send(404, "Not found")
        place = action(form) or ""
        self.send_response(303)
        self.send_header("Location", "/" + place)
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
