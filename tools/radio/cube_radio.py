#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Identify and reflash the firmware on the Cube-2v0-EU's three radio chips.

    cube_radio.py detect [--radio efr32bg22|efr32mg12|zgm130s] [--json] [-v]
    cube_radio.py flash efr32mg12 IMAGE.gbl [--yes] [-v]
    cube_radio.py bootloader efr32mg12 [--via auto|hatch] [-v]
    cube_radio.py flash efr32bg22 IMAGE.gbl [--yes] [-v]
    cube_radio.py bootloader efr32bg22 [--via auto|hatch] [-v]
    cube_radio.py run efr32bg22 [-v]
    cube_radio.py nvm-backup zgm130s OUT.bin [-v]
    cube_radio.py nvm-restore zgm130s BACKUP.bin --save CURRENT.bin [--yes] [-v]
    cube_radio.py nvm-backup efr32mg12 OUT.bin --reader cube-nvm-reader.gbl [--yes] [-v]
    cube_radio.py flash efr32mg12 STOCK.gbl --nvm3 BACKUP.bin [--yes] [-v]

Each chip is probed with the protocols it could plausibly be speaking, one at a
time, stopping at the first that answers:

    EFR32BG22  /dev/ttyS0         BGAPI (stock), BGAPI UART DFU bootloader,
                                  HCI (BlueZ RCP), Gecko bootloader
    EFR32MG12  CP2102N by-id path Futurehome proprietary (stock), EZSP/ASH,
                                  Spinel/HDLC (OpenThread RCP), Gecko bootloader
    ZGM130S    /dev/ttyS1         Z-Wave Serial API (stock), wM-Bus (TODO),
                                  Gecko bootloader

The protocol details for the stock firmware are in docs/ai/original-radio-fw.md.

Standard library only: the HAOS host has no Python, so this runs inside a
container that can see the serial devices (see tools/radio/README.md). Stop
whatever integration owns a port (ZHA, Zigbee2MQTT, Z-Wave JS, ...) first.

AI-assisted: written with Claude Code.
"""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import fcntl
import glob
import hashlib
import json
import os
import re
import select
import signal
import struct
import sys
import termios
import threading
import time
import zlib
from typing import Callable, Optional

VERBOSE = False


def log(msg: str) -> None:
    if VERBOSE:
        print(msg, file=sys.stderr)


# --------------------------------------------------------------------------
# Serial transport
# --------------------------------------------------------------------------

_BAUD = {
    57600: termios.B57600,
    115200: termios.B115200,
    230400: termios.B230400,
    460800: termios.B460800,
}


class SerialPort:
    """Raw 8N1 port with no kernel flow control, plus a receive buffer.

    CRTSCTS must stay off: the CP2102's CTS never reads as set, and with
    CRTSCTS on the CP2102N holds every byte back. `rts=True` also asserts RTS
    explicitly. The stock EFR32MG12 firmware ignores it, but firmware that
    does use flow control would need it (docs/ai/original-radio-fw.md).
    """

    def __init__(self, path: str, baud: int, rts: bool = False):
        self.path = path
        self.baud = baud
        self.name = os.path.basename(path)
        self.buf = bytearray()
        self.fd = os.open(path, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        try:
            try:
                fcntl.ioctl(self.fd, termios.TIOCEXCL)
            except OSError:
                pass
            attrs = termios.tcgetattr(self.fd)
            attrs[0] = 0  # iflag: no IXON/ICRNL/...
            attrs[1] = 0  # oflag: no OPOST
            attrs[2] = termios.CS8 | termios.CREAD | termios.CLOCAL
            attrs[3] = 0  # lflag: no ICANON/ECHO/ISIG
            attrs[4] = attrs[5] = _BAUD[baud]
            attrs[6][termios.VMIN] = 0
            attrs[6][termios.VTIME] = 0
            termios.tcsetattr(self.fd, termios.TCSANOW, attrs)
            if rts:
                self._modem_bits(termios.TIOCMBIS, termios.TIOCM_RTS)
            self.flush_input()
        except Exception:
            os.close(self.fd)
            raise
        log(f"open {path} @ {baud}{' RTS' if rts else ''}")

    def set_baud(self, baud: int) -> None:
        """Switch speed on the open port, dropping anything received so far."""
        if baud == self.baud:
            return
        attrs = termios.tcgetattr(self.fd)
        attrs[4] = attrs[5] = _BAUD[baud]
        termios.tcsetattr(self.fd, termios.TCSANOW, attrs)
        self.baud = baud
        self.flush_input()
        log(f"{self.name} now @ {baud}")

    def _modem_bits(self, op: int, bits: int) -> None:
        try:
            fcntl.ioctl(self.fd, op, struct.pack("I", bits))
        except OSError:
            pass  # a pty (tests) has no modem lines

    def close(self) -> None:
        # The exclusive flag outlives this fd while anyone else has the tty
        # open, which would make the next probe's open fail with EBUSY.
        try:
            fcntl.ioctl(self.fd, termios.TIOCNXCL)
        except OSError:
            pass
        os.close(self.fd)

    def __enter__(self) -> "SerialPort":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def flush_input(self) -> None:
        try:
            termios.tcflush(self.fd, termios.TCIFLUSH)
        except termios.error:
            pass
        self.buf.clear()

    def write(self, data: bytes) -> None:
        log(f"  {self.name} TX {data.hex(' ')}")
        view = memoryview(data)
        while view:
            try:
                n = os.write(self.fd, view)
                view = view[n:]
            except BlockingIOError:
                select.select([], [self.fd], [], 0.1)
        try:
            termios.tcdrain(self.fd)
        except termios.error:
            pass

    def fill(self, deadline: float) -> bool:
        """Append whatever arrives before `deadline`. False on timeout."""
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        r, _, _ = select.select([self.fd], [], [], remaining)
        if not r:
            return False
        try:
            data = os.read(self.fd, 4096)
        except BlockingIOError:
            return True
        if data:
            log(f"  {self.name} RX {data.hex(' ')}")
            self.buf += data
        return True

    def take(self, n: int) -> bytes:
        out = bytes(self.buf[:n])
        del self.buf[:n]
        return out


# --------------------------------------------------------------------------
# Result types
# --------------------------------------------------------------------------


@dataclasses.dataclass
class Detection:
    protocol: str  # short machine id: bgapi, hci, ezsp, spinel, zwave, ...
    firmware: str  # human description of what is running
    version: Optional[str] = None
    details: dict = dataclasses.field(default_factory=dict)
    baud: Optional[int] = None
    stock: bool = False  # matches the firmware the hub shipped with


@dataclasses.dataclass
class ProbeContext:
    allow_reset: bool = True
    budget: float = 15.0  # wall-clock cap per radio, so a busy port cannot hang


@dataclasses.dataclass
class Probe:
    name: str
    bauds: list
    fn: Callable[[SerialPort, ProbeContext], Optional[Detection]]


# --------------------------------------------------------------------------
# Checksums and framing helpers
# --------------------------------------------------------------------------


def crc16_ccitt(data: bytes, crc: int = 0xFFFF) -> int:
    """CRC-16/CCITT-FALSE, as used by ASH."""
    for b in data:
        crc ^= b << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) if crc & 0x8000 else (crc << 1)
            crc &= 0xFFFF
    return crc


def crc16_x25(data: bytes) -> int:
    """RFC 1662 FCS-16, as used by Spinel's HDLC-lite framing."""
    fcs = 0xFFFF
    for b in data:
        fcs ^= b
        for _ in range(8):
            fcs = (fcs >> 1) ^ 0x8408 if fcs & 1 else fcs >> 1
    return fcs ^ 0xFFFF


def stuff(data: bytes, reserved: frozenset) -> bytes:
    out = bytearray()
    for b in data:
        if b in reserved:
            out += bytes([0x7D, b ^ 0x20])
        else:
            out.append(b)
    return bytes(out)


def unstuff(data: bytes) -> bytes:
    out = bytearray()
    esc = False
    for b in data:
        if esc:
            out.append(b ^ 0x20)
            esc = False
        elif b == 0x7D:
            esc = True
        else:
            out.append(b)
    return bytes(out)


# --------------------------------------------------------------------------
# BGAPI (Silicon Labs Bluetooth NCP) -- stock EFR32BG22 firmware
# --------------------------------------------------------------------------

BGAPI_CLASS_SYSTEM = 0x01


def bgapi_cmd(cls: int, cid: int, payload: bytes = b"") -> bytes:
    n = len(payload)
    return bytes([0x20 | ((n >> 8) & 0x07), n & 0xFF, cls, cid]) + payload


def bgapi_read(port: SerialPort, deadline: float):
    """Next BGAPI message as (is_event, class, id, payload), or None."""
    while True:
        # Resync: a Bluetooth-technology header has bits 6..3 == 0b0100.
        while port.buf and (port.buf[0] & 0x78) != 0x20:
            del port.buf[0]
        if len(port.buf) >= 4:
            length = ((port.buf[0] & 0x07) << 8) | port.buf[1]
            if len(port.buf) >= 4 + length:
                hdr = port.take(4)
                payload = port.take(length)
                return bool(hdr[0] & 0x80), hdr[2], hdr[3], payload
        if not port.fill(deadline):
            return None


def bgapi_wait(port, is_event, cls, cid, timeout):
    deadline = time.monotonic() + timeout
    while True:
        msg = bgapi_read(port, deadline)
        if msg is None:
            return None
        if msg[0] == is_event and msg[1] == cls and msg[2] == cid:
            return msg[3]


def _bgapi_parse_version(p: bytes) -> dict:
    major, minor, patch, build, bootloader = struct.unpack_from("<HHHHI", p)
    info = {
        "stack_version": f"{major}.{minor}.{patch}",
        "build": build,
        "bootloader": f"{bootloader >> 24}.{(bootloader >> 16) & 0xFF}.{bootloader & 0xFFFF}",
    }
    if len(p) >= 18:  # boot event: + uint16 hw, uint32 hash
        hw, h = struct.unpack_from("<HI", p, 12)
        info["hardware"] = f"0x{hw:04x}"
        info["hash"] = f"0x{h:08x}"
    elif len(p) >= 16:  # system_get_version: + uint32 hash
        info["hash"] = f"0x{struct.unpack_from('<I', p, 12)[0]:08x}"
    return info


def _bdaddr(le_bytes: bytes) -> str:
    return ":".join(f"{b:02X}" for b in reversed(le_bytes[:6]))


def probe_bgapi(port: SerialPort, ctx: ProbeContext) -> Optional[Detection]:
    port.write(bgapi_cmd(BGAPI_CLASS_SYSTEM, 0x00))  # system_hello
    rsp = bgapi_wait(port, False, BGAPI_CLASS_SYSTEM, 0x00, 0.5)
    if rsp is None:
        return None
    det = Detection("bgapi", "Bluetooth NCP (BGAPI)")

    # BGAPI 3.x (Gecko SDK 3+): system_get_version is 0x1b. 2.x answers 0x0183.
    port.write(bgapi_cmd(BGAPI_CLASS_SYSTEM, 0x1B))
    rsp = bgapi_wait(port, False, BGAPI_CLASS_SYSTEM, 0x1B, 0.5)
    if rsp and len(rsp) >= 16 and struct.unpack_from("<H", rsp)[0] == 0:
        det.details.update(_bgapi_parse_version(rsp[2:]))
        port.write(bgapi_cmd(BGAPI_CLASS_SYSTEM, 0x15))  # get_identity_address
        rsp = bgapi_wait(port, False, BGAPI_CLASS_SYSTEM, 0x15, 0.5)
        if rsp and len(rsp) >= 8 and struct.unpack_from("<H", rsp)[0] == 0:
            det.details["address"] = _bdaddr(rsp[2:8])
    else:
        # BGAPI 2.x only reports its version in the system_boot event.
        port.write(bgapi_cmd(BGAPI_CLASS_SYSTEM, 0x03))  # get_bt_address
        rsp = bgapi_wait(port, False, BGAPI_CLASS_SYSTEM, 0x03, 0.5)
        if rsp and len(rsp) >= 6:
            det.details["address"] = _bdaddr(rsp[:6])
        if ctx.allow_reset:
            port.write(bgapi_cmd(BGAPI_CLASS_SYSTEM, 0x01, b"\x00"))  # reset
            boot = bgapi_wait(port, True, BGAPI_CLASS_SYSTEM, 0x00, 3.0)
            if boot and len(boot) >= 12:
                det.details.update(_bgapi_parse_version(boot))
        else:
            det.details["note"] = "BGAPI 2.x: version is only in the boot event; run without --no-reset"

    if "stack_version" in det.details:
        det.version = f"{det.details['stack_version']} build {det.details['build']}"
    det.stock = det.version == "2.13.9 build 405"
    return det


