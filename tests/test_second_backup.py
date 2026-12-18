from datetime import datetime, timedelta

import pytest

from ops import second_backup as sb
from server import core

NOW = datetime(2027, 6, 30, 12)


def name(days):
    return (NOW - timedelta(days=days)).strftime("%Y%m%dT%H%M%S") + ".db"


def test_rule_keeps_recent_weekly_monthly_and_marked():
    names = [name(d) for d in range(400)]
    marked = name(399)
    gone = sb.plan(names, [marked], NOW)
    left = [n for n in names if n not in gone]
    assert all(name(d) in left for d in range(15))
    assert marked in left and name(398) in gone
    older = [n for n in left if n not in {name(d) for d in range(15)} | {marked}]
    assert 18 <= len(older) <= 23  # about 10 weeks and 9 to 10 months


def test_rule_never_removes_the_newest_three_or_foreign_files():
    names = [name(d) for d in (900, 901, 902, 903)]
    assert sb.plan([*names, "notes.txt", "hub.db", "x.db.sha256"], [], NOW) == [
        name(903)
    ]


def test_prune_lists_first_and_deletes_only_when_told(tmp_path):
    for d in (900, 901, 902, 903, 904):
        (tmp_path / name(d)).write_text("x")
        (tmp_path / (name(d) + ".sha256")).write_text("x")
    (tmp_path / (name(904) + ".keep")).write_text("release\n")
    (tmp_path / "hub.db").write_text("foreign")
    before = sorted(p.name for p in tmp_path.iterdir())
    assert sb.prune(tmp_path)["removable"] == [name(903)]
    assert sorted(p.name for p in tmp_path.iterdir()) == before
    gone = sb.prune(tmp_path, apply=True)["removable"]
    assert gone == [name(903)]
    assert sorted(set(before) - {p.name for p in tmp_path.iterdir()}) == sorted(
        [name(903), name(903) + ".sha256"]
    )


def test_drill_compares_content_and_bad_hash_stops(tmp_path, monkeypatch):
    home = tmp_path / "hub"
    home.mkdir()
    monkeypatch.setenv("HUB_DATA_DIR", str(home))
    core.init()
    with core.db() as c:
        body = b"---\nname: a\ndescription: b\n---\ntext"
        core.stage(
            c,
            "importer",
            "t",
            "qa/a",
            core.digest([["SKILL.md", "entry", core.sha(body)]]),
            {"SKILL.md": body},
            {"status": "approved"},
            roles={"SKILL.md": "entry"},
        )
    from server.maintenance import snapshot

    file = tmp_path / "20260101T000000.db"
    snapshot(core.path(), file)
    note = tmp_path / (file.name + ".sha256")
    note.write_text(sb.digest(file) + "  x\n")
    out = sb.drill(file)
    assert out["ok"] and not out["lost"] and set(out["reset"]) <= sb.RESET
    note.write_text("0" * 64 + "  x\n")
    with pytest.raises(ValueError, match="backup hash"):
        sb.drill(file)
