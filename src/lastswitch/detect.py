"""Find clues about how an app talks to its device.

Every clue keeps its source (file, class, method) so a person can check it.
This module only collects; `verdict.py` decides what the clues add up to.
"""

from __future__ import annotations

import ipaddress
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from functools import lru_cache

from .dex import Dex, Use

# --- who wrote the code a clue was found in -----------------------------------

_LIBRARIES = tuple("""android androidx kotlin kotlinx java javax dalvik com.google com.android
com.facebook com.amazonaws com.amazon com.squareup okhttp3 okio retrofit2 io.reactivex rx dagger
org.apache org.json org.eclipse org.bouncycastle org.spongycastle org.slf4j org.jetbrains
org.chromium org.cybergarage org.fourthline org.teleal org.jupnp org.droidupnp com.crashlytics
io.fabric com.bugsnag io.sentry com.adjust com.appsflyer com.amplitude com.mixpanel com.segment
com.braze com.onesignal com.airbnb com.bumptech com.microsoft com.adobe com.unity3d com.swmansion
io.netty io.grpc no.nordicsemi com.polidea ch.qos net.sqlcipher org.apache.cordova com.reactnative
javax.jmdns org.java_websocket org.webrtc com.tencent com.alibaba com.aliyun io.flutter
io.realm org.koin org.greenrobot com.fasterxml com.nimbusds org.jivesoftware org.igniterealtime
com.stripe com.paypal com.braintreepayments com.bytedance com.applovin com.ironsource com.vungle
com.connectsdk com.mopub com.chartboost com.inmobi org.conscrypt org.jaudiotagger com.zhihu""".split())

UPNP_STACKS = ("org.cybergarage.", "org.fourthline.cling.", "org.teleal.cling.", "org.jupnp.",
               "org.droidupnp.")

IOT_CLOUDS = {
    "com.amazonaws.services.iot": "Amazon IoT cloud",
    "com.amazonaws.mobileconnectors.iot": "Amazon IoT cloud",
    "com.amplifyframework.pubsub": "Amazon IoT cloud",
    "com.tuya.smart": "Tuya cloud",
    "com.thingclips": "Tuya cloud",
    "com.aylanetworks": "Ayla cloud",
    "com.microsoft.azure.sdk.iot": "Microsoft Azure IoT cloud",
    "com.aliyun.alink": "Alibaba IoT cloud",
    "com.aliyun.iot": "Alibaba IoT cloud",
    "com.gizwits": "Gizwits cloud",
}


@lru_cache(100_000)
def is_library(cls: str) -> bool:
    return any(cls == p or cls.startswith(p + ".") for p in _LIBRARIES)


# --- clue patterns --------------------------------------------------------------

URN = re.compile(r"urn:([A-Za-z0-9.-]+):(service|device):([A-Za-z0-9_.-]+)(?::(\d+))?")
MDNS = re.compile(r"(?<![\w-])_([a-z0-9][a-z0-9-]{0,30})\._(tcp|udp)(?![\w-])", re.I)
SEARCH_TARGET = re.compile(r"(?<![A-Za-z])ST:\s*([^\s\"'\\%]+)")
# http://%s:8090/info, ws://{ip}:80, http://192.168.1.1/setup
LOCAL_URL = re.compile(
    r"(?P<scheme>https?|wss?|coaps?|tcp|udp)://"
    r"(?P<host>%(?:\d\$)?s|\{\w*\}|\$\{\w+\}|(?:10|127|192\.168|172\.(?:1[6-9]|2\d|3[01]))[\d.]+)"
    r"(?::(?P<port>\d{2,5}|%(?:\d\$)?[ds]|\{\w*\}))?"
    r"(?P<path>/[\w./%{}?=&$-]*)?")
URL_HOST = re.compile(r"(?:https?|wss?|mqtts?|ssl|tcp)://([A-Za-z0-9.-]+\.[A-Za-z]{2,24})(?=[:/?\"'\s]|$)")
DEVICE_PATH = re.compile(r"^/?(?:upnp/[\w/.-]+|(?:[\w-]+/)*[\w-]+\.(?:xml|cgi))$")
TOPIC = re.compile(r"^\$?[\w%+#{}$.-]+(?:/[\w%+#{}$.-]+)+/?$|^\$aws/")
UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)
CRYPTO = re.compile(r"^(?:AES|DES|DESede|Blowfish|RC4|ARCFOUR|ChaCha20|RSA|HmacSHA\d+|HmacMD5)(?:/[\w/-]+)?$",
                    re.I)
KEYWORD = re.compile(r"^(?:m_?)?(?:local|device|dev|shared|pairing|pair|encrypt(?:ion)?|psk)"
                     r"[_-]?(?:key|secret|token|passcode|password|pin)$", re.I)
