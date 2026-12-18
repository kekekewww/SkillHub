"""Search published content without creating grants, manifests or saved queries."""

import math
from itertools import islice
from pathlib import Path
from typing import Literal

import numpy as np
from fastapi import APIRouter, Request
from pydantic import Field, ValidationError

from . import jobs
from .access import normalize, unsafe
from .core import (
    Namespace,
    Reason,
    Strict,
    check,
    db,
    gen,
    namespace_of,
    require,
    visible_paths,
)
from .govern import words

router = APIRouter(prefix="/v1")


PENDING = Path(__file__).parent / "ingest" / "pending.json"


class PendingItem(Strict):
    name: str = Field(min_length=1, max_length=256)
    namespace: Namespace
    origin: Literal["installed", "shared", "openbot", "installed+shared"]
    copies: int = Field(ge=1)
    variants: int = Field(ge=0)
    status: Literal["pending_review"]
    reason: str = Field(min_length=1, max_length=256)


class Inventory(Strict):
    schema_: Literal[1] = Field(alias="schema")
    as_of: str = Field(min_length=1, max_length=64)
    items: list[PendingItem] = Field(max_length=10000)


@router.get("/pending")
def pending(r: Request):
    require(r, "manager")
    if not PENDING.exists():
        return dict(schema=1, as_of=None, total=0, items=[])
    check(
        PENDING.is_file()
        and not PENDING.is_symlink()
        and PENDING.stat().st_size <= 4 * 1024 * 1024,
        503,
        "inventory",
    )
    try:
        catalog = Inventory.model_validate_json(PENDING.read_bytes())
    except (OSError, ValidationError):
        check(False, 503, "inventory")
    return dict(**catalog.model_dump(by_alias=True), total=len(catalog.items))


class Search(Strict):
    query: Reason
    namespace: Namespace | None = None
    semantic: bool = True
    limit: int = Field(20, ge=1, le=100)
    offset: int = Field(0, ge=0)


def searchable(c, namespace):
    return {
        v["id"]: v
        for v in c.execute(
            """SELECT v.id,v.skill_id,v.revision,v.description,s.profile
               FROM versions v JOIN rights r ON r.vid=v.id
               LEFT JOIN snapshots s ON s.vid=v.id
               WHERE v.status='active'
               AND (? IS NULL OR substr(v.skill_id,1,instr(v.skill_id,'/')-1)=?)
               ORDER BY v.skill_id""",
            (namespace, namespace),
        )
    }


# Ignore grammatical filler in multi-term searches. A short direct lookup
# (including a single Han character) still gets a literal search.
_FILLER = frozenset(
    "a an the or and at on of to from by in with for is are be was were it "
    "as than into about over up out your my me you we they this these that "
    "those can could should would will do does did how what when why where "
    "which please help find make get use using without some any their our "
    "什麼 可以 一個 哪個 怎樣 請問 幫我 如何 為何 何時 這個 那個".split()
)


def lexical_matches(c, query, versions, paths):
    tokens = list(
        dict.fromkeys(
            islice((t for t in words(query) if len(t) > 1 and t not in _FILLER), 80)
        )
    )
    best = {}
    parts = query.split()
    # Longer multi-term queries need corroboration within the same passage.
    # Use overlapping Han bigrams, never an OR over every isolated character.
    minimum = min(3, math.ceil(len(tokens) / 3))

    def keep(vid, path, body, weight, indexed=None):
        haystack = normalize(body)
        direct = query in haystack
        hits = len(set(tokens).intersection(indexed.split())) if indexed else 0
        # A term in the name or short description is stronger evidence than
        # a single incidental term in the body of a long document.
        title_hit = path == "@card" and hits and len(tokens) <= 6
        if indexed and not direct and not title_hit and hits < minimum:
            return
        score = weight + 6 * direct + 3 * hits / max(len(tokens), 1)
        if vid in best and score <= best[vid][0]:
            return
        position = next(
            (
                haystack.find(part)
                for part in [query, *parts, *tokens]
                if part in haystack
            ),
            0,
        )
        start = max(position - 45, 0)
        best[vid] = (score, path, body[start : start + 180])

    for vid, v in versions.items():
        skill = v["skill_id"]
        if query == skill or query == skill.split("/")[-1]:
            keep(vid, "@card", skill + " " + v["description"], 100)
        if len(query) >= 7 and query in v["revision"]:
            keep(vid, "@card", v["revision"], 2)
        for path in paths[vid]:
            if query in normalize(path):
                keep(vid, path, path, 1)

    if tokens:
        expr = " OR ".join('"' + t + '"' for t in tokens)
        rows = c.execute(
            """SELECT t.vid,t.path,h.body,-bm25(terms),t.words
               FROM terms t JOIN chunks h ON h.vid=t.vid AND h.path=t.path AND h.offset=t.offset
               WHERE terms MATCH ?""",
            (expr,),
        )
        for vid, path, body, weight, indexed in rows:
            if vid in versions and (
                path in ("@card", "SKILL.md") or path in paths[vid]
            ):
                keep(vid, path, body, min(4, weight) + (path == "@card"), indexed)
    # A single Han character, a partial word or scripts absent from the
    # original v1.7 tokenizer need literal substring matching.
    if not best or len(query) == 1 or not tokens:
        for vid, path, body in c.execute(
            """SELECT h.vid,h.path,h.body FROM chunks h JOIN versions v ON v.id=h.vid
               WHERE v.status='active' AND instr(lower(h.body),?)>0""",
            (query,),
        ):
            if vid in versions and (
                path in ("@card", "SKILL.md") or path in paths[vid]
            ):
                keep(vid, path, body, 1)
    return best


