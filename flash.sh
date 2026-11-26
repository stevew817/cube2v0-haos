#!/usr/bin/env bash
# Back up, flash, or restore the Cube-2v0-EU eMMC over USB.
#
# Hold the function button while connecting USB-C so the U-Boot on the Cube
# enumerates in Loader mode. backup delegates to backup-emmc-partitions.sh.
# flash unpacks the HAOS .img.xz and writes it from LBA 0 with rkdeveloptool.
# restore writes the steps that script stored in partition-table.json.
# Maskrom mode has no U-Boot running; only then is the usbplug loader built
# and downloaded.
#
# Usage:
#   ./flash.sh backup [args for backup-emmc-partitions.sh]
#   ./flash.sh flash [-i IMAGE] [--yes] [--no-reset] [--dry-run]
#                    [--rebuild] [--loader FILE] [--bsp DIR]
#   ./flash.sh restore [DIR] [--yes] [--no-reset] [--force] [--dry-run]
#                      [--rebuild] [--loader FILE] [--bsp DIR]

set -euo pipefail

ROOT_DIR=$(cd "$(dirname "$0")" && pwd)
BACKUP_SCRIPT=$ROOT_DIR/scripts/backup-emmc-partitions.sh

PARTIAL_IMAGE=""
PLAN_FILE=""

cleanup() {
  if [[ -n "$PARTIAL_IMAGE" ]]; then
    rm -f "$PARTIAL_IMAGE"
  fi
  if [[ -n "$PLAN_FILE" ]]; then
    rm -f "$PLAN_FILE"
  fi
}

