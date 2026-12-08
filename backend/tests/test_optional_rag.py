"""Optional RAG dependencies must not prevent core application startup."""
import builtins
import os
import subprocess
import sys
from types import SimpleNamespace

import pytest


def block_optional_imports(monkeypatch, *names):
    original_import = builtins.__import__

    def guarded(name, *args, **kwargs):
        if any(name == blocked or name.startswith(blocked + ".") for blocked in names):
            raise ModuleNotFoundError(f"Optional dependency {name} is unavailable")
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", guarded)


def test_application_import_does_not_require_rag_packages():
    source = '''
import builtins
original = builtins.__import__
def guarded(name, *args, **kwargs):
    if name.split(".")[0] in {"chromadb", "sentence_transformers"}:
        raise ModuleNotFoundError(name)
    return original(name, *args, **kwargs)
builtins.__import__ = guarded
import app.main
'''
    result = subprocess.run([sys.executable, "-c", source], capture_output=True, text=True,
                            env={**os.environ, "AI_ENABLED": "false"}, timeout=30)
    assert result.returncode == 0, result.stderr


@pytest.mark.asyncio
async def test_missing_sentence_transformers_keeps_retriever_optional(monkeypatch, tmp_path):
    import app.config as config
    from app.rag.retriever import get_retriever

    block_optional_imports(monkeypatch, "sentence_transformers", "chromadb")
    monkeypatch.setattr(config, "get_settings", lambda: SimpleNamespace(vector_dir=str(tmp_path), embedding_model="fixture"))
    get_retriever.cache_clear()
    try:
        retriever = get_retriever()
        assert await retriever.retrieve("fixture query", ["owasp_kb"]) == []
    finally:
        get_retriever.cache_clear()


@pytest.mark.asyncio
async def test_missing_chromadb_returns_no_retrieval_results(monkeypatch, tmp_path):
    from app.rag.retriever import Retriever
    from app.rag.store import ChromaStore

    class FixtureEmbedder:
        async def embed_one(self, text):
            return [0.1, 0.2]

    block_optional_imports(monkeypatch, "chromadb")
    retriever = Retriever(ChromaStore(str(tmp_path)), FixtureEmbedder())
    assert await retriever.retrieve("fixture query", ["owasp_kb"]) == []


@pytest.mark.asyncio
async def test_local_model_initialization_and_encoding_leave_event_loop_available(monkeypatch):
    import asyncio
    import threading
    from app.rag.embeddings import SentenceTransformerEmbedder

    embedder = SentenceTransformerEmbedder("fixture")
    main = threading.get_ident()
    calls = []
    def load():
        assert threading.get_ident() != main
        if embedder._model is None:
            calls.append("load")
            embedder._model = SimpleNamespace(encode=lambda texts: SimpleNamespace(tolist=lambda: [[1] for _ in texts]))
    monkeypatch.setattr(embedder, "_load", load)
    assert await asyncio.gather(embedder.embed(["one"]), embedder.embed(["two"])) == [[[1]], [[1]]]
    assert calls == ["load"]
