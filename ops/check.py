"""Read-only local deployment smoke check. Never print response bodies or tokens."""

import http.client, subprocess, json, socket
from pathlib import Path


def docker(*cmd):
    return subprocess.check_output(
        ["docker", "--context", "orbstack", *cmd], text=True
    ).strip()


container = "skillhub-local-hub-1"
cfg = json.loads(docker("inspect", container))[0]
assert cfg["Config"]["User"] == "10001:10001" and cfg["HostConfig"]["ReadonlyRootfs"]
assert cfg["NetworkSettings"]["Ports"] == {
    "8080/tcp": [{"HostIp": "127.0.0.1", "HostPort": "18770"}]
}
assert set(cfg["HostConfig"]["CapDrop"]) == {"ALL"}
print(
    "arm/OS/sqlite",
    docker(
        "exec",
        container,
        "python",
        "-c",
        "import platform,sqlite3;print(platform.machine(),platform.system(),sqlite3.sqlite_version)",
    ),
)
print(
    "image",
    cfg["Config"]["Image"],
    "uid",
    cfg["Config"]["User"],
    "root read-only",
    "port loopback only",
)


def check(path, role="", headers=None, status=200, method="GET"):
    h = headers or {}
    if role:
        h["Authorization"] = (
            "Bearer "
            + (Path.home() / ".config/skillhub-local" / f"{role}.token")
            .read_text()
            .strip()
        )
    c = http.client.HTTPConnection("127.0.0.1", 18770, timeout=5)
    c.request(method, path, b"{}" if method == "POST" else None, h)
    res = c.getresponse()
    assert res.status == status, (path, res.status)
    c.close()
    print(method, path, role or "anonymous", status)


check("/readyz")
check("/v1/catalog", "reader")
check("/v1/catalog", "worker", status=403)
check("/v1/audit", "auditor")
check("/v1/catalog", status=401)
check("/v1/catalog", "reader", {"Origin": "http://external.invalid"}, 403)
check("/v1/catalog", "reader", {"Host": "skillhub-local-hub-1.orb.local"}, 403)
for p in [
    "imports",
    "grants",
    "resolve",
    "load",
    "resources/read",
    "usage",
    "reviews",
    "releases",
    "index",
    "decide",
    "jobs/claim",
    "jobs/complete",
    "pair/approve",
    "embed/probe",
]:
    check("/v1/" + p, status=401, method="POST")
ip = next(iter(cfg["NetworkSettings"]["Networks"].values()))["IPAddress"]
for host in [ip, "skillhub-local-hub-1.orb.local"]:
    try:
        c = http.client.HTTPConnection(host, 8080, timeout=2)
        c.request("GET", "/v1/catalog")
        res = c.getresponse()
        assert res.status in (401, 403)
        print(host, "no authorization", res.status)
    except OSError:
        print(host, "unreachable")
with socket.create_connection(("127.0.0.1", 18770), timeout=2) as s:
    s.sendall(b"GET /v1/catalog HTTP/1.1\r\nConnection: close\r\n\r\n")
    assert s.recv(64).startswith((b"HTTP/1.1 400", b"HTTP/1.1 403"))
    print("missing Host rejected")
