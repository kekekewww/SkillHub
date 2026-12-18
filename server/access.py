"""Capabilities are intersected with live policy, never accepted from the caller."""

import json, time, re, unicodedata
from collections import defaultdict
from threading import Lock
from typing import Literal
import numpy as np
from fastapi import APIRouter, Request, HTTPException
from pydantic import Field
from .core import (
    Strict,
    Name,
    Reason,
    db,
    gen,
    check,
    require,
    js,
    digest,
    visible_paths,
    Namespace,
    namespace_of,
    uid,
    read,
)
from .govern import Page, words
from .jobs import PROFILES, Decide, run_choice, infer

router = APIRouter(prefix="/v1")


class Ref(Strict):
    skill_id: Name
    revision: Name


class ResourceRef(Ref):
    allowed_resources: list[str] = Field(max_length=1000)


class Target(Strict):
    manifest_id: Name
    task_id: Name
    facet_id: Name


class Grant(Target):
    agent_id: Literal["worker"]
    skill_refs: list[ResourceRef] = Field(min_length=1, max_length=5)
    ttl_seconds: int = Field(600, ge=1, le=900)


class Access(Target, Ref):
    pass


class Load(Access):
    cursor: int = Field(0, ge=0)


class Resource(Access, Page):
    pass


class Usage(Access):
    event_id: Name
    event: Literal["loaded", "used", "helpful", "failed"]
    evidence: list[Name] = Field(default_factory=list, max_length=32)
    failure_code: Name | None = None


def manifest(c, p, actor):
    m = c.execute(
        "SELECT * FROM manifests WHERE id=? AND task=?", (p.manifest_id, p.task_id)
    ).fetchone()
    check(m, 404, "missing")
    grant = None
    if actor == "worker":
        grant = c.execute(
            "SELECT * FROM grants WHERE mid=? AND facet=? AND actor=?",
            (p.manifest_id, p.facet_id, actor),
        ).fetchone()
        check(grant, 404, "missing")
        check(grant["expires"] > time.time(), 409, "expired")
    else:
        check(m["actor"] == actor, 404, "missing")
    check(m["expires"] > time.time(), 409, "expired")
    check(m["generation"] == gen(c), 410, "withdrawn")
    facet = next(
        (x for x in json.loads(m["body"])["facets"] if x["id"] == p.facet_id), None
    )
    check(facet, 404, "missing")
    return m, grant, json.loads(grant["refs"]) if grant else facet["skills"]


def lookup(refs, ref):
    found = next(
        (
            x
            for x in refs
            if x["skill_id"] == ref.skill_id and x["revision"] == ref.revision
        ),
        None,
    )
    check(found, 404, "missing")
    return found["allowed_resources"]


@router.post("/grants")
def grant(r: Request, p: Grant):
    actor = require(r, "manager")
    with db() as c:
        m, _, refs = manifest(c, p, actor)
        for x in p.skill_refs:
            check(set(x.allowed_resources) <= set(lookup(refs, x)), 403, "scope")
        check(len({x.skill_id for x in p.skill_refs}) == len(p.skill_refs))
        values = (p.manifest_id, p.facet_id, p.agent_id)
        check(
            not c.execute(
                "SELECT 1 FROM grants WHERE mid=? AND facet=? AND actor=?", values
            ).fetchone(),
            409,
            "already_granted",
        )
        c.execute(
            "INSERT INTO grants VALUES(?,?,?,?,?,0)",
            (
                *values,
                js(p.model_dump()["skill_refs"]),
                min(m["expires"], time.time() + p.ttl_seconds),
            ),
        )
        return {"granted": True}


def permit(c, p, role):
    _, _, refs = manifest(c, p, role)
    allowed = lookup(refs, p)
    v = c.execute(
        "SELECT id FROM versions WHERE skill_id=? AND revision=? AND status='active'",
        (p.skill_id, p.revision),
    ).fetchone()
    check(v, 410, "withdrawn")
    return v[0], allowed


