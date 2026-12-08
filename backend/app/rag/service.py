"""Central retrieval service consumed by KB search, planning, generation and triage.

Expensive resources (embedding model, Chroma client) are created lazily and used
from worker threads. Retrieval returns a typed :class:`RetrievalOutcome` so a
disabled feature, a missing dependency, a failed collection and a query with no
relevant context are never confused with one another.

Ranking
-------
* ``hybrid``  – cosine similarity from the vector store, re-ranked with a
  normalized BM25 score: ``0.7 * max(cosine, 0) + 0.3 * bm25 / max_bm25``.
* ``lexical`` – BM25 only (no embedder configured, or vector store unavailable
  and ``RAG_LEXICAL_FALLBACK_ENABLED=true``).

A passage is kept only when it shares at least one distinctive term with the
query *or* its cosine similarity reaches :data:`MIN_VECTOR_SIMILARITY`. These
thresholds were chosen from the reviewed retrieval set in
``eval/retrieval_eval.py``; see ``docs/RAG_PIPELINE.md`` for the measurements.
Scores are ranking signals, not calibrated probabilities.
"""
from __future__ import annotations

import asyncio
import hashlib
import importlib.util
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path
from time import perf_counter

import structlog

from app.rag.cache import TTLCache, retrieval_cache_key
from app.rag.chunker import chunk_markdown
from app.rag.lexical import BM25Index
from app.rag.manifest import (
    COLLECTION_MAP,
    KB_DIR,
    PUBLIC_COLLECTIONS,
    SPEC_COLLECTION,
    KnowledgeManifest,
    corpus_version,
    load_corpus,
)
from app.rag.schemas import RETRIEVAL_PURPOSES, RetrievalOutcome, RetrievedChunk

logger = structlog.get_logger()

MIN_VECTOR_SIMILARITY = 0.35
MIN_LEXICAL_SCORE = 1.0
VECTOR_WEIGHT = 0.7
MAX_CHUNKS_PER_DOCUMENT = 2
MAX_TOP_K = 10
CATEGORY_COLLECTIONS = {category: collection for collection, category in COLLECTION_MAP.values()}
_UNSET = object()


