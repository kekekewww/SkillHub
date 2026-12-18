"""Audit contract, with HTTP in process and test-local SQLite only."""

import json
from types import SimpleNamespace

from test_hub import env as _env, active, query, release, review, seed
from server import core, govern

hub_client = _env
DAY = 86400


def test_audit_version_and_rights(hub_client):
    api = hub_client
    live = active(api)
    other = seed(extra="second")
    api("reviewer", "reviews", dict(review(other), action="return"))
    revision = "a" * 40
    with core.db() as c:
        c.execute(
            "UPDATE versions SET provenance=? WHERE id=?",
            (
                json.dumps(
                    dict(
                        pack_version="1.0.1",
                        source_id="study",
                        revision=revision,
                        status="pending_review",
                        note="not-for-output",
                    )
                ),
                live,
            ),
        )
    result = api("auditor", "audit")
    by_id = {x["version_id"]: x for x in result["sources"]}
    a, b = by_id[live], by_id[other]
    assert a["skill_id"] == b["skill_id"] and a["revision"] != b["revision"]
    assert a["status"] == "active" and a["rights_evidence"] == "approved-1"
    assert a["source_status"] == "pending_review" and a["upstream_revision"] == revision
    assert a["pack_version"] == "1.0.1" and a["created"] <= result["as_of"]
    assert b["status"] == "returned" and not b["rights_evidence"]
    assert b["pack_version"] is None and b["upstream_revision"] is None
    assert a["attachment_count"] == b["attachment_count"] == 2
    assert "not-for-output" not in json.dumps(result)
    assert result["revocations"] == []
    api("publisher", "releases", release(live, 2, "revoke"))
    result = api("auditor", "audit")
    assert [x["version_id"] for x in result["sources"]] == [other]
    (revoked,) = result["revocations"]
    assert revoked["version_id"] == live and revoked["revoked_at"] >= a["created"]
    for role in (
        "reader",
        "manager",
        "worker",
        "importer",
        "report",
        "publisher",
        "reviewer",
        "embed",
        "decide",
    ):
        api(role, "audit", status=403)


def test_audit_windows(hub_client, monkeypatch):
    api = hub_client
    live = active(api)
    pending = seed(extra="pending")
    now = 2_000_000_000
    monkeypatch.setattr(govern, "time", SimpleNamespace(time=lambda: now))
    api("manager", "index", dict(all_pending=True))
    mid = api("manager", "resolve", dict(query(), variant="A"))["manifest_id"]
    with core.db() as c:
        c.execute("UPDATE jobs SET created=?", (now - 100 * DAY,))
        c.execute("UPDATE queries SET issued=? WHERE mid=?", (now - 7 * DAY, mid))
        for vid, days in [(live, 90), (pending, 14)]:
            c.execute(
                "UPDATE versions SET created=? WHERE id=?", (now - days * DAY, vid)
            )
    result = api("auditor", "audit")
    assert not result["aging"] and not result["unused"]
    assert result["reported_outcomes"]["failure_share"] is None
    assert result["reported_outcomes"]["denominator"] == 0
    assert result["jobs"] and result["gaps"]
    assert (
        result["windows"]["events"]
        == result["windows"]["gaps"]
        == dict(days=7, from_inclusive=now - 7 * DAY, until_exclusive=now)
    )
    with core.db() as c:
        c.execute("UPDATE versions SET created=created-1")
        c.execute("UPDATE queries SET issued=issued-1")
        for n, (kind, age) in enumerate(
            [
                ("failed", 7 * DAY),
                ("used", 1),
                ("used", 2),
                ("loaded", 1),
                ("helpful", 1),
                ("failed", 7 * DAY + 1),
                ("failed", 0),
            ]
        ):
            c.execute(
                "INSERT INTO events VALUES(?,?,?,?,?,?,?,?)",
                (
                    str(n),
                    "report",
                    "hash",
                    kind,
                    live,
                    "not-for-output",
                    None,
                    now - age,
                ),
            )
    result = api("auditor", "audit")
    summary = result["reported_outcomes"]
    assert (summary["used"], summary["failed"], summary["denominator"]) == (2, 1, 3)
    assert summary["failure_share"] == 1 / 3 and summary["production_tasks"] is None
    assert not result["gaps"] and result["aging"] and not result["unused"]
    assert "not-for-output" not in json.dumps(result)
    with core.db() as c:
        c.execute("UPDATE events SET created=? WHERE event='used'", (now - 91 * DAY,))
    assert api("auditor", "audit")["unused"]