flash_usage() {
  cat <<EOF
Usage: ${0##*/} <command> [options]

Commands:
  backup     Read the eMMC. Remaining arguments are passed to
             backup-emmc-partitions.sh (for example -o DIR).
  flash      Unpack an HAOS .img.xz and write it with rkdeveloptool wl.
  restore    Write a backup directory back to the eMMC.

The Cube must already be in Loader or Maskrom mode. Loader mode is the U-Boot
on the Cube: hold the function button while connecting USB-C. Maskrom mode has
no U-Boot running; this script then downloads a usbplug loader.

flash options:
  -i, --image FILE   Disk image (.img.xz or .img). Default: newest output/*.img.xz
  --yes              Overwrite the eMMC without asking
  --no-reset         Leave the device in Loader mode after writing
  --dry-run          Resolve the image and print the write; do not touch the device
  --rebuild          Rebuild the maskrom usbplug loader
  --loader FILE      Usbplug binary to download in Maskrom mode
  --bsp DIR          Board-support directory for that loader

restore options:
  DIR                Backup directory (default: newest partition-table.json)
  --from DIR         Same as passing DIR
  --force            Restore a backup marked incomplete
  --yes, --no-reset, --dry-run, --rebuild, --loader, --bsp
                     Same as for flash
EOF
}

IMAGE=""
BACKUP_DIR=""
ASSUME_YES=0
NO_RESET=0
FORCE=0
DRY_RUN=0
POSITIONAL=""

parse_args() {
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --yes|-y)
        ASSUME_YES=1
        shift
        ;;
      --no-reset)
        NO_RESET=1
        shift
        ;;
      --dry-run)
        DRY_RUN=1
        shift
        ;;
      --force)
        FORCE=1
        shift
        ;;
      --rebuild)
        REBUILD=1
        shift
        ;;
      --loader)
        [[ $# -ge 2 && -n "${2:-}" ]] || die "--loader needs a file"
        LOADER=$2
        shift 2
        ;;
      --bsp)
        [[ $# -ge 2 && -n "${2:-}" ]] || die "--bsp needs a directory"
        BSP_DIR=$2
        shift 2
        ;;
      -i|--image)
        [[ $# -ge 2 && -n "${2:-}" ]] || die "--image needs a file"
        IMAGE=$2
        shift 2
        ;;
      --from)
        [[ $# -ge 2 && -n "${2:-}" ]] || die "--from needs a directory"
        BACKUP_DIR=$2
        shift 2
        ;;
      -h|--help)
        flash_usage
        exit 0
        ;;
      --)
        shift
        while [[ $# -gt 0 ]]; do
          if [[ -n "$POSITIONAL" ]]; then
            die "unexpected argument: $1"
          fi
          POSITIONAL=$1
          shift
        done
        break
        ;;
      -*)
        die "unknown option: $1 (try --help)"
        ;;
      *)
        if [[ -n "$POSITIONAL" ]]; then
          die "unexpected argument: $1"
        fi
        POSITIONAL=$1
        shift
        ;;
    esac
  done
}

abs_path() {
  local dir base
  dir=$(cd "$(dirname "$1")" && pwd) || die "cannot resolve $1"
  base=$(basename "$1")
  printf '%s/%s\n' "$dir" "$base"
}

# stat, not wc: macOS wc -c reads every byte, and the disk image is gigabytes.
file_bytes() {
  local size=""
  if size=$(stat -f %z "$1" 2>/dev/null) && [[ "$size" =~ ^[0-9]+$ ]]; then
    printf '%s\n' "$size"
    return 0
  fi
  if size=$(stat -c %s "$1" 2>/dev/null) && [[ "$size" =~ ^[0-9]+$ ]]; then
    printf '%s\n' "$size"
    return 0
  fi
  die "could not stat $1"
}

# Newest existing path among the arguments. Unmatched globs are ignored.
newest_file() {
  local newest="" f
  for f in "$@"; do
    [[ -e "$f" ]] || continue
    if [[ -z "$newest" || "$f" -nt "$newest" ]]; then
      newest=$f
    fi
  done
  printf '%s\n' "$newest"
}

confirm_overwrite() {
  local prompt=$1 reply
  if [[ "$ASSUME_YES" -eq 1 ]]; then
    return 0
  fi
  if [[ ! -t 0 ]]; then
    die "refusing to overwrite the eMMC without a terminal; pass --yes"
  fi
  printf '%s [y/N] ' "$prompt" >&2
  IFS= read -r reply || reply=""
  case "$reply" in
    y|Y|yes|YES) ;;
    *) die "aborted" ;;
  esac
}

# xz --robot --list "totals" columns after the name are streams, blocks,
# compressed size, uncompressed size.
xz_uncompressed_size() {
  local line
  line=$(xz --robot --list -- "$1" | awk -F '\t' '$1 == "totals" { print $5; exit }')
  [[ "$line" =~ ^[0-9]+$ ]] || die "could not read the uncompressed size of $1"
  printf '%s\n' "$line"
}

unpack_xz() {
  local src=$1 dest expect got
  command -v xz >/dev/null 2>&1 || die "xz is required to unpack $src"
  dest=${src%.xz}
  expect=$(xz_uncompressed_size "$src")
  if [[ -f "$dest" ]]; then
    got=$(file_bytes "$dest")
    if [[ "$got" -eq "$expect" && ! "$src" -nt "$dest" ]]; then
      printf 'Using unpacked image %s (%s)\n' "$dest" "$(human_bytes "$got")" >&2
      printf '%s\n' "$dest"
      return 0
    fi
    if [[ "$got" -ne "$expect" ]]; then
      printf 'Replacing %s (%s bytes, archive expands to %s)\n' "$dest" "$got" "$expect" >&2
    else
      printf 'Unpacking %s again; the archive is newer than %s\n' "$src" "$dest" >&2
    fi
  else
    printf 'Unpacking %s (%s)\n' "$src" "$(human_bytes "$expect")" >&2
  fi
  PARTIAL_IMAGE=$dest.partial
  rm -f "$PARTIAL_IMAGE"
  xz -dc -- "$src" > "$PARTIAL_IMAGE"
  got=$(file_bytes "$PARTIAL_IMAGE")
  [[ "$got" -eq "$expect" ]] || die "unpacked $src is $got bytes; the xz header says $expect"
  mv "$PARTIAL_IMAGE" "$dest"
  PARTIAL_IMAGE=""
  printf '%s\n' "$dest"
}

require_disk_image() {
  local image=$1 bytes
  bytes=$(file_bytes "$image")
  (( bytes > 0 )) || die "$image is empty"
  (( bytes % SECTOR_SIZE == 0 )) || die "$image is $bytes bytes, not a multiple of $SECTOR_SIZE"
  # HAOS disk images carry a GPT. LBA 0 is the protective MBR; the signature
  # lives at the start of LBA 1. Compare through a pipe so a missing signature
  # (NUL bytes) does not pass through a command substitution.
  if ! dd if="$image" bs=1 skip=512 count=8 status=none 2>/dev/null \
      | cmp -s - <(printf 'EFI PART'); then
    die "$image has no GPT at LBA 1"
  fi
}

prepare_flash_image() {
  local src=$1 unpacked
  [[ -n "$src" ]] || die "no image given"
  [[ -f "$src" ]] || die "image not found: $src"
  src=$(abs_path "$src")
  case "$src" in
    *.img.xz|*.xz)
      unpacked=$(unpack_xz "$src")
      ;;
    *.img)
      unpacked=$src
      printf 'Using disk image %s (%s)\n' "$unpacked" "$(human_bytes "$(file_bytes "$unpacked")")" >&2
      ;;
    *)
      die "image must be a .img or .img.xz file: $src"
      ;;
  esac
  require_disk_image "$unpacked"
  printf '%s\n' "$unpacked"
}

default_image() {
  local root found
  root=$(repo_root) || die "could not find the repository root"
  found=$(newest_file "$root"/output/*.img.xz)
  [[ -n "$found" ]] || die "no .img.xz in $root/output; pass --image"
  printf '%s\n' "$found"
}

default_backup_dir() {
  local root found
  root=$(repo_root) || die "could not find the repository root"
  found=$(newest_file \
    "$root"/backup/partition-table.json \
    "$root"/emmc-backup-*/partition-table.json \
    "$PWD"/emmc-backup-*/partition-table.json)
  [[ -n "$found" ]] || die "no backup with partition-table.json; pass the backup directory"
  dirname "$found"
}