# BGAPI UART DFU: the Gecko bootloader variant on the EFR32BG22. It speaks the
# same framing as the application, but only the DFU class (0x00) and
# system_reset (class 0x01, id 0x01). It answers nothing else, system_hello
# included (docs/ai/original-radio-fw.md).
BGAPI_CLASS_DFU = 0x00
BGAPI_DFU_RESET = 0x00             # dfu_reset(mode); the 1.10.3 bootloader leaves DFU on mode 0
BGAPI_DFU_FLASH_SET_ADDRESS = 0x01  # deprecated no-op; the uart-dfu host sends address 0 first
BGAPI_EVT_DFU_BOOT = 0x00          # dfu_boot(uint32 bootloader version)
BGAPI_EVT_DFU_BOOT_FAILURE = 0x01  # dfu_boot_failure(uint16 reason), before dfu_boot
BGAPI_EVT_SYSTEM_BOOT = 0x00


def _bgapi_bootloader_version(word: int) -> str:
    return f"{word >> 24}.{(word >> 16) & 0xFF}.{word & 0xFFFF}"


def bgapi_dfu_ping(port: SerialPort, timeout: float = 0.5) -> bool:
    """True if a BGAPI UART DFU bootloader answers. dfu_flash_set_address(0)
    writes nothing: the bootloader acknowledges it and ignores the address."""
    port.write(bgapi_cmd(BGAPI_CLASS_DFU, BGAPI_DFU_FLASH_SET_ADDRESS, bytes(4)))
    rsp = bgapi_wait(port, False, BGAPI_CLASS_DFU, BGAPI_DFU_FLASH_SET_ADDRESS, timeout)
    return rsp is not None and rsp[:2] == b"\x00\x00"


def bgapi_wait_dfu_boot(port: SerialPort, timeout: float) -> Optional[int]:
    """Wait for the bootloader's dfu_boot event; its bootloader version word."""
    p = bgapi_wait(port, True, BGAPI_CLASS_DFU, BGAPI_EVT_DFU_BOOT, timeout)
    if p is None or len(p) < 4:
        return None
    return struct.unpack_from("<I", p)[0]


def probe_bgapi_dfu(port: SerialPort, ctx: ProbeContext) -> Optional[Detection]:
    if not bgapi_dfu_ping(port):
        return None
    return Detection("bgapi-dfu", "Gecko bootloader, BGAPI UART DFU (waiting for an image)",
                     details={"leave with": "cube_radio.py run efr32bg22"})


# --------------------------------------------------------------------------
# HCI over H4 (what BlueZ wants from a Bluetooth RCP)
# --------------------------------------------------------------------------

HCI_VERSIONS = {6: "4.0", 7: "4.1", 8: "4.2", 9: "5.0", 10: "5.1", 11: "5.2",
                12: "5.3", 13: "5.4", 14: "6.0", 15: "6.1"}
HCI_MANUFACTURERS = {0x02FF: "Silicon Labs"}


def hci_cmd(opcode: int, params: bytes = b"") -> bytes:
    return struct.pack("<BHB", 0x01, opcode, len(params)) + params


def hci_wait_complete(port: SerialPort, opcode: int, timeout: float) -> Optional[bytes]:
    """Return the return parameters (status first) of the Command Complete
    event for `opcode`."""
    deadline = time.monotonic() + timeout
    while True:
        while port.buf and port.buf[0] != 0x04:
            del port.buf[0]
        if len(port.buf) >= 3 and len(port.buf) >= 3 + port.buf[2]:
            evt = port.take(3 + port.buf[2])
            if evt[1] == 0x0E and len(evt) >= 6 and struct.unpack_from("<H", evt, 4)[0] == opcode:
                return evt[6:]
            continue
        if not port.fill(deadline):
            return None


def probe_hci(port: SerialPort, ctx: ProbeContext) -> Optional[Detection]:
    port.write(hci_cmd(0x1001))  # Read_Local_Version_Information
    rsp = hci_wait_complete(port, 0x1001, 0.5)
    if rsp is None or len(rsp) < 9 or rsp[0] != 0:
        return None
    hci_ver, hci_rev, lmp_ver, manuf, lmp_sub = struct.unpack_from("<BHBHH", rsp, 1)
    det = Detection("hci", "Bluetooth HCI controller (RCP)")
    det.details = {
        "hci_version": f"{HCI_VERSIONS.get(hci_ver, '?')} (0x{hci_ver:02x})",
        "hci_revision": f"0x{hci_rev:04x}",
        "lmp_subversion": f"0x{lmp_sub:04x}",
        "manufacturer": HCI_MANUFACTURERS.get(manuf, f"0x{manuf:04x}"),
    }
    det.version = f"HCI {HCI_VERSIONS.get(hci_ver, hex(hci_ver))} rev 0x{hci_rev:04x}"
    port.write(hci_cmd(0x1009))  # Read_BD_ADDR
    rsp = hci_wait_complete(port, 0x1009, 0.5)
    if rsp and len(rsp) >= 7 and rsp[0] == 0:
        det.details["address"] = _bdaddr(rsp[1:7])
    return det


# --------------------------------------------------------------------------
# Futurehome proprietary Zigbee coordinator protocol -- stock EFR32MG12
# --------------------------------------------------------------------------


FH_PING_BOOTLOADER = 0x98  # ping status while the bootloader is running


def fh_frame(sig: int, payload: bytes = b"") -> bytes:
    body = bytes([0xAA, len(payload), 0x20 | ((sig >> 8) & 0x1F), sig & 0xFF]) + payload
    return body + bytes([(-sum(body)) & 0xFF])


def fh_read(port: SerialPort, deadline: float):
    """Next frame as (kind, signature, payload), or None."""
    while True:
        while port.buf and port.buf[0] != 0xAA:
            del port.buf[0]
        if len(port.buf) >= 5 and len(port.buf) >= 5 + port.buf[1]:
            n = 5 + port.buf[1]
            if sum(port.buf[:n]) & 0xFF == 0:
                f = port.take(n)
                return f[2] & 0xE0, ((f[2] & 0x1F) << 8) | f[3], f[4:-1]
            del port.buf[0]  # bad checksum: resync on the next 0xAA
            continue
        if not port.fill(deadline):
            return None


def fh_request(port: SerialPort, sig: int, timeout: float = 1.0,
               payload: bytes = b"") -> Optional[bytes]:
    port.write(fh_frame(sig, payload))
    deadline = time.monotonic() + timeout
    while True:
        f = fh_read(port, deadline)
        if f is None:
            return None
        if f[0] == 0x40 and f[1] == sig:
            return f[2]


def probe_futurehome(port: SerialPort, ctx: ProbeContext) -> Optional[Detection]:
    ping = fh_request(port, 0x0000)
    if ping is None:
        return None
    if ping[:1] == bytes([FH_PING_BOOTLOADER]):
        # Entered with "SoC Booloader start"; leave with "SoC Main start"
        # (0x0009). It does not answer the version request.
        return Detection("futurehome-bootloader", "Futurehome bootloader (DFU mode)",
                         details={"ping_status": f"0x{ping[0]:02x}"}, stock=True)
    det = Detection("futurehome", "Futurehome Zigbee coordinator (proprietary)")
    det.details["ping_status"] = f"0x{ping[0]:02x}" if ping else "empty"
    ver = fh_request(port, 0x0002)
    if ver and ver[:4] == b"cube":
        # Our NVM reader (firmware/efr32mg12/nvm-reader) talks like the stock
        # firmware, so anything that can flash a stock chip can replace it.
        return Detection("cube-nvm-reader", "Cube NVM reader (temporary, no Zigbee)",
                         f"{ver[4]}.{ver[5]}")
    if ver and len(ver) >= 6:
        det.version = f"{ver[3]}.{ver[4]}.{ver[5]}"
        det.details["version_payload"] = ver.hex(" ")
    det.stock = True
    return det


# --------------------------------------------------------------------------
# EZSP over ASH (Silicon Labs Zigbee NCP: ZHA, Zigbee2MQTT ember driver)
# --------------------------------------------------------------------------

ASH_FLAG = 0x7E
ASH_RESERVED = frozenset({0x7E, 0x7D, 0x11, 0x13, 0x18, 0x1A})
EZSP_STACK_TYPES = {2: "mesh"}


def ash_randomize(data: bytes) -> bytes:
    out = bytearray()
    rand = 0x42
    for b in data:
        out.append(b ^ rand)
        rand = (rand >> 1) ^ 0xB8 if rand & 1 else rand >> 1
    return bytes(out)


def ash_frame(control: int, data: bytes = b"") -> bytes:
    body = bytes([control]) + data
    return stuff(body + struct.pack(">H", crc16_ccitt(body)), ASH_RESERVED) + bytes([ASH_FLAG])


def ash_read(port: SerialPort, deadline: float) -> Optional[bytes]:
    """Next CRC-valid ASH frame (control + data, unstuffed), or None."""
    while True:
        try:
            end = port.buf.index(ASH_FLAG)
        except ValueError:
            if not port.fill(deadline):
                return None
            continue
        raw = port.take(end + 1)[:-1]
        if 0x1A in raw:  # Cancel: drop everything before it
            raw = raw[raw.rindex(0x1A) + 1:]
        frame = unstuff(raw)
        if len(frame) >= 3 and crc16_ccitt(frame[:-2]) == struct.unpack(">H", frame[-2:])[0]:
            return frame[:-2]


class Ash:
    def __init__(self, port: SerialPort):
        self.port = port
        self.tx_seq = 0
        self.rx_seq = 0  # next frame number expected from the NCP

    def reset(self, timeout: float = 2.5) -> Optional[bytes]:
        self.port.write(bytes([0x1A]) + ash_frame(0xC0))  # cancel + RST
        deadline = time.monotonic() + timeout
        while True:
            f = ash_read(self.port, deadline)
            if f is None:
                return None
            if f[0] == 0xC1 and len(f) >= 3:  # RSTACK: version, reset code
                return f[1:]

    def exchange(self, ezsp: bytes, timeout: float = 1.5) -> Optional[bytes]:
        ctrl = (self.tx_seq << 4) | self.rx_seq
        self.tx_seq = (self.tx_seq + 1) & 7
        self.port.write(ash_frame(ctrl, ash_randomize(ezsp)))
        deadline = time.monotonic() + timeout
        while True:
            f = ash_read(self.port, deadline)
            if f is None:
                return None
            if f[0] & 0x80 == 0:  # DATA
                self.rx_seq = ((f[0] >> 4) + 1) & 7
                self.port.write(ash_frame(0x80 | self.rx_seq))  # ACK
                return ash_randomize(f[1:])


class Ezsp:
    """EZSP commands over ASH. Call start() and handshake() first: an NCP
    answers nothing but the version command until it has seen one."""

    def __init__(self, port: SerialPort):
        self.ash = Ash(port)
        self.seq = 0
        self.proto = 0

    def start(self) -> Optional[bytes]:
        """ASH reset; RSTACK's version and reset code, or None."""
        return self.ash.reset()

    def _send(self, frame: bytes, timeout: float) -> Optional[bytes]:
        self.seq = (self.seq + 1) & 0xFF
        return self.ash.exchange(bytes([self.seq]) + frame, timeout)

    def handshake(self) -> Optional[tuple]:
        """(protocol version, stack type, stack version), or None.

        The legacy-format version command is understood by every NCP; it
        answers with its own protocol version, which then selects the format.
        """
        rsp = self._send(bytes([0x00, 0x00, 0x04]), 1.5)
        if rsp is None or len(rsp) < 7:
            return None
        self.proto = rsp[3]
        result = (rsp[3], rsp[4], struct.unpack_from("<H", rsp, 5)[0])
        if self.proto >= 8:
            self.command(0x0000, bytes([self.proto]))  # version again, new format
        return result

    def command(self, frame_id: int, params: bytes = b"",
                timeout: float = 1.5) -> Optional[bytes]:
        """Send one command; the response's parameters, or None."""
        if self.proto >= 8:
            rsp = self._send(bytes([0x00, 0x01]) + struct.pack("<H", frame_id) + params, timeout)
            return rsp[5:] if rsp and len(rsp) >= 5 else None
        rsp = self._send(bytes([0x00, frame_id]) + params, timeout)
        return rsp[3:] if rsp and len(rsp) >= 3 else None


