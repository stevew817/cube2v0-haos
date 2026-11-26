#!/usr/bin/env bash
# Back up the partitions currently on a Cube-2v0-EU (RK3328) eMMC.
#
# Hold the function button while connecting USB-C. The U-Boot already on the
# Cube enumerates in Loader mode, and this script reads the eMMC through it.
# A Cube in Maskrom mode has no U-Boot running; only then does this script
# build the board-support usbplug loader and download it with rkdeveloptool.
# Either way it reads every partition described by the GPT (or, if there is
# no GPT, the Rockchip parameter table).
#
# Sectors before the first partition are saved as well. That region is not a
# partition, but it holds the idbloader, U-Boot, and the partition table the
# boot ROM needs. partition-table.json records the GPT (GUIDs, attributes,
# primary and backup locations) or the Rockchip parameter block, and the image
# file that restores every region.
#
# The script reads the eMMC. The one write is the U-Boot patch below.
# Re-run with the same -o directory to resume a dump that was interrupted:
# completed images are left in place.
#
# U-Boot as shipped on some Cubes cannot read past 32 MiB and returns 0xCC
# for every byte beyond that. When the table has a rootfs partition, one
# block of it is read before anything else past that boundary. An all-0xCC
# block means this is that U-Boot. The script reads the uboot partition (it
# sits under 32 MiB, so the bug does not hide it), turns the check that
# enters the broken read path into a direct branch, updates the Rockchip CRC
# and SHA256 in every duplicated copy, and writes the partition back. The
# copy running in RAM is unchanged, so the backup stops until the Cube is
# put into loader mode again and the script is run once more.
# ./flash.sh backup invokes this file. That script also flashes an
# unpacked HAOS image and restores the steps written to partition-table.json.
#
# Usage:
#   scripts/backup-emmc-partitions.sh [-o DIR] [--list-only] [--rebuild]
#                                    [--loader FILE] [--bsp DIR]

set -euo pipefail

# This file lives in scripts/. Top-level BASH_SOURCE is this file both when it
# is executed and when flash.sh sources it.
BACKUP_SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)

SECTOR_SIZE=512
# Each rkdeveloptool rl call covers this many sectors (32 MiB). A failed call
# then only has to be repeated for that slice, and a re-run can continue
# from the bytes already written.
CHUNK_SECTORS=$((32 * 1024 * 1024 / SECTOR_SIZE))
# Shipped U-Boot stops returning real data at this LBA and fills the buffer with 0xCC.
LOADER_READ_LIMIT_SECTORS=$((32 * 1024 * 1024 / SECTOR_SIZE))
MIN_LOADER_BYTES=65536
LOADER_NAME="cube2v0eu-maskrom-loader-usbplug.bin"

OUT_DIR=""
BSP_DIR=""
LOADER=""
REBUILD=0
LIST_ONLY=0

