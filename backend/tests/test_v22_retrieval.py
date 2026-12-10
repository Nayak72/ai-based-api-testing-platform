"""V2.2 retrieval: chunking, incremental indexing, scoping, diagnostics and caching (no downloads)."""
import asyncio
import shutil
from pathlib import Path

import pytest
from bson import ObjectId

from app.config import Settings
from app.rag.chunker import chunk_markdown, estimate_tokens
from app.rag.embeddings import HashingEmbedder
from app.rag.ingest_kb import ingest_kb
from app.rag.manifest import KB_DIR, KnowledgeManifest
from app.rag.service import RAGService
from app.rag.store import InMemoryVectorStore


def settings(tmp_path, **overrides):
    values = dict(_env_file=None, ai_enabled=False, rag_enabled=True, vector_dir=str(tmp_path / "vectors"))
    values.update(overrides)
    return Settings(**values)


@pytest.fixture
def kb_copy(tmp_path):
    target = tmp_path / "kb"
    shutil.copytree(KB_DIR, target)
    return target


def test_long_documents_are_completely_chunked_within_bounds():
    sections = []
    for index in range(12):
        paragraph = " ".join(f"word{index}_{n}" for n in range(300))
        sections.append(f"## Section {index}\n{paragraph}\n\nSecond paragraph {index} closes the section.")
    text = "# Long reference\n\n" + "\n\n".join(sections)
    chunks = chunk_markdown(text, document_id="fixture/long", category="http_semantics", document_version="v1",
                            max_tokens=300, overlap_tokens=40)
    assert len(chunks) > 12, "every section is retained and oversized sections are split"
    assert all(estimate_tokens(chunk["text"]) <= 300 for chunk in chunks)
    covered = " ".join(chunk["text"] for chunk in chunks)
    for word in text.split():
        if word.startswith("word") or word.startswith("Second"):
            assert word in covered, f"{word} was dropped"
    assert {chunk["metadata"]["document_title"] for chunk in chunks} == {"Long reference"}
    assert chunks[0]["metadata"]["section_path"].startswith("Section 0")
    assert len({chunk["id"] for chunk in chunks}) == len(chunks)


@pytest.mark.asyncio
async def test_incremental_indexing_skips_updates_and_deletes(tmp_path, kb_copy):
    store, embedder = InMemoryVectorStore(), HashingEmbedder()
    config = settings(tmp_path)
    first = await ingest_kb(config.vector_dir, store=store, embedder=embedder, settings=config, kb_dir=kb_copy)
    assert first.status == "completed" and first.indexed == 13 and first.unchanged == 0
    embedded = embedder.texts_embedded

    second = await ingest_kb(config.vector_dir, store=store, embedder=embedder, settings=config, kb_dir=kb_copy)
    assert second.unchanged == 13 and second.skipped == 13 and second.indexed == 0
    assert embedder.texts_embedded == embedded, "unchanged documents are not re-embedded"

    doc = kb_copy / "http_kb" / "status_codes.md"
    old_ids = set(KnowledgeManifest.load(config.vector_dir).documents["http_kb/status_codes"].chunk_ids)
    doc.write_text(doc.read_text(encoding="utf-8") + "\n\n## Added section\nA new paragraph about 418 responses.\n",
                   encoding="utf-8")
    third = await ingest_kb(config.vector_dir, store=store, embedder=embedder, settings=config, kb_dir=kb_copy)
    manifest3 = KnowledgeManifest.load(config.vector_dir)
    new_ids = set(manifest3.documents["http_kb/status_codes"].chunk_ids)
    http_col = manifest3.active_collections.get("http_kb", "http_kb")
    assert third.updated == 1 and third.unchanged == 12
    assert not (old_ids - new_ids) & set(store.collections[http_col]), "obsolete chunks are removed"
    assert new_ids <= set(store.collections[http_col])

    (kb_copy / "owasp_api_top10_2023" / "api9_inventory.md").unlink()
    fourth = await ingest_kb(config.vector_dir, store=store, embedder=embedder, settings=config, kb_dir=kb_copy)
    manifest4 = KnowledgeManifest.load(config.vector_dir)
    owasp_col = manifest4.active_collections.get("owasp_kb", "owasp_kb")
    assert fourth.deleted == 1
    assert not any(chunk_id.startswith("kb:owasp_api_top10_2023/api9_inventory") for chunk_id in store.collections[owasp_col])
    assert "owasp_api_top10_2023/api9_inventory" not in manifest4.documents