EZSP_GET_VALUE = 0x00AA
EZSP_VALUE_VERSION_INFO = 0x11
EZSP_LAUNCH_STANDALONE_BOOTLOADER = 0x008F
# Gecko SDK 4.4's NCP answers success to mode 0 but only launches the
# bootloader for a nonzero mode (docs/ai/updating-to-zigbee-EZSP-NCP.md).
EZSP_BOOTLOADER_MODE = 0x01


def probe_ezsp(port: SerialPort, ctx: ProbeContext) -> Optional[Detection]:
    ezsp = Ezsp(port)
    rstack = ezsp.start()
    if rstack is None:
        return None
    det = Detection("ezsp", "Zigbee NCP (EZSP over ASH)")
    det.details["ash_version"] = rstack[0]
    det.details["reset_code"] = f"0x{rstack[1]:02x}"

    hs = ezsp.handshake()
    if hs is None:
        det.details["note"] = "RSTACK only; no answer to EZSP version"
        return det
    proto, stack_type, stack_ver = hs
    det.details["ezsp_protocol"] = proto
    det.details["stack_type"] = EZSP_STACK_TYPES.get(stack_type, stack_type)
    det.version = ".".join(str((stack_ver >> s) & 0xF) for s in (12, 8, 4, 0))

    value = ezsp.command(EZSP_GET_VALUE, bytes([EZSP_VALUE_VERSION_INFO]))
    if value and value[0] == 0 and len(value) >= 2 + 7:
        build, major, minor, patch, special, vtype = struct.unpack_from("<HBBBBB", value, 2)
        det.version = f"{major}.{minor}.{patch}.{special} build {build}"
    return det


# --------------------------------------------------------------------------
# Spinel over HDLC-lite (OpenThread RCP, for an OTBR / Matter border router)
# --------------------------------------------------------------------------

HDLC_RESERVED = frozenset({0x7E, 0x7D, 0x11, 0x13, 0xF8})
SPINEL_BAUDS = [460800, 115200]  # OTBR add-on default first
SPINEL_CMD_RESET = 0x01
SPINEL_RESET_BOOTLOADER = 0x03
SPINEL_CMD_PROP_VALUE_GET = 0x02
SPINEL_CMD_PROP_VALUE_IS = 0x06
SPINEL_PROP_PROTOCOL_VERSION = 0x01
SPINEL_PROP_NCP_VERSION = 0x02


def hdlc_frame(payload: bytes) -> bytes:
    fcs = crc16_x25(payload)
    return bytes([0x7E]) + stuff(payload + struct.pack("<H", fcs), HDLC_RESERVED) + bytes([0x7E])


def hdlc_read(port: SerialPort, deadline: float) -> Optional[bytes]:
    while True:
        while port.buf[:1] == b"\x7e":  # leading/inter-frame flags
            del port.buf[0]
        try:
            end = port.buf.index(0x7E)
        except ValueError:
            if not port.fill(deadline):
                return None
            continue
        frame = unstuff(port.take(end + 1)[:-1])
        if len(frame) >= 3 and crc16_x25(frame[:-2]) == struct.unpack("<H", frame[-2:])[0]:
            return frame[:-2]


def spinel_get(port: SerialPort, prop: int, tid: int, timeout: float = 0.6) -> Optional[bytes]:
    hdr = 0x80 | tid
    port.write(hdlc_frame(bytes([hdr, SPINEL_CMD_PROP_VALUE_GET, prop])))
    deadline = time.monotonic() + timeout
    while True:
        f = hdlc_read(port, deadline)
        if f is None:
            return None
        if len(f) >= 3 and f[0] == hdr and f[1] == SPINEL_CMD_PROP_VALUE_IS and f[2] == prop:
            return f[3:]


def probe_spinel(port: SerialPort, ctx: ProbeContext) -> Optional[Detection]:
    ver = spinel_get(port, SPINEL_PROP_NCP_VERSION, 1)
    if ver is None:
        return None
    ncp = ver.split(b"\x00", 1)[0].decode(errors="replace")
    det = Detection("spinel", "OpenThread RCP (Spinel)", version=ncp)
    proto = spinel_get(port, SPINEL_PROP_PROTOCOL_VERSION, 2)
    if proto and len(proto) >= 2:
        det.details["spinel_protocol"] = f"{proto[0]}.{proto[1]}"
    return det


# --------------------------------------------------------------------------
# Z-Wave Serial API -- stock ZGM130S firmware
# --------------------------------------------------------------------------

ZW_SOF, ZW_ACK, ZW_NAK, ZW_CAN = 0x01, 0x06, 0x15, 0x18
ZW_LIBRARY_TYPES = {
    1: "static controller", 2: "controller", 3: "enhanced end node", 4: "end node",
    5: "installer", 6: "routing end node", 7: "bridge controller", 8: "device under test",
}


def zw_frame(func: int, params: bytes = b"") -> bytes:
    body = bytes([len(params) + 3, 0x00, func]) + params
    csum = 0xFF
    for b in body:
        csum ^= b
    return bytes([ZW_SOF]) + body + bytes([csum])


def zw_request(port: SerialPort, func: int, timeout: float = 1.6,
               params: bytes = b"") -> Optional[bytes]:
    """Send a request, ACK the response, and return its parameters."""
    for _attempt in range(3):
        port.write(zw_frame(func, params))
        deadline = time.monotonic() + timeout
        # A hard per-attempt cap: a contended port can send CAN (or framing
        # noise) without end, and the CAN branch below keeps extending the
        # deadline, so bound the whole attempt to keep detection from hanging.
        hard = time.monotonic() + timeout + 1.5
        can = False
        while True:
            while port.buf and port.buf[0] in (ZW_ACK, ZW_NAK):
                del port.buf[0]
            if port.buf[:1] == bytes([ZW_CAN]):
                # The module is itself waiting for an ACK. Its retransmission
                # follows; take and ACK it below, then send ours again.
                del port.buf[0]
                can = True
                deadline = min(time.monotonic() + 0.5, hard)
            while port.buf and port.buf[0] not in (ZW_SOF, ZW_CAN):
                del port.buf[0]
            if len(port.buf) >= 2 and port.buf[0] == ZW_SOF and len(port.buf) >= 2 + port.buf[1]:
                f = port.take(2 + port.buf[1])
                csum = 0xFF
                for b in f[1:-1]:
                    csum ^= b
                if csum != f[-1]:
                    port.write(bytes([ZW_NAK]))
                    continue
                port.write(bytes([ZW_ACK]))
                if not can and f[2] == 0x01 and f[3] == func:  # RES for our function
                    return f[4:-1]
                continue  # unsolicited REQ, e.g. SERIAL_API_STARTED or a node report
            if not port.fill(deadline):
                if can:
                    break  # retry
                return None
    return None


def probe_zwave(port: SerialPort, ctx: ProbeContext) -> Optional[Detection]:
    # An ACK settles a frame the module is still waiting to have acknowledged
    # (e.g. SERIAL_API_STARTED after a reboot); with nothing pending it is
    # ignored. Flushing instead would leave the module answering CAN.
    port.write(bytes([ZW_ACK]))
    rsp = zw_request(port, 0x15)  # GET_VERSION
    if rsp is None:
        return None
    text, _, rest = rsp.partition(b"\x00")
    det = Detection("zwave", "Z-Wave Serial API", version=text.decode(errors="replace"))
    if rest:
        det.details["library"] = ZW_LIBRARY_TYPES.get(rest[0], f"0x{rest[0]:02x}")

    rsp = zw_request(port, 0x09)  # GET_PROTOCOL_VERSION
    if rsp and len(rsp) >= 4:
        det.details["protocol_version"] = f"{rsp[1]}.{rsp[2]}.{rsp[3]}"
        det.details["protocol_type"] = f"0x{rsp[0]:02x}"
        if len(rsp) >= 6:
            det.details["app_framework_build"] = struct.unpack_from(">H", rsp, 4)[0]

    rsp = zw_request(port, 0x07)  # GET_SERIAL_API_CAPABILITIES
    if rsp and len(rsp) >= 8:
        det.details["serial_api"] = f"{rsp[0]}.{rsp[1]}"
        mfr, ptype, pid = struct.unpack_from(">HHH", rsp, 2)
        det.details["manufacturer_id"] = f"0x{mfr:04x}"
        det.details["product_type"] = f"0x{ptype:04x}"
        det.details["product_id"] = f"0x{pid:04x}"

    det.stock = det.version == "Z-Wave 7.11" and det.details.get("manufacturer_id") == "0x0000"
    return det


# --------------------------------------------------------------------------
# Wireless M-Bus receiver (custom firmware for wmbusmeters) -- placeholder
# --------------------------------------------------------------------------


def probe_wmbus(port: SerialPort, ctx: ProbeContext) -> Optional[Detection]:
    # TODO: fill in once the custom ZGM130S wM-Bus firmware picks its host
    # protocol (e.g. one of the dongle protocols wmbusmeters already speaks).
    return None


# --------------------------------------------------------------------------
# Gecko bootloader (UART XMODEM menu) -- a chip with no valid application
# --------------------------------------------------------------------------

GECKO_BL_RE = re.compile(rb"Gecko Bootloader v?(\d+\.\d+\.\d+)")


def probe_gecko_bootloader(port: SerialPort, ctx: ProbeContext) -> Optional[Detection]:
    port.write(b"\r\n")  # the menu is reprinted on newline
    deadline = time.monotonic() + 1.0
    while port.fill(deadline):
        m = GECKO_BL_RE.search(port.buf)
        if m and b"BL >" in port.buf[m.end():]:
            break
    m = GECKO_BL_RE.search(port.buf)
    if not m:
        return None
    return Detection("gecko-bootloader", "Gecko bootloader menu (no application running)",
                     version=m.group(1).decode())


# --------------------------------------------------------------------------
# Board description
# --------------------------------------------------------------------------


def find_cp2102() -> Optional[str]:
    """The EFR32MG12's CP2102N. ttyUSB numbering swaps across boots and the
    CH340 next to it is the CFG UART, so go by id."""
    hits = sorted(glob.glob("/dev/serial/by-id/*CP210*"))
    if hits:
        return hits[0]
    for tty in sorted(glob.glob("/sys/class/tty/ttyUSB*")):
        dev = os.path.realpath(os.path.join(tty, "device"))
        for d in (dev, os.path.dirname(dev), os.path.dirname(os.path.dirname(dev))):
            try:
                with open(os.path.join(d, "idVendor")) as v, open(os.path.join(d, "idProduct")) as p:
                    if (v.read().strip(), p.read().strip()) == ("10c4", "ea60"):
                        return "/dev/" + os.path.basename(tty)
            except OSError:
                continue
    return None


GPIO_SYSFS = "/sys/class/gpio"


def gpio_number(bank: str, offset: int) -> Optional[int]:
    """Global sysfs GPIO number for line `offset` of the controller labelled
    `bank` (e.g. "gpio1"). The bases are assigned at boot, so look them up."""
    for chip in glob.glob(f"{GPIO_SYSFS}/gpiochip*"):
        try:
            with open(f"{chip}/label") as lf, open(f"{chip}/base") as bf:
                if lf.read().strip() == bank:
                    return int(bf.read()) + offset
        except (OSError, ValueError):
            continue
    return None


