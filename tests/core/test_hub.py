import json, secrets, time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import sqlite3
from fastapi.testclient import TestClient
import pytest
from server import core, jobs, maintenance
from server.main import app


@pytest.fixture
def env(tmp_path, monkeypatch):
    keys = {
        role: secrets.token_urlsafe(32)
        for role in "manager reader importer reviewer auditor publisher report decide embed worker".split()
    }
    token = tmp_path / "keys"
    token.write_text(json.dumps({k: core.sha(v.encode()) for k, v in keys.items()}))
    monkeypatch.setenv("HUB_TOKEN_FILE", str(token))
    monkeypatch.setenv("HUB_DATA_DIR", str(tmp_path))
    with TestClient(app, base_url="http://127.0.0.1:18770") as t:

        def call(role, path, data=None, status=200, headers=None):
            h = {} if not role else {"Authorization": "Bearer " + keys[role]}
            resp = t.request(
                "GET" if data is None else "POST",
                "/v1/" + path,
                headers={**h, **(headers or {})},
                json=data,
            )
            assert resp.status_code == status, (resp.status_code, resp.text)
            if status != 204:
                return resp.json()

        yield call


def seed(name="layout-sample", desc="相機灰模遮擋鏡頭 Camera blocking", extra=""):
    files = {
        "SKILL.md": f"---\nname: {name}\ndescription: {desc}\n---\n攝影機操作步驟{extra}".encode(),
        "references/sample-note.md": "拍攝角度".encode(),
        "assets/a.png": b"\x89PNG",
    }
    roles = {k: "entry" if k == "SKILL.md" else "reference" for k in files}
    rev = core.digest(sorted((k, roles[k], core.sha(v)) for k, v in files.items()))
    with core.db() as c:
        return core.stage(
            c,
            "importer",
            "imp",
            "blender/" + name,
            rev,
            files,
            {"status": "pending_review"},
            roles,
        )


def review(vid):
    return dict(
        version_id=vid,
        action="accept",
        reason="independent",
        evidence=["case-1"],
        rights_evidence="approved-1",
        rights_scope="isolated test only",
        public_resources=["references/sample-note.md", "assets/a.png"],
    )


def release(vid, g=1, action="activate"):
    return dict(
        version_ids=[vid],
        action=action,
        expected_generation=g,
        reason="tested",
        idempotency_key=core.uid(),
    )


def query():
    return dict(
        schema=1,
        project_id="blender",
        task_id="case",
        facets=[
            dict(id="camera", goal="相機灰模遮擋"),
            dict(id="other", goal="時區辨識"),
        ],
    )


def active(call):
    vid = seed()
    call("reviewer", "reviews", review(vid))
    call("publisher", "releases", release(vid))
    return vid


def test_roles_pair_and_origin(env):
    env(None, "catalog", status=401)
    env("worker", "catalog", status=403)
    env("reader", "audit", status=403)
    env("reader", "catalog", headers={"Host": "external.example"}, status=403)
    env("reader", "catalog", headers={"Origin": "https://external.example"}, status=403)
    env("reader", "catalog", headers={"Sec-Fetch-Site": "cross-site"}, status=403)
    env("importer", "reviews", review("bad"), 403)
    assert env("reader", "catalog")["items"] == []
    code = env(None, "pair/start", {"role": "reader"})["code"]
    env(None, "pair/poll", {}, 204)
    env("manager", "pair/approve", {"code": code}, 403)
    env("reader", "pair/approve", {"code": code})
    assert env(None, "pair/poll", {})["actor"] == "reader"
    env(None, "pair/poll", {}, 409)
    assert env(None, "catalog")["actor"] == "reader"
    env(None, "pair/logout", {})
    env(None, "catalog", status=401)


def test_scope(env):
    env("manager", "resolve", dict(query(), project_id="other"), 403)
    env("manager", "resolve", dict(query(), bad=True), 422)
    env("manager", "resolve", dict(query(), facets=query()["facets"] * 2), 422)
    env("worker", "resolve", query(), 403)
    env(
        "manager",
        "resolve",
        query(),
        headers={"content-length": "999999999"},
        status=413,
    )


