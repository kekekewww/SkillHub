"""Local-only smoke test. Run in a dedicated native Python environment."""

import argparse
import json
import os
import time
from pathlib import Path


def main():
    p = argparse.ArgumentParser()
    p.add_argument("snapshot", type=Path)
    p.add_argument("--device", choices=["cpu", "mps"], default="cpu")
    args = p.parse_args()
    root = args.snapshot.resolve(strict=True)
    if not (root / "config.json").is_file():
        p.error("Pass a complete local model snapshot")
    os.environ.update(
        HF_HUB_OFFLINE="1",
        TRANSFORMERS_OFFLINE="1",
        HF_HUB_DISABLE_TELEMETRY="1",
        PYTORCH_ENABLE_MPS_FALLBACK="0",
    )
    import torch
    from sentence_transformers import SentenceTransformer

    if args.device == "mps" and not torch.backends.mps.is_available():
        raise RuntimeError("MPS unavailable")
    start = time.perf_counter()
    model = SentenceTransformer(
        str(root),
        device=args.device,
        local_files_only=True,
        trust_remote_code=False,
        config_kwargs={"vision_config": None, "audio_config": None},
        model_kwargs={"dtype": torch.float32},
    )
    if "SearchQuery" not in model.prompts:
        raise RuntimeError("Verify snapshot, prompt mapping and package versions")
    if next(model.parameters()).device.type != args.device or any(
        p.is_floating_point() and p.dtype != torch.float32 for p in model.parameters()
    ):
        raise RuntimeError("Unexpected device or dtype")
    loaded = time.perf_counter()
    opts = {
        "convert_to_tensor": True,
        "normalize_embeddings": True,
        "show_progress_bar": False,
    }
    docs = [
        "title: three-orbit | text: Three.js 模型拖曳旋轉與相機角度限制",
        "title: wav-export | text: 將混音音軌轉成 WAV 音檔",
    ]
    qs = ["怎麼讓網頁上的立體模型用手指旋轉？", "Export a WAV audio mix"]
    q = model.encode(qs, prompt_name="SearchQuery", **opts).cpu().float()
    d = model.encode(docs, prompt="", **opts).cpu().float()
    for m in (q, d):
        if (
            m.shape != (2, 768)
            or not torch.isfinite(m).all()
            or (m.norm(dim=1) - 1).abs().max() > 0.001
        ):
            raise ValueError("Vector contract failed")
    sims = q @ d.T
    ok = sims.argmax(1).tolist() == [0, 1]
    print(
        json.dumps(
            {
                "device": args.device,
                "dtype": "float32",
                "dimension": 768,
                "load_s": loaded - start,
                "first_pair_batch_s": time.perf_counter() - loaded,
                "similarity": sims.tolist(),
                "smoke_pass": ok,
            },
            indent=2,
        )
    )
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