@contextlib.contextmanager
def gpio_held_low(line: tuple):
    """Drive a host GPIO low while the block runs, then release it back to an
    input. Yields False, and drives nothing, if the line cannot be driven.
    Needs a writable /sys/class/gpio, i.e. the host or a privileged container."""
    n = gpio_number(*line)
    if n is None:
        log(f"gpio: no GPIO controller labelled {line[0]}")
        yield False
        return
    node = f"{GPIO_SYSFS}/gpio{n}"
    exported_here = not os.path.exists(node)
    try:
        if exported_here:
            with open(f"{GPIO_SYSFS}/export", "w") as f:
                f.write(str(n))
        with open(f"{node}/direction", "w") as f:
            f.write("low")  # output, driven low, in one step
    except OSError as e:
        log(f"gpio: gpio{n}: {e.strerror or e}")
        yield False
        return
    log(f"gpio: {line[0]} line {line[1]} (gpio{n}) low")
    try:
        yield True
    finally:
        try:
            with open(f"{node}/direction", "w") as f:
                f.write("in")
            if exported_here:
                with open(f"{GPIO_SYSFS}/unexport", "w") as f:
                    f.write(str(n))
        except OSError as e:
            log(f"gpio: gpio{n}: release failed: {e.strerror or e}")
        log(f"gpio: {line[0]} line {line[1]} released")


def pulse_reset(line: tuple, low_s: float = 0.05) -> bool:
    """Pulse an active-low nRESET, then release it back to an input (the
    modules pull it up; docs/ai/original-radio-fw.md)."""
    with gpio_held_low(line) as ok:
        if ok:
            time.sleep(low_s)
    return ok


@dataclasses.dataclass
class Radio:
    key: str
    chip: str
    dt_node: str  # regulator node under /proc/device-tree
    find_port: Callable[[], Optional[str]]
    probes: list
    reset_line: tuple  # (GPIO controller label, line) of nRESET
    rts: bool = False


BG22_RESET_LINE = ("gpio2", 18)  # GPIO2_C2
MG12_RESET_LINE = ("gpio1", 0)  # GPIO1_A0
MG12_HATCH_LINE = ("gpio1", 3)  # GPIO1_A3, wired to the module's PA4 through R154

RADIOS = [
    Radio("efr32bg22", "EFR32BG22 (Bluetooth)", "onboard-efr32bg22",
          lambda: "/dev/ttyS0",
          [Probe("BGAPI", [115200], probe_bgapi),
           Probe("BGAPI DFU", [115200], probe_bgapi_dfu),
           Probe("HCI", [115200, 460800], probe_hci),
           Probe("Gecko bootloader", [115200], probe_gecko_bootloader)],
          reset_line=BG22_RESET_LINE),
    Radio("efr32mg12", "EFR32MG12 (Zigbee / Thread)", "onboard-efr32mg12",
          find_cp2102,
          [Probe("Futurehome", [115200], probe_futurehome),
           Probe("EZSP", [115200], probe_ezsp),
           Probe("Spinel", SPINEL_BAUDS, probe_spinel),
           Probe("Gecko bootloader", [115200], probe_gecko_bootloader)],
          reset_line=MG12_RESET_LINE,
          rts=True),
    Radio("zgm130s", "ZGM130S (Z-Wave / wM-Bus)", "onboard-zgm130s",
          lambda: "/dev/ttyS1",
          [Probe("Z-Wave", [115200], probe_zwave),
           Probe("wM-Bus", [115200], probe_wmbus),
           Probe("Gecko bootloader", [115200], probe_gecko_bootloader)],
          reset_line=("gpio3", 7)),  # GPIO3_A7
]


def power_state(radio: Radio) -> str:
    """Read the radio's power overlay state back from the live device tree.

    The base tree declares each regulator active-low so the chip stays off;
    the *-power-on overlay adds enable-active-high, and *-power-manualcontrol
    disables the node.
    """
    node = os.path.join("/proc/device-tree", radio.dt_node)
    if not os.path.isdir(node):
        return "unknown"
    try:
        with open(os.path.join(node, "status"), "rb") as f:
            if f.read().rstrip(b"\x00") == b"disabled":
                return "manual"
    except OSError:
        pass
    return "on" if os.path.exists(os.path.join(node, "enable-active-high")) else "off"


def port_users(path: str) -> list:
    """Processes (visible to us) holding `path` open."""
    target = os.path.realpath(path)
    users = []
    for fd in glob.glob("/proc/[0-9]*/fd/*"):
        try:
            if os.readlink(fd) == target:
                pid = fd.split("/")[2]
                with open(f"/proc/{pid}/comm") as f:
                    users.append(f"{f.read().strip()} (pid {pid})")
        except OSError:
            continue
    return sorted(set(users))


class ProbeTimeout(Exception):
    """A per-radio probe budget ran out (see probe_budget)."""


@contextlib.contextmanager
def probe_budget(seconds: float):
    """Bound a block of probing to `seconds` of wall-clock time.

    Detection must never hang, even on a port that another process (possibly
    one port_users cannot see, e.g. in another PID namespace) is driving: the
    stock Serial APIs can stall a probe on a contended line. SIGALRM guarantees
    the block returns -- a blocking read/write is interrupted and ProbeTimeout
    is raised. Where SIGALRM is unavailable (not Linux, or not the main thread)
    this is a no-op and the per-read deadlines still apply.
    """
    if not hasattr(signal, "SIGALRM") or threading.current_thread() is not threading.main_thread():
        yield
        return

    def _fire(_signum, _frame):
        raise ProbeTimeout()

    previous = signal.signal(signal.SIGALRM, _fire)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


# --------------------------------------------------------------------------
# Detection driver
# --------------------------------------------------------------------------


def detect_radio(radio: Radio, port_path: Optional[str], ctx: ProbeContext,
                 force: bool = False) -> dict:
    result = {"radio": radio.key, "chip": radio.chip, "port": port_path,
              "power": power_state(radio),
              "detected": None, "error": None}
    if port_path is None or not os.path.exists(port_path):
        result["error"] = "serial port not found"
        return result
    if result["power"] == "off":
        result["error"] = "radio is unpowered (power-on overlay not applied)"
        return result
    users = [u for u in port_users(port_path) if not u.endswith(f"(pid {os.getpid()})")]
    if users and not force:
        result["error"] = f"port in use by {', '.join(users)}; stop it or pass --force"
        return result

    try:
        with probe_budget(ctx.budget):
            det = run_probes(radio, port_path, ctx)
            if det is None and ctx.allow_reset:
                # A chip can be wedged rather than absent: the stock EFR32MG12
                # was once found silent hours after power-on, for no known
                # reason, and answered normally after an nRESET pulse. Reboot
                # it with the port open and try once more.
                if reset_with_port_open(radio, port_path):
                    result["reset"] = True
                    det = run_probes(radio, port_path, ctx)
                else:
                    result["error"] = ("no known protocol answered, and nRESET could not be "
                                       "pulsed (needs a privileged container)")
                    return result
    except ProbeTimeout:
        # A port someone else holds open (a radio in active use) can leave a
        # probe waiting on a reply that never comes; report it and move on so
        # one busy radio does not stall detection of the others.
        result["timed_out"] = True
        result["error"] = (f"no response within {ctx.budget:.0f}s "
                            "(port in use, or firmware wedged)")
        return result
    except OSError as e:
        result["error"] = f"{port_path}: {e.strerror or e}"
        return result
    if det:
        result["detected"] = dataclasses.asdict(det)
    else:
        result["error"] = "no known protocol answered"
    return result


def run_probes(radio: Radio, port_path: str, ctx: ProbeContext) -> Optional[Detection]:
    for probe in radio.probes:
        for baud in probe.bauds:
            log(f"{radio.key}: trying {probe.name} @ {baud}")
            with SerialPort(port_path, baud, rts=radio.rts) as port:
                det = probe.fn(port, ctx)
            if det:
                det.baud = baud
                return det
    return None


def reset_with_port_open(radio: Radio, port_path: str, settle_s: float = 2.0) -> bool:
    log(f"{radio.key}: nothing answered; pulsing nRESET")
    with SerialPort(port_path, 115200, rts=radio.rts) as port:
        if not pulse_reset(radio.reset_line):
            return False
        deadline = time.monotonic() + settle_s
        while port.fill(deadline):  # let the boot messages drain
            pass
    return True


# --------------------------------------------------------------------------
# Flashing
# --------------------------------------------------------------------------


class FlashError(Exception):
    pass


GBL_TAG_NAMES = {
    0x03A617EB: "header", 0xF40A0AF4: "application", 0xF50909F5: "bootloader",
    0x5EA617EB: "se-upgrade", 0xFE0101FE: "program", 0xFD0303FD: "erase-program",
    0xFD0505FD: "program-lz4", 0xFD0707FD: "program-lzma", 0xF60808F6: "metadata",
    0xF70A0AF7: "signature", 0xFA0606FA: "encryption-header", 0xF90707F9: "encrypted-data",
    0xF30B0BF3: "certificate", 0xF20C0CF2: "version-dependency", 0xFC0404FC: "end",
}


@dataclasses.dataclass
class GblInfo:
    size: int
    tags: list
    app_version: Optional[int] = None

    @property
    def signed(self) -> bool:
        return "signature" in self.tags

    @property
    def encrypted(self) -> bool:
        return "encryption-header" in self.tags

    def describe(self) -> str:
        parts = [f"{self.size} bytes", ", ".join(self.tags)]
        if self.app_version is not None:
            parts.append(f"application version 0x{self.app_version:08x}")
        parts.append("signed" if self.signed else "unsigned")
        parts.append("encrypted" if self.encrypted else "unencrypted")
        return "; ".join(parts)


def parse_gbl(data: bytes) -> GblInfo:
    """Walk the tags of a Gecko bootloader image and check its CRC-32."""
    tags, off, app_version = [], 0, None
    while True:
        if off + 8 > len(data):
            raise FlashError("not a GBL file: truncated tag header")
        tag, length = struct.unpack_from("<II", data, off)
        if off == 0 and tag != 0x03A617EB:
            raise FlashError("not a GBL file: does not start with a header tag")
        if off + 8 + length > len(data):
            raise FlashError(f"not a GBL file: tag 0x{tag:08x} runs past the end")
        name = GBL_TAG_NAMES.get(tag, f"0x{tag:08x}")
        if name == "application" and length >= 8:
            app_version = struct.unpack_from("<I", data, off + 12)[0]
        tags.append(name)
        off += 8 + length
        if name == "end":
            break
    if off != len(data):
        raise FlashError(f"GBL end tag at {off}, but the file is {len(data)} bytes")
    if struct.unpack_from("<I", data, len(data) - 4)[0] != zlib.crc32(data[:-4]):
        raise FlashError("GBL CRC-32 does not match: file is damaged")
    return GblInfo(len(data), tags, app_version)


XM_SOH, XM_EOT, XM_ACK, XM_NAK, XM_CAN, XM_C = 0x01, 0x04, 0x06, 0x15, 0x18, 0x43


def _wait_byte(port: SerialPort, wanted: set, timeout: float) -> Optional[int]:
    deadline = time.monotonic() + timeout
    while True:
        while port.buf:
            b = port.buf.pop(0)
            if b in wanted:
                return b
        if not port.fill(deadline):
            return None


def _write_quiet(port: SerialPort, data: bytes) -> None:
    """Like SerialPort.write without the per-call hex dump (thousands of packets)."""
    view = memoryview(data)
    while view:
        try:
            view = view[os.write(port.fd, view):]
        except BlockingIOError:
            select.select([], [port.fd], [], 0.1)


def xmodem_send(port: SerialPort, data: bytes, progress: Callable[[int, int], None] = None,
                start_timeout: float = 10.0, ack_timeout: float = 5.0, retries: int = 10) -> None:
    """XMODEM-CRC, 128-byte blocks. The last block is padded with zeros, as
    zigbee-ad does."""
    if _wait_byte(port, {XM_C}, start_timeout) is None:
        raise FlashError("receiver never asked for data ('C')")
    data = data + bytes((-len(data)) % 128)
    total = len(data) // 128
    for n in range(1, total + 1):
        block = data[(n - 1) * 128:n * 128]
        pkt = (bytes([XM_SOH, n & 0xFF, 0xFF - (n & 0xFF)]) + block
               + struct.pack(">H", crc16_ccitt(block, 0)))
        for attempt in range(retries):
            _write_quiet(port, pkt)
            r = _wait_byte(port, {XM_ACK, XM_NAK, XM_CAN}, ack_timeout)
            if r == XM_ACK:
                break
            if r == XM_CAN:
                raise FlashError(f"receiver cancelled at block {n}")
            log(f"xmodem: block {n} {'timeout' if r is None else 'NAK'} (attempt {attempt + 1})")
        else:
            _write_quiet(port, bytes([XM_CAN] * 3))
            raise FlashError(f"block {n} not acknowledged after {retries} attempts")
        if progress:
            progress(n, total)
    _write_quiet(port, bytes([XM_EOT]))
    if _wait_byte(port, {XM_ACK}, ack_timeout) is None:
        raise FlashError("end of transfer (EOT) not acknowledged")