def vector_matches(c, query, versions, paths):
    best = {}
    cards = {}
    needle = np.asarray(query, dtype="<f4")
    rows = c.execute(
        """SELECT ch.vid,ch.path,v.data
           FROM chunks ch JOIN snapshots s ON s.vid=ch.vid
           JOIN vectors v ON v.hash=ch.hash AND v.profile=s.profile
           JOIN versions t ON t.id=ch.vid
           WHERE t.status='active' AND s.profile=?""",
        (jobs.PROFILES["embed"],),
    )
    for vid, path, raw in rows:
        if vid not in versions or (
            path not in ("@card", "SKILL.md") and path not in paths[vid]
        ):
            continue
        if len(raw) != 768 * 4:
            continue
        score = float(needle @ np.frombuffer(raw, dtype="<f4"))
        if path == "@card":
            cards[vid] = score
        if score > best.get(vid, (-2, None))[0]:
            best[vid] = (score, path)
    # A long attachment can contain a coincidental match. Use the title
    # and description as an independent signal. Calibrated for this specific
    # embedding profile on 26 relevant and 30 unrelated bilingual prompts.
    scores = {
        vid: (0.6 * cards[vid] + 0.4 * score, path)
        for vid, (score, path) in best.items()
        if vid in cards
    }
    peak = max((s for s, _ in scores.values()), default=0.0)
    return {
        vid: pair for vid, pair in scores.items() if pair[0] >= max(0.65, peak - 0.065)
    }


@router.post("/search")
def search(r: Request, p: Search):
    require(r, "reader", "manager")
    query = normalize(p.query).strip()
    check(query and "\x00" not in query)
    reasons = []
    vector = None
    with db(readonly=True) as c:
        generation = gen(c)
        versions = searchable(c, p.namespace)
    if p.semantic and versions:
        n = sum(v["profile"] == jobs.PROFILES["embed"] for v in versions.values())
        if unsafe(query):
            reasons.append("policy_blocked")
        elif not n:
            reasons.append("index_pending")
        else:
            if n < len(versions):
                reasons.append("index_incomplete")
            vector = jobs.ephemeral_query(query, generation)
            if vector is None:
                reasons.append("embedding_unavailable")

    with db(readonly=True) as c:
        check(gen(c) == generation, 409, "generation")
        paths = {vid: visible_paths(c, vid) for vid in versions}
        lexical = lexical_matches(c, query, versions, paths)
        semantic = (
            vector_matches(c, vector, versions, paths) if vector is not None else {}
        )
        # Preserve lexical fallback and exact IDs. Rank qualified semantic
        # hits by similarity with a bounded boost for literal corroboration.
        fused = {vid: min(score, 99) / 200 for vid, (score, _, _) in lexical.items()}
        for vid, (similarity, _) in semantic.items():
            fused[vid] = similarity + 0.005 * min(8, lexical.get(vid, (0,))[0])
        order = sorted(
            fused,
            key=lambda k: (
                not (lexical.get(k, (0,))[0] >= 100),
                -fused[k],
                k not in lexical,
                versions[k]["skill_id"],
            ),
        )
        items = []
        for vid in order[p.offset : p.offset + p.limit]:
            v = versions[vid]
            if vid in lexical:
                _, path, snippet = lexical[vid]
            else:
                _, path = semantic[vid]
                snippet = v["description"][:180]
            items.append(
                dict(
                    namespace=namespace_of(v["skill_id"]),
                    skill_id=v["skill_id"],
                    version_id=vid,
                    revision=v["revision"],
                    description=v["description"],
                    resources=paths[vid],
                    index_status=jobs.progress(c, vid)["index_status"],
                    match_path=path,
                    excerpt=snippet,
                )
            )
        return dict(
            generation=generation,
            mode="hybrid" if vector is not None else "lexical_only",
            degraded_reasons=reasons,
            total=len(order),
            items=items,
        )
