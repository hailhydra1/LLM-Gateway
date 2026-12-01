"""Which embedding model files we use, and how to get them.

`python -m app.cache.model_files <dir>` downloads them into a folder (the Dockerfile does this
at build time, so a cold start never waits for a download)."""

import sys
from pathlib import Path

MODEL_NAME = "sentence-transformers/all-MiniLM-L6-v2"
# pinned so a build always gets the same files
MODEL_REVISION = "1110a243fdf4706b3f48f1d95db1a4f5529b4d41"
MODEL_FILE = "onnx/model.onnx"
TOKENIZER_FILE = "tokenizer.json"


def fetch(local_dir: str | None = None) -> tuple[Path, Path]:
    """Download (or reuse) the model and tokenizer; return their paths."""
    from huggingface_hub import hf_hub_download

    model, tokenizer = (
        Path(hf_hub_download(MODEL_NAME, name, revision=MODEL_REVISION, local_dir=local_dir))
        for name in (MODEL_FILE, TOKENIZER_FILE)
    )
    return model, tokenizer


if __name__ == "__main__":
    for path in fetch(sys.argv[1]):
        print(path)
