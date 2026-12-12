# AI-Based API Testing Platform V3.0 — Implementation Audit & Verification Report

## 1. Executive Summary

V3.0 upgrades the existing React + TypeScript + Vite + FastAPI + MongoDB platform across eight phased engineering deliverables without rewriting working infrastructure or weakening SSRF/owner-isolation/fixture-privacy guardrails:

1. **Hybrid Contract + Exploratory Test Generation & Wire-Level Execution**: Removed silent category starvation, fixed path-parameter and raw/empty/null/invalid-content-type execution pipelines, introduced category-aware budgeting and check-level completion accounting, and distinguished exploratory `observed` outcomes from contract `passed`/`failed` verdicts.
2. **AI Reliability, Budget Isolation & Targeted Retry**: Split AI usage into four isolated session budget pools (`generation`, `run_analysis`, `analysis`, `repair`), added structured Pydantic candidate validation with per-item rejection and single bounded repair, respected `Retry-After` headers, and added `POST /sessions/{id}/retry-generation` and `POST /sessions/{id}/configure-prerequisites`.
3. **VulnShop V2 OWASP API Top 10 (2023) Laboratory**: Expanded `demo_targets/vulnshop` to cover all 10 OWASP API Security Top 10 (2023) categories paired with compliant `/v2/*` comparison endpoints, excluded `POST /login` from default demo assessment while keeping API2 selectable, bound VulnShop strictly to `127.0.0.1:8001` (or `http://vulnshop:8001` inside Docker), and evaluated against `GROUND_TRUTH.json` post-hoc (`TP=11, FP=1, TN=11, FN=1, recall=0.9167, precision=0.9167, specificity=0.9167`).
4. **Persisted Run-Level AI Post-Execution Analysis**: Implemented `backend/app/analyzer/run_analysis.py` producing structured evidence-backed assessments (including passing/partial/standalone runs and deterministic fallback), stored in MongoDB `run_analyses` and served via `GET /runs/{id}/analysis`, `GET /runs/{id}/findings`, and `POST /runs/{id}/analysis/retry`.
5. **Frontend V3.0 Redesign & Performance Stabilization**: Redesigned `NewSession.tsx` (6-stage wizard), `SessionDetail.tsx` (Category-Level Generation Matrix, Partial Generation Recovery Workspace, filterable Suite Review), `RunDetail.tsx` (6-tab AI Analysis workspace + 10-category OWASP matrix + remediation roadmap), and `ReportView.tsx` (outdated banner + JSON/CSV/HTML/PDF exports), eliminating duplicate run polling and batching SSE events cleanly.
6. **Report Integration & Backwards Compatibility**: Embedded `run_analysis`, `analysis_revision`, stale-report detection (`outdated` / `outdated_reason`), and CSV export into `ReportGenerator` and `/api/v1/reports` while keeping historical `formats_available` (`["html", "json"]` / `+ ["pdf"]`) and existing collections compatible without clearing MongoDB.

---

## 2. Verified Root Causes & Implemented Fixes

