"""One database, strict role checks and content-addressed immutable revisions."""

import sqlite3, os, json, hashlib, time, secrets, mimetypes, re
from pathlib import Path
from contextlib import contextmanager, closing
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from typing import Annotated


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


NAMESPACE = r"[a-z0-9][a-z0-9_-]{0,31}"
Namespace = Annotated[str, Field(pattern=f"^{NAMESPACE}$")]
Name = Annotated[str, Field(min_length=1, max_length=128, pattern=r"^[\w./:-]+$")]
Reason = Annotated[str, Field(min_length=1, max_length=1024, pattern=r"\S")]


def fail(status, code):
    raise HTTPException(status, code)


def check(condition, status=422, code="invalid"):
    if not condition:
        fail(status, code)


def require(r, *roles):
    check(r.state.actor in roles, 403, "forbidden")
    return r.state.actor


def uid():
    return secrets.token_hex(16)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def js(obj):
    return json.dumps(
        obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )


def digest(o):
    return sha(js(o).encode())


def path():
    return Path(os.environ["HUB_DATA_DIR"]) / "hub.db"


@contextmanager
def db(*, readonly=False):
    target = path().resolve().as_uri() + "?mode=ro" if readonly else path()
    with closing(sqlite3.connect(target, timeout=8, uri=readonly)) as c:
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA foreign_keys=ON")
        with c:
            c.execute("BEGIN" if readonly else "BEGIN IMMEDIATE")
            yield c


def init():
    with closing(sqlite3.connect(path())) as c:
        if sqlite3.sqlite_version_info >= (3, 51, 3):
            c.execute("PRAGMA journal_mode=WAL")
        else:
            c.execute("PRAGMA journal_mode=DELETE")
        c.executescript("""
CREATE TABLE IF NOT EXISTS index_queue(vid TEXT PRIMARY KEY,state TEXT);
CREATE TABLE IF NOT EXISTS policy(generation INTEGER NOT NULL);
INSERT INTO policy SELECT 1 WHERE NOT EXISTS(SELECT * FROM policy);
CREATE TABLE IF NOT EXISTS versions(id TEXT PRIMARY KEY,skill_id TEXT,revision TEXT,status TEXT,creator TEXT,import_id TEXT,provenance TEXT,description TEXT,created REAL,UNIQUE(skill_id,revision));
CREATE UNIQUE INDEX IF NOT EXISTS current ON versions(skill_id) WHERE status='active';
CREATE TABLE IF NOT EXISTS blobs(hash TEXT PRIMARY KEY,data BLOB NOT NULL);
CREATE TABLE IF NOT EXISTS resources(version_id REFERENCES versions(id),path TEXT,role TEXT,hash REFERENCES blobs(hash),mime TEXT,PRIMARY KEY(version_id,path));
CREATE TABLE IF NOT EXISTS rights(vid TEXT PRIMARY KEY,rights_evidence TEXT,rights_scope TEXT);
CREATE TABLE IF NOT EXISTS queries(mid TEXT PRIMARY KEY,issued REAL);
CREATE TABLE IF NOT EXISTS reviews(version_id REFERENCES versions(id),actor TEXT,action TEXT,evidence TEXT,reason TEXT,created REAL);
CREATE TABLE IF NOT EXISTS releases(key TEXT PRIMARY KEY,hash TEXT,actor TEXT,action TEXT,ids TEXT,reason TEXT,generation INTEGER,created REAL);
CREATE TABLE IF NOT EXISTS manifests(id TEXT PRIMARY KEY,actor TEXT,task TEXT,generation INTEGER,expires REAL,body TEXT,op TEXT UNIQUE,hash TEXT,parent TEXT);
CREATE TABLE IF NOT EXISTS grants(mid REFERENCES manifests(id),facet TEXT,actor TEXT,refs TEXT,expires REAL,used INTEGER DEFAULT 0,PRIMARY KEY(mid,facet,actor));
CREATE TABLE IF NOT EXISTS events(id TEXT PRIMARY KEY,actor TEXT,hash TEXT,event TEXT,vid TEXT,evidence TEXT,code TEXT,created REAL);
CREATE VIRTUAL TABLE IF NOT EXISTS terms USING fts5(vid UNINDEXED,path UNINDEXED,offset UNINDEXED,hash UNINDEXED,words);
CREATE TABLE IF NOT EXISTS chunks(vid REFERENCES versions(id),path TEXT,offset INTEGER,hash TEXT,body TEXT,PRIMARY KEY(vid,path,offset));
CREATE TABLE IF NOT EXISTS pending_vectors(job TEXT,hash TEXT,data BLOB,PRIMARY KEY(job,hash));
CREATE TABLE IF NOT EXISTS vectors(profile TEXT,hash TEXT,data BLOB,PRIMARY KEY(profile,hash));
CREATE TABLE IF NOT EXISTS snapshots(vid TEXT PRIMARY KEY,profile TEXT);
CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY,kind TEXT,profile TEXT,generation INTEGER,payload TEXT,hash TEXT,state TEXT,lease TEXT,deadline REAL,attempts INTEGER,priority INTEGER,created REAL,result TEXT,completion TEXT);
CREATE INDEX IF NOT EXISTS job_state ON jobs(state,deadline);
CREATE TABLE IF NOT EXISTS maps(vid TEXT,job TEXT REFERENCES jobs(id),PRIMARY KEY(vid,job));
CREATE TABLE IF NOT EXISTS decisions(hash TEXT,profile TEXT,choice TEXT,scores TEXT,created REAL);
CREATE TABLE IF NOT EXISTS waivers(id TEXT PRIMARY KEY,namespace TEXT,skill_id TEXT,path TEXT,sha256 TEXT,record TEXT,actor TEXT,created REAL,revoked REAL,revoked_by TEXT,revoke_reason TEXT);
CREATE TABLE IF NOT EXISTS waiver_uses(vid TEXT REFERENCES versions(id),waiver_id TEXT REFERENCES waivers(id),import_id TEXT,path TEXT,actor TEXT,created REAL,PRIMARY KEY(vid,waiver_id));
""")
        # Only migrate rights present before the policy table existed. A newly
        # staged Blender pack has exactly the same defaults as any other pack.
        with c:
            c.execute("BEGIN IMMEDIATE")
            if not c.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='resource_policy'"
            ).fetchone():
                c.execute(
                    "CREATE TABLE resource_policy(vid TEXT PRIMARY KEY REFERENCES versions(id),published TEXT NOT NULL)"
                )
                for (vid,) in c.execute(
                    """SELECT v.id FROM versions v JOIN rights r ON r.vid=v.id
                       WHERE v.skill_id GLOB 'blender/*' AND v.status IN ('active','deprecated','validated')"""
                ).fetchall():
                    c.execute(
                        "INSERT INTO resource_policy VALUES(?,?)",
                        (vid, js(paths(c, vid))),
                    )