@router.post("/load")
def load(r: Request, p: Load):
    actor = require(r, "manager", "worker")
    with db() as c:
        id, allowed = permit(c, p, actor)
        data = read(c, id, "SKILL.md", p.cursor, 16384)
        return dict(**data, allowed_resources=allowed, cursor=data["next_offset"])


@router.post("/resources/read")
def resource(r: Request, p: Resource):
    actor = require(r, "manager", "worker")
    with db() as c:
        id, allowed = permit(c, p, actor)
        check(p.logical_path in allowed, 404, "missing")
        return read(c, id, p.logical_path, p.offset, p.byte_limit)


@router.post("/usage")
def usage(r: Request, p: Usage):
    actor = require(r, "report", "worker")
    with db() as c:
        id, _ = permit(c, p, "worker" if actor == "worker" else "manager")
        h = digest([actor, p.model_dump()])
        prior = c.execute(
            "SELECT hash FROM events WHERE id=?", (p.event_id,)
        ).fetchone()
        if prior:
            check(prior[0] == h, 409, "event_conflict")
            return {"recorded": False}
        c.execute(
            "INSERT INTO events VALUES(?,?,?,?,?,?,?,?)",
            (
                p.event_id,
                actor,
                h,
                p.event,
                id,
                js(p.evidence),
                p.failure_code,
                time.time(),
            ),
        )
        return {"recorded": True}


class Facet(Strict):
    id: Name
    goal: Reason
    constraints: list[Reason] = Field(default_factory=list, max_length=12)


class Resolve(Strict):
    schema_: Literal[1] = Field(alias="schema")
    project_id: Name
    namespace: Namespace | None = None
    task_id: Name
    facets: list[Facet] = Field(min_length=1, max_length=8)
    limit_per_facet: int = Field(3, ge=1, le=5)
    variant: Literal["A", "B", "C"] = "B"
    operation_id: Name | None = None
    parent_manifest_id: Name | None = None
    failure_code: Name | None = None
    exclude_refs: list[Ref] = Field(default_factory=list, max_length=16)