| Area | Original Defect / Root Cause | Affected Files | Implemented V3.0 Fix |
|---|---|---|---|
| **Category Starvation & Silent Drops** | `evaluate_checks()` required explicit documented 4xx responses/constraints before queuing checks, and fixed per-endpoint caps allowed functional cases to exhaust budget before `edge`, `malformed`, and `security`. | `backend/app/generators/catalogue.py`, `backend/app/generators/deterministic.py`, `backend/app/generators/coverage.py`, `backend/app/generators/policy.py` | Introduced `testing_approach` (`contract` vs `exploratory`), `expectation_source`, `check_ids`, explicit 8-state endpoint-category status (`generated_validated`, `partially_covered`, `not_applicable`, `requires_fixture`, `requires_identity`, `blocked_by_policy`, `unsupported`, `generation_failed`), and category-aware quotas (`functional`, `edge`, `malformed`, `security`). |
| **Missing Edge/Malformed Targets & Payloads** | `input_targets()` omitted path parameter mutations; `RequestTemplate` and `HttpExecutor` could not cleanly send raw malformed JSON strings, empty bodies, explicit JSON `null`, or wrong `Content-Type` headers without coercing or rejecting at build time. | `backend/app/generators/deterministic.py`, `backend/app/executor/engine.py`, `backend/app/executor/evidence.py`, `backend/app/api/schemas/test_cases.py` | Added path-parameter target extraction, `edge.empty_object_body`, `raw_body`, `empty_body`, `json_null`, `invalid_content_type` payload serialization, sanitized wire-evidence capture, and `observed` execution verdict for exploratory checks. |
| **Premature Unit Completion** | `orchestrator.py` and `agents/planner.py` marked an endpoint generation unit done whenever >=1 case succeeded, masking missing edge/malformed/security checks; cache keys ignored catalogue version, strategy, and prerequisite availability. | `backend/app/generators/orchestrator.py`, `backend/app/agents/planner.py`, `backend/app/agents/suite_review.py`, `backend/app/generators/cache.py`, `backend/app/assessment/context.py` | Added check-level and category-level completion accounting per unit, extended `generation_cache_v2` composite keys (spec hash, endpoint schema hash, catalogue version, strategy, testing approach, model, prompt/RAG version, prerequisites), and preserved valid deterministic + AI cases on partial failure. |
| **AI Provider Failures & Budget Exhaustion** | Single shared AI budget allowed generation or per-finding triage to starve run-level Analyze; one invalid JSON candidate invalidated an entire batch; missing `Retry-After` handling and no in-session partial retry API. | `backend/app/ai/orchestrator.py`, `backend/app/ai/budget.py`, `backend/app/ai/providers/openai_compat.py`, `backend/app/generators/enhancer.py`, `backend/app/generators/prompts/endpoint_gap.j2`, `backend/app/api/routes/sessions.py` | Isolated budgets into `generation`, `run_analysis`, `analysis`, and `repair`; added Pydantic per-candidate validation + 1 bounded repair; honored HTTP `Retry-After` + bounded backoff; added `POST /sessions/{id}/retry-generation` and `POST /sessions/{id}/configure-prerequisites`. |
| **VulnShop Login Failure & Stale Spec Reuse** | Default demo included generic `POST /login`, causing expected-success failures; `NewSession.tsx` matched specs by `"VulnShop"` name string; Docker service lacked explicit loopback host binding and container service URL (`http://vulnshop:8001`). | `demo_targets/vulnshop/main.py`, `GROUND_TRUTH.json`, `INTENDED_OPENAPI.json`, `backend/app/modes/specs/vulnshop.json`, `backend/app/modes/catalog.json`, `backend/app/api/routes/catalog.py`, `docker-compose.yml`, `frontend/src/pages/NewSession.tsx` | Replaced name matching with versioned catalog ID + SHA-256 `spec_hash` verification; excluded `POST /login` from default preset via backend-injected synthetic identities (`alice`, `bob`, `admin`, `anonymous`) and fixtures (`user_id=1`, `order_id=101`, `product_id=1`) with optional `include_auth_demo`; added stateful reset (`POST /_demo/reset`) and all 10 OWASP `/v2` compliant comparison endpoints. |
| **Shallow Post-Run Analyze** | `POST /runs/{id}/analyze` only ran deterministic triage + per-finding explanation requiring `session_id`; UI only displayed a toast banner without structured interpretation, category breakdown, or OWASP matrix. | `backend/app/analyzer/run_analysis.py`, `backend/app/analyzer/explanations.py`, `backend/app/analyzer/review.py`, `backend/app/api/routes/runs.py`, `backend/app/api/schemas/runs.py`, `backend/app/db/mongo.py`, `backend/app/job_recovery.py` | Built owner-scoped `run_analysis.py` supporting passed, partial, standalone, and deterministic-fallback runs; verified every cited evidence/result/finding ID against persisted records; separated `evidence_review_status` from `ai_analysis_status`; added idempotent analysis job recovery and preserved human `confirmed`/`dismissed` reviews on reanalysis. |
| **UI Polling Flicker & Report Gaps** | Duplicate `useRun` polling inside `RunDetail.tsx` and `useRuns.ts`, unbatched SSE events, monolithic non-lazy bundle chunks, immediate `revokeObjectURL`, and reports lacking persisted `run_analysis` revision & CSV export. | `frontend/src/App.tsx`, `useRuns.ts`, `useSSE.ts`, `NewSession.tsx`, `SessionDetail.tsx`, `RunDetail.tsx`, `ReportView.tsx`, `backend/app/reports/*`, `backend/app/api/routes/reports.py` | Consolidated single-source React Query polling (`keepPreviousData`, tab-preserving updates), 120ms SSE event batching, `React.lazy` route splitting, deferred `revokeObjectURL`, stale-report detection (`outdated`), CSV export (`/runs/{id}/csv`, `/reports/{id}/download?format=csv`), and guarded `run_analyses` queries against unit-test stubs. |

