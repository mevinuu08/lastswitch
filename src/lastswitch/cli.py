"""The `lastswitch` command."""

from __future__ import annotations

import argparse
import json
import sys
import time

from . import __version__, control, profile
from .appfile import AppFileError
from .control import one_line
from .scan import Report, scan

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
    print("\n".join("".join(c if c.isprintable() else "?" for c in line) for line in text.split("\n")))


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


def _find(args: argparse.Namespace) -> list[control.Device]:
    loaded = _load(args)
    interface = "127.0.0.1" if args.this_computer else args.interface
    return control.find(loaded, args.address, interface, args.seconds)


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
    devices = _find(args)
    if args.device:
        devices = [d for d in devices if args.device in (d.name, d.id, d.address)]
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
    from .web import LocalPage
    _load(args)  # report mistakes, and ask what must be asked, before starting
    page = LocalPage(lambda: _find(args), args.port)
    _say(f"Open http://127.0.0.1:{page.port}/ in your browser. Press Ctrl+C to stop.")
    try:
        page.server.serve_forever()
    except KeyboardInterrupt:
        page.server.server_close()
    return 0


def _simulate(args: argparse.Namespace) -> int:
    from .simulator import SimulatedPlug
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
    p = commands.add_parser("simulate", help="run a pretend Wemo plug to try things out")
    p.add_argument("--port", type=int, default=49153)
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
