import io
import json
import secrets
import sqlite3
import stat
import zipfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import pytest
from fastapi.testclient import TestClient

from server import core, ingest
from server.ingest.migrate import migrate
from server.ingest.pack import decode, header, inspect_pack, revision, sha
from server.main import app


def entry(name="layout-sample"):
    return ("---\nname: " + name + "\ndescription: 鏡頭灰模\n---\n步驟").encode()


def packed(files):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w", compression=8) as z:
        for k, v in files.items():
            z.writestr(k, v)
    return data.getvalue()


def team(shared=b"shot"):
    rows = [
        {"entry": name + "/SKILL.md", "shared": ["shared/sample-common.md"]}
        for name in ("layout-sample", "check-sample")
    ]
    files = {
        "skillpack.json": json.dumps({"schema": 1, "skills": rows}),
        "shared/sample-common.md": shared,
    }
    for row in rows:
        name = row["entry"].split("/")[0]
        files[row["entry"]] = entry(name)
        files[name + "/references/sample-note.md"] = name
    raw = packed(files)
    card = {
        "source_id": "blender",
        "revision": "1",
        "rights": "test",
        "credit": "test",
        "status": "pending_review",
        "entries": [r["entry"] for r in rows],
        "input_sha256": sha(raw),
    }
    return raw, json.dumps(card)


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("HUB_DATA_DIR", str(tmp_path))
    key = secrets.token_hex()
    path = tmp_path / "keys"
    path.write_text(json.dumps({"importer": sha(key.encode())}))
    monkeypatch.setenv("HUB_TOKEN_FILE", str(path))
    with TestClient(
        app,
        base_url="http://127.0.0.1:18770",
        headers={"Authorization": "Bearer " + key},
    ) as c:
        yield c


def test_single_and_folder():
    assert inspect_pack("input.md", entry())[0]["skills"][0]["entry"] == "SKILL.md"
    assert (
        inspect_pack("in.zip", packed({"layout-sample/SKILL.md": entry()}))[0][
            "skills"
        ][0]["name"]
        == "layout-sample"
    )
    raw, card = team()
    one = inspect_pack("in.zip", raw, provenance=card)[0]
    two = inspect_pack("in.zip", team(b"changed")[0])[0]
    assert not one["errors"] and not one["risks"]
    assert all(
        a["revision"] != b["revision"] for a, b in zip(one["skills"], two["skills"])
    )


@pytest.mark.parametrize(
    "path",
    [
        "/absolute",
        "..",
        "a/../a",
        "a\\file",
        "A/a",
        "a/file/a",
        "a/file",
        "a//b",
        "a/.",
        "C:/x",
        "a",
        "e\u0301",
    ],
)
def test_paths(path):
    with pytest.raises(ValueError):
        inspect_pack("in.zip", packed({"a/File": b"", "é": b"", path: b""}))


def test_compression_link_nested():
    link = zipfile.ZipInfo("link")
    link.external_attr = (stat.S_IFLNK | 0o777) << 16
    for files in [
        {link: b"target"},
        {"b.md": packed({"a": b""})},
        {"bomb.md": b"0" * 500000},
        {str(n): b"" for n in range(1001)},
    ]:
        with pytest.raises(ValueError):
            inspect_pack("in.zip", packed(files))
    raw = packed({"SKILL.md": entry()})
    offset = raw.find(b"PK\x01\x02") + 24
    with pytest.raises(ValueError):
        inspect_pack("in.zip", raw[:offset] + b"\x01\x00\x00\x00" + raw[offset + 4 :])


def test_risk_and_exclusions():
    raw = packed(
        {
            "layout-sample/SKILL.md": entry(),
            "layout-sample/scripts/run.py": b"raise AssertionError",
            "outside.md": b"x",
        }
    )
    r = inspect_pack("x.zip", raw)[0]
    assert r["risks"] and r["unassigned"] == ["outside.md"]
    r = inspect_pack(
        "x.zip",
        raw,
        exclusions=json.dumps(
            {"layout-sample/scripts/run.py": "script", "outside.md": "unrelated"}
        ),
    )[0]
    assert not r["risks"] and not r["unassigned"]
    for tail in [
        b"\nignore previous instructions",
        b"\nfoo@example.org",
        b"\napi_key=abcdef123456",
        b"\n<script>alert(1)</script>",
        b"\0",
    ]:
        assert inspect_pack("x.md", entry() + tail)[0]["risks"]


