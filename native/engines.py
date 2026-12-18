import hashlib
import json
import math
import os
from pathlib import Path

os.environ.update(
    HF_HUB_OFFLINE="1",
    TRANSFORMERS_OFFLINE="1",
    HF_HUB_DISABLE_TELEMETRY="1",
    PYTORCH_ENABLE_MPS_FALLBACK="0",
    HF_HOME=str(Path("cache/hf").resolve()),
    TOKENIZERS_PARALLELISM="false",
)
profiles = {
    "embed": "eg2-f9972ac2-f32-cpu-768-l2-title-v1",
    "decide": "pplx13-d06fb3f2-ippon-bf16-v1",
}


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def verify(kind):
    root = Path("cache", kind).resolve(strict=True)
    spec = json.loads(Path("models.lock.json").read_text())[kind]
    if spec["profile_id"] != profiles[kind] or spec["uv_sha256"] != sha(
        Path(kind, "uv.lock")
    ):
        raise RuntimeError("wrong engine")
    for name, digest in spec["sha256"].items():
        path = root / name
        if path.resolve() != path or sha(path) != digest:
            raise RuntimeError(f"checksum mismatch {name}")
    if {str(f.relative_to(root)) for f in root.rglob("*") if f.is_file()} != set(
        spec["sha256"]
    ):
        raise RuntimeError("unexpected file")
    return root


def embed(root, device):
    import torch
    from sentence_transformers import SentenceTransformer

    if device == "cpu":
        torch.set_num_threads(min(6, torch.get_num_threads()))
    model = SentenceTransformer(
        str(root),
        device=device,
        local_files_only=True,
        trust_remote_code=False,
        config_kwargs={"vision_config": None, "audio_config": None},
        model_kwargs={"dtype": torch.float32},
    )
    if any(
        p.device.type != device or p.is_floating_point() and p.dtype != torch.float32
        for p in model.parameters()
    ):
        raise RuntimeError("device/dtype")

    def infer(data):
        if set(data) != {"purpose", "texts"} or data["purpose"] not in (
            "document",
            "query",
        ):
            raise ValueError()
        texts = data["texts"]
        if (
            type(texts) != list
            or not 1 <= len(texts) <= 64
            or any(type(s) != str or not s.strip() or len(s) > 32768 for s in texts)
        ):
            raise ValueError()
        query = data["purpose"] == "query"
        if not query:
            texts = [
                t
                if t.startswith("title: ") and " | text: " in t
                else model.prompts["Document"] + t
                for t in texts
            ]
        opts = {"prompt_name": "SearchQuery"} if query else {"prompt": ""}
        vec = model.encode(
            texts,
            convert_to_tensor=True,
            normalize_embeddings=True,
            show_progress_bar=False,
            batch_size=4,
            **opts,
        ).cpu()
        if (
            vec.dtype != torch.float32
            or vec.shape != (len(texts), 768)
            or not torch.isfinite(vec).all()
            or (vec.norm(dim=1) - 1).abs().max() > 0.001
        ):
            raise RuntimeError("bad embedding")
        return {"vectors": vec.tolist()}

    return infer


def validate(request):
    if (
        type(request) != dict
        or set(request) != {"state", "questions"}
        or set(request["questions"]) != {"pick"}
    ):
        raise ValueError()
    pick = request["questions"]["pick"]
    if set(pick) != {"type", "instructions", "criteria"} or pick["type"] != "choice":
        raise ValueError()
    if not {"NONE"} < set(pick["criteria"]) <= {"A", "B", "C", "D", "E", "NONE"}:
        raise ValueError()
    if any(
        type(s) != str or not s.strip() or len(s) > 4096
        for s in [request["state"], pick["instructions"], *pick["criteria"].values()]
    ):
        raise ValueError()


def engine(kind, device="cpu"):
    root = verify(kind)
    return embed(root, device) if kind == "embed" else decide(root)


def decide(root):
    import mlx.core as mx
    from ippon import Decider

    dec = Decider.load(
        root, precision="bf16", keep_awake=None, answer_cache=0, pin_memory=False
    )
    if (
        dec.precision != "bf16"
        or dec.adapter != "perplexity/pplx-decider"
        or dec.details["temperature"] != 1.3302962111834522
        or mx.default_device() != mx.gpu
    ):
        raise RuntimeError("unexpected decision engine")

    def infer(request):
        validate(request)
        answer = dec.systemone(request)["answers"]["pick"]
        scores = answer["probabilities"]
        if (
            set(scores) != set(request["questions"]["pick"]["criteria"])
            or not all(math.isfinite(v) and 0 <= v <= 1 for v in scores.values())
            or abs(sum(scores.values()) - 1) > 0.001
            or answer["choice"] not in scores
            or scores[answer["choice"]] + 0.001 < max(scores.values())
        ):
            raise RuntimeError("bad decision")
        return {"scores": scores}

    infer.details = dec.details
    return infer
