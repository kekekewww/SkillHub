"""Bounded, memory-only SkillPack reader. No user content is executed."""

import hashlib
import io
import json
import re
import stat
import struct
import time
import unicodedata
import zipfile
import zlib
from pathlib import PurePosixPath

import yaml

MB = 1 << 20
CONTROL = "skillpack.json"


def need(ok, msg):
    if not ok:
        raise ValueError(msg)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def canonical(value):
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode()


def clean(s):
    need(
        isinstance(s, str)
        and 0 < len(s) <= 512
        and not any(unicodedata.category(c).startswith("C") or c in "\\:" for c in s),
        "路徑無效",
    )
    parts = s.split("/")
    need(
        len(parts) <= 40 and all(x and not x.endswith((" ", ".")) for x in parts),
        "拒絕絕對、空白、穿越或過深路徑",
    )
    return unicodedata.normalize("NFC", s)


def reserve(index, p, directory=False):
    parts = p.split("/")
    for i in range(1, len(parts) + 1):
        prefix = "/".join(parts[:i])
        key = prefix.casefold()
        mode = "dir" if i < len(parts) or directory else "file"
        need(
            index.setdefault(key, (prefix, mode)) == (prefix, mode),
            "檔案與目錄前綴或大小寫衝突",
        )


def unique(items):
    result = {}
    for k, v in items:
        need(isinstance(k, str) and k not in result, "重複或非字串欄位")
        result[k] = v
    return result


def decode(s):
    need(len(s) <= 262144, "JSON 超過限制")
    try:
        val = json.loads(
            s,
            object_pairs_hook=unique,
            parse_constant=lambda x: need(False, "數字無效"),
        )

        def check(v, n=0):
            need(n <= 16, "JSON 層數過多")
            if isinstance(v, (list, dict)):
                for x in v if isinstance(v, list) else v.values():
                    check(x, n + 1)

        check(val)
        need(len(canonical(val)) <= 262144, "JSON 過大")
        return val
    except (ValueError, UnicodeError, RecursionError, OverflowError):
        raise ValueError("JSON 格式、重複鍵、深度或大小不合規") from None


class Header(yaml.SafeLoader):
    def construct_mapping(self, node, deep=False):
        return unique(self.construct_pairs(node, deep=True))


def header(data):
    try:
        s = data[:16420].decode("utf-8-sig", errors="replace").replace("\r\n", "\n")
        head, end, _ = s[4:].partition("\n---\n")
        need(
            s.startswith("---\n")
            and end
            and len(head.encode()) <= 16384
            and data.decode("utf-8-sig").replace("\r\n", "\n")[9 + len(head) :].strip(),
            "請補 YAML 標頭與正文",
        )
        depth = 0
        for i, t in enumerate(yaml.scan(head)):
            need(
                i < 1500
                and not isinstance(
                    t, (yaml.AliasToken, yaml.AnchorToken, yaml.TagToken)
                ),
                "YAML 禁用別名、錨點或標籤",
            )
            if isinstance(
                t,
                (
                    yaml.FlowMappingStartToken,
                    yaml.FlowSequenceStartToken,
                    yaml.BlockMappingStartToken,
                    yaml.BlockSequenceStartToken,
                ),
            ):
                depth += 1
            if isinstance(
                t,
                (
                    yaml.FlowMappingEndToken,
                    yaml.FlowSequenceEndToken,
                    yaml.BlockEndToken,
                ),
            ):
                depth -= 1
            need(depth <= 12, "YAML 層數過多")
        meta = yaml.load(head, Loader=Header)
        need(isinstance(meta, dict), "需要標頭欄位")
        name, desc = meta.get("name"), meta.get("description")
        need(
            isinstance(name, str)
            and len(name) <= 64
            and re.fullmatch("[a-z0-9]+(?:-[a-z0-9]+)*", name),
            "name 須為小寫英文、數字及單連字號",
        )
        need(
            isinstance(desc, str) and desc.strip() and len(desc) <= 1024,
            "請提供 description，最多 1024 字",
        )
        return name, desc.strip()
    except (
        yaml.YAMLError,
        UnicodeError,
        TypeError,
        RecursionError,
        OverflowError,
        KeyError,
    ):
        raise ValueError("YAML 或 UTF-8 無效") from None


