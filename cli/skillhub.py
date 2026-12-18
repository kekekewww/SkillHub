"""Local-only, stdlib SkillHub JSON client."""

import argparse
import http.client
import io
import json
import os
import re
import secrets
import stat
import sys
import zipfile
from pathlib import Path

ROUTES = {
    "search": ("search", "reader", "manager"),
    "browse": ("browse", "reader", "manager", "reviewer"),
    "resolve_task": ("resolve", "manager"),
    "load_skill": ("load", "worker", "manager"),
    "read_resource": ("resources/read", "worker", "manager"),
    "usage": ("usage", "worker", "report"),
    "gap": ("resolve", "worker"),
    "grants": ("grants", "manager"),
    "catalog": (
        "catalog",
        "reader",
        "manager",
        "reviewer",
        "publisher",
        "importer",
        "auditor",
    ),
    "index": ("index", "manager"),
    "decide": ("decide", "manager"),
    "preview": ("imports", "importer"),
    "confirm": ("imports", "importer"),
    "review": ("reviews", "reviewer"),
    "release": ("releases", "publisher"),
}
BASE = Path.home() / ".config/skillhub-local"
MB = 1 << 20


def check(ok, reason):
    if not ok:
        raise ValueError(reason)


def read(path, limit, dir_fd=None, private=False):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dir_fd)
    with os.fdopen(fd, "rb") as f:
        info = os.fstat(fd)
        check(stat.S_ISREG(info.st_mode) and info.st_size <= limit, "file")
        if private:
            check(
                info.st_uid == os.getuid() and not info.st_mode & 0o077, "permissions"
            )
        data = f.read(limit + 1)
        check(len(data) <= limit, "size")
        return data


def folder(path):
    data = io.BytesIO()
    path = Path(path)
    check(
        path.name not in ("", "..", ".") and path.resolve() == path.absolute(), "folder"
    )
    count = 0
    with zipfile.ZipFile(data, "w", allowZip64=False) as z:

        def add(folder_name, prefix, parent=None):
            nonlocal count
            fd = os.open(
                folder_name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent
            )
            try:
                with os.scandir(fd) as entries:
                    names = []
                    for e in entries:
                        count += 1
                        check(count <= 1000, "members")
                        names.append(e.name)
                for name in sorted(names):
                    key = prefix + name
                    check(
                        len(key) <= 512
                        and key.count("/") < 40
                        and not name.startswith(".")
                        and "\\" not in key
                        and ":" not in key,
                        "path",
                    )
                    mode = os.stat(name, dir_fd=fd, follow_symlinks=False).st_mode
                    if stat.S_ISDIR(mode):
                        add(name, key + "/", fd)
                    else:
                        check(stat.S_ISREG(mode), "special")
                        z.writestr(zipfile.ZipInfo(key), read(name, 16 * MB, fd))
                        check(data.tell() <= 32 * MB, "size")
            finally:
                os.close(fd)

        add(path, "" if (path / "skillpack.json").is_file() else path.name + "/")
    check(0 < len(z.filelist) and data.tell() <= 32 * MB, "size")
    return data.getvalue()


def multipart(args, headers):
    check(args.file and args.provenance and not args.input, "upload")
    path = Path(args.file)
    is_dir = path.is_dir()
    check(is_dir or path.suffix.lower() in (".md", ".zip"), "file")
    raw = folder(path) if is_dir else read(path, 32 * MB)
    filename = "folder.zip" if is_dir else "upload" + path.suffix.lower()
    boundary = secrets.token_hex(32)
    headers["Content-Type"] = "multipart/form-data; boundary=" + boundary
    parts = []

    def part(k, v):
        parts.extend(
            [
                (
                    "--"
                    + boundary
                    + '\r\nContent-Disposition: form-data; name="'
                    + k
                    + '"\r\n\r\n'
                ).encode(),
                v,
                b"\r\n",
            ]
        )

    part('file"; filename="' + filename, raw)
    if args.namespace is not None:
        part("namespace", args.namespace.encode("ascii"))
    for field in ("provenance", "manifest", "exclusions"):
        if getattr(args, field):
            part(field, read(getattr(args, field), 262144).decode("utf-8").encode())
    if args.command == "confirm":
        check(
            args.preview_id and re.fullmatch(r"[a-zA-Z0-9_.:-]{1,128}", args.key or ""),
            "confirmation",
        )
        headers["Idempotency-Key"] = args.key
        part("confirm", args.preview_id.encode("ascii"))
    else:
        check(not args.preview_id and not args.key, "preview")
    return b"".join(parts) + ("--" + boundary + "--\r\n").encode()


def request(argv):
    p = argparse.ArgumentParser(allow_abbrev=False)
    p.add_argument("command", choices=list(ROUTES))
    for name in (
        "role",
        "namespace",
        "input",
        "file",
        "provenance",
        "manifest",
        "exclusions",
        "preview-id",
        "key",
    ):
        p.add_argument("--" + name)
    a = p.parse_args(argv)
    route, *roles = ROUTES[a.command]
    role = a.role or roles[0]
    check(role in roles, "role")
    headers = {"Content-Type": "application/json"}
    body = None
    if a.namespace is not None:
        check(re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,31}", a.namespace), "namespace")
    if route == "imports":
        body = multipart(a, headers)
    else:
        check(
            not any(
                [a.file, a.provenance, a.manifest, a.exclusions, a.preview_id, a.key]
            ),
            "flags",
        )
        if a.input:
            check(route != "catalog", "input")
            body = (
                sys.stdin.buffer.read(2 * MB + 1)
                if a.input == "-"
                else read(a.input, 2 * MB)
            )
            check(len(body) <= 2 * MB and isinstance(json.loads(body), dict), "json")
        else:
            check(route in ("index", "catalog"), "input")
        if a.namespace is not None:
            if body is None:
                route += "?namespace=" + a.namespace
            else:
                check(route in ("resolve", "index", "search"), "namespace")
                values = json.loads(body)
                check("namespace" not in values, "namespace")
                values["namespace"] = a.namespace
                body = json.dumps(values, ensure_ascii=False, allow_nan=False).encode()
                check(len(body) <= 2 * MB, "size")
    key = read(BASE / (role + ".token"), 4096, private=True).strip()
    check(re.fullmatch(rb"[!-~]+", key), "credential")
    headers["Authorization"] = "Bearer " + key.decode("ascii")
    conn = http.client.HTTPConnection("127.0.0.1", 18770, timeout=35)
    try:
        conn.request(
            "POST" if body is not None else "GET", "/v1/" + route, body, headers
        )
        response = conn.getresponse()
        check(not 300 <= response.status < 400, "redirect")
        data = response.read(32 * MB + 1)
        check(len(data) <= 32 * MB and key not in data, "response")
        if response.status != 200:
            return {
                "status": response.status,
                "retryable": response.status in (429, 503),
                "code": "hub_error",
            }, 1
        return json.loads(data), 0
    finally:
        conn.close()


def main(argv):
    try:
        result, status = request(argv)
    except (
        ValueError,
        OSError,
        RecursionError,
        http.client.HTTPException,
        zipfile.LargeZipFile,
    ):
        result, status = (
            {
                "code": "local_error",
                "message": "請檢查參數、輸入檔、角色權限及本機服務。",
            },
            2,
        )
    print(json.dumps(result, ensure_ascii=False, allow_nan=False))
    return status


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