connect_device() {
  command -v rkdeveloptool >/dev/null 2>&1 || die "rkdeveloptool is not on PATH"
  [[ -n "$OUT_DIR" ]] || die "internal error: working directory is not set"
  mkdir -p "$OUT_DIR"
  OUT_DIR=$(cd "$OUT_DIR" && pwd)
  load_usbplug
}

reset_device() {
  if [[ "$NO_RESET" -eq 1 ]]; then
    printf 'The device is still in Loader mode\n'
    return 0
  fi
  printf 'Resetting the device\n'
  if ! rk rd; then
    printf 'Reset command returned an error; the device may already be rebooting\n' >&2
  fi
}

# Emit the restore steps as TSV: cs/wl/rd. db is omitted; connect_device uses
# the U-Boot already in Loader mode, or downloads a usbplug loader in Maskrom.
restore_plan() {
  local force=$1
  python3 - "$BACKUP_DIR/partition-table.json" "$BACKUP_DIR" "$force" <<'PY'
import json
import os
import sys

def die(message):
    print("Error: " + message, file=sys.stderr)
    sys.exit(1)

json_path, directory, force = sys.argv[1:]
try:
    with open(json_path, encoding="utf-8") as handle:
        doc = json.load(handle)
except (OSError, json.JSONDecodeError) as exc:
    die("cannot read %s (%s)" % (json_path, exc))

try:
    sector_size = int(doc["sector_size"])
except (KeyError, TypeError, ValueError):
    die("partition-table.json has no sector_size")
if sector_size != 512:
    die("partition-table.json sector_size is %s; expected 512" % sector_size)

reasons = doc.get("incomplete_reasons") or []
if not doc.get("complete", False):
    text = "; ".join(reasons) if reasons else "backup is incomplete"
    if force != "1":
        die("backup is incomplete: %s. Pass --force to write the saved regions anyway." % text)
    print("Warning: restoring an incomplete backup: %s" % text, file=sys.stderr)

steps = doc.get("restore") or []
wrote = False
for step in steps:
    op = step.get("op")
    if op == "db":
        continue
    if op == "cs":
        print("cs\t%s" % step["storage"])
        continue
    if op == "rd":
        print("rd")
        continue
    if op != "wl":
        die("unknown restore op %s" % op)
    name = step.get("file") or ""
    try:
        start = int(step["start_lba"])
        sectors = int(step["sectors"])
    except (KeyError, TypeError, ValueError):
        die("restore step for %s is missing start_lba or sectors" % (name or "(unnamed)"))
    if not name or start < 0 or sectors < 1:
        die("restore step %s has an empty file or range" % name)
    path = name if os.path.isabs(name) else os.path.join(directory, name)
    expect = sectors * sector_size
    try:
        got = os.path.getsize(path)
    except OSError as exc:
        die("cannot read %s (%s)" % (path, exc.strerror))
    if got != expect:
        die("%s is %d bytes; expected %d (%d sectors)" % (path, got, expect, sectors))
    print("wl\t%d\t%d\t%s" % (start, sectors, path))
    wrote = True

if not wrote:
    die("partition-table.json has no wl restore steps")
PY
}

