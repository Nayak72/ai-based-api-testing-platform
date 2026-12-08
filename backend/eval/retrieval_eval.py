"""Retrieval evaluation over the manually reviewed query set.

Usage (from ``backend/``)::

    python -m eval.retrieval_eval                      # uses EMBEDDING_MODEL if sentence-transformers is installed
    python -m eval.retrieval_eval --lexical-only       # no embedding model required
    python -m eval.retrieval_eval --output eval/results/retrieval_eval.json

Configurations
--------------
``original``          pre-V2.2: one chunk per document (first 4,000 characters), vector search,
                      ``score = 1 - squared L2 distance`` and ``score > 0.15``.
``document_hybrid``   one chunk per document, V2.2 hybrid ranking (isolates the chunking effect).
``section_vector``    V2.2 section chunks, cosine similarity only.
``section_lexical``   V2.2 section chunks, BM25 only (the no-embedding fallback).
``section_hybrid``    V2.2 default: section chunks, cosine re-ranked with BM25.

Metrics: document-level Recall@K and MRR over positive queries, section hit rate where a
section label exists, empty-retrieval frequency for positive queries, negative-query
rejection, per-query latency, and retrieval-cache hit rate on a repeated pass.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import sys
import tempfile
from pathlib import Path
from time import perf_counter

DATASET = Path(__file__).with_name("retrieval_dataset.json")


def _doc(chunk) -> str:
    return (chunk.metadata or {}).get("document_id") or chunk.id


def score_queries(dataset: dict, retrieved: dict[str, list], k: int, split: str | None = None) -> dict:
    queries = [q for q in dataset["queries"] if split is None or q.get("split") == split]
    positives = [q for q in queries if q["relevant_documents"]]
    negatives = [q for q in queries if not q["relevant_documents"]]
    recalls, reciprocal, section_hits, empty = [], [], [], 0
    for query in positives:
        chunks = retrieved[query["id"]][:k]
        docs = [_doc(c) for c in chunks]
        relevant = set(query["relevant_documents"])
        recalls.append(len(relevant & set(docs)) / len(relevant))
        rank = next((i + 1 for i, d in enumerate(docs) if d in relevant), None)
        reciprocal.append(1 / rank if rank else 0.0)
        empty += not chunks
        if query.get("relevant_sections"):
            sections = {(c.metadata or {}).get("section") for c in chunks} | \
                       {part for c in chunks for part in str((c.metadata or {}).get("section_path", "")).split(" + ")}
            section_hits.append(any(s in sections for s in query["relevant_sections"]))
    rejected = sum(not retrieved[q["id"]] for q in negatives)
    return {
        "positive_queries": len(positives), "negative_queries": len(negatives),
        f"recall_at_{k}": round(statistics.mean(recalls), 4), "mrr": round(statistics.mean(reciprocal), 4),
        "section_hit_rate": round(sum(section_hits) / len(section_hits), 4) if section_hits else None,
        "section_labelled_queries": len(section_hits),
        "empty_retrieval_frequency": round(empty / len(positives), 4),
        "negative_rejection_rate": round(rejected / len(negatives), 4) if negatives else None,
    }


async def run(lexical_only: bool, output: Path | None, real_vector: bool = False) -> dict:
    from app.config import Settings
    from app.rag import service as service_module
    from app.rag.embeddings import SentenceTransformerEmbedder
    from app.rag.ingest_kb import ingest_kb
    from app.rag.manifest import load_corpus
    from app.rag.schemas import RetrievedChunk
    from app.rag.store import InMemoryVectorStore

    dataset = json.loads(DATASET.read_text(encoding="utf-8"))
    k = dataset["k"]
    results: dict = {"dataset": str(DATASET.name), "k": k, "configurations": {}, "notes": []}
    embedder = None
    if real_vector and not lexical_only:
        try:
            import sentence_transformers  # noqa: F401
            embedder = SentenceTransformerEmbedder(Settings(_env_file=None, ai_enabled=False).embedding_model)
            started = perf_counter()
            await embedder.embed_one("warm up")
            results["embedding_model"] = embedder.model_name
            results["embedding_model_load_ms"] = round((perf_counter() - started) * 1000, 1)
        except Exception as exc:  # the evaluation must not fabricate vector numbers
            embedder = None
            results["notes"].append(f"Vector configurations not evaluated: {type(exc).__name__}")
    tmp = Path(tempfile.mkdtemp(prefix="retrieval-eval-"))
    base = dict(_env_file=None, ai_enabled=False, rag_enabled=True, vector_dir=str(tmp / "v"), rag_cache_enabled=False)

    async def evaluate(name: str, retrieve) -> None:
        latencies, retrieved = [], {}
        for query in dataset["queries"]:
            started = perf_counter()
            retrieved[query["id"]] = await retrieve(query)
            latencies.append((perf_counter() - started) * 1000)
        metrics = score_queries(dataset, retrieved, k)
        metrics["by_split"] = {split: score_queries(dataset, retrieved, k, split) for split in ("tune", "holdout")}
        metrics.update(latency_ms_median=round(statistics.median(latencies), 3),
                       latency_ms_first=round(latencies[0], 3), latency_ms_p95=round(sorted(latencies)[int(0.95 * (len(latencies) - 1))], 3))
        metrics["retrieved"] = {qid: [c.id for c in chunks] for qid, chunks in retrieved.items()}
        results["configurations"][name] = metrics

    documents = load_corpus()
    if embedder is not None:
        doc_vectors = await embedder.embed([d.text[:4000] for d in documents])

        async def original(query):
            vector = await embedder.embed_one(query["query"])
            scored = []
            for document, doc_vector in zip(documents, doc_vectors):
                cosine = sum(a * b for a, b in zip(vector, doc_vector))
                score = max(0.0, 1.0 - (2 - 2 * cosine))  # Chroma L2 is squared Euclidean on unit vectors
                if score > 0.15:
                    scored.append(RetrievedChunk(id=document.document_id, collection=document.collection,
                                                 text=document.text[:4000], score=score,
                                                 metadata={"document_id": document.document_id}))
            scored.sort(key=lambda c: c.score, reverse=True)
            return scored[:k]
        await evaluate("original", original)

        doc_store = InMemoryVectorStore()
        for document, doc_vector in zip(documents, doc_vectors):
            await doc_store.upsert(document.collection, [document.document_id], [document.text[:4000]], [doc_vector],
                                   [{"document_id": document.document_id, "category": document.category}])

        class DocumentService(service_module.RAGService):
            async def _lexical_index(self, version):
                from app.rag.lexical import BM25Index
                return BM25Index([(d.document_id, d.text[:4000], {"document_id": d.document_id, "collection": d.collection})
                                  for d in documents])
        document_service = DocumentService(Settings(**base), store=doc_store, embedder=embedder)

        async def document_hybrid(query):
            return (await document_service.retrieve(query["query"], purpose=query["purpose"], top_k=k)).chunks
        await evaluate("document_hybrid", document_hybrid)

        section_store = InMemoryVectorStore()
        settings = Settings(**base)
        await ingest_kb(settings.vector_dir, store=section_store, embedder=embedder, settings=settings)
        hybrid = service_module.RAGService(settings, store=section_store, embedder=embedder)

        async def section_hybrid(query):
            return (await hybrid.retrieve(query["query"], purpose=query["purpose"], top_k=k)).chunks
        await evaluate("section_hybrid", section_hybrid)

        async def section_vector(query):
            vector = await embedder.embed_one(query["query"])
            chunks = []
            for collection in ("owasp_kb", "http_kb"):
                chunks += await section_store.query(collection, vector, k=k)
            chunks = [c for c in chunks if c.score >= service_module.MIN_VECTOR_SIMILARITY]
            return service_module._select(chunks, k)
        await evaluate("section_vector", section_vector)

    lexical = service_module.RAGService(Settings(**base, embedding_provider="none"))

    async def section_lexical(query):
        return (await lexical.retrieve(query["query"], purpose=query["purpose"], top_k=k)).chunks
    await evaluate("section_lexical", section_lexical)

    # Threshold sweep for the selected defaults (recorded, never silently applied).
    sweep = []
    original_thresholds = (service_module.MIN_VECTOR_SIMILARITY, service_module.MIN_LEXICAL_SCORE)
    vector_values = (0.2, 0.25, 0.3, 0.35, 0.4, 0.45) if embedder is not None else (None,)
    for vector_threshold in vector_values:
        for lexical_threshold in (0.5, 1.0, 1.5, 2.0, 3.0):
            service_module.MIN_LEXICAL_SCORE = lexical_threshold
            if vector_threshold is not None:
                service_module.MIN_VECTOR_SIMILARITY = vector_threshold
            target = hybrid if embedder is not None else lexical
            retrieved = {q["id"]: (await target.retrieve(q["query"], purpose=q["purpose"], top_k=k, use_cache=False)).chunks
                         for q in dataset["queries"]}
            scored = score_queries(dataset, retrieved, k, "tune")  # thresholds are judged on the tuning split only
            sweep.append({"min_vector_similarity": vector_threshold, "min_lexical_score": lexical_threshold,
                          f"recall_at_{k}": scored[f"recall_at_{k}"], "mrr": scored["mrr"],
                          "negative_rejection_rate": scored["negative_rejection_rate"],
                          "empty_retrieval_frequency": scored["empty_retrieval_frequency"]})
    service_module.MIN_VECTOR_SIMILARITY, service_module.MIN_LEXICAL_SCORE = original_thresholds
    results["threshold_sweep"] = sweep
    results["selected_thresholds"] = {"min_vector_similarity": original_thresholds[0], "min_lexical_score": original_thresholds[1]}

    # Cache: the same queries twice through one cached service.
    cached_settings = {**base, "rag_cache_enabled": True}
    if embedder is None:
        # Measure configured lexical-only caching, not a simulated vector
        # failure (whose fallback outcomes are deliberately not cached).
        cached_settings["embedding_provider"] = "none"
    cached = service_module.RAGService(Settings(**cached_settings),
                                       **({"store": section_store, "embedder": embedder} if embedder is not None else {"embedder": None}))
    timings = {"cold": [], "warm": []}
    for phase in ("cold", "warm"):
        for query in dataset["queries"]:
            started = perf_counter()
            await cached.retrieve(query["query"], purpose=query["purpose"], top_k=k)
            timings[phase].append((perf_counter() - started) * 1000)
    stats = cached.cache.stats()
    results["cache"] = {"hits": stats["hits"], "misses": stats["misses"], "hit_rate": stats["hit_rate"],
                        "cold_median_ms": round(statistics.median(timings["cold"]), 3),
                        "warm_median_ms": round(statistics.median(timings["warm"]), 3),
                        "method": "hybrid" if embedder is not None else "lexical"}
    if output:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(results, indent=2), encoding="utf-8")
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--lexical-only", action="store_true")
    parser.add_argument("--real-vector", action="store_true",
                        help="opt in to sentence-transformers vector comparison (may download/load a model)")
    parser.add_argument("--output", type=Path, default=Path(__file__).parent / "results" / "retrieval_eval.json")
    args = parser.parse_args()
    results = asyncio.run(run(args.lexical_only, args.output, args.real_vector))
    summary = {name: {key: value for key, value in metrics.items() if key != "retrieved"}
               for name, metrics in results["configurations"].items()}
    print(json.dumps({"configurations": summary, "cache": results["cache"], "notes": results["notes"]}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
