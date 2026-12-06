#!/bin/sh
# Build time: put the radio first-boot marker into the overlay partition image.
#
# The overlay partition is part of the full disk image and not of the RAUC
# bundle, so the marker exists only after a full flash. An OS update never
# brings it back, and neither does a device wipe, which formats the partition.
# /usr/libexec/cube2v0-eu-radio-firstboot consumes it.
set -eu

img=${1:?usage: seed-overlay.sh overlay.ext4}
marker=/cube2v0-eu/radio-firstboot-pending

# debugfs creates root-owned directories without mounting the image. It exits
# 0 even when a command fails, so check the result.
debugfs -w -R "mkdir /cube2v0-eu" "$img"
debugfs -w -R "mkdir $marker" "$img"
if ! debugfs -R "stat $marker" "$img" 2>/dev/null | grep -q 'Type: directory'; then
    echo "ERROR: could not create $marker in $img" >&2
    exit 1
fi
