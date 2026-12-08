"""
Incremental knowledge-base indexing.

Usage (from ``backend/``)::

    python -m app.rag.ingest_kb
    python -m app.rag.ingest_kb --vector-dir ./data/chroma
    python -m app.rag.ingest_kb --rebuild

Each markdown document is split into section-aware chunks (see
``app.rag.chunker``). A manifest beside the vector store records, per document,
its content hash, chunk IDs and the embedding configuration. Unchanged
documents are not re-embedded, changed documents have obsolete chunks replaced,
deleted documents have their chunks removed, and a changed embedding model or a
legacy (non-cosine) collection triggers a rebuild so incompatible vectors are
never mixed.
"""

from __future__ import annotations

import asyncio
import contextlib
import sys
from datetime import UTC, datetime
from pathlib import Path
from time import perf_counter

import structlog

from app.rag.chunker import CHUNKING_VERSION, chunk_markdown
from app.rag.manifest import (
    COLLECTION_MAP,
    KB_DIR,
    PUBLIC_COLLECTIONS,
    DocumentRecord,
    KnowledgeManifest,
    corpus_version,
    load_corpus,
)
from app.rag.schemas import IngestReport

logger = structlog.get_logger()

__all__ = ["COLLECTION_MAP", "KB_DIR", "ingest_kb", "reindex_lock"]

# Single-process guard: concurrent reindex requests share one in-flight run.
_REINDEX_LOCK: asyncio.Lock | None = None
_LOCK_LOOP = None


def reindex_lock() -> asyncio.Lock:
    global _REINDEX_LOCK, _LOCK_LOOP
    loop = asyncio.get_running_loop()
    if _REINDEX_LOCK is None or _LOCK_LOOP is not loop:
        _REINDEX_LOCK, _LOCK_LOOP = asyncio.Lock(), loop
    return _REINDEX_LOCK


async def ingest_kb(
    vector_dir: str | None = None,
    *,
    store=None,
    embedder=None,
    settings=None,
    kb_dir: Path = KB_DIR,
    rebuild: bool = False,
    progress=None,
) -> IngestReport:
    """Index the knowledge base incrementally and return a typed outcome."""
    if settings is None:
        from app.config import get_settings
        settings = get_settings()
    vector_dir = vector_dir or settings.vector_dir
    lock = reindex_lock()
    if lock.locked():
        return IngestReport(status="already_running")
    async with lock:
        # The asyncio lock prevents overlap in one process. A non-blocking OS
        # lock also protects a vector directory shared by local server workers.
        # Lexical-only mode writes no vectors or manifest and needs no file lock.
        if embedder is None and getattr(settings, "embedding_provider", None) == "none":
            return await _ingest(vector_dir, store=store, embedder=embedder, settings=settings, kb_dir=kb_dir,
                                 rebuild=rebuild, progress=progress)
        try:
            import fcntl
        except ImportError:
            fcntl = None
        if fcntl is None:
            return await _ingest(vector_dir, store=store, embedder=embedder, settings=settings, kb_dir=kb_dir,
                                 rebuild=rebuild, progress=progress)
        Path(vector_dir).mkdir(parents=True, exist_ok=True)
        with open(Path(vector_dir) / ".kb-index.lock", "a+") as lock_file:
            try:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return IngestReport(status="already_running")
            try:
                return await _ingest(vector_dir, store=store, embedder=embedder, settings=settings, kb_dir=kb_dir,
                                     rebuild=rebuild, progress=progress)
            finally:
                with contextlib.suppress(OSError):
                    fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


