import json, time, re
from typing import Literal
from fastapi import Request, APIRouter
from pydantic import Field
from .core import (
    Strict,
    Name,
    Reason,
    Namespace,
    namespace_of,
    visible_paths,
    require,
    check,
    version,
    db,
    gen,
    bump,
    js,
    digest,
    paths,
    read,
    sha,
)
from .jobs import progress
from .ingest.waivers import WAIVER_NOTE, still_valid, uses

router = APIRouter(prefix="/v1")


def words(text):
    for run in re.findall(
        r"[a-z0-9_]+(?:[.][a-z0-9]+)*|[\u3400-\u9fff]+", text.lower()
    ):
        if run[0].isascii():
            yield run[:80]
            if "." in run:
                yield run.replace(".", "")[:80]
        else:
            yield from (run[i : i + 2] for i in range(len(run) - 1))
            yield from run


def lexical(c, v):
    vid = v["id"]
    c.execute("DELETE FROM terms WHERE vid=?", (vid,))
    c.execute("DELETE FROM chunks WHERE vid=?", (vid,))

    def add(path, offset, text):
        h = digest(text)
        c.execute("INSERT INTO chunks VALUES(?,?,?,?,?)", (vid, path, offset, h, text))
        c.execute(
            "INSERT INTO terms VALUES(?,?,?,?,?)",
            (vid, path, offset, h, " ".join(words(text))),
        )

    add("@card", 0, v["skill_id"] + " " + v["description"])
    readable = {"SKILL.md", *visible_paths(c, vid)}
    for name, data, h in c.execute(
        "SELECT path,data,hash FROM resources JOIN blobs USING(hash) WHERE version_id=?",
        (vid,),
    ):
        if name not in readable:
            continue
        check(sha(data) == h, 503, "integrity")
        if not name.lower().endswith((".md", ".txt", ".csv", ".json", ".yaml", ".yml")):
            continue
        try:
            body = data.decode()
        except UnicodeError:
            continue
        for offset in range(0, len(body), 800):
            check(offset < 4000000, 413, "index_limit")
            if body[offset : offset + 900].strip():
                add(name, offset, body[offset : offset + 900])
    c.execute("UPDATE index_queue SET state='lexical' WHERE vid=?", (vid,))


class Review(Strict):
    version_id: Name
    action: Literal["accept", "return", "reverify"]
    evidence: list[Name] = Field(min_length=1, max_length=32)
    reason: Reason
    rights_evidence: Name | None = None
    rights_scope: Reason | None = None
    public_resources: list[str] | None = Field(None, max_length=1000)


@router.post("/reviews")
def review(r: Request, p: Review):
    actor = require(r, "reviewer")
    with db() as c:
        v = version(c, p.version_id)
        check(actor != v["creator"], 403, "self_review")
        status = v["status"]
        check(status != "revoked", 409, "revoked")
        if p.action == "accept":
            check(status in ["staging", "returned"], 409, "state")
            check(p.rights_evidence, 422, "rights_pending")
            check(p.rights_scope, 422, "rights_scope")
            waived = uses(c, v["id"])
            if waived:
                # Admitted under a waiver: the reviewer names each one and the
                # published rights note says so.
                check(still_valid(c, waived), 409, "waiver_revoked")
                check(
                    {"waiver:" + w for w in waived} <= set(p.evidence),
                    422,
                    "waiver_evidence",
                )
                check(WAIVER_NOTE in p.rights_scope, 422, "waiver_note")
            attachments = paths(c, v["id"])
            published = p.public_resources or []
            check(
                len(set(published)) == len(published)
                and set(published) <= set(attachments),
                422,
                "invalid_resources",
            )
            c.execute(
                "INSERT OR REPLACE INTO resource_policy VALUES(?,?)",
                (v["id"], js(sorted(published))),
            )
            c.execute(
                "INSERT OR REPLACE INTO rights VALUES(?,?,?)",
                (
                    v["id"],
                    p.rights_evidence,
                    p.rights_scope,
                ),
            )
            status = "validated"
        elif p.action == "return":
            if status == "active":
                bump(c)
            c.execute("DELETE FROM rights WHERE vid=?", (v["id"],))
            c.execute("DELETE FROM resource_policy WHERE vid=?", (v["id"],))
            c.execute("DELETE FROM snapshots WHERE vid=?", (v["id"],))
            c.execute("DELETE FROM terms WHERE vid=?", (v["id"],))
            c.execute("DELETE FROM chunks WHERE vid=?", (v["id"],))
            status = "returned"
        else:
            check(status in ["active", "validated", "deprecated"], 409, "state")
        c.execute(
            "INSERT INTO reviews VALUES(?,?,?,?,?,?)",
            (
                v["id"],
                actor,
                p.action,
                js(p.evidence + ([p.rights_evidence] if p.rights_evidence else [])),
                p.reason,
                time.time(),
            ),
        )
        c.execute("UPDATE versions SET status=? WHERE id=?", (status, v["id"]))
        return dict(version_id=v["id"], status=status, generation=gen(c))


