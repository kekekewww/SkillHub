"""Idle, lease replay, priority and atomic capacity checks. No external worker."""

from test_hub import env as _env, answer, claim, release, review, seed, vectors
from server import core, jobs
import pytest
import time

hub_client = _env


def prepared(api):
    vid = seed(extra="".join(f"{i:06}" for i in range(2300)))
    api("reviewer", "reviews", review(vid))
    api("publisher", "releases", release(vid))
    return vid


def test_priority_at_next_lease(hub_client):
    api = hub_client
    vid = prepared(api)
    count = api("manager", "index", dict(version_ids=[vid]))["jobs"]
    with core.db() as c:
        expected = {
            row[0]
            for row in c.execute("SELECT DISTINCT body FROM chunks WHERE vid=?", (vid,))
        }
        order = [x[0] for x in c.execute("SELECT id FROM jobs ORDER BY created,rowid")]
    assert len(expected) == count > 8
    job = claim(api)
    with core.db() as c:
        first, second = [
            jobs.enqueue(c, "embed", dict(purpose="query", texts=[word]))
            for word in ("one", "two")
        ]
    seen = set()
    for idx in range(count):
        if idx:
            job = claim(api)
        assert job["job_id"] == order[idx]
        (body,) = job["input"]["texts"]
        seen.add(body)
        reply = dict(answer(job), result=vectors(job))
        api("embed", "jobs/complete", reply)
        api("embed", "jobs/complete", reply)
        if idx == 0:
            for q in (first, second):
                query = claim(api)
                assert query["job_id"] == q
                api(
                    "embed", "jobs/complete", dict(answer(query), result=vectors(query))
                )
    assert seen == expected
    assert api("manager", "index")["items"][0]["index_status"] == "ready"


@pytest.mark.parametrize("slots", [0, 2, 8])
def test_capacity(hub_client, slots):
    api = hub_client
    vid = prepared(api)
    with core.db() as c:
        c.executemany(
            "INSERT INTO jobs (id,state,created) VALUES(?,'queued',?)",
            ((str(n), time.time()) for n in range(1024 - slots)),
        )
        n = c.execute("SELECT count(distinct body) FROM chunks").fetchone()[0]
    fits = n <= 8 * slots
    api("manager", "index", dict(version_ids=[vid]), 200 if fits else 429)
    with core.db() as c:
        count = c.execute("SELECT count(*) FROM maps").fetchone()[0]
        assert (0 < count <= slots) if fits else count == 0
        assert (
            c.execute("SELECT count(*) FROM jobs").fetchone()[0] == 1024 - slots + count
        )