plan_bytes() {
  local op start sectors file total=0
  while IFS=$'\t' read -r op start sectors file; do
    [[ "$op" == "wl" ]] || continue
    total=$((total + sectors * SECTOR_SIZE))
  done < "$PLAN_FILE"
  printf '%s\n' "$total"
}

plan_writes() {
  local op start sectors file count=0
  while IFS=$'\t' read -r op start sectors file; do
    [[ "$op" == "wl" ]] || continue
    count=$((count + 1))
  done < "$PLAN_FILE"
  printf '%s\n' "$count"
}

check_plan_fits() {
  local op start sectors file end
  while IFS=$'\t' read -r op start sectors file; do
    [[ "$op" == "wl" ]] || continue
    end=$((start + sectors))
    if (( end > FLASH_SECTORS )); then
      die "$(basename "$file") ends at LBA $((end - 1)), past the ${FLASH_SECTORS}-sector eMMC"
    fi
  done < "$PLAN_FILE"
}

apply_plan() {
  local op start sectors file
  while IFS=$'\t' read -r op start sectors file; do
    case "$op" in
      cs)
        printf 'Selecting storage %s\n' "$start"
        if ! rk cs "$start"; then
          die "could not select storage $start"
        fi
        ;;
      wl)
        printf 'Writing %s at LBA %s (%s sectors, %s)\n' \
          "$(basename "$file")" "$start" "$sectors" \
          "$(human_bytes $((sectors * SECTOR_SIZE)))"
        if ! rk wl "$start" "$file"; then
          die "write failed at LBA $start ($(basename "$file")). The eMMC is only partly written."
        fi
        ;;
      rd)
        reset_device
        ;;
      "")
        ;;
      *)
        die "bad restore step: $op"
        ;;
    esac
  done < "$PLAN_FILE"
}

print_plan() {
  local op start sectors file
  if [[ -n "${LOADER:-}" ]]; then
    printf 'usbplug loader (Maskrom only): %s\n' "$LOADER"
  else
    printf 'Loader mode: U-Boot already on the Cube\n'
  fi
  while IFS=$'\t' read -r op start sectors file; do
    case "$op" in
      cs) printf 'rkdeveloptool cs %s\n' "$start" ;;
      wl) printf 'rkdeveloptool wl %s %s\n' "$start" "$file" ;;
      rd)
        if [[ "$NO_RESET" -eq 1 ]]; then
          printf 'skip reset (--no-reset)\n'
        else
          printf 'rkdeveloptool rd\n'
        fi
        ;;
    esac
  done < "$PLAN_FILE"
}

resolve_loader_path() {
  if [[ -z "$LOADER" ]]; then
    return 0
  fi
  LOADER=$(abs_path "$LOADER")
  if [[ ! -f "$LOADER" ]]; then
    printf 'usbplug loader %s is missing; a Maskrom run needs that file\n' "$LOADER" >&2
  fi
}

