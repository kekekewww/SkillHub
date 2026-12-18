"""Offline v0 → empty v1 staging. Never changes the source or overwrites a backup."""

import argparse
import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path

from server import core

from .pack import MB, clean, header, need, reserve, revision, role, scan, sha


def migrate(source, backup):
    source = Path(source).resolve(strict=True)
    backup = Path(backup)
    target = core.path()
    need(
        not target.exists() and target.resolve() != backup.resolve(),
        "v1 必須使用全新資料目錄",
    )
    fd = os.open(backup, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(fd)
    with (
        closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as old,
        closing(sqlite3.connect(backup)) as snap,
    ):
        old.backup(snap)
        snap.execute("PRAGMA trusted_schema=OFF")
        snap.execute("PRAGMA query_only=ON")
        need(
            snap.execute("PRAGMA integrity_check").fetchall() == [("ok",)],
            "備份完整性失敗",
        )
        need(
            not snap.execute(
                "SELECT 1 FROM resources r LEFT JOIN blobs b USING(hash) LEFT JOIN versions v USING(revision) WHERE b.hash IS NULL OR v.revision IS NULL LIMIT 1"
            ).fetchone(),
            "孤立資源",
        )
        core.init()
        result = {}
        with core.db() as c:
            c.execute(
                "CREATE TABLE migration(old_revision TEXT PRIMARY KEY,version_id TEXT REFERENCES versions(id))"
            )
            for rev, name in snap.execute("SELECT revision,name FROM versions"):
                refs, files, roles, index = [], {}, {}, {}
                total = 0
                for p, k, h, b in snap.execute(
                    "SELECT path,role,hash,data FROM resources JOIN blobs USING(hash) WHERE revision=?",
                    (rev,),
                ):
                    total += len(b)
                    need(
                        total <= 64 * MB
                        and len(b) <= 16 * MB
                        and len(files) < 1000
                        and clean(p) == p
                        and p not in files
                        and sha(b) == h
                        and not scan(p, b)
                        and (k == role(p) or k == "shared" and p.startswith("shared/")),
                        "資源路徑、歸屬、風險或雜湊錯誤",
                    )
                    reserve(index, p)
                    files[p] = b
                    roles[p] = k
                    refs.append({"path": p, "role": k, "sha256": h})
                need(
                    revision(refs) == rev
                    and "SKILL.md" in files
                    and header(files["SKILL.md"])[0] == name,
                    "修訂或入口不一致",
                )
                card = {
                    "source_id": "legacy-v0",
                    "revision": rev,
                    "status": "pending_review",
                    "rights": "待查",
                    "credit": "待查",
                    "entries": ["SKILL.md"],
                }
                vid = core.stage(
                    c,
                    "importer",
                    "legacy-" + rev,
                    "blender/" + name,
                    rev,
                    files,
                    card,
                    roles=roles,
                )
                for p, b in files.items():
                    row = c.execute(
                        "SELECT data,role FROM resources JOIN blobs USING(hash) WHERE version_id=? AND path=?",
                        (vid, p),
                    ).fetchone()
                    need(row and tuple(row) == (b, roles[p]), "遷移核對失敗")
                result[rev] = vid
                c.execute("INSERT INTO migration VALUES(?,?)", (rev, vid))
        return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source")
    parser.add_argument("backup")
    opts = parser.parse_args()
    print(json.dumps(migrate(opts.source, opts.backup)))
