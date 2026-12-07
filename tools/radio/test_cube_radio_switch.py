#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Offline tests for /usr/sbin/cube-radio, /usr/libexec/cube2v0-eu-apps and the
radio app's server.

The scripts run under BusyBox ash, as on the hub, against a scratch root and stand-ins
for docker, systemctl and fuser. Needs busybox and jq.

AI-assisted: written with Claude Code.
"""

import fcntl
import hashlib
import http.client
import importlib.util
import json
import os
import pathlib
import shutil
import subprocess
import tempfile
import threading
import unittest

REPO = pathlib.Path(__file__).resolve().parents[2]
ROOTFS = REPO / "haos-overlay/buildroot-external/board/cube-2v0-eu/rootfs-overlay"
MG12 = "usb-Silicon_Labs_CP2102N_USB_to_UART_Bridge_Controller_x-if00-port0"

# `docker run ... cube_radio.py CMD`: $T/now is the protocol on the chip, and
# $T/after what it becomes when flashed. $T/fail names a CMD that fails.
DOCKER = r"""#!/bin/sh
case "$1" in inspect) echo /app_core_zha; exit ;; run) ;; *) exit 0 ;; esac
while [ "$1" != /w/cube_radio.py ]; do shift; done
shift
echo "$*" >> "$T/calls"
[ "$(cat "$T/fail" 2>/dev/null)" = "$1" ] && { echo "error: broken" >&2; exit 1; }
case "$1" in
    detect) echo "[{\"detected\": {\"protocol\": \"$(cat "$T/now")\"}}]" ;;
    nvm-backup) echo backup > "$T/root/mnt/overlay/cube2v0-eu/radio-backup/${3#/backup/}" ;;
    flash) ls "$T/root/run/cube2v0-eu/switch-work" > "$T/work"; echo "    protocol: $(cat "$T/now") @ 1 baud"; echo "   50%  block 1/2"
           cp "$T/root/mnt/data/supervisor/apps/data/local_cube_radio/status.json" "$T/seen" 2>/dev/null
           echo "    protocol: $(cat "$T/after") @ 1 baud" ;;