VERB = re.compile(r"^(?:Get|Set|Turn|Toggle|Switch|Start|Stop|Open|Close|Change|Update|Create|Delete|Add"
                  r"|Remove|Play|Pause|Reset)[A-Z][A-Za-z0-9]{2,40}$")
UDP_JS = re.compile(
    r"(?i)udp\w{0,20}\(\s{0,20}[\"'](?:255\.255\.255\.255|\d{1,3}\.\d{1,3}\.\d{1,3}\.255)"
    r"[\"']\s{0,20},\s{0,20}(\d{2,5})")
QUOTED_VERB = re.compile(r"([\"'])((?:Get|Set)[A-Z][A-Za-z0-9]{2,40})\1")
QUOTED_TOPIC = re.compile(r"(?:subscribe|publish)\w{0,12}\(\s{0,20}"
                          r"[\"']([\w%+#{}$-]{0,100}/[\w%+#{}$/-]{1,200})[\"']")
QUOTED_KEY = re.compile(r"[\"'.]((?:local|device|shared|pairing)[_-]?(?:key|secret|token))\b", re.I)

# UPnP words that belong to TVs, printers and routers in general, not to one maker.
STANDARD_VENDORS = {"schemas-upnp-org", "schemas-wifialliance-org", "schemas-microsoft-com",
                    "schemas-dlna-org", "dial-multiscreen-org", "www.w3.org", "microsoft.com",
                    "av-openhome-org", "lge-com", "samsung.com", "schemas-samsung-com", "schemas-sony-com"}
STANDARD_TARGETS = {"roku:ecp"}  # many video apps can send to a Roku
STANDARD_MDNS = {"services", "http", "https", "googlecast", "airplay", "raop", "spotify-connect",
                 "ipp", "ipps", "printer", "pdl-datastream", "scanner", "uscan", "smb", "ftp", "ssh",
                 "workstation", "amzn-wplay", "androidtvremote", "androidtvremote2", "fb", "adb",
                 "adb-tls-connect", "adb-tls-pairing", "dns-sd", "sip", "xmpp-client", "sftp-ssh",
                 "hap", "matter", "matterc", "matterd", "mqtt", "coap", "dartobservatory",
                 "dartvmservice", "dart", "dacp", "daap", "touch-able"}
_SIG_UUID = "-0000-1000-8000-00805f9b34fb"

# Web addresses that say nothing about controlling a device.
_BORING = re.compile(
    r"(?:^|\.)(?:w3\.org|xml\.org|xmlsoap\.org|xmlpull\.org|apache\.org|json-schema\.org|ietf\.org|"
    r"google\.\w+|googleapis\.com|gstatic\.com|googlesyndication\.com|googleadservices\.com|"
    r"googletagmanager\.com|google-analytics\.com|doubleclick\.net|goo\.gl|android\.com|"
    r"app-measurement\.com|firebase\w*\.\w+|crashlytics\.com|facebook\.com|fb\.\w+|twitter\.com|"
    r"instagram\.com|linkedin\.com|youtube\.com|github\.\w+|githubusercontent\.com|stackoverflow\.com|"
    r"wikipedia\.org|wikimedia\.org|mozilla\.org|jquery\.\w+|reactjs\.org|fb\.me|npmjs\.\w+|"
    r"adobe\.com|openssl\.org|bouncycastle\.org|slf4j\.org|qos\.ch|jetbrains\.com|kotlinlang\.org|"
    r"swmansion\.com|yahoo\.com|live\.com|paypal\.com|apple\.com|microsoft\.com|example\.\w+|"
    r"schema\.org|purl\.org|opensource\.org|gnu\.org|creativecommons\.org|branch\.io|app\.link|"
    r"amplitude\.com|mixpanel\.com|sentry\.io|appsflyer\.com|adjust\.\w+|bugsnag\.com|"
    r"unicode\.org|oracle\.com|java\.com|sun\.com|polymer-project\.org|webcomponents\.org|"
    r"jsperf\.com|angularjs\.org|cordova\.io|phonegap\.com|bluetooth\.com)$", re.I)

_PREFILTER = re.compile(r"urn:|\._(?:tcp|udp)|239\.255|M-SEARCH|ssdp:|ST:|\.(?:xml|cgi)$")
_WORD = re.compile("|".join(f"(?{'i' if p.flags & re.I else ''}:{p.pattern})"
                            for p in (VERB, CRYPTO, KEYWORD, UUID)))


@dataclass
class Clue:
    kind: str
    value: str
    library: bool = False             # only ever seen inside a known third-party library
    detail: dict = field(default_factory=dict)
    places: list[dict] = field(default_factory=list)  # the best few, for people to read
    # Outer names of every class of the maker's own code where it was seen, for the rules.
    classes: set[str] = field(default_factory=set)


