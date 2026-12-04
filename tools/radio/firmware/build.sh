#!/bin/sh
# Build one radio firmware project in Docker.
#
#   tools/radio/firmware/build.sh efr32mg12/ezsp-ncp
#
# Output: tools/radio/firmware/out/<chip>/<project>/<name>.{gbl,out,bin,map}
set -eu

PROJECT=${1:?usage: build.sh CHIP/PROJECT (e.g. efr32mg12/ezsp-ncp)}
PROJECT=${PROJECT%/}
HERE=$(cd "$(dirname "$0")" && pwd)
IMAGE=cube-radio-firmware:gsdk-4.4.6
OUT="$HERE/out"

[ -f "$HERE/$PROJECT/build.conf" ] || { echo "no $PROJECT/build.conf under $HERE" >&2; exit 1; }

# Identifies the build in the firmware (XNCP build string): the repo's commit,
# marked dirty if tools/radio/firmware has uncommitted changes.
BUILD_ID=$(git -C "$HERE" describe --always --dirty --abbrev=10 2>/dev/null || echo unknown)

docker build -t "$IMAGE" "$HERE"
mkdir -p "$OUT"
docker run --rm \
    -u "$(id -u):$(id -g)" \
    -v "$HERE:/src:ro" \
    -v "$OUT:/out" \
    -e BUILD_ID="$BUILD_ID" \
    "$IMAGE" sh /src/build-in-container.sh "$PROJECT"
