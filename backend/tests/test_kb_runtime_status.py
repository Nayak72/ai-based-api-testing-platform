"""Knowledge status reflects the corpus and actual indexing lifecycle."""
import pytest

from app.config import Settings
from app.rag.service import RAGService
from app.rag.store import InMemoryVectorStore


@pytest.mark.asyncio
async def test_lexical_corpus_counts_and_indexing_without_vectors(tmp_path):
    settings = Settings(_env_file=None, ai_enabled=False, rag_enabled=True,
                        embedding_provider="none", vector_dir=str(tmp_path))
    service = RAGService(settings)
    status = await service.status()
    assert status["vector_state"] == "disabled"
    assert status["corpus"]["documents"] > 0
    assert status["corpus"]["chunks"] > 0
    result = await service.retrieve("HTTP status code validation", purpose="search")
    assert result.method == "lexical" and result.status == "retrieved"
    assert not result.warnings
    assert service.reserve_indexing()
    assert not service.reserve_indexing()
    await service.run_reserved_indexing()
    assert service.indexing["status"] == "disabled"
    assert service.indexing["completed_at"]


@pytest.mark.asyncio
async def test_vector_recovery_is_not_hidden_by_fallback_cache(tmp_path):
    from app.rag.embeddings import HashingEmbedder
    from app.rag.ingest_kb import ingest_kb

    settings = Settings(_env_file=None, ai_enabled=False, rag_enabled=True,
                        vector_dir=str(tmp_path), rag_cache_enabled=True)
    store, embedder = InMemoryVectorStore(), HashingEmbedder()
    await ingest_kb(settings.vector_dir, store=store, embedder=embedder, settings=settings)
    service = RAGService(settings, store=store, embedder=embedder)
    store.fail = {"http_kb", "owasp_kb"}
    fallback = await service.retrieve("missing authentication token 401", purpose="search")
    assert fallback.method == "lexical"
    store.fail = set()
    recovered = await service.retrieve("missing authentication token 401", purpose="search")
    assert recovered.cache_hit is False and recovered.method == "hybrid"


@pytest.mark.asyncio
async def test_indexing_error_releases_reservation_and_is_sanitized(tmp_path, monkeypatch):
    settings = Settings(_env_file=None, ai_enabled=False, vector_dir=str(tmp_path))
    service = RAGService(settings)

    async def fail(**kwargs):
        raise RuntimeError("private detail")

    monkeypatch.setattr(service, "reindex", fail)
    assert service.reserve_indexing()
    await service.run_reserved_indexing()
    assert service.indexing["status"] == "failed"
    assert service.indexing["error"] == "indexing_failed:RuntimeError"
    assert service.reserve_indexing()


@pytest.mark.asyncio
async def test_preflight_identifies_missing_vector_packages_without_losing_lexical_search(tmp_path, monkeypatch):
    from app.rag import service as module

    settings = Settings(_env_file=None, ai_enabled=False, rag_enabled=True,
                        embedding_provider="sentence_transformers", vector_dir=str(tmp_path))
    monkeypatch.setattr(module, "_module_present", lambda name: False)
    service = RAGService(settings)
    status = await service.status()
    assert status["vector_state"] == "unavailable"
    assert set(status["dependency_preflight"]["missing"]) == {"chromadb", "sentence_transformers"}
    assert ".[rag]" in status["dependency_preflight"]["message"]
    assert status["corpus"]["chunks"] > 0
    # Avoid loading a model or depending on any installed optional packages.
    service._embedder = None
    service._embedder_error = "ImportError"
    result = await service.retrieve("HTTP status code validation", purpose="search")
    assert result.status == "retrieved" and result.method == "lexical"


@pytest.mark.asyncio
async def test_indexing_progress_tracks_documents_including_unchanged(tmp_path):
    from app.rag.embeddings import HashingEmbedder

    settings = Settings(_env_file=None, ai_enabled=False, rag_enabled=True, vector_dir=str(tmp_path))
    service = RAGService(settings, store=InMemoryVectorStore(), embedder=HashingEmbedder())
    assert service.reserve_indexing()
    await service.run_reserved_indexing()
    status = service.indexing
    assert status["status"] == "completed"
    assert status["total_documents"] > 0
    assert status["processed_documents"] == status["total_documents"]
    assert status["failed_documents"] == 0 and status["current_document"] is None
    assert service.reserve_indexing()
    await service.run_reserved_indexing()
    assert service.indexing["processed_documents"] == service.indexing["total_documents"]
    assert service.indexing["report"]["unchanged"] == service.indexing["total_documents"]


@pytest.mark.asyncio
async def test_failed_index_report_is_visible_in_status(tmp_path):
    from app.rag.embeddings import HashingEmbedder

    settings = Settings(_env_file=None, ai_enabled=False, rag_enabled=True, vector_dir=str(tmp_path))
    class FailedStore(InMemoryVectorStore):
        async def distance_space(self, collection):
            raise RuntimeError("vector unavailable")

    store = FailedStore()
    service = RAGService(settings, store=store, embedder=HashingEmbedder())
    assert service.reserve_indexing()
    await service.run_reserved_indexing()
    assert service.indexing["status"] == "failed"
    assert service.indexing["error"] == "vector_indexing_failed"


@pytest.mark.asyncio
async def test_shared_vector_directory_prevents_overlapping_indexers(tmp_path):
    fcntl = pytest.importorskip("fcntl")
    from app.rag.embeddings import HashingEmbedder
    from app.rag.ingest_kb import ingest_kb

    settings = Settings(_env_file=None, ai_enabled=False, rag_enabled=True, vector_dir=str(tmp_path))
    with (tmp_path / ".kb-index.lock").open("a+") as lock_file:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        report = await ingest_kb(settings.vector_dir, settings=settings, store=InMemoryVectorStore(),
                                 embedder=HashingEmbedder())
        assert report.status == "already_running"
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
    report = await ingest_kb(settings.vector_dir, settings=settings, store=InMemoryVectorStore(),
                             embedder=HashingEmbedder())
    assert report.status == "completed"
