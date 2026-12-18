"""Offline recovery only into a fresh volume. Source policy required and read-only."""

import argparse, sqlite3, sys, shutil, os, tempfile, time
from contextlib import closing
from pathlib import Path
from .core import sha, digest, path, bump, init, db, stage


def verify(c):
    if (
        c.execute("PRAGMA integrity_check").fetchone()[0] != "ok"
        or c.execute("PRAGMA foreign_key_check").fetchone()
    ):
        raise ValueError("integrity")
    for h, b in c.execute("SELECT hash,data FROM blobs"):
        if sha(b) != h:
            raise ValueError("blob hash")
    for id, rev in c.execute("SELECT id,revision FROM versions"):
        refs = list(
            c.execute(
                "SELECT path,role,hash FROM resources WHERE version_id=? ORDER BY path",
                (id,),
            )
        )
        if not refs or digest([tuple(x) for x in refs]) != rev:
            raise ValueError("revision hash")


def snapshot(source, dest):
    if dest.exists() or not source.is_file():
        raise ValueError("unsafe snapshot")
    with (
        closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as src,
        closing(sqlite3.connect(dest)) as c,
    ):
        src.backup(c)
        c.execute("PRAGMA journal_mode=DELETE")
        verify(c)


def approvals(c):
    """A changed rights decision is unsafe even if a version remains active."""
    has_policy = c.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='resource_policy'"
    ).fetchone()
    if has_policy:
        resources = dict(c.execute("SELECT vid,published FROM resource_policy"))
    else:
        from .core import js, paths

        resources = {
            vid: js(paths(c, vid))
            for (vid,) in c.execute(
                "SELECT id FROM versions WHERE skill_id GLOB 'blender/*' AND status IN ('active','deprecated','validated')"
            )
        }
    return {
        vid: (evidence, scope, resources.get(vid))
        for vid, evidence, scope in c.execute(
            "SELECT vid,rights_evidence,rights_scope FROM rights"
        )
    }


def recover(old, latest, dest):
    if not latest.is_file() or dest.exists():
        raise ValueError("missing authoritative policy or non-empty target")
    if (
        Path(str(latest) + "-wal").exists()
        and Path(str(latest) + "-wal").stat().st_size
    ):
        raise ValueError("source must be checkpointed and offline")
    with closing(sqlite3.connect(latest.as_uri() + "?immutable=1", uri=True)) as auth:
        verify(auth)
        latest_gen = auth.execute("SELECT generation FROM policy").fetchone()[0]
        current_approvals = approvals(auth)
        states = {
            id: (skill, rev, status)
            for id, skill, rev, status in auth.execute(
                "SELECT id,skill_id,revision,status FROM versions"
            )
        }
    with tempfile.TemporaryDirectory(dir=dest.parent) as d:
        copy = Path(d) / "restore.db"
        snapshot(old, copy)
        with closing(sqlite3.connect(copy)) as c, c:
            if latest_gen < c.execute("SELECT generation FROM policy").fetchone()[0]:
                raise ValueError("policy older than backup")
            old_approvals = approvals(c)
            for id, skill, rev, status in c.execute(
                "SELECT id,skill_id,revision,status FROM versions"
            ).fetchall():
                if id not in states or states[id][:2] != (skill, rev):
                    raise ValueError("policy mismatch")
                live = states[id][2]
                if live == "revoked" or status == "revoked":
                    new = "revoked"
                elif live == status and old_approvals.get(id) == current_approvals.get(
                    id
                ):
                    new = status
                else:
                    new = "returned"
                if new == "returned":
                    c.execute("DELETE FROM rights WHERE vid=?", (id,))
                    if c.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='resource_policy'"
                    ).fetchone():
                        c.execute("DELETE FROM resource_policy WHERE vid=?", (id,))
                c.execute("UPDATE versions SET status=? WHERE id=?", (new, id))
            c.execute("UPDATE policy SET generation=?", (latest_gen,))
            c.execute("UPDATE grants SET expires=0")
            c.execute("UPDATE manifests SET expires=0")
            c.execute("DELETE FROM snapshots")
            c.execute(
                "CREATE TABLE IF NOT EXISTS pending_vectors(job TEXT,hash TEXT,data BLOB,PRIMARY KEY(job,hash))"
            )
            bump(c)
            verify(c)
        os.link(copy, dest)


def drill():
    with tempfile.TemporaryDirectory(dir=path().parent) as tmp:
        os.environ["HUB_DATA_DIR"] = tmp
        init()
        start = time.monotonic()
        with db() as c:
            for n in ("keep", "withdraw"):
                data = n.encode()
                stage(
                    c,
                    "importer",
                    "test",
                    "blender/" + n,
                    digest([["SKILL.md", "entry", sha(data)]]),
                    {"SKILL.md": data},
                    {"status": "approved"},
                    roles={"SKILL.md": "entry"},
                )
            c.execute("UPDATE versions SET status='active'")
        old = Path(tmp) / "old.db"
        snapshot(path(), old)
        with db() as c:
            c.execute(
                "UPDATE versions SET status='revoked' WHERE skill_id='blender/withdraw'"
            )
            bump(c)
        dest = Path(tmp) / "recovery.db"
        try:
            recover(old, Path(tmp) / "missing", dest)
        except ValueError:
            pass
        else:
            raise ValueError("failed open")
        recover(old, path(), dest)
        with closing(sqlite3.connect(dest)) as c:
            verify(c)
            rows = c.execute(
                "SELECT skill_id,status FROM versions ORDER BY skill_id"
            ).fetchall()
            if rows != [("blender/keep", "active"), ("blender/withdraw", "revoked")]:
                raise ValueError("policy rollback")
            print(
                "old backup + authoritative revocation + missing-policy denial PASS",
                rows,
                "elapsed",
                round(time.monotonic() - start, 4),
            )


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["backup", "restore", "drill"])
    mode = parser.parse_args().action
    if mode == "drill":
        drill()
    else:
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / "copy.db"
            if mode == "backup":
                snapshot(path(), f)
                with f.open("rb") as src:
                    shutil.copyfileobj(src, sys.stdout.buffer)
            else:
                with f.open("xb") as out:
                    shutil.copyfileobj(sys.stdin.buffer, out)
                recover(f, Path("/latest/hub.db"), path())
                print("integrity and policy replay passed")