def fh_request_retry(port: SerialPort, sig: int, tries: int = 5,
                     timeout: float = 2.0) -> Optional[bytes]:
    """The Futurehome bootloader drops requests for a few seconds after it
    starts and after a DFU result, so retry before giving up."""
    for _ in range(tries):
        r = fh_request(port, sig, timeout=timeout)
        if r is not None:
            return r
        log(f"fh: 0x{sig:04x} unanswered, retrying")
    return None


def fh_wait_event(port: SerialPort, sig: int, timeout: float) -> Optional[bytes]:
    deadline = time.monotonic() + timeout
    while True:
        f = fh_read(port, deadline)
        if f is None:
            return None
        if f[0] == 0x80 and f[1] == sig:
            return f[2]


def _fh_await_bootloader(port: SerialPort) -> Optional[bytes]:
    """After the chip was told to reboot into its bootloader: let it start,
    then ping it. The Futurehome bootloader announces itself with 0x000A
    events and ignores requests for a moment after starting."""
    fh_wait_event(port, 0x000A, 3.0)
    time.sleep(1.5)
    port.flush_input()
    return fh_request_retry(port, 0x0000)


def ezsp_launch_bootloader(port: SerialPort) -> Optional[bool]:
    """Ask an EZSP NCP to reboot into the standalone bootloader. None if no
    NCP answers; raises FlashError if one answers but refuses."""
    ezsp = Ezsp(port)
    if ezsp.start() is None:
        return None
    if ezsp.handshake() is None:
        raise FlashError("an EZSP NCP reset, but did not answer the version command")
    status = ezsp.command(EZSP_LAUNCH_STANDALONE_BOOTLOADER, bytes([EZSP_BOOTLOADER_MODE]))
    if status is None:
        raise FlashError("the EZSP NCP did not answer launchStandaloneBootloader")
    if status[:1] != b"\x00":
        raise FlashError(f"the EZSP NCP refused launchStandaloneBootloader: status {status.hex()}")
    return True


def spinel_reset_to_bootloader(port: SerialPort) -> bool:
    """Ask an OpenThread RCP to reboot into the bootloader: Spinel RESET with
    type BOOTLOADER, which our RCP answers with bootloader_rebootAndInstall().
    Tries each Spinel baud rate and leaves the port at the speed it had. False
    if no RCP answers. An RCP built without bootloader support just restarts,
    and the caller's ping then finds no bootloader."""
    baud = port.baud
    try:
        for b in SPINEL_BAUDS:
            port.set_baud(b)
            if spinel_get(port, SPINEL_PROP_PROTOCOL_VERSION, 1) is None:
                continue
            port.write(hdlc_frame(bytes([0x82, SPINEL_CMD_RESET, SPINEL_RESET_BOOTLOADER])))
            # tcdrain() only empties the kernel's buffer; let the bridge's FIFO
            # go out at this speed before switching back.
            time.sleep(0.1)
            return True
        return False
    finally:
        port.set_baud(baud)


HATCH_LEAD_S = 0.1   # PA4 low before nRESET
HATCH_HOLD_S = 2.0   # PA4 low after nRESET: bootloader + system init + 50 ms check


def escape_hatch(reset_line: tuple, hatch_line: tuple) -> bool:
    """Hold the module's PA4 low (through `hatch_line`) across an nRESET pulse.
    Firmware built from tools/radio/firmware/efr32mg12 reads PA4 at start-up
    and reboots into the bootloader if it stays low for 50 ms. Firmware
    without the hatch just restarts; the stock firmware ignores PA4. False if
    either line could not be driven."""
    with gpio_held_low(hatch_line) as ok:
        if not ok:
            return False
        time.sleep(HATCH_LEAD_S)
        if not pulse_reset(reset_line):
            return False
        time.sleep(HATCH_HOLD_S)
    return True


def enter_bootloader_efr32mg12(port: SerialPort, say: Callable[[str], None],
                               via: str = "auto") -> None:
    """Get the chip into the Futurehome bootloader, or raise FlashError.

    auto:  whatever the running firmware offers: the stock application's
           "SoC Booloader start" (0x0006), EZSP launchStandaloneBootloader,
           or Spinel RESET to the bootloader; the PA4 escape hatch if none
           of them gets the chip there.
    hatch: the PA4 escape hatch straight away.
    """
    ping = None
    if via == "auto":
        ping = fh_request_retry(port, 0x0000, tries=3, timeout=1.0)
        if ping == bytes([FH_PING_BOOTLOADER]):
            say("already in the Futurehome bootloader")
            return
        if ping == b"\x04":
            say("Futurehome application running; entering its bootloader")
            if fh_request(port, 0x0006, timeout=2.0) != b"\x00":
                raise FlashError("SoC Booloader start (0x0006) was not accepted")
            ping = _fh_await_bootloader(port)
        elif ping is None and ezsp_launch_bootloader(port):
            say("EZSP NCP running; it accepted launchStandaloneBootloader")
            ping = _fh_await_bootloader(port)
        elif ping is None and spinel_reset_to_bootloader(port):
            say("OpenThread RCP running; sent Spinel RESET to the bootloader")
            ping = _fh_await_bootloader(port)
        elif ping is not None:
            raise FlashError(f"unexpected ping status from the Futurehome firmware: {ping.hex()}")
    if ping is None:
        say("trying the escape hatch: PA4 held low across an nRESET pulse")
        if not escape_hatch(MG12_RESET_LINE, MG12_HATCH_LINE):
            raise FlashError("no Futurehome firmware, EZSP NCP or OpenThread RCP answered, "
                             "and nRESET and PA4 could not be driven for the escape hatch "
                             "(needs a privileged container)")
        ping = _fh_await_bootloader(port)
        if ping == b"\x04":
            say("the stock application restarted; entering its bootloader")
            return enter_bootloader_efr32mg12(port, say, "auto")
    if ping != bytes([FH_PING_BOOTLOADER]):
        raise FlashError("the chip did not end up in the Futurehome bootloader "
                         f"(ping {ping.hex() if ping else 'unanswered'})")
    say("in the Futurehome bootloader")


def flash_efr32mg12(port_path: str, image: bytes, say: Callable[[str], None],
                    progress: Callable[[int, int], None] = None) -> None:
    """Stock Futurehome DFU (docs/ai/original-radio-fw.md): get into the
    bootloader (enter_bootloader_efr32mg12), SoC DFU start (0x0007),
    XMODEM-CRC of the GBL, SoC DFU result (0x0008), SoC Main start (0x0009).
    Also resumes from a chip that is already sitting in the bootloader, e.g.
    after an interrupted transfer."""
    with SerialPort(port_path, 115200, rts=True) as port:
        enter_bootloader_efr32mg12(port, say)
        say("starting DFU")
        if fh_request_retry(port, 0x0007) != b"\x00":
            raise FlashError("SoC DFU start (0x0007) was not accepted")
        time.sleep(0.2)
        xmodem_send(port, image, progress)
        result = fh_wait_event(port, 0x0008, 60.0)
        if result is None:
            raise FlashError("no SoC DFU result (0x0008) after the transfer; "
                             "the chip stays in the bootloader")
        if result[:1] != b"\x00":
            raise FlashError(f"bootloader rejected the image: DFU result {result.hex(' ')}; "
                             "the chip stays in the bootloader")
        say("bootloader accepted the image; starting the application")
        if fh_request_retry(port, 0x0009) != b"\x00":
            raise FlashError("SoC Main start (0x0009) was not accepted; the chip is still "
                             "in the bootloader")
        deadline = time.monotonic() + 3.0
        while port.fill(deadline):  # boot messages
            pass


HCI_VS_SILABS_ENTER_BOOTLOADER = 0xFC18  # Silicon Labs controller: bootloader_rebootAndInstall()

TIOCSBRK = getattr(termios, "TIOCSBRK", 0x5427)  # missing from Python's termios
TIOCCBRK = getattr(termios, "TIOCCBRK", 0x5428)
BG22_HATCH_LEAD_S = 0.1  # break before nRESET
BG22_HATCH_HOLD_S = 3.0  # break after nRESET; the firmware's hold is up to about 1 s


def escape_hatch_efr32bg22(port_path: str) -> bool:
    """Hold a UART break (host TX low, so the module's PA06 low) across an
    nRESET pulse. Firmware built in tools/radio/firmware/efr32bg22 reboots into
    the bootloader if PA06 stays low at start-up; the stock bootloader and the
    stock NCP ignore it (tested on a hub). False if nRESET could not be pulsed."""
    with SerialPort(port_path, 115200) as port:
        fcntl.ioctl(port.fd, TIOCSBRK)
        try:
            time.sleep(BG22_HATCH_LEAD_S)
            if not pulse_reset(BG22_RESET_LINE):
                return False
            time.sleep(BG22_HATCH_HOLD_S)
        finally:
            fcntl.ioctl(port.fd, TIOCCBRK)
    return True


def enter_bootloader_efr32bg22(port_path: str, say: Callable[[str], None],
                               via: str = "auto") -> int:
    """Get the EFR32BG22 into its BGAPI UART DFU bootloader, or raise
    FlashError. Returns the bootloader version word (0 if the chip was already
    there and the version is not known).

    Stock BGAPI NCP: system_reset(1). HCI RCP (Gecko SDK 4.x Silicon Labs
    controller): vendor command 0xFC18, which calls bootloader_rebootAndInstall()
    without answering. Anything else, or `via="hatch"`: the UART-break escape
    hatch (escape_hatch_efr32bg22), which firmware from
    tools/radio/firmware/efr32bg22 honours (docs/ai/updating-to-bluetooth-HCI.md).
    """
    if via == "hatch":
        return _bg22_hatch(port_path, say)
    with SerialPort(port_path, 115200) as port:
        # Hello first: the bootloader ignores it, and the application never
        # sees a DFU-class command.
        port.write(bgapi_cmd(BGAPI_CLASS_SYSTEM, 0x00))  # system_hello
        if bgapi_wait(port, False, BGAPI_CLASS_SYSTEM, 0x00, 0.5) is None:
            if bgapi_dfu_ping(port):
                say("already in the BGAPI UART DFU bootloader")
                return 0
        else:
            say("BGAPI application running; sending system_reset(1)")
            port.flush_input()
            port.write(bgapi_cmd(BGAPI_CLASS_SYSTEM, 0x01, b"\x01"))
            version = bgapi_wait_dfu_boot(port, 3.0)
            if version is None:
                raise FlashError("system_reset(1) was sent, but no dfu_boot event came back")
            say(f"in the BGAPI UART DFU bootloader {_bgapi_bootloader_version(version)}")
            return version
    for baud in (115200, 460800):
        with SerialPort(port_path, baud) as port:
            port.write(hci_cmd(0x1001))
            if hci_wait_complete(port, 0x1001, 0.5) is None:
                continue
            say(f"HCI controller at {baud} baud; sending vendor command 0x{HCI_VS_SILABS_ENTER_BOOTLOADER:04X}")
            port.write(hci_cmd(HCI_VS_SILABS_ENTER_BOOTLOADER))
        # The bootloader always runs at 115200.
        with SerialPort(port_path, 115200) as port:
            version = bgapi_wait_dfu_boot(port, 3.0)
            if version is None and bgapi_dfu_ping(port):
                version = 0
            if version is None:
                raise FlashError(f"vendor command 0x{HCI_VS_SILABS_ENTER_BOOTLOADER:04X} was "
                                 "sent, but the BGAPI UART DFU bootloader did not answer")
            say("in the BGAPI UART DFU bootloader"
                + (f" {_bgapi_bootloader_version(version)}" if version else ""))
            return version
    return _bg22_hatch(port_path, say)