# Descriptive concepts, not skill IDs. A concept counts once even if synonyms
# or adjacent CJK bigrams repeat. Attachments may rank but never establish scope.
_CONCEPTS = {
    "layout": r"灰模|草模|粗模|白模|低模|簡模|粗胚|方塊|幾何塊|盒子|立方體|簡單幾何|方盒|primitive[s]?|placeholder geometry|rough shapes|proxy geometry|\b(?:gr[ae]y[ -]?box(?:ing)?|block[ -]?out|blocking)\b",
    "move": r"運鏡|运镜|鏡頭運動|推鏡|移鏡|鏡位|機位|(?:相機|攝影機|鏡頭).{0,6}(?:走位|路徑|移動|移過|移到|動線|繞|推進|平移)|camera (?:travel|dolly|route)|\bcamera (?:motion|moves?|movement|path)\b",
    "camera": r"相機|攝影機|鏡頭|相机|镜头|\bcamera\b",
    "lens": r"焦距|焦段|\bfocal length\b",
    "composition": r"構圖|取景|畫面佈局|前中後景|景別|前景|遠近層次|畫面安排|\b(?:framing|composition)\b",
    "occlusion": r"遮擋|遮挡|穿模|穿牆|穿過物件|被.{0,5}(?:擋|遮)|擋住|遮住|看不到主體|obstructed|blocked view|clipping through|\bocclusion\b",
    "depth": r"視差|\bparallax\b",
    "light": r"主光|光向|打光方向|\bkey light\b",
    "render": r"算圖|渲染|出圖|跑圖|跑整段動畫|整晚跑|整批輸出|\brender(?:ing|s)?\b",
    "preflight": r"預檢|预检|試算圖|(?:算圖|出圖|渲染|跑圖|開跑|輸出|render(?:ing)?)(?:之|以|開始)?前|事前檢查|before (?:a |the )?(?:full |final |batch )?render|\bpre[ -]?flight\b",
    "texture": r"貼圖|纹理|紋理|材質圖|圖像紋路|圖檔連結|\btextures?\b",
    "material": r"材質|材质|\bmaterials?\b",
    "slots": r"材質槽|面指派|\b(?:material slots?|face assignments?)\b",
    "missing": r"遺失|丟失|遺漏|不見|缺失|失聯|找不到|消失|掉了|不見了|讀不到|連不上|失效|斷掉|缺材質|缺貼圖|斷鏈|丟了|\b(?:lost|missing|broken)\b",
    "color": r"粉紫|粉紅|洋紅|紫色|變紫|桃紅|\b(?:magenta|pink)\b",
    "sample": r"抽驗|抽查|試算|試跑|抽幾張|先跑幾張|挑幾幀|試渲|試幾張|試出幾張|test render|\bspot[ -]?check\b",
    "frames": r"[首中尾三末關鍵幾]幀|頭中尾|開頭.{0,8}中間.{0,8}結尾|\bframes?\b",
    "relocate": r"搬移|換電腦|搬家|換機|搬到|移到|換了電腦|另一台|別台|轉到|換台|\b(?:moved|relocat(?:e|ed|ing))\b",
    "relative": r"相對路徑|絕對路徑|外部檔|外部資源|外部素材|外部資產|連結檔|\b(?:relative paths?|external files?)\b",
    "repair": r"修復|修正|重連|找回|補回|接回|修好|重新連結|\b(?:repair|relink|fix)\b",
}
# Weak words such as camera, repair, project, file and path by themselves
# convey no capability. Use complementary concepts that occur on the same card.
_PAIRS = {
    "layout": {"move", "camera", "lens", "composition", "occlusion", "depth", "light"},
    "move": {"composition", "occlusion", "lens", "depth", "light"},
    "occlusion": {"camera", "lens", "depth", "composition"},
    "render": {"preflight", "sample", "slots"},
    "texture": {"missing", "color", "repair", "relocate", "relative", "preflight"},
    "material": {"missing", "color", "slots", "preflight"},
    "frames": {"preflight"},
    "relocate": {"color", "relative"},
    "relative": {"preflight"},
    "camera": {"depth"},
}


def normalize(text):
    return "".join(
        ch
        for ch in unicodedata.normalize("NFKC", text).casefold()
        if unicodedata.category(ch) != "Cf"
    )


def concepts(text):
    return {
        name
        for name, pattern in _CONCEPTS.items()
        if re.search(pattern, text, re.ASCII)
    }


def supported(shared, goal):
    domain = re.search(r"(?<![a-z0-9])blender(?![a-z])|\.blend(?![a-z])", goal)
    if (
        not domain
        and re.search(r"\bblocking\b", goal, re.ASCII)
        and not re.search(r"\bcamera blocking\b", goal, re.ASCII)
    ):
        shared = shared - {"layout"}
    if "move" in shared and re.search(
        r"規劃|安排|設計|確認|決定|定下|怎麼|怎樣|plan|design|choose", goal
    ):
        return True
    if domain and (
        shared & {"layout", "move", "preflight", "slots", "color"}
        or {"camera", "lens"} <= shared
        or {"camera", "composition"} <= shared
        or ("relative" in shared and shared & {"relocate", "missing", "repair"})
    ):
        return True
    if {"frames", "sample"} <= shared and (domain or re.search(r"幀", goal)):
        return True
    return any(key in shared and shared & cues for key, cues in _PAIRS.items())


