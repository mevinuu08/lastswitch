import json
import os
import struct
import subprocess
import sys
import time
import tracemalloc
import zipfile
from pathlib import Path

import pytest
from fakeapp import ACME_LAMP, LOOKUP, make_app, make_dex, make_manifest

import lastswitch
from lastswitch import appfile, profile
from lastswitch.appfile import AppFileError
from lastswitch.cli import main
from lastswitch.detect import Clues, scan_binary, scan_text
from lastswitch.dex import Dex, DexError
from lastswitch.manifest import _string_pool, parse_manifest
from lastswitch.scan import scan
from lastswitch.verdict import CLOUD, LIKELY, LOCKED, UNKNOWN

WIFI = ("android.permission.CHANGE_WIFI_STATE",)


def test_a_made_up_maker_is_recognised(tmp_path):
    """Nothing here is about Wemo, and the function names are scrambled."""
    report = scan(make_app(tmp_path / "lamp.apk", ACME_LAMP))
    assert report.app.package == "com.acme.lamp"
    assert report.verdict.answer == LIKELY
    assert report.verdict.switch["set"] == "SetPower"
    assert report.verdict.switch["service"] == "urn:acme-home:service:lamp:2"
    commands = {c.value for c in report.clues.of("command") if c.detail.get("confirmed")}
    assert commands == {"SetPower", "GetPower", "SetColour", "GetColour", "GetFirmware"}  # no log labels
    made = profile.from_report(report)
    profile.check(made)
    assert made["search"] == ["urn:acme-home:service:lamp:2", "upnp:rootdevice"]


def test_every_clue_says_where_it_came_from(tmp_path):
    data = scan(make_app(tmp_path / "lamp.apk", ACME_LAMP)).to_dict()
    json.dumps(data)
    clue = next(c for c in data["evidence"] if c["value"] == "SetPower")
    assert clue["places"][0]["file"] == "classes.dex"
    assert clue["places"][0]["class"] == "a.b.C"
    assert clue["places"][0]["method"] == "go"
    assert clue["places"][0]["passed_to"] == ["x.y.Z.q"]


def test_encryption_beside_the_commands_means_locked(tmp_path):
    app = {k: dict(v) for k, v in ACME_LAMP.items()}
    cipher = ("javax.crypto.Cipher", "getInstance", "javax.crypto.Cipher")
    app["a.b.C"]["seal"] = [("AES/CBC/PKCS5Padding", cipher)]
    report = scan(make_app(tmp_path / "x.apk", app))
    assert report.verdict.answer == LOCKED
    assert profile.from_report(report) is None


def test_encryption_elsewhere_is_only_a_warning(tmp_path):
    app = dict(ACME_LAMP)
    app["a.b.Login"] = {"go": [("AES", ("javax.crypto.Cipher", "getInstance", "javax.crypto.Cipher"))]}
    verdict = scan(make_app(tmp_path / "x.apk", app)).verdict
    assert verdict.answer == LIKELY
    assert any("encryption" in c for c in verdict.cautions)


def test_cloud_only_device(tmp_path):
    app = {"com.amazonaws.services.iot.client.AWSIotMqttClient": {"a": []},
           "com.acme.Cloud": {"go": [("things/%s/power", ("com.acme.Mqtt", "publish", "V"))]}}
    assert scan(make_app(tmp_path / "x.apk", app, permissions=WIFI)).verdict.answer == CLOUD
    # The same messages in an app that never sets up devices prove nothing (chat apps use them too).
    assert scan(make_app(tmp_path / "y.apk", app)).verdict.answer == UNKNOWN


def test_cloud_is_not_claimed_when_code_is_unreadable(tmp_path):
    app = {"com.amazonaws.services.iot.client.X": {"a": []}}
    hermes = bytes.fromhex("c61fbc03c103191f") + bytes(64)
    path = make_app(tmp_path / "x.apk", app, permissions=WIFI, files={"assets/index.android.bundle": hermes})
    report = scan(path)
    assert report.verdict.answer == UNKNOWN
    assert report.blind_spots