@pytest.mark.asyncio
async def test_embedding_change_and_legacy_l2_collections_trigger_rebuild(tmp_path, kb_copy):
    store = InMemoryVectorStore()
    config = settings(tmp_path)
    await ingest_kb(config.vector_dir, store=store, embedder=HashingEmbedder(64), settings=config, kb_dir=kb_copy)
    changed = await ingest_kb(config.vector_dir, store=store, embedder=HashingEmbedder(128), settings=config, kb_dir=kb_copy)
    assert set(changed.rebuilt_collections) == {"owasp_kb", "http_kb"} and changed.indexed == 13
    http_col = KnowledgeManifest.load(config.vector_dir).active_collections.get("http_kb", "http_kb")
    store.spaces[http_col] = "l2"  # a collection created by an older release
    legacy = await ingest_kb(config.vector_dir, store=store, embedder=HashingEmbedder(128), settings=config, kb_dir=kb_copy)
    new_http_col = KnowledgeManifest.load(config.vector_dir).active_collections.get("http_kb", "http_kb")
    assert legacy.rebuilt_collections == ["http_kb"] and store.spaces[new_http_col] == "cosine"


@pytest.mark.asyncio
async def test_concurrent_reindex_is_single_flight(tmp_path, kb_copy):
    class SlowEmbedder(HashingEmbedder):
        async def embed(self, texts):
            await asyncio.sleep(0.01)  # real embedding runs in a worker thread and yields
            return await super().embed(texts)

    config = settings(tmp_path)
    store = InMemoryVectorStore()
    outcomes = await asyncio.gather(*(ingest_kb(config.vector_dir, store=store, embedder=SlowEmbedder(),
                                                settings=config, kb_dir=kb_copy) for _ in range(2)))
    assert sorted(o.status for o in outcomes) == ["already_running", "completed"]


async def indexed_service(tmp_path, kb_copy, **overrides):
    config = settings(tmp_path, **overrides)
    store, embedder = InMemoryVectorStore(), HashingEmbedder()
    await ingest_kb(config.vector_dir, store=store, embedder=embedder, settings=config, kb_dir=kb_copy)
    return RAGService(config, store=store, embedder=embedder, kb_dir=kb_copy), store, embedder


@pytest.mark.asyncio
async def test_retrieval_cache_and_knowledge_version_invalidation(tmp_path, kb_copy):
    service, _, embedder = await indexed_service(tmp_path, kb_copy)
    first = await service.retrieve("broken object level authorization other user's id", purpose="planning")
    calls = embedder.calls
    second = await service.retrieve("  Broken object level AUTHORIZATION other user's id ", purpose="planning")
    assert first.status == "retrieved" and first.cache_hit is False and first.method == "hybrid"
    assert second.cache_hit is True and second.retrieved_chunk_ids == first.retrieved_chunk_ids
    assert embedder.calls == calls, "a cache hit performs no embedding"
    different_purpose = await service.retrieve("broken object level authorization other user's id", purpose="remediation")
    assert different_purpose.cache_hit is False

    doc = kb_copy / "owasp_api_top10_2023" / "api1_bola.md"
    doc.write_text(doc.read_text(encoding="utf-8") + "\n\n## Note\nExtra guidance.\n", encoding="utf-8")
    after = await service.retrieve("broken object level authorization other user's id", purpose="planning")
    assert after.cache_hit is False and after.knowledge_version != first.knowledge_version


