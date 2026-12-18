#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
test "$#" = 1 && test -f "$1" || exit 2
test "$(shasum -a 256 "$1")" = "$(cat "$1.sha256")"
source ops/target.sh
running="$(docker --context orbstack ps -q --filter volume="$SKILLHUB_VOLUME")"
test -z "$running"
docker --context orbstack volume inspect "$SKILLHUB_VOLUME" >/dev/null
target="skillhub-local_recovered_$(date +%Y%m%dT%H%M%S)"
existing="$(docker --context orbstack volume ls -q --filter "name=^$target$")"
test -z "$existing"
docker --context orbstack run --rm --network none --read-only --cap-drop ALL --security-opt no-new-privileges --tmpfs /tmp:noexec,nosuid,nodev --user 10001:10001 -i -v "$SKILLHUB_VOLUME":/latest:ro -v "$target":/var/lib/skillhub -e HUB_DATA_DIR=/var/lib/skillhub "$SKILLHUB_IMAGE" python -m server.maintenance restore <"$1"
echo "Recovered in isolated volume $target. No automatic cutover."