CLOUD_APP = {"com.amazonaws.services.iot.client.X": {"a": []}}
AES = ("AES", ("javax.crypto.Cipher", "getInstance", "javax.crypto.Cipher"))


def test_probably_not_needs_every_trace_of_home_control_to_be_absent(tmp_path):
    """Telling someone to give up on a working device is the worst mistake we can make."""
    def answer(extra=None, files=None):
        return scan(make_app(tmp_path / "x.apk", {**CLOUD_APP, **(extra or {})}, permissions=WIFI,
                             files=files)).verdict.answer
    assert answer() == CLOUD
    lamp = {k: dict(v) for k, v in ACME_LAMP.items()}
    del lamp["a.b.C"]["find"]
    assert answer(lamp) == UNKNOWN
    assert answer({"x.y.Search": ACME_LAMP["x.y.Search"]}) == UNKNOWN
    assert answer({"a.b.C": {"go": ACME_LAMP["a.b.C"]["go"]}}) == UNKNOWN  # commands alone
    assert answer({"org.cybergarage.upnp.Device": {"a": []}}) == UNKNOWN
    assert answer({"com.acme.Net": {"a": [("http://192.168.4.1/relay?on=1", None)]}}) == UNKNOWN
    assert answer({"com.acme.Net": {"a": [("_acmelamp._tcp", None)]}}) == UNKNOWN
    assert answer({"com.acme.Net": {"a": [("http://127.0.0.1:8080/x", None)]}}) == CLOUD  # the phone itself


def test_probably_not_needs_all_code_to_be_readable(tmp_path):
    hidden = make_dex(ACME_LAMP)
    path = make_app(tmp_path / "x.apk", CLOUD_APP, permissions=WIFI, files={"assets/plugin.dat": hidden})
    assert scan(path).verdict.answer == LIKELY  # code under another name is read too

    path = make_app(tmp_path / "y.apk", CLOUD_APP, permissions=WIFI, files={"classes2.dex": hidden})
    data = bytearray(Path(path).read_bytes())
    entry = data.rindex(b"PK\x01\x02")
    data[entry + 8] |= 1  # marked as encrypted
    data[data.rindex(b"PK\x03\x04") + 6] |= 1
    Path(path).write_bytes(data)
    report = scan(path)
    assert report.skipped and report.verdict.answer == UNKNOWN

    flutter = {**CLOUD_APP, "io.flutter.embedding.engine.FlutterEngine": {"a": []}}
    report = scan(make_app(tmp_path / "z.apk", flutter, permissions=WIFI))
    assert report.verdict.answer == UNKNOWN and "Flutter" in report.blind_spots[0]


def test_a_chat_app_is_not_a_cloud_device(tmp_path):
    app = {"com.chat.Room": {"go": [("rooms/lobby", ("com.chat.Mqtt", "subscribe", "V"))]}}
    assert scan(make_app(tmp_path / "x.apk", app, permissions=WIFI)).verdict.answer == UNKNOWN


@pytest.mark.parametrize("texts", [
    ["_acmelamp._tcp", "http://%s:8080/assets/logo"],                  # "assets" contains "set"
    ["_acmelamp._tcp", "http://192.168.4.1/relay?on=1"],               # set-up address, not the device's own
    ["_http._tcp", "http://%s:8081/relay/0?turn=on"],                  # anything can be called _http
    ["M-SEARCH\r\nST: roku:ecp\r\n", "http://%s:8060/keypress/PowerOn"],  # a video app that sends to a Roku
])
def test_look_alikes_are_not_called_likely(tmp_path, texts):
    app = {"com.acme.Net": {"go": [(t, None) for t in texts]}}
    assert scan(make_app(tmp_path / "x.apk", app)).verdict.answer == UNKNOWN


def test_code_from_known_libraries_does_not_count(tmp_path):
    app = {("com.google." + k): v for k, v in ACME_LAMP.items()}
    assert scan(make_app(tmp_path / "x.apk", app)).verdict.answer == UNKNOWN