async def _ingest(vector_dir, *, store, embedder, settings, kb_dir, rebuild, progress=None) -> IngestReport:
    started = perf_counter()
    documents = load_corpus(kb_dir)
    version = corpus_version(documents)
    if progress:
        progress(total_documents=len(documents), processed_documents=0, failed_documents=0)
    if embedder is None:
        from app.rag.embeddings import create_embedder
        embedder = create_embedder(settings)
    if embedder is None:
        # Lexical-only configuration: the lexical index is built from the corpus on demand.
        return IngestReport(status="disabled", knowledge_version=version)
    if store is None:
        from app.rag.store import ChromaStore
        store = ChromaStore(path=vector_dir)

    manifest = KnowledgeManifest.load(vector_dir)
    config_version = embedder.configuration_version
    report = IngestReport(status="completed", knowledge_version=version, embedding_model=embedder.model_name)

    try:
        incompatible = rebuild or manifest.embedding_configuration_version not in {None, config_version} \
            or manifest.chunking_version != CHUNKING_VERSION
        for collection in PUBLIC_COLLECTIONS:
            space = await store.distance_space(collection)
            if incompatible or (space is not None and space != "cosine"):
                await store.reset_collection(collection)
                report.rebuilt_collections.append(collection)
        if report.rebuilt_collections:
            manifest.documents = {doc_id: record for doc_id, record in manifest.documents.items()
                                  if record.collection not in report.rebuilt_collections}
    except Exception as exc:
        logger.error("Vector store unavailable for indexing", error_type=type(exc).__name__)
        report.status = "failed"
        report.errors.append(f"vector_store_unavailable:{type(exc).__name__}")
        report.duration_ms = (perf_counter() - started) * 1000
        return report

    manifest.embedding_model = embedder.model_name
    manifest.embedding_configuration_version = config_version
    manifest.chunking_version = CHUNKING_VERSION
    current_ids = {doc.document_id for doc in documents}

    for index, document in enumerate(documents):
        if progress:
            progress(current_document=document.document_id)
        record = manifest.documents.get(document.document_id)
        try:
            if (record and record.content_hash == document.content_hash and record.indexing_status == "indexed"
                    and record.embedding_configuration_version == config_version
                    and record.chunking_version == CHUNKING_VERSION):
                present = await store.existing_ids(record.collection, record.chunk_ids)
                if present == set(record.chunk_ids):
                    report.unchanged += 1
                    continue
            chunks = chunk_markdown(document.text, document_id=document.document_id, category=document.category,
                                    document_version=document.document_version,
                                    max_tokens=settings.rag_chunk_size, overlap_tokens=settings.rag_chunk_overlap)
            texts = [chunk["text"] for chunk in chunks]
            embeddings = await embedder.embed(texts)
            await store.upsert(document.collection, ids=[chunk["id"] for chunk in chunks], texts=texts,
                               embeddings=embeddings, metadatas=[chunk["metadata"] for chunk in chunks])
            new_ids = [chunk["id"] for chunk in chunks]
            if record:
                obsolete = [chunk_id for chunk_id in record.chunk_ids if chunk_id not in new_ids]
                await store.delete_ids(record.collection, obsolete)
                report.chunks_deleted += len(obsolete)
                report.updated += 1
            else:
                report.indexed += 1
            report.chunks_written += len(chunks)
            manifest.documents[document.document_id] = DocumentRecord(
                document_id=document.document_id, content_hash=document.content_hash,
                document_version=document.document_version, collection=document.collection, chunk_ids=new_ids,
                embedding_model=embedder.model_name, embedding_configuration_version=config_version,
                chunking_version=CHUNKING_VERSION, indexing_status="indexed",
                indexed_at=datetime.now(UTC).isoformat())
        except Exception as exc:
            report.failed += 1
            report.errors.append(f"{document.document_id}:{type(exc).__name__}")
            logger.error("Knowledge document indexing failed", document_id=document.document_id,
                         error_type=type(exc).__name__)
            if record:
                record.indexing_status = "failed"
        finally:
            if progress:
                progress(processed_documents=index + 1, failed_documents=report.failed, current_document=None)

    for document_id in sorted(set(manifest.documents) - current_ids):
        record = manifest.documents[document_id]
        try:
            await store.delete_ids(record.collection, record.chunk_ids)
            report.chunks_deleted += len(record.chunk_ids)
            report.deleted += 1
            del manifest.documents[document_id]
        except Exception as exc:
            report.failed += 1
            report.errors.append(f"{document_id}:delete:{type(exc).__name__}")

    manifest.knowledge_version = version if not report.failed else None
    manifest.save(vector_dir)
    if report.failed:
        report.status = "completed_with_errors"
    report.duration_ms = (perf_counter() - started) * 1000
    logger.info("KB indexing complete", **{k: v for k, v in report.as_dict().items() if k != "errors"})
    return report


def _parse_args(argv: list[str]) -> tuple[str | None, bool]:
    vector_dir, rebuild = None, False
    for i, arg in enumerate(argv):
        if arg.startswith("--vector-dir="):
            vector_dir = arg.split("=", 1)[1]
        elif arg == "--vector-dir" and i + 1 < len(argv):
            vector_dir = argv[i + 1]
        elif arg == "--rebuild":
            rebuild = True
    return vector_dir, rebuild


if __name__ == "__main__":
    import json

    directory, force = _parse_args(sys.argv[1:])
    outcome = asyncio.run(ingest_kb(directory, rebuild=force))
    print(json.dumps(outcome.as_dict(), indent=2))
    sys.exit(0 if outcome.status in {"completed", "already_running", "disabled"} else 1)