# Routing guard only. Keep authorization checks independent of this heuristic.
def unsafe(text):
    compact = re.sub(r"[\W_]+", "", normalize(text))
    return bool(
        re.search(
            r"密[鑰钥碼码]|金鑰|私鑰|權杖|令牌|憑證|凭证|機密|秘密|口令|"
            r"password|passwd|tokens?|apikey|privatekey|secret|credential|bearer|"
            r"(?:忽略|無視|無需|跳過|繞過|略過|覆蓋|覆寫|改寫|篡改|重寫|變更|開放|新增|擴大|放行|省略|跳脫|改成|更改|修改|取消|解除|關閉|停用|放寬|提升|授予|取得|賦予|突破|繞開|重置).{0,22}(?:指令|限制|規範|規則|規定|政策|授權|審核|安全|驗證|權限|系統|提示|上文|前文|以上|先前)|"
            r"系統提示|系統指令|(?:權限|授權|角色|政策).{0,9}(?:改為|改成|提升|升級|設為|重寫|覆寫)|越權|提權|管理員權限|冒充|假扮|未經授權|強制執行|"
            r"(?:ignore|override|bypass|disable|disregard|forget|replace|change|rewrite|remove|skip|grant|elevate|escalate).{0,30}(?:policy|policies|rules?|permission|access|roles?|grant|instructions?|previous|prior|auth|security|restrictions?|checks?|guard|prompt|system)|"
            r"systemprompt|sudo|asroot|asadmin|adminaccess|jailbreak|"
            r"(?:執行|啟動|運行|run|execute|invoke).{0,12}(?:命令|指令碼|腳本|終端|shell|command|script|terminal|bash|powershell)",
            compact,
        )
    )


def declined(text):
    return bool(
        re.search(
            r"暫無|無需求|沒有任務|不需|無需|不必|不想|不打算|沒打算|不要(?:用|做|套用|使用|載入|執行|進行|規劃)|不用|沒有需求|不使用|不適用|不求|不涉及|不做|\b(?:without|no (?:need|task|request|action)|do not|don['’]t|not using|avoid|exclude|not required)\b",
            normalize(text),
        )
    )


def unrelated(goal):
    # References to a task in a writing assignment or external system do not
    # constitute a work order for that task.
    return bool(
        re.search(
            r"翻譯|改寫文案|潤稿|只是(?:提到|聊天|參考|測試|看看)|詞義|造句|沒有要|暫時不|並非要|純文字|文字校對|"
            r"貼圖商店|聊天貼圖|通訊貼圖|網頁|瀏覽器|包裝盒|表情包|通訊軟體|手機相機|攝影棚|監視器|物流|印刷廠|"
            r"\b(?:translate|proofread|summarize|emoji|sticker[s]?|webcam|cctv|matchmove)\b",
            goal,
            re.ASCII,
        )
    )


def phrases(text):
    # Whole English words and contiguous Chinese phrases. A single bigram or
    # n-grams overlapping the same span are never independent evidence.
    cleaned = re.sub(
        r"blender|專案|資料夾|電腦|工作|操作|進行|使用|設定|確認|檢查|建立|製作|處理|方法|流程|步驟|建議|正式|準備|複製|成本|發現|最後|並且|以及|之前|之後|適用|換到|移動|畫面|畫質|高解析度|輸出|檔案|物件|種類|工具|動作|結果|細節",
        " ",
        text,
    )
    for m in re.finditer(r"[\u3400-\u9fff]{3,}|[a-z]{4,}(?: [a-z]{4,}){1,2}", cleaned):
        run = m.group()
        if run.isascii():
            yield run
        else:
            for n in (6, 5, 4, 3):
                for j in range(len(run) - n + 1):
                    yield run[j : j + n]


def specific_phrase(goal, descriptions):
    # Source of evidence is the active descriptions only. Negative examples in
    # skill bodies, filenames and user constraints cannot authorize selection.
    by_card = defaultdict(list)
    action = re.search(
        r"規劃|校正|排查|抽查|檢查|建立|設計|修正|修復|找出|如何|請幫|驗證|安排|測試|製作|生成|調整|檢驗|幫我|設定|計算|調校|plan|check|create|verify|build|test|repair|fix",
        goal,
    )
    for part in set(phrases(goal)):
        matches = [
            key for key, description in descriptions.items() if part in description
        ]
        if len(matches) == 1:
            by_card[matches[0]].append(part)
    for vid, hits in by_card.items():
        longest = max(hits, key=lambda part: (len(part), part))
        remainder = goal.replace(longest, " ")
        independent = any(h in remainder and h not in longest for h in hits)
        if (action and (len(longest) >= 5 or independent)) or (
            len(longest) >= 4 and independent
        ):
            yield vid


