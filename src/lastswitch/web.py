"""A tiny local web page with on/off buttons. No scripts, no outside files.

It listens on this computer only. Every button carries a secret made at start-up and
the Host header is checked, so another website open in the same browser cannot press them.
"""

from __future__ import annotations

import secrets
import sys
import threading
from collections.abc import Callable
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs

from .control import Device, DeviceError, set_power, together

_PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light dark">
<title>My devices</title>
<style>
:root {{ color-scheme: light dark; font: 1.125rem/1.5 system-ui, sans-serif; }}
body {{ max-width: 34rem; margin: 2rem auto; padding: 0 1rem; }}
ul {{ list-style: none; padding: 0; }}
li {{ border: 1px solid GrayText; border-radius: .75rem; padding: 1rem; margin: 1rem 0; }}
h2 {{ margin: 0; font-size: 1.25rem; overflow-wrap: anywhere; }}
p {{ margin: .25rem 0 .75rem; }}
button {{ font: inherit; padding: .5rem 1.25rem; margin-right: .5rem; cursor: pointer; }}
:focus-visible {{ outline: 3px solid; outline-offset: 3px; }}
</style>
</head>
<body>
<h1>My devices</h1>
<p role="status">{message}</p>
<ul>{devices}</ul>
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


class LocalPage:
    def __init__(self, finder: Callable[[], list[Device]], port: int = 8770):
        self._finder = finder
        self._lock = threading.Lock()  # small devices cope badly with several requests at once
        self.token = secrets.token_urlsafe(24)
        self.message = ""
        self.devices: list[Device] = []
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
                self.message = "" if self.devices else "No devices found. Is it plugged in and on this Wi-Fi?"
            except (DeviceError, ValueError, OSError) as err:
                self.message = str(err)

    def switch(self, address: str, on: bool) -> None:
        with self._lock:
            device = next((d for d in self.devices if d.address == address), None)
            if device is None:
                self.message = "That device is no longer listed. Search again."
                return
            try:
                self.message = set_power(device, on)
            except DeviceError as err:
                self.message = str(err)

    def html(self) -> str:
        rows = []
        with self._lock:
            for device, state in zip(self.devices, together(_state, self.devices), strict=True):
                state = state or "Not answering"
                rows.append(
                    f"<li><h2>{escape(device.name)}</h2><p>{escape(state)}</p>"
                    '<form method="post" action="/switch">'
                    f'<input type="hidden" name="token" value="{self.token}">'
                    f'<input type="hidden" name="address" value="{escape(device.address)}">'
                    f'<button name="power" value="on" aria-label="Turn on {escape(device.name)}">Turn on</button>'
                    f'<button name="power" value="off" aria-label="Turn off {escape(device.name)}">Turn off'
                    "</button></form></li>")
            return _PAGE.format(message=escape(self.message), devices="".join(rows), token=self.token)


class _Handler(BaseHTTPRequestHandler):
    owner: LocalPage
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
        form = {k: v[0] for k, v in parse_qs(self.rfile.read(size).decode("utf-8", "replace")).items()}
        if not secrets.compare_digest(
                form.get("token", "").encode(), self.owner.token.encode()):
            return self._send(403, "Not allowed. Open the page again.")
        if self.path == "/search":
            self.owner.search()
        elif self.path == "/switch" and form.get("power") in ("on", "off"):
            self.owner.switch(form.get("address", ""), form["power"] == "on")
        else:
            return self._send(404, "Not found")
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