esac
"""


class SwitchTest(unittest.TestCase):
    def setUp(self):
        self.t = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.t)
        self.root = self.t / "root"
        radio = self.root / "usr/lib/cube2v0-eu/radio"
        (radio / "switch").mkdir(parents=True)
        shutil.copy(ROOTFS / "usr/lib/cube2v0-eu/radio/catalog", radio)
        for f in ("efr32mg12.gbl", "efr32bg22.gbl", "switch/efr32mg12-thread.gbl",
                  "switch/efr32mg12-zigbee-update.gbl"):
            (radio / f).touch()
        (self.root / "dev/serial/by-id").mkdir(parents=True)
        (self.root / "dev/ttyS0").touch()
        (self.root / "dev/ttyS1").touch()
        (self.root / "dev/serial/by-id" / MG12).touch()
        self.app = self.root / "mnt/data/supervisor/apps/data/local_cube_radio"
        self.app.mkdir(parents=True)
        self.run_dir = self.root / "run/cube2v0-eu"
        self.run_dir.mkdir(parents=True)
        (self.run_dir / "radios").write_text(
            "efr32bg22 /dev/ttyS0 hci-rcp x\nefr32mg12 /dev/ttyUSB0 ezsp none\n")
        self.bin = self.t / "bin"
        self.bin.mkdir()
        self.stub("docker", DOCKER)
        self.stub("systemctl", '#!/bin/sh\necho "systemctl $*" >> "$T/calls"\n')
        self.stub("fuser", "#!/bin/sh\n")
        self.chip("ezsp", "spinel")

    def stub(self, name, text):
        (self.bin / name).write_text(text)
        (self.bin / name).chmod(0o755)

    def chip(self, now, after):
        (self.t / "now").write_text(now)
        (self.t / "after").write_text(after)

    def cube(self, *args, stdin=""):
        env = {"PATH": f"{self.bin}:{os.environ['PATH']}", "T": str(self.t),
               "CUBE_RADIO_ROOT": str(self.root)}
        return subprocess.run(["busybox", "sh", str(ROOTFS / "usr/sbin/cube-radio"), *args],
                              env=env, input=stdin, capture_output=True, text=True, timeout=30)

    def calls(self):
        p = self.t / "calls"
        return p.read_text() if p.exists() else ""

    def status(self):
        return json.loads((self.app / "status.json").read_text())

    def test_status(self):
        self.assertEqual(self.cube("service", "status").returncode, 0)
        s = self.status()
        current = {o["name"]: o["current"] for r in s["radios"] for o in r["options"]}
        self.assertEqual(current, {"zigbee": True, "thread": False, "bluetooth": True})
        self.assertIsNone(s["job"])
        self.assertIn("* zigbee", self.cube().stdout)

    def test_status_without_probe_results(self):
        (self.run_dir / "radios").unlink()
        self.assertEqual(self.cube("service", "status").returncode, 0)
        self.assertEqual({r["firmware"] for r in self.status()["radios"]}, {"unknown"})

    def test_set(self):
        p = self.cube("service", "set:thread")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("flash efr32mg12 /w/switch/efr32mg12-thread.gbl --yes", self.calls())
        self.assertNotIn("nvm-backup", self.calls())
        self.assertTrue(self.calls().endswith("systemctl restart cube2v0-eu-radios.service\n"))
        self.assertEqual(self.status()["job"]["state"], "done")
        self.assertEqual(json.loads((self.t / "seen").read_text())["job"]["state"], "running")

    def test_update_keeps_the_network(self):
        self.chip("ezsp", "ezsp")
        self.assertEqual(self.cube("update", "zigbee", "--yes").returncode, 0)
        self.assertIn("/w/switch/efr32mg12-zigbee-update.gbl", self.calls())

    def refused(self, request, words):
        self.assertEqual(self.cube("service", request).returncode, 1)
        self.assertNotIn("flash", self.calls())
        self.assertEqual(self.status()["job"]["state"], "failed")
        self.assertIn(words, self.status()["job"]["message"])

    def test_set_refuses_the_running_firmware(self):
        self.refused("set:zigbee", "already runs")

    def test_update_refuses_other_firmware(self):
        self.chip("spinel", "ezsp")
        self.refused("update:zigbee", "found: spinel")

    def test_busy_port(self):
        (self.root / "proc/77").mkdir(parents=True)
        (self.root / "proc/77/cgroup").write_text(f"0::/docker-{'a' * 64}.scope\n")
        self.stub("fuser", "#!/bin/sh\necho 77\n")
        self.refused("set:thread", "in use by app_core_zha. Stop that app")

    def test_stock_is_backed_up_once(self):
        self.chip("futurehome", "spinel")
        self.assertEqual(self.cube("service", "set:thread").returncode, 0)
        self.assertLess(self.calls().index("nvm-backup"), self.calls().index("flash"))
        (self.t / "calls").unlink()
        self.assertEqual(self.cube("service", "set:thread").returncode, 0)
        self.assertNotIn("nvm-backup", self.calls())

    def test_failed_backup_stops_the_switch(self):
        self.chip("futurehome", "spinel")
        (self.t / "fail").write_text("nvm-backup")
        self.refused("set:thread", "--no-backup")
        self.assertEqual(self.cube("set", "thread", "--yes", "--no-backup").returncode, 0)

    def test_silent_chip_can_be_written(self):
        (self.t / "fail").write_text("detect")
        self.assertEqual(self.cube("service", "set:thread").returncode, 0)

    def test_failed_flash_brings_bluetooth_back(self):
        self.chip("bgapi-dfu", "hci")
        (self.t / "fail").write_text("flash")
        self.assertEqual(self.cube("service", "set:bluetooth").returncode, 1)
        self.assertIn("systemctl stop cube2v0-eu-hci-uart@ttyS0.service", self.calls())
        self.assertTrue(self.calls().endswith("systemctl restart cube2v0-eu-radios.service\n"))
        self.assertEqual(self.status()["job"]["state"], "failed")

    def test_wrong_firmware_afterwards(self):
        self.chip("ezsp", "futurehome-bootloader")
        self.assertEqual(self.cube("service", "set:thread").returncode, 1)
        self.assertIn("futurehome-bootloader", self.status()["job"]["message"])

    def test_one_job_at_a_time(self):
        with open(self.run_dir / "switch.lock", "w") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            self.assertEqual(self.cube("service", "set:thread").returncode, 1)
        self.assertEqual(self.calls(), "")

    def test_killed_job_is_not_shown_as_running(self):
        (self.run_dir / "switch-job.json").write_text('{"state": "running", "message": "x"}')
        self.cube("service", "status")
        self.assertEqual(self.status()["job"]["state"], "failed")

    def test_bad_requests_and_no_confirmation(self):
        for request in ("set:", "set:nope", "set:../x", "reboot", "set:zigbee;id"):
            self.assertNotEqual(self.cube("service", request).returncode, 0, request)
        self.assertEqual(self.cube("set", "thread", stdin="no\n").returncode, 1)
        self.assertEqual(self.calls(), "")


    # Factory firmware and backups

    def factory_files(self, nvm=b"\x01\x00\x9a\xb2" + bytes(2044)):
        """A known factory firmware and an NVM backup, uploaded through the app."""
        transfer = self.app / "transfer"
        transfer.mkdir(exist_ok=True)
        (transfer / "firmware.gbl").write_bytes(b"factory")
        (transfer / "nvm.bin").write_bytes(nvm * 18)
        (self.root / "usr/lib/cube2v0-eu/radio/factory-firmware").write_text(
            f"# comment\n{hashlib.sha256(b'factory').hexdigest()} 9.9\n")
        self.chip("ezsp", "futurehome")
        return transfer

    def test_factory_with_uploaded_network(self):
        transfer = self.factory_files()
        pending = self.root / "mnt/overlay/cube2v0-eu/radio-firstboot-pending"
        pending.mkdir(parents=True)
        self.assertEqual(self.cube("service", "factory:upload").returncode, 0)
        self.assertIn("flash efr32mg12 /work/firmware.gbl --nvm3 /work/nvm.bin --yes", self.calls())
        self.assertEqual((self.t / "work").read_text().split(), ["firmware.gbl", "nvm.bin"])
        self.assertEqual(self.status()["job"]["state"], "done")
        self.assertEqual(list(transfer.iterdir()), [])
        self.assertFalse((self.run_dir / "switch-work").exists())
        self.assertTrue((pending / "efr32mg12.done").exists())

    def test_factory_without_network(self):
        self.factory_files()
        self.assertEqual(self.cube("service", "factory:none").returncode, 0)
        self.assertIn("flash efr32mg12 /work/firmware.gbl --yes", self.calls())

    def test_factory_refuses_unknown_firmware(self):
        (self.factory_files() / "firmware.gbl").write_bytes(b"other")
        self.refused("factory:none", "not a factory firmware file")

    def test_factory_refuses_bad_or_missing_network(self):
        self.factory_files(nvm=b"\xff" * 2048)
        self.refused("factory:upload", "not a backup of the Zigbee radio")
        self.factory_files()
        self.refused("factory:hub", "backup is missing")

    def test_factory_command(self):
        gbl = self.factory_files() / "firmware.gbl"
        p = self.cube("factory", str(gbl), "--yes")
        self.assertEqual(p.returncode, 1)
        self.assertIn("--no-nvm", p.stderr)
        self.assertEqual(self.cube("factory", str(gbl), stdin="no\n").returncode, 1)
        self.assertEqual(self.calls(), "")
        self.assertEqual(self.cube("factory", str(gbl), "--no-nvm", "--yes").returncode, 0)

    def test_zwave_backup_and_export(self):
        self.assertEqual(self.cube("service", "zwave-backup").returncode, 0)
        self.assertNotIn("flash", self.calls())
        name = self.status()["backups"][0]["file"]
        self.assertRegex(name, r"^zgm130s-nvm-\d{8}-\d{6}\.bin$")
        self.assertIn(name, self.cube().stdout)
        self.assertEqual(self.cube("service", f"export:{name}").returncode, 0)
        out = self.app / "transfer" / name
        self.assertEqual(out.read_text(), "backup\n")
        self.assertEqual(out.stat().st_mode & 0o77, 0)
        for bad in ("", "../switch.lock", "nope.bin"):
            self.assertEqual(self.cube("service", f"export:{bad}").returncode, 1)

    def test_zwave_restore(self):
        (self.app / "transfer").mkdir()
        upload = self.app / "transfer/zwave.bin"
        upload.write_text("x")
        self.assertEqual(self.cube("service", "zwave-restore:upload").returncode, 0)
        self.assertRegex(self.calls(), r"nvm-restore zgm130s /work/zwave.bin "
                                       r"--save /backup/zgm130s-nvm-\d{8}-\d{6}\.bin --yes")
        self.assertNotIn("detect", self.calls())  # it can reset a silent chip
        self.assertFalse(upload.exists())
        self.assertEqual(self.status()["job"]["state"], "done")

    def test_zwave_restore_failures(self):
        backup = self.root / "mnt/overlay/cube2v0-eu/radio-backup/zgm130s-nvm.bin"
        self.assertEqual(self.cube("service", "zwave-restore:zgm130s-nvm.bin").returncode, 1)
        for bad in ("", "efr32mg12-nvm3.bin", "zgm130s-/../x.bin"):
            self.assertEqual(self.cube("service", f"zwave-restore:{bad}").returncode, 1)
        backup.write_text("x")
        self.assertEqual(self.cube("zwave-restore", str(backup), stdin="no\n").returncode, 1)
        self.assertNotIn("nvm-restore", self.calls())
        (self.t / "fail").write_text("nvm-restore")
        self.assertEqual(self.cube("service", "zwave-restore:zgm130s-nvm.bin").returncode, 1)
        self.assertIn("failed: broken", self.status()["job"]["message"])
        self.assertTrue(backup.exists())


class ServerTest(unittest.TestCase):
    def setUp(self):
        self.data = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.data)
        (self.data / "status.json").write_text(json.dumps({
            "radios": [{"options": [{"name": "thread"}]}], "backups": [{"file": "a.bin"}, {"file": "zgm130s-a.bin"}]}))
        os.environ.update(CUBE_RADIO_DATA=str(self.data), CUBE_RADIO_ALLOW="127.0.0.1")
        spec = importlib.util.spec_from_file_location("server", REPO / "radio-app/server.py")
        self.server = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.server)
        self.server.print = lambda *a: None
        self.requests = []
        self.server.host_request = self.host
        httpd = self.server.http.server.ThreadingHTTPServer(("127.0.0.1", 0), self.server.Handler)
        self.port = httpd.server_address[1]
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)

    def host(self, request):
        self.requests.append(request)
        if request == "export:a.bin":
            (self.data / "transfer").mkdir()
            (self.data / "transfer/a.bin").write_bytes(b"keys")

    def http(self, method, path, body=None, ctype="application/json"):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        c.request(method, path, body, {"Content-Type": ctype} if body is not None else {})
        r = c.getresponse()
        data = r.read()
        c.close()
        return r.status, data

    def test_download_leaves_nothing_behind(self):
        self.assertEqual(self.http("GET", "/api/backup/a.bin"), (200, b"keys"))
        self.assertEqual(list((self.data / "transfer").iterdir()), [])
        for bad in ("b.bin", "..%2Fstatus.json", ""):
            self.assertEqual(self.http("GET", f"/api/backup/{bad}")[0], 404)

    def test_jobs(self):
        for path, body, want in (
                ("switch", {"action": "set", "firmware": "thread"}, "set:thread"),
                ("factory", {"nvm": "upload"}, "factory:upload"),
                ("zwave-restore", {"file": "upload"}, "zwave-restore:upload"),
                ("zwave-restore", {"file": "zgm130s-a.bin"}, "zwave-restore:zgm130s-a.bin"),
                ("zwave-backup", {}, "zwave-backup"), ("refresh", {}, "status")):
            self.assertEqual(self.http("POST", f"/api/{path}", json.dumps(body))[0], 202)
            self.assertEqual(self.requests.pop(), want)
        for path, body in (("switch", {"action": "set", "firmware": "x"}), ("factory", {"nvm": "x"}),
                           ("zwave-restore", {"file": "a.bin"}), ("zwave-restore", {}),
                           ("factory", {}), ("nope", {}), ("switch", [])):
            self.assertEqual(self.http("POST", f"/api/{path}", json.dumps(body))[0], 400)
        self.assertEqual(self.http("POST", "/api/zwave-backup", "{}", "text/plain")[0], 415)
        self.assertEqual(self.requests, [])

    def test_upload(self):
        binary = "application/octet-stream"
        self.assertEqual(self.http("POST", "/api/upload/firmware", b"gbl", binary)[0], 200)
        self.assertEqual((self.data / "transfer/firmware.gbl").read_bytes(), b"gbl")
        self.assertEqual(self.http("POST", "/api/upload/nvm", b"", binary)[0], 413)
        self.assertEqual(self.http("POST", "/api/upload/other", b"x", binary)[0], 415)


class AppsTest(unittest.TestCase):
    def setUp(self):
        self.root = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)
        src = self.root / "usr/lib/cube2v0-eu/apps/cube_radio"
        src.mkdir(parents=True)
        (src / "config.yaml").write_text("new")
        self.supervisor = self.root / "mnt/data/supervisor"

    def copy(self):
        subprocess.run(["busybox", "sh", str(ROOTFS / "usr/libexec/cube2v0-eu-apps")],
                       env={**os.environ, "CUBE_APPS_ROOT": str(self.root)}, check=True,
                       capture_output=True)

    def test_replaces_only_our_app(self):
        local = self.supervisor / "apps/local"
        for name in ("cube_radio", "mine"):
            (local / name).mkdir(parents=True)
            (local / name / "old").touch()
        self.copy()
        self.assertEqual([p.name for p in (local / "cube_radio").iterdir()], ["config.yaml"])
        self.assertTrue((local / "mine/old").exists())

    def test_first_boot(self):
        self.copy()
        self.assertTrue((self.supervisor / "apps/local/cube_radio/config.yaml").exists())

    def test_waits_for_supervisor_migration(self):
        (self.supervisor / "addons/local").mkdir(parents=True)
        self.copy()
        self.assertFalse((self.supervisor / "apps").exists())


if __name__ == "__main__":
    unittest.main()
