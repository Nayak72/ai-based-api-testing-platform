"""Opt-in local persistent Chroma check with a deterministic test embedder.

Run with ``COE_RUN_CHROMA=1 pytest -q tests/test_real_chroma_store.py`` after
installing the optional Chroma dependency. This does not test a semantic model.
"""
import os

import pytest


@pytest.mark.asyncio
@pytest.mark.skipif(os.getenv("COE_RUN_CHROMA") != "1", reason="opt-in Chroma dependency required")
async def test_persistent_chroma_index_and_retrieval(tmp_path):
    pytest.importorskip("chromadb")
    from app.config import Settings
    from app.rag.embeddings import HashingEmbedder
    from app.rag.ingest_kb import ingest_kb
    from app.rag.service import RAGService
    from app.rag.store import ChromaStore

    settings = Settings(_env_file=None, ai_enabled=False, rag_enabled=True, vector_dir=str(tmp_path))
    embedder = HashingEmbedder()
    result = await ingest_kb(settings.vector_dir, settings=settings, store=ChromaStore(settings.vector_dir),
                             embedder=embedder)
    assert result.status == "completed" and result.indexed > 0 and result.chunks_written > 0
    # Reopen the same on-disk store to verify persistence independently of the
    # client that performed indexing.
    from app.rag.manifest import KnowledgeManifest
    store = ChromaStore(settings.vector_dir)
    owasp_col = KnowledgeManifest.load(settings.vector_dir).active_collections["owasp_kb"]
    assert await store.count(owasp_col) > 0
    service = RAGService(settings, store=store, embedder=embedder)
    outcome = await service.retrieve("broken object level authorization user object", purpose="search")
    assert outcome.status == "retrieved" and outcome.method == "hybrid"
    assert any("api1_bola" in chunk.metadata.get("document_id", "") for chunk in outcome.chunks)
