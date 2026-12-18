import http.client, json
from pathlib import Path


def call(role, path, data=None):
    if role not in (
        "manager",
        "reader",
        "importer",
        "reviewer",
        "publisher",
        "auditor",
    ):
        raise SystemExit("invalid role")
    token = (
        (Path.home() / ".config/skillhub-local" / f"{role}.token").read_text().strip()
    )
    c = http.client.HTTPConnection("127.0.0.1", 18770, timeout=12)
    c.request(
        "GET" if data is None else "POST",
        path,
        None if data is None else json.dumps(data),
        {"Authorization": "Bearer " + token, "Content-Type": "application/json"},
    )
    r = c.getresponse()
    if r.status != 200:
        raise SystemExit(f"Hub HTTP {r.status}")
    print(json.dumps(json.load(r), ensure_ascii=False, indent=2))
