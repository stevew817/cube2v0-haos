#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Offline tests for /usr/sbin/cube-radio and /usr/libexec/cube2v0-eu-apps.

They run under BusyBox ash, as on the hub, against a scratch root and stand-ins
for docker, systemctl and fuser. Needs busybox and jq.

AI-assisted: written with Claude Code.
"""

import fcntl
import json
import os
import pathlib
import shutil
import subprocess
import tempfile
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
    nvm-backup) echo backup > "$T/root/mnt/overlay/cube2v0-eu/radio-backup/efr32mg12-nvm3.bin" ;;
    flash) echo "    protocol: $(cat "$T/now") @ 1 baud"; echo "   50%  block 1/2"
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