class Release(Strict):
    version_ids: list[Name] = Field(min_length=1, max_length=128)
    action: Literal["activate", "rollback", "deprecate", "revoke"]
    expected_generation: int
    reason: Reason
    idempotency_key: Name


@router.post("/releases")
def release(r: Request, p: Release):
    actor = require(r, "publisher")
    with db() as c:
        h = digest(p.model_dump())
        old = c.execute(
            "SELECT * FROM releases WHERE key=?", (p.idempotency_key,)
        ).fetchone()
        if old:
            check(h == old["hash"], 409, "replay")
            return dict(generation=old["generation"])
        check(p.expected_generation == gen(c), 409, "generation")
        check(len(set(p.version_ids)) == len(p.version_ids))
        names = set()
        for id in p.version_ids:
            v = version(c, id)
            check(v["status"] != "revoked", 409, "revoked")
            if p.action in ("activate", "rollback"):
                check(
                    v["status"]
                    == ("validated" if p.action == "activate" else "deprecated"),
                    409,
                    "state",
                )
                check(v["skill_id"] not in names)
                check(
                    c.execute("SELECT 1 FROM rights WHERE vid=?", (id,)).fetchone(),
                    409,
                    "missing_rights",
                )
                check(
                    c.execute(
                        "SELECT 1 FROM resource_policy WHERE vid=?", (id,)
                    ).fetchone(),
                    409,
                    "missing_resource_policy",
                )
                check(still_valid(c, uses(c, id)), 409, "waiver_revoked")
                names.add(v["skill_id"])
                c.execute(
                    "UPDATE versions SET status='deprecated' WHERE skill_id=? AND status='active'",
                    (v["skill_id"],),
                )
                status = "active"
                lexical(c, v)
            elif p.action == "deprecate":
                check(v["status"] == "active", 409, "state")
                status = "deprecated"
            else:
                status = "revoked"
            c.execute("UPDATE versions SET status=? WHERE id=?", (status, id))
        generation = bump(c)
        c.execute(
            "INSERT INTO releases VALUES(?,?,?,?,?,?,?,?)",
            (
                p.idempotency_key,
                h,
                actor,
                p.action,
                js(p.version_ids),
                p.reason,
                generation,
                time.time(),
            ),
        )
        return dict(generation=generation)