@pytest.mark.asyncio
async def test_collection_failures_are_reported_not_zeroed(tmp_path, kb_copy):
    service, store, _ = await indexed_service(tmp_path, kb_copy, rag_cache_enabled=False)
    store.fail = {"owasp_kb", "http_kb"}
    fallback = await service.retrieve("missing authentication token 401", purpose="search")
    assert fallback.method == "lexical" and fallback.status == "retrieved"
    assert any(w.startswith("collection_failed:owasp_kb") for w in fallback.warnings)
    strict = RAGService(settings(tmp_path, rag_lexical_fallback_enabled=False, rag_cache_enabled=False),
                        store=store, embedder=HashingEmbedder(), kb_dir=kb_copy)
    failed = await strict.retrieve("missing authentication token 401", purpose="search")
    assert failed.status == "failed" and failed.chunks == [] and failed.warnings
    with pytest.raises(RuntimeError):
        await store.count("owasp_kb")
    status = await strict.status()
    assert status["collections"]["owasp_kb"] is None and status["collection_errors"]["owasp_kb"] == "RuntimeError"


@pytest.mark.asyncio
async def test_disabled_lexical_only_and_no_relevant_context(tmp_path, kb_copy):
    disabled = RAGService(settings(tmp_path, rag_enabled=False), store=InMemoryVectorStore(), kb_dir=kb_copy)
    assert (await disabled.retrieve("anything", purpose="search")).status == "disabled"
    lexical = RAGService(settings(tmp_path, embedding_provider="none"), kb_dir=kb_copy)
    outcome = await lexical.retrieve("SSRF url parameter internal metadata", purpose="generation")
    assert outcome.method == "lexical" and outcome.status == "retrieved"
    assert any("ssrf" in chunk.metadata["document_id"] for chunk in outcome.chunks)
    nothing = await lexical.retrieve("zebra giraffe xylophone", purpose="search")
    assert nothing.status == "no_relevant_context" and nothing.chunks == []


@pytest.mark.asyncio
async def test_private_specification_retrieval_is_owner_scoped(tmp_path, kb_copy):
    service, store, embedder = await indexed_service(tmp_path, kb_copy, rag_spec_context_enabled=True,
                                                     rag_cache_enabled=False)
    spec = {"paths": {"/vault": {"get": {"summary": "Owner vault listing secret ledger", "responses": {"200": {}}}}}}
    await service.index_specification(user_id="owner", spec_id="spec-1", spec_hash="h1", parsed_spec=spec)
    # A legacy vector without owner metadata must never be served to anyone.
    vector = (await embedder.embed(["Owner vault listing secret ledger legacy"]))[0]
    await store.upsert("spec_chunks", ["legacy"], ["Owner vault listing secret ledger legacy"], [vector],
                       [{"spec_id": "spec-1", "kind": "endpoint"}])
    owned = await service.retrieve("vault listing secret ledger", purpose="search", user_id="owner",
                                   spec_id="spec-1", spec_hash="h1")
    foreign = await service.retrieve("vault listing secret ledger", purpose="search", user_id="intruder",
                                     spec_id="spec-1", spec_hash="h1")
    unscoped = await service.retrieve("vault listing secret ledger", purpose="search", spec_id="spec-1")
    assert any(chunk.collection == "spec_chunks" for chunk in owned.chunks)
    assert all(chunk.collection != "spec_chunks" for chunk in foreign.chunks)
    assert "legacy" not in owned.retrieved_chunk_ids + foreign.retrieved_chunk_ids
    assert unscoped.status == "failed" and unscoped.warnings == ["unscoped_private_query_rejected"]
    # General knowledge stays available alongside a private scope.
    mixed = await service.retrieve("broken authentication missing token", purpose="search", user_id="owner",
                                   spec_id="spec-1", spec_hash="h1")
    assert any(chunk.collection in {"owasp_kb", "http_kb"} for chunk in mixed.chunks)