usage() {
  cat <<EOF
Usage: ${0##*/} [-o DIR] [--list-only] [--rebuild] [--loader FILE] [--bsp DIR]

  -o DIR         Directory for the images (default: ./emmc-backup-YYYYMMDD-HHMMSS)
  --list-only    Print the partition table and do not read images
  --rebuild      Rebuild the maskrom usbplug loader with the BSP makefile
  --loader FILE  Use this usbplug binary instead of the BSP output
  --bsp DIR      Board-support directory (default: discovered from this script)

The Cube must already be in Loader or Maskrom mode. Loader mode is the U-Boot
on the Cube: hold the function button while connecting USB-C. Maskrom mode has
no U-Boot running; this script then downloads a usbplug loader.
EOF
}

die() {
  printf 'Error: %s\n' "$*" >&2
  exit 1
}

repo_root() {
  cd "$BACKUP_SCRIPT_DIR/.." && pwd
}

prepare() {
  while [[ $# -gt 0 ]]; do
    case "$1" in
      -o)
        [[ $# -ge 2 ]] || die "-o needs a directory"
        OUT_DIR=$2
        shift 2
        ;;
      --bsp)
        [[ $# -ge 2 ]] || die "--bsp needs a directory"
        BSP_DIR=$2
        shift 2
        ;;
      --loader)
        [[ $# -ge 2 ]] || die "--loader needs a file"
        LOADER=$2
        shift 2
        ;;
      --rebuild)
        REBUILD=1
        shift
        ;;
      --list-only)
        LIST_ONLY=1
        shift
        ;;
      -h|--help)
        usage
        exit 0
        ;;
      *)
        die "unknown argument: $1 (try --help)"
        ;;
    esac
  done

  command -v rkdeveloptool >/dev/null 2>&1 || die "rkdeveloptool is not on PATH"
  command -v python3 >/dev/null 2>&1 || die "python3 is required to parse the partition table"

  if [[ -z "$OUT_DIR" ]]; then
    OUT_DIR=$PWD/emmc-backup-$(date +%Y%m%d-%H%M%S)
  fi
  mkdir -p "$OUT_DIR"
  OUT_DIR=$(cd "$OUT_DIR" && pwd)
}

# Maskrom mode only. Loader mode uses the U-Boot already running on the Cube.
ensure_loader() {
  if [[ -n "$LOADER" ]]; then
    LOADER=$(cd "$(dirname "$LOADER")" && pwd)/$(basename "$LOADER")
    [[ -f "$LOADER" ]] || die "loader not found: $LOADER"
    return 0
  fi

  if [[ -z "$BSP_DIR" ]]; then
    BSP_DIR=$(repo_root)/futurehome-cube2v0eu-boardsupport
  fi
  if [[ ! -d "$BSP_DIR" ]]; then
    die "board-support directory not found: $BSP_DIR. It is only needed when the Cube is in Maskrom mode."
  fi
  BSP_DIR=$(cd "$BSP_DIR" && pwd)
  [[ -f "$BSP_DIR/Makefile" ]] || die "no Makefile in $BSP_DIR"
  command -v make >/dev/null 2>&1 || die "make is required to build the usbplug loader"

  LOADER=$BSP_DIR/$LOADER_NAME
  local bytes=0
  if [[ -f "$LOADER" ]]; then
    bytes=$(wc -c < "$LOADER" | tr -d '[:space:]')
  fi
  if [[ "$REBUILD" -eq 0 && "$bytes" -ge "$MIN_LOADER_BYTES" ]]; then
    printf 'Using existing usbplug loader %s (%s bytes)\n' "$LOADER" "$bytes"
    return 0
  fi

  printf 'Building usbplug loader with %s\n' "$BSP_DIR/Makefile"
  make -C "$BSP_DIR" "$LOADER_NAME"
  [[ -f "$LOADER" ]] || die "make finished but $LOADER is missing"
  bytes=$(wc -c < "$LOADER" | tr -d '[:space:]')
  [[ "$bytes" -ge "$MIN_LOADER_BYTES" ]] || die "usbplug loader is only $bytes bytes; the build did not produce a usable image"
}

# rkdeveloptool writes log/ into the current directory. Run it from the backup
# directory so that log stays with the images.
rk() {
  ( cd "$OUT_DIR" && rkdeveloptool "$@" )
}

device_list() {
  rk ld 2>&1 | tr -d '\r' || true
}

# Sets DEVICE_MODE. Returns 1 when no device is present. Exits when more than
# one Rockchip device is attached, so a dump cannot target the wrong board.
read_device_mode() {
  local list count
  list=$(device_list)
  count=$(printf '%s\n' "$list" | grep -c '^DevNo=' || true)
  if [[ "$count" -gt 1 ]]; then
    printf '%s\n' "$list" >&2
    die "more than one Rockchip USB device is connected"
  fi
  if [[ "$count" -eq 0 ]]; then
    DEVICE_MODE=""
    return 1
  fi
  DEVICE_MODE=$(printf '%s\n' "$list" | awk '/^DevNo=/{print $NF; exit}')
}

wait_for_mode() {
  local want=$1 timeout=$2 start now
  start=$(date +%s)
  while true; do
    if read_device_mode && [[ "$DEVICE_MODE" == "$want" ]]; then
      return 0
    fi
    now=$(date +%s)
    if (( now - start >= timeout )); then
      printf 'Last device listing:\n%s\n' "$(device_list)" >&2
      die "timed out waiting for $want mode"
    fi
    sleep 0.5
  done
}

load_usbplug() {
  if ! read_device_mode; then
    die "no Rockchip device found. Hold the function button while connecting USB-C so the U-Boot on the Cube enters loader mode, then run this script again."
  fi
  printf 'Rockchip USB device is in %s mode\n' "$DEVICE_MODE"

  if [[ "$DEVICE_MODE" == "Loader" ]]; then
    rk td
    return 0
  fi

  # Maskrom, or any other mode: download a usbplug loader and let it
  # re-enumerate as Loader. Build that binary only on this path.
  printf 'Not in Loader mode; resetting into Maskrom\n'
  ensure_loader
  rk rd 3 || true
  wait_for_mode Maskrom 30
  rk db "$LOADER" || die "failed to download the usbplug loader in Maskrom mode"
  wait_for_mode Loader 30
  rk td
}

file_size() {
  if [[ -f "$1" ]]; then
    wc -c < "$1" | tr -d '[:space:]'
  else
    printf '0\n'
  fi
}

human_bytes() {
  awk -v bytes="$1" 'BEGIN {
    split("B KiB MiB GiB TiB", units)
    i = 1
    while (bytes >= 1024 && i < 5) {
      bytes /= 1024
      i++
    }
    if (i == 1)
      printf "%d %s", bytes, units[i]
    else
      printf "%.1f %s", bytes, units[i]
  }'
}

# Read count sectors at start into dest. An existing dest of the right size is
# kept, so a second run with the same -o directory continues where it stopped.
read_lba() {
  local start=$1 count=$2 dest=$3
  local expect off n chunk_bytes got tmp done_bytes

  expect=$((count * SECTOR_SIZE))
  done_bytes=$(file_size "$dest")
  if [[ "$done_bytes" -eq "$expect" ]]; then
    printf '  already complete (%s)\n' "$(human_bytes "$expect")"
    return 0
  fi
  if (( done_bytes > expect )) || (( done_bytes % SECTOR_SIZE != 0 )); then
    rm -f "$dest"
    done_bytes=0
  fi

  off=$((done_bytes / SECTOR_SIZE))
  if (( off > 0 )); then
    printf '  resuming at sector %d (%s already saved)\n' \
      "$((start + off))" "$(human_bytes "$done_bytes")"
  fi

  while (( off < count )); do
    n=$((count - off))
    if (( n > CHUNK_SECTORS )); then
      n=$CHUNK_SECTORS
    fi
    tmp=$dest.part
    rm -f "$tmp"
    printf '  reading LBA %d + %d sectors (%s / %s)\n' \
      "$((start + off))" "$n" \
      "$(human_bytes $(((off + n) * SECTOR_SIZE)))" \
      "$(human_bytes "$expect")"
    if ! rk rl $((start + off)) "$n" "$tmp"; then
      rm -f "$tmp"
      if [[ "${READ_LBA_OPTIONAL:-0}" -eq 1 ]]; then
        return 1
      fi
      die "read failed at LBA $((start + off))"
    fi
    got=$(file_size "$tmp")
    chunk_bytes=$((n * SECTOR_SIZE))
    if [[ "$got" -ne "$chunk_bytes" ]]; then
      rm -f "$tmp"
      if [[ "${READ_LBA_OPTIONAL:-0}" -eq 1 ]]; then
        return 1
      fi
      die "short read at LBA $((start + off)): got $got bytes, expected $chunk_bytes"
    fi
    cat "$tmp" >> "$dest"
    rm -f "$tmp"
    off=$((off + n))
  done

  got=$(file_size "$dest")
  if [[ "$got" -ne "$expect" ]]; then
    if [[ "${READ_LBA_OPTIONAL:-0}" -eq 1 ]]; then
      return 1
    fi
    die "size mismatch for $dest: got $got, expected $expect"
  fi
}

# True when every byte of the file is 0xCC.
block_is_all_cc() {
  local leftover
  leftover=$(LC_ALL=C tr -d '\314' < "$1" | wc -c | tr -d '[:space:]')
  [[ "$leftover" -eq 0 ]]
}

# Rewrite an OEM uboot partition image so reads past 32 MiB work.
# Prints "patched" or "already" on stdout. The on-disk image is four copies
# of a Rockchip LOADER image; each copy has its own CRC and SHA256.
patch_uboot_image() {
  python3 - "$1" "$2" <<'PY'
import hashlib
import struct
import sys

COPY = 0x100000
HEADER = 0x800
# cmp x4, #0x40; b.ls #+0x28  ->  cmp x4, #0x40; b #+0x28
# The OEM image falls through that compare into the read path that returns
# 0xCC past 32 MiB. The patched image branches unconditionally, so that path
# never runs. Found by comparing backup/uboot-original.img with backup/01-uboot.img.
OLD = bytes.fromhex("9f4040f149010054")
NEW = bytes.fromhex("9f4040f10a000014")
POLY = 0x04C10DB7


def die(message):
    print("Error: " + message, file=sys.stderr)
    sys.exit(1)


def crc_table():
    table = []
    for index in range(256):
        crc = index << 24
        for _ in range(8):
            if crc & 0x80000000:
                crc = ((crc << 1) ^ POLY) & 0xFFFFFFFF
            else:
                crc = (crc << 1) & 0xFFFFFFFF
        table.append(crc)
    return table


CRC_TABLE = crc_table()


def crc32_rk(data):
    # Rockchip's non-reflected CRC (poly 0x04C10DB7), init 0, no final xor.
    # This is what loaderimage stores in the LOADER header, not IEEE CRC-32.
    crc = 0
    for byte in data:
        crc = CRC_TABLE[((crc >> 24) ^ byte) & 255] ^ ((crc << 8) & 0xFFFFFFFF)
    return crc


def loader_headers(data):
    headers = []
    start = 0
    while True:
        offset = data.find(b"LOADER  ", start)
        if offset < 0:
            return headers
        if offset % COPY != 0:
            die("LOADER header at %#x is not on a 1 MiB copy boundary" % offset)
        headers.append(offset)
        start = offset + 8


def refresh_header(data, offset):
    version = struct.unpack_from("<I", data, offset + 8)[0]
    addr, size = struct.unpack_from("<II", data, offset + 0x10)
    hash_len = struct.unpack_from("<I", data, offset + 0x1C)[0]
    if hash_len != 32:
        die("LOADER copy at %#x has hash_len %d, expected 32" % (offset, hash_len))
    payload_end = offset + HEADER + size
    if size < 1 or payload_end > len(data):
        die("LOADER copy at %#x payload does not fit in the image" % offset)
    payload = data[offset + HEADER:payload_end]
    struct.pack_into("<I", data, offset + 0x18, crc32_rk(payload))
    digest = hashlib.sha256()
    digest.update(payload)
    # loaderimage hashes version and the following reserved word only when
    # the version is non-zero, then the load address, size, and hash length.
    if version > 0:
        digest.update(data[offset + 8:offset + 16])
    digest.update(struct.pack("<III", addr, size, hash_len))
    data[offset + 0x20:offset + 0x40] = digest.digest()


def main():
    if len(sys.argv) != 3:
        die("patch-uboot expects source and destination")
    source, dest = sys.argv[1], sys.argv[2]
    try:
        original = open(source, "rb").read()
    except OSError as exc:
        die("cannot read %s: %s" % (source, exc))
    headers = loader_headers(original)
    if not headers:
        die("%s has no LOADER header" % source)
    old_sites = original.count(OLD)
    if old_sites == 0:
        if original.count(NEW) == len(headers):
            print("already")
            return
        die("%s does not contain the OEM 32 MiB loader check" % source)
    if old_sites != len(headers):
        die(
            "%s has %d LOADER copies but %d copies of the 32 MiB check"
            % (source, len(headers), old_sites)
        )
    patched = bytearray(original.replace(OLD, NEW))
    for offset in headers:
        refresh_header(patched, offset)
    try:
        with open(dest, "wb") as handle:
            handle.write(patched)
    except OSError as exc:
        die("cannot write %s: %s" % (dest, exc))
    print("patched")


main()
PY
}

# Read the uboot partition, patch every copy, and write it back.
# Does not return: the loader in RAM is still the broken one.
patch_oem_uboot() {
  local listfile=$1
  local start count name src dst status verify

  start=""
  while IFS=$'\t' read -r start count _ name; do
    case "$name" in
      uboot|uboot:*) break ;;
    esac
    start=""
  done < "$listfile"
  [[ -n "$start" ]] || die "rootfs is all 0xCC, but the partition table has no uboot partition to patch"
  if (( start < 0 || count < 1 )); then
    die "uboot partition range is empty"
  fi
  if (( start + count > LOADER_READ_LIMIT_SECTORS )); then
    die "uboot partition extends past 32 MiB, so this loader cannot read it for patching"
  fi

  src=$OUT_DIR/.uboot-from-device.img
  dst=$OUT_DIR/.uboot-patched.img
  rm -f "$src" "$dst"
  printf 'U-Boot on this Cube cannot read past 32 MiB. Reading the uboot partition at LBA %s to patch it.\n' "$start"
  read_lba "$start" "$count" "$src"

  status=$(patch_uboot_image "$src" "$dst") || exit 1
  case "$status" in
    already)
      rm -f "$src"
      printf 'The uboot partition is already patched, but the U-Boot in RAM is still the unpatched copy.\nHold the function button, reconnect USB-C, and run the backup again.\n' >&2
      exit 1
      ;;
    patched) ;;
    *)
      die "unexpected uboot patch result: $status"
      ;;
  esac

  printf 'Writing patched uboot to LBA %s\n' "$start"
  rk wl "$start" "$dst" || die "failed to write the patched uboot partition"

  verify=$OUT_DIR/.uboot-verify.img
  rm -f "$verify"
  printf 'Reading uboot back to confirm the patch\n'
  read_lba "$start" "$count" "$verify"
  if ! cmp -s "$dst" "$verify"; then
    rm -f "$verify"
    die "patched uboot read-back does not match the image that was written"
  fi
  rm -f "$src" "$verify"
  printf 'Patched U-Boot and wrote it to the uboot partition at LBA %s.\n' "$start" >&2
  printf 'The U-Boot running now is still the unpatched copy in RAM, so this backup stops here.\n' >&2
  printf 'Hold the function button, reconnect USB-C so the Cube enters loader mode, and run the backup again.\n' >&2
  exit 1
}