@router.get("/catalog")
def catalog(r: Request, namespace: Namespace | None = None):
    role = require(
        r, "manager", "reader", "reviewer", "publisher", "auditor", "importer"
    )
    with db(readonly=True) as c:
        items = []
        namespaces = set()
        for v in c.execute("SELECT * FROM versions ORDER BY created DESC"):
            if v["status"] != "active" and role in ("manager", "reader"):
                continue
            category = namespace_of(v["skill_id"])
            namespaces.add(category)
            if namespace is not None and category != namespace:
                continue
            id = v["id"]
            reviews = c.execute(
                "SELECT evidence FROM reviews WHERE version_id=? ORDER BY rowid DESC LIMIT 1",
                (id,),
            ).fetchone()
            provenance = json.loads(v["provenance"])
            rights = c.execute(
                "SELECT rights_evidence,rights_scope FROM rights WHERE vid=?", (id,)
            ).fetchone()
            shown = {
                k: provenance.get(k)
                for k in ("source_id", "status", "credit", "rights", "revision")
            }
            if waived := uses(c, id):
                # From the Hub's own record, never from the uploaded card.
                shown["admission_waivers"] = waived
            items.append(
                dict(
                    namespace=category,
                    source_status=provenance.get("status"),
                    rights_evidence=rights[0] if rights else None,
                    rights_scope=rights[1] if rights else None,
                    version_id=id,
                    skill_id=v["skill_id"],
                    revision=v["revision"],
                    status=v["status"],
                    creator=v["creator"],
                    description=v["description"] if v["status"] != "revoked" else "",
                    resources=[]
                    if v["status"] == "revoked"
                    else (
                        paths(c, id)
                        if role in ("reviewer", "importer", "auditor")
                        else visible_paths(c, id)
                    ),
                    public_resources=visible_paths(c, id)
                    if v["status"] != "revoked"
                    else [],
                    index_status=progress(c, id)["index_status"],
                    evidence=json.loads(reviews[0]) if reviews else [],
                    usage=c.execute(
                        "SELECT COUNT(*) FROM events WHERE vid=?", (id,)
                    ).fetchone()[0],
                    provenance=shown,
                )
            )
        return dict(
            actor=role, generation=gen(c), namespaces=sorted(namespaces), items=items
        )


class Page(Strict):
    logical_path: str = Field("SKILL.md", min_length=1, max_length=1024)
    offset: int = Field(0, ge=0)
    byte_limit: int = Field(16384, ge=4, le=65536)


class Browse(Page):
    version_id: Name


@router.post("/browse")
def browse(r: Request, p: Browse):
    actor = require(r, "reader", "reviewer", "manager")
    with db(readonly=True) as c:
        v = version(c, p.version_id)
        check(
            v["status"] == "active"
            or (actor == "reviewer" and v["status"] != "revoked"),
            404,
            "missing",
        )
        check(
            actor == "reviewer"
            or p.logical_path == "SKILL.md"
            or p.logical_path in visible_paths(c, v["id"]),
            404,
            "missing",
        )
        return read(c, v["id"], p.logical_path, p.offset, p.byte_limit)


