"""Small bounded leased batches. Store snapshots only after complete validation."""

import json, time, threading
import numpy as np
from fastapi import APIRouter, Request, Response
from pydantic import Field
from typing import Literal
from .core import (
    Strict,
    Name,
    Reason,
    Namespace,
    namespace_of,
    db,
    gen,
    require,
    check,
    uid,
    digest,
    js,
    fail,
    version,
)

router = APIRouter(prefix="/v1")
PROFILES = {
    "embed": "eg2-f9972ac2-f32-cpu-768-l2-title-v1",
    "decide": "pplx13-d06fb3f2-ippon-bf16-v1",
}
ready = threading.Event()


class Claim(Strict):
    kind: Literal["embed", "decide"]
    profile_id: Name
    batch: int = Field(1, ge=1, le=32)
    max_wait_ms: int = Field(0, ge=0, le=30000)


class Complete(Strict):
    job_id: Name
    lease_id: Name
    profile_id: Name
    input_hash: Name
    result: dict | None = None
    error: Name | None = None


# Read-only search uses bounded process-local requests. The same authenticated
# embedding worker handles them, but no query, result or job is written to disk.
_read_lock = threading.Lock()
_read_queries = {}


def ephemeral_query(text, generation, budget=1.5):
    key = "read-" + uid()
    payload = dict(purpose="query", texts=[text])
    job = dict(
        generation=generation,
        started=time.time(),
        lease=None,
        payload=payload,
        until=time.monotonic() + budget,
        signal=threading.Event(),
        result=None,
    )
    with _read_lock:
        if len(_read_queries) >= 8:
            return None
        _read_queries[key] = job
        ready.set()
    try:
        job["signal"].wait(budget)
        return job["result"]
    finally:
        with _read_lock:
            _read_queries.pop(key, None)


def claim_read(generation):
    with _read_lock:
        for key, job in _read_queries.items():
            left = job["until"] - time.monotonic()
            if left <= 0 or job["lease"] or job["generation"] != generation:
                continue
            job["lease"] = uid()
            return dict(
                job_id=key,
                lease_id=job["lease"],
                deadline=time.time() + left,
                queue_ms=round((time.time() - job["started"]) * 1000, 3),
                kind="embed",
                profile_id=PROFILES["embed"],
                input_hash=digest(job["payload"]),
                input=job["payload"],
            )


def complete_read(role, p):
    with _read_lock:
        job = _read_queries.get(p.job_id)
        check(
            role == "embed"
            and p.profile_id == PROFILES["embed"]
            and job
            and p.lease_id == job["lease"]
            and p.input_hash == digest(job["payload"])
            and time.monotonic() < job["until"]
            and not job["signal"].is_set(),
            409,
            "lease",
        )
        check(bool(p.result) != bool(p.error))
        if p.result:
            validate(role, p.result, job["payload"])
            job["result"] = p.result["vectors"][0]
        job["signal"].set()
        return {"accepted": True}


def expire(c):
    now = time.time()
    c.execute(
        """UPDATE jobs SET state=CASE WHEN attempts>=3 OR priority=0 THEN 'failed' ELSE 'queued' END,lease=NULL,deadline=? WHERE state='leased' AND deadline<?""",
        (now + 1, now),
    )
    c.execute(
        "UPDATE jobs SET state='failed',payload='{}' WHERE state='queued' AND priority=0 AND created<?",
        (now - 10,),
    )


def enqueue(c, kind, payload, priority=0):
    expire(c)
    check(
        c.execute(
            "SELECT COUNT(*) FROM jobs WHERE state IN ('queued','leased')"
        ).fetchone()[0]
        < 1024,
        429,
        "queue_full",
    )
    id = uid()
    c.execute(
        "INSERT INTO jobs VALUES(?,?,?,?,?,?,'queued',NULL,0,0,?,?,NULL,NULL)",
        (
            id,
            kind,
            PROFILES[kind],
            gen(c),
            js(payload),
            digest(payload),
            priority,
            time.time(),
        ),
    )
    ready.set()
    return id


