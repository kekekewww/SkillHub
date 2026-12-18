import concurrent.futures as cf
import hashlib
import json
import pathlib
import subprocess
import time

sources = {
    "embed": ("google/embeddinggemma-2", "f9972ac22e696a105c482202646979e33e4b5a1e"),
    "decide": (
        "perplexity-ai/pplx-decider-flash-v1.3",
        "d06fb3f2d97e0a52325a0d463c450cf0338f44fe",
    ),
}


def curl(url, *args):
    return subprocess.check_output(
        [
            "curl",
            "--proto",
            "=https",
            "-fsSL",
            "--retry",
            "5",
            "--retry-all-errors",
            url,
            *args,
        ]
    )


def fetch(task):
    name, repo, rev, f = task
    filename = f["rfilename"]
    path = pathlib.Path("cache", name, filename)
    assert path.resolve().is_relative_to(pathlib.Path("cache", name).resolve())
    path.parent.mkdir(exist_ok=True, parents=True)
    if not path.exists() or path.stat().st_size != f["size"]:
        print(time.ctime(), "start", path, flush=True)
        curl(
            f"https://huggingface.co/{repo}/resolve/{rev}/{filename}",
            "-C",
            "-",
            "-o",
            str(path),
        )
    assert path.stat().st_size == f["size"]
    with path.open("rb") as stream:
        sha = hashlib.file_digest(stream, "sha256").hexdigest()
    if "lfs" in f:
        assert sha == f["lfs"]["sha256"]
    else:
        assert (
            hashlib.sha1(b"blob %d\0" % f["size"] + path.read_bytes()).hexdigest()
            == f["blobId"]
        )
    print(time.ctime(), "checked", path, flush=True)
    return name, filename, sha


if __name__ == "__main__":
    tasks = []
    for name, (repo, rev) in sources.items():
        meta = json.loads(
            curl(f"https://huggingface.co/api/models/{repo}/revision/{rev}?blobs=true")
        )
        assert (
            meta["sha"] == rev
            and not meta["gated"]
            and meta["cardData"]["license"] == "apache-2.0"
        )
        tasks.extend(
            (name, repo, rev, f)
            for f in meta["siblings"]
            if not f["rfilename"].startswith(("locate-span/", "source/"))
        )
    hashes = {k: {} for k in sources}
    with cf.ThreadPoolExecutor(8) as pool:
        for name, file, sha in pool.map(
            fetch, sorted(tasks, key=lambda t: -t[-1]["size"])
        ):
            hashes[name][file] = sha
    pathlib.Path("proof/checksums.json").write_text(json.dumps(hashes, indent=2))
