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

from app.rag.chunker import CHUNKING_VERSION, chunk_markdown, chunking_configuration_version
from app.rag.manifest import (
    COLLECTION_MAP,
    KB_DIR,
    PUBLIC_COLLECTIONS,
    DocumentRecord,
    KnowledgeManifest,
    compute_vector_index_version,
    corpus_content_version,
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
    active_readers=None,
    retire_callback=None,
) -> IngestReport:
    """Index the knowledge base incrementally via staged replacement and atomic manifest activation."""
    if settings is None:
        from app.config import get_settings
        settings = get_settings()
    vector_dir = vector_dir or settings.vector_dir
    lock = reindex_lock()
    if lock.locked():
        return IngestReport(status="already_running")
    async with lock:
        if embedder is None and getattr(settings, "embedding_provider", None) == "none":
            return await _ingest(vector_dir, store=store, embedder=embedder, settings=settings, kb_dir=kb_dir,
                                 rebuild=rebuild, progress=progress, active_readers=active_readers,
                                 retire_callback=retire_callback)
        try:
            import fcntl
        except ImportError:
            fcntl = None
        if fcntl is None:
            return await _ingest(vector_dir, store=store, embedder=embedder, settings=settings, kb_dir=kb_dir,
                                 rebuild=rebuild, progress=progress, active_readers=active_readers,
                                 retire_callback=retire_callback)
        Path(vector_dir).mkdir(parents=True, exist_ok=True)
        lock_path = Path(vector_dir) / ".kb-index.lock"

        def _try_acquire():
            f = open(lock_path, "a+")
            try:
                fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                return f
            except BlockingIOError:
                f.close()
                return None

        lock_file = await asyncio.to_thread(_try_acquire)
        if lock_file is None:
            return IngestReport(status="already_running")
        try:
            return await _ingest(vector_dir, store=store, embedder=embedder, settings=settings, kb_dir=kb_dir,
                                 rebuild=rebuild, progress=progress, active_readers=active_readers,
                                 retire_callback=retire_callback)
        finally:
            def _release():
                with contextlib.suppress(OSError):
                    fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
                with contextlib.suppress(OSError):
                    lock_file.close()
            await asyncio.to_thread(_release)


def _is_staging_collection(name: str, active_names: set[str]) -> bool:
    if name in active_names:
        return False
    return any(name.startswith(f"{logical}_r") for logical in PUBLIC_COLLECTIONS)


async def _cleanup_staging(store, collections: list[str], active_names: set[str], active_readers=None) -> None:
    for col in collections:
        if _is_staging_collection(col, active_names) and not (active_readers and active_readers.get(col, 0) > 0):
            with contextlib.suppress(Exception):
                await store.delete_collection(col)


