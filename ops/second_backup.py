"""Second local copy of the Hub database, kept apart from the primary backups.

    python ops/second_backup.py take [--keep "reason"]   online backup, checked before it counts
    python ops/second_backup.py verify [FILE]            hash, integrity, content and row counts
    python ops/second_backup.py drill FILE               restore into a temporary folder and compare
    python ops/second_backup.py prune [--apply]          list what the rule lets go; delete only with --apply

Rule: keep everything for 14 days, then the newest of each ISO week for 12 weeks, then
the newest of each month for 12 months. Files with a .keep note (every release takes one
before and one after) and the newest three are never removed. Only files this tool
named, inside this folder, are ever considered. ~/.local/share/skillhub-local/backups
is never touched.
"""

import argparse
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FOLDER = Path.home() / "Backups/SkillHub/db"
NAME = re.compile(r"(\d{8}T\d{6})\.db")
# Cleared on purpose by a restore: old permissions and the semantic snapshots.
RESET = {"grants", "jobs", "manifests", "policy", "snapshots"}


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def opened(path):
    return closing(sqlite3.connect(path.resolve().as_uri() + "?immutable=1", uri=True))


def tables(c):
    rows = c.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'terms_%' "
        "AND name NOT LIKE 'sqlite_%' ORDER BY name"
    )
    return [r[0] for r in rows]


def counts(c):
    return {t: c.execute(f'SELECT count(*) FROM "{t}"').fetchone()[0] for t in tables(c)}


def content(c, table):
    columns = ",".join(f'"{r[1]}"' for r in c.execute(f'PRAGMA table_info("{table}")'))
    h = hashlib.sha256()
    for row in c.execute(f'SELECT {columns} FROM "{table}" ORDER BY {columns}'):
        h.update(repr(row).encode())
    return h.hexdigest()


def verify(path):
    from server.maintenance import verify as check

    note = Path(str(path) + ".sha256").read_text().split()[0]
    if digest(path) != note:
        raise ValueError("backup hash")
    with opened(path) as c:
        check(c)
        status = dict(c.execute("SELECT status,count(*) FROM versions GROUP BY status"))
        generation = c.execute("SELECT generation FROM policy").fetchone()[0]
        return {
            "file": path.name,
            "sha256": note,
            "generation": generation,
            "status": status,
            "rows": counts(c),
        }


def take(folder, keep=None):
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    if folder.is_symlink():
        raise ValueError("unsafe folder")
    final = folder / (datetime.now().strftime("%Y%m%dT%H%M%S") + ".db")
    part = folder / (final.name + ".part")
    try:
        with part.open("xb") as out:
            subprocess.run(
                ["bash", "-c", "source ops/target.sh && verify_mounted_target"], cwd=ROOT, check=True
            )
            subprocess.run(
                ["ops/run.sh", "exec", "-T", "hub", "python", "-m", "server.maintenance", "backup"],
                cwd=ROOT,
                stdout=out,
                check=True,
            )
        if not part.stat().st_size or final.exists():
            raise ValueError("empty or duplicate backup")
        Path(str(final) + ".sha256").write_text(f"{digest(part)}  {final.name}\n")
        part.rename(final)
    finally:
        part.unlink(missing_ok=True)
    result = verify(final)
    if keep:
        Path(str(final) + ".keep").write_text(keep + "\n")
    return result


def drill(path):
    from server.maintenance import recover

    before = verify(path)
    with tempfile.TemporaryDirectory(prefix="skillhub-drill-") as tmp:
        dest = Path(tmp) / "hub.db"
        recover(path, path, dest)
        with opened(path) as a, opened(dest) as b:
            after = counts(b)
            changed = [t for t in before["rows"] if content(a, t) != content(b, t)]
            status = dict(b.execute("SELECT status,count(*) FROM versions GROUP BY status"))
    lost = {
        t: [n, after.get(t)]
        for t, n in before["rows"].items()
        if after.get(t) != n and t != "snapshots"
    }
    ok = not lost and set(changed) <= RESET and status == before["status"]
    return {"ok": ok, "file": path.name, "status": status, "reset": changed, "lost": lost}


def plan(names, kept, now):
    """Return the names the rule lets go. Pure, so it can be tested."""
    dated = sorted(
        ((datetime.strptime(m[1], "%Y%m%dT%H%M%S"), n) for n in names if (m := NAME.fullmatch(n))),
        reverse=True,
    )
    stay = {n for _, n in dated[:3]} | set(kept)
    weeks, months = set(), set()
    for when, name in dated:
        age = now - when
        week, month = when.isocalendar()[:2], (when.year, when.month)
        if (
            age <= timedelta(days=14)
            or (age <= timedelta(weeks=12) and week not in weeks)
            or (timedelta(weeks=12) < age <= timedelta(days=365) and month not in months)
        ):
            stay.add(name)
        weeks.add(week)
        months.add(month)
    return [n for _, n in dated if n not in stay]


def prune(folder, apply=False):
    names = [p.name for p in folder.iterdir() if p.is_file() and not p.is_symlink()]
    kept = [n.removesuffix(".keep") for n in names if n.endswith(".keep")]
    gone = plan(names, kept, datetime.now())
    if apply:
        for name in gone:
            (folder / name).unlink()
            (folder / (name + ".sha256")).unlink(missing_ok=True)
    return {"applied": apply, "removable": gone, "files": sum(bool(NAME.fullmatch(n)) for n in names)}


def main():
    p = argparse.ArgumentParser(allow_abbrev=False)
    p.add_argument("action", choices=["take", "verify", "drill", "prune"])
    p.add_argument("file", nargs="?", type=Path)
    p.add_argument("--keep")
    p.add_argument("--apply", action="store_true")
    a = p.parse_args()
    newest = max(FOLDER.glob("*.db"), default=None) if FOLDER.is_dir() else None
    if a.action == "take":
        out = take(FOLDER, a.keep)
    elif a.action == "prune":
        out = prune(FOLDER, a.apply)
    else:
        target = a.file or newest
        if target is None:
            raise SystemExit("no backup")
        out = {"verify": verify, "drill": drill}[a.action](target)
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0 if out.get("ok", True) else 1


if __name__ == "__main__":
    os.umask(0o077)
    sys.path.insert(0, str(ROOT))
    sys.exit(main())
