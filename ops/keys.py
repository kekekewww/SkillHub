"""Provision distinct local identities once. Mount only digests."""

import os, hashlib, json, secrets
from pathlib import Path

os.umask(0o077)
root = Path.home() / ".config/skillhub-local"
root.mkdir(mode=0o700, parents=True, exist_ok=True)
assert not root.is_symlink() and not root.stat().st_mode & 0o077
out = {}
for role in "reader manager importer reviewer publisher auditor embed decide worker report".split():
    p = root / (role + ".token")
    if not p.exists():
        with p.open("x") as f:
            f.write(secrets.token_urlsafe(48))
    assert not p.is_symlink() and not p.stat().st_mode & 0o077
    out[role] = hashlib.sha256(p.read_bytes()).hexdigest()
assert len(set(out.values())) == len(out)
p = root / "auth.json"
if p.exists():
    assert json.loads(p.read_text()) == out
else:
    with p.open("x") as f:
        json.dump(out, f)
    p.chmod(0o444)
