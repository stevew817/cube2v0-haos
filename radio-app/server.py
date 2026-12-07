#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Web page for the Cube Radios app.

The work happens on the host, in /usr/sbin/cube-radio. This server starts
cube2v0-eu-radio-switch@REQUEST.service over D-Bus, and passes on the
status.json that the host writes to the app's data folder. Files go both ways
through the transfer folder there.

AI-assisted: written with Claude Code.
"""

import http.server
import json
import os
import shutil
import subprocess
import time
import urllib.parse

DATA = os.environ.get("CUBE_RADIO_DATA", "/data")
TRANSFER = os.path.join(DATA, "transfer")
UPLOADS = {"firmware": "firmware.gbl", "nvm": "nvm.bin", "zwave": "zwave.bin"}
MAX_UPLOAD = 1024 * 1024  # the factory firmware is 324 KB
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


def fetch_backup(name: str) -> bytes:
    """Have the host copy a backup to the transfer folder, and take it."""
    path = os.path.join(TRANSFER, name)
    host_request(f"export:{name}")
    deadline = time.monotonic() + 15
    while not os.path.exists(path):  # the host moves it there complete
        if time.monotonic() > deadline:
            raise RuntimeError("the hub did not hand over the file")
        time.sleep(0.2)
    try:
        with open(path, "rb") as f:
            return f.read()
    finally:
        os.unlink(path)


def job_request(path: str, body: dict) -> str:
    """The host request for a POST to `path`, or ValueError."""
    if path == "/api/refresh":
        return "status"
    if path == "/api/zwave-backup":
        return "zwave-backup"
    if path == "/api/switch":
        names = {o["name"] for r in read_status()["radios"] for o in r["options"]}
        if body["action"] in ("set", "update") and body["firmware"] in names:
            return f"{body['action']}:{body['firmware']}"
    if path == "/api/zwave-restore":
        names = {b["file"] for b in read_status()["backups"] if b["file"].startswith("zgm130s-")}
        if body["file"] == "upload" or body["file"] in names:
            return f"zwave-restore:{body['file']}"
    if path == "/api/factory" and body["nvm"] in ("hub", "upload", "none"):
        return f"factory:{body['nvm']}"
    raise ValueError(path)


class Handler(http.server.BaseHTTPRequestHandler):
    def reply(self, code: int, body: bytes, ctype: str = "application/json",
              filename: str = "") -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if filename:
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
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
        elif self.path.startswith("/api/backup/"):
            self.send_backup(urllib.parse.unquote(self.path[len("/api/backup/"):]))
        else:
            self.error(404, "Not found")

    def send_backup(self, name: str) -> None:
        try:
            if name not in {b["file"] for b in read_status()["backups"]}:
                self.error(404, "No such backup")
                return
            data = fetch_backup(name)
        except (OSError, ValueError, KeyError, RuntimeError, subprocess.TimeoutExpired) as e:
            self.error(502, f"The backup could not be fetched: {e}")
            return
        print(f"downloaded {name}")
        self.reply(200, data, "application/octet-stream", name)

    def save_upload(self, name: str) -> None:
        size = int(self.headers.get("Content-Length") or 0)
        if not 0 < size <= MAX_UPLOAD:
            self.close_connection = True  # the body is left unread
            self.error(413, "That file is empty or too big to be the right one.")
            return
        data = self.rfile.read(size)
        os.makedirs(TRANSFER, mode=0o700, exist_ok=True)
        with open(os.path.join(TRANSFER, name), "wb") as f:
            f.write(data)
        self.reply(200, b"{}")

    def do_POST(self) -> None:
        if not self.allowed():
            return
        # A form on another site can't send either content type.
        upload = UPLOADS.get(self.path.removeprefix("/api/upload/"))
        if upload and self.headers.get("Content-Type") == "application/octet-stream":
            self.save_upload(upload)
            return
        if self.headers.get("Content-Type") != "application/json":
            self.error(415, "Expected JSON")
            return
        try:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
            request = job_request(self.path, body)
        except (OSError, ValueError, KeyError, TypeError):
            self.error(400, "Bad request")
            return
        if request != "status":
            print(f"requesting {request}")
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
    shutil.rmtree(TRANSFER, ignore_errors=True)  # left over from an interrupted transfer
    http.server.ThreadingHTTPServer(("", 8099), Handler).serve_forever()
