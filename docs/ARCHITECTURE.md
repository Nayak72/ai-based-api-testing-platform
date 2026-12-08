# Architecture

```mermaid
flowchart TD
    UI[React session and results views] --> API[FastAPI, owner-scoped REST and SSE]
    API --> S[Session worker]
    S --> P[Specification parsing and plan approval]
    P --> G[Deterministic baseline and optional generation]
    G --> KB[Optional general knowledge retrieval]
    G --> AI[Environment-configured AI gateway]
    G --> V[Validation and approved suite snapshot]
    V --> E[Stateless HTTPX execution]
    E --> T[Approved target]
    E --> A[(MongoDB attempt records)]
    A --> F[Deterministic post-run review]
    F --> M[Versioned methodology guidance]
    F --> D[(Persisted findings)]
    D --> R[AssessmentReportData]
    A --> R
    R --> H[Versioned HTML, JSON and optional PDF]
    H --> UI
```

MongoDB holds the original specification, approval snapshot, generation units, provider-call ledger, results, findings and report metadata. Versioned export files live under the configured report directory. HTML and JSON are generated from one collected model. PDF renders the same HTML. Report generation never dispatches target requests. See the [request lifecycle](REQUEST_EVIDENCE.md), [retrieval workflow](RAG_PIPELINE.md) and [classification rules](FINDING_METHODOLOGY.md).
