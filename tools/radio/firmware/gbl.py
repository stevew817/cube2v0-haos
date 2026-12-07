#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Create, inspect and convert Gecko bootloader (GBL) files.

  gbl.py create --base ADDR --flash-end ADDR --ram START:END
                [--erase START:END ...] IMAGE.bin OUT.gbl
  gbl.py info IMAGE.gbl
  gbl.py hex [--flash START:END] IMAGE.gbl OUT.hex

create
  Writes an unsigned, unencrypted GBL from a flat application image, using
  only the four original tags: HEADER_V3 (version 3.0), APPLICATION, PROG and
  END. Every Gecko bootloader parses those, including the EFR32MG12's 1.7.0,
  which predates the compressed PROG tags, VERSION_DEPENDENCY and
  certificates.

  Before writing, the image is checked the way a bootloader's
  verifyApplication will check it, so a GBL that would leave the chip in the
  bootloader, or boot something broken, is not produced by accident:
    - the initial SP lies in RAM;
    - the reset vector is a Thumb address inside the image;
    - vector table word 13 points to an ApplicationProperties_t (major
      version 1) inside the image, with signatureType 0 (unsigned).

  --base       address the image is linked at (the vector table)
  --flash-end  first address past the application's flash
  --ram        RAM range the initial SP must fall in
  --erase      also erase this page-aligned flash range, typically NVM3
  --vector-last
               write the image with its reset vector (word 1) left erased,
               then the reset vector alone in a last PROG tag. A bootloader
               that writes in place (BGAPI UART DFU on the EFR32BG22) then
               sees an erased reset vector until the very end, and stays in
               DFU if the upload stops early. Needs a page-aligned --base.

  There is no erase tag among the original four, so --erase writes a PROG
  tag of 0xFF bytes over the range, ahead of the image. A Gecko bootloader
  erases each flash page before it writes to it, and writing 0xFF changes
  nothing, so the range ends up erased. This was checked on the EFR32MG12's
  bootloader 1.7.0: after a GBL flash, the unused rest of the last written
  page read 0xFF, and pages the GBL did not touch kept their old contents.
  The latter is why the erase is needed at all: another firmware's NVM3 data
  survives a normal GBL flash, and Gecko SDK 4.4's token manager asserts when
  it finds more objects there than its NVM3 cache holds
  (docs/ai/updating-to-zigbee-EZSP-NCP.md, "Leftover NVM3 data").

info
  Lists every tag with its offset and length, decodes the header, the
  application tag and the address range of each PROG/ERASEPROG chunk, and
  checks the CRC-32. Works on any GBL, including compressed, encrypted and
  signed ones; their payloads are named but not decoded.

hex
  Writes the bytes the GBL's PROG and ERASEPROG tags would put in flash as
  Intel HEX, so an SWD probe (OpenOCD `flash write_image`, J-Link
  `loadfile`, Simplicity Commander `flash`) writes exactly what the
  bootloader would have. It is the way back to a known image when the
  bootloader cannot be reached. Compressed (LZ4/LZMA), encrypted and
  bootloader-upgrade images are refused, as is any chunk outside --flash
  (default 0x0:0x100000).