def _bg22_hatch(port_path: str, say: Callable[[str], None]) -> int:
    say("trying the escape hatch: UART break (PA06 low) held across an nRESET pulse")
    if not escape_hatch_efr32bg22(port_path):
        raise FlashError("the chip answers neither BGAPI, its DFU bootloader, nor HCI, and "
                         "nRESET could not be pulsed for the escape hatch "
                         "(needs a privileged container)")
    with SerialPort(port_path, 115200) as port:
        if bgapi_dfu_ping(port, timeout=1.0):
            say("in the BGAPI UART DFU bootloader (escape hatch)")
            return 0
    raise FlashError("the chip did not end up in the BGAPI UART DFU bootloader after the "
                     "escape hatch; the firmware on it does not have the hatch")


def leave_bootloader_efr32bg22(port_path: str, say: Callable[[str], None]) -> None:
    """Start the application from the BGAPI UART DFU bootloader. The 1.10.3
    bootloader on the hub leaves on dfu_reset(0). Raises FlashError if the
    bootloader is still there afterwards, e.g. because the application is
    erased or fails verification (then it sends dfu_boot again)."""
    with SerialPort(port_path, 115200) as port:
        if not bgapi_dfu_ping(port):
            raise FlashError("the BGAPI UART DFU bootloader does not answer")
        port.flush_input()
        port.write(bgapi_cmd(BGAPI_CLASS_DFU, BGAPI_DFU_RESET, b"\x00"))
        deadline = time.monotonic() + 3.0
        while True:
            msg = bgapi_read(port, deadline)
            if msg is None:
                break
            is_event, cls, cid, payload = msg
            if is_event and cls == BGAPI_CLASS_DFU and cid == BGAPI_EVT_DFU_BOOT_FAILURE:
                reason = struct.unpack_from("<H", payload)[0] if len(payload) >= 2 else -1
                raise FlashError(f"the bootloader refused to start the application "
                                 f"(dfu_boot_failure 0x{reason:04x}); it stays in DFU")
            if is_event and cls == BGAPI_CLASS_DFU and cid == BGAPI_EVT_DFU_BOOT:
                raise FlashError("the bootloader restarted itself instead of the application; "
                                 "the application is missing or invalid")
            if is_event and cls == BGAPI_CLASS_SYSTEM and cid == BGAPI_EVT_SYSTEM_BOOT:
                say("the BGAPI application booted")
                return
        # An HCI RCP sends nothing at boot; make sure the bootloader is gone.
        if bgapi_dfu_ping(port):
            raise FlashError("dfu_reset(0) was sent, but the chip is still in the bootloader")
        say("the bootloader is gone; the application started")


BG22_APP_BASE = 0x6000    # after the 24 kB Gecko bootloader (stock 1.10.3, read back 2026-12-04)
BG22_FLASH_END = 0x58000  # 352 kB, the smallest BG22
BG22_UPLOAD_CHUNK = 128   # dfu_flash_upload data bytes per packet (the bootloader takes up to 255)
GBL_PROG_TAGS = {"program", "erase-program"}


def gbl_prog_chunks(data: bytes) -> list:
    """(address, bytes) of every PROG/ERASEPROG tag, in file order."""
    out, off = [], 0
    while off + 8 <= len(data):
        tag, length = struct.unpack_from("<II", data, off)
        if GBL_TAG_NAMES.get(tag) in GBL_PROG_TAGS:
            out.append((struct.unpack_from("<I", data, off + 8)[0],
                        bytes(data[off + 12:off + 8 + length])))
        off += 8 + length
    return out


def check_gbl_efr32bg22(data: bytes) -> GblInfo:
    """Refuse a GBL that could leave the BG22 unrecoverable when the upload
    stops half-way. BGAPI UART DFU writes in place, so the image must:
    - use only plain tags (header type 0, application, program, end);
    - stay inside the application area;
    - leave the reset vector (BG22_APP_BASE + 4) erased until a last 4-byte
      program tag, as `gbl.py create --vector-last` writes it. Until that
      tag lands, the bootloader finds an erased reset vector and stays in DFU.
    """
    info = parse_gbl(data)
    allowed = {"header", "application", "program", "end"}
    if set(info.tags) - allowed:
        raise FlashError(f"GBL has tags this flasher does not allow: "
                         f"{', '.join(sorted(set(info.tags) - allowed))}")
    if struct.unpack_from("<I", data, 12)[0] != 0:
        raise FlashError("GBL header type is not 0 (plain)")
    chunks = gbl_prog_chunks(data)
    if len(chunks) < 2:
        raise FlashError("GBL does not write its reset vector last (build it with "
                         "gbl.py create --vector-last)")
    for addr, body in chunks:
        if addr < BG22_APP_BASE or addr + len(body) > BG22_FLASH_END:
            raise FlashError(f"GBL writes 0x{addr:x}-0x{addr + len(body):x}, outside the "
                             f"application area 0x{BG22_APP_BASE:x}-0x{BG22_FLASH_END:x}")
    vec_addr, vec = chunks[-1]
    if vec_addr != BG22_APP_BASE + 4 or len(vec) != 4 or vec == b"\xff" * 4:
        raise FlashError("GBL does not end with the reset vector on its own (build it with "
                         "gbl.py create --vector-last)")
    first = [c for c in chunks[:-1] if c[0] == BG22_APP_BASE]
    if len(first) != 1 or first[0][1][4:8] != b"\xff" * 4 or len(first[0][1]) < 64:
        raise FlashError("GBL's image at 0x6000 does not leave the reset vector erased")
    for addr, body in chunks[:-1]:
        if addr != BG22_APP_BASE and addr < BG22_APP_BASE + 8 and addr + len(body) > BG22_APP_BASE:
            raise FlashError("GBL writes over the vector table a second time")
    return info


def flash_efr32bg22(port_path: str, image: bytes, say: Callable[[str], None],
                    progress: Callable[[int, int], None] = None) -> None:
    """BGAPI UART DFU: get into the bootloader (enter_bootloader_efr32bg22),
    dfu_flash_upload the GBL in packets, dfu_flash_upload_finish, dfu_reset(0).
    The image is checked with check_gbl_efr32bg22 first (cmd_flash does it
    too). On any refusal the chip is left in DFU; run flash again."""
    check_gbl_efr32bg22(image)
    enter_bootloader_efr32bg22(port_path, say)
    with SerialPort(port_path, 115200) as port:
        if not bgapi_dfu_ping(port):
            raise FlashError("the BGAPI UART DFU bootloader does not answer")
        say("uploading")
        total = (len(image) + BG22_UPLOAD_CHUNK - 1) // BG22_UPLOAD_CHUNK
        for i in range(total):
            chunk = image[i * BG22_UPLOAD_CHUNK:(i + 1) * BG22_UPLOAD_CHUNK]
            port.write(bgapi_cmd(BGAPI_CLASS_DFU, 0x02, bytes([len(chunk)]) + chunk))
            rsp = bgapi_wait(port, False, BGAPI_CLASS_DFU, 0x02, 3.0)
            if rsp is None:
                raise FlashError(f"no answer to dfu_flash_upload {i + 1}/{total}; "
                                 "the chip stays in DFU")
            if rsp[:2] != b"\x00\x00":
                raise FlashError(f"bootloader rejected the image at packet {i + 1}/{total} "
                                 f"(0x{struct.unpack_from('<H', rsp)[0]:04x}); the chip stays in DFU")
            if progress:
                progress(i + 1, total)
        port.write(bgapi_cmd(BGAPI_CLASS_DFU, 0x03))
        rsp = bgapi_wait(port, False, BGAPI_CLASS_DFU, 0x03, 5.0)
        if rsp is None or rsp[:2] != b"\x00\x00":
            raise FlashError("dfu_flash_upload_finish did not report success"
                             + (f" (0x{struct.unpack_from('<H', rsp)[0]:04x})" if rsp else "")
                             + "; the chip stays in DFU")
    say("bootloader accepted the image; starting the application")
    leave_bootloader_efr32bg22(port_path, say)


# --------------------------------------------------------------------------
# NVM backup
# --------------------------------------------------------------------------

ZW_FUNC_NVM_BACKUP_RESTORE = 0x2E
ZW_FUNC_RF_RECEIVE_MODE = 0x10
ZW_FUNC_SOFT_RESET = 0x08
ZW_NVM_OPEN, ZW_NVM_READ, ZW_NVM_WRITE, ZW_NVM_CLOSE = 0, 1, 2, 3
ZW_NVM_CHUNK = 32
ZW_NVM_SIZE = 0xC000
NVM3_PAGE = 0x800
NVM3_PAGE_HEADER = 20
NVM3_PAGE_MAGIC = bytes.fromhex("01009ab2")
ZW_PROTOCOL_VERSION_KEY = 0x50000


def zw_nvm(port: SerialPort, op: int, length: int = 0, offset: int = 0,
           data: bytes = b"") -> bytes:
    r = zw_request(port, ZW_FUNC_NVM_BACKUP_RESTORE, timeout=2.0,
                   params=bytes([op, length]) + struct.pack(">H", offset) + data)
    if r is None or len(r) < 4:
        raise FlashError(f"Z-Wave NVM: no answer to operation {op} at offset {offset}")
    return r


def zw_nvm_open(port: SerialPort) -> int:
    """Open the NVM and return its size. The radio is off until the close."""
    port.write(bytes([ZW_ACK]))  # settle a frame the module may be waiting on
    r = zw_nvm(port, ZW_NVM_OPEN)
    if r[0] == 0 and r[2:4] == b"\0\0":
        # Left open by an interrupted run: the module then reports no size.
        zw_nvm(port, ZW_NVM_CLOSE)
        r = zw_nvm(port, ZW_NVM_OPEN)
    if r[0] != 0:
        raise FlashError(f"Z-Wave NVM: open failed with status 0x{r[0]:02x}")
    return struct.unpack_from(">H", r, 2)[0]


def zw_nvm_backup(port: SerialPort) -> bytes:
    """Read the controller's whole NVM (network, nodes, keys) with
    FUNC_ID_NVM_BACKUP_RESTORE (0x2E), as zw_programmer -r does. The radio
    is off between open and close; close is always sent."""
    size = zw_nvm_open(port)
    data = bytearray()
    try:
        while len(data) < size:
            r = zw_nvm(port, ZW_NVM_READ, min(ZW_NVM_CHUNK, size - len(data)), len(data))
            if r[0] not in (0x00, 0xFF):  # 0xFF: end of file
                raise FlashError(f"NVM backup: read at {len(data)} failed with status 0x{r[0]:02x}")
            data += r[4:4 + r[1]]
            if r[0] == 0xFF or not r[1]:
                break
    finally:
        zw_nvm(port, ZW_NVM_CLOSE)
    if not size or len(data) != size:
        raise FlashError(f"NVM backup: got {len(data)} of {size} bytes")
    return bytes(data)


def nvm3_objects(page: bytes):
    """(key, data) of each object in an NVM3 page, as @zwave-js/nvmedit reads
    them. Raises FlashError at the first damaged header."""
    off = NVM3_PAGE_HEADER
    while off + 4 <= len(page):
        h = int.from_bytes(page[off:off + 4], "little")
        if h == 0xFFFFFFFF:
            return
        kind, head, bits = h & 0x7F, 4, 27
        size = {2: 204}.get(kind, max(kind - 7, 0))  # 2: a counter
        if kind in (0, 1):  # large: the length is in a second word
            h = int.from_bytes(page[off:off + 8], "little")
            size, head, bits = (h >> 32) & 0x3FFFFFF, 8, 58
        # The Berger code on top counts the zeros in the bits below it.
        zeros = bits - bin(h & ((1 << bits) - 1)).count("1")
        if h >> bits != zeros or off + head + size > len(page):
            raise FlashError("damaged NVM3 data")
        yield (h >> 7) & 0xFFFFF, page[off + head:off + head + size]
        off += head + (size + 3 & ~3)


