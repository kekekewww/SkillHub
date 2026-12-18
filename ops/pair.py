"""Open SkillHub on this Mac, or approve a browser's public pairing code.

No secret belongs in argv, stdout, stderr, the clipboard, or a temporary file.
"""

import ctypes
import http.client
import json
import os
import re
import stat
import sys
from pathlib import Path

ROLES = ("reader", "manager", "reviewer", "importer", "publisher", "auditor")


def credential(role):
    if role not in ROLES:
        raise ValueError
    directory = os.open(
        Path.home() / ".config" / "skillhub-local",
        os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY,
    )
    try:
        meta = os.fstat(directory)
        if meta.st_uid != os.getuid() or meta.st_mode & 0o077:
            raise ValueError
        fd = os.open(
            role + ".token",
            os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
            dir_fd=directory,
        )
    finally:
        os.close(directory)
    with os.fdopen(fd, "rb") as src:
        meta = os.fstat(src.fileno())
        if (
            not stat.S_ISREG(meta.st_mode)
            or meta.st_uid != os.getuid()
            or meta.st_mode & 0o077
            or meta.st_size > 4096
        ):
            raise ValueError
        key = src.read(4097).strip()
    if not re.fullmatch(rb"[!-~]{1,4096}", key):
        raise ValueError
    return key


def issue(role, code=None):
    if code is not None and not re.fullmatch("[0-9a-f]{12}", code):
        raise ValueError
    key = credential(role)
    conn = http.client.HTTPConnection("127.0.0.1", 18770, timeout=12)
    try:
        conn.request(
            "POST",
            "/v1/pair/approve" if code else "/v1/pair/ticket",
            json.dumps({"code": code} if code else {}),
            {
                "Content-Type": "application/json",
                "Authorization": "Bearer " + key.decode("ascii"),
            },
        )
        reply = conn.getresponse()
        if reply.status != 200:
            raise ValueError
        data = reply.read(4097)
        if len(data) > 4096 or key in data:
            raise ValueError
        value = json.loads(data)
        if code:
            if value.get("approved") is not True:
                raise ValueError
            return
        ticket = value["ticket"]
        if value["actor"] != role or not re.fullmatch("[A-Za-z0-9_-]{43}", ticket):
            raise ValueError
        if ticket.encode() == key:
            raise ValueError
        return ticket
    finally:
        conn.close()


def open_local(ticket):
    # macOS LaunchServices receives the URL in process memory. Shelling out to
    # 'open' or using webbrowser.open() would put the ticket on a command line.
    if sys.platform != "darwin" or not re.fullmatch("[A-Za-z0-9_-]{43}", ticket):
        raise ValueError
    cf = ctypes.CDLL(
        "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation"
    )
    ls = ctypes.CDLL("/System/Library/Frameworks/CoreServices.framework/CoreServices")
    ptr = ctypes.c_void_p
    cf.CFURLCreateWithBytes.argtypes = [
        ptr,
        ctypes.c_char_p,
        ctypes.c_long,
        ctypes.c_uint32,
        ptr,
    ]
    cf.CFURLCreateWithBytes.restype = ptr
    cf.CFRelease.argtypes = [ptr]
    cf.CFRelease.restype = None
    ls.LSOpenCFURLRef.argtypes = [ptr, ctypes.POINTER(ptr)]
    ls.LSOpenCFURLRef.restype = ctypes.c_int32
    url = b"http://127.0.0.1:18770/#ticket=" + ticket.encode("ascii")
    ref = cf.CFURLCreateWithBytes(None, url, len(url), 0x08000100, None)
    if not ref:
        raise ValueError
    try:
        if ls.LSOpenCFURLRef(ref, None) != 0:
            raise ValueError
    finally:
        cf.CFRelease(ref)


def main(argv):
    role = argv[0] if argv else "reader"
    if len(argv) > 2 or role not in ROLES:
        print("使用方式：ops/pair.py [身分 [瀏覽器配對碼]]", file=sys.stderr)
        return 2
    try:
        if len(argv) == 2:
            issue(role, argv[1])
            print("配對已核准，請回原頁確認身分。")
        else:
            open_local(issue(role))
            print("已請預設瀏覽器開啟 SkillHub。請在頁面確認身分，連結限用一次。")
        return 0
    except (
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        OSError,
        http.client.HTTPException,
        ctypes.ArgumentError,
        RecursionError,
    ):
        print("無法配對。請核對本機服務、身分及有效時間，再重新配對。", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