AI-assisted: written with Claude Code.
"""
import argparse
import struct
import sys
import zlib

TAG_HEADER = 0x03A617EB
TAG_APP = 0xF40A0AF4
TAG_PROG = 0xFE0101FE
TAG_ERASEPROG = 0xFD0303FD
TAG_END = 0xFC0404FC

TAG_NAMES = {
    TAG_HEADER: "HEADER_V3",
    0xF50909F5: "BOOTLOADER",
    0x5EA617EB: "SE_UPGRADE",
    TAG_APP: "APPLICATION",
    0xF60808F6: "METADATA",
    TAG_PROG: "PROG",
    TAG_ERASEPROG: "ERASEPROG",
    0xFD0505FD: "PROG_LZ4",
    0xFD0707FD: "PROG_LZMA",
    0x76A617EB: "VERSION_DEPENDENCY",
    0xFB0505FB: "ENC_HEADER",
    0xFA0606FA: "ENC_INIT",
    0xF90707F9: "ENC_GBL_DATA",
    0xF70A0AF7: "SIGNATURE_ECDSA_P256",
    0xF30B0BF3: "CERTIFICATE_ECDSA_P256",
    TAG_END: "END",
}
# Tags whose data `hex` cannot reproduce as flash contents.
NOT_FOR_HEX = {
    0xFD0505FD: "LZ4-compressed program data",
    0xFD0707FD: "LZMA-compressed program data",
    0xFA0606FA: "encryption",
    0xF50909F5: "a bootloader upgrade",
    0x5EA617EB: "a secure element upgrade",
}

GBL_VERSION = 0x03000000
APP_PROPERTIES_MAGIC = bytes.fromhex("13b779fac925ddb7adf3cfe0f1b614b8")
APP_TYPES = {1 << 0: "Zigbee", 1 << 1: "Thread", 1 << 2: "Flex", 1 << 3: "Bluetooth",
             1 << 4: "MCU", 1 << 5: "Bluetooth app", 1 << 6: "bootloader", 1 << 7: "Z-Wave"}
FLASH_PAGE = 0x800  # EFR32 Series 1; Series 2 pages are 8 KB, which this also divides


def num(s: str) -> int:
    return int(s, 0)


def num_range(s: str) -> tuple[int, int]:
    lo, hi = s.split(":")
    return num(lo), num(hi)


# ---------------------------------------------------------------- reading


def read_tags(gbl: bytes) -> list[tuple[int, int, bytes]]:
    """[(offset, tag, body)] up to and including END, after checking the
    structure and the CRC-32."""
    if len(gbl) < 12 or struct.unpack_from("<I", gbl, 0)[0] != TAG_HEADER:
        raise SystemExit("not a GBL file")
    tags, off = [], 0
    while True:
        if off + 8 > len(gbl):
            raise SystemExit("truncated GBL: no END tag")
        tag, length = struct.unpack_from("<II", gbl, off)
        body = gbl[off + 8:off + 8 + length]
        if len(body) != length:
            raise SystemExit(f"tag {tag:#010x} at {off:#x} runs past the end of the file")
        tags.append((off, tag, body))
        off += 8 + length
        if tag == TAG_END:
            break
    if off != len(gbl):
        raise SystemExit(f"{len(gbl) - off} bytes after the END tag: file is damaged")
    if struct.unpack_from("<I", gbl, off - 4)[0] != zlib.crc32(gbl[:off - 4]):
        raise SystemExit("GBL CRC-32 does not match: file is damaged")
    return tags


def prog_chunks(tags) -> list[tuple[int, bytes]]:
    """[(address, data)] of the PROG/ERASEPROG tags, in file order."""
    return [(struct.unpack_from("<I", body)[0], body[4:])
            for _, tag, body in tags if tag in (TAG_PROG, TAG_ERASEPROG)]


def describe(tag: int, body: bytes) -> str:
    if tag == TAG_HEADER:
        version, gbl_type = struct.unpack_from("<II", body)
        kind = {0: "plain"}.get(gbl_type, "")
        flags = [n for b, n in ((1, "encrypted"), (1 << 8, "signed")) if gbl_type & b]
        return f"version {version:#010x}, type {gbl_type:#x} ({', '.join(flags) or kind or 'unknown'})"
    if tag == TAG_APP and len(body) >= 28:
        app_type, version, capabilities = struct.unpack_from("<III", body)
        product_id = body[12:28]
        types = [n for b, n in APP_TYPES.items() if app_type & b] or [f"{app_type:#x}"]
        return (f"type {'+'.join(types)}, version {version:#x}, capabilities {capabilities:#x}, "
                f"product id {product_id.hex() if any(product_id) else 'none'}")
    if tag in (TAG_PROG, TAG_ERASEPROG) and len(body) >= 4:
        addr = struct.unpack_from("<I", body)[0]
        data = body[4:]
        fill = " (all 0xFF: erases)" if data and data == b"\xff" * len(data) else ""
        return f"{addr:#010x}-{addr + len(data):#010x}{fill}"
    if tag == TAG_END:
        return f"CRC-32 {struct.unpack_from('<I', body)[0]:#010x} (matches)"
    return ""


# ---------------------------------------------------------------- create


def check_image(img: bytes, base: int, flash_end: int, ram: tuple[int, int]) -> bytes:
    """Return the ApplicationData_t (28 bytes) from the image's properties."""
    end = base + len(img)
    if end > flash_end:
        raise SystemExit(f"image ends at {end:#x}, past the end of flash {flash_end:#x}")
    sp, reset = struct.unpack_from("<II", img, 0)
    if not ram[0] <= sp <= ram[1]:
        raise SystemExit(f"initial SP {sp:#x} is not in RAM {ram[0]:#x}-{ram[1]:#x}")
    if not base < reset < end or not reset & 1:
        raise SystemExit(f"reset vector {reset:#x} is not a Thumb address inside the image")
    props = struct.unpack_from("<I", img, 13 * 4)[0]
    off = props - base
    if not 0 < off < len(img) - 64 or img[off:off + 16] != APP_PROPERTIES_MAGIC:
        raise SystemExit(f"vector table word 13 ({props:#x}) does not point to ApplicationProperties_t")
    struct_version, sig_type = struct.unpack_from("<II", img, off + 16)
    if struct_version & 0xFF != 1:
        raise SystemExit(f"ApplicationProperties_t major version {struct_version & 0xFF}; bootloaders expect 1")
    if sig_type != 0:
        raise SystemExit(f"signatureType {sig_type}: build unsigned, these bootloaders hold no keys")
    return img[off + 28:off + 56]