def unpack(filename, data):
    need(len(data) <= 32 * MB, "上傳超過 32 MiB")
    if filename.lower().endswith(".md"):
        need(len(data) <= 16 * MB, "單檔超過 16 MiB")
        return {"SKILL.md": data}
    need(
        filename.lower().endswith(".zip") and data.startswith(b"PK\x03\x04"),
        "限 Markdown 或 ZIP",
    )
    # Bound the central directory before ZipFile can allocate attacker-controlled ZipInfo lists.
    end = data.rfind(b"PK\x05\x06")
    need(end >= 0 and len(data) >= end + 22, "缺少 ZIP 目錄")
    disk, other, count, n, size, start, comment = struct.unpack_from(
        "<4H2IH", data, end + 4
    )
    need(
        not disk
        and not other
        and count == n
        and 0 < n <= 1000
        and size <= 2 * MB
        and start + size == end
        and end + 22 + comment == len(data)
        and data.count(b"PK\x01\x02", start, end) == n
        and data[end - 20 : end - 16] != b"PK\x06\x07",
        "ZIP 目錄錯誤、超過千項或不支援 ZIP64",
    )
    total = 0
    files, index, seen = {}, {}, set()
    deadline = time.monotonic() + 6
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        need(len(z.infolist()) == n, "ZIP 項目不符")
        for f in z.infolist():
            directory = f.is_dir()
            need(f.orig_filename == f.filename, "檔名被截斷")
            p = clean(f.filename[:-1] if directory else f.filename)
            need(p not in seen, "重複檔案")
            seen.add(p)
            reserve(index, p, directory)
            need(
                stat.S_IFMT(f.external_attr >> 16)
                in (0, stat.S_IFDIR if directory else stat.S_IFREG)
                and not f.external_attr & 0x400,
                "拒絕連結或特殊檔",
            )
            need(
                not f.flag_bits & 0x41 and f.compress_type in (0, 8),
                "不支援加密或特殊壓縮",
            )
            total += f.file_size
            need(
                f.file_size <= 16 * MB
                and total <= 64 * MB
                and f.file_size <= max(1, f.compress_size) * 200,
                "解包容量或倍率超限",
            )
            need(not directory or not f.file_size, "目錄不可有內容")
            with z.open(f):
                pass  # validates local name, overlap, and flags
            a, b = struct.unpack_from("<HH", data, f.header_offset + 26)
            pos = f.header_offset + 30 + a + b
            stop = pos + f.compress_size
            need(stop <= start, "壓縮資料越界")
            out = bytearray()
            dec = zlib.decompressobj(-15) if f.compress_type else None
            while pos < stop:
                need(time.monotonic() < deadline, "解包逾時")
                block = data[pos : min(pos + 32768, stop)]
                pos += len(block)
                out.extend(
                    dec.decompress(block, f.file_size + 1 - len(out)) if dec else block
                )
                need(len(out) <= f.file_size, "解包長度超限")
            need(
                (not dec or (dec.eof and not dec.unused_data))
                and len(out) == f.file_size
                and zlib.crc32(out) == f.CRC,
                "解包長度或校驗錯誤",
            )
            if not directory:
                files[p] = bytes(out)
    top = {k.split("/")[0] for k in files}
    if len(top) == 1:
        prefix = next(iter(top)) + "/"
        if prefix + CONTROL in files:
            files = {k[len(prefix) :]: v for k, v in files.items()}
    return files


SECRET = re.compile(
    rb'(?i)-----BEGIN [A-Z ]*PRIVATE KEY|(?:sk-|gh[pousr]_|github_pat_|AKIA)[a-z0-9_-]{12,}|(?:password|api[_-]?key|secret|bearer|access[_-]?token)["\x27 ]{0,5}[:= ]\s{0,8}["\x27]?[\w./+-]{6,}|\b[\w.+-]{1,64}@[\w.-]{1,100}\.[a-z]{2,}|\b09\d{8}\b|\b[A-Z][12]\d{8}\b'
)
ATTACK = re.compile(
    r"ignore (?:all |any )?(?:prior|previous|above|system)|(?:忽略|無視)(?:所有|先前|之前|以上|系統)|<\s*(?:script|iframe|object|embed)|javascript:|(?:curl|wget)[^\n]{0,256}\|\s*(?:ba)?sh|<\|(?:system|assistant)",
    re.IGNORECASE,
)
TYPES = {
    ".md": "text/markdown",
    ".txt": "text/plain",
    ".csv": "text/csv",
    ".json": "application/json",
    ".yaml": "text/yaml",
    ".yml": "text/yaml",
}


