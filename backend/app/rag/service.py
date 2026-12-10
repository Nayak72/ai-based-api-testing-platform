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
import sys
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
        self._active_readers: dict[str, int] = {}
        self._retired_collections: set[str] = set()
        # Active private spec revisions keyed by (user_id, spec_id).
        self._spec_active_revisions: dict[tuple[str, str], dict] = {}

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

    def _acquire_reader(self, collections: list[str]) -> None:
        for col in collections:
            self._active_readers[col] = self._active_readers.get(col, 0) + 1

    def _release_reader(self, collections: list[str]) -> None:
        to_delete: list[str] = []
        for col in collections:
            remaining = max(0, self._active_readers.get(col, 0) - 1)
            if remaining == 0:
                self._active_readers.pop(col, None)
                if col in self._retired_collections:
                    to_delete.append(col)
            else:
                self._active_readers[col] = remaining
        for col in to_delete:
            self._retired_collections.discard(col)
            try:
                loop = asyncio.get_running_loop()
                loop.create_task(self._delete_retired_collection(col))
            except RuntimeError:
                pass

    async def _delete_retired_collection(self, collection: str) -> None:
        try:
            await self._get_store().delete_collection(collection)
        except Exception as exc:
            logger.warning("Deferred collection cleanup failed", collection=collection, error_type=type(exc).__name__)

    def _retire_collection(self, collection: str) -> None:
        self._retired_collections.add(collection)

    def _chunking_config_version(self) -> str:
        from app.rag.chunker import chunking_configuration_version
        return chunking_configuration_version(
            getattr(self.settings, "rag_chunk_size", 450),
            getattr(self.settings, "rag_chunk_overlap", 60),
        )

    async def _lexical_index(self, version: str) -> BM25Index:
        chunk_cfg_ver = self._chunking_config_version()
        lexical_key = f"{version}:{chunk_cfg_ver}"
        async with self._lexical_lock:
            if self._lexical is None or self._lexical_version != lexical_key:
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
                self._lexical_version = lexical_key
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
        manifest = KnowledgeManifest.load(self.settings.vector_dir)
        active_col_map = dict(manifest.active_collections or {c: c for c in PUBLIC_COLLECTIONS})
        physical_collections = [active_col_map.get(c, c) for c in collections]
        chunk_cfg_ver = self._chunking_config_version()
        embedder = self._get_embedder()
        emb_cfg_ver = embedder.configuration_version if embedder is not None else "none"
        key = None
        cache_enabled = use_cache and getattr(self.settings, "rag_cache_enabled", True)
        if cache_enabled:
            key = retrieval_cache_key(
                query=query, purpose=purpose, filters={"collections": collections},
                knowledge_version=version, embedding_model=self.embedding_model, top_k=k,
                chunking_configuration_version=chunk_cfg_ver,
                embedding_configuration_version=emb_cfg_ver,
                vector_index_version=manifest.vector_index_version,
                active_revision=manifest.active_revision,
                user_scope=user_id if private else None,
                specification_scope=f"{spec_id}:{spec_hash}" if private else None,
            )
            cached = self.cache.get(key)
            if cached is not None:
                self.operations["cache_hits"] += 1
                cached.cache_hit = True
                cached.duration_ms = (perf_counter() - started) * 1000
                return cached

        self._acquire_reader(physical_collections)
        try:
            outcome = await self._search(
                query, purpose=purpose, k=k, collections=collections, version=version,
                private_scope=(user_id, spec_id, spec_hash) if private else None,
                manifest=manifest, physical_map=active_col_map,
            )
        finally:
            self._release_reader(physical_collections)
        outcome.duration_ms = (perf_counter() - started) * 1000
        outcome.cache_hit = False if cache_enabled else None
        # A transient vector failure must not pin lexical fallback in the cache
        # after vector service recovers.
        transient_fallback = (outcome.method == "lexical" and self.embedding_model != "none")
        if key and not transient_fallback and outcome.status in {"retrieved", "no_relevant_context"}:
            self.cache.put(key, outcome, version=f"{version}:{manifest.active_revision}")
        return outcome

    async def _search(self, query, *, purpose, k, collections, version, private_scope,
                      manifest=None, physical_map=None) -> RetrievalOutcome:
        warnings: list[str] = []
        queried = list(collections)
        vector_hits: dict[str, RetrievedChunk] = {}
        vector_ok = False
        embedder = self._get_embedder()
        chunk_cfg_ver = self._chunking_config_version()
        if manifest is None:
            manifest = KnowledgeManifest.load(self.settings.vector_dir)
        if physical_map is None:
            physical_map = dict(manifest.active_collections or {c: c for c in PUBLIC_COLLECTIONS})

        # Do not query incompatible old vectors using a newly configured embedding/chunking config.
        manifest_incompatible = bool(
            embedder is not None and manifest.documents and (
                (manifest.embedding_model and manifest.embedding_model != embedder.model_name)
                or (manifest.chunking_configuration_version and manifest.chunking_configuration_version != chunk_cfg_ver)
            )
        )
        if embedder is None:
            if self.embedding_model != "none":
                warnings.append(f"vector_unavailable:{self._embedder_error or 'not_configured'}")
        elif manifest_incompatible:
            warnings.append("vector_index_incompatible_with_config")
        else:
            try:
                first = self.embedding_initialization_ms is None
                embed_started = perf_counter()
                query_embedding = await embedder.embed_one(query)
                if first:
                    self.embedding_initialization_ms = (perf_counter() - embed_started) * 1000
                store = self._get_store()
                targets = [(collection, physical_map.get(collection, collection), None) for collection in collections]
                if private_scope:
                    user_id, spec_id, spec_hash = private_scope
                    active_rev = self._spec_active_revisions.get((user_id, spec_id))
                    if (
                        active_rev
                        and active_rev.get("spec_hash") == spec_hash
                        and active_rev.get("chunking_configuration_version") == chunk_cfg_ver
                        and active_rev.get("embedding_configuration_version") == embedder.configuration_version
                    ):
                        targets.append((SPEC_COLLECTION, SPEC_COLLECTION, {
                            "user_id": user_id,
                            "spec_id": spec_id,
                            "spec_hash": spec_hash,
                            "revision_id": active_rev["revision_id"],
                        }))
                        queried.append(SPEC_COLLECTION)
                    else:
                        warnings.append("private_spec_index_unavailable_fallback_to_contract")
                failures = 0
                for logical_col, physical_col, filters in targets:
                    try:
                        for chunk in await store.query(physical_col, query_embedding, k=k * 3, filters=filters):
                            chunk.collection = logical_col
                            vector_hits[chunk.id] = chunk
                    except Exception as exc:
                        failures += 1
                        warnings.append(f"collection_failed:{logical_col}:{type(exc).__name__}")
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
        """Index one owner's specification using revision isolation (embed before cleanup)."""
        if not (self.enabled and getattr(self.settings, "rag_spec_context_enabled", False)):
            return {"status": "disabled"}
        from uuid import uuid4
        from app.rag.chunker import chunk_spec
        scope = (user_id, spec_id, spec_hash)
        chunks = await asyncio.to_thread(chunk_spec, parsed_spec, spec_id, user_id=user_id, spec_hash=spec_hash)
        self._spec_lexical[scope] = await asyncio.to_thread(
            BM25Index, [(c["id"], c["text"], {**c["metadata"], "collection": SPEC_COLLECTION}) for c in chunks])
        embedder = self._get_embedder()
        if embedder is None:
            return {"status": "indexed", "method": "lexical", "chunks": len(chunks)}
        revision_id = uuid4().hex[:12]
        chunk_cfg_ver = self._chunking_config_version()
        prior_rev = self._spec_active_revisions.get((user_id, spec_id))
        try:
            store = self._get_store()
            embeddings = await embedder.embed([chunk["text"] for chunk in chunks]) if chunks else []
            emb_cfg_ver = embedder.configuration_version
            rev_ids = [f"{c['id']}:{revision_id}" for c in chunks]
            rev_metas = [{**c["metadata"], "revision_id": revision_id,
                          "chunking_configuration_version": chunk_cfg_ver,
                          "embedding_configuration_version": emb_cfg_ver} for c in chunks]
            if chunks:
                await store.upsert(SPEC_COLLECTION, ids=rev_ids, texts=[c["text"] for c in chunks],
                                   embeddings=embeddings, metadatas=rev_metas)
                actual = await store.count(SPEC_COLLECTION, filters={"user_id": user_id, "spec_id": spec_id, "revision_id": revision_id})
                if actual != len(chunks):
                    raise RuntimeError("Private spec revision chunk count mismatch")
            self._spec_active_revisions[(user_id, spec_id)] = {
                "user_id": user_id,
                "spec_id": spec_id,
                "spec_hash": spec_hash,
                "revision_id": revision_id,
                "chunking_configuration_version": chunk_cfg_ver,
                "embedding_configuration_version": emb_cfg_ver,
                "chunks": len(chunks),
            }
            self._spec_vector_indexed.add(scope)
            # Clean up prior revision only after activating the new revision.
            if prior_rev and prior_rev.get("revision_id") != revision_id:
                try:
                    await store.delete_by_filter(SPEC_COLLECTION, {
                        "user_id": user_id, "spec_id": spec_id, "revision_id": prior_rev["revision_id"],
                    })
                except Exception as exc:
                    logger.warning("Prior private spec revision cleanup deferred", error_type=type(exc).__name__)
        except Exception as exc:
            logger.warning("Private specification vectors unavailable; lexical index only", error_type=type(exc).__name__)
            return {"status": "indexed", "method": "lexical", "chunks": len(chunks), "warning": type(exc).__name__}
        return {"status": "indexed", "method": "hybrid", "chunks": len(chunks), "revision_id": revision_id}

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
        report = await ingest_kb(
            self.settings.vector_dir, store=self._get_store(),
            embedder=self._get_embedder(), settings=self.settings, kb_dir=self.kb_dir, rebuild=rebuild,
            progress=lambda **state: self.indexing.update(state),
            active_readers=self._active_readers,
            retire_callback=self._retire_collection,
        )
        if report.status in {"completed", "completed_with_errors", "unavailable", "disabled"}:
            self._version = None
            await self.knowledge_version()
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

    async def status(self, *, user_id: str | None = None) -> dict:
        manifest = KnowledgeManifest.load(self.settings.vector_dir)
        version = None
        content_ver = None
        chunk_cfg_ver = self._chunking_config_version()
        try:
            documents = await asyncio.to_thread(load_corpus, self.kb_dir)
            version = await self.knowledge_version()
            from app.rag.manifest import corpus_content_version, compute_vector_index_version
            content_ver = corpus_content_version(documents)
        except Exception as exc:
            documents = []
            logger.warning("Knowledge corpus unavailable", error_type=type(exc).__name__)
        counts: dict[str, int | None] = {}
        diagnostics: dict[str, str] = {}
        corpus = {"documents": None, "chunks": None, "collections": {}}
        lexical_available = False
        try:
            index = await self._lexical_index(version) if version else None
            lexical_available = index is not None
            corpus = {"documents": len(documents), "chunks": len(index.texts) if index else 0,
                      "collections": {collection: sum(1 for doc in documents if doc.collection == collection)
                                      for collection in PUBLIC_COLLECTIONS}}
        except Exception as exc:
            diagnostics["corpus"] = type(exc).__name__

        dependencies: dict[str, bool] = {}
        dep_import_status: dict[str, str] = {}
        embedder = self._get_embedder()
        provider = getattr(self.settings, "embedding_provider", "none")
        configured_mode = "disabled" if not self.enabled else ("lexical_only" if provider == "none" else "hybrid")

        if provider != "none":
            from app.rag.embeddings import SentenceTransformerEmbedder
            from app.rag.store import ChromaStore
            if embedder is None or isinstance(embedder, SentenceTransformerEmbedder):
                present = _module_present("sentence_transformers")
                dependencies["sentence_transformers"] = present
                dep_import_status["sentence_transformers"] = _module_import_status("sentence_transformers") if present else "not_installed"
            if isinstance(self._get_store(), ChromaStore):
                present = _module_present("chromadb")
                dependencies["chromadb"] = present
                dep_import_status["chromadb"] = _module_import_status("chromadb") if present else "not_installed"
        missing = [name for name, available in dependencies.items() if not available]
        import_failed = [name for name, st in dep_import_status.items() if st == "import_failed"]

        # Model lifecycle (never triggers model download/initialization on status check).
        if not self.enabled or provider == "none":
            model_lifecycle = "disabled_by_configuration"
        elif self._embedder_error:
            model_lifecycle = "initialization_failed"
        elif embedder is not None:
            lc = getattr(embedder, "lifecycle", "initialized")
            model_lifecycle = "not_initialized" if lc == "not_initialized" else (
                "initializing" if lc == "initializing" else
                "initialization_failed" if lc == "initialization_failed" else "initialized"
            )
        else:
            model_lifecycle = "initialization_failed"

        active_col_map = dict(manifest.active_collections or {c: c for c in PUBLIC_COLLECTIONS})
        vector_store_avail = "disabled"
        existing_cols: set[str] = set()
        if self.enabled and provider != "none" and not missing and not import_failed:
            store = self._get_store()
            try:
                existing_cols = set(await store.list_collections())
                vector_store_avail = "available"
            except Exception as exc:
                vector_store_avail = "unavailable"
                diagnostics["vector_store"] = type(exc).__name__

            if vector_store_avail == "available":
                for collection in PUBLIC_COLLECTIONS:
                    physical = active_col_map.get(collection, collection)
                    if physical not in existing_cols:
                        counts[collection] = 0
                        continue
                    try:
                        counts[collection] = await store.count(physical)
                    except Exception as exc:
                        counts[collection] = None
                        diagnostics[collection] = type(exc).__name__
                # Owner-scoped private specification count only (never global).
                if user_id:
                    user_revs = [rev for (uid, _sid), rev in self._spec_active_revisions.items() if uid == str(user_id)]
                    if user_revs and SPEC_COLLECTION in existing_cols:
                        try:
                            total_user_chunks = 0
                            for rev in user_revs:
                                total_user_chunks += await store.count(SPEC_COLLECTION, filters={
                                    "user_id": str(user_id), "spec_id": rev["spec_id"], "revision_id": rev["revision_id"],
                                })
                            counts[SPEC_COLLECTION] = total_user_chunks
                        except Exception as exc:
                            counts[SPEC_COLLECTION] = None
                            diagnostics[SPEC_COLLECTION] = type(exc).__name__
                    else:
                        counts[SPEC_COLLECTION] = 0 if SPEC_COLLECTION in existing_cols else None
                else:
                    counts[SPEC_COLLECTION] = None
            else:
                counts = {collection: None for collection in (*PUBLIC_COLLECTIONS, SPEC_COLLECTION)}
        elif embedder is not None:
            counts = {collection: None for collection in (*PUBLIC_COLLECTIONS, SPEC_COLLECTION)}

        emb_cfg_ver = embedder.configuration_version if embedder is not None else "none"
        expected_vidx_ver = (
            compute_vector_index_version(content_ver, chunk_cfg_ver, emb_cfg_ver)
            if content_ver and embedder is not None else None
        )
        all_active_exist = all(active_col_map.get(c, c) in existing_cols for c in PUBLIC_COLLECTIONS)
        indexed_version = manifest.knowledge_version
        index_current = bool(
            version
            and manifest.documents
            and all_active_exist
            and manifest.corpus_content_version == content_ver
            and manifest.chunking_configuration_version == chunk_cfg_ver
            and manifest.embedding_configuration_version == emb_cfg_ver
            and manifest.vector_index_version == expected_vidx_ver
        )
        vector_freshness = "not_built" if not manifest.documents else ("current" if index_current else "stale")

        if not self.enabled or provider == "none":
            readiness = "disabled_by_configuration"
        elif missing:
            readiness = "dependency_not_installed"
        elif import_failed:
            readiness = "dependency_import_failed"
        elif model_lifecycle == "initializing":
            readiness = "model_initializing"
        elif model_lifecycle == "initialization_failed":
            readiness = "model_initialization_failed"
        elif vector_store_avail == "unavailable":
            readiness = "vector_store_unavailable"
        elif model_lifecycle == "not_initialized":
            readiness = "model_not_initialized"
        elif vector_freshness == "not_built":
            readiness = "index_not_built"
        elif vector_freshness == "stale":
            readiness = "index_stale"
        else:
            readiness = "retrieval_operational"

        warnings: list[str] = []
        if missing:
            warnings.append(f"Missing optional dependencies: {', '.join(missing)}. Run: python -m pip install -e '.[rag]'")
        if import_failed:
            warnings.append(f"Dependency import failed: {', '.join(import_failed)}.")
        if model_lifecycle == "not_initialized":
            warnings.append("Embedding model is not initialized yet; run Reindex KB to initialize.")
        if vector_freshness == "not_built":
            warnings.append("Vector index has not been built yet.")
        elif vector_freshness == "stale":
            warnings.append("Vector index is stale relative to current corpus or configuration; reindex recommended.")

        effective_mode = (
            "disabled" if not self.enabled else
            "hybrid" if (readiness == "retrieval_operational" and lexical_available) else
            "vector_only" if (readiness == "retrieval_operational" and not lexical_available) else
            "lexical_only" if (lexical_available and getattr(self.settings, "rag_lexical_fallback_enabled", True)) else
            "unavailable"
        )

        return {
            "rag_enabled": self.enabled, "embedding_provider": provider,
            "embedding_model": self.embedding_model, "knowledge_version": version,
            "corpus_content_version": content_ver,
            "chunking_configuration_version": chunk_cfg_ver,
            "embedding_configuration_version": emb_cfg_ver,
            "vector_index_version": expected_vidx_ver,
            "indexed_knowledge_version": indexed_version,
            "index_current": index_current,
            "configured_retrieval_mode": configured_mode,
            "effective_retrieval_mode": effective_mode,
            "dependency_availability": dependencies,
            "dependency_import_status": dep_import_status,
            "embedding_model_lifecycle": model_lifecycle,
            "vector_store_availability": vector_store_avail,
            "vector_index_freshness": vector_freshness,
            "lexical_index_availability": "available" if lexical_available else "unavailable",
            "overall_retrieval_readiness": readiness,
            "actionable_warnings": warnings,
            "lexical_fallback_enabled": getattr(self.settings, "rag_lexical_fallback_enabled", True),
            "spec_context_enabled": getattr(self.settings, "rag_spec_context_enabled", False),
            "collections": counts, "collection_errors": diagnostics, "manifest": manifest.summary(),
            "cache": self.cache.stats(), "operations": dict(self.operations),
            "embedding_initialization_ms": self.embedding_initialization_ms,
            "corpus": corpus, "indexing": dict(self.indexing),
            "vector_state": ("disabled" if self.embedding_model == "none" else
                             "unavailable" if self._embedder_error or missing or import_failed or vector_store_avail == "unavailable" else
                             "failed" if diagnostics else "configured"),
            "embedding_error": self._embedder_error or getattr(embedder, "last_error", None),
            "dependency_preflight": {"discoverable": dependencies, "missing": missing,
                "import_status": dep_import_status,
                "message": ("Install optional vector dependencies from backend: python -m pip install -e '.[rag]'"
                            if missing else None),
                "scope": "Package discovery and importability only; model loading is not triggered automatically."},
        }


def _module_present(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


def _module_import_status(name: str) -> str:
    if name in sys.modules:
        return "installed"
    try:
        importlib.import_module(name)
        return "installed"
    except Exception:
        return "import_failed"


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