def test_staging_and_rollback(env):
    vid = seed()
    assert env("manager", "catalog")["items"] == []
    env("reader", "browse", dict(version_id=vid), 404)
    env("reviewer", "browse", dict(version_id=vid))
    assert not env("manager", "resolve", query())["facets"][0]["skills"]
    env("reviewer", "reviews", dict(review(vid), rights_evidence=None), 422)
    env("publisher", "releases", release(vid), 409)
    env("reviewer", "reviews", review(vid))
    env("reviewer", "reviews", dict(review(vid), action="reverify"))
    rel = release(vid)
    assert env("publisher", "releases", rel) == env("publisher", "releases", rel)
    env("publisher", "releases", dict(rel, reason="different"), 409)
    v2 = seed(extra="new")
    env("reviewer", "reviews", review(v2))
    env("publisher", "releases", release(v2, 2))
    assert env("reader", "catalog")["items"][0]["version_id"] == v2
    env("publisher", "releases", release(vid, 3, "rollback"))
    assert env("reader", "catalog")["items"][0]["version_id"] == vid
    env("publisher", "releases", release(vid, 4, "deprecate"))
    assert env("reader", "catalog")["items"] == []


def test_grant_gap_usage_withdraw(env):
    vid = active(env)
    req = dict(query(), operation_id="initial")
    body = env("manager", "resolve", req)
    assert env("manager", "resolve", req) == body
    assert body["mode"] == "lexical_only" and body["facets"][1]["status"] == "gap"
    ref = body["facets"][0]["skills"][0]
    target = dict(task_id="case", manifest_id=body["manifest_id"], facet_id="camera")
    who = dict(skill_id=ref["skill_id"], revision=ref["revision"])
    load = {**target, **who}
    env("worker", "load", load, 404)
    grant = dict(
        **target,
        agent_id="worker",
        skill_refs=[dict(ref, allowed_resources=["references/sample-note.md"])],
    )
    env(
        "manager",
        "grants",
        dict(grant, skill_refs=[dict(ref, allowed_resources=["../secret"])]),
        403,
    )
    env("manager", "grants", grant)
    env("manager", "grants", grant, 409)
    assert env("worker", "load", load)["allowed_resources"] == [
        "references/sample-note.md"
    ]
    env("worker", "load", dict(load, task_id="other"), 404)
    env("worker", "resources/read", dict(load, logical_path="assets/a.png"), 404)
    assert (
        env("manager", "resources/read", dict(load, logical_path="assets/a.png"))[
            "text"
        ]
        is None
    )
    resource = dict(load, logical_path="references/sample-note.md", byte_limit=4)
    assert env("worker", "resources/read", resource)["next_offset"] == 3
    usage = dict(load, event="used", event_id="evt")
    assert env("worker", "usage", usage)["recorded"]
    assert not env("worker", "usage", usage)["recorded"]
    env("worker", "usage", dict(usage, event="failed"), 409)
    gap = dict(
        req,
        parent_manifest_id=target["manifest_id"],
        failure_code="missing",
        exclude_refs=[who],
        facets=req["facets"][:1],
        operation_id="gap1",
    )
    assert env("worker", "resolve", gap) == env("worker", "resolve", gap)
    env("worker", "resolve", dict(gap, operation_id="gap2"), 409)
    assert env("auditor", "audit")["gaps"]
    env("publisher", "releases", release(vid, 2, "revoke"))
    env("worker", "load", load, 410)
    env("worker", "resources/read", dict(resource, offset=3), 410)
    env("manager", "resolve", req, 409)
    env("reader", "browse", dict(version_id=vid), 404)
    env("publisher", "releases", release(vid, 3), 409)
    assert not env("manager", "resolve", query())["facets"][0]["skills"]


def claim(env, kind="embed"):
    return env(
        kind,
        "jobs/claim",
        dict(kind=kind, profile_id=jobs.PROFILES[kind], max_wait_ms=1500),
    )


