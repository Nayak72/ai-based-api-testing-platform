"""VectorStore interface, the persistent Chroma implementation and an in-memory store.

Similarity metric
-----------------
Every collection uses **cosine distance** (``hnsw:space=cosine``) over
L2-normalized embeddings. Chroma returns ``distance = 1 - cosine_similarity``;
the store reports ``vector_similarity = 1 - distance``, i.e. cosine similarity
in ``[-1, 1]``. It is a ranking signal, not a calibrated relevance probability.
Collections created by earlier releases used Chroma's default L2 space; they
are detected by :meth:`ChromaStore.distance_space` and rebuilt during indexing.
"""

from __future__ import annotations

import asyncio
import math
from abc import ABC, abstractmethod

import structlog

from app.rag.schemas import RetrievedChunk

logger = structlog.get_logger()

DISTANCE_SPACE = "cosine"

__all__ = ["ChromaStore", "InMemoryVectorStore", "RetrievedChunk", "VectorStore", "DISTANCE_SPACE", "where_clause"]


def where_clause(filters: dict | None) -> dict | None:
    """Translate simple equality filters into Chroma's ``where`` syntax."""
    if not filters:
        return None
    if any(key.startswith("$") for key in filters):
        return filters
    items = [{key: value} for key, value in filters.items()]
    return items[0] if len(items) == 1 else {"$and": items}


def _matches(metadata: dict, filters: dict | None) -> bool:
    if not filters:
        return True
    if "$and" in filters:
        return all(_matches(metadata, item) for item in filters["$and"])
    for key, value in filters.items():
        if isinstance(value, dict) and "$in" in value:
            if metadata.get(key) not in value["$in"]:
                return False
        elif metadata.get(key) != value:
            return False
    return True


def cosine(left: list[float], right: list[float]) -> float:
    dot = sum(a * b for a, b in zip(left, right))
    norm = math.sqrt(sum(a * a for a in left)) * math.sqrt(sum(b * b for b in right))
    return dot / norm if norm else 0.0


class VectorStore(ABC):
    @abstractmethod
    async def upsert(self, collection: str, ids: list[str], texts: list[str],
                     embeddings: list[list[float]], metadatas: list[dict]) -> None: ...

    @abstractmethod
    async def query(self, collection: str, query_embedding: list[float], k: int = 6,
                    filters: dict | None = None) -> list[RetrievedChunk]: ...

    @abstractmethod
    async def delete_by_filter(self, collection: str, filters: dict) -> None: ...

    @abstractmethod
    async def count(self, collection: str, filters: dict | None = None) -> int: ...

    async def list_collections(self) -> list[str]:
        return []

    async def collection_exists(self, collection: str) -> bool:
        return collection in await self.list_collections()

    async def delete_collection(self, collection: str) -> None:
        raise NotImplementedError

    async def get_records(self, collection: str, ids: list[str]) -> list[tuple[str, str, list[float], dict]]:
        raise NotImplementedError

    async def delete_ids(self, collection: str, ids: list[str]) -> None:
        raise NotImplementedError

    async def existing_ids(self, collection: str, ids: list[str]) -> set[str]:
        raise NotImplementedError

    async def reset_collection(self, collection: str) -> None:
        raise NotImplementedError

    async def distance_space(self, collection: str) -> str | None:
        return DISTANCE_SPACE