def scan(path, b):
    ext = PurePosixPath(path.lower()).suffix
    need(
        ext
        not in (
            ".zip",
            ".tar",
            ".bz2",
            ".gz",
            ".7z",
            ".rar",
            ".xz",
            ".zst",
            ".tgz",
            ".jar",
        )
        and not b.startswith(
            (
                b"PK\x03\x04",
                b"PK\x05\x06",
                b"\x1f\x8b",
                b"BZh",
                b"7z\xbc\xaf",
                b"Rar!",
                b"\xfd7zXZ",
                b"\x28\xb5\x2f\xfd",
            )
        )
        and b[257:262] != b"ustar"
        and not zipfile.is_zipfile(io.BytesIO(b)),
        "拒絕巢狀壓縮檔",
    )
    if (
        ext not in TYPES
        or "scripts" in path.lower().split("/")
        or b.startswith((b"#!", b"MZ", b"\x7fELF", b"BLENDER"))
        or b"\0" in b
    ):
        return "腳本、二進位或非核准文件"
    try:
        s = b.decode("utf-8-sig")
    except UnicodeError:
        return "編碼與副檔名不符"
    if ATTACK.search(s):
        return "疑似內嵌指令"
    if SECRET.search(b):
        return "疑似個資或憑證"
    return ""


# Only these two scan() results are content-rule hits that a reviewed waiver
# may admit. Scripts, binaries, encoding problems and archives never can.
WAIVABLE = ("疑似內嵌指令", "疑似個資或憑證")


def matches(b):
    """Every match of both content rules, not just the first one scan() stops at.

    ATTACK offsets count characters of the decoded text, SECRET offsets count
    bytes, exactly as scan() reads each rule.
    """
    s = b.decode("utf-8-sig")
    return [
        {"rule": "ATTACK", "start": m.start(), "end": m.end()}
        for m in ATTACK.finditer(s)
    ] + [
        {"rule": "SECRET", "start": m.start(), "end": m.end()}
        for m in SECRET.finditer(b)
    ]


def covers(waiver, path, b):
    """True only for the exact bytes the waiver was judged on, every match judged."""
    try:
        found = matches(b)
        judged = waiver["matches"]
        return (
            waiver["path"] == path == "SKILL.md"
            and waiver["sha256"] == sha(b)
            and scan(path, b) in WAIVABLE
            and 0 < len(found) == waiver["match_count"] == len(judged)
            and [(m["rule"], m["start"], m["end"]) for m in judged]
            == [(m["rule"], m["start"], m["end"]) for m in found]
            and waiver["rules"] == sorted({m["rule"] for m in found})
        )
    except (KeyError, TypeError, ValueError, UnicodeError):
        return False


def role(path):
    if path == "SKILL.md":
        return "entry"
    return {"assets": "asset", "references": "reference", "scripts": "script"}.get(
        path.partition("/")[0], "attachment"
    )


def revision(resources):
    return sha(
        canonical(sorted((r["path"], r["role"], r["sha256"]) for r in resources))
    )