@pytest.mark.asyncio
async def test_kb_routes_use_the_shared_service_and_check_ownership(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from fastapi import HTTPException

    import app.rag.embeddings as embeddings
    import app.rag.service as service_module
    from app.api.routes import kb
    from app.db.repositories import spec_repository
    from app.rag.schemas import RetrievalOutcome

    calls = []

    indexed = []

    class FakeService:
        async def ensure_specification_indexed(self, **kwargs):
            indexed.append(kwargs)

        async def retrieve(self, query, **kwargs):
            calls.append(kwargs)
            return RetrievalOutcome(status="no_relevant_context", method="lexical", purpose="search", query=query)

    def forbidden(*args, **kwargs):
        raise AssertionError("routes must not construct embedders per request")

    monkeypatch.setattr(embeddings, "SentenceTransformerEmbedder", forbidden)
    monkeypatch.setattr(service_module, "get_rag_service", lambda: FakeService())
    owner = ObjectId()
    monkeypatch.setattr(spec_repository, "get_by_id", AsyncMock(return_value=None))
    with pytest.raises(HTTPException) as denied:
        await kb.search_kb(owner, q="token", spec_id=str(ObjectId()), limit=3)
    assert denied.value.status_code == 404 and calls == []
    from app.assessment.context import specification_hash
    spec = SimpleNamespace(id=ObjectId(), spec_hash="raw", parsed_spec={"paths": {"/a": {}}})
    monkeypatch.setattr(spec_repository, "get_by_id", AsyncMock(return_value=spec))
    response = await kb.search_kb(owner, q="token", spec_id=str(spec.id), limit=3)
    assert response["status"] == "no_relevant_context"
    expected_scope = {"user_id": str(owner), "spec_id": str(spec.id), "spec_hash": specification_hash(spec.parsed_spec)}
    assert calls[-1] == {"purpose": "search", "top_k": 3, **expected_scope}
    assert indexed[-1]["parsed_spec"] == spec.parsed_spec and indexed[-1]["spec_hash"] == expected_scope["spec_hash"]
    await kb.search_kb(owner, q="token", spec_id=None, limit=3)
    assert "spec_id" not in calls[-1], "public search never carries a private scope"


def test_unsupported_embedding_provider_is_rejected():
    with pytest.raises(ValueError):
        Settings(_env_file=None, ai_enabled=False, embedding_provider="openai")


@pytest.mark.asyncio
async def test_private_specification_context_works_lexically_and_stays_scoped(tmp_path, kb_copy):
    service = RAGService(settings(tmp_path, embedding_provider="none", rag_spec_context_enabled=True), kb_dir=kb_copy)
    spec = {"paths": {"/ledger/entries": {"get": {"summary": "List ledger reconciliation entries",
                                                  "responses": {"200": {"description": "ok"}}}}}}
    first = await service.ensure_specification_indexed(user_id="owner", spec_id="s1", spec_hash="h1", parsed_spec=spec)
    again = await service.ensure_specification_indexed(user_id="owner", spec_id="s1", spec_hash="h1", parsed_spec=spec)
    assert first["method"] == "lexical" and again["status"] == "already_indexed"
    owned = await service.retrieve("ledger reconciliation entries", purpose="generation", user_id="owner",
                                   spec_id="s1", spec_hash="h1")
    other = await service.retrieve("ledger reconciliation entries", purpose="generation", user_id="other",
                                   spec_id="s1", spec_hash="h1")
    stale = await service.retrieve("ledger reconciliation entries", purpose="generation", user_id="owner",
                                   spec_id="s1", spec_hash="h0")
    assert any(c.collection == "spec_chunks" for c in owned.chunks)
    assert not any(c.collection == "spec_chunks" for c in other.chunks + stale.chunks)