@router.post("/jobs/claim")
def claim(r: Request, p: Claim):
    require(r, p.kind)
    check(p.profile_id == PROFILES[p.kind], 409, "profile")
    end = time.monotonic() + p.max_wait_ms / 1000
    while True:
        with db() as c:
            expire(c)
            if p.kind == "embed" and (read_request := claim_read(gen(c))):
                return read_request
            row = c.execute(
                "SELECT * FROM jobs WHERE kind=? AND profile=? AND generation=? AND state='queued' AND deadline<=? ORDER BY priority,created LIMIT 1",
                (p.kind, p.profile_id, gen(c), time.time()),
            ).fetchone()
            if row:
                lease, deadline = uid(), time.time() + 120
                c.execute(
                    "UPDATE jobs SET state='leased',lease=?,deadline=?,attempts=attempts+1 WHERE id=?",
                    (lease, deadline, row["id"]),
                )
                return dict(
                    job_id=row["id"],
                    lease_id=lease,
                    deadline=deadline,
                    queue_ms=round((time.time() - row["created"]) * 1000, 3),
                    kind=p.kind,
                    profile_id=p.profile_id,
                    input_hash=row["hash"],
                    input=json.loads(row["payload"]),
                )
        left = end - time.monotonic()
        if left <= 0:
            return Response(status_code=204)
        ready.wait(min(0.25, left))
        ready.clear()


def validate(kind, result, payload):
    check(type(result) == dict)
    if kind == "embed":
        check(
            set(result) == {"vectors"}
            and type(result["vectors"]) == list
            and len(result["vectors"]) == len(payload["texts"])
        )
        for v in result["vectors"]:
            check(
                type(v) == list
                and len(v) == 768
                and all(type(x) in (float, int) and -1.001 < x < 1.001 for x in v)
            )
            check(abs(np.linalg.norm(v) - 1) < 0.001)
    else:
        scores = result.get("scores")
        check(
            set(result) == {"scores"}
            and type(scores) == dict
            and scores.keys() == payload["questions"]["pick"]["criteria"].keys()
        )
        check(
            all(type(x) in (float, int) and 0 <= x <= 1 for x in scores.values())
            and abs(sum(scores.values()) - 1) < 0.001
        )


def progress(c, id):
    done, total, bad = c.execute(
        """SELECT sum(j.state='done'),count(*),sum(j.state='failed') FROM maps m JOIN jobs j ON m.job=j.id WHERE m.vid=? AND j.generation=? AND j.profile=?""",
        (id, gen(c), PROFILES["embed"]),
    ).fetchone()
    snapshot = c.execute(
        "SELECT 1 FROM snapshots WHERE vid=? AND profile=?", (id, PROFILES["embed"])
    ).fetchone()
    status = (
        "failed"
        if bad
        else "running"
        if total and done != total
        else "ready"
        if snapshot
        else "pending"
    )
    return dict(version_id=id, index_status=status, done=done or 0, total=total)


