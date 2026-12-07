#!/usr/bin/env bash
# Check that the radio app's container, in the version radio-app/config.yaml
# names, can be pulled from GHCR without logging in. Hubs pull it that way.
set -euo pipefail

config="$(dirname "${BASH_SOURCE[0]}")/../radio-app/config.yaml"
version="$(sed -n 's/^version: *"\(.*\)"$/\1/p' "${config}")"
image="$(sed -n 's/^image: *ghcr\.io\///p' "${config}")"
[[ -n "${version}" && -n "${image}" ]] || { echo "No version or image in ${config}" >&2; exit 1; }

token="$(curl -sS "https://ghcr.io/token?scope=repository:${image}:pull" | jq -r '.token // empty')"
code="$(curl -sS -o /dev/null -w '%{http_code}' \
  -H "Authorization: Bearer ${token}" \
  -H 'Accept: application/vnd.oci.image.index.v1+json, application/vnd.oci.image.manifest.v1+json, application/vnd.docker.distribution.manifest.v2+json' \
  "https://ghcr.io/v2/${image}/manifests/${version}")"
if [[ "${code}" != 200 ]]; then
  echo "ghcr.io/${image}:${version} is not publicly available (HTTP ${code}). See radio-app/README.md." >&2
  exit 1
fi
echo "ghcr.io/${image}:${version} is available"
