# AI-assisted API testing platform

This project is a local FastAPI, React and MongoDB application for contract-derived and optional AI-assisted API testing. A deliberately vulnerable VulnShop application is included for controlled demonstrations.

The evidence redesign records prepared requests, dispatch state, response evidence and immutable result IDs. A local MongoDB health-check lifecycle and mocked transports exercise the result and report paths. The broader generation and retrieval redesign remains partial. See the [implementation audit](docs/V2_1_AUDIT.md), [migration instructions](docs/REQUEST_EVIDENCE.md) and [known limitations](docs/KNOWN_LIMITATIONS.md).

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
