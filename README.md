# AI-assisted API testing platform

A local FastAPI, React and MongoDB application for contract-driven, optionally AI- and RAG-assisted API testing with human approval and evidence-based findings. A deliberately vulnerable VulnShop application is included for controlled demonstrations.

**V2.3.2** builds on the V2.2 generation and retrieval architecture with stabilized result-level analysis, cumulative AI triage budgets, atomic vector-index activation, private specification isolation, format-specific report availability, and real ChromaDB / Sentence Transformers / WeasyPrint verification:

- **Contract-driven checks.** A deterministic check catalogue decides what is applicable per endpoint and which fixtures or identities each check needs. A constraint-aware generator produces a validated baseline before any AI work.
- **Gap-driven AI.** The model is called only for checks the baseline could not cover, with one compact prompt per endpoint, bounded calls and cases, structured output, validated case-specific citations and an owner-scoped cache of validated templates.
- **Central RAG.** Section-chunked knowledge with incremental indexing, cosine vectors re-ranked by BM25 (or BM25 alone), typed retrieval outcomes and a bounded cache. It serves planning, generation, KB search and remediation, and private specification retrieval is owner-scoped.
- **Accurate evidence and findings.** Multiple documented statuses per scenario, response schemas taken from the contract, `invalid_definition` assertions, attempts journaled before dispatch, budget counted on real dispatches, seven evidence-based interpretations, cross-case correlation, reviewer decisions, and optional grouped AI explanations that cannot change a classification.

AI (`AI_ENABLED`) and retrieval (`RAG_ENABLED`) are independent; all four combinations run the complete lifecycle in the test suite.

Start with [RUN_GUIDE.md](RUN_GUIDE.md). Configuration lives in `backend/.env` (OS variables take precedence; the UI shows it read-only). Upgrade notes are in the [V2.2 audit](docs/V2_2_AUDIT.md#migration).

```mermaid
flowchart LR
    UI[React / Vite] -->|REST + SSE| API[FastAPI]
    API --> DB[(MongoDB)]
    API --> PLAN[Check catalogue + plan approval]
    PLAN --> GEN[Baseline -> gaps -> bounded AI]
    GEN --> RAG[RAGService: BM25 + optional local vectors]
    PLAN --> RAG
    GEN --> REVIEW[Suite approval]
    REVIEW --> EXEC[Journaled HTTP execution]
    EXEC --> FIND[Interpretation, correlation, guidance]
    FIND --> RAG
    FIND --> REPORT[HTML / PDF / JSON]
```

| Document | Contents |
| --- | --- |
| [V2.3.2 final verification](docs/V2_3_2_FINAL_VERIFICATION.md) | authoritative V2.3.2 stabilization, verification, and test results |
| [V2.3 audit](docs/V2_3_AUDIT.md), [V2.3 runtime fixes](docs/V2_3_RUNTIME_FIXES.md), [Mongo migration](docs/V2_3_MONGO_MIGRATION.md) | V2.3 corrective audit, runtime checks, and migration guide |
| [V2.2 audit](docs/V2_2_AUDIT.md) | historical V2.2 audit, fixed defects, verification results, migration |
| [Implementation matrix](docs/IMPLEMENTATION_MATRIX.md) | requirement-by-requirement status, files, tests and evidence |
| [Architecture](docs/ARCHITECTURE.md) | components and stores |
| [Generation strategy](docs/GENERATION_STRATEGY.md) | catalogue, baseline, gaps, cache, provenance, workflows |
| [RAG pipeline](docs/RAG_PIPELINE.md) | chunking, indexing, ranking, cache, scoping, evaluation |
| [Testing methodology](docs/TESTING_METHODOLOGY.md) | lifecycle, assertions, accuracy evaluation |
| [Finding methodology](docs/FINDING_METHODOLOGY.md) | interpretations, correlation, guidance, explanations |
| [Performance benchmark](docs/PERFORMANCE_BENCHMARK.md) | generation configurations A–E, evidence capture |
| [Known limitations](docs/KNOWN_LIMITATIONS.md) | what is not verified or not supported |
| [Provider configuration](docs/AI_PROVIDER_CONFIGURATION.md), [request evidence](docs/REQUEST_EVIDENCE.md), [demo guide](docs/DEMO_GUIDE.md) | unchanged V2.1 references |
