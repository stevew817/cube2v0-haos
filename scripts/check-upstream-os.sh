#!/usr/bin/env bash
# Warn when upstream ships an OS minor or major newer than our latest release.
#
# A new upstream HAOS minor (18.6) or major (19.0) means a port: bump the
# operating-system submodule, fix the overlay, build, and release. Patch
# releases of the same minor are not reported.
#
# Only stable and beta are checked. Dev carries nightly builds of the next
# major (19.0.devYYYYMMDD) all the time and would always warn.
#
# Usage: scripts/check-upstream-os.sh CHANNEL_DIR OUR_VERSION
#   CHANNEL_DIR  directory holding stable.json and beta.json
#   OUR_VERSION  version of our latest release, e.g. 18.5.0-alpha.8
#
# Prints a GitHub Actions warning per channel and always exits 0, unless the
# input cannot be read.
set -euo pipefail

DIR="${1:-}"
OURS="${2:-}"
if [[ -z "${DIR}" || -z "${OURS}" ]]; then
  echo "Usage: $0 CHANNEL_DIR OUR_VERSION" >&2
  exit 1
fi

command -v jq >/dev/null 2>&1 || { echo "ERROR: jq is required" >&2; exit 1; }

# Print "MAJOR MINOR" of a version, or fail if it does not start with them.
major_minor() {
  [[ "$1" =~ ^([0-9]+)\.([0-9]+) ]] || return 1
  echo "$((10#${BASH_REMATCH[1]})) $((10#${BASH_REMATCH[2]}))"
}

read -r our_major our_minor < <(major_minor "${OURS}") \
  || { echo "ERROR: cannot read MAJOR.MINOR from ${OURS}" >&2; exit 1; }

found=0
for channel in stable beta; do
  file="${DIR}/${channel}.json"
  # Every other board's OS version in this channel.
  versions="$(jq -r '.hassos | to_entries[] | select(.key != "cube2v0-eu") | .value' "${file}")" \
    || { echo "ERROR: cannot read hassos from ${file}" >&2; exit 1; }
  newest=""
  newest_major=-1
  newest_minor=-1
  while read -r version; do
    [[ -n "${version}" ]] || continue
    read -r major minor < <(major_minor "${version}") || continue
    if (( major > newest_major || (major == newest_major && minor > newest_minor) )); then
      newest="${version}"; newest_major="${major}"; newest_minor="${minor}"
    fi
  done <<< "${versions}"
  if [[ -z "${newest}" ]]; then
    echo "${channel}.json: no upstream OS versions found"
    continue
  fi
  if (( newest_major > our_major || (newest_major == our_major && newest_minor > our_minor) )); then
    msg="Upstream ${channel} has HAOS ${newest}, newer than our latest release ${OURS} (${our_major}.${our_minor}). Port the new version: bump the operating-system submodule, then build and release."
    echo "::warning title=New upstream HAOS version::${msg}"
    if [[ -n "${GITHUB_STEP_SUMMARY:-}" ]]; then
      echo "- :warning: ${msg}" >> "${GITHUB_STEP_SUMMARY}"
    fi
    found=$((found + 1))
  else
    echo "${channel}.json: upstream newest is ${newest}, no newer minor than ${our_major}.${our_minor}"
  fi
done

if (( found == 0 )); then
  echo "No upstream HAOS minor or major newer than ${OURS}"
fi
