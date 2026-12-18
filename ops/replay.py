"""Run only on a newly restored rehearsal volume, never against the live service."""

import os
import tempfile
from pathlib import Path
from types import SimpleNamespace

from fastapi import HTTPException

from server import access, core, govern, maintenance


def actor(name):
    return SimpleNamespace(state=SimpleNamespace(actor=name), headers={})


def blocked(status, f, *args):
    try:
        f(*args)
    except HTTPException as e:
        assert e.status_code == status
        return
    raise AssertionError("unexpected access")


if __name__ == "__main__":
    assert (
        os.environ.get("REHEARSAL") == "1"
        and core.path().parent == Path("/isolated")
        and core.path().exists()
    )
    core.init()
    with core.db() as c:
        maintenance.verify(c)
        rows = c.execute("SELECT id,status FROM versions").fetchall()
        print(
            "restored versions",
            len(rows),
            "resource links",
            c.execute("SELECT count(*) FROM resources").fetchone()[0],
            "blobs",
            c.execute("SELECT count(*) FROM blobs").fetchone()[0],
        )
        generation = core.gen(c)
        print(
            "status counts",
            {
                status: sum(r[1] == status for r in rows)
                for status in sorted({r[1] for r in rows})
            },
        )
        checks = [
            (vid, status, ["SKILL.md", *govern.paths(c, vid)])
            for vid, status in rows
            if status in ("staging", "returned")
        ]
    for vid, status, paths in checks:
        for path in paths:
            req = govern.Browse(version_id=vid, logical_path=path)
            assert govern.browse(actor("reviewer"), req)["text"]
            blocked(404, govern.browse, actor("reader"), req)
        print(
            status, len(paths), "resources readable to reviewer, inaccessible to reader"
        )
    with core.db() as c:
        files = {
            "SKILL.md": b"---\nname: rehearsal-only\ndescription: camera test\n---\nCamera exercise",
            "references/sample-note.md": b"shot list",
        }
        roles = {"SKILL.md": "entry", "references/sample-note.md": "reference"}
        rev = core.digest(
            sorted((name, roles[name], core.sha(b)) for name, b in files.items())
        )
        vid = core.stage(
            c,
            "importer",
            "test-only",
            "blender/rehearsal-only",
            rev,
            files,
            {"status": "pending_review"},
            roles,
        )
    govern.review(
        actor("reviewer"),
        govern.Review(
            version_id=vid,
            action="accept",
            rights_evidence="synthetic",
            rights_scope="isolated exercise only",
            public_resources=["references/sample-note.md"],
            evidence=["synthetic"],
            reason="isolated only",
        ),
    )

    def publish(action, g):
        return govern.release(
            actor("publisher"),
            govern.Release(
                version_ids=[vid],
                action=action,
                expected_generation=g,
                reason="isolated exercise",
                idempotency_key=core.uid(),
            ),
        )["generation"]

    generation = publish("activate", generation)
    req = access.Resolve(
        schema=1,
        project_id="blender",
        task_id="rehearsal",
        variant="A",
        facets=[dict(id="test", goal="blender/rehearsal-only")],
    )
    response = access.resolve(actor("manager"), req)
    ref = response["facets"][0]["skills"][0]
    target = dict(
        task_id="rehearsal", facet_id="test", manifest_id=response["manifest_id"]
    )
    access.grant(
        actor("manager"), access.Grant(**target, agent_id="worker", skill_refs=[ref])
    )
    arg = dict(**target, skill_id=ref["skill_id"], revision=ref["revision"])
    load = access.Load(**arg)
    resource = access.Resource(**arg, logical_path="references/sample-note.md")
    assert (
        access.load(actor("worker"), load)["text"]
        and access.resource(actor("worker"), resource)["text"] == "shot list"
    )
    with tempfile.TemporaryDirectory(dir="/isolated") as d:
        old = Path(d) / "old.db"
        maintenance.snapshot(core.path(), old)
        publish("revoke", generation)
        maintenance.recover(old, core.path(), Path(d) / "hub.db")
        os.environ["HUB_DATA_DIR"] = d
        blocked(404, govern.browse, actor("reader"), govern.Browse(version_id=vid))
        blocked(409, access.load, actor("worker"), load)
        blocked(409, access.resource, actor("worker"), resource)
        assert not any(
            x["skill_id"] == "blender/rehearsal-only"
            for x in access.resolve(actor("manager"), req)["facets"][0]["candidates"]
        )
        print(
            "PASS synthetic activation, worker read, old backup restore, revoke replay, stale manifest/attachment, browse and search denials"
        )