@router.get("/audit")
def audit(r: Request):
    require(r, "auditor")
    with db(readonly=True) as c:

        def rows(q, *args):
            return [dict(x) for x in c.execute(q, args)]

        now = time.time()
        day = 86400
        start = now - 7 * day
        window = {"days": 7, "from_inclusive": start, "until_exclusive": now}
        events = rows(
            "SELECT event,code,count(*) AS n FROM events WHERE created>=? AND created<? GROUP BY event,code",
            start,
            now,
        )
        # Usage events lack task/run IDs: count reports, not unique tasks, and
        # never infer successful use from model jobs, resolves, or loads.
        used = sum(row["n"] for row in events if row["event"] == "used")
        failed = sum(row["n"] for row in events if row["event"] == "failed")
        total = used + failed
        sources = rows("""
            SELECT v.skill_id,v.id AS version_id,v.revision,v.status,v.created,
                json_extract(v.provenance,'$.pack_version') AS pack_version,
                json_extract(v.provenance,'$.source_id') AS source_id,
                json_extract(v.provenance,'$.status') AS source_status,
                json_extract(v.provenance,'$.revision') AS upstream_revision,
                (SELECT count(*) FROM resources r WHERE r.version_id=v.id
                  AND r.path!='SKILL.md') AS attachment_count,
                rights_evidence,rights_scope
            FROM versions v LEFT JOIN rights ON v.id=rights.vid
            WHERE v.status!='revoked' ORDER BY v.skill_id,v.created,v.id
        """)
        by_namespace_index = {}
        for source in sources:
            source["namespace"] = namespace_of(source["skill_id"])
            if source["status"] == "active":
                ns = source["namespace"]
                counts = by_namespace_index.setdefault(
                    ns, dict(namespace=ns, ready=0, running=0, pending=0, failed=0)
                )
                counts[progress(c, source["version_id"])["index_status"]] += 1
            source["public_attachment_count"] = len(
                visible_paths(c, source["version_id"])
            )
            # Never copy unbounded metadata, URLs, or the raw provenance object.
            for field, pattern in (
                ("pack_version", r"v?[0-9]+(?:[.][0-9]+){1,3}(?:[-+][a-zA-Z0-9.-]+)?"),
                ("upstream_revision", r"(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})"),
            ):
                value = source[field]
                if (
                    not isinstance(value, str)
                    or len(value) > 80
                    or not re.fullmatch(pattern, value)
                ):
                    source[field] = None
        return dict(
            generation=gen(c),
            as_of=now,
            time_unit="unix_seconds_utc",
            windows={"events": window, "gaps": window, "jobs": "all_retained"},
            thresholds={
                "staging_age_days_gt": 14,
                "active_version_age_days_gt": 90,
                "unused_lookback_days": 90,
                "basis": "version_created",
                "advisory_only": True,
            },
            reported_outcomes={
                "unit": "reported_events_only",
                "used": used,
                "failed": failed,
                "denominator": total,
                "denominator_basis": "used + failed",
                "failure_share": failed / total if total else None,
                "usage_share": used / total if total else None,
                "production_tasks": None,
                "experiment_separation": "unavailable",
            },
            versions=rows("SELECT status,count(*) AS n FROM versions GROUP BY status"),
            by_namespace_index=[
                by_namespace_index[k] for k in sorted(by_namespace_index)
            ],
            by_namespace=rows(
                """SELECT substr(skill_id,1,instr(skill_id,'/')-1) AS namespace,status,count(*) AS n
                   FROM versions GROUP BY namespace,status ORDER BY namespace,status"""
            ),
            aging=rows(
                "SELECT skill_id,revision FROM versions WHERE status='staging' AND created<?",
                now - 14 * day,
            ),
            unused=rows(
                "SELECT skill_id,revision FROM versions WHERE status='active' AND created<? AND NOT EXISTS(SELECT 1 FROM events WHERE vid=versions.id AND event='used' AND created>=? AND created<?)",
                now - 90 * day,
                now - 90 * day,
                now,
            ),
            events=events,
            gaps=rows(
                "SELECT json_extract(f.value,'$.id') AS facet,count(*) AS n FROM manifests JOIN queries ON mid=manifests.id,json_each(body,'$.facets') f WHERE json_extract(f.value,'$.status')='gap' AND issued>=? AND issued<? GROUP BY facet",
                start,
                now,
            ),
            duplicates=rows(
                'SELECT description,count(*) AS n FROM versions WHERE status="active" GROUP BY description HAVING count(*)>1'
            ),
            jobs=rows("SELECT kind,state,count(*) AS n FROM jobs GROUP BY kind,state"),
            sources=sources,
            revocations=rows("""
                SELECT v.skill_id,v.id AS version_id,v.revision,v.status,v.created,
                    (SELECT max(r.created) FROM releases r,json_each(r.ids) i
                     WHERE r.action='revoke' AND i.value=v.id) AS revoked_at
                FROM versions v WHERE v.status='revoked' ORDER BY v.skill_id,v.id
            """),
            manual_checks=["dependency_updates", "license_changes", "upstream_changes"],
        )