def test_a_text_that_was_replaced_is_not_what_was_handed_over(tmp_path):
    """Both texts use the same slot; only the second one reaches the function."""
    app = {**ACME_LAMP, "a.b.D": {"go": [("GetLabel", None), ("hello", LOOKUP)]}}
    report = scan(make_app(tmp_path / "x.apk", app))
    assert not next(c for c in report.clues.of("command") if c.value == "GetLabel").detail.get("confirmed")


def test_locks_are_noticed(tmp_path):
    def answer(change):
        app = {k: dict(v) for k, v in ACME_LAMP.items()}
        change(app)
        return scan(make_app(tmp_path / "x.apk", app)).verdict.answer

    def beside_the_service(app):
        app["a.b.Names"] = {"find": app["a.b.C"].pop("find"), "seal": [AES]}

    def after_many_others(app):  # the list of places shown to people is short; the rule must see all
        for n in range(60):
            app[f"a.a.L{n}"] = {"go": [AES]}
        app["a.b.C"]["seal"] = [AES]

    def only_hints(app):
        app.clear()
        app["com.acme.Net"] = {"go": [("_acmelamp._tcp", None), AES]}

    def device_key(app):
        app["a.b.C"]["key"] = [("device_key", None)]

    def account(app):
        app["a.b.C"]["login"] = [("auth_token", None)]

    for change in (beside_the_service, after_many_others, only_hints, device_key):
        assert answer(change) == LOCKED, change.__name__
    assert answer(account) == LIKELY  # signing in to an online account is not a lock on the device


@pytest.mark.parametrize("remove", ["search", "service", "commands"])
def test_an_incomplete_path_is_never_called_likely(tmp_path, remove):
    app = {k: dict(v) for k, v in ACME_LAMP.items()}
    if remove == "search":
        del app["x.y.Search"]
    elif remove == "service":
        del app["a.b.C"]["find"]
    else:
        del app["a.b.C"]["go"]
    assert scan(make_app(tmp_path / "x.apk", app)).verdict.answer == UNKNOWN


@pytest.mark.parametrize("vendor", ["schemas-upnp-org", "microsoft.com", "unlisted-tv-maker"])
def test_tv_casting_is_not_a_device_of_this_maker(tmp_path, vendor):
    app = {"com.acme.Cast": {"go": [
        ("M-SEARCH * HTTP/1.1", None), ("_googlecast._tcp", None),
        (f"urn:{vendor}:service:AVTransport:1", None),
        *[(w, LOOKUP) for w in ("SetVolume", "GetVolume", "SetMute", "GetMute")]]}}
    assert scan(make_app(tmp_path / "x.apk", app)).verdict.answer == UNKNOWN


def test_direct_web_address_route_gives_an_unfinished_profile(tmp_path):
    app = {"com.acme.Net": {"go": [("_acmelamp._tcp", None), ("http://%s:8081/relay/0?turn=on", None)]}}
    report = scan(make_app(tmp_path / "x.apk", app))
    assert report.verdict.answer == LIKELY and report.verdict.route == "http"
    made = profile.from_report(report)
    assert "http://%s:8081/relay/0?turn=on" in made["todo"]
    with pytest.raises(profile.ProfileError):
        profile.check(made)


def test_xapk_with_the_app_inside(tmp_path):
    inner = make_app(tmp_path / "base.apk", ACME_LAMP)
    with zipfile.ZipFile(tmp_path / "x.xapk", "w") as archive:
        archive.write(inner, "base.apk")
    report = scan(str(tmp_path / "x.xapk"))
    assert report.app.package == "com.acme.lamp" and report.verdict.answer == LIKELY
    assert report.clues.of("command")[0].places[0]["file"].startswith("base.apk!")


