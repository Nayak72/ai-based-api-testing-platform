# AI-assisted API testing platform

This project is a local FastAPI, React and MongoDB application for contract-derived and optional AI-assisted API testing. A deliberately vulnerable VulnShop application is included for controlled demonstrations.

**The redesign is in progress.** Session suite review and basic validation have been added, but they have not been verified end to end, and important gaps remain in validation, durable request budgets, finding confirmation and reports. Use only an isolated local target for development and demonstrations; do not treat the output as a certified security audit. See [known limitations](docs/KNOWN_LIMITATIONS.md) and the [refactor audit](docs/REFACTOR_AUDIT.md).

Start with [RUN_GUIDE.md](RUN_GUIDE.md) for native setup, configuration, testing and the local demo. The authoritative native backend configuration is `backend/.env`; OS environment variables take precedence. The checked-in example defaults to deterministic mode and does not include credentials.

```mermaid
flowchart LR
    UI[React / Vite] -->|REST and SSE| API[FastAPI]
    API --> DB[(MongoDB)]
    API --> GEN[Contract and optional AI generation]
    GEN --> KB[(Optional general knowledge index)]
    GEN --> REVIEW[User reviews generated suite]
    REVIEW --> EXEC[Controlled HTTP execution]
    EXEC --> DB
    EXEC --> DEMO[Local VulnShop]
```

Additional notes: [architecture](docs/ARCHITECTURE.md), [pipeline](docs/PIPELINE.md), [provider configuration](docs/AI_PROVIDER_CONFIGURATION.md), [testing methodology](docs/TESTING_METHODOLOGY.md), and [demo guide](docs/DEMO_GUIDE.md).