def check_zw_nvm(data: bytes) -> str:
    """Check that a backup can be written back, and return the protocol
    version it belongs to.

    The last word must be blank. Writing it makes the firmware erase the flash
    page after the NVM, which can hold the bootloader's keys (Z-Wave JS warns
    about this too). There is deliberately no way around this check."""
    if len(data) != ZW_NVM_SIZE:
        raise FlashError(f"a ZGM130S backup is {ZW_NVM_SIZE} bytes, not {len(data)}")
    versions = set()
    for off in range(0, len(data), NVM3_PAGE):
        page = data[off:off + NVM3_PAGE]
        if page[:4] != NVM3_PAGE_MAGIC:
            raise FlashError(f"not a ZGM130S backup: no NVM3 page at 0x{off:x}")
        versions |= {bytes(v) for key, v in nvm3_objects(page) if key == ZW_PROTOCOL_VERSION_KEY}
    if len(versions) != 1 or len(min(versions)) != 4:
        raise FlashError("can't tell which Z-Wave firmware version this backup is from")
    if data[-4:] != b"\xff" * 4:
        raise FlashError("this backup uses the very end of the NVM, which is not safe to "
                         "write back as it is. Restore it with Z-Wave JS, which converts it")
    patch, minor, major, _format = min(versions)
    return f"{major}.{minor}.{patch}"


def zw_nvm_write(port: SerialPort, data: bytes, say: Callable[[str], None]) -> None:
    """Write a backup that passed check_zw_nvm(). In order from the start: the
    firmware erases each page when a write reaches it. The blank end is left
    out, so no write reaches the end of the NVM. Every page has a header, so
    the last one is still erased."""
    used = len(data.rstrip(b"\xff")) + 3 & ~3
    if len(data) != ZW_NVM_SIZE or used >= ZW_NVM_SIZE:
        raise FlashError("refusing to write the end of the NVM")
    size = zw_nvm_open(port)
    try:
        if size != len(data):
            raise FlashError(f"the chip's NVM is {size} bytes, not {len(data)}")
        for off in range(0, used, ZW_NVM_CHUNK):
            chunk = data[off:min(off + ZW_NVM_CHUNK, used)]
            r = zw_nvm(port, ZW_NVM_WRITE, len(chunk), off, chunk)
            if r[0] != 0 or r[1] != len(chunk):
                raise FlashError(f"NVM restore: write at {off} failed with status 0x{r[0]:02x}")
            if off % 0x1000 == 0:
                say(f"  {100 * off // used:3d}%  block {off // ZW_NVM_CHUNK}")
    finally:
        zw_nvm(port, ZW_NVM_CLOSE)


def zw_nvm_restore(port: SerialPort, data: bytes, say: Callable[[str], None]) -> None:
    """Write, read back, and only then restart the chip: its firmware keeps
    running meanwhile, so a bad write can be repeated. Restarting on a half-written NVM might leave it silent."""
    if zw_request(port, ZW_FUNC_RF_RECEIVE_MODE, params=b"\0") != b"\x01":
        raise FlashError("could not turn the Z-Wave radio off; nothing was written")
    for attempt in range(1, 4):
        try:
            say(f"writing the backup, attempt {attempt}")
            zw_nvm_write(port, data, say)
            say("reading it back")
            if zw_nvm_backup(port) == data:
                break
            say("the NVM differs from the backup")
        except FlashError as e:
            say(str(e))
    else:
        raise FlashError("THE Z-WAVE NVM IS INCOMPLETE. Keep the hub powered, leave Z-Wave JS "
                         "stopped, and run the restore again")
    say("the NVM matches the backup; restarting the chip")
    port.write(zw_frame(ZW_FUNC_SOFT_RESET))
    deadline = time.monotonic() + 15
    time.sleep(1.5)
    while time.monotonic() < deadline:
        if probe_zwave(port, ProbeContext()):
            return
    raise FlashError("the backup was written, but the chip does not answer after its restart")


# The EFR32MG12's NVM3 area, the same in the stock firmware and our NCP
# (docs/ai/updating-to-zigbee-EZSP-NCP.md, "Leftover NVM3 data").
MG12_NVM3_START, MG12_NVM3_END = 0xF7000, 0x100000
MG12_NVM3_SIZE = MG12_NVM3_END - MG12_NVM3_START
MG12_NVM3_PAGE = 0x800
MG12_READER_READ = 0x1F00
MG12_READER_CHUNK = 128


def mg12_nvm_read(port: SerialPort) -> bytes:
    """Read the NVM3 area through our NVM reader firmware."""
    data = bytearray()
    for addr in range(MG12_NVM3_START, MG12_NVM3_END, MG12_READER_CHUNK):
        want = b"\x00" + struct.pack("<I", addr)
        for _attempt in range(3):
            r = fh_request(port, MG12_READER_READ,
                           payload=struct.pack("<IB", addr, MG12_READER_CHUNK))
            if r and r[:5] == want and len(r) == 5 + MG12_READER_CHUNK:
                break
        else:
            raise FlashError(f"the NVM reader did not answer a read at 0x{addr:x}")
        data += r[5:]
    return bytes(data)


def read_twice(read: Callable[[], bytes]) -> bytes:
    """The 8-bit frame checksums can miss an error, so read everything twice."""
    first, second = read(), read()
    if first != second:
        raise FlashError("two reads of the NVM differ")
    return first


def check_gbl_mg12_nvm_reader(image: bytes) -> None:
    """A GBL that touches NVM3 would destroy what it is meant to save."""
    parse_gbl(image)
    for addr, body in gbl_prog_chunks(image):
        if addr + len(body) > MG12_NVM3_START:
            raise FlashError(f"this GBL writes up to 0x{addr + len(body):x}, into the NVM3 area")
    if b"cube-nvm-reader\x00" not in image:
        raise FlashError("not the NVM reader (firmware/efr32mg12/nvm-reader)")


def gbl_with_nvm3(image: bytes, nvm3: bytes) -> bytes:
    """`image` plus a PROG tag that writes an NVM3 backup. The bootloader
    erases each page before it writes it. NVM3 goes first, so an interrupted
    upload never leaves an application running on half of it."""
    info = parse_gbl(image)
    if len(nvm3) != MG12_NVM3_SIZE:
        raise FlashError(f"an EFR32MG12 NVM3 backup is {MG12_NVM3_SIZE} bytes, not {len(nvm3)}")
    chunks = gbl_prog_chunks(image)
    plain = {"header", "application", "program", "erase-program", "end"}
    if set(info.tags) - plain or not chunks or any(addr + len(body) > MG12_NVM3_START for addr, body in chunks):
        raise FlashError("--nvm3 needs a plain, unsigned GBL that leaves the NVM3 area alone")
    off = 0
    while GBL_TAG_NAMES.get(struct.unpack_from("<I", image, off)[0]) not in GBL_PROG_TAGS:
        off += 8 + struct.unpack_from("<I", image, off + 4)[0]
    prog = struct.pack("<III", 0xFE0101FE, 4 + len(nvm3), MG12_NVM3_START) + nvm3
    out = image[:off] + prog + image[off:-4]
    return out + struct.pack("<I", zlib.crc32(out))


def write_private(path: str, data: bytes) -> None:
    """Write a new file readable by its owner only, complete or not at all."""
    tmp = path + ".tmp"
    with contextlib.suppress(FileNotFoundError):
        os.unlink(tmp)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.rename(tmp, path)
    d = os.open(os.path.dirname(os.path.abspath(path)), os.O_RDONLY)
    try:
        os.fsync(d)
    finally:
        os.close(d)


@dataclasses.dataclass
class Flasher:
    fn: Callable
    warning: str


FLASHERS = {
    "efr32bg22": Flasher(
        flash_efr32bg22,
        "The stock BGAPI NCP on this chip cannot be put back: there is no copy of it. This "
        "tool gets back into the bootloader from the stock NCP, from a Silicon Labs HCI RCP "
        "(vendor command 0xFC18) and from firmware built in tools/radio/firmware/efr32bg22 "
        "(UART-break escape hatch). Any other firmware may leave the chip reachable only "
        "over SWD."),
    "efr32mg12": Flasher(
        flash_efr32mg12,
        "This tool gets back into the bootloader from the stock Futurehome firmware, from "
        "any EZSP NCP (launchStandaloneBootloader), from an OpenThread RCP built with "
        "bootloader support (Spinel RESET), and from firmware built in "
        "tools/radio/firmware/efr32mg12 (PA4 escape hatch). Any other firmware may leave "
        "the chip reachable only over SWD."),
}


def format_result(r: dict) -> str:
    lines = [f"{r['chip']}  [{r['port'] or '-'}]  power: {r['power']}"]
    d = r["detected"]
    if d:
        head = f"  {d['firmware']}"
        if d["version"]:
            head += f", version {d['version']}"
        if d["stock"]:
            head += "  (stock Futurehome firmware)"
        lines.append(head)
        if r.get("reset"):
            lines.append("    (answered only after an nRESET pulse)")
        lines.append(f"    protocol: {d['protocol']} @ {d['baud']} baud")
        for k, v in d["details"].items():
            lines.append(f"    {k}: {v}")
    else:
        lines.append(f"  not identified: {r['error']}")
    return "\n".join(lines)


def cmd_detect(args, ap) -> int:
    overrides = {}
    for spec in args.port:
        key, sep, path = spec.partition("=")
        if not sep or key not in {r.key for r in RADIOS}:
            ap.error(f"--port wants CHIP=PATH with CHIP one of {', '.join(r.key for r in RADIOS)}")
        overrides[key] = path

    ctx = ProbeContext(allow_reset=not args.no_reset)
    results = []
    for radio in RADIOS:
        if args.radio and radio.key not in args.radio:
            continue
        port = overrides.get(radio.key) or radio.find_port()
        r = detect_radio(radio, port, ctx, force=args.force)
        results.append(r)
        if not args.json:
            print(format_result(r), flush=True)
    if args.json:
        print(json.dumps(results, indent=2))
    return 0 if all(r["detected"] for r in results) else 1


def cmd_flash(args, ap) -> int:
    radio = next(r for r in RADIOS if r.key == args.chip)
    flasher = FLASHERS[radio.key]
    try:
        with open(args.image, "rb") as f:
            image = f.read()
        if args.nvm3:
            if radio.key != "efr32mg12":
                raise FlashError("--nvm3 is for the efr32mg12 only")
            with open(args.nvm3, "rb") as f:
                image = gbl_with_nvm3(image, f.read())
        info = check_gbl_efr32bg22(image) if radio.key == "efr32bg22" else parse_gbl(image)
    except (OSError, FlashError) as e:
        print(f"error: {args.image}: {e}", file=sys.stderr)
        return 2
    print(f"Image: {args.image}\n  {info.describe()}")

    port = args.port or radio.find_port()
    if port is None or not os.path.exists(port):
        print(f"error: {radio.chip}: serial port not found", file=sys.stderr)
        return 2
    if power_state(radio) == "off":
        print(f"error: {radio.chip} is unpowered (power-on overlay not applied)", file=sys.stderr)
        return 2
    users = [u for u in port_users(port) if not u.endswith(f"(pid {os.getpid()})")]
    if users and not args.force:
        print(f"error: {port} is in use by {', '.join(users)}; stop it or pass --force",
              file=sys.stderr)
        return 2

    # An unattended --only-stock run has to identify the chip, so it may reset
    # a silent one.
    before = detect_radio(radio, port, ProbeContext(allow_reset=args.only_stock), force=True)
    print("Now on the chip:\n" + format_result(before))
    if args.only_stock:
        now = before["detected"]
        # The stock BG22 NCP gives its version only in the boot event. Without
        # it, stock can't be told from another BGAPI build.
        if not now or (now["protocol"] == "bgapi" and not now["version"]):
            print("error: --only-stock: can't tell what the chip runs; not flashed",
                  file=sys.stderr)
            return 1
        # A BG22 waiting in DFU is what an interrupted upload leaves behind,
        # and the NVM reader is what nvm-backup leaves on the MG12.
        if not now["stock"] and now["protocol"] not in ("bgapi-dfu", "cube-nvm-reader"):
            print("--only-stock: not stock firmware; left alone.")
            return 0
    print(f"\nWarning: {flasher.warning}")
    if not args.yes:
        if not sys.stdin.isatty():
            print("error: not a terminal; pass --yes to flash without asking", file=sys.stderr)
            return 2
        if input(f"Type 'yes' to write this image to the {radio.chip}: ").strip() != "yes":
            print("Not flashed.")
            return 1

    last = [-1]

    def progress(n, total):
        pct = n * 100 // total
        if pct // 10 != last[0] // 10 or n == total:
            print(f"  {pct:3d}%  block {n}/{total}", flush=True)
            last[0] = pct

    start = time.monotonic()
    try:
        flasher.fn(port, image, lambda m: print(m, flush=True), progress)
    except (FlashError, OSError) as e:
        print(f"error: flashing failed: {e}", file=sys.stderr)
        print("Run 'detect' to see the chip's state; a chip left in its "
              "bootloader can be flashed again.", file=sys.stderr)
        return 1
    print(f"Flashed in {time.monotonic() - start:.0f} s.")

    after = detect_radio(radio, port, ProbeContext(), force=True)
    print("Now on the chip:\n" + format_result(after))
    return 0 if after["detected"] else 1