---

## 3. Revised Pipeline Architecture

### 3.1 Hybrid Test Generation Flow

```
OpenAPI / Postman Spec -> Normalize & Capability Extract -> Assessment Context (Identities + Fixtures + TargetGuard)
  -> Per-Endpoint Category Plan (Functional / Edge / Malformed / Security)
  -> Deterministic Baseline (Contract + Bounded Exploratory Checks, category-aware quota)
  -> RAG Retrieval (BM25 / Chroma) -> Structured AI Gap Enhancement (Pydantic per-candidate filter + 1 repair)
  -> Suite Review & Deduplication -> Human Suite Approval -> Dependency-Ordered Execution (Passed / Failed / Observed / Blocked / Inconclusive / Error)
```

- **State & Ordering Isolation**: `backend/app/executor/runner.py` orders state-dependent VulnShop workflows and restricts mutating scenarios cleanly; `POST /_demo/reset` restores deterministic synthetic VulnShop state.
- **Operating Modes**: API execution target (`local` vs `online`, controlled by `TargetGuard` and destination policies) is completely independent of AI provider mode (`deterministic_only`, `ollama` / local OpenAI-compat, `nim` / `openrouter` / cloud).

### 3.2 Run-Level AI Post-Execution Analysis Architecture

```
Run Execution Complete -> POST /runs/{id}/analyze
  -> Stage 1: Deterministic Evidence Classification (findings.py -> assessment_findings) -> evidence_review_status="completed"
  -> Stage 2: Aggregate AI Run Analysis (run_analysis.py -> isolated `run_analysis` budget pool)
      -> Sanitized Evidence Context (redacted headers/tokens, measured outcome counts, findings, OWASP stats, RAG citations)
      -> Strict Pydantic Schema + Evidence ID Verification (rejects hallucinated evidence/result/finding IDs)
      -> Fallback: Structured deterministic summary (`ai_analysis_status="fallback_completed"` / `"budget_exhausted"` / `"failed"`)
      -> Persist in MongoDB `run_analyses` + update `test_runs.analysis_revision` & `ai_analysis_status`
```

Human `confirmed` / `dismissed` review decisions in `assessment_findings` are never overwritten by reanalysis (`POST /runs/{id}/analyze` or `POST /runs/{id}/analysis/retry`).

---

## 4. Updated API Endpoints

- **Catalog (`backend/app/api/routes/catalog.py`)**:
  - `GET /api/v1/catalog` — Lists bundled catalog specs with `version` and `spec_hash`.
  - `POST /api/v1/catalog/{catalog_id}/import` — Imports/updates latest catalog spec matching `catalog_id` + `spec_hash` without mutating historical snapshots.
- **Sessions (`backend/app/api/routes/sessions.py`)**:
  - Supports `demo_preset="vulnshop"` and `include_auth_demo` (bool), exposing sanitized `identity_readiness` and `fixture_readiness`.
  - `POST /api/v1/sessions/{session_id}/retry-generation` — Targets `failed_categories`, specific `endpoint_ids`, or `missing_check_ids`, or switches to deterministic fallback in-session without losing valid cases or creating duplicates.
  - `POST /api/v1/sessions/{session_id}/configure-prerequisites` — Applies synthetic/user identity & fixture bindings and recomputes category readiness.
- **Runs & Analysis (`backend/app/api/routes/runs.py`)**:
  - `POST /api/v1/runs/{run_id}/analyze` — Starts deterministic review + persisted run-level AI interpretation (supports standalone and session runs; prevents duplicate active jobs).
  - `GET /api/v1/runs/{run_id}/analysis` — Returns owner-scoped `run_analyses` document with lifecycle states, metrics, category breakdowns, findings, OWASP 10-category matrix, and remediation roadmap.
  - `GET /api/v1/runs/{run_id}/findings` — Owner-scoped findings with review status and sanitized evidence references.
  - `POST /api/v1/runs/{run_id}/analysis/retry` — Retries incomplete or failed aggregate AI interpretation while preserving reviewed findings.
