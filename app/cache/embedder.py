"""Text -> vector. Similar meaning should give vectors pointing the same way."""

import asyncio
from abc import ABC, abstractmethod

import numpy as np


class Embedder(ABC):
    @abstractmethod
    async def embed(self, text: str) -> np.ndarray:
        """Return a unit-length float32 vector (so a dot product is the cosine similarity)."""


class SentenceTransformerEmbedder(Embedder):
    """`all-MiniLM-L6-v2` run locally. The model loads on first use, not at import, so the app
    (and every test that doesn't touch the cache) starts without downloading anything."""

    def __init__(self, model_name: str = "sentence-transformers/all-MiniLM-L6-v2"):
        self.model_name = model_name
        self._model = None

    def _encode(self, text: str) -> np.ndarray:
        if self._model is None:
            from sentence_transformers import SentenceTransformer

            self._model = SentenceTransformer(self.model_name)
        return self._model.encode(text, normalize_embeddings=True).astype(np.float32)

    async def embed(self, text: str) -> np.ndarray:
        # Encoding is CPU-bound; a worker thread keeps the event loop serving other requests.
        return await asyncio.to_thread(self._encode, text)
