#!/bin/bash
cd "$(dirname "$0")/.." || exit 1
export PATH="${HOME}/.rd/bin:/opt/homebrew/bin:/usr/local/bin:${PATH}"
chmod +x ./build.sh scripts/run-build-in-terminal.sh 2>/dev/null || true
exec ./scripts/run-build-in-terminal.sh