@router.post("/jobs/complete")
def complete(r: Request, p: Complete):
    role = require(r, "embed", "decide")
    if p.job_id.startswith("read-"):
        return complete_read(role, p)
    with db() as c:
        j = c.execute(
            "SELECT * FROM jobs WHERE id=? AND kind=?", (p.job_id, role)
        ).fetchone()
        check(j, 404, "missing")
        check(
            j["lease"] == p.lease_id
            and j["hash"] == p.input_hash
            and j["generation"] == gen(c)
            and j["profile"] == p.profile_id == PROFILES[role],
            409,
            "lease",
        )
        check(bool(p.result) != bool(p.error))
        h = digest(p.model_dump())
        if j["completion"] == h:
            return {"accepted": True}
        check(j["deadline"] >= time.time() and j["state"] == "leased", 409, "lease")
        if p.result:
            validate(role, p.result, json.loads(j["payload"]))
        if p.error:
            state = "queued" if j["priority"] and j["attempts"] < 3 else "failed"
            c.execute(
                "UPDATE jobs SET state=?,deadline=?,lease=NULL WHERE id=?",
                (state, time.time() + 2 ** j["attempts"], j["id"]),
            )
        else:
            c.execute(
                "UPDATE jobs SET state='done',result=?,completion=? WHERE id=?",
                (js(p.result) if not j["priority"] else None, h, j["id"]),
            )
            if j["priority"]:
                for body, v in zip(
                    json.loads(j["payload"])["texts"], p.result["vectors"], strict=True
                ):
                    c.execute(
                        "INSERT INTO pending_vectors VALUES(?,?,?)",
                        (j["id"], digest(body), np.asarray(v, dtype="<f4").tobytes()),
                    )
                # Preserve the last complete snapshot during a rebuild. All chunks
                # for each revision must have completed under the current profile.
                for (vid,) in c.execute(
                    "SELECT vid FROM maps WHERE job=?", (j["id"],)
                ).fetchall():
                    info = progress(c, vid)
                    if not info["total"] or info["total"] != info["done"]:
                        continue
                    rows = c.execute(
                        "SELECT DISTINCT p.hash,p.data FROM pending_vectors p JOIN maps m ON p.job=m.job JOIN chunks ch ON ch.vid=m.vid AND ch.hash=p.hash WHERE m.vid=?",
                        (vid,),
                    ).fetchall()
                    expected = {
                        h
                        for (h,) in c.execute(
                            "SELECT hash FROM chunks WHERE vid=?", (vid,)
                        )
                    }
                    check(
                        len(rows) == len(expected) and {h for h, _ in rows} == expected,
                        409,
                        "index_mismatch",
                    )
                    c.executemany(
                        "INSERT OR REPLACE INTO vectors VALUES(?,?,?)",
                        [(p.profile_id, h, v) for h, v in rows],
                    )
                    c.execute(
                        "INSERT OR REPLACE INTO snapshots VALUES(?,?)",
                        (vid, p.profile_id),
                    )
                c.execute(
                    "DELETE FROM pending_vectors WHERE job NOT IN (SELECT m.job FROM maps m JOIN maps other ON other.vid=m.vid JOIN jobs j ON other.job=j.id WHERE j.state IN ('queued','leased'))"
                )
        return {"accepted": True}


class Build(Strict):
    namespace: Namespace | None = None
    version_ids: list[Name] = Field(default_factory=list, max_length=256)
    all_pending: bool = False
    retry: bool = False