def cmd_bootloader(args, ap) -> int:
    radio = next(r for r in RADIOS if r.key == args.chip)
    port_path = args.port or radio.find_port()
    if port_path is None or not os.path.exists(port_path):
        print(f"error: {radio.chip}: serial port not found", file=sys.stderr)
        return 2
    users = [u for u in port_users(port_path) if not u.endswith(f"(pid {os.getpid()})")]
    if users and not args.force:
        print(f"error: {port_path} is in use by {', '.join(users)}; stop it or pass --force",
              file=sys.stderr)
        return 2
    say = lambda m: print(m, flush=True)  # noqa: E731
    try:
        if radio.key == "efr32bg22":
            enter_bootloader_efr32bg22(port_path, say, args.via)
            print("The chip waits in the bootloader. 'run efr32bg22' starts the application.")
            return 0
        with SerialPort(port_path, 115200, rts=True) as port:
            enter_bootloader_efr32mg12(port, say, args.via)
    except (FlashError, OSError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    print("The chip waits in the bootloader. 'flash' writes an image from here.")
    return 0


def cmd_run(args, ap) -> int:
    radio = next(r for r in RADIOS if r.key == args.chip)
    port_path = args.port or radio.find_port()
    if port_path is None or not os.path.exists(port_path):
        print(f"error: {radio.chip}: serial port not found", file=sys.stderr)
        return 2
    users = [u for u in port_users(port_path) if not u.endswith(f"(pid {os.getpid()})")]
    if users and not args.force:
        print(f"error: {port_path} is in use by {', '.join(users)}; stop it or pass --force",
              file=sys.stderr)
        return 2
    try:
        leave_bootloader_efr32bg22(port_path, lambda m: print(m, flush=True))
    except (FlashError, OSError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0


def cmd_nvm_backup(args, ap) -> int:
    radio = next(r for r in RADIOS if r.key == args.chip)
    reader = None
    if radio.key == "efr32mg12":
        if not args.reader:
            ap.error("nvm-backup efr32mg12 needs --reader cube-nvm-reader.gbl")
        try:
            with open(args.reader, "rb") as f:
                reader = f.read()
            check_gbl_mg12_nvm_reader(reader)
        except (OSError, FlashError) as e:
            print(f"error: {args.reader}: {e}", file=sys.stderr)
            return 2
    if os.path.exists(args.out):
        print(f"error: {args.out} exists; not overwriting it", file=sys.stderr)
        return 2
    port_path = args.port or radio.find_port()
    if port_path is None or not os.path.exists(port_path):
        print(f"error: {radio.chip}: serial port not found", file=sys.stderr)
        return 2
    users = [u for u in port_users(port_path) if not u.endswith(f"(pid {os.getpid()})")]
    if users and not args.force:
        print(f"error: {port_path} is in use by {', '.join(users)}; stop it or pass --force",
              file=sys.stderr)
        return 2

    say = lambda m: print(m, flush=True)  # noqa: E731
    try:
        if reader is None:
            with SerialPort(port_path, 115200) as port:
                data = read_twice(lambda: zw_nvm_backup(port))
        else:
            before = detect_radio(radio, port_path, ProbeContext(), force=True)
            say("Now on the chip:\n" + format_result(before))
            now = before["detected"]
            if not now:
                raise FlashError("can't tell what the chip runs; not touched")
            if now["protocol"] != "cube-nvm-reader":
                if args.only_stock and not now["stock"]:
                    say("--only-stock: not stock firmware; left alone, no backup made.")
                    return 0
                if not args.yes:
                    if not sys.stdin.isatty():
                        print("error: not a terminal; pass --yes to flash the NVM reader "
                              "without asking", file=sys.stderr)
                        return 2
                    if input("This replaces the chip's firmware with the NVM reader. Flash the "
                             "firmware you want afterwards. Type 'yes': ").strip() != "yes":
                        print("Nothing done.")
                        return 1
                flash_efr32mg12(port_path, reader, say)
            with SerialPort(port_path, 115200, rts=True) as port:
                ver = fh_request_retry(port, 0x0002)
                if not ver or ver[:4] != b"cube":
                    raise FlashError("the NVM reader does not answer")
                say("reading NVM3")
                data = read_twice(lambda: mg12_nvm_read(port))
        write_private(args.out, data)
    except (FlashError, OSError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    print(f"Wrote {len(data)} bytes to {args.out}, SHA-256 {hashlib.sha256(data).hexdigest()}")
    if data == b"\xff" * len(data):
        print("The NVM is empty.")
    print("It holds the network's keys: keep it private.")
    return 0


def cmd_nvm_restore(args, ap) -> int:
    radio = next(r for r in RADIOS if r.key == args.chip)
    try:
        with open(args.backup, "rb") as f:
            data = f.read()
        version = check_zw_nvm(data)
    except (OSError, FlashError) as e:
        print(f"error: {e}. Nothing was written.", file=sys.stderr)
        return 2
    if os.path.exists(args.save):
        print(f"error: {args.save} exists; not overwriting it", file=sys.stderr)
        return 2
    port_path = args.port or radio.find_port()
    if port_path is None or not os.path.exists(port_path):
        print(f"error: {radio.chip}: serial port not found", file=sys.stderr)
        return 2
    users = [u for u in port_users(port_path) if not u.endswith(f"(pid {os.getpid()})")]
    if users and not args.force:
        print(f"error: {port_path} is in use by {', '.join(users)}; stop it or pass --force",
              file=sys.stderr)
        return 2
    if not args.yes:
        if not sys.stdin.isatty():
            print("error: not a terminal; pass --yes to restore without asking", file=sys.stderr)
            return 2
        if input("This replaces the Z-Wave network on the chip. Losing power meanwhile can "
                 "break the chip for good. Type 'yes': ").strip() != "yes":
            print("Nothing done.")
            return 1

    say = lambda m: print(m, flush=True)  # noqa: E731
    handlers = {}
    try:
        with SerialPort(port_path, 115200) as port:
            # The version comes from the running firmware, not from the chip's
            # NVM, so that a restore can follow one that was interrupted.
            now = probe_zwave(port, ProbeContext())
            running = now and now.details.get("protocol_version")
            if running != version:
                raise FlashError(f"the backup is from Z-Wave {version}, but the chip runs "
                                 f"{running or 'something else'}. Nothing was written")
            say("saving what is on the chip now")
            current = read_twice(lambda: zw_nvm_backup(port))
            write_private(args.save, current)
            if current == data:
                say("The chip already holds this backup. Nothing was written.")
                return 0
            for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
                handlers[sig] = signal.signal(sig, signal.SIG_IGN)
            zw_nvm_restore(port, data, say)
    except (FlashError, OSError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    finally:
        for sig, handler in handlers.items():
            signal.signal(sig, handler)
    print("Restored.")
    return 0


def main(argv=None) -> int:
    global VERBOSE
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("detect", help="identify the firmware on each radio")
    d.add_argument("--radio", choices=[r.key for r in RADIOS], action="append",
                   help="only probe this chip (repeatable)")
    d.add_argument("--port", action="append", default=[], metavar="CHIP=PATH",
                   help="override a chip's serial port, e.g. efr32mg12=/dev/ttyUSB1")
    d.add_argument("--no-reset", action="store_true",
                   help="never reset a chip: no BGAPI 2.x version, no nRESET retry")
    d.add_argument("--force", action="store_true",
                   help="probe even if another process has the port open")
    d.add_argument("--json", action="store_true", help="machine-readable output")
    d.add_argument("-v", "--verbose", action="store_true", help="hex dump traffic to stderr")

    f = sub.add_parser("flash", help="write a GBL image through the chip's stock bootloader")
    f.add_argument("chip", choices=sorted(FLASHERS), help="chip to flash")
    f.add_argument("image", help="GBL file")
    f.add_argument("--port", metavar="PATH", help="override the chip's serial port")
    f.add_argument("--yes", action="store_true", help="do not ask for confirmation")
    f.add_argument("--only-stock", action="store_true",
                   help="flash only a chip that runs its stock firmware or waits in the stock "
                        "bootloader; leave any other firmware alone and exit 0")
    f.add_argument("--force", action="store_true",
                   help="flash even if another process has the port open")
    f.add_argument("-v", "--verbose", action="store_true", help="hex dump traffic to stderr")

    f.add_argument("--nvm3", metavar="BACKUP",
                   help="also write this NVM3 backup, made with nvm-backup (efr32mg12)")

    n = sub.add_parser("nvm-backup", help="save a chip's NVM (its network and keys) to a file")
    n.add_argument("chip", choices=["efr32mg12", "zgm130s"], help="chip to read")
    n.add_argument("out", help="file to write; must not exist")
    n.add_argument("--reader", metavar="GBL",
                   help="NVM reader firmware to put on the efr32mg12; it stays there until "
                        "another firmware is flashed")
    n.add_argument("--only-stock", action="store_true",
                   help="efr32mg12: leave a chip that runs other than stock firmware alone "
                        "and exit 0 without a backup")
    n.add_argument("--port", metavar="PATH", help="override the chip's serial port")
    n.add_argument("--yes", action="store_true", help="do not ask for confirmation")
    n.add_argument("--force", action="store_true",
                   help="go ahead even if another process has the port open")
    n.add_argument("-v", "--verbose", action="store_true", help="hex dump traffic to stderr")

    w = sub.add_parser("nvm-restore", help="write a backup of the Z-Wave NVM back. Z-Wave JS "
                                           "is the better way")
    w.add_argument("chip", choices=["zgm130s"], help="chip to write")
    w.add_argument("backup", help="file made with nvm-backup")
    w.add_argument("--save", metavar="OUT", required=True,
                   help="first save the chip's current NVM here; must not exist")
    w.add_argument("--port", metavar="PATH", help="override the chip's serial port")
    w.add_argument("--yes", action="store_true", help="do not ask for confirmation")
    w.add_argument("--force", action="store_true",
                   help="go ahead even if another process has the port open")
    w.add_argument("-v", "--verbose", action="store_true", help="hex dump traffic to stderr")

    b = sub.add_parser("bootloader", help="reboot a chip into its bootloader and leave it there")
    b.add_argument("chip", choices=["efr32bg22", "efr32mg12"], help="chip to switch")
    b.add_argument("--via", choices=["auto", "hatch"], default="auto",
                   help="auto: use what the running firmware offers, falling back to the "
                        "escape hatch; hatch: escape hatch with nRESET only (EFR32MG12: "
                        "PA4 low; EFR32BG22: UART break)")
    b.add_argument("--port", metavar="PATH", help="override the chip's serial port")
    b.add_argument("--force", action="store_true",
                   help="go ahead even if another process has the port open")
    b.add_argument("-v", "--verbose", action="store_true", help="hex dump traffic to stderr")

    r = sub.add_parser("run", help="leave the bootloader and start the application")
    r.add_argument("chip", choices=["efr32bg22"], help="chip to switch")
    r.add_argument("--port", metavar="PATH", help="override the chip's serial port")
    r.add_argument("--force", action="store_true",
                   help="go ahead even if another process has the port open")
    r.add_argument("-v", "--verbose", action="store_true", help="hex dump traffic to stderr")

    args = ap.parse_args(argv)
    VERBOSE = args.verbose
    return {"detect": cmd_detect, "flash": cmd_flash, "bootloader": cmd_bootloader,
            "run": cmd_run, "nvm-backup": cmd_nvm_backup,
            "nvm-restore": cmd_nvm_restore}[args.cmd](args, ap)


if __name__ == "__main__":
    sys.exit(main())