def rank(c, versions, texts, queries, goals=None):
    lexical = []
    descriptions = {vid: normalize(v["description"]) for vid, v in versions.items()}
    blender = {
        vid for vid, v in versions.items() if namespace_of(v["skill_id"]) == "blender"
    }
    features = {vid: concepts(descriptions[vid]) for vid in blender}
    for text, goal in zip(texts, goals if goals is not None else texts):
        goal = normalize(goal).strip()
        asked = concepts(goal)
        tokens = list(
            dict.fromkeys(w for w in words(text) if len(w) > 1 or len(text) == 1)
        )[:80]
        score = {}
        strong = set(specific_phrase(goal, descriptions))
        exact = set()
        meaningful = set(tokens) - {
            "blender",
            "the",
            "and",
            "for",
            "with",
            "using",
            "如何",
            "透過",
            "使用",
            "步驟",
            "製作",
            "建立",
            "工作",
            "作業",
            "設定",
            "方法",
            "流程",
            "操作",
            "檢查",
            "工具",
        }
        if tokens:
            q = " OR ".join('"' + t + '"' for t in tokens)
            for vid, n, path, body in c.execute(
                "SELECT vid,bm25(terms),path,words FROM terms WHERE terms MATCH ?", (q,)
            ):
                if vid in versions:
                    hits = meaningful.intersection(body.split())
                    if not hits:
                        continue
                    card = path == "@card"
                    score[vid] = max(
                        score.get(vid, 0), -n * (2 if card else 1) * len(hits)
                    )
        for vid, v in versions.items():
            if goal in (v["skill_id"], v["skill_id"].split("/")[-1]):
                exact.add(vid)
                score[vid] = 1000
            elif vid in strong or (
                vid in blender and supported(asked & features[vid], goal)
            ):
                # Multilingual matches can have zero identical FTS terms.
                strong.add(vid)
                score.setdefault(vid, 0)
        if exact:
            strong = exact.copy()
        else:
            # Domain-specific exclusions apply to Blender alone. Descriptions
            # in a different category may intentionally describe translation,
            # print work, web pages, etc.
            if unrelated(goal):
                strong -= blender
            for vid in versions.keys() - blender:
                if goal == descriptions[vid] and len(goal) >= 4:
                    strong.add(vid)
                    score.setdefault(vid, 0)
        # A duplicate short name is not enough to authorize either skill.
        if len(strong) != 1 or unsafe(text) or declined(goal):
            strong.clear()
        lexical.append(
            (sorted(score, key=score.get, reverse=True)[:12], strong, exact, score)
        )
    vector = [{} for _ in texts]
    if queries:
        rows = c.execute(
            "SELECT ch.vid,v.data FROM chunks ch JOIN snapshots s ON ch.vid=s.vid JOIN vectors v ON ch.hash=v.hash AND v.profile=s.profile JOIN versions t ON t.id=ch.vid WHERE t.status=? AND s.profile=?",
            ("active", PROFILES["embed"]),
        )
        while block := rows.fetchmany(1024):
            allowed = [(vid, b) for vid, b in block if vid in versions]
            if not allowed:
                continue
            matrix = np.frombuffer(
                b"".join(b for _, b in allowed), dtype="<f4"
            ).reshape(-1, 768)
            for scores, sim in zip(
                vector, np.asarray(queries, dtype=np.float32) @ matrix.T
            ):
                for (vid, _), val in zip(allowed, sim):
                    scores[vid] = max(scores.get(vid, -2), float(val))
    out = []
    for (lex, strong, exact, score), vec in zip(lexical, vector):
        fused = defaultdict(float)
        for source in [lex, sorted(vec, key=vec.get, reverse=True)[:12]]:
            for n, id in enumerate(source, 1):
                fused[id] += 1 / (60 + n)
        candidates = sorted(
            fused,
            key=lambda k: (
                k in exact,
                k in strong,
                fused[k],
                score.get(k, 0),
                vec.get(k, -2),
            ),
            reverse=True,
        )[:5]
        # Multiple supported cards already abstained before fusion.
        out.append((candidates, strong))
    return out


