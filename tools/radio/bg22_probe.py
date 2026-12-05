#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""EFR32BG22 experiments that write nothing to the chip's flash.

  bg22_probe.py break-reset
      Hold the host's UART0 TX low (a break, which drives the module's PA06,
      its UART RX) across an nRESET pulse, then see whether the application
      (system_boot) or the bootloader (dfu_boot) comes up. Tells whether the
      stock bootloader has GPIO activation on PA06, and that PA06 can serve
      as an escape-hatch input for our own firmware.

  bg22_probe.py nowrite-gbl [--type 0x0] [--bad-crc] [--no-app-tag]
      Enter DFU, upload a GBL with HEADER_V3, APPLICATION and END but no
      PROG tag, and report each upload/finish result. The Gecko bootloader
      writes flash only from PROG tags (bootload_applicationCallback), and
      checks signature/encryption enforcement on the header, so this answers
      "are unsigned, unencrypted GBLs accepted?" without touching the
      application. Then dfu_reset(0) and wait for the stock system_boot.

Run in the privileged supervisor container with cube_radio.py next to it in /w.
Results on a hub are in docs/ai/original-radio-fw.md (BLE, Firmware update).

AI-assisted: written with Claude Code.
"""
import argparse
import fcntl
import struct
import sys
import termios
import time
import zlib

sys.path.insert(0, "/w")
import cube_radio as cr  # noqa: E402

PORT = "/dev/ttyS0"
RESET = ("gpio2", 18)  # GPIO2_C2

TAG_HEADER, TAG_APP, TAG_END = 0x03A617EB, 0xF40A0AF4, 0xFC0404FC


def tag(t, body):
    return struct.pack("<II", t, len(body)) + body


def nowrite_gbl(gbl_type=0, app_tag=True, bad_crc=False):
    out = tag(TAG_HEADER, struct.pack("<II", 0x03000000, gbl_type))
    if app_tag:
        # ApplicationData_t: type (APPLICATION_TYPE_BLUETOOTH_APP), version,
        # capabilities, productId[16]. Only stored by the parser.
        out += tag(TAG_APP, struct.pack("<III", 1 << 5, 0, 0) + bytes(16))
    out += struct.pack("<II", TAG_END, 4)
    crc = zlib.crc32(out) & 0xFFFFFFFF
    if bad_crc:
        crc ^= 0xFFFFFFFF
    return out + struct.pack("<I", crc)


def drain(port, secs):
    msgs = []
    deadline = time.monotonic() + secs
    while True:
        m = cr.bgapi_read(port, deadline)
        if m is None:
            return msgs
        msgs.append(m)
        print(f"  <- {'evt' if m[0] else 'rsp'} class {m[1]:#04x} id {m[2]:#04x} payload {m[3].hex(' ')}")


def cmd_break_reset(args):
    with cr.SerialPort(PORT, 115200) as port:
        fcntl.ioctl(port.fd, getattr(termios, "TIOCSBRK", 0x5427))
        print("break on (TX low); pulsing nRESET")
        try:
            time.sleep(0.1)
            if not cr.pulse_reset(RESET):
                print("could not drive nRESET")
                return 1
            time.sleep(args.hold)
        finally:
            fcntl.ioctl(port.fd, getattr(termios, "TIOCCBRK", 0x5428))
            print("break off")
        msgs = drain(port, 1.5)
        port.flush_input()
        if cr.bgapi_dfu_ping(port):
            print("RESULT: chip is in the DFU bootloader")
            return 0
        port.write(cr.bgapi_cmd(1, 0))
        if cr.bgapi_wait(port, False, 1, 0, 0.5) is not None:
            print("RESULT: application running (answers system_hello)")
            return 0
        print("RESULT: nothing answers yet; pulsing nRESET without break")
        cr.pulse_reset(RESET)
        drain(port, 2.0)
    return 0


def cmd_nowrite(args):
    gbl = nowrite_gbl(args.type, not args.no_app_tag, args.bad_crc)
    print(f"GBL ({len(gbl)} bytes): {gbl.hex(' ')}")
    cr.enter_bootloader_efr32bg22(PORT, print)
    with cr.SerialPort(PORT, 115200) as port:
        print("dfu_flash_set_address(0):", cr.bgapi_dfu_ping(port))
        for i in range(0, len(gbl), 64):
            chunk = gbl[i:i + 64]
            port.write(cr.bgapi_cmd(0, 2, bytes([len(chunk)]) + chunk))
            rsp = cr.bgapi_wait(port, False, 0, 2, 2.0)
            print(f"dfu_flash_upload [{i}:{i + len(chunk)}] ->", rsp.hex(" ") if rsp else None)
        port.write(cr.bgapi_cmd(0, 3))
        rsp = cr.bgapi_wait(port, False, 0, 3, 3.0)
        print("dfu_flash_upload_finish ->", rsp.hex(" ") if rsp else None)
    try:
        cr.leave_bootloader_efr32bg22(PORT, print)
    except cr.FlashError as e:
        print("leave:", e)
        return 1
    return 0


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("break-reset")
    b.add_argument("--hold", type=float, default=1.0, help="seconds to keep the break after nRESET")
    n = sub.add_parser("nowrite-gbl")
    n.add_argument("--type", type=lambda s: int(s, 0), default=0)
    n.add_argument("--bad-crc", action="store_true")
    n.add_argument("--no-app-tag", action="store_true")
    ap.add_argument("-v", action="store_true")
    args = ap.parse_args()
    cr.VERBOSE = args.v
    return {"break-reset": cmd_break_reset, "nowrite-gbl": cmd_nowrite}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
