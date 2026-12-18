"""Reviewed, hash-pinned waivers for content-rule false positives.

The scanner and its patterns are unchanged. A waiver is one reviewer-signed
record for one exact file: the importer can use it, but never create it.
It admits nothing unless the uploaded bytes hash to the recorded SHA-256 and
the recorded matches equal every match of both rules (see pack.covers).
"""

import json
import time
from typing import Literal

from fastapi import APIRouter, Request
from pydantic import Field

from server.core import NAMESPACE, Name, Reason, Strict, check, db, require

from .pack import ATTACK, SECRET, canonical, sha

router = APIRouter(prefix="/v1")
WAIVER_NOTE = "經審核豁免收錄"
HEX = r"^[a-f0-9]{64}$"


class Match(Strict):
    rule: Literal["ATTACK", "SECRET"]
    start: int = Field(ge=0)
    end: int = Field(ge=1)
    line: int = Field(ge=1)
    description: Reason


class Waiver(Strict):
    skill_id: str = Field(pattern=f"^{NAMESPACE}/[a-z0-9_-]{{1,64}}$")
    path: Literal["SKILL.md"]
    sha256: str = Field(pattern=HEX)
    rules: list[Literal["ATTACK", "SECRET"]] = Field(min_length=1, max_length=2)
    match_count: int = Field(ge=1, le=500)
    matches: list[Match] = Field(min_length=1, max_length=500)
    verdict: Literal["false_positive"]
    reason: Reason
    approval: Reason


class Revoke(Strict):
    waiver_id: str = Field(pattern=HEX)
    reason: Reason


def record(p):
    """The signed content. Its SHA-256 is the waiver id."""
    w = p.model_dump()
    order = [(m["rule"], m["start"]) for m in w["matches"]]
    check(
        w["rules"] == sorted({m["rule"] for m in w["matches"]})
        and w["match_count"] == len(w["matches"])
        and all(m["end"] > m["start"] for m in w["matches"])
        and order == sorted(order, key=lambda x: (x[0] != "ATTACK", x[1]))
        and len(set(order)) == len(order),
        422,
        "waiver_matches",
    )
    text = canonical(w)
    # Descriptions are masked: the record itself must not trip either rule.
    check(
        not SECRET.search(text) and not ATTACK.search(text.decode()),
        422,
        "waiver_unmasked",
    )
    return w, sha(text)


def active(c, namespace):
    """Live waivers for one namespace, as pack.inspect_pack expects them."""
    rows = c.execute(
        "SELECT id,record,actor FROM waivers WHERE namespace=? AND revoked IS NULL",
        (namespace,),
    ).fetchall()
    return [dict(json.loads(r["record"]), id=r["id"], actor=r["actor"]) for r in rows]


def uses(c, vid):
    return [
        r[0]
        for r in c.execute(
            "SELECT waiver_id FROM waiver_uses WHERE vid=? ORDER BY waiver_id", (vid,)
        )
    ]


def still_valid(c, ids):
    return all(
        c.execute(
            "SELECT 1 FROM waivers WHERE id=? AND revoked IS NULL", (i,)
        ).fetchone()
        for i in ids
    )


@router.post("/waivers")
def create(r: Request, p: Waiver):
    actor = require(r, "reviewer")
    w, wid = record(p)
    with db() as c:
        old = c.execute("SELECT revoked FROM waivers WHERE id=?", (wid,)).fetchone()
        if old:
            check(old["revoked"] is None, 409, "waiver_revoked")
            return {"waiver_id": wid, "status": "active", "created": False}
        check(
            not c.execute(
                "SELECT 1 FROM waivers WHERE skill_id=? AND path=? AND sha256=? AND revoked IS NULL",
                (w["skill_id"], w["path"], w["sha256"]),
            ).fetchone(),
            409,
            "waiver_exists",
        )
        c.execute(
            "INSERT INTO waivers VALUES(?,?,?,?,?,?,?,?,NULL,NULL,NULL)",
            (
                wid,
                w["skill_id"].split("/")[0],
                w["skill_id"],
                w["path"],
                w["sha256"],
                canonical(w).decode(),
                actor,
                time.time(),
            ),
        )
        return {"waiver_id": wid, "status": "active", "created": True}


@router.post("/waivers/revoke")
def revoke(r: Request, p: Revoke):
    actor = require(r, "reviewer")
    with db() as c:
        row = c.execute(
            "SELECT revoked FROM waivers WHERE id=?", (p.waiver_id,)
        ).fetchone()
        check(row, 404, "missing")
        if row["revoked"] is None:
            c.execute(
                "UPDATE waivers SET revoked=?,revoked_by=?,revoke_reason=? WHERE id=?",
                (time.time(), actor, p.reason, p.waiver_id),
            )
        return {"waiver_id": p.waiver_id, "status": "revoked"}


@router.get("/waivers")
def listing(r: Request, skill_id: Name | None = None):
    require(r, "reviewer", "auditor")
    with db(readonly=True) as c:
        rows = c.execute(
            "SELECT * FROM waivers WHERE ?1 IS NULL OR skill_id=?1 ORDER BY created,id",
            (skill_id,),
        ).fetchall()
        return {
            "items": [
                {
                    "waiver_id": w["id"],
                    "record": json.loads(w["record"]),
                    "actor": w["actor"],
                    "created": w["created"],
                    "status": "active" if w["revoked"] is None else "revoked",
                    "revoked": w["revoked"],
                    "revoked_by": w["revoked_by"],
                    "revoke_reason": w["revoke_reason"],
                    "uses": [
                        dict(u)
                        for u in c.execute(
                            "SELECT vid,import_id,path,actor,created FROM waiver_uses WHERE waiver_id=? ORDER BY created",
                            (w["id"],),
                        )
                    ],
                }
                for w in rows
            ]
        }