def test_bad_files_give_a_clear_message(tmp_path, capsys):
    text = tmp_path / "a.apk"
    text.write_text("not an app")
    with pytest.raises(AppFileError):
        scan(str(text))
    with zipfile.ZipFile(tmp_path / "b.apk", "w") as archive:
        archive.writestr("holiday.txt", "hello")
    with pytest.raises(AppFileError):
        scan(str(tmp_path / "b.apk"))
    assert main(["scan", str(text)]) == 2
    assert main(["scan", str(tmp_path / "missing.apk")]) == 2
    assert capsys.readouterr().err.count("Sorry:") == 2


def test_a_damaged_file_list_gives_a_clear_message(tmp_path):
    path = tmp_path / "lamp.apk"
    data = bytearray((tmp_path / make_app(path, ACME_LAMP)).read_bytes())
    data[data.rindex(b"PK\x01\x02") + 6] = 200  # "needs zip version 20.0"
    path.write_bytes(data)
    with pytest.raises(AppFileError):
        scan(str(path))


def test_same_app_same_report(tmp_path):
    """Python shuffles sets differently in every run; that must not show."""
    app = make_app(tmp_path / "lamp.apk", ACME_LAMP)
    code = ("import json, sys; from lastswitch.scan import scan; "
            "print(json.dumps(scan(sys.argv[1]).to_dict()))")
    source = str(Path(lastswitch.__file__).parents[1])
    reports = {subprocess.run([sys.executable, "-c", code, app], capture_output=True, check=True, text=True,
                              cwd=tmp_path,
                              env={**os.environ, "PYTHONHASHSEED": str(seed), "PYTHONPATH": source}).stdout
               for seed in range(4)}
    assert len(reports) == 1


def test_old_windows_console_does_not_stop_the_tool(tmp_path):
    app = make_app(tmp_path / "\u30e9\u30f3\u30d7.apk", {"com.fun.Game": {"play": [("Score", None)]}}, "")
    source = str(Path(lastswitch.__file__).parents[1])
    done = subprocess.run([sys.executable, "-m", "lastswitch", "scan", app], capture_output=True, cwd=tmp_path,
                          env={**os.environ, "PYTHONIOENCODING": "cp1252", "PYTHONPATH": source})
    assert done.returncode == 0 and b"Answer:" in done.stdout, done.stderr


def test_damaged_code_never_crashes_the_scanner(tmp_path):
    with zipfile.ZipFile(make_app(tmp_path / "ok.apk", ACME_LAMP)) as archive:
        manifest, dex = archive.read("AndroidManifest.xml"), archive.read("classes.dex")
    for step in range(0, len(dex), 7):
        broken = bytearray(dex)
        broken[step:step + 3] = b"\xff\xff\xff"
        for name, blob in (("cut", dex[:step]), ("flip", bytes(broken))):
            path = tmp_path / f"{name}.apk"
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr("AndroidManifest.xml", manifest[:-(step % 60) or None])
                archive.writestr("classes.dex", blob)
            scan(str(path))


def test_a_code_file_that_loops_is_given_up_on(tmp_path):
    """Thousands of classes that all point at the same big piece of code."""
    big = {"a.b.C": {"go": [("SetPower", LOOKUP)] * 2000}}
    dex = bytearray(make_dex(big))
    count, table = struct.unpack_from("<II", dex, 0x60)
    row = bytes(dex[table:table + 32 * count])
    while len(dex) % 4:
        dex.append(0)
    struct.pack_into("<II", dex, 0x60, 3000, len(dex))
    dex += row * 3000
    reader = Dex(bytes(dex))
    started = time.monotonic()
    reader.find_uses(set(range(len(reader.strings))))
    assert reader.damaged and time.monotonic() - started < 5


def test_archive_limits(tmp_path, monkeypatch):
    inner = make_app(tmp_path / "base.apk", ACME_LAMP)
    for _ in range(5):
        outer = tmp_path / "next.apk"
        with zipfile.ZipFile(outer, "w") as archive:
            archive.write(make_app(tmp_path / "shell.apk", {"com.a.B": {"c": []}}), "shell.apk")
            archive.write(inner, "base.apk")
        inner = str(outer.replace(tmp_path / "base.apk"))
    report = scan(inner)
    assert any("nested too deeply" in s for s in report.skipped)

    app = make_app(tmp_path / "x.apk", ACME_LAMP, files={"big.bin": bytes(50_000)})
    monkeypatch.setattr(appfile, "MAX_FILE", 40_000)
    assert scan(app).skipped == ["big.bin (too large)"]
    monkeypatch.setattr(appfile, "MAX_ENTRIES", 2)
    with pytest.raises(AppFileError, match="too many"):
        scan(app)


