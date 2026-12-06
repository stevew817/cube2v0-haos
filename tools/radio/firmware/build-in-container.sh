#!/bin/sh
# Runs inside the image from ./Dockerfile; see build.sh.
#   /src = tools/radio/firmware (read-only), /out = output directory
#   $1   = project directory relative to /src, e.g. efr32mg12/ezsp-ncp
#
# The project directory holds one .slcp, its sources, and build.conf, which
# sets NAME, PART and GBL_ARGS and defines configure(). configure() runs in
# the generated project and can call set_pins. Files in the chip's common/
# directory (e.g. efr32mg12/common) are copied next to the project's own
# sources, so every project of a chip can list them in its .slcp.
#
# With BUILD_SYSTEM=make in build.conf, the project is bare metal and brings
# its own Makefile instead of a .slcp.
set -eu

PROJECT=${1:?usage: build-in-container.sh CHIP/PROJECT}
SRC=/src/$PROJECT
WORK=/tmp/work
GEN=$WORK/gen
OUT=/out/$PROJECT

[ -f "$SRC/build.conf" ] || { echo "$SRC/build.conf not found" >&2; exit 1; }
. "$SRC/build.conf"

set_pins() {
    python3 /src/set_pins.py "$@"
}

rm -rf "$WORK"
mkdir -p "$WORK" "$OUT"
cp -r "$SRC" "$WORK/proj"
if [ -d "$SRC/../common" ]; then
    cp -r "$SRC/../common/." "$WORK/proj/"
fi

if [ "${BUILD_SYSTEM:-slc}" = make ]; then
    mkdir -p "$WORK/build"
    make -C "$WORK/proj" GSDK="$GSDK" BUILD="$WORK/build" NAME="$NAME" PART="$PART"
    ELF=$WORK/build/$NAME.out
    arm-none-eabi-objcopy -O binary "$ELF" "$WORK/$NAME.bin"
    # shellcheck disable=SC2086 # GBL_ARGS is a list of options
    python3 /src/gbl.py create $GBL_ARGS "$WORK/$NAME.bin" "$WORK/$NAME.gbl"
    cp "$WORK/$NAME.gbl" "$ELF" "$WORK/$NAME.bin" "$WORK/build/$NAME.map" "$OUT/"
    arm-none-eabi-size "$ELF"
    exit 0
fi

slc generate \
    --trust-totality \
    --sdk "$GSDK" \
    --project-file "$WORK/proj/$NAME.slcp" \
    --export-destination "$GEN" \
    --with "$PART" \
    --new-project --copy-proj-sources \
    --toolchain toolchain_gcc \
    --toolchain-locations "gcc:$GCC_DIR" \
    --tool-path "$SLC_PYTHON_PACK" \
    --output-type makefile

(cd "$GEN" && configure)

# build_id.h, next to the project's sources: BUILD_ID from build.sh, and the
# part the project was generated for.
printf '#define BUILD_ID "%s"\n#define BUILD_PART "%s"\n' "${BUILD_ID:-unknown}" "$PART" > "$GEN/build_id.h"

# slc leaves pin blocks of a board-less project behind a #warning; every one
# must have been filled in by configure().
if grep -rl '#warning .*not configured' "$GEN/config"; then
    echo "unconfigured pins left in the files above" >&2
    exit 1
fi

make -C "$GEN" -f "$NAME.Makefile" -j"$(nproc)" release

ELF=$(find "$GEN/build" -name "$NAME.out" | head -1)
arm-none-eabi-objcopy -O binary "$ELF" "$WORK/$NAME.bin"

# With NVM3 linked in, NAME.gbl also erases the NVM3 area, so the firmware
# starts clean whatever ran before it; another firmware's NVM3 data can stop
# it at boot. NAME-keep-nvm3.gbl leaves NVM3 alone, for upgrading the same
# firmware without losing its network.
sym() { arm-none-eabi-nm "$ELF" | awk -v s="$1" '$3 == s { print "0x" $1 }'; }
NVM_BEGIN=$(sym linker_nvm_begin)
NVM_END=$(sym linker_nvm_end)
GBLS=$NAME.gbl
# shellcheck disable=SC2086 # GBL_ARGS is a list of options
# An empty NVM region (begin == end) means the project has no NVM3.
if [ -n "$NVM_BEGIN" ] && [ -n "$NVM_END" ] && [ "$NVM_BEGIN" != "$NVM_END" ]; then
    python3 /src/gbl.py create $GBL_ARGS --erase "$NVM_BEGIN:$NVM_END" "$WORK/$NAME.bin" "$WORK/$NAME.gbl"
    python3 /src/gbl.py create $GBL_ARGS "$WORK/$NAME.bin" "$WORK/$NAME-keep-nvm3.gbl"
    GBLS="$GBLS $NAME-keep-nvm3.gbl"
else
    python3 /src/gbl.py create $GBL_ARGS "$WORK/$NAME.bin" "$WORK/$NAME.gbl"
fi

for f in $GBLS; do cp "$WORK/$f" "$OUT/"; done
cp "$ELF" "$WORK/$NAME.bin" "$OUT/"
cp "$(dirname "$ELF")/$NAME.map" "$OUT/" 2>/dev/null || true
arm-none-eabi-size "$ELF"
