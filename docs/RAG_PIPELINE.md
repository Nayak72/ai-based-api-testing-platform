# RAG pipeline (V2.2)

One process-wide `RAGService` (`backend/app/rag/service.py`) serves knowledge-base search, planning, generation and post-run remediation. Retrieval is independent of AI (`RAG_ENABLED` vs `AI_ENABLED`) and never runs during HTTP dispatch.

```mermaid
flowchart TD
    subgraph Indexing
      KB[kb/*.md, 13 documents] --> CH[Section-aware chunker<br/>≤450 est. tokens, 60 overlap]
      CH --> MAN{knowledge_manifest.json<br/>hash, chunk IDs, embedding config}
      MAN -->|unchanged| SKIP[skip, no embedding]
      MAN -->|changed / new| EMB[Embed in worker thread, L2-normalized]
      MAN -->|deleted| DEL[remove stale chunk IDs]
      EMB --> CHROMA[(Chroma, hnsw:space=cosine)]
    end
    subgraph Retrieval
      Q[query + purpose + scope] --> CACHE{TTL cache<br/>query, purpose, filters, knowledge version,<br/>model, top-k, user scope, spec scope}
      CACHE -->|hit| OUT
      CACHE -->|miss| V[vector: cosine similarity]
      CACHE -->|miss| L[BM25 lexical index of the same chunks]
      V --> H[hybrid 0.7·cos + 0.3·bm25/max]
      L --> H
      L -->|no embedder or vector failure| LEX[lexical only]
      H --> SEL[relevance gate, dedup, ≤2 per document, top-k ≤ 10]
      LEX --> SEL
      SEL --> OUT[RetrievalOutcome<br/>disabled / unavailable / failed / no_relevant_context / retrieved]
    end
    OUT --> P[planning: once per distinct check]
    OUT --> G[generation: once per endpoint with gaps]
    OUT --> T[triage: per distinct remediation query]
    OUT --> S[KB search API]
```

## Chunking and indexing

`chunk_markdown` keeps the document title and heading path in every chunk, splits by heading section, keeps paragraphs together, and bounds chunks by **estimated tokens** (`ceil(words / 0.75)`; not tokenizer tokens). Sections under 40 estimated tokens merge with the next one; oversized sections split on paragraph, then sentence, then word boundaries with a 60-token overlap. No document is truncated. Chunk IDs are `kb:<document>:<index>:<content hash>` and carry document ID, title, section path, category, document version, source URL, chunking version and estimated size.

`python -m app.rag.ingest_kb` (or **Re-index KB**, single-flight) consults the manifest. Unchanged documents whose chunks are still present are skipped; changed documents are re-embedded and their obsolete chunk IDs deleted; deleted documents lose their chunks. A different embedding configuration, a different chunking version, or a collection created by an earlier release with Chroma's implicit L2 space triggers a rebuild so incompatible vectors never mix. The returned report lists indexed, updated, unchanged (`skipped`), deleted and failed documents, written and deleted chunks, rebuilt collections and the knowledge version.

The **knowledge version** is a hash of the chunking version and every document's content hash, so it changes whenever knowledge changes, independent of the embedder. Vector hits whose chunk ID is not in the current corpus are ignored as stale (`stale_vectors_ignored`).

## Ranking and relevance

Collections use cosine distance over L2-normalized embeddings; the store reports `vector_similarity = 1 − distance` (cosine, −1…1). The hybrid score is `0.7·max(cos, 0) + 0.3·bm25 / max(bm25 in candidate set)`. A passage is kept if it shares a distinctive term with the query (BM25 ≥ `MIN_LEXICAL_SCORE = 1.0`) or its cosine similarity is at least `MIN_VECTOR_SIMILARITY = 0.35`. Duplicated passage text is removed, at most two chunks per document are returned, and `top_k` is capped at 10. Scores are ranking signals, not probabilities.

`EMBEDDING_PROVIDER=sentence_transformers` loads `EMBEDDING_MODEL` lazily in a worker thread. `EMBEDDING_PROVIDER=none` uses lexical retrieval only. When the embedder or vector store is unavailable and `RAG_LEXICAL_FALLBACK_ENABLED=true`, retrieval degrades to lexical and records why; with the fallback disabled it returns `unavailable` or `failed`.

## Purposes and context reuse

| Purpose | Caller | Query | Reuse |
| --- | --- | --- | --- |
| `planning` | planner | check title + reference topics | one retrieval per distinct applicable check, shared by all endpoints; references stored on the plan |
| `generation` | enhancer | method, path, summary, open-gap topics | one per endpoint, only when AI enhancement runs; passages are the only knowledge in the prompt |
| `remediation` | triage | interpretation, finding type, mismatch kind, status, intent | one per distinct query within a review |
| `contract_interpretation` | triage | — | structured `contract_lookup` from the normalized schema, not semantic search |
| `search` | KB page | user query | cache |