async def _ingest(vector_dir, *, store, embedder, settings, kb_dir, rebuild, progress=None,
                  active_readers=None, retire_callback=None) -> IngestReport:
    started = perf_counter()
    documents = load_corpus(kb_dir)
    version = corpus_version(documents)
    content_ver = corpus_content_version(documents)
    chunk_cfg_ver = chunking_configuration_version(settings.rag_chunk_size, settings.rag_chunk_overlap)
    if progress:
        progress(total_documents=len(documents), processed_documents=0, failed_documents=0)
    if embedder is None:
        from app.rag.embeddings import create_embedder
        try:
            embedder = create_embedder(settings)
        except Exception as exc:
            return IngestReport(
                status="failed", knowledge_version=version, corpus_content_version=content_ver,
                chunking_configuration_version=chunk_cfg_ver,
                errors=[f"embedder_init_failed:{type(exc).__name__}"],
                duration_ms=(perf_counter() - started) * 1000,
            )
    if embedder is None:
        # Lexical-only configuration: the lexical index is built from the corpus on demand.
        return IngestReport(status="disabled", knowledge_version=version, corpus_content_version=content_ver,
                            chunking_configuration_version=chunk_cfg_ver, duration_ms=(perf_counter() - started) * 1000)
    if store is None:
        from app.rag.store import ChromaStore
        store = ChromaStore(path=vector_dir)

    manifest = KnowledgeManifest.load(vector_dir)
    active_col_map = dict(manifest.active_collections or {c: c for c in PUBLIC_COLLECTIONS})
    active_names = set(active_col_map.values())

    # Validate dependencies / vector store & clean up any abandoned staging collections safely.
    try:
        existing_cols = set(await store.list_collections())
        await _cleanup_staging(store, list(existing_cols), active_names, active_readers)
    except Exception as exc:
        logger.error("Vector store unavailable for indexing", error_type=type(exc).__name__)
        return IngestReport(
            status="failed", knowledge_version=version, corpus_content_version=content_ver,
            chunking_configuration_version=chunk_cfg_ver, embedding_model=embedder.model_name,
            errors=[f"vector_store_unavailable:{type(exc).__name__}"],
            duration_ms=(perf_counter() - started) * 1000,
        )

    # Probe embedder initialization before staging so model failures never disturb active vectors.
    try:
        if hasattr(embedder, "_load"):
            await asyncio.to_thread(embedder._load)
        elif not hasattr(embedder, "texts_embedded"):
            sample_probe = await embedder.embed(["knowledge index readiness check"])
            if not sample_probe or not sample_probe[0]:
                raise RuntimeError("Empty embedding vector")
    except Exception as exc:
        logger.error("Embedding model initialization failed", error_type=type(exc).__name__)
        return IngestReport(
            status="failed", knowledge_version=version, corpus_content_version=content_ver,
            chunking_configuration_version=chunk_cfg_ver, embedding_model=embedder.model_name,
            errors=[f"model_initialization_failed:{type(exc).__name__}"],
            duration_ms=(perf_counter() - started) * 1000,
        )

    config_version = embedder.configuration_version
    vidx_ver = compute_vector_index_version(content_ver, chunk_cfg_ver, config_version)
    report = IngestReport(
        status="completed", knowledge_version=version, corpus_content_version=content_ver,
        chunking_configuration_version=chunk_cfg_ver, embedding_configuration_version=config_version,
        vector_index_version=vidx_ver, embedding_model=embedder.model_name,
    )

    # Explicit no-op check when corpus, chunking, embedding config, and active collections are all valid and current.
    legacy_space_mismatch = []
    if not rebuild:
        for logical, active_col in active_col_map.items():
            if active_col in existing_cols:
                sp = await store.distance_space(active_col)
                if sp is not None and sp != "cosine":
                    legacy_space_mismatch.append(logical)

    if (
        not rebuild
        and not legacy_space_mismatch
        and manifest.corpus_content_version == content_ver
        and manifest.chunking_configuration_version == chunk_cfg_ver
        and manifest.embedding_configuration_version == config_version
        and manifest.vector_index_version == vidx_ver
        and manifest.documents
        and all(col in existing_cols for col in active_names)
    ):
        all_present = True
        for doc in documents:
            rec = manifest.documents.get(doc.document_id)
            if not rec or rec.indexing_status != "indexed" or rec.content_hash != doc.content_hash:
                all_present = False
                break
            src_col = active_col_map.get(doc.collection, doc.collection)
            if await store.existing_ids(src_col, rec.chunk_ids) != set(rec.chunk_ids):
                all_present = False
                break
        if all_present and set(manifest.documents) == {d.document_id for d in documents}:
            if progress:
                progress(processed_documents=len(documents), failed_documents=0, current_document=None)
            report.unchanged = len(documents)
            report.active_revision = manifest.active_revision
            report.no_op = True
            report.duration_ms = (perf_counter() - started) * 1000
            return report

    next_rev = int(manifest.active_revision or 0) + 1
    staging_col_map = {c: f"{c}_r{next_rev}" for c in PUBLIC_COLLECTIONS}
    staging_names = set(staging_col_map.values())
    new_documents: dict[str, DocumentRecord] = {}
    sample_query_vec: list[float] | None = None
    expected_dim: int | None = getattr(embedder, "dimensions", None)

    compatible_config = (
        not rebuild
        and not legacy_space_mismatch
        and manifest.embedding_configuration_version == config_version
        and manifest.chunking_configuration_version == chunk_cfg_ver
    )
    if legacy_space_mismatch:
        report.rebuilt_collections = list(legacy_space_mismatch)
    elif not compatible_config:
        report.rebuilt_collections = list(PUBLIC_COLLECTIONS)

    current_ids = {doc.document_id for doc in documents}
    for doc_id in set(manifest.documents) - current_ids:
        report.deleted += 1
        report.chunks_deleted += len(manifest.documents[doc_id].chunk_ids)

    try:
        for index, document in enumerate(documents):
            if progress:
                progress(current_document=document.document_id)
            record = manifest.documents.get(document.document_id)
            dst_col = staging_col_map[document.collection]
            src_col = active_col_map.get(document.collection, document.collection)
            reused = False

            if (
                compatible_config
                and record
                and record.content_hash == document.content_hash
                and record.indexing_status == "indexed"
                and record.embedding_configuration_version == config_version
                and (record.chunking_configuration_version or chunk_cfg_ver) == chunk_cfg_ver
                and src_col in existing_cols
            ):
                existing_records = await store.get_records(src_col, record.chunk_ids)
                if len(existing_records) == len(record.chunk_ids) and (
                    expected_dim is None or all(len(r[2]) == expected_dim for r in existing_records)
                ):
                    if sample_query_vec is None and existing_records:
                        sample_query_vec = list(existing_records[0][2])
                        expected_dim = len(sample_query_vec)
                    await store.upsert(
                        dst_col,
                        ids=[r[0] for r in existing_records],
                        texts=[r[1] for r in existing_records],
                        embeddings=[r[2] for r in existing_records],
                        metadatas=[r[3] for r in existing_records],
                    )
                    report.unchanged += 1
                    report.chunks_reused += len(existing_records)
                    new_documents[document.document_id] = DocumentRecord(
                        document_id=record.document_id, content_hash=record.content_hash,
                        document_version=record.document_version, collection=document.collection,
                        chunk_ids=list(record.chunk_ids), embedding_model=embedder.model_name,
                        embedding_configuration_version=config_version, chunking_version=CHUNKING_VERSION,
                        chunking_configuration_version=chunk_cfg_ver, indexing_status="indexed",
                        indexed_at=record.indexed_at,
                    )
                    reused = True

            if not reused:
                chunks = chunk_markdown(
                    document.text, document_id=document.document_id, category=document.category,
                    document_version=document.document_version,
                    max_tokens=settings.rag_chunk_size, overlap_tokens=settings.rag_chunk_overlap,
                )
                texts = [chunk["text"] for chunk in chunks]
                embeddings = await embedder.embed(texts) if texts else []
                if embeddings:
                    if sample_query_vec is None:
                        sample_query_vec = list(embeddings[0])
                        expected_dim = len(sample_query_vec)
                    if expected_dim is not None and any(len(vec) != expected_dim for vec in embeddings):
                        raise ValueError(f"Embedding dimension mismatch for {document.document_id}")
                new_ids = [chunk["id"] for chunk in chunks]
                await store.upsert(
                    dst_col, ids=new_ids, texts=texts, embeddings=embeddings,
                    metadatas=[chunk["metadata"] for chunk in chunks],
                )
                if record and compatible_config:
                    report.updated += 1
                else:
                    report.indexed += 1
                report.chunks_written += len(chunks)
                new_documents[document.document_id] = DocumentRecord(
                    document_id=document.document_id, content_hash=document.content_hash,
                    document_version=document.document_version, collection=document.collection,
                    chunk_ids=new_ids, embedding_model=embedder.model_name,
                    embedding_configuration_version=config_version, chunking_version=CHUNKING_VERSION,
                    chunking_configuration_version=chunk_cfg_ver, indexing_status="indexed",
                    indexed_at=datetime.now(UTC).isoformat(),
                )
            if progress:
                progress(processed_documents=index + 1, failed_documents=report.failed, current_document=None)

        # Validate staging chunk counts, distance space, and representative retrieval before activation.
        for logical, dst_col in staging_col_map.items():
            expected_chunks = sum(len(r.chunk_ids) for r in new_documents.values() if r.collection == logical)
            actual_chunks = await store.count(dst_col)
            if actual_chunks != expected_chunks:
                raise RuntimeError(f"Staging chunk count mismatch for {dst_col}: {actual_chunks} != {expected_chunks}")
            space = await store.distance_space(dst_col)
            if space is not None and space != "cosine":
                raise RuntimeError(f"Staging distance space invalid for {dst_col}: {space}")
            if expected_chunks > 0 and sample_query_vec is not None:
                hits = await store.query(dst_col, sample_query_vec, k=1)
                if not hits:
                    raise RuntimeError(f"Representative retrieval failed on {dst_col}")
    except Exception as exc:
        # Pre-activation failure: discard staging and preserve existing manifest & active collections.
        logger.error("Staged KB indexing failed before activation; preserving active index", error_type=type(exc).__name__)
        for dst_col in staging_names:
            with contextlib.suppress(Exception):
                await store.delete_collection(dst_col)
        report.status = "failed"
        report.failed = max(1, report.failed)
        report.errors.append(f"staged_indexing_failed:{type(exc).__name__}")
        report.duration_ms = (perf_counter() - started) * 1000
        return report

    # Atomic manifest pointer activation.
    old_active_cols = [col for col in active_names if col not in staging_names]
    new_manifest = KnowledgeManifest(
        embedding_model=embedder.model_name,
        embedding_configuration_version=config_version,
        chunking_version=CHUNKING_VERSION,
        chunking_configuration_version=chunk_cfg_ver,
        corpus_content_version=content_ver,
        vector_index_version=vidx_ver,
        knowledge_version=version,
        active_revision=next_rev,
        active_collections=staging_col_map,
        documents=new_documents,
    )
    new_manifest.save(vector_dir)
    report.active_revision = next_rev

    # Post-activation cleanup: never fail or roll back the newly activated index if cleanup errors.
    for old_col in old_active_cols:
        if active_readers and active_readers.get(old_col, 0) > 0:
            if retire_callback is not None:
                retire_callback(old_col)
            continue
        try:
            await store.delete_collection(old_col)
        except Exception as exc:
            logger.warning("Obsolete collection cleanup deferred", collection=old_col, error_type=type(exc).__name__)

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
