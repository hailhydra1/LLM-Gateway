"""Text -> vector. Similar meaning should give vectors pointing the same way."""

import asyncio
import threading
from abc import ABC, abstractmethod
from pathlib import Path

import numpy as np

from app.cache.model_files import MODEL_FILE, MODEL_NAME, TOKENIZER_FILE, fetch

# all-MiniLM-L6-v2 was trained on short texts; longer input is cut off at this many tokens
MAX_TOKENS = 256


class Embedder(ABC):
    @abstractmethod
    async def embed(self, text: str) -> np.ndarray:
        """Return a unit-length float32 vector (so a dot product is the cosine similarity)."""


def mean_pool(token_vectors: np.ndarray) -> np.ndarray:
    """One vector per sentence: average the token vectors, then scale to length 1.
    (One sentence is encoded at a time, so there are no padding tokens to mask out.)"""
    mean = token_vectors.mean(axis=0)
    return (mean / max(float(np.linalg.norm(mean)), 1e-12)).astype(np.float32)


class OnnxEmbedder(Embedder):
    """`all-MiniLM-L6-v2` run locally with ONNX Runtime, which needs far less memory than
    PyTorch. The model loads on first use, not at import, so the app (and every test that
    doesn't touch the cache) starts without downloading anything.

    `model_dir` holds the two model files (the Docker image bakes them in). Blank means
    download them into the Hugging Face cache on first use."""

    model_name = MODEL_NAME

    def __init__(self, model_dir: str = ""):
        self.model_dir = model_dir
        self._loaded = None  # (tokenizer, ONNX session)
        self._lock = threading.Lock()

    def _load(self):
        # the lock stops two worker threads loading two copies of the model at once
        with self._lock:
            if self._loaded is None:
                import onnxruntime as ort
                from tokenizers import Tokenizer

                if self.model_dir:
                    root = Path(self.model_dir)
                    model, vocab = root / MODEL_FILE, root / TOKENIZER_FILE
                else:
                    model, vocab = fetch()
                tokenizer = Tokenizer.from_file(str(vocab))
                tokenizer.enable_truncation(max_length=MAX_TOKENS)
                tokenizer.no_padding()
                options = ort.SessionOptions()
                options.intra_op_num_threads = 1  # small host: don't spawn a thread per core
                options.enable_cpu_mem_arena = False  # don't hold on to peak memory
                session = ort.InferenceSession(
                    str(model), sess_options=options, providers=["CPUExecutionProvider"]
                )
                self._loaded = (tokenizer, session)
        return self._loaded

    def _encode(self, text: str) -> np.ndarray:
        tokenizer, session = self._load()
        encoded = tokenizer.encode(text)
        feeds = {
            "input_ids": encoded.ids,
            "attention_mask": encoded.attention_mask,
            "token_type_ids": encoded.type_ids,
        }
        wanted = {i.name for i in session.get_inputs()}
        outputs = session.run(
            None, {k: np.array([v], dtype=np.int64) for k, v in feeds.items() if k in wanted}
        )
        return mean_pool(outputs[0][0])

    async def embed(self, text: str) -> np.ndarray:
        # Encoding is CPU-bound; a worker thread keeps the event loop serving other requests.
        return await asyncio.to_thread(self._encode, text)