Retrieved passages are untrusted reference data: they never change applicability, scope, statuses or classifications.

## Scoping

Public collections (`owasp_kb`, `http_kb`) are never filtered by private identifiers. Private specification retrieval is opt-in (`RAG_SPEC_CONTEXT_ENABLED=true`). When enabled, each specification version is indexed once per process (when a session's plan is approved, or on the first scoped KB search): a lexical index always, and owner-scoped vectors when an embedder is configured. Vectors carry `user_id`, `spec_id` and `spec_hash`; a query must supply all three, and only the matching lexical index is consulted. Generation retrieval passes the owner scope, so endpoint passages can come from the user's own specification. The KB API verifies ownership and returns 404 for foreign or absent specifications. Legacy `spec_chunks` vectors lack owner metadata and cannot match. Credentials, headers, examples and response bodies are redacted from specification chunks.

## Cache

`RAG_CACHE_ENABLED`, `RAG_CACHE_MAX_ENTRIES` and `RAG_CACHE_TTL_SECONDS` bound an in-process LRU cache of outcomes. The key includes the normalized query, purpose, collection filters, knowledge version, embedding model, top-k and both private scopes, so one user's context is never served to another and a knowledge change misses. Re-indexing drops entries from older versions. Hits, misses, evictions and invalidations are reported by `/api/v1/kb/status`.

## Evaluation

`backend/eval/retrieval_eval.py` scores `backend/eval/retrieval_dataset.json`: 24 positive queries labelled with relevant documents (9 also with the answering section) across planning, generation, evidence, contract and remediation purposes, plus 4 off-topic negative queries. Odd-numbered queries form the tuning split used for the threshold sweep; even-numbered queries are held out. K = 4.

| Configuration | Split | Positive / negative queries | Recall@4 | MRR | Section hit rate | Empty (positive) | Negatives rejected |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `section_lexical` (BM25, section chunks) | all | 24 / 4 | 0.979 | 0.979 | 0.889 (8/9) | 0.0 | 4/4 |
| | tune | 12 / 2 | 1.000 | 0.958 | 0.800 | 0.0 | 2/2 |
| | holdout | 12 / 2 | 0.958 | 1.000 | 1.000 | 0.0 | 2/2 |

Median latency 1.3 ms per query.

Vector configurations (`original` whole-document L2 with `score > 0.15`, `document_hybrid`, `section_vector`, `section_hybrid`) require the optional embedding model; see [Vector results](#vector-results). Raw results: [`retrieval_eval_lexical.json`](../backend/eval/results/retrieval_eval_lexical.json).

The lexical threshold sweep (0.5–3.0, tuning split) produced identical scores: the negative queries share no distinctive term with the corpus, so the threshold is not binding on this set. `1.0` is kept as a minimal guard, not as a tuned optimum. The cache measurement (the same 28 queries twice) gave 28 hits of 56 lookups; lexical retrieval is already ~1 ms, so warm and cold medians differ little (1.10 vs 1.43 ms).

Limitations: the set is small, was labelled during this implementation and shares vocabulary with the documents (favouring lexical matching); the split separates tuning from reporting but not the author. See [known limitations](KNOWN_LIMITATIONS.md#retrieval).

### Vector & Hybrid Results (V2.3.2 Update)

In V2.3 / V2.3.2, real ChromaDB + Sentence Transformers (`all-MiniLM-L6-v2`, 384-dim) indexing and retrieval were verified:
- **Index configuration identities**: Manifests now track `corpus_content_version`, `chunking_configuration_version` (including `rag_chunk_size` and `rag_chunk_overlap`), `embedding_configuration_version` (model, dimensions, normalization, distance metric), and `vector_index_version`.
- **Safe staged activation & reader protection**: Rebuilds write to versioned collections (`owasp_kb_r<rev>`, `http_kb_r<rev>`), validate counts/dimensions/retrieval before atomic `os.replace()` manifest activation, and defer obsolete collection deletion while in-flight readers are active.
- **Private spec revision isolation**: Private specification chunks are scoped by `(user_id, spec_id, spec_hash, revision_id)` and fall back to normalized contract lookup if the active revision is unavailable.
- **Evaluated hybrid retrieval**: On the expanded 27 positive / 6 negative query set (`backend/eval/results/retrieval_eval_real_20261210.json`), `section_hybrid` achieved Recall@4 = 1.000 and 6/6 negative rejections (vs lexical Recall@4 = 0.9444). Real integration tests (`test_real_chroma_store.py`, `test_real_sentence_transformer.py`) and V2.3.2 Assessment B (`method="hybrid"`, 4 chunks retrieved) passed.
