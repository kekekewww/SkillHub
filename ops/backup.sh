#!/bin/bash
set -euo pipefail
umask 077
cd "$(dirname "$0")/.."
source ops/target.sh
verify_mounted_target
root="$HOME/.local/share/skillhub-local/backups"
mkdir -p "$root"
test ! -L "$root"
file="$root/$(date +%Y%m%dT%H%M%S).db"
set -C
ops/run.sh exec -T hub python -m server.maintenance backup >"$file"
test -s "$file"
shasum -a 256 "$file" >"$file.sha256"
printf '%s\n' "$file"