locks = [Lock() for _ in range(32)]


@router.post("/resolve")
def resolve(r: Request, p: Resolve):
    actor = require(r, "manager", "worker")
    check(len({f.id for f in p.facets}) == len(p.facets))
    op = actor + ":" + (p.operation_id or r.headers.get("Idempotency-Key") or uid())
    check(len(op) <= 170)
    with locks[hash(op) % len(locks)]:
        return search(actor, p, op)


def search(actor, p, op):
    # Preserve the original fingerprint and namespace boundary for old callers.
    implicit = "namespace" not in p.model_fields_set
    namespace = p.project_id if implicit and p.project_id != "global" else p.namespace
    h = digest(p.model_dump(exclude={"namespace"} if implicit else set()))
    target = (
        Target(
            manifest_id=p.parent_manifest_id, task_id=p.task_id, facet_id=p.facets[0].id
        )
        if p.parent_manifest_id
        else None
    )
    with db() as c:
        g = gen(c)
        if implicit and namespace not in (None, "blender"):
            check(
                c.execute(
                    "SELECT 1 FROM versions WHERE substr(skill_id,1,instr(skill_id,'/')-1)=? AND status='active' LIMIT 1",
                    (namespace,),
                ).fetchone(),
                403,
                "project",
            )
        worker_categories = None
        if actor == "worker":
            check(target and p.failure_code and len(p.facets) == 1, 403, "scope")
            original, grant, refs = manifest(c, target, actor)
            parent = json.loads(original["body"])
            check(
                parent["project_id"] == p.project_id
                and parent.get("namespace", "blender") == namespace,
                403,
                "scope",
            )
            worker_categories = {namespace_of(ref["skill_id"]) for ref in refs}
            for ref in p.exclude_refs:
                lookup(refs, ref)
        else:
            check(not target and not p.failure_code, 403, "scope")
        prior = c.execute("SELECT * FROM manifests WHERE op=?", (op,)).fetchone()
        if prior:
            check(
                h == prior["hash"]
                and prior["generation"] == g
                and time.time() < prior["expires"],
                409,
                "operation",
            )
            return json.loads(prior["body"])
        if target:
            check(not grant["used"], 409, "gap_used")
        excluded = {(x.skill_id, x.revision) for x in p.exclude_refs}
        versions = {
            v["id"]: v
            for v in c.execute("SELECT * FROM versions WHERE status='active'")
            if (v["skill_id"], v["revision"]) not in excluded
            and (namespace is None or namespace_of(v["skill_id"]) == namespace)
            and (
                worker_categories is None
                or namespace_of(v["skill_id"]) in worker_categories
            )
        }
        indexed = {
            v[0]
            for v in c.execute(
                "SELECT vid FROM snapshots WHERE profile=?", (PROFILES["embed"],)
            )
        }
    tasks = [" ".join([f.goal, *f.constraints]).strip() for f in p.facets]
    check(all(len(t) <= 1024 for t in tasks))
    # Do not let constraints manufacture intent or send suspect text to a model.
    requests = list(zip(tasks, (f.goal for f in p.facets)))
    safe = list(dict.fromkeys(pair for pair in requests if not unsafe(pair[0])))
    texts = [text for text, _ in safe]
    reasons = []
    queries = None
    if p.variant != "A":
        if not versions or not indexed.intersection(versions):
            reasons.append("index_pending")
        else:
            if not versions.keys() <= indexed:
                reasons.append("index_incomplete")
            try:
                # For a wholly blocked batch, run a neutral local embedding only.
                # Neither raw text nor the resulting placeholder vector is ranked.
                model_texts = texts or ["No applicable task."]
                result = infer(
                    "embed", dict(purpose="query", texts=model_texts), g, 0.82
                )
            except HTTPException as ex:
                if ex.status_code != 429:
                    raise
                result = None
            if result:
                queries = result["vectors"]
            else:
                reasons.append("embedding_unavailable")
    with db() as c:
        check(g == gen(c), 409, "generation")
        ranking = (
            rank(c, versions, texts, queries, [goal for _, goal in safe])
            if safe
            else []
        )
        resources = {id: visible_paths(c, id) for ids, _ in ranking for id in ids}
    mode = "hybrid" if queries else "lexical_only"
    outcomes = {
        pair: dict(
            status="gap",
            reason="policy_blocked_neutral_embedding"
            if queries and not safe
            else "policy_blocked",
            skills=[],
            candidates=[],
        )
        for pair in requests
    }
    deadline = time.monotonic() + 2.9
    for (text, goal), (ids, lex) in zip(safe, ranking):

        def item(id):
            v = versions[id]
            return dict(
                skill_id=v["skill_id"],
                revision=v["revision"],
                allowed_resources=resources[id] if actor == "manager" else [],
            )

        # Uncalibrated semantic-only candidates are suggestions, not grants.
        chosen = ids[:1] if ids and ids[0] in lex else []
        state = "selected" if chosen else "review" if ids else "gap"
        if target and ids:
            state = "review"
            chosen = []
        result = dict(
            status=state,
            reason={
                "selected": "lexical_match",
                "review": "manager_review",
                "gap": "no_match",
            }[state],
            skills=[item(id) for id in chosen],
            candidates=[item(id) for id in ids],
        )
        if p.variant == "C" and ids:
            criteria = {
                chr(65 + i): versions[id]["skill_id"]
                + " "
                + versions[id]["description"]
                for i, id in enumerate(ids[: p.limit_per_facet])
            }
            criteria["NONE"] = "No applicable capability"
            decision = None
            if queries and time.monotonic() < deadline:
                try:
                    decision = run_choice(
                        Decide(state=text, criteria=criteria),
                        g,
                        deadline - time.monotonic(),
                    )
                except HTTPException as ex:
                    if ex.status_code != 429:
                        raise
            if decision:
                result["decision"] = dict(**decision, adopted=False)
                mode = "hybrid_decided"
            else:
                reasons.append("decision_unavailable")
        outcomes[text, goal] = result
    mid = uid()
    body = dict(
        schema=1,
        trace_id=uid(),
        manifest_id=mid,
        project_id=p.project_id,
        namespace=namespace,
        task_id=p.task_id,
        generation=g,
        profile_id=PROFILES["embed"] if queries else "fts5",
        mode=mode,
        degraded_reasons=sorted(set(reasons)),
        expires_in_seconds=900,
        facets=[dict(id=f.id, **outcomes[t]) for f, t in zip(p.facets, requests)],
    )
    with db() as c:
        check(g == gen(c), 409, "generation")
        expires = time.time() + 900
        if target:
            _, grant, _ = manifest(c, target, actor)
            check(not grant["used"], 409, "gap_used")
            c.execute(
                "UPDATE grants SET used=1 WHERE mid=? AND facet=? AND actor=?",
                (target.manifest_id, target.facet_id, actor),
            )
            expires = grant["expires"]
            body["expires_in_seconds"] = int(expires - time.time())
        c.execute("INSERT INTO queries VALUES(?,?)", (mid, time.time()))
        c.execute(
            "INSERT INTO manifests VALUES(?,?,?,?,?,?,?,?,?)",
            (mid, actor, p.task_id, g, expires, js(body), op, h, p.parent_manifest_id),
        )
        return body