def answer(job):
    return {k: job[k] for k in ("job_id", "lease_id", "input_hash", "profile_id")}


def vectors(job):
    return {"vectors": [[1.0] + [0.0] * 767 for _ in job["input"]["texts"]]}


def test_jobs(env):
    vid = active(env)
    env("manager", "index", dict(all_pending=True))
    job = claim(env)
    data = dict(answer(job), result=vectors(job))
    env("decide", "jobs/complete", data, 404)
    env("embed", "jobs/complete", dict(data, lease_id="no"), 409)
    env("embed", "jobs/complete", dict(data, result={"vectors": [[0.0] * 768]}), 422)
    env("embed", "jobs/complete", data)
    env("embed", "jobs/complete", data)
    assert env("manager", "index")["items"][0]["index_status"] == "ready"
    assert env("manager", "resolve", query())["degraded_reasons"] == [
        "embedding_unavailable"
    ]
    with ThreadPoolExecutor() as pool:
        task = pool.submit(
            env,
            "manager",
            "resolve",
            dict(query(), variant="C", limit_per_facet=1, facets=query()["facets"][:1]),
        )
        q = claim(env)
        env("embed", "jobs/complete", dict(answer(q), result=vectors(q)))
        d = claim(env, "decide")
        env(
            "decide",
            "jobs/complete",
            dict(answer(d), result={"scores": {"B": 1, "NONE": 0}}),
            422,
        )
        env(
            "decide",
            "jobs/complete",
            dict(answer(d), result={"scores": {"A": 0.4, "NONE": 0.6}}),
        )
        out = task.result()
        assert (
            out["mode"] == "hybrid_decided"
            and not out["facets"][0]["decision"]["adopted"]
        )
    env("manager", "index", dict(version_ids=[vid]))
    old = claim(env)
    with core.db() as c:
        c.execute("UPDATE jobs SET deadline=1 WHERE id=?", (old["job_id"],))
    env("embed", "jobs/complete", dict(answer(old), result=vectors(old)), 409)
    reissue = claim(env)
    assert reissue["lease_id"] != old["lease_id"]
    env("publisher", "releases", release(vid, 2, "revoke"))
    env("embed", "jobs/complete", dict(answer(reissue), result=vectors(reissue)), 409)


def test_recovery(env, tmp_path):
    vid = active(env)
    mid = env("manager", "resolve", query())["manifest_id"]
    backup = tmp_path / "before"
    dest = tmp_path / "restored"
    maintenance.snapshot(core.path(), backup)
    env("publisher", "releases", release(vid, 2, "revoke"))
    with pytest.raises(ValueError):
        maintenance.recover(backup, tmp_path / "missing", dest)
    maintenance.recover(backup, core.path(), dest)
    with closing(sqlite3.connect(dest)) as c:
        assert c.execute("SELECT status FROM versions").fetchone()[0] == "revoked"
        assert (
            c.execute("SELECT expires FROM manifests WHERE id=?", (mid,)).fetchone()[0]
            == 0
        )


def test_expired_and_weak(env):
    active(env)
    response = env(
        "manager",
        "resolve",
        dict(
            query(),
            facets=[
                dict(id="camera", goal="blender/layout-sample"),
                dict(id="x", goal="Blender 操作"),
            ],
        ),
    )
    assert response["facets"][1]["status"] != "selected"
    ref = response["facets"][0]["skills"][0]
    with core.db() as c:
        c.execute("UPDATE manifests SET expires=?", (time.time() - 1,))
    env(
        "manager",
        "load",
        dict(
            manifest_id=response["manifest_id"],
            facet_id="camera",
            task_id="case",
            skill_id=ref["skill_id"],
            revision=ref["revision"],
        ),
        409,
    )


