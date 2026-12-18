"""Two-pass authenticated import. Only committed imports persist."""

import hmac
import json
import re
import secrets
import time

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile

from . import waivers
from .pack import MB, canonical, inspect_pack, sha

router = APIRouter()
router.include_router(waivers.router)
POLICY = "skillhub-1.8-1"
SIGN = secrets.token_bytes(32)
TTL = 600


def token(material, stamp):
    return (
        stamp
        + "."
        + hmac.digest(SIGN, canonical([POLICY, material, stamp]), "sha256").hex()
    )


def init(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS imports(
        id TEXT PRIMARY KEY,actor TEXT,operation TEXT,fingerprint TEXT,result TEXT,
        source_id TEXT,input_hash TEXT,manifest_hash TEXT,exclusions TEXT,created INT,source_card TEXT,mapping TEXT,
        UNIQUE(actor,operation))""")


def ingest(actor, filename, data, params, key):
    from server.core import db, fail, stage, NAMESPACE

    namespace = params.get("namespace", "blender")
    if not re.fullmatch(NAMESPACE, namespace):
        fail(422, "namespace")
    now = int(time.time())
    confirmation = params.pop("confirm", "")
    material = [actor, namespace, filename, sha(data), params]
    fingerprint = sha(canonical([material, confirmation]))
    if confirmation:
        if not re.fullmatch("[A-Za-z0-9_.:-]{1,128}", key):
            fail(422, "idempotency_key")
        if not re.fullmatch(r"[0-9]{10}-[0-9a-f]{32}\.[0-9a-f]{64}", confirmation):
            fail(409, "preview_invalid")
        stamp = confirmation.split(".")[0]
        # Committed responses are replayable across process restarts.
        with db() as conn:
            init(conn)
            prior = conn.execute(
                "SELECT fingerprint,result FROM imports WHERE actor=? AND operation=?",
                (actor, key),
            ).fetchone()
            if prior:
                if prior["fingerprint"] != fingerprint:
                    fail(409, "changed_parameters")
                return json.loads(prior["result"])
        if (
            not hmac.compare_digest(confirmation, token(material, stamp))
            or not now <= int(stamp[:10]) <= now + TTL
        ):
            fail(409, "preview_expired")
    with db(readonly=True) as conn:
        # Reviewer-created only; a waiver never comes from the upload itself.
        signed = [w for w in waivers.active(conn, namespace) if w["actor"] != actor]
    try:
        report, files, card, excluded = inspect_pack(
            filename,
            data,
            **{k: params.get(k, "") for k in ("manifest", "provenance", "exclusions")},
            waivers=signed,
            namespace=namespace,
        )
    except ValueError as ex:
        return JSONResponse(
            {"code": "invalid_pack", "message": str(ex)[:140], "retryable": False}, 422
        )
    if report.get("waived") and waivers.WAIVER_NOTE not in str(card.get("rights")):
        report["errors"].append(
            "豁免收錄須在來源卡授權欄註明「" + waivers.WAIVER_NOTE + "」"
        )
    valid = not any(report[k] for k in ("errors", "risks", "unassigned"))
    with db() as conn:
        if not confirmation:
            for item in report["skills"]:
                versions = conn.execute(
                    "SELECT revision,status FROM versions WHERE skill_id=? ORDER BY rowid DESC LIMIT 25",
                    (namespace + "/" + item["name"],),
                ).fetchall()
                item["existing"] = [dict(v) for v in versions]
                item["result"] = (
                    "unchanged"
                    if any(v["revision"] == item["revision"] for v in versions)
                    else "changed"
                    if versions
                    else "new"
                )
            exp = int(time.time()) + TTL
            return dict(
                **report,
                mode="preview",
                preview_id=token(material, str(exp) + "-" + secrets.token_hex(16)),
                expires_at=exp,
                can_stage=valid,
                namespace=namespace,
            )
        if not valid:
            fail(422, "blocked_pack")
        init(conn)
        prior = conn.execute(
            "SELECT fingerprint,result FROM imports WHERE actor=? AND operation=?",
            (actor, key),
        ).fetchone()
        if prior:
            if prior["fingerprint"] != fingerprint:
                fail(409, "changed_parameters")
            return json.loads(prior["result"])
        if int(time.time()) > int(stamp[:10]):
            fail(409, "preview_expired")
        waived = report.get("waived", [])
        # A waiver revoked after inspection must not admit anything.
        if not waivers.still_valid(conn, {w["waiver_id"] for w in waived}):
            fail(409, "waiver_revoked")
        iid = "imp-" + secrets.token_hex(16)
        versions = []
        for item in report["skills"]:
            refs = item["files"]
            vid = stage(
                conn,
                actor,
                iid,
                namespace + "/" + item["name"],
                item["revision"],
                {r["path"]: files[r["source"]] for r in refs},
                card,
                roles={r["path"]: r["role"] for r in refs},
            )
            versions.append(vid)
            for w in waived:
                if w["skill"] == item["name"]:
                    conn.execute(
                        "INSERT OR IGNORE INTO waiver_uses VALUES(?,?,?,?,?,?)",
                        (vid, w["waiver_id"], iid, w["path"], actor, now),
                    )
        result = {
            "mode": "staging",
            "namespace": namespace,
            "import_id": iid,
            "version_ids": versions,
            "input_hash": report["input_hash"],
            "manifest_hash": report["manifest_hash"],
        }
        if waived:
            result["waived"] = waived
        conn.execute(
            "INSERT INTO imports VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                iid,
                actor,
                key,
                fingerprint,
                json.dumps(result),
                card["source_id"],
                report["input_hash"],
                report["manifest_hash"],
                json.dumps(excluded),
                now,
                json.dumps(card),
                json.dumps(report["manifest"]),
            ),
        )
        return result


@router.post("/v1/imports")
async def upload(request: Request):
    from server.core import fail

    actor = request.state.actor
    if actor != "importer":
        fail(403, "importer_only")
    async with request.form(max_files=1, max_fields=6, max_part_size=262144) as form:
        if len(form) != len(form.multi_items()) or set(form) - {
            "file",
            "namespace",
            "manifest",
            "exclusions",
            "provenance",
            "confirm",
        }:
            fail(422, "import_fields")
        file = form.get("file")
        params = {k: v for k, v in form.items() if k != "file"}
        if not isinstance(file, UploadFile) or any(
            not isinstance(v, str) for v in params.values()
        ):
            fail(422, "missing_file")
        data = await file.read(32 * MB + 1)
        if len(data) > 32 * MB:
            fail(413, "upload_too_large")
        return await run_in_threadpool(
            ingest,
            actor,
            file.filename or "",
            data,
            params,
            request.headers.get("Idempotency-Key", ""),
        )


@router.get("/v1/imports/{iid}")
def status(request: Request, iid: str):
    from server.core import db, fail

    actor = request.state.actor
    if actor not in ("reviewer", "importer"):
        fail(403, "import_role")
    with db() as conn:
        init(conn)
        row = conn.execute(
            "SELECT actor,result FROM imports WHERE id=?", (iid,)
        ).fetchone()
        if not row or actor not in ("reviewer", row["actor"]):
            fail(404, "not_found")
        result = json.loads(row["result"])
        result["items"] = []
        for v in result["version_ids"]:
            item = dict(
                conn.execute(
                    "SELECT id,skill_id,revision,status FROM versions WHERE id=?", (v,)
                ).fetchone()
            )
            from server.jobs import progress

            item.update(progress(conn, v))
            item["jobs"] = {
                r[0]: r[1]
                for r in conn.execute(
                    "SELECT state,count(*) FROM jobs JOIN maps ON job=id WHERE vid=? GROUP BY state",
                    (v,),
                )
            }
            result["items"].append(item)
        return result