# Shipped U-Boot cannot read past 32 MiB. Rootfs sits past that line on these
# boards, so one block of it shows the bug before a dump of 0xCC is saved.
check_rootfs_readable() {
  local listfile=$1
  local start count name probe tmp

  while IFS=$'\t' read -r start count _ name; do
    case "$name" in
      rootfs|rootfs:*) ;;
      *) continue ;;
    esac
    # A rootfs that ends at or before 32 MiB cannot show this bug.
    if (( start + count <= LOADER_READ_LIMIT_SECTORS )); then
      return 0
    fi
    if (( start >= LOADER_READ_LIMIT_SECTORS )); then
      probe=$start
    else
      probe=$LOADER_READ_LIMIT_SECTORS
    fi
    printf 'Probing rootfs at LBA %s for the 32 MiB loader bug\n' "$probe"
    tmp=$OUT_DIR/.rootfs-probe.bin
    rm -f "$tmp"
    if ! rk rl "$probe" 1 "$tmp"; then
      rm -f "$tmp"
      die "failed to read rootfs at LBA $probe"
    fi
    if [[ "$(file_size "$tmp")" -ne "$SECTOR_SIZE" ]]; then
      rm -f "$tmp"
      die "short read probing rootfs at LBA $probe"
    fi
    if block_is_all_cc "$tmp"; then
      rm -f "$tmp"
      if [[ "$LIST_ONLY" -eq 1 ]]; then
        die "rootfs at LBA $probe is all 0xCC. Re-run without --list-only to patch U-Boot before taking a backup."
      fi
      patch_oem_uboot "$listfile"
    fi
    rm -f "$tmp"
    return 0
  done < "$listfile"
}

