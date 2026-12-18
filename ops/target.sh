#!/bin/bash
# Source from the project root. Never source the runtime data file as code.
set -euo pipefail

valid_volume() {
    [[ "$1" = skillhub-local_state || "$1" =~ ^skillhub-local_(v18|recovered)_[0-9]{8}T[0-9]{6}$ ]]
}

target_file=ops/runtime/target
test ! -L ops/runtime && test ! -L "$target_file" || exit 2
if [[ -f "$target_file" ]]; then
    read -r selected_volume selected_image extra < "$target_file"
    valid_volume "$selected_volume" || exit 2
    [[ -z "$extra" && "$selected_image" =~ ^sha256:[0-9a-f]{64}$ ]] || exit 2
    docker --context orbstack volume inspect "$selected_volume" >/dev/null
    [[ -z "${SKILLHUB_VOLUME:-}" || "$SKILLHUB_VOLUME" = "$selected_volume" ]] || exit 2
    [[ -z "${HUB_BUILD:-}" || "$HUB_BUILD" = "$selected_image" ]] || exit 2
    [[ -z "${SKILLHUB_INITIALIZE:-}" ]] || exit 2
    export SKILLHUB_EXTERNAL=true
else
    # A fresh install can use the initial volume. After a migration, missing
    # selection must not silently resurrect the old database.
    existing="$(docker --context orbstack volume ls -q --filter name='^skillhub-local_(state|v18_|recovered_)')"
    if [[ -n "$existing" || "${SKILLHUB_INITIALIZE:-}" != 1 || "${1:-}" != up ]]; then
        echo '缺少本機部署紀錄。既有安裝先核實權威卷與映像，再用 ops/select-target.sh。首次空白部署請參閱專案根目錄 README.md。' >&2
        exit 2
    fi
    selected_volume=skillhub-local_state
    [[ "${SKILLHUB_VOLUME:-$selected_volume}" = "$selected_volume" ]] || exit 2
    selected_image="${HUB_BUILD:-skillhub-local:build}"
    export SKILLHUB_EXTERNAL=false
fi
export SKILLHUB_VOLUME="$selected_volume"
resolved_image="$(docker --context orbstack image inspect "$selected_image" --format '{{.Id}}')"
export SKILLHUB_IMAGE="$resolved_image"

verify_mounted_target() {
    local mount
    mount="$(docker --context orbstack inspect skillhub-local-hub-1 --format '{{.Image}} {{range .Mounts}}{{if eq .Destination "/var/lib/skillhub"}}{{.Name}}{{end}}{{end}}')"
    test "$mount" = "$SKILLHUB_IMAGE $SKILLHUB_VOLUME" || {
        echo '執行中容器的映像或資料卷與本機部署紀錄不符。' >&2
        return 2
    }
}