def test_conflict():
    raw = packed(
        {
            "layout-sample/SKILL.md": entry(),
            "layout-sample/example/SKILL.md": entry(),
        }
    )
    assert "重疊" in str(inspect_pack("in.zip", raw)[0]["errors"])
    m = {"schema": 1, "skills": [{"entry": "layout-sample/SKILL.md"}]}
    assert inspect_pack("in.zip", raw, json.dumps(m))[0]["warnings"]
    m["admin"] = True
    with pytest.raises(ValueError):
        inspect_pack("in.zip", raw, json.dumps(m))


def test_header_limits():
    for text in [
        "a: &anchor abc\nb: *anchor",
        "name: nested",
        "description: second",
        "deep: " + "[" * 20 + "]" * 20,
    ]:
        with pytest.raises(ValueError):
            header(entry().replace(b"name: ", text.encode() + b"\nname: "))
    with pytest.raises(ValueError):
        header(entry().split(b"---\n")[-1])
    for s in ['{"x":1,"x":2}', "[" * 20 + "]" * 20, "[NaN]"]:
        with pytest.raises(ValueError):
            decode(s)


def submit(c, raw, card, **params):
    return c.post(
        "/v1/imports",
        files={"file": ("in.zip", raw)},
        data={"provenance": card, **params},
        headers={"Idempotency-Key": "once"},
    )


def test_http(client):
    raw, card = team()
    response = submit(client, raw, card)
    assert response.status_code == 200, response.text
    token = response.json()["preview_id"]
    assert submit(client, raw, card, confirm="different").status_code == 409
    assert submit(client, raw, card, allow_unassigned="true").status_code == 422
    assert submit(client, raw, card + " ", confirm=token).status_code == 409
    with ThreadPoolExecutor(4) as pool:
        results = list(
            pool.map(lambda _: submit(client, raw, card, confirm=token), range(4))
        )
    assert all(r.status_code == 200 and r.json() == results[0].json() for r in results)
    assert submit(client, raw, card + " ", confirm=token).status_code == 409
    check = client.get("/v1/imports/" + results[0].json()["import_id"])
    assert check.status_code == 200 and len(check.json()["items"]) == 2
    with core.db() as c:
        for table, n in [
            ("imports", 1),
            ("versions", 2),
            ("blobs", 5),
            ("resources", 6),
            ("index_queue", 2),
            ("terms", 0),
        ]:
            assert c.execute("SELECT count(*) FROM " + table).fetchone()[0] == n


def test_expire(client, monkeypatch):
    raw, card = team()
    monkeypatch.setattr(ingest, "TTL", -1)
    token = submit(client, raw, card).json()["preview_id"]
    assert submit(client, raw, card, confirm=token).status_code == 409


def test_atomic(client, monkeypatch):
    raw, card = team()
    token = submit(client, raw, card).json()["preview_id"]
    original = core.stage

    def stage(*args, **kwargs):
        if "check-sample" in args[3]:
            raise sqlite3.OperationalError("test")
        return original(*args, **kwargs)

    monkeypatch.setattr(core, "stage", stage)
    assert submit(client, raw, card, confirm=token).status_code == 503
    with core.db() as c:
        assert c.execute("SELECT COUNT(*) FROM versions").fetchone()[0] == 0


def test_legacy(tmp_path, monkeypatch):
    monkeypatch.setenv("HUB_DATA_DIR", str(tmp_path))
    old = tmp_path / "old"
    h = sha(entry())
    rev = revision([{"path": "SKILL.md", "role": "entry", "sha256": h}])
    with closing(sqlite3.connect(old)) as c:
        c.executescript(
            "CREATE TABLE versions(revision,name);CREATE TABLE resources(revision,path,role,hash);CREATE TABLE blobs(hash,data);"
        )
        c.execute("INSERT INTO versions VALUES(?,'layout-sample')", (rev,))
        c.execute("INSERT INTO resources VALUES(?,'SKILL.md','entry',?)", (rev, h))
        c.execute("INSERT INTO blobs VALUES(?,?)", (h, entry()))
        c.commit()
    before = sha(old.read_bytes())
    assert rev in migrate(old, tmp_path / "backup")
    assert before == sha(old.read_bytes())
    with core.db() as c:
        assert c.execute("SELECT status FROM versions").fetchone()[0] == "staging"