MAX_PLACES = 8
MAX_CLUES = 5000  # of one kind


class Clues:
    def __init__(self) -> None:
        self._all: dict[tuple[str, str], Clue] = {}
        self._count: Counter[str] = Counter()

    def add(self, kind: str, value: str, place: dict, **detail) -> None:
        clue = self._all.get((kind, value))
        if clue is None:
            if self._count[kind] >= MAX_CLUES:
                return
            self._count[kind] += 1
            clue = self._all[kind, value] = Clue(kind, value, library=True)
        clue.detail.update({k: v for k, v in detail.items() if v is not None})
        if not place.get("library"):
            clue.library = False
            if place.get("class"):
                clue.classes.add(place["class"].split("$")[0])
        # Best evidence first: the maker's own program code, then its pages, then libraries.
        clue.places.append(place)
        clue.places.sort(key=lambda p: (bool(p.get("library")), "class" not in p, p["file"],
                                        p.get("class") or "", p.get("method") or ""))
        del clue.places[MAX_PLACES * 4:]

    def merge(self, other: Clues) -> None:
        for key, clue in other._all.items():
            for place in clue.places:
                self.add(*key, place, **clue.detail)
            if key in self._all:
                self._all[key].classes |= clue.classes

    def of(self, *kinds: str, library: bool = False) -> list[Clue]:
        """In a fixed order, so the same app always gets the same report."""
        return sorted((c for c in self._all.values() if c.kind in kinds and (library or not c.library)),
                      key=lambda c: (-len(c.places), c.value))

    def all(self) -> list[Clue]:
        return sorted(self._all.values(), key=lambda c: (c.library, c.kind, c.value))


# --- code files -------------------------------------------------------------------

def scan_dex(path: str, dex: Dex, clues: Clues) -> None:
    strings = dex.strings
    names = dex.class_names()
    for prefix, label in IOT_CLOUDS.items():
        hit = next((n for n in names if n.startswith(prefix + ".")), None)
        if hit:
            clues.add("iot_cloud", label, {"file": path, "class": hit})
    for prefix in UPNP_STACKS:
        hit = next((n for n in names if n.startswith(prefix)), None)
        if hit:
            clues.add("upnp_library", prefix.rstrip("."), {"file": path, "class": hit})
    flutter = next((n for n in names if n.startswith("io.flutter.embedding.")), None)
    if flutter:
        clues.add("framework", "Flutter", {"file": path, "class": flutter})

    wanted = {i for i, text in enumerate(strings) if len(text) < 4000 and _interesting(text)}
    uses = dex.find_uses(wanted)
    called = _command_functions(dex, uses)
    for index in wanted:
        text = strings[index]
        places = [_place(path, use) for use in uses.get(index, ())]
        if not places:  # present in the file but not used by code we could follow
            places = [{"file": path}]
        for place in places:
            _classify(text, place, called, clues)


def _place(path: str, use: Use) -> dict:
    place = {"file": path, "class": use.cls, "method": use.method}
    if use.passed_to:
        place["passed_to"] = use.passed_to[:4]
    if is_library(use.cls):
        place["library"] = True
    return place


def _interesting(text: str) -> bool:
    return "/" in text or bool(_WORD.match(text) or _PREFILTER.search(text))


def _command_functions(dex: Dex, uses: dict[int, list[Use]]) -> set[str]:
    """Functions that look up a device command by name.

    Usually called getAction. In scrambled apps the name is lost, but the shape is
    not: one text in, one object out, and it is handed many "SetThis"/"GetThat" words.
    """
    seen: dict[str, set[str]] = defaultdict(set)
    for index, places in uses.items():
        word = dex.strings[index]
        if VERB.match(word):
            for use in places:
                for target in use.passed_to:
                    if target in dex.lookups:
                        seen[target].add(word)
    return {t for t, words in seen.items()
            if t.endswith(".getAction") or
            (not is_library(t) and len(words) >= 4
             and any(w.startswith("Get") for w in words)
             and any(w.startswith("Set") for w in words))}