def check_erase(erase, base: int, img_len: int, flash_end: int) -> None:
    for start, end in erase:
        if start % FLASH_PAGE or end % FLASH_PAGE or not start < end:
            raise SystemExit(f"erase range {start:#x}-{end:#x} is not whole {FLASH_PAGE:#x}-byte pages")
        if end > flash_end:
            raise SystemExit(f"erase range {start:#x}-{end:#x} runs past the end of flash {flash_end:#x}")
        if start < base + img_len and base < end:
            raise SystemExit(f"erase range {start:#x}-{end:#x} overlaps the image")


def tag(tag_id: int, body: bytes) -> bytes:
    return struct.pack("<II", tag_id, len(body)) + body


def vector_last_chunks(img: bytes, base: int) -> list[tuple[int, bytes]]:
    """The image with its reset vector left erased, then the reset vector on
    its own. The bootloader erases a page only when a write starts on a page
    boundary, so the second write lands on the erased word without erasing
    anything; until it does, the reset vector reads 0xFFFFFFFF and the Gecko
    bootloader stays in DFU at the next reset."""
    return [(base, img[:4] + b"\xff" * 4 + img[8:]), (base + 4, img[4:8])]


def make_gbl(img: bytes, base: int, flash_end: int, ram: tuple[int, int], erase=(),
             vector_last: bool = False) -> bytes:
    app_data = check_image(img, base, flash_end, ram)
    check_erase(erase, base, len(img), flash_end)
    out = tag(TAG_HEADER, struct.pack("<II", GBL_VERSION, 0))
    out += tag(TAG_APP, app_data)
    # The erase goes first: if a bootloader refused the address, it would
    # stop before touching the application currently on the chip.
    for start, end in erase:
        out += tag(TAG_PROG, struct.pack("<I", start) + b"\xff" * (end - start))
    chunks = vector_last_chunks(img, base) if vector_last else [(base, img)]
    for addr, data in chunks:
        out += tag(TAG_PROG, struct.pack("<I", addr) + data)
    out += struct.pack("<II", TAG_END, 4)
    return out + struct.pack("<I", zlib.crc32(out))


def cmd_create(args) -> None:
    img = open(args.image, "rb").read()
    if len(img) % 4:
        img += b"\xff" * (4 - len(img) % 4)
    gbl = make_gbl(img, args.base, args.flash_end, args.ram, args.erase, args.vector_last)
    # Read it back: what the parser sees must be exactly what was meant.
    expected = [(s, b"\xff" * (e - s)) for s, e in args.erase]
    expected += vector_last_chunks(img, args.base) if args.vector_last else [(args.base, img)]
    if prog_chunks(read_tags(gbl)) != expected:
        raise SystemExit("internal error: the written GBL does not read back as intended")
    open(args.out, "wb").write(gbl)
    erased = "".join(f", erasing {s:#x}-{e:#x}" for s, e in args.erase)
    last = ", reset vector written last" if args.vector_last else ""
    print(f"{args.out}: {len(gbl)} bytes from a {len(img)}-byte image at {args.base:#x}{erased}{last}")


