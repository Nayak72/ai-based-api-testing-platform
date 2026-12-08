# Architecture

The project is a modular monolith. FastAPI routes provide authentication, specification import, session management, execution results and reports. MongoDB repositories hold users, specifications, sessions, generated cases, run results and report records. A React/TypeScript frontend uses REST and SSE. HTTPX sends requests to a selected target; Jinja renders HTML, and WeasyPrint optionally renders PDF.

```mermaid
flowchart TD
    UI[React / Vite] --> API[FastAPI routes]
    API --> DB[(MongoDB)]
    API --> Pipeline[Session worker and stage tracker]
    Pipeline --> Parse[OpenAPI / Postman normalization]
    Pipeline --> Plan[Deterministic planning]
    Plan --> Generate[Baseline and optional AI generation]
    Generate --> Gateway[Configured AI gateway]
    Generate --> RAG[Optional general knowledge retrieval]
    RAG --> Chroma[(ChromaDB)]
    Generate --> Approval[Versioned suite review and snapshot]
    Approval --> Execution[HTTPX execution]
    Execution --> Target[Authorized target]
    Execution --> DB
    DB --> Reports[HTML and optional PDF]
```

The session workflow is described in [PIPELINE.md](PIPELINE.md). Provider selection is environment-based, and provider profiles do not control new sessions. The current design uses one session workflow; manual run creation and retry are temporarily disabled. The optional Docker files remain separate from native configuration.

Local mode blocks public hosts and requires attestation for private targets. Online mode blocks private and metadata addresses; online security sessions additionally require attestation. Per-host configuration is not required. Target DNS validation is not pinned to the address used by the HTTP transport, so this is not yet a complete boundary for hostile DNS. See [KNOWN_LIMITATIONS.md](KNOWN_LIMITATIONS.md) before using the application.
