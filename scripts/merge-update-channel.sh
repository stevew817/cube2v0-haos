#!/usr/bin/env bash
# Build stable.json, beta.json, and dev.json for the Cube update channel.
#
# Each file is the matching upstream Home Assistant version manifest with two
# fields replaced:
#   hassos["cube2v0-eu"]  version baked into the RAUC bundle
#   ota                   GitHub release URL template Supervisor fills in
#
# Usage: scripts/merge-update-channel.sh VERSION OUT_DIR
set -euo pipefail

VERSION="${1:-}"
OUT_DIR="${2:-}"

if [[ -z "${VERSION}" || -z "${OUT_DIR}" ]]; then
  echo "Usage: $0 VERSION OUT_DIR" >&2
  exit 1
fi
# Supervisor must be able to order this version, or the OTA crashes.
# Keep in step with validate_version_suffix in build.sh.
num='(0|[1-9][0-9]*)'
if [[ ! "${VERSION}" =~ ^${num}\.${num}(\.${num}(-(alpha|beta|rc)\.${num})?)?$ ]]; then
  echo "ERROR: version must look like 18.5, 18.5.1, or 18.5.0-alpha.4 (got ${VERSION})" >&2
  exit 1
fi

command -v curl >/dev/null 2>&1 || { echo "ERROR: curl is required" >&2; exit 1; }
command -v jq >/dev/null 2>&1 || { echo "ERROR: jq is required" >&2; exit 1; }

OTA_URL="https://github.com/stevew817/cube2v0-haos/releases/download/{version}/{os_name}_{board}-{version}.raucb"
UPSTREAM="https://version.home-assistant.io"

mkdir -p "${OUT_DIR}"

tmp=""
cleanup() { rm -f "${tmp}"; }
trap cleanup EXIT

for channel in stable beta dev; do
  tmp="$(mktemp)"
  curl -fsSL --retry 5 --retry-delay 2 --max-time 60 \
    -o "${tmp}" "${UPSTREAM}/${channel}.json"
  jq --arg version "${VERSION}" --arg ota "${OTA_URL}" --arg channel "${channel}" '
    if .channel != $channel then
      error("upstream \($channel).json has channel \(.channel)")
    else
      .hassos = (.hassos // {})
      | .hassos["cube2v0-eu"] = $version
      | .ota = $ota
    end
  ' "${tmp}" > "${OUT_DIR}/${channel}.json"
  rm -f "${tmp}"
  tmp=""

  got_version="$(jq -er '.hassos["cube2v0-eu"]' "${OUT_DIR}/${channel}.json")"
  got_ota="$(jq -er '.ota' "${OUT_DIR}/${channel}.json")"
  got_channel="$(jq -er '.channel' "${OUT_DIR}/${channel}.json")"
  [[ "${got_version}" == "${VERSION}" && "${got_ota}" == "${OTA_URL}" && "${got_channel}" == "${channel}" ]] \
    || { echo "ERROR: ${channel}.json did not keep the Cube update fields" >&2; exit 1; }
  echo "Wrote ${OUT_DIR}/${channel}.json (cube2v0-eu ${VERSION})"
done
