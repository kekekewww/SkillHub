"""Build the model manifest only after upstream blob checks, before offline verification."""

import collections
import json
import platform
import struct
import subprocess
import tomllib
from pathlib import Path

from engines import profiles, sha
from fetch import sources


def data(path):
    return json.loads(Path(path).read_text())


lock = {
    "machine": {
        "machine": platform.machine(),
        "os": platform.mac_ver()[0],
        "chip": subprocess.check_output(
            ["sysctl", "-n", "machdep.cpu.brand_string"], text=True
        ).strip(),
    },
    "proof": "proof/",
    "network": "offline checkpoint. Inference tests deny network-outbound. Worker contacts loopback Hub only.",
}
for name, files in data("proof/checksums.json").items():
    root = Path("cache", name)
    repo, rev = sources[name]
    pkg = Path(name, "uv.lock")
    counts = {}
    for f in root.glob("*.safetensors"):
        with f.open("rb") as src:
            size = struct.unpack("<Q", src.read(8))[0]
            rows = json.loads(src.read(size))
            counts[f.name] = dict(
                collections.Counter(
                    v["dtype"] for k, v in rows.items() if k != "__metadata__"
                )
            )
    lock[name] = {
        "repo": repo,
        "revision": rev,
        "license": "Apache-2.0",
        "profile_id": profiles[name],
        "sha256": files,
        "tensor_types": counts,
        "uv_sha256": sha(pkg),
        "python": "3.12.16",
        "source": "https://pypi.org/simple",
        "packages": {
            p["name"]: p["version"]
            for p in tomllib.loads(pkg.read_text())["package"]
            if p["name"]
            in (
                "ippon",
                "mlx",
                "mlx-metal",
                "torch",
                "transformers",
                "sentence-transformers",
                "tokenizers",
                "huggingface-hub",
            )
        },
    }
    if name == "embed":
        assert data(root / "config.json")["architectures"] == ["EmbeddingGemma2Model"]
        lock[name].update(
            engine="SentenceTransformer text only",
            device="cpu",
            dtype="float32",
            dimension=768,
            normalize="L2",
            prompt=data(root / "config_sentence_transformers.json")["prompts"],
            title="title: {title} | text: {content}",
            chunk="Hub-provided texts v1, no additional splitting",
        )
    else:
        manifest = data(root / "release-manifest.json")
        assert manifest["repo_id"] == repo
        differences = [
            n
            for n, v in manifest["files"].items()
            if n in files and v["sha256"] != files[n]
        ]
        assert set(differences) <= {"NOTICE", "README.md"}
        ref = Path(
            "decide/.venv/lib/python3.12/site-packages/ippon/references/perplexity/pplx-decider-flash-v1.3.json.gz"
        )
        import gzip

        reference = json.loads(gzip.decompress(ref.read_bytes()))
        assert (
            reference["model"] == {"repo": repo, "revision": rev}
            and not reference["tokens_only"]
        )
        assert (
            data(root / "decision_config.json")["temperature"]
            == manifest["temperature"]
            == 1.3302962111834522
        )
        lock[name].update(
            engine="Ippon MLX",
            device="gpu",
            dtype="bf16",
            prompt=data(root / "joint_config.json"),
            temperature=manifest["temperature"],
            upstream_manifest_differences=differences,
            reference={
                "sha256": sha(ref),
                "bound": reference["bound"],
                "requests": len(reference["requests"]),
                "maker": reference["maker"],
            },
        )
Path("models.lock.json").write_text(json.dumps(lock, indent=2) + "\n")
