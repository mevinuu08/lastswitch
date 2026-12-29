import json
import struct
import time
import zipfile

import pytest
from fakeapp import ACME_LAMP, LOOKUP, make_app, make_dex

from device_reviver import profile
from device_reviver.appfile import AppFileError
from device_reviver.cli import main
from device_reviver.dex import Dex
from device_reviver.scan import scan
from device_reviver.verdict import CLOUD, LIKELY, LOCKED, UNKNOWN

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
    assert made["search"] == ["urn:acme-home:service:lamp:2"]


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


def test_tv_casting_is_not_a_device_of_this_maker(tmp_path):
    app = {"com.acme.Cast": {"go": [
        ("M-SEARCH * HTTP/1.1", None), ("_googlecast._tcp", None),
        ("urn:schemas-upnp-org:service:AVTransport:1", None),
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