- **Reports (`backend/app/api/routes/reports.py`)**:
  - Returns `analysis_revision`, `outdated`, and `outdated_reason` when `run.analysis_revision != report.analysis_revision`.
  - `GET /api/v1/reports/runs/{run_id}/csv` and `GET /api/v1/reports/{report_id}/download?format=csv` — Streaming CSV export alongside HTML, PDF, and JSON.

---

## 5. VulnShop V2 OWASP API Top 10 (2023) Coverage Matrix

Measured via `cd backend && .venv312/bin/python -m eval.vulnshop_security_eval` against `VulnShop V2 in-process ASGI transport` (40 approved checks across 50 applicable checks, 8 manual-assessment checks, `ground_truth_used_in_generation_or_classification: false`):

- **Intended Spec Eval**: `TP = 11`, `FP = 1`, `TN = 11`, `FN = 1`, **`recall = 0.9167`**, **`precision = 0.9167`**, **`specificity = 0.9167`** (vs Original naive spec recall `0.0`).
- **Simulated vs Observed Distinction**: `API7:2023` (`POST /fetch` vs `/v2/fetch`) and `API10:2023` (`POST /integrations/shipping-quote` vs `/v2/integrations/shipping-quote`) are explicitly marked `simulated: true` (no real outbound requests made).
- **Truthful Unresolved Gap**: `API2:2023` (`POST /login` vs `/v2/login` brute-force/lockout header demonstration) was excluded from default anonymous/non-login batch (`FN = 1` in non-login default eval; selectable via `include_auth_demo=true`), and `POST /v2/integrations/shipping-quote` produced 1 false positive (`FP = 1`) in heuristic upstream validation triage. We do **not** claim 100% detection accuracy.

| OWASP Category | Vulnerable Endpoint | Compliant Comparison | Simulated | Eval Classification |
|---|---|---|---|---|
| `API1:2023` | `GET /users/{user_id}`, `GET /orders/{order_id}` | `GET /v2/users/{user_id}`, `GET /v2/orders/{order_id}` | No | `TP` / `TN` |
| `API2:2023` | `POST /login` | `POST /v2/login` | No | `FN` (default non-login scope; selectable via `include_auth_demo`) / `TN` |
| `API3:2023` | `PATCH /users/{user_id}/profile` (mass assignment) | `PATCH /v2/users/{user_id}/profile` | No | `TP` / `TN` |
| `API4:2023` | `GET /products` (unbounded pagination) | `GET /v2/products` | No | `TP` / `TN` |
| `API5:2023` | `POST /admin/reset`, `GET /admin/audit` | `POST /v2/admin/reset`, `GET /v2/admin/audit` | No | `TP` / `TN` |
| `API6:2023` | `POST /checkout` | `POST /v2/checkout` | No | `TP` / `TN` |
| `API7:2023` | `POST /fetch` | `POST /v2/fetch` | **Yes** | `TP` / `TN` |
| `API8:2023` | `GET /debug` | `GET /v2/debug` | No | `TP` / `TN` |
| `API9:2023` | `GET /v1/legacy/users` | `GET /v2/legacy/users` | No | `TP` / `TN` |
| `API10:2023` | `POST /integrations/shipping-quote` | `POST /v2/integrations/shipping-quote` | **Yes** | `TP` / `FP` |

---

## 6. Configuration Profiles, Migrations & Rollback

### 6.1 Configuration Profiles (`.env.example` & `backend/.env.example`)

1. **Deterministic-only**: `AI_ENABLED=false`, `AI_GENERATION_STRATEGY=gap_based` (zero LLM dependency).
2. **Local AI (Ollama)**: `AI_ENABLED=true`, `AI_PROVIDER=ollama`, `LOCAL_LLM_BASE_URL=http://localhost:11434/v1`, `LOCAL_LLM_MODEL=qwen2.5:7b-instruct`.
3. **Cloud AI (NIM / OpenRouter / OpenAI-compatible)**: `AI_ENABLED=true`, `AI_PROVIDER=nim` (or `openrouter`/`openai_compatible`), corresponding API key + model, `AI_FAILURE_POLICY=deterministic`.
4. **Controlled VulnShop Demo**: `VULNSHOP_BASE_URL=http://127.0.0.1:8001` (or `http://vulnshop:8001` inside `docker-compose.yml`), loopback-bound (`127.0.0.1:8001:8001`).

