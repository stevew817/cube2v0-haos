#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Offline tests for cube_radio.py: framing against byte vectors captured from
the stock firmware (docs/ai/original-radio-fw.md), and the whole detect path
against simulated radios on a pty.

    python3 tools/radio/test_cube_radio.py

AI-assisted: written with Claude Code.
"""

import contextlib
import os
import select
import struct
import sys
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "firmware"))
import cube_radio as cr  # noqa: E402
import gbl  # noqa: E402


# --------------------------------------------------------------------------
# Simulated radios
# --------------------------------------------------------------------------


class FakeRadio:
    """Runs `handle(rx_bytes) -> tx_bytes` on the master side of a pty."""

    def __init__(self):
        self.master, slave = os.openpty()
        self.path = os.ttyname(slave)
        self._slave = slave  # keep open so the master never sees EIO
        self.rx = bytearray()
        self._stop = False
        self._t = threading.Thread(target=self._run, daemon=True)
        self._t.start()

    def _run(self):
        while not self._stop:
            r, _, _ = select.select([self.master], [], [], 0.05)
            if not r:
                continue
            try:
                data = os.read(self.master, 4096)
            except OSError:
                continue
            self.rx += data
            out = self.handle()
            if out:
                os.write(self.master, out)

    def handle(self) -> bytes:
        raise NotImplementedError

    def close(self):
        self._stop = True
        self._t.join()
        os.close(self.master)
        os.close(self._slave)


class SilentRadio(FakeRadio):
    def handle(self):
        self.rx.clear()
        return b""


class CanFloodRadio(FakeRadio):
    """Floods Z-Wave CAN (0x18) unceasingly. zw_request resets its deadline on
    every CAN, so without a hard cap this wedges a probe forever."""

    def _run(self):
        while not self._stop:
            try:
                os.write(self.master, b"\x18" * 16)
            except OSError:
                return
            time.sleep(0.01)

    def handle(self):
        return b""


class StockBgapi(FakeRadio):
    BOOT = bytes.fromhex("a0 12 01 00 02 00 0d 00 09 00 95 01 03 00 0a 01 01 00 a7 01 5b bf")

    def handle(self):
        out = b""
        while len(self.rx) >= 4:
            n = ((self.rx[0] & 7) << 8) | self.rx[1]
            if len(self.rx) < 4 + n:
                break
            cmd = bytes(self.rx[:4 + n])
            del self.rx[:4 + n]
            if cmd == bytes.fromhex("20 00 01 00"):
                out += bytes.fromhex("20 02 01 00 00 00")
            elif cmd == bytes.fromhex("20 00 01 1b"):
                out += bytes.fromhex("20 02 01 1b 83 01")
            elif cmd == bytes.fromhex("20 00 01 03"):
                out += bytes.fromhex("20 06 01 03 eb 12 08 b3 5b 4c")
            elif cmd == bytes.fromhex("20 01 01 01 00"):
                out += self.BOOT
        return out


def bg22_app_image(size=1000) -> bytes:
    """A Cortex-M image gbl.py accepts: SP, reset vector, word 13 pointing to
    ApplicationProperties_t (version 1, unsigned)."""
    img = bytearray(size)
    struct.pack_into("<II", img, 0, 0x20008000, 0x6101)
    struct.pack_into("<I", img, 13 * 4, 0x6000 + 0x80)
    img[0x80:0x90] = gbl.APP_PROPERTIES_MAGIC
    struct.pack_into("<II", img, 0x90, 0x0101, 0)
    for i in range(0x100, size):
        img[i] = i & 0xFF
    return bytes(img)


class Bg22Dfu(FakeRadio):
    """EFR32BG22 with the stock 1.10.3 BGAPI UART DFU bootloader in front of
    either the stock BGAPI NCP ("bgapi"), our HCI RCP ("hci") or no valid
    application ("none"). Starts in `mode` ("app" or "dfu").

    The bootloader accepts dfu_flash_upload and writes PROG tags into a model
    of the application flash as they complete (a write starting on an 8 kB
    page erases it first), like the real BGAPI UART DFU parser. `vectors`
    records the reset vector after each tag, `cut_after` stops answering
    after that many upload packets (power cut), and a finished upload makes
    the HCI RCP the application."""

    BOOT = StockBgapi.BOOT
    DFU_BOOT = bytes.fromhex("a0 04 00 00 03 00 0a 01")  # captured on the hub
    PAGE = 0x2000

    def __init__(self, app="bgapi", mode="app", cut_after=None):
        self.app, self.mode, self.events = app, mode, []
        self.flash = bytearray(b"\xff" * 0x52000)
        if app != "none":
            self.flash[0:8] = struct.pack("<II", 0x20008000, 0x6101)
        self.upload, self.parsed, self.vectors, self.packets = bytearray(), 0, [], 0
        self.tag = None
        self.cut_after = cut_after
        super().__init__()

    def vector_erased(self):
        return self.flash[4:8] == b"\xff" * 4

    def _boot_app(self):
        if self.app == "none" or self.vector_erased():
            self.events.append("bootloader (no app)")
            self.mode = "dfu"
            return self.DFU_BOOT
        self.events.append("app")
        self.mode = "app"
        if self.app == "bgapi":
            return StockBgapi.BOOT
        return b""

    def hatch(self):
        """nRESET with PA06 held low: only our HCI RCP reboots into DFU."""
        self.events.append("hatch")
        if self.app == "hci":
            self.mode = "dfu"
            return self.DFU_BOOT
        return self._boot_app()

    def _parse_upload(self):
        """Stream like the bootloader's GBL parser: program data is written
        as it arrives, and a write that starts on a page boundary erases the
        page first."""
        while True:
            if self.tag is None:
                if len(self.upload) < self.parsed + 8:
                    return
                tag, n = struct.unpack_from("<II", self.upload, self.parsed)
                prog = tag in (gbl.TAG_PROG, gbl.TAG_ERASEPROG)
                if prog and len(self.upload) < self.parsed + 12:
                    return
                self.tag = [tag, n, self.parsed + (12 if prog else 8), self.parsed + 8 + n,
                            struct.unpack_from("<I", self.upload, self.parsed + 8)[0] - 0x6000
                            if prog else None]
            tag, n, pos, tag_end, addr = self.tag
            if addr is None:
                if len(self.upload) < tag_end:
                    return
            else:
                avail = min(len(self.upload), tag_end)
                for i in range(pos, avail):
                    a = addr + i - (tag_end - n + 4)
                    if a % self.PAGE == 0:
                        self.flash[a:a + self.PAGE] = b"\xff" * self.PAGE
                    self.flash[a] &= self.upload[i]
                self.tag[2] = avail
                if avail < tag_end:
                    return
                self.vectors.append(bytes(self.flash[4:8]))
            self.parsed, self.tag = tag_end, None

    def handle(self):
        out = b""
        while self.rx:
            if self.mode == "app" and self.app == "hci":
                if self.rx[0] != 0x01:
                    del self.rx[0]
                    continue
                if len(self.rx) < 4 or len(self.rx) < 4 + self.rx[3]:
                    break
                opcode = struct.unpack_from("<H", self.rx, 1)[0]
                del self.rx[:4 + self.rx[3]]
                if opcode == 0x1001:
                    out += bytes([0x04, 0x0E, 12, 1, 0x01, 0x10, 0x00, 13, 0x34, 0x12,
                                  13, 0xFF, 0x02, 0x78, 0x56])
                elif opcode == 0xFC18:  # no answer, straight into the bootloader
                    self.events.append("bootloader")
                    self.mode = "dfu"
                    out += self.DFU_BOOT
                continue
            # BGAPI framing, in the app or in the bootloader. The bootloader
            # drops bytes until a command header (0x20).
            if self.mode == "dfu" and self.rx[0] != 0x20:
                del self.rx[0]
                continue
            if len(self.rx) < 4:
                break
            n = ((self.rx[0] & 7) << 8) | self.rx[1]
            if len(self.rx) < 4 + n:
                break
            cmd = bytes(self.rx[:4 + n])
            del self.rx[:4 + n]
            if self.mode == "app":
                if cmd == bytes.fromhex("20 01 01 01 01"):
                    self.events.append("bootloader")
                    self.mode = "dfu"
                    out += self.DFU_BOOT
                elif cmd[:4] == bytes.fromhex("20 04 00 01"):
                    raise AssertionError("DFU command sent to the application")
                else:
                    self.rx[:0] = cmd
                    out += StockBgapi.handle(self)
            else:
                if cmd == bytes.fromhex("20 04 00 01 00 00 00 00"):
                    out += bytes.fromhex("20 02 00 01 00 00")
                elif cmd == bytes.fromhex("20 01 00 00 00"):
                    out += self._boot_app()
                elif cmd[2:4] == b"\x00\x02":  # dfu_flash_upload
                    self.packets += 1
                    if self.cut_after is not None and self.packets > self.cut_after:
                        continue  # power cut: nothing more is written or answered
                    self.upload += cmd[5:5 + cmd[4]]
                    self._parse_upload()
                    out += bytes.fromhex("20 02 00 02 00 00")
                elif cmd == bytes.fromhex("20 00 00 03"):  # dfu_flash_upload_finish
                    try:
                        cr.parse_gbl(bytes(self.upload))
                        ok = self.parsed == len(self.upload)
                    except cr.FlashError:
                        ok = False
                    if ok:
                        self.events.append("installed")
                        self.app = "hci"
                    out += bytes.fromhex("20 02 00 03") + (b"\x00\x00" if ok else b"\x03\x0b")
                    self.upload, self.parsed, self.tag = bytearray(), 0, None
                # anything else, system_hello included, gets no answer
        return out


class HciController(FakeRadio):
    """Drops bytes until a valid HCI command packet (0x01) starts."""

    def handle(self):
        out = b""
        while self.rx:
            if self.rx[0] != 0x01:
                del self.rx[0]
                continue
            if len(self.rx) < 4 or len(self.rx) < 4 + self.rx[3]:
                break
            opcode = struct.unpack_from("<H", self.rx, 1)[0]
            del self.rx[:4 + self.rx[3]]
            if opcode == 0x1001:
                params = bytes([1, 0x01, 0x10, 0x00, 13, 0x34, 0x12, 13, 0xFF, 0x02, 0x78, 0x56])
            elif opcode == 0x1009:
                params = bytes([1, 0x09, 0x10, 0x00]) + bytes.fromhex("eb 12 08 b3 5b 4c")
            else:
                continue
            out += bytes([0x04, 0x0E, len(params)]) + params
        return out


class StockFuturehome(FakeRadio):
    def handle(self):
        out = b""
        while True:
            f = _pop_fh(self.rx)
            if f is None:
                return out
            kind, sig, _ = f
            ack = _fh(0x80, 0x000D, bytes([0, sig >> 8, sig & 0xFF]))
            if sig == 0x0000:
                out += ack + _fh(0x40, 0x0000, b"\x04")
            elif sig == 0x0002:
                out += ack + _fh(0x40, 0x0002, bytes.fromhex("00 02 04 01 0f 03 06 09 02"))


class FuturehomeBootloader(FakeRadio):
    """After "SoC Booloader start": answers ping with 0x98, no SoC Ack."""

    def handle(self):
        out = b""
        while True:
            f = _pop_fh(self.rx)
            if f is None:
                return out
            if f[1] == 0x0000:
                out += _fh(0x40, 0x0000, b"\x98")


class WedgedFuturehome(StockFuturehome):
    """Stock MG12 as it comes up at power-on: silent until nRESET."""

    awake = False

    def handle(self):
        if not self.awake:
            self.rx.clear()
            return b""
        return super().handle()


class FuturehomeDfu(FakeRadio):
    """Stock MG12 application plus its bootloader's DFU path (0x0006, 0x0007,
    XMODEM-CRC, 0x0008 result, 0x0009). `drop` lists bootloader requests to
    ignore once (it drops some on real hardware); `nak_block` NAKs that block
    once; `result` is the DFU result payload."""

    def __init__(self, mode="app", drop=(), nak_block=None, result=b"\x00"):
        self.mode, self.drop, self.nak_block, self.result = mode, list(drop), nak_block, result
        self.expect, self.received, self.events = 1, bytearray(), []
        super().__init__()

    def handle(self):
        out = b""
        if self.mode == "xmodem":
            while self.rx:
                if self.rx[0] == 0x04:
                    del self.rx[0]
                    self.mode = "boot"
                    self.events.append("eot")
                    return out + b"\x06" + _fh(0x80, 0x0008, self.result)
                if self.rx[0] == 0x18:
                    del self.rx[0]
                    self.mode = "boot"
                    self.events.append("cancelled")
                    return out
                if len(self.rx) < 133:
                    return out
                pkt = bytes(self.rx[:133])
                del self.rx[:133]
                n, data = pkt[1], pkt[3:131]
                ok = (pkt[0] == 1 and pkt[2] == 255 - n and n == self.expect & 0xFF
                      and struct.unpack(">H", pkt[131:])[0] == cr.crc16_ccitt(data, 0))
                if ok and self.nak_block == self.expect:
                    self.nak_block = None
                    self.events.append(f"nak {n}")
                    ok = False
                if ok:
                    self.received += data
                    self.expect += 1
                out += b"\x06" if ok else b"\x15"
            return out
        while True:
            f = _pop_fh(self.rx)
            if f is None:
                return out
            sig = f[1]
            if self.mode == "app":
                ack = _fh(0x80, 0x000D, bytes([0, sig >> 8, sig & 0xFF]))
                if sig == 0x0000:
                    out += ack + _fh(0x40, 0x0000, b"\x04")
                elif sig == 0x0002:
                    out += ack + _fh(0x40, 0x0002, bytes.fromhex("00 02 04 01 0f 03 06 09 02"))
                elif sig == 0x0006:
                    out += ack + _fh(0x40, 0x0006, b"\x00") + _fh(0x80, 0x000A, b"\x00") * 3
                    self.mode = "boot"
                    self.events.append("bootloader")
                continue
            if sig in self.drop:
                self.drop.remove(sig)
                continue
            if sig == 0x0000:
                out += _fh(0x40, 0x0000, b"\x98")
            elif sig == 0x0007:
                out += _fh(0x40, 0x0007, b"\x00") + b"C"
                self.mode = "xmodem"
            elif sig == 0x0009:
                out += _fh(0x40, 0x0009, b"\x00") + _fh(0x80, 0x0005, b"\x00")
                self.mode = "app"
                self.events.append("main start")


def make_gbl(payload: bytes) -> bytes:
    """A minimal valid GBL: header, application, erase-program at 0, end + CRC."""
    import zlib
    def tag(t, body):
        return struct.pack("<II", t, len(body)) + body
    body = (tag(0x03A617EB, struct.pack("<II", 0x03000000, 0))
            + tag(0xF40A0AF4, struct.pack("<III", 1, 0x00010F03, 0) + bytes(16))
            + tag(0xFD0303FD, struct.pack("<I", 0) + payload))
    end_hdr = struct.pack("<II", 0xFC0404FC, 4)
    return body + end_hdr + struct.pack("<I", zlib.crc32(body + end_hdr))


def _fh(kind, sig, payload):
    body = bytes([0xAA, len(payload), kind | (sig >> 8), sig & 0xFF]) + payload
    return body + bytes([(-sum(body)) & 0xFF])


def _pop_fh(buf):
    while buf and buf[0] != 0xAA:
        del buf[0]
    if len(buf) < 5 or len(buf) < 5 + buf[1]:
        return None
    f = bytes(buf[:5 + buf[1]])
    del buf[:5 + buf[1]]
    return f[2] & 0xE0, ((f[2] & 0x1F) << 8) | f[3], f[4:-1]


class Mg12WithReader(FuturehomeDfu):
    """A stock MG12 whose bootloader starts what was uploaded: the NVM reader
    if the image contains its product id. `flip` damages one byte of the
    second pass over the NVM3 area."""

    def __init__(self, reader=False, flip=False, **kw):
        self.reader, self.flip, self.reads = reader, flip, 0
        self.nvm = bytes((i * 7 + (i >> 8)) & 0xFF for i in range(cr.MG12_NVM3_SIZE))
        super().__init__(**kw)

    def handle(self):
        if self.events[-1:] == ["main start"]:
            self.events.append("started")
            self.reader = b"cube-nvm-reader" in self.received
        if self.mode != "app" or not self.reader:
            return super().handle()
        f = _pop_fh(self.rx)
        if f is None:
            return b""
        _, sig, p = f
        if sig == 0x0000:
            return _fh(0x40, sig, b"\x04")
        if sig == 0x0002:
            return _fh(0x40, sig, b"cube\x01\x00")
        if sig == 0x0006:
            self.mode, self.reader = "boot", False
            self.events.append("bootloader")
            return _fh(0x40, sig, b"\x00") + _fh(0x80, 0x000A, b"\x00") * 3
        if sig == 0x1F00:
            addr, n = struct.unpack("<IB", p)
            self.reads += 1
            data = bytearray(self.nvm[addr - 0xF7000:addr - 0xF7000 + n])
            if self.flip and self.reads == 400:
                data[0] ^= 1
            return _fh(0x40, sig, b"\x00" + p[:4] + bytes(data))
        return b""


class AshServer:
    """Minimal ASH + EZSP v13 NCP, EmberZNet 7.4.3.0 build 0."""

    PROTO = 13
    tx_seq = 0
    bootloader_requests = ()

    def ash_serve(self):
        out = b""
        while 0x7E in self.rx:
            end = self.rx.index(0x7E)
            raw = bytes(self.rx[:end])
            del self.rx[:end + 1]
            if 0x1A in raw:
                raw = raw[raw.rindex(0x1A) + 1:]
            f = cr.unstuff(raw)
            if len(f) < 3 or cr.crc16_ccitt(f[:-2]) != struct.unpack(">H", f[-2:])[0]:
                continue
            ctrl, data = f[0], f[1:-2]
            if ctrl == 0xC0:
                self.tx_seq = 0
                out += cr.ash_frame(0xC1, b"\x02\x0b")
            elif ctrl & 0x80 == 0:
                ezsp = cr.ash_randomize(data)
                rsp = self.ezsp(ezsp)
                if rsp is not None:
                    ack = ((ctrl >> 4) + 1) & 7
                    out += cr.ash_frame((self.tx_seq << 4) | ack, cr.ash_randomize(rsp))
                    self.tx_seq = (self.tx_seq + 1) & 7
        return out

    def ezsp(self, f):
        seq = f[0]
        if f[2] == 0x00 and len(f) == 4:  # legacy version
            return bytes([seq, 0x80, 0x00, self.PROTO, 2]) + struct.pack("<H", 0x7430)
        if f[2] == 0x01:  # v8+ frame control
            frame_id = struct.unpack_from("<H", f, 3)[0]
            if frame_id == 0x0000:
                return bytes([seq, 0x80, 0x01, 0x00, 0x00, self.PROTO, 2]) + struct.pack("<H", 0x7430)
            if frame_id == 0x00AA and f[5] == 0x11:
                value = struct.pack("<HBBBBB", 0, 7, 4, 3, 0, 0xAA)
                return bytes([seq, 0x80, 0x01, 0xAA, 0x00, 0x00, len(value)]) + value
            if frame_id == 0x008F:  # launchStandaloneBootloader(mode)
                self.bootloader_requests = (*self.bootloader_requests, f[5])
                return bytes([seq, 0x80, 0x01, 0x8F, 0x00, 0x00])
        return None


class EzspNcp(AshServer, FakeRadio):
    def handle(self):
        return self.ash_serve()


class EzspDfu(AshServer, FuturehomeDfu):
    """Our NCP on top of the Futurehome bootloader. Like Gecko SDK 4.4, it
    launches the bootloader only for a nonzero mode. With `hatch`, it also
    reboots into the bootloader if PA4 is low shortly after a reset.
    With `hung`, the application answers nothing."""

    def __init__(self, hatch=True, hung=False, **kw):
        self.hatch, self.hung, self.pa4_low = hatch, hung, False
        super().__init__(**kw)

    def handle(self):
        if self.mode != "app":
            return super().handle()
        if self.hung:  # firmware that answers nothing, even after a reset
            self.rx.clear()
            return b""
        out = self.app_serve()
        if self.wants_bootloader():
            self.mode = "boot"
            self.events.append("bootloader")
            out += _fh(0x80, 0x000A, b"\x00") * 3
        return out

    def app_serve(self):
        return self.ash_serve()

    def wants_bootloader(self):
        wants = bool(self.bootloader_requests and self.bootloader_requests[-1])
        self.bootloader_requests = ()
        return wants

    def reset(self):
        self.mode = "app"
        self.events.append("reset")
        # The firmware samples PA4 after the bootloader and system init.
        threading.Timer(0.1, self._hatch_check).start()

    def _hatch_check(self):
        if self.hatch and self.pa4_low:
            self.mode = "boot"
            self.events.append("hatch")
            os.write(self.master, _fh(0x80, 0x000A, b"\x00") * 3)


class SpinelServer:
    """Minimal OpenThread RCP: version properties and RESET. A pty carries
    bytes at any speed, so with `baud` set it reads the speed the host set on
    the tty and ignores everything sent at another one, as the UART would."""

    baud = None
    resets = ()

    def baud_ok(self) -> bool:
        if self.baud is None:
            return True
        import termios
        return termios.tcgetattr(self._slave)[4] == cr._BAUD[self.baud]

    def spinel_serve(self):
        out = b""
        if not self.baud_ok():
            self.rx.clear()
            return out
        while self.rx.count(0x7E) >= 2:
            start = self.rx.index(0x7E)
            end = self.rx.index(0x7E, start + 1)
            f = cr.unstuff(bytes(self.rx[start + 1:end]))
            del self.rx[:end]
            if len(f) < 3 or cr.crc16_x25(f[:-2]) != struct.unpack("<H", f[-2:])[0]:
                continue
            hdr, cmd, prop = f[0], f[1], f[2]
            if cmd == cr.SPINEL_CMD_RESET:
                self.resets = (*self.resets, prop)
                continue
            if cmd != cr.SPINEL_CMD_PROP_VALUE_GET:
                continue
            if prop == cr.SPINEL_PROP_NCP_VERSION:
                val = b"SL-OPENTHREAD/2.4.0.0_GitHub-abc; EFR32; Dec  2 2026\x00"
            elif prop == cr.SPINEL_PROP_PROTOCOL_VERSION:
                val = bytes([4, 3])
            else:
                continue
            out += cr.hdlc_frame(bytes([hdr, cr.SPINEL_CMD_PROP_VALUE_IS, prop]) + val)
        return out


class SpinelRcp(SpinelServer, FakeRadio):
    def handle(self):
        return self.spinel_serve()


class SpinelDfu(SpinelServer, EzspDfu):
    """Our OpenThread RCP at 460800 baud on top of the Futurehome bootloader.
    RESET with type BOOTLOADER reboots into it, unless built without
    `bootloader` support, when the RCP just restarts."""

    baud = 460800

    def __init__(self, bootloader=True, **kw):
        self.bootloader = bootloader
        super().__init__(**kw)

    def app_serve(self):
        return self.spinel_serve()

    def wants_bootloader(self):
        wants = self.bootloader and cr.SPINEL_RESET_BOOTLOADER in self.resets
        self.resets = ()
        return wants


class StockZwave(FakeRadio):
    def handle(self):
        out = b""
        while self.rx:
            if self.rx[0] in (cr.ZW_ACK, cr.ZW_NAK):
                del self.rx[0]
                continue
            if self.rx[0] != cr.ZW_SOF:
                del self.rx[0]
                continue
            if len(self.rx) < 2 or len(self.rx) < 2 + self.rx[1]:
                break
            func = self.rx[3]
            del self.rx[:2 + self.rx[1]]
            out += bytes([cr.ZW_ACK])
            if func == 0x15:
                out += bytes.fromhex("01 10 01 15") + b"Z-Wave 7.11\x00\x07\x97"
            elif func == 0x09:
                out += _zw_res(0x09, bytes([0, 7, 11, 0, 0, 0x2A]) + b"0123456789ABCDEF")
            elif func == 0x07:
                out += _zw_res(0x07, bytes([7, 0, 0, 0, 0, 4, 0, 4]) + bytes(32))
        return out


class RestartedZwave(StockZwave):
    """Just rebooted: SERIAL_API_STARTED (0x0A) sent and not yet ACKed. Until
    an ACK arrives every request gets CAN plus a retransmission."""

    STARTED = bytes.fromhex("01 13 00 0a 04 00 03 02 07 0a 5e 55 56 22 6c 74 8a 8f 98 9f 8b")

    def __init__(self):
        self.pending = True
        super().__init__()

    def handle(self):
        if self.pending:
            while self.rx:
                b = self.rx[0]
                if b == cr.ZW_ACK:
                    del self.rx[0]
                    self.pending = False
                    break
                if b == cr.ZW_SOF and len(self.rx) >= 2 and len(self.rx) >= 2 + self.rx[1]:
                    del self.rx[:2 + self.rx[1]]
                    return bytes([cr.ZW_CAN]) + self.STARTED
                if b == cr.ZW_NAK:
                    del self.rx[0]
                    return self.STARTED
                if b != cr.ZW_SOF:
                    del self.rx[0]
                    continue
                return b""
            if self.pending:
                return b""
        return super().handle()


class ZwaveNvm(StockZwave):
    """Stock Z-Wave firmware with FUNC_ID_NVM_BACKUP_RESTORE (0x2E). `short`
    reports the end of the NVM half-way."""

    def __init__(self, short=False):
        self.nvm, self.short, self.events = bytes(range(256)) * 3, short, []
        super().__init__()

    def handle(self):
        while self.rx and self.rx[0] in (cr.ZW_ACK, cr.ZW_NAK):
            del self.rx[0]
        if len(self.rx) < 4 or len(self.rx) < 2 + self.rx[1] or self.rx[3] != 0x2E:
            return super().handle()
        op, n, off = struct.unpack_from(">BBH", self.rx, 4)
        del self.rx[:2 + self.rx[1]]
        res = bytes(4)
        if op == 0:
            self.events.append("open")
            res = struct.pack(">BBH", 0, 0, len(self.nvm))
        elif op == 1:
            data = self.nvm[off:off + n]
            end = off + n >= len(self.nvm) // (2 if self.short else 1)
            res = struct.pack(">BBH", 0xFF if end else 0, len(data), off) + data
        elif op == 3:
            self.events.append("close")
        return bytes([cr.ZW_ACK]) + _zw_res(0x2E, res)


def zw_backup(version=(0, 11, 7, 0), tail=b""):
    """A Z-Wave NVM image: 24 NVM3 pages, the version object in one of them."""
    h = 7 + 4 | 0x50000 << 7
    obj = struct.pack("<I", h | (27 - bin(h).count("1")) << 27) + bytes(version)
    page = cr.NVM3_PAGE_MAGIC + bytes(range(16))
    pages = [(page + (obj if i == 6 else b"")).ljust(2048, b"\xff") for i in range(24)]
    data = b"".join(pages)
    return data[:len(data) - len(tail)] + tail


class ZwaveFlash(StockZwave):
    """The NVM as real flash, with zpal_nvm_backup_write() from Gecko SDK
    4.4.6: which page a write erases, and writes that only clear bits. The
    page after the NVM is there too. `drop` loses that many write answers,
    `stuck` ignores writes, and `open` starts as if a run was interrupted."""

    KEYS = b"K" * 2048

    def __init__(self, nvm, drop=0, stuck=False, open=False):
        self.flash = bytearray(nvm + self.KEYS)
        self.drop, self.stuck, self.open, self.events = drop, stuck, open, []
        super().__init__()

    def write(self, off, data):
        end = off + len(data)
        if off % 2048 == 0:
            self.flash[off:off + 2048] = b"\xff" * 2048
        elif off // 2048 != end // 2048:
            page = end // 2048 * 2048
            self.flash[page:page + 2048] = b"\xff" * 2048
        for i, b in enumerate(data):
            self.flash[off + i] &= b

    def handle(self):
        while self.rx and self.rx[0] in (cr.ZW_ACK, cr.ZW_NAK):
            del self.rx[0]
        if len(self.rx) < 4 or len(self.rx) < 2 + self.rx[1]:
            return b""
        func, params = self.rx[3], bytes(self.rx[4:1 + self.rx[1]])
        if func not in (0x2E, 0x10, 0x08):
            return super().handle()
        del self.rx[:2 + self.rx[1]]
        ack = bytes([cr.ZW_ACK])
        if func != 0x2E:
            self.events.append({0x10: "rf-off", 0x08: "reset"}[func])
            return ack + (_zw_res(func, b"\x01") if func == 0x10 else b"")
        op, n, off = struct.unpack_from(">BBH", params)
        res = bytes(4)
        if op == 0:
            res = struct.pack(">BBH", 0, 0, 0 if self.open else cr.ZW_NVM_SIZE)
            self.open = True
        elif op == 1:
            end = off + n >= cr.ZW_NVM_SIZE
            res = struct.pack(">BBH", 0xFF if end else 0, n, off) + self.flash[off:off + n]
        elif op == 2:
            if self.events[-1] != "write":
                self.events.append("write")
            if not self.stuck:
                self.write(off, params[4:4 + n])
            if self.drop and off == 4096:
                self.drop -= 1
                return ack
            res = struct.pack(">BBH", 0, n, off)
        elif op == 3:
            self.open = False
            if self.events[-1:] == ["write"]:
                self.events.append("close")
        return ack + _zw_res(0x2E, bytes(res))


def _zw_res(func, params):
    body = bytes([len(params) + 3, 0x01, func]) + params
    c = 0xFF
    for b in body:
        c ^= b
    return bytes([0x01]) + body + bytes([c])


class GeckoBootloader(FakeRadio):
    MENU = b"\r\nGecko Bootloader v1.12.0\r\n1. upload gbl\r\n2. run\r\n3. ebl info\r\nBL > "

    def handle(self):
        if b"\n" in self.rx:
            self.rx.clear()
            return self.MENU
        self.rx.clear()
        return b""


# --------------------------------------------------------------------------
# Tests
# --------------------------------------------------------------------------


class Framing(unittest.TestCase):
    def test_futurehome_ping_and_version(self):
        self.assertEqual(cr.fh_frame(0x0000).hex(" "), "aa 00 20 00 36")
        self.assertEqual(cr.fh_frame(0x0002).hex(" "), "aa 00 20 02 34")

    def test_zwave_get_version(self):
        self.assertEqual(cr.zw_frame(0x15).hex(" "), "01 03 00 15 e9")
        self.assertEqual(cr.zw_frame(0x07).hex(" "), "01 03 00 07 fb")
        self.assertEqual(cr.zw_frame(0x09).hex(" "), "01 03 00 09 f5")

    def test_ash_rst_and_rstack(self):
        # UG101: RST is "C0 38 BC 7E"; RSTACK for power-on is "C1 02 02 9B 7B 7E".
        self.assertEqual(cr.ash_frame(0xC0).hex(" "), "c0 38 bc 7e")
        self.assertEqual(cr.ash_frame(0xC1, b"\x02\x02").hex(" "), "c1 02 02 9b 7b 7e")

    def test_ash_randomize_sequence(self):
        # UG101: pseudo-random sequence starts 42 21 A8 54 2A.
        self.assertEqual(cr.ash_randomize(bytes(5)).hex(" "), "42 21 a8 54 2a")

    def test_bgapi_hello(self):
        self.assertEqual(cr.bgapi_cmd(1, 0).hex(" "), "20 00 01 00")

    def test_bgapi_boot_event_parse(self):
        info = cr._bgapi_parse_version(StockBgapi.BOOT[4:])
        self.assertEqual(info["stack_version"], "2.13.9")
        self.assertEqual(info["build"], 405)
        self.assertEqual(info["bootloader"], "1.10.3")
        self.assertEqual(info["hash"], "0xbf5b01a7")

    def test_hdlc_roundtrip_with_escapes(self):
        payload = bytes([0x81, 0x02, 0x7E, 0x7D, 0x11])
        frame = cr.hdlc_frame(payload)
        inner = cr.unstuff(frame[1:-1])
        self.assertEqual(inner[:-2], payload)
        self.assertNotIn(0x7E, frame[1:-1])

    def test_spinel_probe_cannot_trigger_bootloader_menu(self):
        # Gecko bootloader acts on '1' (upload) / '2' (run) / '3' (info).
        for tid in (1, 2):
            for prop in (1, 2):
                f = cr.hdlc_frame(bytes([0x80 | tid, 2, prop]))
                self.assertFalse(set(f) & set(b"123"), f.hex(" "))


class Detect(unittest.TestCase):
    def run_detect(self, chip, fake_cls):
        fake = fake_cls()
        try:
            radio = next(r for r in cr.RADIOS if r.key == chip)
            return cr.detect_radio(radio, fake.path, cr.ProbeContext(), force=True)
        finally:
            fake.close()

    def test_stock_bg22(self):
        d = self.run_detect("efr32bg22", StockBgapi)["detected"]
        self.assertEqual(d["protocol"], "bgapi")
        self.assertEqual(d["version"], "2.13.9 build 405")
        self.assertEqual(d["details"]["address"], "4C:5B:B3:08:12:EB")
        self.assertTrue(d["stock"])

    def test_hci_bg22(self):
        d = self.run_detect("efr32bg22", HciController)["detected"]
        self.assertEqual(d["protocol"], "hci")
        self.assertEqual(d["details"]["manufacturer"], "Silicon Labs")
        self.assertEqual(d["details"]["address"], "4C:5B:B3:08:12:EB")

    def test_stock_mg12(self):
        d = self.run_detect("efr32mg12", StockFuturehome)["detected"]
        self.assertEqual(d["protocol"], "futurehome")
        self.assertEqual(d["version"], "1.15.3")
        self.assertEqual(d["details"]["ping_status"], "0x04")

    def test_mg12_in_futurehome_bootloader(self):
        d = self.run_detect("efr32mg12", FuturehomeBootloader)["detected"]
        self.assertEqual(d["protocol"], "futurehome-bootloader")

    def test_ezsp_mg12(self):
        d = self.run_detect("efr32mg12", EzspNcp)["detected"]
        self.assertEqual(d["protocol"], "ezsp")
        self.assertEqual(d["details"]["ezsp_protocol"], 13)
        self.assertEqual(d["version"], "7.4.3.0 build 0")

    def test_spinel_mg12(self):
        d = self.run_detect("efr32mg12", SpinelRcp)["detected"]
        self.assertEqual(d["protocol"], "spinel")
        self.assertTrue(d["version"].startswith("SL-OPENTHREAD/2.4.0.0"))
        self.assertEqual(d["details"]["spinel_protocol"], "4.3")

    def test_stock_zgm130s(self):
        d = self.run_detect("zgm130s", StockZwave)["detected"]
        self.assertEqual(d["protocol"], "zwave")
        self.assertEqual(d["version"], "Z-Wave 7.11")
        self.assertEqual(d["details"]["library"], "bridge controller")
        self.assertEqual(d["details"]["protocol_version"], "7.11.0")
        self.assertTrue(d["stock"])

    def test_zgm130s_waiting_for_ack_after_reboot(self):
        d = self.run_detect("zgm130s", RestartedZwave)["detected"]
        self.assertEqual(d["version"], "Z-Wave 7.11")

    def test_zwave_can_then_retransmission(self):
        # Probe's opening ACK lost: first request collides and gets CAN.
        fake = RestartedZwave()
        try:
            with cr.SerialPort(fake.path, 115200) as port:
                rsp = cr.zw_request(port, 0x15)
            self.assertTrue(rsp.startswith(b"Z-Wave 7.11"))
        finally:
            fake.close()

    def test_bootloader_fallback(self):
        for chip in ("efr32bg22", "efr32mg12", "zgm130s"):
            d = self.run_detect(chip, GeckoBootloader)["detected"]
            self.assertEqual(d["protocol"], "gecko-bootloader", chip)
            self.assertEqual(d["version"], "1.12.0")

    def test_nothing_answers_and_no_gpio(self):
        r = self.run_detect("zgm130s", SilentRadio)
        self.assertIsNone(r["detected"])
        self.assertTrue(r["error"].startswith("no known protocol answered"), r["error"])

    def test_wedged_mg12_answers_after_reset(self):
        fake = WedgedFuturehome()
        pulsed = []

        def fake_pulse(line):
            pulsed.append(line)
            fake.awake = True
            return True

        real, cr.pulse_reset = cr.pulse_reset, fake_pulse
        try:
            radio = next(r for r in cr.RADIOS if r.key == "efr32mg12")
            r = cr.detect_radio(radio, fake.path, cr.ProbeContext(), force=True)
        finally:
            cr.pulse_reset = real
            fake.close()
        self.assertEqual(pulsed, [("gpio1", 0)])
        self.assertTrue(r.get("reset"))
        self.assertEqual(r["detected"]["version"], "1.15.3")

    def test_no_reset_flag_skips_retry(self):
        fake = WedgedFuturehome()
        real, cr.pulse_reset = cr.pulse_reset, lambda line: self.fail("pulsed")
        try:
            radio = next(r for r in cr.RADIOS if r.key == "efr32mg12")
            r = cr.detect_radio(radio, fake.path, cr.ProbeContext(allow_reset=False), force=True)
        finally:
            cr.pulse_reset = real
            fake.close()
        self.assertIsNone(r["detected"])


class ProbeBudget(unittest.TestCase):
    def test_busy_port_times_out_instead_of_hanging(self):
        # A port a host is already driving can leave a probe waiting on a reply
        # that never comes (here a relentless CAN flood). The per-radio budget
        # must end it quickly and report it, not hang detect.
        fake = CanFloodRadio()
        try:
            radio = next(r for r in cr.RADIOS if r.key == "zgm130s")
            ctx = cr.ProbeContext(allow_reset=False, budget=2.0)
            start = time.monotonic()
            r = cr.detect_radio(radio, fake.path, ctx)
            elapsed = time.monotonic() - start
            self.assertTrue(r["timed_out"])
            self.assertIsNone(r["detected"])
            self.assertLess(elapsed, 6.0)
        finally:
            fake.close()

    def test_live_radio_does_not_hit_budget(self):
        # A radio that answers is detected well within the budget, untouched.
        fake = StockZwave()
        try:
            radio = next(r for r in cr.RADIOS if r.key == "zgm130s")
            r = cr.detect_radio(radio, fake.path, cr.ProbeContext(allow_reset=False, budget=10.0))
            self.assertNotIn("timed_out", r)
            self.assertEqual(r["detected"]["version"], "Z-Wave 7.11")
        finally:
            fake.close()


class Bg22Bootloader(unittest.TestCase):
    def setUp(self):
        self.msgs = []

    def test_dfu_boot_event_parse(self):
        self.assertEqual(cr.bgapi_cmd(1, 1, b"\x01").hex(" "), "20 01 01 01 01")
        self.assertEqual(cr.bgapi_cmd(0, 0, b"\x00").hex(" "), "20 01 00 00 00")
        word = struct.unpack_from("<I", Bg22Dfu.DFU_BOOT, 4)[0]
        self.assertEqual(cr._bgapi_bootloader_version(word), "1.10.3")

    def test_detect_in_dfu(self):
        fake = Bg22Dfu(mode="dfu")
        try:
            radio = next(r for r in cr.RADIOS if r.key == "efr32bg22")
            d = cr.detect_radio(radio, fake.path, cr.ProbeContext(), force=True)["detected"]
        finally:
            fake.close()
        self.assertEqual(d["protocol"], "bgapi-dfu")
        self.assertEqual(fake.events, [])  # detection must not leave DFU

    def test_enter_and_leave_from_stock(self):
        fake = Bg22Dfu()
        try:
            v = cr.enter_bootloader_efr32bg22(fake.path, self.msgs.append)
            self.assertEqual(cr._bgapi_bootloader_version(v), "1.10.3")
            cr.leave_bootloader_efr32bg22(fake.path, self.msgs.append)
        finally:
            fake.close()
        self.assertEqual(fake.events, ["bootloader", "app"])

    def test_enter_when_already_in_dfu(self):
        fake = Bg22Dfu(mode="dfu")
        try:
            self.assertEqual(cr.enter_bootloader_efr32bg22(fake.path, self.msgs.append), 0)
        finally:
            fake.close()
        self.assertEqual(fake.events, [])
        self.assertTrue(any("already" in m for m in self.msgs), self.msgs)

    def test_enter_and_leave_from_hci_rcp(self):
        fake = Bg22Dfu(app="hci")
        try:
            cr.enter_bootloader_efr32bg22(fake.path, self.msgs.append)
            cr.leave_bootloader_efr32bg22(fake.path, self.msgs.append)
        finally:
            fake.close()
        self.assertEqual(fake.events, ["bootloader", "app"])
        self.assertTrue(any("0xFC18" in m for m in self.msgs), self.msgs)

    def test_leave_without_application_stays_in_dfu(self):
        fake = Bg22Dfu(app="none", mode="dfu")
        try:
            with self.assertRaisesRegex(cr.FlashError, "missing or invalid"):
                cr.leave_bootloader_efr32bg22(fake.path, self.msgs.append)
        finally:
            fake.close()

    @contextlib.contextmanager
    def hatch(self, fake, pulsed=True):
        """Route escape_hatch_efr32bg22 into the simulator."""
        real = cr.escape_hatch_efr32bg22

        def fake_hatch(path):
            self.assertEqual(path, fake.path)
            if pulsed:
                os.write(fake.master, fake.hatch())
            return pulsed
        cr.escape_hatch_efr32bg22 = fake_hatch
        try:
            yield
        finally:
            cr.escape_hatch_efr32bg22 = real

    def test_silent_chip_falls_back_to_the_hatch(self):
        fake = SilentRadio()
        try:
            with self.hatch(fake, pulsed=False):
                with self.assertRaisesRegex(cr.FlashError, "nRESET could not be pulsed"):
                    cr.enter_bootloader_efr32bg22(fake.path, self.msgs.append)
        finally:
            fake.close()

    def test_hatch_from_hci_rcp(self):
        fake = Bg22Dfu(app="hci")
        try:
            with self.hatch(fake):
                cr.enter_bootloader_efr32bg22(fake.path, self.msgs.append, via="hatch")
        finally:
            fake.close()
        self.assertEqual(fake.events, ["hatch"])
        self.assertEqual(fake.mode, "dfu")

    def test_hatch_ignored_by_stock_app(self):
        fake = Bg22Dfu()
        try:
            with self.hatch(fake):
                with self.assertRaisesRegex(cr.FlashError, "does not have the hatch"):
                    cr.enter_bootloader_efr32bg22(fake.path, self.msgs.append, via="hatch")
        finally:
            fake.close()

    def test_escape_hatch_order(self):
        calls = []
        real = cr.fcntl.ioctl, cr.pulse_reset, cr.BG22_HATCH_HOLD_S, cr.BG22_HATCH_LEAD_S
        cr.fcntl.ioctl = lambda fd, req, *a: calls.append(
            {cr.TIOCSBRK: "break on", cr.TIOCCBRK: "break off"}.get(req, req))
        cr.pulse_reset = lambda line: calls.append(("reset", line)) or True
        cr.BG22_HATCH_HOLD_S = cr.BG22_HATCH_LEAD_S = 0
        fake = SilentRadio()
        try:
            self.assertTrue(cr.escape_hatch_efr32bg22(fake.path))
        finally:
            fake.close()
            cr.fcntl.ioctl, cr.pulse_reset, cr.BG22_HATCH_HOLD_S, cr.BG22_HATCH_LEAD_S = real
        calls = [c for c in calls if c in ("break on", "break off") or isinstance(c, tuple)]
        self.assertEqual(calls, ["break on", ("reset", ("gpio2", 18)), "break off"])

    def test_cli_bootloader_and_run(self):
        import io
        fake = Bg22Dfu()
        out = io.StringIO()
        try:
            with contextlib.redirect_stdout(out):
                rc1 = cr.main(["bootloader", "efr32bg22", "--port", fake.path, "--force"])
                rc2 = cr.main(["run", "efr32bg22", "--port", fake.path, "--force"])
        finally:
            fake.close()
        self.assertEqual((rc1, rc2), (0, 0), out.getvalue())
        self.assertEqual(fake.events, ["bootloader", "app"])

    def test_cli_bootloader_via_hatch(self):
        import io
        fake = Bg22Dfu(app="hci")
        out = io.StringIO()
        try:
            with self.hatch(fake), contextlib.redirect_stdout(out):
                rc = cr.main(["bootloader", "efr32bg22", "--via", "hatch",
                              "--port", fake.path, "--force"])
        finally:
            fake.close()
        self.assertEqual(rc, 0, out.getvalue())
        self.assertEqual(fake.events, ["hatch"])


def bg22_gbl(vector_last=True, size=1000) -> bytes:
    return gbl.make_gbl(bg22_app_image(size), 0x6000, 0x58000, (0x20000000, 0x20008000),
                        vector_last=vector_last)


def gbl_from_chunks(chunks) -> bytes:
    import zlib
    out = gbl.tag(gbl.TAG_HEADER, struct.pack("<II", 0x03000000, 0))
    out += gbl.tag(gbl.TAG_APP, bytes(28))
    for addr, data in chunks:
        out += gbl.tag(gbl.TAG_PROG, struct.pack("<I", addr) + data)
    out += struct.pack("<II", gbl.TAG_END, 4)
    return out + struct.pack("<I", zlib.crc32(out))


class Bg22Gbl(unittest.TestCase):
    def test_vector_last_accepted(self):
        info = cr.check_gbl_efr32bg22(bg22_gbl())
        self.assertEqual(info.tags, ["header", "application", "program", "program", "end"])

    def refuse(self, image, why):
        with self.assertRaisesRegex(cr.FlashError, why):
            cr.check_gbl_efr32bg22(image)

    def test_plain_image_refused(self):
        self.refuse(bg22_gbl(vector_last=False), "reset vector last")

    def test_erase_program_refused(self):
        self.refuse(make_gbl(bytes(100)), "does not allow: erase-program")

    def test_outside_app_area_refused(self):
        img = bg22_app_image()
        self.refuse(gbl_from_chunks([(0x6000, img[:4] + b"\xff" * 4 + img[8:]),
                                     (0x0, b"\x00" * 4), (0x6004, img[4:8])]),
                    "outside the application area")
        self.refuse(gbl_from_chunks([(0x6000, img[:4] + b"\xff" * 4 + img[8:]),
                                     (0x57ff0, b"\x00" * 32), (0x6004, img[4:8])]),
                    "outside the application area")

    def test_vector_written_early_refused(self):
        img = bg22_app_image()
        self.refuse(gbl_from_chunks([(0x6000, img), (0x6004, img[4:8])]), "erased")
        self.refuse(gbl_from_chunks([(0x6000, img[:4] + b"\xff" * 4 + img[8:]),
                                     (0x6004, img[4:8]), (0x6004, img[4:8])]),
                    "a second time")

    def test_erased_vector_at_the_end_refused(self):
        img = bg22_app_image()
        self.refuse(gbl_from_chunks([(0x6000, img[:4] + b"\xff" * 4 + img[8:]),
                                     (0x6004, b"\xff" * 4)]), "reset vector")

    def test_signed_header_refused(self):
        g = bytearray(bg22_gbl())
        struct.pack_into("<I", g, 12, 0x100)
        import zlib
        struct.pack_into("<I", g, len(g) - 4, zlib.crc32(bytes(g[:-4])))
        self.refuse(bytes(g), "header type")


class Bg22Flash(unittest.TestCase):
    def setUp(self):
        self.msgs = []

    def flash(self, fake, image):
        try:
            cr.flash_efr32bg22(fake.path, image, self.msgs.append)
        finally:
            fake.close()

    def test_from_stock(self):
        image = bg22_gbl(size=5000)
        fake = Bg22Dfu()
        self.flash(fake, image)
        self.assertEqual(fake.events, ["bootloader", "installed", "app"])
        self.assertEqual(bytes(fake.flash[:5000]), bg22_app_image(5000))
        # The reset vector stayed erased until the last tag.
        self.assertEqual(fake.vectors, [b"\xff" * 4, struct.pack("<I", 0x6101)])
        self.assertTrue(any("application started" in m for m in self.msgs), self.msgs)

    def test_from_bootloader_without_app(self):
        fake = Bg22Dfu(app="none", mode="dfu")
        self.flash(fake, bg22_gbl())
        self.assertEqual(fake.events, ["installed", "app"])

    def test_power_cut_leaves_chip_in_dfu(self):
        image = bg22_gbl(size=5000)
        packets = (len(image) + 127) // 128
        erased_cuts = []
        for cut in range(1, packets):
            fake = Bg22Dfu(cut_after=cut)
            orig = cr.bgapi_wait
            # Shorter timeouts: the fake goes silent after the cut.
            cr.bgapi_wait = lambda p, e, c, i, t: orig(p, e, c, i, min(t, 0.3))
            try:
                with self.assertRaisesRegex(cr.FlashError, "stays in DFU"):
                    self.flash(fake, image)
            finally:
                cr.bgapi_wait = orig
            # Power comes back. Before the first program tag lands nothing has
            # been written and the old application is intact; after it, the
            # reset vector stays erased and the bootloader stays in DFU.
            if fake.flash[:8] == struct.pack("<II", 0x20008000, 0x6101) and not fake.vectors:
                self.assertEqual(fake.flash[:8], struct.pack("<II", 0x20008000, 0x6101))
                continue
            self.assertTrue(fake.vector_erased(), f"cut after packet {cut}")
            self.assertEqual(fake._boot_app(), Bg22Dfu.DFU_BOOT)
            erased_cuts.append(cut)
        self.assertTrue(erased_cuts)

    def test_bad_crc_stays_in_dfu(self):
        g = bytearray(bg22_gbl())
        g[-1] ^= 1
        fake = Bg22Dfu(app="none", mode="dfu")
        real = cr.check_gbl_efr32bg22
        cr.check_gbl_efr32bg22 = lambda data: None  # let the bootloader judge it
        try:
            with self.assertRaisesRegex(cr.FlashError, "0x0b03.*stays in DFU"):
                self.flash(fake, bytes(g))
        finally:
            cr.check_gbl_efr32bg22 = real
        self.assertEqual(fake.mode, "dfu")

    def test_cli_flash(self):
        import io, tempfile
        fake = Bg22Dfu()
        with tempfile.NamedTemporaryFile(suffix=".gbl") as f:
            f.write(bg22_gbl())
            f.flush()
            out = io.StringIO()
            try:
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                    rc = cr.main(["flash", "efr32bg22", f.name, "--port", fake.path,
                                  "--yes", "--force"])
            finally:
                fake.close()
        self.assertEqual(rc, 0, out.getvalue())
        self.assertIn("installed", fake.events)


class Gbl(unittest.TestCase):
    def test_valid(self):
        info = cr.parse_gbl(make_gbl(bytes(1000)))
        self.assertEqual(info.tags, ["header", "application", "erase-program", "end"])
        self.assertEqual(info.app_version, 0x00010F03)
        self.assertFalse(info.signed or info.encrypted)

    def test_bad_crc(self):
        g = bytearray(make_gbl(bytes(1000)))
        g[100] ^= 1
        with self.assertRaisesRegex(cr.FlashError, "CRC"):
            cr.parse_gbl(bytes(g))

    def test_not_gbl(self):
        with self.assertRaisesRegex(cr.FlashError, "header"):
            cr.parse_gbl(b"\x7fELF" + bytes(100))

    def test_trailing_garbage(self):
        with self.assertRaisesRegex(cr.FlashError, "end tag"):
            cr.parse_gbl(make_gbl(bytes(100)) + b"x")


class Flash(unittest.TestCase):
    IMAGE = make_gbl(bytes(range(256)) * 20 + b"tail")  # not a multiple of 128

    def flash(self, fake, image=None):
        msgs = []
        try:
            cr.flash_efr32mg12(fake.path, image or self.IMAGE, msgs.append)
        finally:
            fake.close()
        return msgs

    def assert_received(self, fake, image=None):
        image = image or self.IMAGE
        self.assertEqual(bytes(fake.received[:len(image)]), image)
        self.assertEqual(len(fake.received) % 128, 0)
        self.assertFalse(any(fake.received[len(image):]), "padding must be zeros")

    def test_from_application(self):
        fake = FuturehomeDfu(drop=[0x0000, 0x0009])  # drops seen on hardware
        self.flash(fake)
        self.assert_received(fake)
        self.assertEqual(fake.events, ["bootloader", "eot", "main start"])

    def test_resume_from_bootloader(self):
        fake = FuturehomeDfu(mode="boot")
        self.flash(fake)
        self.assert_received(fake)
        self.assertEqual(fake.events, ["eot", "main start"])

    def test_nak_is_retried(self):
        fake = FuturehomeDfu(nak_block=3)
        self.flash(fake)
        self.assert_received(fake)
        self.assertIn("nak 3", fake.events)

    def test_rejected_image_stays_in_bootloader(self):
        fake = FuturehomeDfu(result=b"\x0f")
        with self.assertRaisesRegex(cr.FlashError, "rejected"):
            self.flash(fake)
        self.assertNotIn("main start", fake.events)

    def test_refuses_unknown_firmware(self):
        fake = StockZwave()
        @contextlib.contextmanager
        def no_gpio(line):
            yield False
        real, cr.gpio_held_low = cr.gpio_held_low, no_gpio
        try:
            with self.assertRaisesRegex(cr.FlashError, "answered"):
                self.flash(fake)
        finally:
            cr.gpio_held_low = real

    def test_from_ezsp_ncp(self):
        fake = EzspDfu()
        msgs = self.flash(fake)
        self.assert_received(fake)
        self.assertEqual(fake.events, ["bootloader", "eot", "main start"])
        self.assertTrue(any("launchStandaloneBootloader" in m for m in msgs), msgs)

    def test_from_ot_rcp(self):
        fake = SpinelDfu()
        msgs = self.flash(fake)
        self.assert_received(fake)
        self.assertEqual(fake.events, ["bootloader", "eot", "main start"])
        self.assertTrue(any("Spinel RESET" in m for m in msgs), msgs)

    def test_ot_rcp_without_bootloader_reset_falls_back_to_hatch(self):
        fake = SpinelDfu(bootloader=False)
        with self.with_hatch(fake):
            msgs = self.flash(fake)
        self.assert_received(fake)
        self.assertEqual(fake.events, ["reset", "hatch", "eot", "main start"])
        self.assertTrue(any("escape hatch" in m for m in msgs), msgs)

    def test_spinel_reset_restores_baud(self):
        fake = SpinelRcp()
        fake.baud = 115200
        try:
            with cr.SerialPort(fake.path, 115200) as port:
                self.assertTrue(cr.spinel_reset_to_bootloader(port))
                self.assertEqual(port.baud, 115200)
        finally:
            fake.close()
        self.assertEqual(fake.resets, (cr.SPINEL_RESET_BOOTLOADER,))

    @contextlib.contextmanager
    def with_hatch(self, fake):
        """Route the PA4 line (GPIO1_A3) and nRESET into the simulator."""
        real = cr.gpio_held_low, cr.pulse_reset

        @contextlib.contextmanager
        def held_low(line):
            self.assertEqual(line, ("gpio1", 3))
            fake.pa4_low = True
            try:
                yield True
            finally:
                fake.pa4_low = False

        def pulse(line):
            self.assertEqual(line, ("gpio1", 0))
            fake.reset()
            return True
        cr.gpio_held_low, cr.pulse_reset = held_low, pulse
        try:
            yield
        finally:
            cr.gpio_held_low, cr.pulse_reset = real

    def test_escape_hatch_when_firmware_is_hung(self):
        fake = EzspDfu(hung=True)
        with self.with_hatch(fake):
            msgs = self.flash(fake)
        self.assert_received(fake)
        self.assertEqual(fake.events, ["reset", "hatch", "eot", "main start"])
        self.assertTrue(any("escape hatch" in m for m in msgs), msgs)

    def test_bootloader_command_via_hatch(self):
        import io
        fake = EzspDfu()
        out = io.StringIO()
        with self.with_hatch(fake), contextlib.redirect_stdout(out):
            try:
                rc = cr.main(["bootloader", "efr32mg12", "--via", "hatch",
                              "--port", fake.path, "--force"])
            finally:
                fake.close()
        self.assertEqual(rc, 0, out.getvalue())
        self.assertEqual(fake.events, ["reset", "hatch"])

    def test_hatch_without_support_fails_cleanly(self):
        fake = EzspDfu(hung=True, hatch=False)
        with self.with_hatch(fake):
            with self.assertRaisesRegex(cr.FlashError, "did not end up"):
                self.flash(fake)
        self.assertEqual(fake.events, ["reset"])

    def test_cli_needs_yes_without_tty(self):
        import io, tempfile
        fake = FuturehomeDfu()
        with tempfile.NamedTemporaryFile(suffix=".gbl") as f:
            f.write(self.IMAGE)
            f.flush()
            out, err = io.StringIO(), io.StringIO()
            real = sys.stdin
            sys.stdin = io.StringIO("")
            try:
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    rc = cr.main(["flash", "efr32mg12", f.name, "--port", fake.path, "--force"])
            finally:
                sys.stdin = real
                fake.close()
        self.assertEqual(rc, 2)
        self.assertIn("--yes", err.getvalue())
        self.assertEqual(fake.events, [])

    def test_cli_flash_with_yes(self):
        import io, tempfile
        fake = FuturehomeDfu()
        with tempfile.NamedTemporaryFile(suffix=".gbl") as f:
            f.write(self.IMAGE)
            f.flush()
            out = io.StringIO()
            try:
                with contextlib.redirect_stdout(out):
                    rc = cr.main(["flash", "efr32mg12", f.name, "--port", fake.path,
                                  "--force", "--yes"])
            finally:
                fake.close()
        self.assertEqual(rc, 0, out.getvalue())
        self.assertIn("100%", out.getvalue())
        self.assertIn("version 1.15.3", out.getvalue())
        self.assert_received(fake)

    def only_stock(self, fake, chip="efr32mg12", image=None):
        import io, tempfile
        real, cr.pulse_reset = cr.pulse_reset, lambda line, low_s=0.05: True
        out = io.StringIO()
        with tempfile.NamedTemporaryFile(suffix=".gbl") as f:
            f.write(image or self.IMAGE)
            f.flush()
            try:
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                    rc = cr.main(["flash", chip, f.name, "--port", fake.path,
                                  "--force", "--yes", "--only-stock"])
            finally:
                cr.pulse_reset = real
                fake.close()
        return rc, out.getvalue()

    def test_only_stock_flashes_stock(self):
        fake = FuturehomeDfu()
        rc, out = self.only_stock(fake)
        self.assertEqual(rc, 0, out)
        self.assert_received(fake)

    def test_only_stock_resumes_in_bootloader(self):
        fake = FuturehomeDfu(mode="boot")
        rc, out = self.only_stock(fake)
        self.assertEqual(rc, 0, out)
        self.assert_received(fake)

    def test_only_stock_leaves_ncp_alone(self):
        fake = EzspDfu()
        rc, out = self.only_stock(fake)
        self.assertEqual(rc, 0, out)
        self.assertIn("left alone", out)
        self.assertEqual(fake.events, [])

    def test_only_stock_does_not_flash_silent_chip(self):
        fake = EzspDfu(hung=True)
        rc, out = self.only_stock(fake)
        self.assertEqual(rc, 1, out)
        self.assertIn("not flashed", out)
        self.assertEqual(fake.events, [])

    def test_only_stock_bg22(self):
        for kw, events in (({}, True), ({"app": "none", "mode": "dfu"}, True),
                           ({"app": "hci"}, False)):
            with self.subTest(**kw):
                fake = Bg22Dfu(**kw)
                rc, out = self.only_stock(fake, "efr32bg22", bg22_gbl())
                self.assertEqual(rc, 0, out)
                self.assertEqual("Flashed in" in out, events, out)
                self.assertEqual("left alone" in out, not events, out)

    def test_only_stock_bg22_without_version_is_not_flashed(self):
        class NoBootEvent(StockBgapi):
            BOOT = b""
        fake = NoBootEvent()
        rc, out = self.only_stock(fake, "efr32bg22", bg22_gbl())
        self.assertEqual(rc, 1, out)
        self.assertIn("not flashed", out)


class NvmBackup(unittest.TestCase):
    @staticmethod
    def reader_gbl(addr=0):
        img = bytearray(gbl.tag(gbl.TAG_HEADER, struct.pack("<II", 0x03000000, 0)))
        img += gbl.tag(gbl.TAG_APP, bytes(12) + b"cube-nvm-reader\x00")
        img += gbl.tag(gbl.TAG_PROG, struct.pack("<I", addr) + bytes(5000))
        img += struct.pack("<II", gbl.TAG_END, 4)
        return bytes(img) + struct.pack("<I", cr.zlib.crc32(img))

    def backup(self, fake, *extra, image=None, chip="efr32mg12"):
        """(exit status, output, backup or None)"""
        import io, tempfile
        real, cr.pulse_reset = cr.pulse_reset, lambda line, low_s=0.05: True
        out = io.StringIO()
        try:
            with tempfile.TemporaryDirectory() as d:
                path, reader = os.path.join(d, "nvm.bin"), os.path.join(d, "reader.gbl")
                with open(reader, "wb") as f:
                    f.write(image or self.reader_gbl())
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                    rc = cr.main(["nvm-backup", chip, path, "--port", fake.path, "--force",
                                  "--yes", "--reader", reader, *extra])
                data = None
                if os.path.exists(path):
                    self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
                    with open(path, "rb") as f:
                        data = f.read()
                self.assertFalse(os.path.exists(path + ".tmp"))
        finally:
            cr.pulse_reset = real
            fake.close()
        return rc, out.getvalue(), data

    def test_mg12_from_stock(self):
        fake = Mg12WithReader()
        rc, out, data = self.backup(fake, "--only-stock")
        self.assertEqual((rc, data), (0, fake.nvm), out)
        self.assertEqual(fake.events[0], "bootloader")

    def test_mg12_resumes_with_reader_running(self):
        fake = Mg12WithReader(reader=True)
        rc, out, data = self.backup(fake, "--only-stock")
        self.assertEqual((rc, data), (0, fake.nvm), out)
        self.assertEqual(fake.events, [])

    def test_mg12_differing_reads_give_no_backup(self):
        rc, out, data = self.backup(Mg12WithReader(reader=True, flip=True))
        self.assertEqual((rc, data), (1, None), out)
        self.assertIn("differ", out)

    def test_mg12_ncp_left_alone(self):
        fake = EzspDfu()
        rc, out, data = self.backup(fake, "--only-stock")
        self.assertEqual((rc, data), (0, None), out)
        self.assertEqual(fake.events, [])

    def test_mg12_reader_must_not_touch_nvm3(self):
        fake = Mg12WithReader()
        rc, out, data = self.backup(fake, image=self.reader_gbl(0xF7000 - 4096))
        self.assertEqual((rc, data), (2, None), out)
        self.assertEqual(fake.events, [])

    def test_only_stock_flash_replaces_the_reader(self):
        import io, tempfile
        fake = Mg12WithReader(reader=True)
        out = io.StringIO()
        with tempfile.NamedTemporaryFile(suffix=".gbl") as f:
            f.write(Flash.IMAGE)
            f.flush()
            try:
                with contextlib.redirect_stdout(out):
                    rc = cr.main(["flash", "efr32mg12", f.name, "--port", fake.path,
                                  "--force", "--yes", "--only-stock"])
            finally:
                fake.close()
        self.assertEqual(rc, 0, out.getvalue())
        self.assertEqual(bytes(fake.received[:len(Flash.IMAGE)]), Flash.IMAGE)

    def test_gbl_with_nvm3(self):
        nvm = bytes(range(256)) * 144
        tags = gbl.read_tags(cr.gbl_with_nvm3(Flash.IMAGE, nvm))  # checks the CRC
        self.assertEqual(gbl.prog_chunks(tags),
                         [(0xF7000, nvm)] + gbl.prog_chunks(gbl.read_tags(Flash.IMAGE)))
        with self.assertRaises(cr.FlashError):
            cr.gbl_with_nvm3(Flash.IMAGE, nvm[:-1])
        with self.assertRaises(cr.FlashError):
            cr.gbl_with_nvm3(self.reader_gbl(0xF7000), nvm)

    def test_zwave(self):
        fake = ZwaveNvm()
        rc, out, data = self.backup(fake, chip="zgm130s")
        self.assertEqual((rc, data), (0, fake.nvm), out)
        self.assertEqual(fake.events, ["open", "close"] * 2)

    def test_zwave_short_read_closes_and_fails(self):
        fake = ZwaveNvm(short=True)
        rc, out, data = self.backup(fake, chip="zgm130s")
        self.assertEqual((rc, data), (1, None), out)
        self.assertEqual(fake.events, ["open", "close"])


class ZwaveRestore(unittest.TestCase):
    OLD = zw_backup(tail=b"\x00" * 900)  # what is on the chip ends in data

    def restore(self, fake, backup):
        """(exit status, output, saved NVM or None)"""
        import io, tempfile
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as d:
            path, save = os.path.join(d, "in.bin"), os.path.join(d, "save.bin")
            with open(path, "wb") as f:
                f.write(backup)
            try:
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                    rc = cr.main(["nvm-restore", "zgm130s", path, "--save", save, "--port",
                                  fake.path, "--force", "--yes"])
            finally:
                fake.close()
            saved = None
            if os.path.exists(save):
                with open(save, "rb") as f:
                    saved = f.read()
        self.assertEqual(fake.flash[cr.ZW_NVM_SIZE:], fake.KEYS, "page after the NVM")
        return rc, out.getvalue(), saved

    def check(self, fake, new, attempts=1):
        rc, out, saved = self.restore(fake, new)
        self.assertEqual((rc, saved), (0, self.OLD), out)
        self.assertEqual(fake.flash[:cr.ZW_NVM_SIZE], new)
        self.assertEqual(fake.events, ["rf-off"] + ["write", "close"] * attempts + ["reset"])

    def test_restore(self):
        self.check(ZwaveFlash(self.OLD), zw_backup())

    def test_end_of_the_last_page(self):
        self.check(ZwaveFlash(self.OLD), zw_backup(tail=b"\x01\xff\xff\xff\xff"))

    def test_lost_answer_is_retried(self):
        self.check(ZwaveFlash(self.OLD, drop=1), zw_backup(), attempts=2)

    def test_after_an_interrupted_run(self):
        self.check(ZwaveFlash(self.OLD, open=True), zw_backup())

    def test_no_restart_on_a_bad_nvm(self):
        fake = ZwaveFlash(self.OLD, stuck=True)
        rc, out, _ = self.restore(fake, zw_backup())
        self.assertEqual(rc, 1)
        self.assertIn("INCOMPLETE", out)
        self.assertNotIn("reset", fake.events)

    def test_refusals_write_nothing(self):
        good = zw_backup()
        damaged = bytearray(good)
        damaged[6 * 2048 + 20] ^= 1
        for bad, words in ((self.OLD, "Z-Wave JS"), (zw_backup(tail=b"\x00"), "Z-Wave JS"),
                           (zw_backup(tail=b"\x00\xff"), "Z-Wave JS"),
                           (good[:-2048], "49152 bytes"), (b"\xff" * 49152, "not a ZGM130S"),
                           (bytes(damaged), "damaged"), (zw_backup((3, 18, 7, 0)), "7.18.3")):
            fake = ZwaveFlash(self.OLD)
            rc, out, _ = self.restore(fake, bad)
            self.assertNotEqual(rc, 0, words)
            self.assertIn(words, out)
            self.assertEqual((fake.events, fake.flash[:49152]), ([], self.OLD))

    def test_same_nvm_is_left_alone(self):
        fake = ZwaveFlash(zw_backup())
        rc, out, _ = self.restore(fake, zw_backup())
        self.assertEqual((rc, fake.events), (0, []), out)

    def test_the_fake_shows_the_hazard(self):
        fake = ZwaveFlash(self.OLD)
        fake.close()
        fake.write(cr.ZW_NVM_SIZE - 32, bytes(32))
        self.assertNotEqual(fake.flash[cr.ZW_NVM_SIZE:], fake.KEYS)


if __name__ == "__main__":
    unittest.main(verbosity=2)
