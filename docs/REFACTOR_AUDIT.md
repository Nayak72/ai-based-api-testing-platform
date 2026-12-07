# Refactor audit

This is an initial source audit, not a claim that the redesign or a live assessment is complete.

## Existing architecture

FastAPI routes in `backend/app/api/routes` use MongoDB repositories and Pydantic models. Sessions invoke the workflow in `agents/graph.py`, with stage tracking and SSE events in `agents/stages.py` and `agents/events.py`. The same application also exposes manual generation and run routes. OpenAPI and Postman imports are converted to stored specifications; generators, the HTTP executor, analyzer, RAG components and Jinja/WeasyPrint reports are separate modules. The Vite/React frontend calls these routes and consumes SSE. VulnShop is an intentionally vulnerable local demo.

## Verified issues and work

| Area | Source finding | Intended correction |
| --- | --- | --- |
| Specification | `parsers/common.py` nests operation data while `generators/deterministic.py` reads top-level parameters and responses. | Normalize endpoint fields once and retain compatibility with existing consumers. |
| Generation | `generators/orchestrator.py` captures `deterministic_cases` from the outer loop in concurrent generation tasks, so units can receive the last endpoint's cases. | Pass each unit's own cases to its task. |
| Credentials | `executor/runner.py` decrypts credentials into a run object and immediately reloads that object, losing the credentials. | Keep decrypted values in memory across the reload without persisting them. |
| Persistence | Pydantic serialized `run_id`, `test_case_id`, and `spec_id` as strings while repositories queried using MongoDB ObjectIds; persisted executions could disappear from summaries and reports. | Store native ObjectIds on new writes and query both legacy strings and native IDs. |
| Triage | `agents/triage.py` labels a security response with status 200 or 201 a real bug without verifying vulnerability evidence. | Classify it as requiring review, not a confirmed finding. |
| Ingest | `agents/ingest.py` substitutes a bundled specification based on the user's specification name if content is missing. | Remove the substitution and report missing content. |
| Provider routing | `ai/orchestrator.py` modifies a shared request during format retries and retains the requested model on fallback. | Isolate each provider request and use the fallback's own model. |
| Preflight | `agents/graph.py` probes every configured provider and requires every probe to pass. | A healthy primary should not depend on an optional fallback. |
| Evaluation | `eval/run_eval.py` expects a dictionary but ground truth is an array, counts failed tests as findings, and creates a run without ensuring assessment coverage. | Score explicit confirmed findings only and do not claim unexecuted coverage. |

## Remaining design gaps

The session workflow now also pauses after generation for versioned review, validates selected cases, and freezes a snapshot for execution. Provider selection uses backend environment configuration; profiles cannot override sessions. AI generation retrieves small amounts of general OWASP/HTTP knowledge when available, with source IDs attached to cases, and private specification indexing is disabled. The incomplete legacy cache is disabled. These paths have not been verified against a running database or provider.

Validation covers identity, dependencies, assertions and a bounded subset of request schemas; unsupported complex schema constraints are blocked and fixture confirmation is user attestation. Triage persists conservative evidence-linked observations shared by report formats, without automatically confirming vulnerabilities. Session AI calls reserve call and estimated token budgets with attempt telemetry; provider-reported usage may exceed a reservation. Failed reporting can be retried from persisted results, while interrupted execution is not replayed because in-flight outcomes may be unknown. Automatic and manual request retries and manual run creation remain disabled. Suite edits use a database reservation and version check; a crash or ambiguous write can leave the suite blocked. Pipeline worker coordination is process-local, and DNS validation is not pinned to the address used by the HTTP transport. These are material limitations; this audit does not certify the platform for external targets.

Startup recovery rechecks sessions present at startup after the heartbeat timeout and marks ambiguous execution interrupted. It does not periodically recover workers that fail later. The supported setup uses one backend process; multi-worker leases are not implemented.

## Verification constraints

The checked-in virtual environment lacks runtime packages and pytest. A temporary Python 3.12 environment with lightweight backend and test dependencies was used for mocked/local tests; embedding, ChromaDB and PDF dependencies were not installed there. The deterministic session lifecycle was exercised using an in-memory MongoDB fixture, a mocked HTTP target and simulated PDF failure; this does not establish behavior against real MongoDB or VulnShop. No external target or cloud provider was contacted. The installed Postman CLI does not support `postman status`, so authenticated organization-wide contract discovery was not established.
