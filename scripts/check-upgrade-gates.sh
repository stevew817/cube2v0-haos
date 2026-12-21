#!/usr/bin/env bash
# Warn about upstream OS upgrade gates that have no Cube release.
#
# The channel files keep upstream's hassos-upgrade map. Supervisor sends a
# device to a gate's version before letting it move past that major, and
# builds the bundle URL from that version. A gate above GATE_FLOOR with no
# matching release here would point devices at a bundle that does not exist.
#
# Gates at or below GATE_FLOOR are ignored: no Cube device runs an OS older
# than that.
#
# Usage: scripts/check-upgrade-gates.sh CHANNEL_DIR [EXTRA_TAG...]
#   CHANNEL_DIR  directory holding stable.json, beta.json, and dev.json
#   EXTRA_TAG    tags to count as released (e.g. the release being created)
#
# Reads published releases with gh (GH_TOKEN and GH_REPO must be set).
# Prints a GitHub Actions warning per missing gate and always exits 0, unless
# the input cannot be read.
set -euo pipefail

GATE_FLOOR="18.5"

DIR="${1:-}"
if [[ -z "${DIR}" ]]; then
  echo "Usage: $0 CHANNEL_DIR [EXTRA_TAG...]" >&2
  exit 1
fi
shift

command -v jq >/dev/null 2>&1 || { echo "ERROR: jq is required" >&2; exit 1; }

# Releases devices can download from. Drafts have no public assets.
if [[ -n "${CUBE_RELEASE_TAGS+x}" ]]; then
  # Test hook: space-separated tags instead of asking GitHub.
  released="$(tr ' ' '\n' <<< "${CUBE_RELEASE_TAGS}")"
else
  command -v gh >/dev/null 2>&1 || { echo "ERROR: gh is required" >&2; exit 1; }
  released="$(gh release list --limit 1000 --exclude-drafts \
    --json tagName --jq '.[].tagName')"
fi
for tag in "$@"; do
  released+=$'\n'"${tag}"
done

# True when $1 sorts strictly above $2 as a version.
version_gt() {
  [[ "$1" != "$2" && "$(printf '%s\n%s\n' "$1" "$2" | sort -V | tail -n 1)" == "$1" ]]
}

missing=0
for channel in stable beta dev; do
  file="${DIR}/${channel}.json"
  # One "major version" line per gate.
  gates="$(jq -r '(."hassos-upgrade" // {}) | to_entries[] | "\(.key) \(.value)"' "${file}")" \
    || { echo "ERROR: cannot read hassos-upgrade from ${file}" >&2; exit 1; }
  while read -r major version; do
    [[ -n "${version}" ]] || continue
    version_gt "${version}" "${GATE_FLOOR}" || continue
    if grep -F -x -q -- "${version}" <<< "${released}"; then
      echo "${channel}.json: gate ${major} -> ${version} has a release"
      continue
    fi
    msg="${channel}.json: upstream gates major ${major} at OS ${version}, but there is no ${version} release here. Devices sent through this gate will fail to download the OS update. Publish a ${version} release."
    echo "::warning title=Missing upgrade-gate release::${msg}"
    if [[ -n "${GITHUB_STEP_SUMMARY:-}" ]]; then
      echo "- :warning: ${msg}" >> "${GITHUB_STEP_SUMMARY}"
    fi
    missing=$((missing + 1))
  done <<< "${gates}"
done

if (( missing == 0 )); then
  echo "No upgrade gates above ${GATE_FLOOR} without a release"
fi
