"""Retriever — embeds a query and fetches top-k chunks from VectorStore."""

from __future__ import annotations

from functools import lru_cache

import structlog

from app.rag.embeddings import Embedder
from app.rag.store import RetrievedChunk, VectorStore

logger = structlog.get_logger()


@lru_cache(maxsize=1)
def get_retriever():
    """Reuse lazy local embeddings and vector store throughout the process."""
    from app.config import get_settings
    from app.rag.embeddings import SentenceTransformerEmbedder
    from app.rag.store import ChromaStore
    settings = get_settings()
    return Retriever(ChromaStore(settings.vector_dir), SentenceTransformerEmbedder(settings.embedding_model))


class Retriever:
    def __init__(self, store: VectorStore, embedder: Embedder) -> None:
        self.store = store
        self.embedder = embedder

    async def retrieve(
        self,
        query: str,
        collections: list[str],
        filters: dict | None = None,
        k: int = 6,
        diagnostics: dict | None = None,
    ) -> list[RetrievedChunk]:
        """Embed query, fetch from each collection, merge, return top-k."""
        if diagnostics is not None:
            diagnostics.update(sources_queried=[], warnings=[])
        try:
            query_embedding = await self.embedder.embed_one(query)
        except Exception as e:
            if diagnostics is not None:
                diagnostics["warnings"].append(type(e).__name__)
            logger.warning("Embedder unavailable — skipping RAG retrieval", error_type=type(e).__name__)
            return []

        all_chunks: list[RetrievedChunk] = []
        for collection in collections:
            if diagnostics is not None:
                diagnostics["sources_queried"].append(collection)
            try:
                chunks = await self.store.query(collection, query_embedding, k=k, filters=filters)
                all_chunks.extend(chunks)
            except Exception as e:
                if diagnostics is not None:
                    diagnostics["warnings"].append(type(e).__name__)
                logger.warning("Vector store query failed", collection=collection, error_type=type(e).__name__)

        all_chunks.sort(key=lambda c: c.score, reverse=True)
        return all_chunks[:k]