class ChromaStore(VectorStore):
    def __init__(self, path: str) -> None:
        self.path = path
        self._client = None

    def _client_instance(self):
        if self._client is None:
            import chromadb

            self._client = chromadb.PersistentClient(path=self.path)
        return self._client

    def _col(self, name: str):
        return self._client_instance().get_or_create_collection(name, metadata={"hnsw:space": DISTANCE_SPACE})

    async def _run(self, func):
        # Chroma's client is synchronous; never block the event loop on it.
        return await asyncio.to_thread(func)

    async def upsert(self, collection, ids, texts, embeddings, metadatas) -> None:
        if not ids:
            return
        await self._run(lambda: self._col(collection).upsert(
            ids=ids, documents=texts, embeddings=embeddings, metadatas=metadatas))

    async def query(self, collection, query_embedding, k=6, filters=None) -> list[RetrievedChunk]:
        def run():
            col = self._col(collection)
            available = col.count()
            if available == 0:
                return None
            kwargs: dict = {"query_embeddings": [query_embedding], "n_results": min(k, available)}
            where = where_clause(filters)
            if where:
                kwargs["where"] = where
            return col.query(**kwargs)

        results = await self._run(run)
        chunks: list[RetrievedChunk] = []
        if results and results.get("ids"):
            for i, doc_id in enumerate(results["ids"][0]):
                distance = results["distances"][0][i] if results.get("distances") else None
                similarity = None if distance is None else 1.0 - float(distance)
                chunks.append(RetrievedChunk(
                    id=doc_id, collection=collection, text=results["documents"][0][i],
                    score=similarity if similarity is not None else 0.0,
                    metadata=(results["metadatas"][0][i] if results.get("metadatas") else {}) or {},
                    vector_similarity=similarity,
                ))
        return chunks

    async def delete_by_filter(self, collection, filters) -> None:
        await self._run(lambda: self._col(collection).delete(where=where_clause(filters)))

    async def delete_ids(self, collection, ids) -> None:
        if ids:
            await self._run(lambda: self._col(collection).delete(ids=list(ids)))

    async def existing_ids(self, collection, ids) -> set[str]:
        if not ids:
            return set()
        result = await self._run(lambda: self._col(collection).get(ids=list(ids), include=[]))
        return set(result.get("ids") or [])

    async def count(self, collection, filters=None) -> int:
        """Raise on failure: a broken collection is not an empty collection."""
        if not filters:
            return await self._run(lambda: self._col(collection).count())
        where = where_clause(filters)
        result = await self._run(lambda: self._col(collection).get(where=where, include=[]))
        return len(result.get("ids") or [])

    async def list_collections(self) -> list[str]:
        return await self._run(lambda: [getattr(item, "name", item) for item in self._client_instance().list_collections()])

    async def delete_collection(self, collection: str) -> None:
        def run():
            try:
                self._client_instance().delete_collection(collection)
            except Exception:
                pass
        await self._run(run)

    async def get_records(self, collection: str, ids: list[str]) -> list[tuple[str, str, list[float], dict]]:
        if not ids:
            return []
        result = await self._run(
            lambda: self._col(collection).get(ids=list(ids), include=["documents", "embeddings", "metadatas"])
        )
        out: list[tuple[str, str, list[float], dict]] = []
        r_ids = result.get("ids") or []
        r_docs = result.get("documents") or []
        r_embs = result.get("embeddings") or []
        r_metas = result.get("metadatas") or []
        for idx, item_id in enumerate(r_ids):
            emb = r_embs[idx]
            emb_list = emb.tolist() if hasattr(emb, "tolist") else list(emb)
            out.append((item_id, r_docs[idx], [float(x) for x in emb_list], dict(r_metas[idx] or {})))
        return out

    async def reset_collection(self, collection) -> None:
        def run():
            client = self._client_instance()
            try:
                client.delete_collection(collection)
            except Exception:  # absent collection
                pass
            client.get_or_create_collection(collection, metadata={"hnsw:space": DISTANCE_SPACE})
        await self._run(run)

    async def distance_space(self, collection) -> str | None:
        def run():
            client = self._client_instance()
            names = {getattr(item, "name", item) for item in client.list_collections()}
            if collection not in names:
                return None
            metadata = client.get_collection(collection).metadata or {}
            # Chroma's implicit default is L2 when no space was configured.
            return metadata.get("hnsw:space", "l2")
        return await self._run(run)


class InMemoryVectorStore(VectorStore):
    """Deterministic cosine store used by tests, benchmarks and evaluations."""

    def __init__(self) -> None:
        self.collections: dict[str, dict[str, tuple[str, list[float], dict]]] = {}
        self.spaces: dict[str, str] = {}
        self.fail: set[str] = set()
        self.upserted_ids: list[str] = []

    def _check(self, collection: str) -> dict:
        if collection in self.fail or any(collection.startswith(f"{failed}_r") for failed in self.fail):
            raise RuntimeError(f"collection {collection} is unavailable")
        self.spaces.setdefault(collection, DISTANCE_SPACE)
        return self.collections.setdefault(collection, {})

    async def upsert(self, collection, ids, texts, embeddings, metadatas) -> None:
        col = self._check(collection)
        for item_id, text, embedding, metadata in zip(ids, texts, embeddings, metadatas):
            col[item_id] = (text, list(embedding), dict(metadata))
            self.upserted_ids.append(item_id)

    async def query(self, collection, query_embedding, k=6, filters=None) -> list[RetrievedChunk]:
        col = self._check(collection)
        scored = [RetrievedChunk(id=item_id, collection=collection, text=text, score=cosine(query_embedding, emb),
                                 metadata=meta, vector_similarity=cosine(query_embedding, emb))
                  for item_id, (text, emb, meta) in col.items() if _matches(meta, where_clause(filters))]
        scored.sort(key=lambda chunk: chunk.score, reverse=True)
        return scored[:k]

    async def delete_by_filter(self, collection, filters) -> None:
        col = self._check(collection)
        for item_id in [i for i, (_, _, meta) in col.items() if _matches(meta, where_clause(filters))]:
            del col[item_id]

    async def delete_ids(self, collection, ids) -> None:
        col = self._check(collection)
        for item_id in ids:
            col.pop(item_id, None)

    async def existing_ids(self, collection, ids) -> set[str]:
        return set(ids) & set(self._check(collection))

    async def count(self, collection, filters=None) -> int:
        col = self._check(collection)
        if not filters:
            return len(col)
        where = where_clause(filters)
        return sum(1 for _, _, meta in col.values() if _matches(meta, where))

    async def list_collections(self) -> list[str]:
        return list(self.collections.keys())

    async def delete_collection(self, collection: str) -> None:
        self.collections.pop(collection, None)
        self.spaces.pop(collection, None)

    async def get_records(self, collection: str, ids: list[str]) -> list[tuple[str, str, list[float], dict]]:
        col = self._check(collection)
        out = []
        for item_id in ids:
            if item_id in col:
                text, emb, meta = col[item_id]
                out.append((item_id, text, list(emb), dict(meta)))
        return out

    async def reset_collection(self, collection) -> None:
        self.collections[collection] = {}
        self.spaces[collection] = DISTANCE_SPACE

    async def distance_space(self, collection) -> str | None:
        if collection not in self.collections:
            return None
        return self.spaces.get(collection, DISTANCE_SPACE)
