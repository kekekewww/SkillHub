"""Poll one authenticated loopback queue, never forward credentials or content."""

import fcntl
import http.client
import json
import math
import os
import sys
import time
from pathlib import Path

from engines import engine, profiles


def post(kind, endpoint, body):
    token = Path.home() / ".config/skillhub-local" / f"{kind}.token"
    if (
        token.is_symlink()
        or token.stat().st_mode & 0o077
        or token.stat().st_uid != os.getuid()
    ):
        raise PermissionError()
    client = http.client.HTTPConnection("127.0.0.1", 18770, timeout=4)
    try:
        client.request(
            "POST",
            "/v1/jobs/" + endpoint,
            json.dumps(body, allow_nan=False).encode(),
            {
                "Content-Type": "application/json",
                "Authorization": "Bearer " + token.read_text().strip(),
            },
        )
        reply = client.getresponse()
        data = reply.read(2**20 + 1)
        if reply.status == 204:
            return
        if not 200 <= reply.status < 300:
            raise RuntimeError(f"HTTP {reply.status}")
        if len(data) > 2**20:
            raise ValueError()
        return json.loads(data) if data else None
    finally:
        client.close()


def run_one(kind, infer, job):
    if job["kind"] != kind or job["profile_id"] != profiles[kind]:
        raise ValueError()
    out = {k: job[k] for k in ("job_id", "lease_id", "input_hash", "profile_id")}
    deadline = job["deadline"]
    if not math.isfinite(deadline) or time.time() >= deadline:
        return "expired_before"
    try:
        out["result"] = infer(job["input"])
    except Exception as e:  # noqa: BLE001 - keep model exceptions out of job logs
        out["error"] = (
            "invalid_input" if isinstance(e, ValueError) else "inference_failed"
        )
    if time.time() >= deadline:
        return "expired_after"
    post(kind, "complete", out)
    return out.get("error", "complete")


def record(kind, event, **kw):
    print(json.dumps(dict(epoch=time.time(), kind=kind, event=event, **kw)), flush=True)


if __name__ == "__main__":
    kind = sys.argv[1]
    assert kind in profiles
    guard = open(f"cache/{kind}.guard", "w")  # noqa: SIM115 - exclusive lock for lifetime of process
    fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
    Path(f"cache/{kind}.pid").write_text(str(os.getpid()))
    start = time.perf_counter()
    infer = engine(kind)
    record(kind, "loaded", load_s=time.perf_counter() - start, profile=profiles[kind])
    delay = 1
    while True:
        try:
            job = post(
                kind,
                "claim",
                {
                    "kind": kind,
                    "profile_id": profiles[kind],
                    "batch": 1,
                    "max_wait_ms": 1000,
                },
            )
            if not job:
                time.sleep(0.01)
            else:
                start = time.perf_counter()
                timing = {}

                def measured(data, timing=timing):
                    t = time.perf_counter()
                    result = infer(data)
                    timing["model_ms"] = (time.perf_counter() - t) * 1000
                    return result

                record(
                    kind,
                    run_one(kind, measured, job),
                    seconds=time.perf_counter() - start,
                    queue_ms=job.get("queue_ms"),
                    purpose=job["input"].get("purpose", "pick"),
                    **timing,
                )
            delay = 1
        except Exception as e:  # noqa: BLE001 - keep model exceptions out of job logs
            record(kind, "retry", reason=type(e).__name__, delay=delay)
            time.sleep(delay)
            delay = min(15, delay * 2)
