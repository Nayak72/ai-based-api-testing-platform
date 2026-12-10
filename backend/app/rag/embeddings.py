"""Embedder interface and implementations.

``EMBEDDING_PROVIDER`` selects how knowledge is embedded:

* ``sentence_transformers`` – local Sentence Transformers model (``EMBEDDING_MODEL``),
  L2-normalized for cosine similarity. Loaded lazily in a worker thread.
* ``none`` – no embeddings; retrieval uses the lexical index only.

Any other value is rejected by the settings validator rather than silently ignored.
"""

from __future__ import annotations

import asyncio
import hashlib
import math
import re
from abc import ABC, abstractmethod
from threading import Lock

import structlog

logger = structlog.get_logger()

SUPPORTED_EMBEDDING_PROVIDERS = ("sentence_transformers", "none")


class Embedder(ABC):
    model_name: str = ""
    dimensions: int | None = None
    lifecycle: str = "initialized"
    last_error: str | None = None

    @abstractmethod
    async def embed(self, texts: list[str]) -> list[list[float]]: ...

    async def embed_one(self, text: str) -> list[float]:
        results = await self.embed([text])
        return results[0]

    @property
    def configuration_version(self) -> str:
        dim_part = f":dim={self.dimensions}" if getattr(self, "dimensions", None) else ""
        return f"{type(self).__name__}:{self.model_name}{dim_part}:l2norm:cosine:v1"


def normalize(vector: list[float]) -> list[float]:
    norm = math.sqrt(sum(value * value for value in vector))
    return [value / norm for value in vector] if norm else list(vector)


class OpenAICompatEmbedder(Embedder):
    """Uses an /embeddings endpoint. Not selectable via EMBEDDING_PROVIDER (kept for run memory)."""

    def __init__(self, base_url: str, api_key: str | None, model: str) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model_name = model

    async def embed(self, texts: list[str]) -> list[list[float]]:
        import httpx

        headers: dict[str, str] = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        async with httpx.AsyncClient(timeout=60.0) as client:
            resp = await client.post(f"{self.base_url}/embeddings", json={"input": texts, "model": self.model_name},
                                     headers=headers)
            resp.raise_for_status()
            return [normalize(item["embedding"]) for item in resp.json()["data"]]


class SentenceTransformerEmbedder(Embedder):
    """Local embedder — no external calls. Lazy-loads the model on first use."""

    def __init__(self, model: str) -> None:
        self.model_name = model
        self._model = None
        self._encode_lock = Lock()
        self.lifecycle = "not_initialized"
        self.dimensions: int | None = None
        self.last_error: str | None = None

    def _load(self) -> None:
        if self._model is None:
            self.lifecycle = "initializing"
            self.last_error = None
            try:
                from sentence_transformers import SentenceTransformer

                self._model = SentenceTransformer(self.model_name)
                dim_fn = getattr(self._model, "get_sentence_embedding_dimension", None)
                if callable(dim_fn):
                    dim_val = dim_fn()
                    if isinstance(dim_val, int) and dim_val > 0:
                        self.dimensions = dim_val
                self.lifecycle = "initialized"
                logger.info("SentenceTransformer loaded", model=self.model_name)
            except ImportError as exc:
                self.lifecycle = "initialization_failed"
                self.last_error = "ImportError"
                raise ImportError("Local RAG dependencies are unavailable. From backend, run: python -m pip install -e '.[rag]'") from exc
            except Exception as exc:
                self.lifecycle = "initialization_failed"
                self.last_error = type(exc).__name__
                raise

    async def embed(self, texts: list[str]) -> list[list[float]]:
        def encode():
            with self._encode_lock:
                self._load()
                try:
                    vectors = self._model.encode(texts, normalize_embeddings=True)
                except TypeError:  # simple fixtures without the keyword
                    vectors = self._model.encode(texts)
                values = vectors.tolist() if hasattr(vectors, "tolist") else list(vectors)
                return [normalize(list(map(float, row))) if isinstance(row, list) and len(row) > 1 else row
                        for row in values]

        return await asyncio.to_thread(encode)


class HashingEmbedder(Embedder):
    """Deterministic bag-of-words hashing vectors for tests and offline benchmarks.

    This is *not* a semantic model and is never selected by configuration; it
    lets the indexing and retrieval plumbing be exercised without downloads.
    """

    def __init__(self, dimensions: int = 256) -> None:
        self.dimensions = dimensions
        self.model_name = f"hashing-{dimensions}"
        self.calls = 0
        self.texts_embedded = 0

    async def embed(self, texts: list[str]) -> list[list[float]]:
        self.calls += 1
        self.texts_embedded += len(texts)
        vectors = []
        for text in texts:
            vector = [0.0] * self.dimensions
            for token in re.findall(r"[a-z0-9]+", text.lower()):
                bucket = int(hashlib.md5(token.encode()).hexdigest(), 16) % self.dimensions
                vector[bucket] += 1.0
            vectors.append(normalize(vector))
        return vectors


def create_embedder(settings) -> Embedder | None:
    """Build the configured embedder, or ``None`` for lexical-only retrieval."""
    provider = getattr(settings, "embedding_provider", "sentence_transformers")
    if provider == "none":
        return None
    if provider == "sentence_transformers":
        if not settings.embedding_model:
            raise ValueError("EMBEDDING_MODEL must be configured for sentence_transformers")
        return SentenceTransformerEmbedder(settings.embedding_model)
    raise ValueError(f"Unsupported EMBEDDING_PROVIDER {provider!r}; use one of {SUPPORTED_EMBEDDING_PROVIDERS}")