def test_an_entry_that_lies_about_its_size(tmp_path):
    for method in (zipfile.ZIP_BZIP2, zipfile.ZIP_DEFLATED):
        path = Path(make_app(tmp_path / "x.apk", ACME_LAMP))
        with zipfile.ZipFile(path, "a", method) as archive:
            archive.writestr("bomb.bin", bytes(60_000_000))
        data = bytearray(path.read_bytes())
        struct.pack_into("<I", data, data.rindex(b"PK\x01\x02") + 24, 10)  # "only 10 bytes"
        path.write_bytes(data)
        tracemalloc.start()
        report = scan(str(path))
        peak = tracemalloc.get_traced_memory()[1]
        tracemalloc.stop()
        assert report.verdict.answer == LIKELY and "bomb.bin" in report.skipped[0]
        assert peak < 20_000_000
        assert ("unusual compression" in report.skipped[0]) == (method == zipfile.ZIP_BZIP2)


def test_many_names_for_one_long_text(tmp_path):
    """A tiny file that would unpack to gigabytes if every string were copied."""
    text = b"A" * 1_000_000 + b"\0"
    head = bytearray(b"dex\n035\0" + bytes(0x70 - 8))
    struct.pack_into("<12I", head, 0x38, 20_000, 0x70, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0)
    at = 0x70 + 4 * 20_000
    with pytest.raises(DexError, match="overlap"):
        Dex(bytes(head) + struct.pack("<I", at) * 20_000 + b"\x01" + text)
    count = 20_000
    start = 28 + 4 * count
    pool = struct.pack("<HHI5I", 1, 28, start + len(text) + 4, count, 0, 0x100, start, 0)
    with pytest.raises(IndexError, match="overlap"):
        _string_pool(pool + bytes(4 * count) + b"\x01\xff\x7f" + text, 0)


def test_many_string_tables_in_a_manifest():
    """Each small part points at the same big table."""
    part = struct.pack("<8I", 1, 32, 4_992, 0, 0, 0, 0, 2)
    started = time.monotonic()
    parse_manifest(struct.pack("<HHI", 3, 8, 8) + part * 3_000)
    assert time.monotonic() - started < 1


def _peak(work):
    tracemalloc.start()
    started = time.monotonic()
    try:
        work()
        return tracemalloc.get_traced_memory()[1], time.monotonic() - started
    finally:
        tracemalloc.stop()


def test_small_code_files_cannot_fill_the_memory():
    # One text handed to thousands of functions, 255 slots at a time.
    dex = bytearray(make_dex({"a.b.C": {"go": [("SetPower", LOOKUP), *[("x", None)] * 30_000]}}))
    text = dex.index(b"\x1a\x00")
    for at in range(text + 10, text + 10 + 4 * 30_000 - 6, 6):
        dex[at:at + 6] = struct.pack("<BBHH", 0x77, 255, 0, 0)
    reader = Dex(bytes(dex))
    uses = {}
    memory, seconds = _peak(lambda: uses.update(reader.find_uses(set(range(len(reader.strings))))))
    assert memory < 5_000_000 and seconds < 3
    assert all(len(u.passed_to) <= 4 for places in uses.values() for u in places)

    # Millions of empty texts.
    count = 1_000_000
    head = bytearray(b"dex\n035\0" + bytes(0x70 - 8))
    struct.pack_into("<12I", head, 0x38, count, 0x70, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0)
    with pytest.raises(DexError, match="overlap"):
        Dex(bytes(head) + struct.pack("<I", 0x70 + 4 * count) * count + bytes(8))


