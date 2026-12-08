# Architecture (V2.2)

A modular monolith: one FastAPI process, MongoDB, an optional local ChromaDB directory, and a React/TypeScript UI. No queue, cache server or extra service is required.

```mermaid
flowchart TD
    UI[React workspace: plan, suite review, results, findings, KB, settings] -->|REST + SSE| API[FastAPI, owner-scoped routes]
    API --> W[Session worker - single process]
    W --> PRE[Preflight: provider probe, spec hash]
    PRE --> CTX[AssessmentContext<br/>scope, identity flags, fixtures, links, provider snapshot, knowledge version]
    CTX --> PLAN[Planner: check catalogue + retrieved rationale]
    PLAN -->|human approval| GEN[Endpoint-centric generation]
    GEN --> DET[Deterministic baseline<br/>constraint-aware values]
    DET --> VAL[Shared ValidationContext]
    VAL --> COV[Coverage matrix and gaps]
    COV -->|gaps only| GCACHE[(generation_cache_v2)]
    COV -->|cache miss| ENH[Enhancer: one compact prompt per endpoint]
    ENH --> GW[AI gateway: env provider, budget, fallback policy]
    GW --> LLM[NIM / OpenRouter / Ollama / compatible]
    ENH --> VAL
    VAL -->|human approval: frozen snapshot + execution requirements| EXEC[Executor]
    EXEC --> JOURNAL[(test_results: journal before dispatch, finalize after)]
    EXEC --> CONTRACT[Contract resolver: schema by received status]
    EXEC --> TARGET[Authorized target]
    JOURNAL --> CLASSIFY[Deterministic interpretation + correlation]
    CLASSIFY --> GUIDE[Guidance: contract lookup, RAG remediation, section fallback]
    GUIDE --> EXPLAIN[Optional grouped AI explanations]
    EXPLAIN --> FIND[(assessment_findings)]
    FIND --> REPORT[AssessmentReportData -> HTML / PDF / JSON]
    JOURNAL --> REPORT

    subgraph RAG[Central RAGService]
      RS[retrieve: typed outcome] --> RC[(TTL retrieval cache)]
      RS --> LEX[BM25 lexical index]
      RS --> VEC[(Chroma, cosine, normalized embeddings)]
      ING[Incremental ingestion + manifest] --> VEC
    end
    PLAN -.planning.-> RS
    ENH -.generation.-> RS
    GUIDE -.remediation.-> RS
    API -.KB search, owner-scoped.-> RS
```

| Store | Contents |
| --- | --- |
| `api_specs` | uploaded and normalized specifications |
| `sessions` | lifecycle state, plan (checks, knowledge references), `assessment_context` (no credentials), `generation_metrics`, approved snapshot, `approved_execution_requirements`, encrypted credentials |
| `generation_units` | one record per endpoint: validation fingerprints, coverage entries, gaps, timings, retrieval activity, AI calls, cache use, workflows |
| `test_cases` | generated cases with intent, checks, allowed statuses and provenance |
| `generation_cache_v2` | owner-scoped validated AI templates (TTL) |
| `ai_calls` | provider-call ledger (provider, model, retries, fallback, tokens, duration) |
| `test_runs`, `test_results` | runs and immutable attempts (journaled `in_progress` → finalized; `interrupted` on recovery) |
| `assessment_findings` | correlated findings with review state, knowledge activity and optional AI explanations |
| `reports` + files | versioned HTML/JSON/PDF built from one snapshot |
| `VECTOR_DIR` | Chroma collections and `knowledge_manifest.json` (derived; safe to rebuild) |

Related: [generation strategy](GENERATION_STRATEGY.md), [RAG pipeline](RAG_PIPELINE.md), [finding methodology](FINDING_METHODOLOGY.md), [request evidence](REQUEST_EVIDENCE.md).
