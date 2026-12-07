#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Web page for the Cube Radios app.

The work happens on the host, in /usr/sbin/cube-radio. This server starts
cube2v0-eu-radio-switch@REQUEST.service over D-Bus, and passes on the
status.json that the host writes to the app's data folder.

AI-assisted: written with Claude Code.
"""

import http.server
import json
import os
import subprocess

DATA = os.environ.get("CUBE_RADIO_DATA", "/data")
PAGE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "index.html")
INGRESS = {"172.30.32.2", *os.environ.get("CUBE_RADIO_ALLOW", "").split()}


def host_request(request: str) -> None:
    """Start the host's unit for `request`. Doesn't wait for it to finish."""
    unit = f"cube2v0-eu-radio-switch@{request}.service"
    p = subprocess.run(
        ["dbus-send", "--system", "--print-reply", "--dest=org.freedesktop.systemd1",
         "/org/freedesktop/systemd1", "org.freedesktop.systemd1.Manager.StartUnit",
         f"string:{unit}", "string:replace"],
        capture_output=True, text=True, timeout=30)
    if p.returncode:
        raise RuntimeError(p.stderr.strip() or "dbus-send failed")


def read_status() -> dict:
    with open(os.path.join(DATA, "status.json"), encoding="utf-8") as f:
        return json.load(f)


class Handler(http.server.BaseHTTPRequestHandler):
    def reply(self, code: int, body: bytes, ctype: str = "application/json") -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def error(self, code: int, message: str) -> None:
        self.reply(code, json.dumps({"error": message}).encode())

    def allowed(self) -> bool:
        # Home Assistant has checked the login on requests that come from here.
        if self.client_address[0] in INGRESS:
            return True
        self.error(403, "Open this page through Home Assistant.")
        return False

    def do_GET(self) -> None:
        if not self.allowed():
            return
        if self.path == "/":
            with open(PAGE, "rb") as f:
                self.reply(200, f.read(), "text/html; charset=utf-8")
        elif self.path == "/api/status":
            try:
                self.reply(200, json.dumps(read_status()).encode())
            except (OSError, ValueError):
                self.error(503, "No answer from the hub yet.")
        else:
            self.error(404, "Not found")

    def do_POST(self) -> None:
        if not self.allowed():
            return
        # A form on another site can't send this content type.
        if self.headers.get("Content-Type") != "application/json":
            self.error(415, "Expected JSON")
            return
        try:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
            if self.path == "/api/refresh":
                request = "status"
            elif self.path == "/api/switch":
                names = {o["name"] for r in read_status()["radios"] for o in r["options"]}
                if body["action"] not in ("set", "update") or body["firmware"] not in names:
                    raise ValueError
                request = f"{body['action']}:{body['firmware']}"
                print(f"requesting {request}")
            else:
                self.error(404, "Not found")
                return
        except (OSError, ValueError, KeyError, TypeError):
            self.error(400, "Bad request")
            return
        try:
            host_request(request)
        except (OSError, RuntimeError, subprocess.TimeoutExpired) as e:
            print(f"error: {request}: {e}")
            self.error(502, f"The hub didn't accept the request: {e}")
            return
        self.reply(202, b"{}")

    def log_message(self, *args) -> None:
        pass


if __name__ == "__main__":
    http.server.ThreadingHTTPServer(("", 8099), Handler).serve_forever()