def test_code_and_clue_limits(tmp_path, monkeypatch):
    monkeypatch.setattr("lastswitch.scan.MAX_CODE", 5_000)
    path = make_app(tmp_path / "x.apk", ACME_LAMP, files={
        "classes2.dex": make_dex(ACME_LAMP) + bytes(5_000), "classes3.dex": b"nonsense"})
    report = scan(path)
    assert report.verdict.answer == LIKELY
    assert report.blind_spots == ["classes2.dex (too much code)", "classes3.dex (not a dex file)"]
    clues = Clues()
    scan_text("a.js", "".join(f"urn:a:service:s{n}:1 " for n in range(6_000)).encode(), clues)
    assert len(clues.all()) == 5_000


def test_a_huge_list_of_files_is_not_loaded(tmp_path, monkeypatch):
    monkeypatch.setattr(appfile, "MAX_LIST", 5_000)
    many = tmp_path / "many.apk"
    with zipfile.ZipFile(many, "w") as archive:
        for n in range(200):
            archive.writestr(f"f{n}", b"")
    with pytest.raises(AppFileError, match="too many"):
        scan(str(many))
    outer = make_app(tmp_path / "x.apk", ACME_LAMP, files={"more.apk": many.read_bytes()})
    assert "more.apk" in scan(outer).skipped[0]


def test_long_file_names_do_not_slow_the_scanner(tmp_path):
    names = {("assembly" * 8_000)[:60_000] + str(n): b"" for n in range(20)}
    app = make_app(tmp_path / "x.apk", ACME_LAMP, files=names)
    started = time.monotonic()
    scan(app)
    assert time.monotonic() - started < 2


def test_overlapping_manifest_attributes():
    good = make_manifest("com.a", ("p",))
    element = bytearray(good[-56:])
    struct.pack_into("<HH", element, 16 + 10, 0, 65535)  # attribute size 0, 65535 of them
    started = time.monotonic()
    parse_manifest(good + bytes(element) * 5000)
    assert time.monotonic() - started < 2


@pytest.mark.parametrize("text", [
    'subscribe("' + "/" * 300_000, 'subscribe("' + "a" * 300_000, "udp(" + " " * 300_000, "udp" * 100_000,
    "http://" + "a." * 150_000, "http://%s:80" * 25_000, "urn:" * 75_000, "urn:a:service:" * 20_000,
    "http://{" * 40_000, "ST:" + " " * 300_000, "ST: " * 75_000, "_a._tcp" * 40_000, "'Get" * 75_000])
def test_no_text_makes_the_scanner_crawl(text):
    started = time.monotonic()
    scan_text("a.js", text.encode(), Clues())
    scan_binary("a.so", text.encode(), Clues())
    assert time.monotonic() - started < 3


def test_names_cannot_fake_the_answer(tmp_path, capsys):
    app = make_app(tmp_path / "x.apk", {"a.B": {"c": []}}, "evil\x1b[2J\nAnswer: LIKELY YES")
    assert main(["scan", app]) == 0
    out = capsys.readouterr().out
    assert "\x1b" not in out and "\nAnswer: LIKELY" not in out


def test_command_line_scan(tmp_path, capsys):
    app = make_app(tmp_path / "lamp.apk", ACME_LAMP)
    assert main(["scan", app, "--profile", str(tmp_path / "p.json"), "--json", str(tmp_path / "r.json")]) == 0
    out = capsys.readouterr().out
    assert "LIKELY YES" in out and "a.b.C.go" in out
    profile.load(str(tmp_path / "p.json"))
    assert json.loads((tmp_path / "r.json").read_text())["answer"] == LIKELY
    empty = make_app(tmp_path / "game.apk", {"com.fun.Game": {"play": [("Score", None)]}}, "com.fun.game")
    assert main(["scan", empty, "--profile", str(tmp_path / "none.json")]) == 1
    assert "NOT ENOUGH EVIDENCE" in capsys.readouterr().out
    assert not (tmp_path / "none.json").exists()
