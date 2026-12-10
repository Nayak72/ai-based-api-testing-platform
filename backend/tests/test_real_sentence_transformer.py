"""Opt-in Sentence Transformers + Chroma retrieval test with a tiny local corpus.

Requires installed optional dependencies and the configured model (which may be
downloaded on first run). No customer or assessment data is used.
"""
import os

import pytest


@pytest.mark.asyncio
@pytest.mark.skipif(os.getenv("COE_RUN_SENTENCE_MODEL") != "1", reason="opt-in local embedding model required")
async def test_real_sentence_transformer_and_chroma_index(tmp_path):
    pytest.importorskip("chromadb")
    pytest.importorskip("sentence_transformers")
    from app.config import Settings
    from app.rag.embeddings import SentenceTransformerEmbedder
    from app.rag.ingest_kb import ingest_kb
    from app.rag.service import RAGService
    from app.rag.store import ChromaStore

    kb = tmp_path / "kb"
    (kb / "owasp_api_top10_2023").mkdir(parents=True)
    (kb / "http_kb").mkdir()
    (kb / "owasp_api_top10_2023" / "authorization.md").write_text(
        "# Object authorization\n\nCheck that a user cannot access another user's order by changing its ID.\n")
    (kb / "http_kb" / "validation.md").write_text(
        "# HTTP validation\n\nA documented validation response can explain rejected malformed input.\n")
    model = os.environ.get("COE_SENTENCE_MODEL", "all-MiniLM-L6-v2")
    settings = Settings(_env_file=None, ai_enabled=False, rag_enabled=True, embedding_provider="sentence_transformers",
                        embedding_model=model, vector_dir=str(tmp_path / "vectors"))
    store, embedder = ChromaStore(settings.vector_dir), SentenceTransformerEmbedder(model)
    indexed = await ingest_kb(settings.vector_dir, settings=settings, store=store, embedder=embedder, kb_dir=kb)
    assert indexed.status == "completed" and indexed.indexed == 2
    service = RAGService(settings, store=ChromaStore(settings.vector_dir), embedder=embedder, kb_dir=kb)
    outcome = await service.retrieve("authorization for another user's order ID", purpose="search")
    assert outcome.status == "retrieved" and outcome.method == "hybrid"
    assert any(chunk.metadata.get("document_id") == "owasp_api_top10_2023/authorization"
               and chunk.vector_similarity is not None for chunk in outcome.chunks)