def _classify(text: str, place: dict, called: set[str], clues: Clues) -> None:
    passed = place.get("passed_to", [])
    network_text(text, place, clues)
    if VERB.match(text):
        if any(t in called for t in passed):
            clues.add("command", text, place, confirmed=True)
        elif text.startswith(("Get", "Set")):
            clues.add("command", text, place)
    if CRYPTO.match(text) and any(t.startswith("javax.crypto.") for t in passed):
        clues.add("encryption", text, place)
    if KEYWORD.match(text) and place.get("class"):
        clues.add("key_word", text, place)
    if UUID.match(text) and any("UUID" in t or "ParcelUuid" in t for t in passed):
        low = text.lower()
        clues.add("bluetooth_id", low, place, standard=low.endswith(_SIG_UUID))
    if DEVICE_PATH.match(text) and place.get("class"):
        clues.add("device_path", text, place)
    if TOPIC.match(text) and any(re.search(r"\.(?:subscribe|publish)\w*$", t, re.I) for t in passed):
        clues.add("mqtt_topic", text, place)


def network_text(text: str, place: dict, clues: Clues) -> None:
    """Patterns distinctive enough to trust anywhere: code, web pages, native files."""
    # Plain substring checks first: they are far quicker than the patterns on big files.
    if "urn:" in text:
        for vendor, kind, name, version in URN.findall(text):
            if vendor.lower() not in ("ietf", "oasis", "x-cast", "mpeg", "uuid"):
                clues.add(f"upnp_{kind}",
                          f"urn:{vendor}:{kind}:{name}" + (f":{version}" if version else ""),
                          place, standard=vendor.lower() in STANDARD_VENDORS)
    if "._tcp" in text or "._udp" in text:
        for name, proto in MDNS.findall(text):
            clues.add("mdns", f"_{name.lower()}._{proto.lower()}", place,
                      standard=name.lower() in STANDARD_MDNS)
    if "239.255.255.250" in text or "M-SEARCH" in text or "ssdp:discover" in text:
        clues.add("ssdp", "SSDP network search", place)
    if "ST:" in text:
        for target in SEARCH_TARGET.findall(text):
            named = ":" in target and not target.startswith(("urn:", "ssdp:", "upnp:", "http"))
            if named or "_" in target:
                clues.add("ssdp_target", target, place, standard=target.lower() in STANDARD_TARGETS)
    if "://" not in text:
        return
    for m in LOCAL_URL.finditer(text):
        # "https://%s/%s" is a template for any website. Only a plain address with a port,
        # or a private address, points at something in the home.
        host, port, tail = m["host"], m["port"], m["path"] or ""
        private = host[0].isdigit()
        if private and not _is_private(host):
            continue
        if private or (m["scheme"] in ("http", "ws", "coap", "udp", "tcp") and port):
            clues.add("local_url", m.group(0), place, port=port if port and port.isdigit() else None,
                      path=tail if len(tail) > 1 else None, fixed_address=private,
                      loopback=host.startswith("127."))
    for host in URL_HOST.findall(text):
        if not _BORING.search(host):
            clues.add("cloud_host", host.lower(), place)


def _is_private(host: str) -> bool:
    try:
        address = ipaddress.ip_address(host.rstrip("."))
    except ValueError:
        return False
    return address.is_private and host != "127.0.0.1"


# --- everything else --------------------------------------------------------------

_BINARY_HINT = re.compile(rb"urn:|\._tcp|\._udp|239\.255\.255\.250|M-SEARCH|ssdp:discover|://")
_UNPRINTABLE = re.compile(rb"[^\x20-\x7e]")


def scan_text(path: str, data: bytes, clues: Clues) -> None:
    """Web pages and scripts packed in the app."""
    text = data.decode("utf-8", "replace")
    place = {"file": path}
    network_text(text, place, clues)
    # Again plain checks first: most files have none of these.
    words = {m.group(2) for m in QUOTED_VERB.finditer(text)} if "Get" in text and "Set" in text else set()
    for word in words:
        # In a script, only a matching Get/Set pair is telling enough.
        if ("Set" + word[3:]) in words and ("Get" + word[3:]) in words:
            clues.add("command", word, place)
    if ".255" in text:
        for port in UDP_JS.findall(text):
            clues.add("udp_broadcast", f"UDP port {port}", place, port=port)
    if "subscribe" in text or "publish" in text:
        for topic in QUOTED_TOPIC.findall(text):
            clues.add("mqtt_topic", topic, place)
    for word in QUOTED_KEY.findall(text):
        clues.add("key_word", word, place)


def scan_binary(path: str, data: bytes, clues: Clues) -> None:
    """Native libraries and unknown files: look only at the text around a hint."""
    done = 0
    for hint in _BINARY_HINT.finditer(data):
        if hint.start() < done:
            continue
        before = data[max(done, hint.start() - 500):hint.start()]
        start = hint.start() - len(_UNPRINTABLE.split(before)[-1])
        stop = _UNPRINTABLE.search(data, hint.end(), hint.end() + 1500)
        done = stop.start() if stop else min(len(data), hint.end() + 1500)
        network_text(data[start:done].decode("ascii", "replace"), {"file": path}, clues)