cmd_flash() {
  local image bytes image_sectors
  parse_args "$@"
  if [[ "$FORCE" -eq 1 ]]; then
    die "--force applies to restore, not flash"
  fi
  if [[ -z "$IMAGE" ]]; then
    IMAGE=$POSITIONAL
  elif [[ -n "$POSITIONAL" ]]; then
    die "unexpected argument: $POSITIONAL"
  fi
  if [[ -z "$IMAGE" ]]; then
    IMAGE=$(default_image)
  fi
  image=$(prepare_flash_image "$IMAGE")
  bytes=$(file_bytes "$image")
  image_sectors=$((bytes / SECTOR_SIZE))

  if [[ "$DRY_RUN" -eq 1 ]]; then
    resolve_loader_path
    if [[ -n "$LOADER" ]]; then
      printf 'Would download usbplug loader %s if the Cube is in Maskrom mode\n' "$LOADER"
    else
      printf 'Would use the U-Boot loader on the Cube\n'
    fi
    printf 'Would select eMMC (rkdeveloptool cs 1)\n'
    printf 'Would write %s at LBA 0 (%s sectors, %s)\n' \
      "$image" "$image_sectors" "$(human_bytes "$bytes")"
    if [[ "$NO_RESET" -eq 1 ]]; then
      printf 'Would leave the device in Loader mode\n'
    else
      printf 'Would reset the device (rkdeveloptool rd)\n'
    fi
    return 0
  fi

  OUT_DIR=$(dirname "$image")
  connect_device
  FLASH_SECTORS=$(flash_sectors)
  printf 'eMMC is %s sectors (%s)\n' "$FLASH_SECTORS" \
    "$(human_bytes $((FLASH_SECTORS * SECTOR_SIZE)))"
  if (( image_sectors > FLASH_SECTORS )); then
    die "image is $image_sectors sectors, larger than the $FLASH_SECTORS-sector eMMC"
  fi
  if (( image_sectors < FLASH_SECTORS )); then
    printf 'The image covers %s of the %s eMMC. Sectors after the image are left unchanged.\n' \
      "$(human_bytes "$bytes")" "$(human_bytes $((FLASH_SECTORS * SECTOR_SIZE)))"
  fi
  confirm_overwrite "Overwrite the eMMC with $(basename "$image") ($(human_bytes "$bytes"))?"
  printf 'Writing %s at LBA 0 (%s sectors, %s)\n' \
    "$image" "$image_sectors" "$(human_bytes "$bytes")"
  if ! rk wl 0 "$image"; then
    die "write failed. The eMMC is only partly written."
  fi
  printf 'Wrote %s to the eMMC\n' "$image"
  reset_device
}

cmd_restore() {
  local total writes
  parse_args "$@"
  if [[ -n "$IMAGE" ]]; then
    die "--image applies to flash, not restore"
  fi
  if [[ -z "$BACKUP_DIR" ]]; then
    BACKUP_DIR=$POSITIONAL
  elif [[ -n "$POSITIONAL" ]]; then
    die "unexpected argument: $POSITIONAL"
  fi
  if [[ -z "$BACKUP_DIR" ]]; then
    BACKUP_DIR=$(default_backup_dir)
    printf 'Using backup %s\n' "$BACKUP_DIR"
  fi
  [[ -d "$BACKUP_DIR" ]] || die "backup directory not found: $BACKUP_DIR"
  BACKUP_DIR=$(cd "$BACKUP_DIR" && pwd)
  [[ -f "$BACKUP_DIR/partition-table.json" ]] || die "no partition-table.json in $BACKUP_DIR"
  command -v python3 >/dev/null 2>&1 || die "python3 is required to read partition-table.json"

  PLAN_FILE=$(mktemp "${TMPDIR:-/tmp}/cube-flash-plan.XXXXXX")
  restore_plan "$FORCE" > "$PLAN_FILE"
  total=$(plan_bytes)
  writes=$(plan_writes)

  if [[ "$DRY_RUN" -eq 1 ]]; then
    resolve_loader_path
    printf 'Would restore %s regions (%s) from %s\n' \
      "$writes" "$(human_bytes "$total")" "$BACKUP_DIR"
    print_plan
    return 0
  fi

  OUT_DIR=$BACKUP_DIR
  connect_device
  FLASH_SECTORS=$(flash_sectors)
  printf 'eMMC is %s sectors (%s)\n' "$FLASH_SECTORS" \
    "$(human_bytes $((FLASH_SECTORS * SECTOR_SIZE)))"
  check_plan_fits
  confirm_overwrite "Overwrite the eMMC with $writes regions from $(basename "$BACKUP_DIR") ($(human_bytes "$total"))?"
  apply_plan
  printf 'Restored %s\n' "$BACKUP_DIR"
}

flash_main() {
  trap cleanup EXIT
  if [[ ! -f "$BACKUP_SCRIPT" ]]; then
    printf 'Error: backup script not found: %s\n' "$BACKUP_SCRIPT" >&2
    exit 1
  fi
  if [[ $# -eq 0 || "$1" == "-h" || "$1" == "--help" ]]; then
    flash_usage
    exit 0
  fi
  if [[ "$1" == "backup" ]]; then
    shift
    exec bash "$BACKUP_SCRIPT" "$@"
  fi

  # shellcheck source=scripts/backup-emmc-partitions.sh
  source "$BACKUP_SCRIPT"
  case "$1" in
    flash)
      shift
      cmd_flash "$@"
      ;;
    restore)
      shift
      cmd_restore "$@"
      ;;
    *)
      die "unknown command: $1 (try --help)"
      ;;
  esac
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
  flash_main "$@"
fi