Independent budget controls in `backend/.env.example`: `AI_GENERATION_MAX_CALLS=35`, `AI_GENERATION_MAX_TOKENS=30000`, `AI_ANALYSIS_MAX_CALLS=8`, `AI_ANALYSIS_MAX_TOKENS=12000`, `AI_REPAIR_MAX_CALLS=8`, `AI_REPAIR_MAX_TOKENS=4000`, `TRIAGE_MAX_TOKENS_PER_SESSION=12000`.

### 6.2 Non-Destructive MongoDB Compatibility & Rollback

- **Existing Collections Preserved**: `users`, `api_specs`, `sessions`, `test_cases`, `test_runs`, `test_results`, `assessment_findings`, `reports`, `generation_units`, `generation_cache_v2` require no destructive schema wipe; new V3 fields (`testing_approach`, `expectation_source`, `evidence_review_status`, `ai_analysis_status`, `analysis_revision`, `outdated`) default safely at read/serialization time.
- **New Collection & Indexes** (`backend/app/db/mongo.py`):
  - `run_analyses`: unique index on `(run_id, user_id, analysis_revision)` and query index on `(run_id, user_id, generated_at DESC)`.
- **Rollback Procedure**:
  1. Checkout prior release tag/commit while leaving `run_analyses` and new nullable document attributes intact (ignored by older models).
  2. If strict index cleanup is desired after rollback: `db.run_analyses.drop()` cleanly removes V3-only persisted analyses without affecting historical `test_runs`, `assessment_findings`, or `reports`.

---

## 7. Automated Verification & Browser Performance Results

All checks below ran after the final code edit on `2026-12-12`:

| Verification Suite | Command | Exact Result |
|---|---|---|
| **Backend Pytest Suite** | `backend/.venv312/bin/pytest backend/tests -q --tb=short` | **`432 passed, 7 skipped`**, 0 failed (`31.18s`). All 7 skipped tests are opt-in external infrastructure tests (`COE_RUN_LOCAL_INTEGRATION`, `COE_RUN_MONGO_MIGRATION`, `COE_REMOTE_DB_CHECK`, `COE_RUN_REMOTE_ASSESSMENT`, `COE_RUN_REMOTE_MIGRATION`, `COE_RUN_CHROMA`, `COE_RUN_SENTENCE_MODEL`). |
| **VulnShop OWASP Eval** | `cd backend && .venv312/bin/python -m eval.vulnshop_security_eval` | **`TP=11, FP=1, TN=11, FN=1`**, `recall=0.9167`, `precision=0.9167`, `specificity=0.9167`. |
| **Frontend Lint / TypeCheck / Vite Build** | `cd frontend && npm run lint && npx tsc --noEmit && npm run build` | Exit `0` (0 warnings, 0 errors; entry chunk `dist/assets/index-*.js` `304.45 kB` / gzip `92.99 kB`; lazy route chunks generated for `NewSession`, `SessionDetail`, `RunDetail`, `ReportView`). |
| **Playwright Chromium E2E Suite** | `cd frontend && node --test tests/v3-workflow-e2e.mjs tests/evidence-viewer.mjs tests/spec-upload-auth.mjs` | **`3 passed, 0 failed`** (`8.99s`). Measured metrics in `v3-workflow-e2e.mjs`: `loadMs=705`, `runPolls=4`, `analysisPolls=4`, `consoleErrors=0`, `pageErrors=0` across light/dark theme toggle, mobile/desktop viewports, tab stability during polling, and PDF/CSV downloads. |

---

## 8. Remaining Limitations & Environment Notes

1. **External Live Service Integrations**: Live MongoDB/Chroma/SentenceTransformer/Ollama/Cloud LLM end-to-end runs depend on starting external services (`mongodb`, `ollama`, or valid API keys); default automated CI runs against in-process FastAPI ASGI transports, temp report storage, and deterministic/mocked adapters.
2. **Interactive Auth Brute-Force Scope**: `API2:2023` (`POST /login` vs `POST /v2/login`) requires opting into `include_auth_demo` in the VulnShop preset so ordinary non-auth functional/security demonstrations do not fail on unconfigured login credentials.
3. **Host Chrome Sandbox**: Running Chromium Playwright tests under restricted container sandboxes requires executing `/usr/bin/google-chrome` with host desktop/unsandboxed permissions.