class RAGService:
    def __init__(self, settings=None, *, store=None, embedder=_UNSET, kb_dir: Path = KB_DIR) -> None:
        if settings is None:
            from app.config import get_settings
            settings = get_settings()
        self.settings = settings
        self.kb_dir = kb_dir
        self._store = store
        self._embedder = embedder
        self._embedder_error: str | None = None
        self.cache = TTLCache(getattr(settings, "rag_cache_max_entries", 256),
                              getattr(settings, "rag_cache_ttl_seconds", 1800))
        self._lexical: BM25Index | None = None
        self._lexical_version: str | None = None
        self._corpus_signature: tuple | None = None
        self._version: str | None = None
        self._lexical_lock = asyncio.Lock()
        self.embedding_initialization_ms: float | None = None
        # Private specification lexical indexes, keyed by (user_id, spec_id, spec_hash).
        self._spec_lexical: dict[tuple[str, str, str], BM25Index] = {}
        self._spec_vector_indexed: set[tuple[str, str, str]] = set()
        self.operations = {"retrievals": 0, "vector": 0, "lexical": 0, "failed": 0, "cache_hits": 0}
        # Process-local state: no work is reported as running after a restart.
        self.indexing = {"status": "idle", "started_at": None, "completed_at": None, "report": None, "error": None}

    # ----------------------------------------------------------------- resources
    @property
    def enabled(self) -> bool:
        return bool(getattr(self.settings, "rag_enabled", False))

    @property
    def embedding_model(self) -> str | None:
        if getattr(self.settings, "embedding_provider", "sentence_transformers") == "none":
            return "none"
        return getattr(self.settings, "embedding_model", None)

    def _get_embedder(self):
        if self._embedder is _UNSET:
            from app.rag.embeddings import create_embedder
            try:
                self._embedder = create_embedder(self.settings)
            except Exception as exc:
                self._embedder, self._embedder_error = None, type(exc).__name__
        return self._embedder

    def _get_store(self):
        if self._store is None:
            from app.rag.store import ChromaStore
            self._store = ChromaStore(path=self.settings.vector_dir)
        return self._store

    def _signature(self) -> tuple:
        return tuple((str(path), path.stat().st_mtime_ns, path.stat().st_size)
                     for folder in COLLECTION_MAP for path in sorted((self.kb_dir / folder).glob("*.md")))

    async def knowledge_version(self) -> str:
        signature = await asyncio.to_thread(self._signature)
        if signature != self._corpus_signature or self._version is None:
            documents = await asyncio.to_thread(load_corpus, self.kb_dir)
            self._version, self._corpus_signature = corpus_version(documents), signature
        return self._version

    async def _lexical_index(self, version: str) -> BM25Index:
        async with self._lexical_lock:
            if self._lexical is None or self._lexical_version != version:
                def build():
                    rows = []
                    for doc in load_corpus(self.kb_dir):
                        for chunk in chunk_markdown(doc.text, document_id=doc.document_id, category=doc.category,
                                                    document_version=doc.document_version,
                                                    max_tokens=self.settings.rag_chunk_size,
                                                    overlap_tokens=self.settings.rag_chunk_overlap):
                            rows.append((chunk["id"], chunk["text"], {**chunk["metadata"], "collection": doc.collection}))
                    return BM25Index(rows)
                self._lexical = await asyncio.to_thread(build)
                self._lexical_version = version
            return self._lexical

    # ----------------------------------------------------------------- retrieval
    async def retrieve(self, query: str, *, purpose: str, top_k: int | None = None,
                       categories: list[str] | None = None, user_id: str | None = None,
                       spec_id: str | None = None, spec_hash: str | None = None,
                       use_cache: bool = True) -> RetrievalOutcome:
        started = perf_counter()
        purpose = purpose if purpose in RETRIEVAL_PURPOSES else "search"
        k = max(1, min(int(top_k or getattr(self.settings, "rag_top_k", 4)), MAX_TOP_K))
        if not self.enabled:
            return RetrievalOutcome(status="disabled", method="none", purpose=purpose, query=query)
        self.operations["retrievals"] += 1
        private = spec_id is not None
        if private and not (user_id and spec_hash):
            # Never query private vectors without an explicit owner and version scope.
            self.operations["failed"] += 1
            return RetrievalOutcome(status="failed", method="none", purpose=purpose, query=query,
                                    warnings=["unscoped_private_query_rejected"])
        try:
            version = await self.knowledge_version()
        except Exception as exc:
            self.operations["failed"] += 1
            return RetrievalOutcome(status="failed", method="none", purpose=purpose, query=query,
                                    warnings=[f"corpus_unavailable:{type(exc).__name__}"],
                                    duration_ms=(perf_counter() - started) * 1000)
        collections = [CATEGORY_COLLECTIONS[c] for c in (categories or []) if c in CATEGORY_COLLECTIONS] \
            or list(PUBLIC_COLLECTIONS)
        key = None
        cache_enabled = use_cache and getattr(self.settings, "rag_cache_enabled", True)
        if cache_enabled:
            key = retrieval_cache_key(query=query, purpose=purpose, filters={"collections": collections},
                                      knowledge_version=version, embedding_model=self.embedding_model, top_k=k,
                                      user_scope=user_id if private else None,
                                      specification_scope=f"{spec_id}:{spec_hash}" if private else None)
            cached = self.cache.get(key)
            if cached is not None:
                self.operations["cache_hits"] += 1
                cached.cache_hit = True
                cached.duration_ms = (perf_counter() - started) * 1000
                return cached

        outcome = await self._search(query, purpose=purpose, k=k, collections=collections, version=version,
                                     private_scope=(user_id, spec_id, spec_hash) if private else None)
        outcome.duration_ms = (perf_counter() - started) * 1000
        outcome.cache_hit = False if cache_enabled else None
        # A transient vector failure must not pin lexical fallback in the cache
        # after vector service recovers.
        transient_fallback = (outcome.method == "lexical" and self.embedding_model != "none")
        if key and not transient_fallback and outcome.status in {"retrieved", "no_relevant_context"}:
            self.cache.put(key, outcome, version=version)
        return outcome

    async def _search(self, query, *, purpose, k, collections, version, private_scope) -> RetrievalOutcome:
        warnings: list[str] = []
        queried = list(collections)
        vector_hits: dict[str, RetrievedChunk] = {}
        vector_ok = False
        embedder = self._get_embedder()
        if embedder is None:
            if self.embedding_model != "none":
                warnings.append(f"vector_unavailable:{self._embedder_error or 'not_configured'}")
        else:
            try:
                first = self.embedding_initialization_ms is None
                embed_started = perf_counter()
                query_embedding = await embedder.embed_one(query)
                if first:
                    self.embedding_initialization_ms = (perf_counter() - embed_started) * 1000
                store = self._get_store()
                targets = [(collection, None) for collection in collections]
                if private_scope:
                    user_id, spec_id, spec_hash = private_scope
                    targets.append((SPEC_COLLECTION, {"user_id": user_id, "spec_id": spec_id, "spec_hash": spec_hash}))
                    queried.append(SPEC_COLLECTION)
                failures = 0
                for collection, filters in targets:
                    try:
                        for chunk in await store.query(collection, query_embedding, k=k * 3, filters=filters):
                            vector_hits[chunk.id] = chunk
                    except Exception as exc:
                        failures += 1
                        warnings.append(f"collection_failed:{collection}:{type(exc).__name__}")
                vector_ok = failures < len(targets)
                if vector_ok:
                    self.operations["vector"] += 1
            except Exception as exc:
                warnings.append(f"vector_unavailable:{type(exc).__name__}")

        lexical_allowed = getattr(self.settings, "rag_lexical_fallback_enabled", True)
        if not vector_ok and not lexical_allowed:
            self.operations["failed"] += 1
            status = "failed" if embedder is not None else "unavailable"
            return RetrievalOutcome(status=status, method="none", purpose=purpose, query=query,
                                    knowledge_version=version, warnings=warnings, collections=queried)
        try:
            index = await self._lexical_index(version)
            allowed = set(collections)
            lexical = dict(index.search(query, k * 3, predicate=lambda meta: meta.get("collection") in allowed))
            if vector_ok:
                for chunk in vector_hits.values():
                    if chunk.id not in lexical and chunk.collection in allowed:
                        lexical[chunk.id] = index.score(query, chunk.id)
            spec_index = self._spec_lexical.get(tuple(private_scope)) if private_scope else None
            if spec_index is not None:
                # Only the explicitly authorized (user, spec, hash) index is ever consulted.
                lexical.update(spec_index.search(query, k * 3))
                if vector_ok:
                    for chunk in vector_hits.values():
                        if chunk.collection == SPEC_COLLECTION and chunk.id not in lexical:
                            lexical[chunk.id] = spec_index.score(query, chunk.id)
        except Exception as exc:
            warnings.append(f"lexical_unavailable:{type(exc).__name__}")
            if not vector_ok:
                self.operations["failed"] += 1
                return RetrievalOutcome(status="failed", method="none", purpose=purpose, query=query,
                                        knowledge_version=version, warnings=warnings, collections=queried)
            index, lexical = None, {}

        if index is not None:
            stale = [chunk_id for chunk_id, chunk in vector_hits.items()
                     if chunk.collection != SPEC_COLLECTION and chunk_id not in index.texts]
            if stale:
                # Vectors from an older corpus version must not be presented as current knowledge.
                warnings.append(f"stale_vectors_ignored:{len(stale)}")
                for chunk_id in stale:
                    vector_hits.pop(chunk_id)
        max_lexical = max(lexical.values(), default=0.0) or 1.0
        candidates: list[RetrievedChunk] = []
        if vector_ok:
            ids = set(vector_hits) | {chunk_id for chunk_id, score in lexical.items() if score > 0}
            for chunk_id in ids:
                hit = vector_hits.get(chunk_id)
                lexical_score = lexical.get(chunk_id, 0.0)
                similarity = hit.vector_similarity if hit else None
                if hit is None:
                    source = spec_index if spec_index is not None and chunk_id in spec_index.texts else index
                    if source is None:
                        continue
                    meta = dict(source.metadata[chunk_id])
                    hit = RetrievedChunk(id=chunk_id, collection=meta.pop("collection", ""),
                                         text=source.texts[chunk_id], score=0.0, metadata=meta)
                relevant = lexical_score >= MIN_LEXICAL_SCORE or (similarity is not None and similarity >= MIN_VECTOR_SIMILARITY)
                if not relevant:
                    continue
                hit.lexical_score = lexical_score
                hit.score = VECTOR_WEIGHT * max(similarity or 0.0, 0.0) + (1 - VECTOR_WEIGHT) * lexical_score / max_lexical
                candidates.append(hit)
            method = "hybrid"
        else:
            self.operations["lexical"] += 1
            for chunk_id, score in lexical.items():
                if score < MIN_LEXICAL_SCORE:
                    continue
                source = spec_index if spec_index is not None and chunk_id in spec_index.texts else index
                meta = dict(source.metadata[chunk_id])
                candidates.append(RetrievedChunk(id=chunk_id, collection=meta.pop("collection", ""),
                                                 text=source.texts[chunk_id], score=score / max_lexical,
                                                 metadata=meta, lexical_score=score))
            method = "lexical"

        selected = _select(candidates, k)
        return RetrievalOutcome(status="retrieved" if selected else "no_relevant_context", method=method,
                                purpose=purpose, query=query, knowledge_version=version, chunks=selected,
                                warnings=warnings, collections=queried)

    # ----------------------------------------------------------------- operations
    async def index_specification(self, *, user_id: str, spec_id: str, spec_hash: str, parsed_spec: dict) -> dict:
        """Index one owner's specification into the private collection (opt-in)."""
        if not (self.enabled and getattr(self.settings, "rag_spec_context_enabled", False)):
            return {"status": "disabled"}
        from app.rag.chunker import chunk_spec
        scope = (user_id, spec_id, spec_hash)
        chunks = await asyncio.to_thread(chunk_spec, parsed_spec, spec_id, user_id=user_id, spec_hash=spec_hash)
        self._spec_lexical[scope] = await asyncio.to_thread(
            BM25Index, [(c["id"], c["text"], {**c["metadata"], "collection": SPEC_COLLECTION}) for c in chunks])
        embedder = self._get_embedder()
        if embedder is None:
            return {"status": "indexed", "method": "lexical", "chunks": len(chunks)}
        try:
            store = self._get_store()
            await store.delete_by_filter(SPEC_COLLECTION, {"user_id": user_id, "spec_id": spec_id})
            embeddings = await embedder.embed([chunk["text"] for chunk in chunks]) if chunks else []
            await store.upsert(SPEC_COLLECTION, ids=[c["id"] for c in chunks], texts=[c["text"] for c in chunks],
                               embeddings=embeddings, metadatas=[c["metadata"] for c in chunks])
            self._spec_vector_indexed.add(scope)
        except Exception as exc:
            logger.warning("Private specification vectors unavailable; lexical index only", error_type=type(exc).__name__)
            return {"status": "indexed", "method": "lexical", "chunks": len(chunks), "warning": type(exc).__name__}
        return {"status": "indexed", "method": "hybrid", "chunks": len(chunks)}

    async def ensure_specification_indexed(self, *, user_id: str, spec_id: str, spec_hash: str, parsed_spec: dict) -> dict:
        """Idempotent per process: index a specification version once when spec context is enabled."""
        scope = (user_id, spec_id, spec_hash)
        if scope in self._spec_lexical:
            return {"status": "already_indexed"}
        return await self.index_specification(user_id=user_id, spec_id=spec_id, spec_hash=spec_hash,
                                              parsed_spec=parsed_spec)

    async def reindex(self, *, rebuild: bool = False):
        from app.rag.ingest_kb import ingest_kb
        if self._embedder is None and self._embedder_error:
            self._embedder, self._embedder_error = _UNSET, None
        report = await ingest_kb(self.settings.vector_dir, store=self._get_store(),
                                 embedder=self._get_embedder(), settings=self.settings, kb_dir=self.kb_dir, rebuild=rebuild,
                                 progress=lambda **state: self.indexing.update(state))
        if report.status in {"completed", "completed_with_errors", "unavailable", "disabled"}:
            self._version = None
            version = await self.knowledge_version()
            # The corpus version can be unchanged while vector availability changes.
            self.cache.invalidate()
            self._lexical = None
        return report

    def reserve_indexing(self) -> bool:
        """Reserve before scheduling the background task, closing the request race."""
        if self.indexing["status"] in {"pending", "running"}:
            return False
        self.indexing = {"status": "pending", "started_at": None, "completed_at": None,
                         "report": None, "error": None, "total_documents": None, "processed_documents": 0,
                         "failed_documents": 0, "current_document": None}
        return True

    async def run_reserved_indexing(self, *, rebuild: bool = False) -> None:
        self.indexing.update(status="running", started_at=datetime.now(UTC).isoformat())
        try:
            report = await self.reindex(rebuild=rebuild)
            error = ("vector_indexing_failed" if report.status == "failed" else
                     "some_documents_failed" if report.status == "completed_with_errors" else None)
            self.indexing.update(status=report.status, report=report.as_dict(), error=error)
        except asyncio.CancelledError:
            self.indexing.update(status="interrupted", error="indexing_interrupted")
            raise
        except Exception as exc:
            logger.error("Knowledge indexing failed", error_type=type(exc).__name__)
            self.indexing.update(status="failed", error=f"indexing_failed:{type(exc).__name__}")
        finally:
            self.indexing["completed_at"] = datetime.now(UTC).isoformat()

    async def status(self) -> dict:
        manifest = KnowledgeManifest.load(self.settings.vector_dir)
        version = None
        try:
            version = await self.knowledge_version()
        except Exception as exc:
            logger.warning("Knowledge corpus unavailable", error_type=type(exc).__name__)
        counts: dict[str, int | None] = {}
        diagnostics: dict[str, str] = {}
        corpus = {"documents": None, "chunks": None, "collections": {}}
        try:
            documents = await asyncio.to_thread(load_corpus, self.kb_dir)
            index = await self._lexical_index(version) if version else None
            corpus = {"documents": len(documents), "chunks": len(index.texts) if index else 0,
                      "collections": {collection: sum(1 for doc in documents if doc.collection == collection)
                                      for collection in PUBLIC_COLLECTIONS}}
        except Exception as exc:
            diagnostics["corpus"] = type(exc).__name__
        dependencies = {}
        embedder = self._get_embedder()
        if embedder is not None:
            from app.rag.embeddings import SentenceTransformerEmbedder
            from app.rag.store import ChromaStore
            if isinstance(embedder, SentenceTransformerEmbedder):
                dependencies["sentence_transformers"] = _module_present("sentence_transformers")
            if isinstance(self._get_store(), ChromaStore):
                dependencies["chromadb"] = _module_present("chromadb")
        missing = [name for name, available in dependencies.items() if not available]
        if embedder is not None and "chromadb" not in missing:
            store = self._get_store()
            for collection in (*PUBLIC_COLLECTIONS, SPEC_COLLECTION):
                try:
                    counts[collection] = await store.count(collection)
                except Exception as exc:
                    counts[collection] = None
                    diagnostics[collection] = type(exc).__name__
        elif embedder is not None:
            counts = {collection: None for collection in (*PUBLIC_COLLECTIONS, SPEC_COLLECTION)}
        indexed_version = manifest.knowledge_version
        return {
            "rag_enabled": self.enabled, "embedding_provider": getattr(self.settings, "embedding_provider", None),
            "embedding_model": self.embedding_model, "knowledge_version": version,
            "indexed_knowledge_version": indexed_version,
            "index_current": bool(version and indexed_version == version),
            "lexical_fallback_enabled": getattr(self.settings, "rag_lexical_fallback_enabled", True),
            "spec_context_enabled": getattr(self.settings, "rag_spec_context_enabled", False),
            "collections": counts, "collection_errors": diagnostics, "manifest": manifest.summary(),
            "cache": self.cache.stats(), "operations": dict(self.operations),
            "embedding_initialization_ms": self.embedding_initialization_ms,
            "corpus": corpus, "indexing": dict(self.indexing),
            "vector_state": ("disabled" if self.embedding_model == "none" else
                             "unavailable" if self._embedder_error or missing else
                             "failed" if diagnostics else "configured"),
            "embedding_error": self._embedder_error,
            "dependency_preflight": {"discoverable": dependencies, "missing": missing,
                "message": ("Install optional vector dependencies from backend: python -m pip install -e '.[rag]'"
                            if missing else None),
                "scope": "Package discovery only; model loading and vector operations are not tested."},
        }


def _module_present(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


def _select(candidates: list[RetrievedChunk], k: int) -> list[RetrievedChunk]:
    """Rank, drop duplicate passages and cap passages per document."""
    candidates.sort(key=lambda chunk: (chunk.score, chunk.id), reverse=True)
    seen_text: set[str] = set()
    per_document: dict[str, int] = {}
    selected: list[RetrievedChunk] = []
    for chunk in candidates:
        body = chunk.text.split("\n\n", 1)[-1]
        digest = hashlib.sha256(" ".join(body.split()).casefold().encode()).hexdigest()
        document = (chunk.metadata or {}).get("document_id") or chunk.id
        if digest in seen_text or per_document.get(document, 0) >= MAX_CHUNKS_PER_DOCUMENT:
            continue
        seen_text.add(digest)
        per_document[document] = per_document.get(document, 0) + 1
        selected.append(chunk)
        if len(selected) >= k:
            break
    return selected


@lru_cache(maxsize=1)
def get_rag_service() -> RAGService:
    """One process-wide service so the model, client and caches are shared."""
    return RAGService()


def reset_rag_service() -> None:
    get_rag_service.cache_clear()