def gen(c):
    return c.execute("SELECT generation FROM policy").fetchone()[0]


def bump(c):
    c.execute("UPDATE policy SET generation=generation+1")
    c.execute("DELETE FROM pending_vectors")
    c.execute(
        "UPDATE jobs SET state='stale',payload='{}',result=NULL WHERE state IN ('queued','leased','done')"
    )
    return gen(c)


def version(c, id):
    v = c.execute("SELECT * FROM versions WHERE id=?", (id,)).fetchone()
    check(v, 404, "missing")
    return v


def paths(c, id):
    return [
        row[0]
        for row in c.execute(
            "SELECT path FROM resources WHERE version_id=? AND path!='SKILL.md' ORDER BY path",
            (id,),
        )
    ]


def namespace_of(skill_id):
    return skill_id.split("/", 1)[0]


def visible_paths(c, vid):
    """No attachment is readable without an explicit policy for this version."""
    row = c.execute(
        "SELECT p.published FROM resource_policy p JOIN rights r ON r.vid=p.vid WHERE p.vid=?",
        (vid,),
    ).fetchone()
    if not row:
        return []
    allowed = set(json.loads(row[0]))
    return [p for p in paths(c, vid) if p in allowed]


def stage(conn, actor, import_id, skill_id, revision, files, provenance, roles=None):
    check(
        actor == "importer"
        and re.fullmatch(NAMESPACE + r"/[a-z0-9_-]{1,64}", skill_id)
        and "SKILL.md" in files
    )
    old = conn.execute(
        "SELECT id,provenance FROM versions WHERE skill_id=? AND revision=?",
        (skill_id, revision),
    ).fetchone()
    if old:
        return old["id"]
    if roles:
        check(
            set(roles) == set(files)
            and revision
            == digest(sorted((k, roles[k], sha(value)) for k, value in files.items())),
            422,
            "revision_mismatch",
        )
    body = files["SKILL.md"].decode("utf-8-sig")
    match = re.search(r"^description:\s*(.*)$", body, re.M)
    id = uid()
    conn.execute(
        "INSERT INTO versions VALUES(?,?,?,?,?,?,?,?,?)",
        (
            id,
            skill_id,
            revision,
            "staging",
            actor,
            import_id,
            js(provenance),
            (match.group(1) if match else body)[:500],
            time.time(),
        ),
    )
    conn.execute("INSERT INTO index_queue VALUES(?,'pending')", (id,))
    for name, data in files.items():
        check(
            not name.startswith("/")
            and "\\" not in name
            and not set(name.split("/")) & {"", "..", "."}
        )
        h = sha(data)
        conn.execute("INSERT OR IGNORE INTO blobs VALUES(?,?)", (h, data))
        conn.execute(
            "INSERT INTO resources VALUES(?,?,?,?,?)",
            (
                id,
                name,
                (roles or {}).get(name, "reference"),
                h,
                mimetypes.guess_type(name)[0] or "application/octet-stream",
            ),
        )
    return id


def read(c, vid, name, offset, limit):
    row = c.execute(
        "SELECT data,hash,mime FROM resources JOIN blobs USING(hash) WHERE version_id=? AND path=?",
        (vid, name),
    ).fetchone()
    check(row, 404, "missing")
    data, h, mime = row
    check(sha(data) == h, 503, "integrity")
    text = nxt = None
    if name.lower().endswith((".md", ".txt", ".csv", ".json", ".yaml", ".yml")):
        check(offset <= len(data))
        end = min(offset + limit, len(data))
        while end < len(data) and end > offset and data[end] & 192 == 128:
            end -= 1
        try:
            text = data[offset:end].decode()
        except UnicodeError:
            fail(422, "encoding_or_offset")
        if end < len(data):
            nxt = end
    return dict(
        text=text,
        sha256=h,
        mime=mime,
        size=len(data),
        next_offset=nxt,
        has_more=nxt is not None,
    )
