#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
[[ "$1" =~ ^skillhub-local_recovered_[0-9]{8}T[0-9]{6}$ ]]
docker --context orbstack volume inspect "$1" >/dev/null
test -z "$(docker --context orbstack ps -q --filter volume="$1")"
source ops/target.sh
test "$1" != "$SKILLHUB_VOLUME"
docker --context orbstack run --rm --network none --read-only --cap-drop ALL --security-opt no-new-privileges --tmpfs /tmp:noexec,nosuid,nodev --user 10001:10001 -i -v "$1":/isolated -e HUB_DATA_DIR=/isolated -e REHEARSAL=1 "$SKILLHUB_IMAGE" python - <ops/replay.py