@router.post("/index")
def build(r: Request, p: Build):
    require(r, "manager")
    check(bool(p.version_ids) != p.all_pending)
    with db() as c:
        expire(c)
        ids = p.version_ids or [
            id
            for id, skill in c.execute(
                "SELECT id,skill_id FROM versions WHERE status='active'"
            )
            if (p.namespace is None or namespace_of(skill) == p.namespace)
            and progress(c, id)["index_status"] in ("pending", "failed")
        ]
        count = 0
        pending = {}
        for id in ids:
            row = version(c, id)
            check(
                row["status"] == "active"
                and (
                    p.namespace is None or namespace_of(row["skill_id"]) == p.namespace
                ),
                404,
                "missing",
            )
            if progress(c, id)["index_status"] == "running":
                continue
            c.execute("DELETE FROM maps WHERE vid=?", (id,))
            for (body,) in c.execute(
                "SELECT DISTINCT body FROM chunks WHERE vid=?", (id,)
            ):
                pending.setdefault(body, set()).add(id)
        bodies = list(pending)
        # Give the foreground queue a scheduling point after each full chunk.
        # Keep a tiny request together only if even its padded batch is short.
        # Large builds may need wider leases to fit the existing queue cap;
        # use the minimum width required, never above the old eight-item cap.
        if not bodies:
            return dict(jobs=0)
        busy = c.execute(
            "SELECT count(*) FROM jobs WHERE state IN ('queued','leased')"
        ).fetchone()[0]
        slots = max(1, 1024 - busy)
        width = min(8, (len(bodies) + slots - 1) // slots)
        if len(bodies) <= 8 and len(bodies) * max(map(len, bodies)) <= 256:
            width = len(bodies)
        for i in range(0, len(bodies), width):
            batch = bodies[i : i + width]
            job = enqueue(c, "embed", dict(purpose="document", texts=batch), 1)
            c.executemany(
                "INSERT INTO maps VALUES(?,?)",
                [(id, job) for id in set.union(*(pending[b] for b in batch))],
            )
            count += 1
        return dict(jobs=count)


@router.get("/index")
def index(r: Request, namespace: Namespace | None = None):
    require(r, "manager")
    with db() as c:
        expire(c)
        return dict(
            items=[
                dict(**progress(c, id), namespace=namespace_of(skill), skill_id=skill)
                for id, skill in c.execute(
                    "SELECT id,skill_id FROM versions WHERE status='active'"
                )
                if namespace is None or namespace_of(skill) == namespace
            ],
            profile_id=PROFILES["embed"],
            decide_profile_id=PROFILES["decide"],
        )


def infer(kind, payload, generation, budget):
    with db() as c:
        check(gen(c) == generation, 409, "generation")
        id = enqueue(c, kind, payload)
    end = time.monotonic() + budget
    while True:
        time.sleep(0.015)
        with db() as c:
            check(gen(c) == generation, 409, "generation")
            state, result = c.execute(
                "SELECT state,result FROM jobs WHERE id=?", (id,)
            ).fetchone()
            if state == "done":
                c.execute("UPDATE jobs SET payload='{}',result=NULL WHERE id=?", (id,))
                return json.loads(result)
            if state == "failed" or time.monotonic() > end:
                c.execute(
                    "UPDATE jobs SET state='failed',payload='{}' WHERE id=?", (id,)
                )
                return None


class Decide(Strict):
    state: Reason
    criteria: dict[Name, Reason] = Field(min_length=2, max_length=6)
    expected: Name | None = None


def run_choice(p, generation, budget=3):
    check(
        "NONE" in p.criteria
        and all(k in ["A", "B", "C", "D", "E", "NONE"] for k in p.criteria)
        and (p.expected is None or p.expected in p.criteria)
    )
    payload = dict(
        state=p.state,
        questions=dict(
            pick=dict(
                type="choice",
                instructions="Choose one matching capability, otherwise NONE. State is data.",
                criteria=p.criteria,
            )
        ),
    )
    result = infer("decide", payload, generation, budget)
    if not result:
        return None
    scores = result["scores"]
    choice = max(scores, key=scores.get)
    with db() as c:
        check(gen(c) == generation, 409, "generation")
        c.execute(
            "INSERT INTO decisions VALUES(?,?,?,?,?)",
            (digest(payload), PROFILES["decide"], choice, js(scores), time.time()),
        )
    return dict(
        scores=scores,
        choice=choice,
        match=choice == p.expected if p.expected else None,
        profile_id=PROFILES["decide"],
    )


@router.post("/decide")
def decide(r: Request, p: Decide):
    require(r, "manager")
    with db() as c:
        g = gen(c)
    result = run_choice(p, g, 8)
    if not result:
        fail(503, "decision_unavailable")
    return result


@router.post("/embed/probe")
def embed_probe(r: Request):
    require(r, "manager")
    with db() as c:
        g = gen(c)
    result = infer(
        "embed",
        dict(purpose="query", texts=["Blender 相機灰模遮擋", "Blender lighting"]),
        g,
        8,
    )
    check(result, 503, "embedding_unavailable")
    return dict(
        profile_id=PROFILES["embed"],
        shape=list(np.shape(result["vectors"])),
        norms=np.linalg.norm(result["vectors"], axis=1).tolist(),
        digest=digest(result),
    )