# ---------------------------------------------------------------- info


def cmd_info(args) -> None:
    tags = read_tags(open(args.image, "rb").read())
    for off, tag_id, body in tags:
        name = TAG_NAMES.get(tag_id, f"unknown {tag_id:#010x}")
        print(f"  {off:#08x}  {name:<22} {len(body):>7} bytes  {describe(tag_id, body)}")
    chunks = prog_chunks(tags)
    total = sum(len(d) for _, d in chunks)
    print(f"{args.image}: {len(tags)} tags, {len(chunks)} program chunk(s), {total} bytes of program data")


# ---------------------------------------------------------------- hex


def ihex(chunks) -> str:
    def rec(kind: int, addr: int, data: bytes) -> str:
        raw = bytes([len(data), addr >> 8, addr & 0xFF, kind]) + data
        return ":" + (raw + bytes([(-sum(raw)) & 0xFF])).hex().upper()

    lines, upper = [], None
    for addr, data in chunks:
        i = 0
        while i < len(data):
            a = addr + i
            if a >> 16 != upper:
                upper = a >> 16
                lines.append(rec(4, 0, struct.pack(">H", upper)))
            n = min(16, len(data) - i, 0x10000 - (a & 0xFFFF))  # never cross 64 KB
            lines.append(rec(0, a & 0xFFFF, data[i:i + n]))
            i += n
    lines.append(rec(1, 0, b""))
    return "\n".join(lines) + "\n"


def cmd_hex(args) -> None:
    tags = read_tags(open(args.image, "rb").read())
    for _, tag_id, _ in tags:
        if tag_id in NOT_FOR_HEX:
            raise SystemExit(f"GBL contains {NOT_FOR_HEX[tag_id]}; not supported")
    chunks = prog_chunks(tags)
    if not chunks:
        raise SystemExit("GBL holds no program data")
    spans = sorted((a, a + len(d)) for a, d in chunks)
    for (_, e), (b, _) in zip(spans, spans[1:]):
        if b < e:
            raise SystemExit(f"chunks overlap at {b:#x}")
    lo, hi = args.flash
    for a, e in spans:
        if a < lo or e > hi:
            raise SystemExit(f"chunk {a:#x}-{e:#x} lies outside flash {lo:#x}-{hi:#x}")
    open(args.out, "w").write(ihex(chunks))
    for a, e in spans:
        print(f"  {a:#08x}-{e:#08x}  {e - a} bytes")
    print(f"{args.out}: {len(chunks)} chunk(s), {sum(e - a for a, e in spans)} bytes")


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0],
                                 epilog="See the module docstring for details.")
    sub = ap.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("create", help="write an unsigned GBL from a flat application image")
    c.add_argument("--base", type=num, required=True, help="address the image is linked at")
    c.add_argument("--flash-end", type=num, required=True, help="first address past application flash")
    c.add_argument("--ram", type=num_range, required=True, help="RAM range START:END for the initial SP")
    c.add_argument("--erase", type=num_range, action="append", default=[],
                   help="also erase this page-aligned range START:END (repeatable)")
    c.add_argument("--vector-last", action="store_true",
                   help="write the reset vector in a last, separate PROG tag, so an "
                        "interrupted upload leaves it erased (bootloader stays in DFU)")
    c.add_argument("image", help="flat image (.bin)")
    c.add_argument("out", help="GBL to write")
    c.set_defaults(func=cmd_create)

    i = sub.add_parser("info", help="list a GBL's tags and check its CRC")
    i.add_argument("image")
    i.set_defaults(func=cmd_info)

    h = sub.add_parser("hex", help="write a GBL's program data as Intel HEX for an SWD probe")
    h.add_argument("--flash", type=num_range, default=(0x0, 0x100000),
                   help="main flash range START:END (default 0x0:0x100000)")
    h.add_argument("image")
    h.add_argument("out")
    h.set_defaults(func=cmd_hex)

    args = ap.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main(sys.argv[1:])