flash_sectors() {
  local info line
  info=$(rk rfi 2>&1 | tr -d '\r')
  printf '%s\n' "$info" > "$OUT_DIR/flash-info.txt"
  line=$(printf '%s\n' "$info" | sed -n 's/.*Flash Size:[[:space:]]*\([0-9][0-9]*\)[[:space:]]*Sectors.*/\1/p' | head -n 1)
  [[ -n "$line" ]] || die "could not parse the eMMC sector count from rkdeveloptool rfi"
  printf '%s\n' "$line"
}

layout_tool() {
  python3 - "$@" <<'PY'
import json
import os
import re
import struct
import sys
import zlib
from datetime import datetime, timezone

SECTOR = 512
PARAMETER_LBA = 0x2000
PARAMETER_SECTORS = 512
PRIMARY_SECTORS = 34


def die(message):
    print("Error: " + message, file=sys.stderr)
    sys.exit(1)


def format_guid(raw):
    d1, d2, d3 = struct.unpack_from("<IHH", raw, 0)
    return "%08x-%04x-%04x-%s-%s" % (d1, d2, d3, raw[8:10].hex(), raw[10:16].hex())


def sanitize(name):
    base = name.split(":", 1)[0]
    chars = []
    for ch in base:
        if ("A" <= ch <= "Z") or ("a" <= ch <= "z") or ("0" <= ch <= "9") or ch in "._+-":
            chars.append(ch)
        else:
            chars.append("_")
    cleaned = "".join(chars).lstrip("_")
    return cleaned or "part"


def backup_span(alternate_lba, num_entries, entry_size, flash_sectors):
    entry_sectors = (num_entries * entry_size + SECTOR - 1) // SECTOR
    start = alternate_lba - entry_sectors
    sectors = entry_sectors + 1
    if start < PRIMARY_SECTORS or alternate_lba < start:
        return None
    if flash_sectors and (alternate_lba >= flash_sectors or start + sectors > flash_sectors):
        return None
    return start, sectors


def gpt_document(path, flash_sectors):
    try:
        data = open(path, "rb").read()
    except OSError:
        return None
    if len(data) < 2 * SECTOR or data[SECTOR:SECTOR + 8] != b"EFI PART":
        return None
    header_size = struct.unpack_from("<I", data, SECTOR + 12)[0]
    if header_size < 92 or header_size > SECTOR:
        return None
    header = bytearray(data[SECTOR:SECTOR + header_size])
    stored_crc = struct.unpack_from("<I", header, 16)[0]
    header[16:20] = b"\x00\x00\x00\x00"
    if (zlib.crc32(header) & 0xFFFFFFFF) != stored_crc:
        return None
    my_lba, alternate_lba, first_usable, last_usable = struct.unpack_from("<QQQQ", data, SECTOR + 24)
    if my_lba != 1:
        return None
    revision = struct.unpack_from("<I", data, SECTOR + 8)[0]
    disk_guid = data[SECTOR + 56:SECTOR + 72]
    entry_lba, num_entries, entry_size, array_crc = struct.unpack_from("<QIII", data, SECTOR + 72)
    if entry_size < 128 or num_entries < 1 or num_entries > 1024:
        return None
    array_bytes = num_entries * entry_size
    array_off = entry_lba * SECTOR
    if array_off + array_bytes > len(data):
        die(
            "GPT entries do not fit in the %d-byte primary table read; need %d bytes"
            % (len(data), array_off + array_bytes)
        )
    parts = []
    for index in range(num_entries):
        off = array_off + index * entry_size
        entry = data[off:off + entry_size]
        if entry[:16] == b"\x00" * 16:
            continue
        start, end, attributes = struct.unpack_from("<QQQ", entry, 32)
        if end < start:
            die("GPT entry %d has end LBA %d before start %d" % (index, end, start))
        name = entry[56:128].decode("utf-16le", errors="replace").split("\x00", 1)[0].strip()
        if not name:
            name = "part%d" % index
        parts.append({
            "role": "partition",
            "index": index,
            "name": name,
            "type_guid": format_guid(entry[0:16]),
            "unique_guid": format_guid(entry[16:32]),
            "attributes": "0x%016x" % attributes,
            "start_lba": start,
            "end_lba": end,
            "sectors": end - start + 1,
            "image_sectors": end - start + 1,
            "capped": False,
            "entry_hex": entry.hex(),
            "image": None,
            "image_saved": False,
        })
    if not parts:
        return None
    span = backup_span(alternate_lba, num_entries, entry_size, flash_sectors)
    backup = {
        "start_lba": span[0] if span else None,
        "sectors": span[1] if span else None,
        "file": "gpt-backup.bin",
        "readable": span is not None,
        "saved": False,
    }
    if span is None:
        backup["note"] = (
            "backup GPT is outside this flash; rebuild it from the primary header and entry_hex values"
        )
    return {
        "disk_sectors": alternate_lba + 1,
        "revision": revision,
        "header_size": header_size,
        "header_crc32": stored_crc,
        "my_lba": my_lba,
        "alternate_lba": alternate_lba,
        "first_usable_lba": first_usable,
        "last_usable_lba": last_usable,
        "disk_guid": format_guid(disk_guid),
        "partition_entry_lba": entry_lba,
        "num_partition_entries": num_entries,
        "sizeof_partition_entry": entry_size,
        "partition_array_crc32": array_crc,
        "primary": {
            "start_lba": 0,
            "sectors": PRIMARY_SECTORS,
            "file": "gpt-primary.bin",
            "saved": False,
        },
        "backup": backup,
        "partitions": parts,
    }


def parameter_document(path, flash_sectors):
    try:
        blob = open(path, "rb").read()
    except OSError:
        return None
    if len(blob) < 8 or blob[:4] != b"PARM":
        return None
    text_len = struct.unpack_from("<I", blob, 4)[0]
    if text_len < 1 or 8 + text_len > len(blob):
        return None
    raw = blob[8:8 + text_len]
    text = raw.decode("latin1").replace("\r", "")
    parts = []
    for line in text.split("\n"):
        if "mtdparts" not in line:
            continue
        for size_token, offset_token, name in re.findall(
            r"(-|0x[0-9A-Fa-f]+)@(0x[0-9A-Fa-f]+)\(([^)]*)\)", line
        ):
            start = int(offset_token, 16)
            name = name.strip() or ("part%d" % len(parts))
            grow = size_token == "-"
            if grow:
                if flash_sectors <= start:
                    die(
                        "parameter partition %s grows from LBA %d, but the flash is only %d sectors"
                        % (name, start, flash_sectors)
                    )
                sectors = flash_sectors - start
            else:
                sectors = int(size_token, 16)
            if sectors < 1:
                die("parameter partition %s has an empty size" % name)
            parts.append({
                "role": "partition",
                "index": len(parts),
                "name": name,
                "start_lba": start,
                "end_lba": start + sectors - 1,
                "sectors": sectors,
                "image_sectors": sectors,
                "capped": False,
                "grow": grow,
                "size_token": size_token,
                "offset_token": offset_token,
                "image": None,
                "image_saved": False,
            })
    if not parts:
        return None
    return {
        "start_lba": PARAMETER_LBA,
        "sectors": PARAMETER_SECTORS,
        "file": "parameter-area.bin",
        "saved": False,
        "text_bytes": text_len,
        "text": text,
        "partitions": parts,
    }


def active_parts(doc):
    if doc["source"] == "gpt":
        return doc["gpt"]["partitions"]
    return doc["parameter"]["partitions"]


def assign_names(parts):
    for number, part in enumerate(parts, start=1):
        part["image"] = "%02d-%s.img" % (number, sanitize(part["name"]))
        part["bytes"] = part["sectors"] * SECTOR
        part["image_bytes"] = part["image_sectors"] * SECTOR


def cap_parts(parts, limit):
    if not limit:
        return
    for part in parts:
        start = part["start_lba"]
        if start >= limit:
            die("partition %s starts at LBA %d, past the %d-sector flash" % (part["name"], start, limit))
        if start + part["sectors"] > limit:
            image_sectors = limit - start
            print(
                "Note: capping %s from %d to %d sectors so it stays inside the flash"
                % (part["name"], part["sectors"], image_sectors),
                file=sys.stderr,
            )
            part["image_sectors"] = image_sectors
            part["capped"] = True


def write_table(doc, table_path, tsv_path):
    parts = active_parts(doc)
    with open(tsv_path, "w", encoding="utf-8") as tsv, open(table_path, "w", encoding="utf-8") as table:
        table.write("Partition table source: %s\n" % doc["source"])
        table.write("Details: partition-table.json\n")
        if doc["flash_sectors"]:
            table.write(
                "Flash size: %d sectors (%d bytes)\n"
                % (doc["flash_sectors"], doc["flash_sectors"] * SECTOR)
            )
        table.write("\n")
        table.write(
            "%-4s %-24s %12s %12s %12s %10s\n" % ("#", "Name", "Start LBA", "End LBA", "Sectors", "Size")
        )
        tsv.write("index\tstart\tsectors\tname\tfile\n")
        for part in parts:
            table.write(
                "%-4d %-24s %12d %12d %12d %10d\n"
                % (
                    part["index"],
                    part["name"],
                    part["start_lba"],
                    part["end_lba"],
                    part["sectors"],
                    part["sectors"] * SECTOR,
                )
            )
            tsv.write(
                "%d\t%d\t%d\t%s\t%s\n"
                % (part["index"], part["start_lba"], part["image_sectors"], part["name"], part["image"])
            )
        if any(part["capped"] for part in parts):
            table.write(
                "One or more images were shortened to the reported flash size. See partition-table.json.\n"
            )
        table.write("\n")


def cmd_parse(argv):
    gpt_path, param_path, flash_sectors_s, table_path, tsv_path, json_path, loader = argv
    flash_sectors = int(flash_sectors_s)
    gpt = gpt_document(gpt_path, flash_sectors)
    parameter = parameter_document(param_path, flash_sectors)
    if gpt is not None:
        source = "gpt"
        disk_sectors = gpt["disk_sectors"]
        if flash_sectors and disk_sectors != flash_sectors:
            print(
                "Note: GPT covers %d sectors; rkdeveloptool rfi reports %d"
                % (disk_sectors, flash_sectors),
                file=sys.stderr,
            )
    elif parameter is not None:
        source = "parameter"
        disk_sectors = flash_sectors
    else:
        die("no GPT and no Rockchip parameter partition table on the eMMC")
    doc = {
        "version": 1,
        "created_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "sector_size": SECTOR,
        "storage": "emmc",
        "storage_id": 1,
        "source": source,
        "flash_sectors": flash_sectors,
        "disk_sectors": disk_sectors,
        "loader": loader,
        "gpt": gpt,
        "parameter": parameter,
        "pre_partition": None,
        "complete": False,
        "incomplete_reasons": ["partition images have not been saved yet"],
        "restore": [],
        "restore_note": (
            "From this directory, run the rkdeveloptool commands in restore in order. "
            "They overwrite the eMMC. wl file sizes must be sectors * sector_size."
        ),
    }
    parts = active_parts(doc)
    parts.sort(key=lambda item: (item["start_lba"], item["index"]))
    cap_parts(parts, flash_sectors or disk_sectors)
    previous_end = None
    for part in parts:
        if previous_end is not None and part["start_lba"] <= previous_end:
            print(
                "Note: %s (LBA %d-%d) overlaps the previous partition (through LBA %d)"
                % (part["name"], part["start_lba"], part["end_lba"], previous_end),
                file=sys.stderr,
            )
        previous_end = part["end_lba"]
    assign_names(parts)
    first = parts[0]["start_lba"]
    if first > 0:
        doc["pre_partition"] = {
            "role": "pre-partition",
            "name": "loader",
            "start_lba": 0,
            "sectors": first,
            "bytes": first * SECTOR,
            "file": "00-loader.img",
            "image_saved": False,
            "note": "idbloader, U-Boot, and the primary partition table. This is not a partition entry.",
        }
    write_table(doc, table_path, tsv_path)
    with open(json_path, "w", encoding="utf-8") as handle:
        json.dump(doc, handle, indent=2, ensure_ascii=False)
        handle.write("\n")
    print(source)


def file_ok(directory, name, sectors, sector_size):
    if not name or not sectors:
        return False
    path = os.path.join(directory, name)
    try:
        return os.path.getsize(path) == sectors * sector_size
    except OSError:
        return False


def region_span(region):
    if "image_sectors" in region:
        return region["start_lba"], region["image_sectors"]
    return region["start_lba"], region["sectors"]


def contains(start, sectors, other_start, other_sectors):
    return other_start <= start and other_start + other_sectors >= start + sectors


def range_covered(start, sectors, regions):
    for region in regions:
        other_start, other_sectors = region_span(region)
        if contains(start, sectors, other_start, other_sectors):
            return True
    return False


def cmd_finalize(argv):
    json_path, table_path, loader = argv
    with open(json_path, encoding="utf-8") as handle:
        doc = json.load(handle)
    if loader:
        doc["loader"] = loader
    directory = os.path.dirname(os.path.abspath(json_path))
    sector_size = doc["sector_size"]
    saved_data = []
    pre = doc.get("pre_partition")
    if pre:
        pre["image_saved"] = file_ok(directory, pre["file"], pre["sectors"], sector_size)
        if pre["image_saved"]:
            saved_data.append(pre)
    for part in active_parts(doc):
        part["image_saved"] = file_ok(directory, part["image"], part["image_sectors"], sector_size)
        if part["image_saved"]:
            saved_data.append(part)
    if doc.get("gpt"):
        primary = doc["gpt"]["primary"]
        primary["saved"] = file_ok(directory, primary["file"], primary["sectors"], sector_size)
        backup = doc["gpt"]["backup"]
        if backup.get("readable"):
            backup["saved"] = file_ok(directory, backup["file"], backup["sectors"], sector_size)
        else:
            backup["saved"] = False
    if doc.get("parameter"):
        param = doc["parameter"]
        param["saved"] = file_ok(directory, param["file"], param["sectors"], sector_size)

    reasons = []
    if pre and not pre["image_saved"]:
        reasons.append("pre-partition image %s was not saved" % pre["file"])
    for part in active_parts(doc):
        if part.get("capped"):
            reasons.append("%s was shortened to fit the reported flash size" % part["name"])
        if not part["image_saved"]:
            reasons.append("partition image %s was not saved" % part["image"])
    table_regions = []
    if doc.get("gpt"):
        primary = doc["gpt"]["primary"]
        primary_covered = range_covered(primary["start_lba"], primary["sectors"], saved_data)
        if not primary["saved"] and not primary_covered:
            reasons.append("primary GPT %s was not saved" % primary["file"])
        elif primary["saved"] and not primary_covered:
            table_regions.append(primary)
        backup = doc["gpt"]["backup"]
        if backup.get("readable"):
            backup_covered = range_covered(backup["start_lba"], backup["sectors"], saved_data)
            if backup.get("saved") and not backup_covered:
                table_regions.append(backup)
            elif not backup.get("saved") and not backup_covered:
                reasons.append("backup GPT %s was not saved" % backup["file"])
    if doc.get("parameter"):
        param = doc["parameter"]
        param_covered = range_covered(param["start_lba"], param["sectors"], saved_data)
        if param["saved"] and not param_covered:
            table_regions.append(param)
        elif not param["saved"] and not param_covered:
            reasons.append("parameter area %s was not saved" % param["file"])

    doc["complete"] = not reasons
    doc["incomplete_reasons"] = reasons
    restore = []
    loader_file = doc.get("loader") or loader
    # db is the maskrom usbplug download. A backup taken in U-Boot loader
    # mode has no such file; the Cube is put back in loader mode by holding
    # the function button.
    if loader_file:
        restore.append({"op": "db", "file": loader_file})
    restore.append({"op": "cs", "storage": doc["storage_id"]})
    for region in saved_data + table_regions:
        start, sectors = region_span(region)
        restore.append({
            "op": "wl",
            "start_lba": start,
            "sectors": sectors,
            "file": region.get("file") or region.get("image"),
        })
    restore.append({"op": "rd"})
    doc["restore"] = restore
    with open(json_path, "w", encoding="utf-8") as handle:
        json.dump(doc, handle, indent=2, ensure_ascii=False)
        handle.write("\n")
    with open(table_path, "a", encoding="utf-8") as table:
        if reasons:
            table.write("This backup is incomplete: %s\n" % "; ".join(reasons))
        table.write("\nRestore from this directory. partition-table.json is the full description.\n")
        table.write("These commands overwrite the eMMC:\n")
        for step in restore:
            if step["op"] == "db":
                table.write("  rkdeveloptool db %s\n" % step["file"])
            elif step["op"] == "cs":
                table.write("  rkdeveloptool cs %s\n" % step["storage"])
            elif step["op"] == "wl":
                table.write("  rkdeveloptool wl %s %s\n" % (step["start_lba"], step["file"]))
            elif step["op"] == "rd":
                table.write("  rkdeveloptool rd\n")
    if reasons:
        print("incomplete: " + "; ".join(reasons))
    else:
        print("complete")


def cmd_backup_span(argv):
    with open(argv[0], encoding="utf-8") as handle:
        doc = json.load(handle)
    backup = ((doc.get("gpt") or {}).get("backup")) or {}
    if not backup.get("readable"):
        sys.exit(2)
    print("%d %d" % (backup["start_lba"], backup["sectors"]))


def cmd_read_list(argv):
    with open(argv[0], encoding="utf-8") as handle:
        doc = json.load(handle)
    pre = doc.get("pre_partition")
    if pre:
        print("%d\t%d\t%s\t%s" % (pre["start_lba"], pre["sectors"], pre["file"], pre["name"]))
    for part in active_parts(doc):
        print("%d\t%d\t%s\t%s" % (part["start_lba"], part["image_sectors"], part["image"], part["name"]))


def main():
    if len(sys.argv) < 2:
        die("missing layout command")
    cmd = sys.argv[1]
    args = sys.argv[2:]
    if cmd == "parse":
        if len(args) != 7:
            die("parse expects gpt, parameter, sectors, table, tsv, json, loader")
        cmd_parse(args)
    elif cmd == "finalize":
        if len(args) != 3:
            die("finalize expects json, table, loader")
        cmd_finalize(args)
    elif cmd == "backup-span":
        if len(args) != 1:
            die("backup-span expects json")
        cmd_backup_span(args)
    elif cmd == "read-list":
        if len(args) != 1:
            die("read-list expects json")
        cmd_read_list(args)
    else:
        die("unknown layout command %s" % cmd)


main()
PY
}

