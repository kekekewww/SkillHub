#!/bin/bash
# Explicitly pin a pre-verified volume and image after stopping the Hub.
set -euo pipefail
umask 077
cd "$(dirname "$0")/.."
test "$#" = 2 || { echo 'Usage: bash ops/select-target.sh VOLUME IMAGE' >&2; exit 2; }
volume="$1"
[[ "$volume" = skillhub-local_state || "$volume" =~ ^skillhub-local_(v18|recovered)_[0-9]{8}T[0-9]{6}$ ]] || exit 2
image="$(docker --context orbstack image inspect "$2" --format '{{.Id}}')"
[[ "$image" =~ ^sha256:[0-9a-f]{64}$ ]]
running="$(docker --context orbstack ps -q --filter label=com.docker.compose.project=skillhub-local)"
test -z "$running"
docker --context orbstack volume inspect "$volume" >/dev/null
running="$(docker --context orbstack ps -q --filter volume="$volume")"
test -z "$running"
# Refuse empty or damaged volumes and any rehearsal-only data.
docker --context orbstack run --rm --network none --read-only --cap-drop ALL \
    --security-opt no-new-privileges --user 10001:10001 \
    --mount "type=volume,src=$volume,dst=/source,readonly" "$image" python -B -c '
from pathlib import Path
from contextlib import closing
import sqlite3
from server.maintenance import verify
p=Path("/source/hub.db")
wal=Path(str(p)+"-wal")
assert p.is_file() and p.stat().st_size and not p.is_symlink()
assert not wal.exists() or not wal.stat().st_size
with closing(sqlite3.connect(p.as_uri()+"?immutable=1",uri=True)) as c:
    verify(c)
    assert c.execute("SELECT count(*) FROM policy").fetchone()[0]==1
    assert not c.execute("SELECT 1 FROM versions WHERE import_id=?",("test-only",)).fetchone()
    if c.execute("SELECT 1 FROM sqlite_master WHERE type=? AND name=?",("table","resource_policy")).fetchone():
        from server.core import visible_paths
        c.row_factory = sqlite3.Row
        for (vid,) in c.execute("SELECT id FROM versions WHERE status=?",("active",)):
            visible_paths(c,vid)
'
test ! -L ops/runtime && test ! -L ops/runtime/target || exit 2
mkdir -p ops/runtime
new="$(mktemp ops/runtime/.target.XXXXXXXX)"
printf '%s %s\n' "$volume" "$image" >"$new"
mv -f "$new" ops/runtime/target
printf 'Selected %s %s\n' "$volume" "$image"
