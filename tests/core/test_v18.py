"""SkillHub 1.8 policy, routing and index checks using disposable SQLite only."""

import json
import sqlite3
import io
import zipfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import pytest

from server import core, jobs, maintenance, ingest, main
from fastapi import HTTPException
from test_hub import env as _env, claim, answer, vectors, query, review, release, active

hub = _env


def stage(category, title="page-check", desc="網頁翻譯校對"):
    files = {
        "SKILL.md": f"---\nname: {title}\ndescription: {desc}\n---\n正文 校正術語".encode(),
        "references/public.txt": "異體字審校 visiblemarker".encode(),
        "references/internal.txt": b"hiddenmarker",
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for k, v in files.items():
            z.writestr(k, v)
    data = buf.getvalue()
    params = dict(
        namespace=category,
        provenance=json.dumps(
            dict(
                source_id="example",
                revision="1",
                rights="test",
                credit="test",
                status="pending_review",
                entries=["SKILL.md"],
                input_sha256=core.sha(data),
            )
        ),
    )
    preview = ingest.ingest("importer", "doc.zip", data, params.copy(), None)
    assert preview["namespace"] == category and preview["can_stage"]
    target = dict(params, confirm=preview["preview_id"])
    key = core.uid()
    with pytest.raises(HTTPException) as exc:
        ingest.ingest("importer", "doc.zip", data, dict(target, namespace="other"), key)
    assert exc.value.status_code == 409
    result = ingest.ingest("importer", "doc.zip", data, target.copy(), key)
    assert result == ingest.ingest("importer", "doc.zip", data, target.copy(), key)
    return result["version_ids"][0]


def approve(api, vid):
    rec = dict(
        review(vid),
        rights_scope="限測試範圍",
        public_resources=["references/public.txt"],
    )
    api("reviewer", "reviews", dict(rec, rights_scope=None), 422)
    api("reviewer", "reviews", dict(rec, public_resources=["missing"]), 422)
    api("reviewer", "reviews", rec)


def resolve(api, goal, category=None):
    request = dict(
        query(),
        project_id="project-123",
        namespace=category,
        facets=[dict(id="p", goal=goal)],
        variant="A",
    )
    return api("manager", "resolve", request)


def publish(api):
    a, b = stage("writing"), stage("web", desc="跨平台網站顯示檢查")
    for vid in (a, b):
        approve(api, vid)
    api("publisher", "releases", dict(release(a), version_ids=[a, b]))
    return a, b


def test_private_and_namespaces(hub):
    a, b = publish(hub)
    catalog = hub("reader", "catalog?namespace=writing")
    assert catalog["namespaces"] == ["web", "writing"]
    assert [x["version_id"] for x in catalog["items"]] == [a]
    assert [x["rights_scope"] for x in catalog["items"]] == ["限測試範圍"]
    assert catalog["items"][0]["resources"] == ["references/public.txt"]
    for actor in ("reader", "manager"):
        for vid in (a, b):
            hub(
                actor,
                "browse",
                dict(version_id=vid, logical_path="references/internal.txt"),
                404,
            )
        assert not hub(actor, "search", dict(query="hiddenmarker"))["items"]
        matches = hub(actor, "search", dict(query="異體字審校", namespace="web"))
        assert [x["version_id"] for x in matches["items"]] == [b]
        assert matches["items"][0]["match_path"] == "references/public.txt"
        assert "hiddenmarker" not in json.dumps(matches)
    assert (
        hub(
            "reviewer",
            "browse",
            dict(version_id=a, logical_path="references/internal.txt"),
        )["text"]
        == "hiddenmarker"
    )
    assert not resolve(hub, "page-check")["facets"][0]["skills"]
    assert (
        resolve(hub, "writing/page-check")["facets"][0]["skills"][0]["skill_id"]
        == "writing/page-check"
    )
    assert (
        resolve(hub, "網頁翻譯校對")["facets"][0]["skills"][0]["skill_id"]
        == "writing/page-check"
    )
    assert (
        resolve(hub, "page-check", "web")["facets"][0]["skills"][0]["skill_id"]
        == "web/page-check"
    )
    assert not resolve(hub, "writing/page-check", "video")["facets"][0]["skills"]
    assert (
        hub("reader", "search", dict(query="page-check", limit=1, offset=1))["total"]
        == 2
    )
    audit = hub("auditor", "audit")
    assert [i["namespace"] for i in audit["by_namespace"]] == ["web", "writing"]
    assert all(i["public_attachment_count"] == 1 for i in audit["sources"])
    with core.db() as c:
        assert not c.execute(
            "SELECT 1 FROM chunks WHERE path LIKE '%internal%'"
        ).fetchone()


@pytest.mark.parametrize("namespace", ["blender", "web"])
def test_new_attachments_private_by_default(hub, namespace):
    vid = stage(namespace)
    accept = review(vid)
    del accept["public_resources"]
    hub("reviewer", "reviews", accept)
    hub("publisher", "releases", release(vid))
    core.init()
    assert hub("reader", "catalog")["items"][0]["resources"] == []
    assert not hub("reader", "search", dict(query="visiblemarker"))["items"]
    assert not resolve(hub, "page-check", namespace)["facets"][0]["skills"][0][
        "allowed_resources"
    ]


def test_grant_revocation_and_gap_isolation(hub):
    a, b = publish(hub)
    initial = resolve(hub, "page-check", "writing")
    target = dict(task_id="case", facet_id="p", manifest_id=initial["manifest_id"])
    ref = initial["facets"][0]["skills"][0]
    request = dict(**target, agent_id="worker", skill_refs=[ref])
    hub(
        "manager",
        "grants",
        dict(
            request,
            skill_refs=[dict(ref, allowed_resources=["references/internal.txt"])],
        ),
        403,
    )
    hub("manager", "grants", request)
    load = dict(**target, skill_id=ref["skill_id"], revision=ref["revision"])
    for actor in ("manager", "worker"):
        hub(
            actor,
            "resources/read",
            dict(load, logical_path="references/internal.txt"),
            404,
        )
        hub(actor, "resources/read", dict(load, logical_path="references/public.txt"))
    gap = dict(
        query(),
        project_id="project-123",
        namespace="web",
        parent_manifest_id=initial["manifest_id"],
        failure_code="missing",
        facets=[dict(id="p", goal="web/page-check")],
    )
    hub("worker", "resolve", gap, 403)
    hub("publisher", "releases", release(a, 2, "revoke"))
    hub("worker", "load", load, 410)
    hub("manager", "load", load, 410)
    hub("reader", "browse", dict(version_id=a), 404)
    assert [
        x["version_id"]
        for x in hub("reader", "search", dict(query="visiblemarker"))["items"]
    ] == [b]


def test_index_semantic_does_not_persist(hub):
    a, b = publish(hub)
    hub("reader", "index", dict(all_pending=True), 403)
    hub("manager", "index", dict(namespace="web", version_ids=[a]), 404)
    out = hub("manager", "index", dict(namespace="writing", all_pending=True))
    for _ in range(out["jobs"]):
        job = claim(hub)
        assert "hiddenmarker" not in str(job["input"])
        hub("embed", "jobs/complete", dict(answer(job), result=vectors(job)))
    assert (
        hub("manager", "index?namespace=writing")["items"][0]["index_status"] == "ready"
    )
    assert (
        hub("manager", "index?namespace=web")["items"][0]["index_status"] == "pending"
    )

    def counts():
        with core.db(readonly=True) as c:
            return [
                c.execute("SELECT count(*) FROM " + table).fetchone()[0]
                for table in (
                    "jobs",
                    "queries",
                    "grants",
                    "manifests",
                    "events",
                    "decisions",
                    "vectors",
                    "versions",
                )
            ]

    before = counts()
    with ThreadPoolExecutor() as pool:
        future = pool.submit(
            hub, "reader", "search", dict(query="unseenphrase", semantic=True)
        )
        job = claim(hub)
        assert job["input"] == dict(purpose="query", texts=["unseenphrase"])
        done = dict(answer(job), result=vectors(job))
        hub("decide", "jobs/complete", done, 409)
        hub("embed", "jobs/complete", done)
        out = future.result()
    assert out["mode"] == "hybrid" and out["degraded_reasons"] == ["index_incomplete"]
    assert [i["version_id"] for i in out["items"]] == [a]
    assert counts() == before and not jobs._read_queries
    degraded = hub(
        "reader", "search", dict(namespace="web", query="visiblemarker", semantic=True)
    )
    assert degraded["degraded_reasons"] == ["index_pending"]
    assert [i["version_id"] for i in degraded["items"]] == [b]
    assert hub("manager", "index", dict(namespace="writing", version_ids=[a]))["jobs"]
    assert hub("reader", "search", dict(query="visiblemarker", namespace="writing"))[
        "items"
    ]
    with core.db() as c:
        assert c.execute("SELECT 1 FROM snapshots WHERE vid=?", (a,)).fetchone()


def test_v17_legacy_permissions_and_recovery(hub, tmp_path):
    v = active(hub)
    with core.db() as c:
        c.execute("DROP TABLE resource_policy")
    old = tmp_path / "old.db"
    maintenance.snapshot(core.path(), old)
    core.init()
    core.init()
    assert len(hub("reader", "catalog")["items"][0]["resources"]) == 2
    latest = tmp_path / "latest.db"
    maintenance.snapshot(core.path(), latest)
    dest = tmp_path / "restored.db"
    maintenance.recover(old, latest, dest)
    with closing(sqlite3.connect(dest)) as c:
        assert (
            c.execute("SELECT status FROM versions WHERE id=?", (v,)).fetchone()[0]
            == "active"
        )
    hub("reviewer", "reviews", dict(review(v), action="return"))
    hub("reviewer", "reviews", dict(review(v), public_resources=[]))
    hub("publisher", "releases", release(v, hub("publisher", "catalog")["generation"]))
    assert not hub("reader", "catalog")["items"][0]["resources"]
    latest2 = tmp_path / "latest2.db"
    maintenance.snapshot(core.path(), latest2)
    changed = tmp_path / "older-policy.db"
    maintenance.recover(old, latest2, changed)
    with closing(sqlite3.connect(changed)) as c:
        assert (
            c.execute("SELECT status FROM versions WHERE id=?", (v,)).fetchone()[0]
            == "returned"
        )


def test_ticket_replacement_expiry_and_inventory(hub):
    hub(None, "pair/ticket", {}, 401)
    hub("worker", "pair/ticket", {}, 403)
    hub("reader", "pending", status=403)
    hub(None, "pending", status=401)
    pending = hub("manager", "pending")
    assert pending["total"] == len(pending["items"]) and all(
        i["status"] == "pending_review" for i in pending["items"]
    )
    assert not hub("reader", "catalog")["items"]
    ticket = hub("reader", "pair/ticket", {})
    assert ticket["actor"] == "reader" and len(ticket["ticket"]) == 43
    redeem = dict(ticket=ticket["ticket"])
    hub(None, "pair/redeem", redeem, 403, headers={"Origin": "http://invalid.local"})
    hub(None, "pair/redeem", redeem)
    assert hub(None, "session")["actor"] == "reader"
    hub(None, "pair/redeem", redeem, 409)
    hub(None, "pair/ticket", {}, 403)
    hub(None, "pair/start", dict(role="reader"))
    next_ticket = hub("manager", "pair/ticket", {})
    hub(None, "pair/redeem", dict(ticket=next_ticket["ticket"]))
    assert len(main.sessions) == 1 and not main.pending
    assert hub(None, "session")["actor"] == "manager"
    hub(None, "pair/logout", {})
    hub(None, "session", status=401)
    expired = hub("reader", "pair/ticket", {})
    main.tickets[core.sha(expired["ticket"].encode())]["until"] = 0
    hub(None, "pair/redeem", dict(ticket=expired["ticket"]), 409)


def test_invalid_filter_and_query(hub):
    for namespace in ["", "../other", "a/b", "X", "_bad", "x" * 33]:
        hub("reader", "search", dict(query="test", namespace=namespace), 422)
        hub("reader", "catalog?namespace=" + namespace, status=422)
    for query_text in ["", "   ", "\x00", "x" * 1025]:
        hub("reader", "search", dict(query=query_text), 422)
    hub("reader", "resolve", query(), 403)
    hub("reader", "search", dict(query="x", grant=True), 422)
    hub("worker", "search", dict(query="x"), 403)


def test_no_match_empty_category_and_literal_lookups(hub):
    a = stage("guide", desc="驗收文字的校對規則 for spelling")
    approve(hub, a)
    hub("publisher", "releases", release(a))
    for text in (
        "把餐廳的菜單換成西班牙文",
        "Reserve a clinic appointment for tomorrow",
    ):
        assert not hub("reader", "search", dict(query=text))["items"]
    empty = hub(
        "reader", "search", dict(namespace="other", query="spelling", semantic=True)
    )
    assert empty["total"] == 0 and empty["degraded_reasons"] == []
    for text in (
        "校",
        "spelling",
        "page-check",
        "guide/page-check",
        "校對規則",
        "visiblemarker",
    ):
        result = hub("reader", "search", dict(query=text))
        assert [r["version_id"] for r in result["items"]] == [a]


def test_embedding_floor_and_current_index_audit(hub, monkeypatch):
    a, b = publish(hub)

    def audit_counts():
        return {
            row["namespace"]: row
            for row in hub("auditor", "audit")["by_namespace_index"]
        }

    assert audit_counts()["writing"] == dict(
        namespace="writing", pending=1, ready=0, running=0, failed=0
    )
    work = hub("manager", "index", dict(version_ids=[a]))
    assert audit_counts()["writing"]["running"] == 1
    for _ in range(work["jobs"]):
        job = claim(hub)
        hub("embed", "jobs/complete", dict(answer(job), result=vectors(job)))
    assert audit_counts()["writing"]["ready"] == 1
    assert audit_counts()["web"]["pending"] == 1
    for score, expected in ((0.60, 0), (0.64, 0), (0.66, 1), (0.75, 1)):
        vec = [score, (1 - score**2) ** 0.5] + [0.0] * 766
        monkeypatch.setattr(jobs, "ephemeral_query", lambda *_: vec)
        out = hub("reader", "search", dict(query="unseenphrases", semantic=True))
        assert out["total"] == expected
        assert out["mode"] == "hybrid"
    hub("publisher", "releases", release(b, 2, "revoke"))
    assert list(audit_counts()) == ["writing"]
    assert audit_counts()["writing"]["ready"] == 1