def test_disk_quota_atomic_rollback(env):
    # Genuine SQLITE_FULL, scoped to a single isolated DB and connection.
    with pytest.raises(sqlite3.OperationalError) as exc:
        with core.db() as c:
            pages = c.execute("PRAGMA page_count").fetchone()[0]
            assert (
                c.execute(f"PRAGMA max_page_count={pages + 1}").fetchone()[0]
                == pages + 1
            )
            c.execute("INSERT INTO policy VALUES(42)")
            c.execute("INSERT INTO blobs VALUES('quota',zeroblob(262144))")
    assert exc.value.sqlite_errorcode == sqlite3.SQLITE_FULL
    with core.db() as c:
        assert c.execute("SELECT COUNT(*) FROM policy").fetchone()[0] == 1
        assert c.execute("SELECT COUNT(*) FROM blobs").fetchone()[0] == 0
        assert c.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert env("reader", "catalog")["items"] == []


def test_local_port_conflict_and_recovery():
    import socket, errno

    with socket.socket() as owner, socket.socket() as challenger:
        owner.bind(("127.0.0.1", 0))
        owner.listen()
        endpoint = owner.getsockname()
        with pytest.raises(OSError) as ex:
            challenger.bind(endpoint)
        assert ex.value.errno == errno.EADDRINUSE
        assert owner.getsockname() == endpoint
        owner.close()
        challenger.bind(endpoint)
        challenger.listen()


def test_offline_decision_timeout_preserves_hybrid(env):
    active(env)
    env("manager", "index", dict(all_pending=True))
    j = claim(env)
    env("embed", "jobs/complete", dict(answer(j), result=vectors(j)))
    with ThreadPoolExecutor() as pool:
        started = time.monotonic()
        task = pool.submit(
            env,
            "manager",
            "resolve",
            dict(query(), variant="C", facets=query()["facets"][:1]),
        )
        q = claim(env)
        env("embed", "jobs/complete", dict(answer(q), result=vectors(q)))
        decision = claim(env, "decide")
        response = task.result(timeout=6)
        assert 2.8 < time.monotonic() - started < 6
        assert response["mode"] == "hybrid"
        assert response["degraded_reasons"] == ["decision_unavailable"]
        assert response["facets"][0]["skills"]
        env(
            "decide",
            "jobs/complete",
            dict(answer(decision), result={"scores": {"A": 1, "NONE": 0}}),
            409,
        )


def test_simultaneous_release_and_resolve_replay(env):
    vid = seed()
    env("reviewer", "reviews", review(vid))
    p = release(vid)
    req = dict(query(), operation_id="repeat")
    with ThreadPoolExecutor(max_workers=4) as pool:
        result = list(pool.map(lambda _: env("publisher", "releases", p), range(4)))
        assert result == [dict(generation=2)] * 4
        output = list(pool.map(lambda _: env("manager", "resolve", req), range(4)))
        assert len({x["manifest_id"] for x in output}) == 1
    with core.db() as c:
        assert c.execute("SELECT COUNT(*) FROM releases").fetchone()[0] == 1
        assert c.execute("SELECT COUNT(*) FROM manifests").fetchone()[0] == 1


def test_rebuild_isolation(env):
    vid = seed(extra="".join(f"{i:04}" for i in range(4000)))
    env("reviewer", "reviews", review(vid))
    env("publisher", "releases", release(vid))
    count = env("manager", "index", dict(all_pending=True))["jobs"]
    assert count > 1
    for batch in range(count):
        j = claim(env)
        env("embed", "jobs/complete", dict(answer(j), result=vectors(j)))
        with core.db() as c:
            present = c.execute("SELECT count(*) FROM snapshots").fetchone()[0]
            assert present == int(batch == count - 1)
    env("manager", "index", dict(version_ids=[vid]))
    j = claim(env)
    env(
        "embed",
        "jobs/complete",
        dict(
            answer(j),
            result={"vectors": [[0, 1] + [0] * 766 for _ in j["input"]["texts"]]},
        ),
    )
    with core.db() as c:
        import struct

        assert c.execute("SELECT count(*) FROM pending_vectors").fetchone()[0] > 0
        assert all(
            struct.unpack_from("<f", v)[0] == 1
            for (v,) in c.execute("SELECT data FROM vectors")
        )