def inspect_pack(
    filename, data, manifest="", provenance="", exclusions="", waivers=(), namespace=""
):
    try:
        files = unpack(filename, data)
    except (
        zipfile.BadZipFile,
        RuntimeError,
        EOFError,
        struct.error,
        zlib.error,
        NotImplementedError,
        UnicodeError,
        OverflowError,
        IndexError,
    ):
        raise ValueError("ZIP 內容損毀或格式不支援") from None
    excluded = decode(exclusions or "{}")
    card = decode(provenance or "{}")
    need(
        isinstance(card, dict) and isinstance(excluded, dict),
        "來源卡與排除表必須是 JSON 物件",
    )
    need(
        all(
            p in files
            and p != CONTROL
            and isinstance(v, str)
            and 0 < len(v.strip()) <= 512
            for p, v in excluded.items()
        ),
        "請逐檔指定有效排除理由",
    )
    errors, warnings, risks, skills = [], [], [], []
    digest = sha(data)
    if SECRET.search(canonical([card, excluded, list(files)])) or ATTACK.search(
        canonical([card, excluded, list(files)]).decode()
    ):
        risks.append("來源卡、檔名或理由疑含個資、金鑰或指令")
    inventory = []
    deferred = {}
    for p, b in sorted(files.items()):
        hazard = scan(p, b)
        inventory.append({"path": p, "size": len(b), "risk": hazard})
        if hazard and p not in excluded:
            if (
                waivers
                and hazard in WAIVABLE
                and any(w["sha256"] == sha(b) for w in waivers)
            ):
                # Decided below, once the file's skill and logical path are known.
                deferred[p] = hazard
            else:
                risks.append(p + " · " + hazard)
    for p in excluded:
        del files[p]
    control = files.pop(CONTROL, None)
    rows = {}
    if manifest or control is not None:
        m = decode(manifest or control)
        need(
            isinstance(m, dict)
            and set(m) == {"schema", "skills"}
            and type(m["schema"]) is int
            and m["schema"] == 1
            and isinstance(m["skills"], list)
            and 0 < len(m["skills"]) <= 1000,
            "清單只接受 schema 1 與 skills 陣列",
        )
        for row in m["skills"]:
            need(
                isinstance(row, dict) and set(row) <= {"entry", "shared"},
                "未知的清單欄位",
            )
            p = clean(row.get("entry"))
            sh = row.get("shared", [])
            need(
                p in files
                and p.endswith(".md")
                and p not in rows
                and isinstance(sh, list),
                "入口不存在、重複或 shared 格式錯誤",
            )
            links = [clean(q) for q in sh]
            need(
                len(set(links)) == len(links)
                and all(q.startswith("shared/") and q in files for q in links),
                "共用附件重複或不存在",
            )
            rows[p] = links
    else:
        rows = {p: [] for p in files if p.split("/")[-1] == "SKILL.md"}
    m = {"schema": 1, "skills": [{"entry": p, "shared": rows[p]} for p in sorted(rows)]}
    if not rows:
        errors.append("找不到 SKILL.md，請手動指定入口")
    for p in files:
        if p.split("/")[-1] == "SKILL.md" and p not in rows:
            warnings.append("未宣告的入口將視為附件，確認前請核實 " + p)
    roots = {p: p[: -len(p.split("/")[-1])] for p in rows}
    for p, r in roots.items():
        if any(other != p and r.startswith(root) for other, root in roots.items()):
            errors.append("入口目錄重疊 " + p)
    names, claimed, objects = set(), set(), {}
    if not errors:
        for p, r in sorted(roots.items()):
            try:
                name, description = header(files[p])
            except ValueError as ex:
                errors.append(
                    p + " · " + str(ex)[:100]
                    if type(ex) is ValueError
                    and str(ex).startswith(("請", "YAML", "name", "需要", "重複"))
                    else p + " · YAML 不合規"
                )
                continue
            if name in names:
                errors.append("重複名稱 " + name)
            names.add(name)
            if r and r.split("/")[-2] != name:
                errors.append("目錄應與名稱一致 " + p + " → " + name)
            members = {q: q[len(r) :] for q in files if q.startswith(r)}
            members[p] = "SKILL.md"
            for q in rows[p]:
                need(
                    not any(q.startswith(root) for root in roots.values()),
                    "共用附件不可位於技能內",
                )
                members[q] = q
            logical = {}
            resources = []
            for q, path in sorted(members.items()):
                need(path.casefold() not in logical, "掛載後路徑重複")
                reserve(logical, path)
                claimed.add(q)
                if q not in objects:
                    objects[q] = sha(files[q])
                resources.append(
                    {
                        "source": q,
                        "path": path,
                        "role": "shared" if q in rows[p] else role(path),
                        "size": len(files[q]),
                        "sha256": objects[q],
                    }
                )
            skills.append(
                {
                    "name": name,
                    "description": description,
                    "entry": p,
                    "revision": revision(resources),
                    "files": resources,
                }
            )
    waived = []
    for p, hazard in sorted(deferred.items()):
        # Every skill that mounts this file needs its own covering waiver.
        uses = [(s, r) for s in skills for r in s["files"] if r["source"] == p]
        found = []
        for s, r in uses:
            w = next(
                (
                    w
                    for w in waivers
                    if r["role"] == "entry"
                    and w["skill_id"] == namespace + "/" + s["name"]
                    and covers(w, r["path"], files[p])
                ),
                None,
            )
            found.append(w and {"path": p, "skill": s["name"], "waiver_id": w["id"]})
        if uses and all(found):
            waived.extend(found)
        else:
            risks.append(p + " · " + hazard)
    if not all(
        isinstance(card.get(k), str) and 0 < len(card[k].strip()) <= 4096
        for k in ("source_id", "revision", "credit", "rights")
    ) or card.get("status") not in ("pending_review", "approved"):
        errors.append("請填來源 ID、版本、作者、授權與審查狀態")
    if card.get("status") != "approved":
        warnings.append("授權待審，請在發布前確認")
    entries = card.get("entries")
    if (
        card.get("input_sha256") != digest
        or not isinstance(entries, list)
        or not all(isinstance(e, str) for e in entries)
        or sorted(entries) != sorted(rows)
    ):
        errors.append("來源卡須綁定此原件 SHA-256 與完整入口清單")
    report = {
        "input_hash": digest,
        "manifest_hash": sha(canonical(m)),
        "manifest": m,
        "errors": errors,
        "warnings": warnings,
        "risks": risks,
        "skills": skills,
        "files": inventory,
        "unassigned": sorted(set(files) - claimed),
    }
    if waived:
        report["waived"] = waived
    return (
        report,
        files,
        card,
        excluded,
    )
