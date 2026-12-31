"""The `lastswitch` command."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import webbrowser
from urllib.request import urlopen

from . import __version__, control, memory, profile, speaker
from .appfile import AppFileError
from .control import one_line
from .music import MusicFile, can_play, kind_for, music_in
from .scan import Report, scan
from .web import LocalPage, Page, SpeakerPage

_KINDS = {
    "upnp_service": "Home-network services", "upnp_device": "Home-network device types",
    "command": "Device commands", "ssdp": "Searches your Wi-Fi", "ssdp_target": "Searches your Wi-Fi for",
    "mdns": "Looks for on your Wi-Fi", "local_url": "Direct addresses", "device_path": "Device pages",
    "udp_broadcast": "Messages to the whole Wi-Fi", "mqtt_topic": "Message topics (MQTT)",
    "bluetooth_id": "Bluetooth IDs", "iot_cloud": "Online device service", "cloud_host": "Internet servers",
    "encryption": "Encryption", "key_word": "Words about keys", "upnp_library": "Home-network library",
}
_QUIET = ("cloud_host", "key_word", "device_path", "upnp_library")


def _say(text: str = "") -> None:
    """Everything printed goes through here: no app, device or profile can send terminal codes."""
    lines = ("".join(c if c.isprintable() else "?" for c in line) for line in text.split("\n"))
    print("\n".join(lines), flush=True)


def _tool() -> str:
    """How this person started the tool, so that the next step can be copied."""
    if not sys.argv[0].endswith("lastswitch.py"):
        return "lastswitch"
    return "py lastswitch.py" if sys.platform == "win32" else "python3 lastswitch.py"


def _where(place: dict) -> str:
    text = place["file"]
    if place.get("class"):
        text += f" > {place['class']}"
    if place.get("method"):
        text += f".{place['method']}" if " " not in place["method"] else f" ({place['method']})"
    return text


def print_report(report: Report, everything: bool) -> None:
    app, verdict = report.app, report.verdict
    _say(f"App:    {one_line(app.package or report.file)} {one_line(app.version_name)}")
    _say(f"Answer: {verdict.headline}")
    for title, lines in (("Why", verdict.reasons), ("What is missing", verdict.missing),
                         ("Be aware", verdict.cautions)):
        if lines:
            _say(f"\n{title}:")
            for line in lines:
                _say(f"  - {one_line(line)}")
    if verdict.switch:
        s = verdict.switch
        _say(f"\nBest guess for on/off: {s['set']} and {s['get']}"
             + (f" in {s['service']}\n  (chosen because {s['service_reason']})" if s["service"] else ""))
    if verdict.reasons or verdict.hints or everything:
        _print_evidence(report, everything)
    if report.blind_spots or report.skipped:
        _say("\nCould not read:")
        for line in (report.blind_spots + report.skipped)[:10]:
            _say(f"  - {one_line(line)}")
    _say("\nThis is a reading of the app, not a test of your device.")


def _print_evidence(report: Report, everything: bool) -> None:
    _say("\nEvidence (what was found, and where):")
    groups: dict[str, list] = {}
    for clue in report.clues.all():
        weak = (clue.library or clue.detail.get("standard") or clue.detail.get("fixed_address")
                or clue.kind in _QUIET or (clue.kind == "command" and not clue.detail.get("confirmed")))
        if everything or not weak or (clue.kind == "ssdp"):
            groups.setdefault(clue.kind, []).append(clue)
    chosen = report.verdict.switch or {}
    first = {chosen.get("get"), chosen.get("set"), chosen.get("service")}
    for kind in [k for k in _KINDS if k in groups]:
        clues = groups[kind]
        clues.sort(key=lambda c: c.value not in first)
        limit = len(clues) if everything else 5
        _say(f"  {_KINDS.get(kind, kind)}:")
        for clue in clues[:limit]:
            _say(f"    {one_line(clue.value)[:100]}\n        in {one_line(_where(clue.places[0]))}")
        if len(clues) > limit:
            _say(f"    ... and {len(clues) - limit} more (use --all)")


def _scan(args: argparse.Namespace) -> int:
    report = scan(args.app)
    print_report(report, args.all)
    if args.json:
        with open(args.json, "w", encoding="utf-8") as handle:
            json.dump(report.to_dict(), handle, indent=2, ensure_ascii=False)
        _say(f"\nFull report written to {args.json}")
    if args.profile:
        made = profile.from_report(report)
        if made is None:
            _say("\nNo profile written: there is not enough evidence to make one.")
            return 1
        with open(args.profile, "w", encoding="utf-8") as handle:
            json.dump(made, handle, indent=2, ensure_ascii=False)
            handle.write("\n")
        _say(f"\nProfile written to {args.profile}")
        if made.get("todo"):
            _say(f"It is not complete: {made['todo']}")
        else:
            _say(f"Next: {_tool()} find {args.profile}")
    return 0


def _ask_first(loaded: dict, address: str | None) -> None:
    """A plain web device cannot say which commands it has, so a person has to look."""
    _say(f"This profile will use {address}:")
    for word, key in (("read", "read"), ("on", "on"), ("off", "off")):
        part = loaded["switch"][key]
        _say(f"  {word + ':':6}{part.get('method', 'GET')} {part['path']} {part.get('body', '')}".rstrip())
    try:
        answer = input("Is that right for your device? Type yes to go on (--yes skips this question): ")
    except EOFError:
        answer = ""
    if answer.strip().lower() not in ("y", "yes"):
        raise control.DeviceError("nothing was sent")


def _load(args: argparse.Namespace) -> dict:
    loaded = profile.load(args.profile)
    if loaded["route"] == "http" and not args.yes:
        _ask_first(loaded, args.address or loaded.get("address"))
        args.yes = True  # once per run
    return loaded


def _find(args: argparse.Namespace, remembered: bool = False) -> list[control.Device]:
    """Search; or, with remembered=True, the devices of the last search if they are all still there."""
    loaded = _load(args)
    interface = "127.0.0.1" if args.this_computer else args.interface
    if args.address or loaded["route"] == "http":
        return [] if remembered else control.find(loaded, args.address, interface, args.seconds)
    key = memory.key("upnp", loaded["search"], loaded["switch"], interface)
    if remembered:
        return memory.recall(key, lambda address: control.find(loaded, address, interface)[0])
    found = control.find(loaded, None, interface, args.seconds)
    memory.keep(key, found)
    return found


def _state(device: control.Device) -> str:
    try:
        return "on" if device.is_on() else "off"
    except control.DeviceError as err:
        return f"unknown: {err}"


def _list(args: argparse.Namespace) -> int:
    devices = _find(args)
    if not devices:
        _say("No devices found. Check that the device is plugged in and on the same Wi-Fi as this computer.")
        return 1
    for device, state in zip(devices, control.together(_state, devices), strict=True):
        state = state or "unknown: it did not answer in time"
        _say(f"{device.name} is {state}\n    id {one_line(device.id)}\n    at {device.address}")
    return 0


def _switch(args: argparse.Namespace) -> int:
    def wanted(devices: list[control.Device]) -> list[control.Device]:
        return [d for d in devices if not args.device or args.device in (d.name, d.id, d.address)]

    devices = wanted(_find(args, remembered=True)) or wanted(_find(args))
    if not devices:
        _say("No matching device found.")
        return 1
    if len(devices) > 1:
        _say("More than one device found. Say which one with --device:")
        for device in devices:
            _say(f"  {device.name}   ({device.address})")
        return 1
    if args.command == "status":
        _say(f"{devices[0].name} is {'on' if devices[0].is_on() else 'off'}.")
    else:
        _say(control.set_power(devices[0], args.command == "on"))
    return 0


def _web(args: argparse.Namespace) -> int:
    _load(args)  # report mistakes, and ask what must be asked, before starting
    return _serve(LocalPage(lambda: _find(args), args.port))


# --- speakers ---------------------------------------------------------------------------

_DONE = {"pause": "paused", "resume": "playing", "stop": "stopped"}


def _find_speakers(args: argparse.Namespace, remembered: bool = False) -> list[speaker.Speaker]:
    interface = "127.0.0.1" if args.this_computer else args.interface
    if args.address:
        return [] if remembered else speaker.find_speakers(args.address, interface)
    key = memory.key("speaker", args.any_maker, interface)
    if remembered:
        return memory.recall(key, lambda address: speaker.find_speakers(address, interface)[0])
    found = speaker.find_speakers(None, interface, args.seconds, args.any_maker)
    memory.keep(key, found)
    return found


def _speakers(args: argparse.Namespace) -> list[speaker.Speaker]:
    """The speakers the person means. The first one leads if there are several."""
    if args.what != "find" and not args.everywhere and (known := _find_speakers(args, remembered=True)):
        try:
            return _choose(args, known)
        except control.DeviceError:
            pass  # perhaps a new speaker is meant, so look properly
    return _choose(args, _find_speakers(args))


def _choose(args: argparse.Namespace, found: list[speaker.Speaker]) -> list[speaker.Speaker]:
    if not found:
        raise control.DeviceError("no speaker was found. Check that it is switched on and on the same Wi-Fi as "
                                  "this computer. Speakers do not always answer, so try again too")
    if args.what == "find" or args.everywhere:
        return found
    if not args.device:
        if len(found) > 1:
            raise control.DeviceError("there is more than one speaker: " + ", ".join(s.name for s in found)
                                      + '. Say which one with --device "NAME", or use --everywhere')
        return found
    chosen = []
    for wanted in args.device:
        same = [s for s in found if wanted.casefold() in [text.casefold() for text in (s.name, s.id, s.address)]]
        if len(same) != 1:
            raise control.DeviceError(f"{'no speaker is' if not same else 'several speakers are'} called {wanted}"
                                      + (" (use the id or address from the find command)" if same else
                                         ". Found: " + ", ".join(s.name for s in found)))
        chosen += [s for s in same if s not in chosen]
    return chosen


def _play(args: argparse.Namespace) -> int:
    if re.match(r"(?i)https?://", args.music):
        if not control.is_web_address(args.music):
            raise control.DeviceError("that is not a proper web address")
    elif os.path.isdir(args.music):
        if not (songs := music_in(args.music)):
            raise control.DeviceError(f"there is no music in {args.music}")
    elif os.path.isfile(args.music):
        songs = [args.music]
    else:
        raise control.DeviceError(f"there is no file or folder called {args.music}")
    speakers = _speakers(args)
    names = " and ".join(s.name for s in speakers)
    if re.match(r"(?i)https?://", args.music):
        try:
            speaker.play(speakers, args.music, "Radio")
        except control.DeviceError as err:
            hint = (". Old speakers often cannot open https:// addresses; try the http:// one"
                    if args.music.lower().startswith("https") else
                    ". Use the address of the music stream itself, not of the station's web page")
            raise control.DeviceError(f"{err}{hint}") from err
        _say(f"{names}: playing. The speaker goes on by itself; stop it with the stop command.")
        return 0
    accepted = speakers[0].accepts()
    if folder := os.path.isdir(args.music):
        every, songs = len(songs), [path for path in songs if can_play(path, accepted)]
        if not songs:
            raise control.DeviceError(f"{names} cannot play the music in {args.music}")
        _say(f"Songs to play: {len(songs)}. Keep this window open. Press Ctrl+C to stop.")
        if every > len(songs):
            _say(f"{speakers[0].name} cannot play the other {every - len(songs)}.")
    troubles, ended = 0, True  # troubles in a row
    for n, path in enumerate(songs):
        title = os.path.splitext(os.path.basename(path))[0]
        try:
            for one in speakers if n else ():
                one.check_same()  # a long time may have passed
            kind = kind_for(path, accepted)
            with MusicFile(path, kind, [control.hostname(s.address) for s in speakers]) as music:
                speaker.play(speakers, music.url, title, kind)
                _say(f"{names}: playing {title}" + (
                    f" ({n + 1} of {len(songs)})." if folder else
                    ". Keep this window open. Press Ctrl+C to stop."))
                ended = speaker.wait_for_the_end(speakers[0], music)
            troubles = 0
        except KeyboardInterrupt:
            speakers[0].stop()
            _say("Stopped.")
            return 0
        except (control.DeviceError, OSError) as err:
            troubles += 1
            if troubles in (speaker.ENOUGH, len(songs)):
                raise
            _say(f"Skipped {title}: {err}.")
        if folder and not ended:
            break
    speakers[0].after_the_music()
    _say("The music has ended." if ended or not folder else "Somebody stopped the music.")
    return 0


def _serve(page: Page, show: bool = False) -> int:
    how = "Press Quit on the page" if show else "Press Ctrl+C"
    _say(f"Open http://127.0.0.1:{page.port}/ in your browser. {how} to stop.")
    try:
        if show:
            _show(page.port)
        page.server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        page.close()
    return 0


def _show(port: int) -> None:
    """Open the page in the browser. It waits by itself until the page is served."""
    if getattr(sys, "frozen", False) and sys.platform == "linux":
        # The browser must not use the libraries packed into our own download.
        before = os.environ.pop("LD_LIBRARY_PATH_ORIG", None)
        os.environ.pop("LD_LIBRARY_PATH", None)
        if before:
            os.environ["LD_LIBRARY_PATH"] = before
    webbrowser.open(f"http://127.0.0.1:{port}/")


def _already_open(port: int) -> bool:
    try:
        with urlopen(f"http://127.0.0.1:{port}/", timeout=15) as reply:
            return f"<title>{SpeakerPage.title}</title>".encode() in reply.read(100_000)
    except (OSError, ValueError):
        return False


def _open(args: argparse.Namespace) -> int:
    """The speaker page for people who double-click: nothing to choose, and no error without music."""
    folder = args.folder or os.path.join(os.path.expanduser("~"), "Music")
    songs = music_in(folder) if args.folder or os.path.isdir(folder) else []
    finders = [lambda: _find_speakers(args, remembered=True)]  # the first time only: it is quick

    def find() -> list[speaker.Speaker]:
        if finders and (known := finders.pop()()):
            return known
        args.any_maker = False
        if not (found := _find_speakers(args)):
            args.any_maker = True
            found = _find_speakers(args)
        return found

    def page(port: int) -> SpeakerPage:
        return SpeakerPage(find, port, songs, folder)

    _say("LastSwitch is looking for speakers on your Wi-Fi. This takes a few seconds...")
    try:
        ours = page(args.port)
    except OSError:  # the port is taken
        if _already_open(args.port):
            _say("LastSwitch was already open.")
            _show(args.port)
            return 0
        ours = page(0)
    _say("Keep this window open while you use LastSwitch.")
    return _serve(ours, show=True)


def double_clicked(arguments: list[str]) -> int:
    """The start of the ready-made downloads. Without a command, they open the speaker page."""
    if arguments and not (len(arguments) == 1 and os.path.isdir(arguments[0])):
        return main(arguments)
    result = main(["speaker", "web", "--open", *arguments])  # a folder dropped on the program is the music
    if result and sys.stdin and sys.stdin.isatty():
        input("Press Enter to close this window.")  # or nobody could read what went wrong
    return result


def _speaker(args: argparse.Namespace) -> int:
    if args.what == "play":
        return _play(args)
    if args.what == "web":
        if args.open:
            return _open(args)
        songs = music_in(args.folder) if args.folder else []
        if args.folder and not songs:
            raise control.DeviceError(f"there is no music in {args.folder}")
        return _serve(SpeakerPage(lambda: _find_speakers(args), args.port, songs))
    speakers = _speakers(args)
    if args.what in ("find", "status"):
        for one, state in zip(speakers, control.together(_speaker_status, speakers), strict=True):
            _say(f"{one.name} is {state or 'not answering in time'}")
            if args.what == "find":
                _say(f"    {one.model}\n    id {one_line(one.id)}\n    at {one.address}")
        return 0
    problems = 0
    for one in speakers:
        try:
            if args.what == "volume":
                one.set_volume(args.level)
                _say(f"{one.name}: volume {one.volume()}.")
            else:
                {"pause": one.pause, "resume": one.resume, "stop": one.stop}[args.what]()
                _say(f"{one.name}: {_DONE[args.what]}.")
        except control.DeviceError as err:  # the other speakers should still get the command
            problems = 2
            _say(f"Sorry: {err}.")
    return problems


def _speaker_status(one: speaker.Speaker) -> str:
    try:
        return one.status()
    except control.DeviceError as err:
        return f"not answering: {err}"


def _simulate(args: argparse.Namespace) -> int:
    from .simulator import SimulatedPlug, SimulatedSpeaker
    if args.speaker:
        name = args.name or "Simulated Jongo"
        with SimulatedSpeaker(port=args.port or 0, name=name, number=os.getpid()) as jongo:
            _say(f"A pretend Jongo speaker called {jongo.name} is running on this computer. It makes no sound.")
            _say(f"In another window: {_tool()} speaker play YOUR-SONG.mp3 --this-computer")
            _say("Press Ctrl+C to stop.")
            was = None
            try:
                while True:
                    now = (speaker._WORDS.get(jongo.state, jongo.state), jongo.volume)
                    if now != was:
                        was = now
                        _say(f"The speaker is {now[0]}, volume {now[1]}")
                    time.sleep(0.2)
            except KeyboardInterrupt:
                return 0
    args.port = 49153 if args.port is None else args.port
    with SimulatedPlug(port=args.port) as plug:
        _say(f"A pretend Wemo plug is running on this computer at {plug.location}")
        _say(f"In another window: {_tool()} on examples/wemo-plug.json --this-computer")
        _say("Press Ctrl+C to stop.")
        was = None
        try:
            while True:
                if plug.on != was:
                    was = plug.on
                    _say(f"The plug is {'ON' if was else 'OFF'}")
                time.sleep(0.2)
        except KeyboardInterrupt:
            return 0


def _add_speaker(commands: argparse._SubParsersAction) -> None:
    p = commands.add_parser("speaker", help="play music on a Pure Jongo or other network speaker")
    actions = p.add_subparsers(dest="what", required=True, metavar="WHAT")
    options = argparse.ArgumentParser(add_help=False)
    options.add_argument("--device", action="append", metavar="NAME",
                         help="which speaker (name, id or address); repeat it for several")
    options.add_argument("--everywhere", action="store_true", help="all speakers that are found")
    options.add_argument("--any-maker", action="store_true", help="also other makers' network speakers and TVs")
    options.add_argument("--address", help="skip the search and use this address")
    options.add_argument("--interface", metavar="IP", help="this computer's address on the right network")
    options.add_argument("--this-computer", action="store_true",
                         help="only look on this computer (for the pretend speaker)")
    options.add_argument("--seconds", type=float, default=5.0, help="how long to search (default 5)")
    for name, text in (("find", "find speakers on your Wi-Fi"), ("status", "what is it doing?"),
                       ("play", "play a music file, a folder of music, or an internet radio address"),
                       ("pause", "pause"),
                       ("resume", "go on after a pause"), ("stop", "stop"), ("volume", "set how loud, 0 to 100")):
        a = actions.add_parser(name, parents=[options], help=text)
        if name == "play":
            a.add_argument("music", help="a music file or folder on this computer, or a radio address (http://...)")
        if name == "volume":
            a.add_argument("level", type=int, help="0 to 100")
        a.set_defaults(run=_speaker)
    a = actions.add_parser("web", parents=[options], help="a small page with buttons for your speakers")
    a.add_argument("folder", nargs="?", help="a folder with music to choose from")
    a.add_argument("--port", type=int, default=8771)
    a.add_argument("--open", action="store_true", help="open it in the browser, with your Music folder")
    a.set_defaults(run=_speaker)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="lastswitch", description="Keep using smart home devices after the maker shuts down its servers.")
    parser.add_argument("--version", action="version", version=f"lastswitch {__version__}")
    commands = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    p = commands.add_parser("scan", help="can this app's device be saved?")
    p.add_argument("app", help="the .apk or .xapk file")
    p.add_argument("--profile", metavar="FILE", help="write a device profile if there is enough evidence")
    p.add_argument("--json", metavar="FILE", help="write the full report for other programs")
    p.add_argument("--all", action="store_true", help="show every clue, also the weak ones")
    p.set_defaults(run=_scan)

    network = argparse.ArgumentParser(add_help=False)
    network.add_argument("profile", help="the device profile (.json)")
    network.add_argument("--address", help="skip the search and use this address, "
                         "such as http://192.168.1.50:49153/setup.xml")
    network.add_argument("--interface", metavar="IP", help="this computer's address on the right network")
    network.add_argument("--this-computer", action="store_true",
                         help="only look on this computer (for the pretend plug)")
    network.add_argument("--yes", action="store_true",
                         help="do not ask before using a profile with plain web addresses")
    network.add_argument("--seconds", type=float, default=3.0, help="how long to search (default 3)")

    p = commands.add_parser("find", parents=[network], help="find devices on your Wi-Fi")
    p.set_defaults(run=_list)
    for name, text in (("status", "is it on or off?"), ("on", "switch on"), ("off", "switch off")):
        p = commands.add_parser(name, parents=[network], help=text)
        p.add_argument("--device", help="name, id or address, if you have several")
        p.set_defaults(run=_switch)
    p = commands.add_parser("web", parents=[network], help="a small page with on/off buttons")
    p.add_argument("--port", type=int, default=8770)
    p.set_defaults(run=_web)
    _add_speaker(commands)
    p = commands.add_parser("simulate", help="run a pretend Wemo plug or speaker to try things out")
    p.add_argument("--speaker", action="store_true", help="a pretend Jongo speaker instead of a plug")
    p.add_argument("--name", help="what to call the pretend speaker")
    p.add_argument("--port", type=int)
    p.set_defaults(run=_simulate)
    return parser


def main(argv: list[str] | None = None) -> int:
    # Old Windows windows cannot show every letter. Show a "?" instead of stopping.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    args = build_parser().parse_args(argv)
    try:
        return args.run(args)
    except (AppFileError, profile.ProfileError, control.DeviceError) as err:
        print(f"Sorry: {one_line(str(err))}.", file=sys.stderr)
    except OSError as err:
        print(f"Sorry: {err.strerror or err}{f' ({err.filename})' if err.filename else ''}.", file=sys.stderr)
    return 2
