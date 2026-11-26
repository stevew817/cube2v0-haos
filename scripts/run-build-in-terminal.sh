#!/bin/bash
# Helper to start ./build.sh in a full user session (outside Cursor sandbox).
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
LOG="${CUBE2V0_BUILD_LOG:-/tmp/cube2v0-haos-build.log}"
export PATH="${HOME}/.rd/bin:/opt/homebrew/bin:/usr/local/bin:${PATH}"

cd "${ROOT}"
{
  echo "==== build start $(date) ===="
  docker info | head -30
  echo "==== running ./build.sh ===="
  ./build.sh "$@"
  echo "==== build exit $? at $(date) ===="
} 2>&1 | tee "${LOG}"
