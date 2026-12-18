#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
export SKILLHUB_AUTH_FILE="$HOME/.config/skillhub-local/auth.json"
source ops/target.sh
if [[ "${1:-}" = exec || "${1:-}" = start || "${1:-}" = restart ]]; then
    verify_mounted_target
fi
docker --context orbstack compose -f ops/compose.yaml config --quiet
docker --context orbstack compose -f ops/compose.yaml "$@"
if [[ "${SKILLHUB_INITIALIZE:-}" = 1 ]]; then
    verify_mounted_target
    umask 077
    mkdir -p ops/runtime
    (set -C; printf '%s %s\n' "$SKILLHUB_VOLUME" "$SKILLHUB_IMAGE" >"$target_file")
fi