parse_layout() {
  layout_tool parse "$@"
}

backup_partitions() {
  local sectors gpt_bin param_bin layout tsv json source_name
  local start count file name listfile total step do_read span bstart bcount

  printf 'Selecting eMMC and reading flash info\n'
  sectors=$(flash_sectors)
  printf 'eMMC is %s sectors (%s)\n' "$sectors" "$(human_bytes $((sectors * SECTOR_SIZE)))"

  gpt_bin=$OUT_DIR/gpt-primary.bin
  param_bin=$OUT_DIR/parameter-area.bin
  printf 'Reading the primary GPT\n'
  read_lba 0 34 "$gpt_bin"
  printf 'Reading the Rockchip parameter area at LBA 0x2000\n'
  if ! READ_LBA_OPTIONAL=1 read_lba $((0x2000)) 512 "$param_bin"; then
    rm -f "$param_bin"
    printf 'Parameter area could not be read; continuing with the GPT only\n' >&2
  fi

  if ! rk ppt > "$OUT_DIR/partition-table-rkdeveloptool.txt" 2>&1; then
    printf 'rkdeveloptool ppt did not find a table; parsing the raw sectors\n' >&2
  fi

  layout=$OUT_DIR/partition-table.txt
  tsv=$OUT_DIR/partitions.tsv
  json=$OUT_DIR/partition-table.json
  parse_layout "$gpt_bin" "$param_bin" "$sectors" "$layout" "$tsv" "$json" "$LOADER" \
    > "$OUT_DIR/partition-source.txt"
  source_name=$(tr -d '[:space:]' < "$OUT_DIR/partition-source.txt")
  printf 'Partition table (%s):\n' "$source_name"
  cat "$layout"

  listfile=$OUT_DIR/read-list.txt
  layout_tool read-list "$json" > "$listfile"
  check_rootfs_readable "$listfile"

  if span=$(layout_tool backup-span "$json"); then
    read -r bstart bcount <<<"$span"
    printf 'Reading backup GPT at LBA %s (%s sectors)\n' "$bstart" "$bcount"
    if ! READ_LBA_OPTIONAL=1 read_lba "$bstart" "$bcount" "$OUT_DIR/gpt-backup.bin"; then
      printf 'Backup GPT could not be read. partition-table.json will not list it as a restore step.\n' >&2
    fi
  fi

  do_read=1
  if [[ "$LIST_ONLY" -eq 1 ]]; then
    do_read=0
    printf 'List only: partition images will not be read.\n'
  fi

  total=$(wc -l < "$listfile" | tr -d '[:space:]')
  step=0
  while IFS=$'\t' read -r start count file name; do
    [[ -z "${start:-}" ]] && continue
    step=$((step + 1))
    printf '[%d/%d] %s -> %s (LBA %s, %s sectors, %s)\n' \
      "$step" "$total" "$name" "$file" "$start" "$count" \
      "$(human_bytes $((count * SECTOR_SIZE)))"
    if [[ "$do_read" -eq 1 ]]; then
      read_lba "$start" "$count" "$OUT_DIR/$file"
    fi
  done < "$listfile"

  layout_tool finalize "$json" "$layout" "$LOADER"
  if [[ "$do_read" -eq 1 ]]; then
    printf 'Backup written to %s\n' "$OUT_DIR"
  else
    printf 'Partition table written to %s\n' "$json"
  fi
}

main() {
  prepare "$@"
  load_usbplug
  backup_partitions
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
  main "$@"
fi
