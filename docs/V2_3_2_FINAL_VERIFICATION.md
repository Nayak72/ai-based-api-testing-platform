# V2.3.2 Final Verification & Stabilization Record

## 1. Overview

This document is the authoritative verification record for **API Testing Platform V2.3.2**. It consolidates the targeted correctness, usability, retrieval, reporting, and verification fixes completed on top of the V2.3 modular monolith architecture without introducing distributed infrastructure (no microservices, Redis, Kafka, Celery, or Kubernetes).

## 2. Confirmed Root Causes Fixed

1. **Individual result analysis status (`backend/app/analyzer/result_analysis.py`, `explanations.py`, `review.py`)**:
   - *Root cause*: `build_result_analysis()` collapsed result-level status into `run.analysis_status`, and `explain_findings()` did not persist per-finding explanation states.
   - *Fix*: Separated `deterministic_assessment_status`, `result_ai_analysis_status`, `related_finding_analysis_status`, and `run_analysis_status`; persisted per-finding `ai_explanation_status` / `ai_explanation_error` on `assessment_findings`; excluded `not_required` findings from AI eligibility; preserved completed explanations across retries and run-wide failures.
2. **Duplicated & raw-JSON Result Analysis UI (`frontend/src/pages/RunResultDetail.tsx`)**:
   - *Root cause*: Rendered both `finding.ai_explanation` and `result.analysis.ai_explanations` as raw `<Json />` dumps.
   - *Fix*: Removed duplicate rendering; implemented 12 structured sections (Deterministic assessment, Expected vs observed, Assertion outcomes, Related findings, Plain-language AI explanation, Technical interpretation, Root-cause hypotheses, Recommended remediation, Manual review guidance, Limitations, Knowledge references, Provider/model/timestamp) with an optional `Show technical JSON` toggle.
3. **Cumulative AI triage budgets (`backend/app/ai/budget.py`, `orchestrator.py`, `explanations.py`)**:
   - *Root cause*: `explain_findings()` reset `used_tokens = 0` and sliced batches per invocation rather than enforcing cumulative session limits across retries and fallbacks.
   - *Fix*: Moved `AI_MAX_TRIAGE_CALLS_PER_SESSION` and `TRIAGE_MAX_TOKENS_PER_SESSION` enforcement into `SessionAIBudget.start_attempt()` using the durable `ai_calls` ledger (`stage="analysis"`) as the single source of truth, protected by per-session `asyncio.Lock` and idempotent `finish_attempt()` reconciliation. Unresolved `started` reservations are preserved conservatively across restarts; overruns are recorded and block further inadmissible requests.
4. **Analysis retry synchronization (`backend/app/api/routes/runs.py`, `job_recovery.py`, `frontend/src/hooks/useRuns.ts`, `RunDetail.tsx`)**:
   - *Root cause*: `POST /runs/{run_id}/analyze` jumped directly to `running` without a revision token; `useAnalyzeRun()` only invalidated `['run-results', runId]`; `RunDetail.tsx` only cleared `analysisRequested` on 3 terminal statuses.
   - *Fix*: `POST /runs/{run_id}/analyze` atomically claims `analysis_status="pending"` and `analysis_revision` before returning HTTP 202; `manual_review` fences updates on `analysis_job_id`; `useAnalyzeRun()` invalidates `['run', runId]`, `['run-results', runId]`, `['run-result', runId]`, `['report-by-run', runId]`, and `['reports']`; polling continues across `pending` and `running` and clears cleanly on all terminal states.
5. **KB configuration identity & safe staged vector replacement (`backend/app/rag/`)**:
   - *Root cause*: `corpus_version()` omitted chunk size/overlap, embedding dimensions, normalization, and distance metric; `ingest_kb._ingest()` called `reset_collection()` before embedding.
   - *Fix*: Added explicit `corpus_content_version`, `chunking_configuration_version`, `embedding_configuration_version`, and `vector_index_version`; implemented versioned collection staging (`owasp_kb_r<rev>`, `http_kb_r<rev>`) with pre-activation validation, atomic `os.replace()` manifest pointer activation, active-reader tracking, incremental reuse of compatible embeddings, and non-blocking `fcntl` lock acquisition.
6. **Private KB isolation & multi-dimensional readiness (`backend/app/rag/service.py`, `store.py`, `api/routes/kb.py`)**:
   - *Root cause*: `VectorStore.count()` lacked `filters`, exposing global `spec_chunks` totals; `status()` collapsed readiness into 4 values.
   - *Fix*: Added `filters` to `VectorStore.count()`, scoped `spec_chunks_count` strictly to `user_id` active revisions, isolated private spec revisions by `(user_id, spec_id, spec_hash, revision_id)` with normalized contract fallback, and exposed 10 readiness dimensions + 11 `overall_retrieval_readiness` states without auto-loading the model on page open.
7. **Privacy-safe candidate diagnostics (`backend/app/generators/diagnostics.py`, `orchestrator.py`, `CandidateDiagnostics.tsx`)**:
   - *Fix*: Added bounded (`HISTORY_LIMIT = 50`) diagnostic history sanitized via `redact_fixtures` and `redact`, distinguishing total rejections from retained history.
8. **Format-specific report availability (`backend/app/api/schemas/reports.py`, `routes/reports.py`, `ReportsList.tsx`, `ReportView.tsx`)**:
   - *Fix*: Exposed `fixture_privacy_version`, `privacy_compatible`, `regeneration_eligible`, `regeneration_reason`, and per-format `format_availability` (`html`, `pdf`, `json`) without weakening `fixture_privacy_version == 2` enforcement.

## 3. Database & Schema Changes

- **MongoDB Index (`backend/app/db/mongo.py`)**: Added `db.ai_calls.create_index([("session_id", 1), ("stage", 1), ("status", 1)])` for cumulative triage ledger queries.
- **Run Model (`backend/app/db/models.py`, `schemas/runs.py`)**: Added `analysis_revision`, `deterministic_assessment_status`, `result_ai_analysis_status`, `related_finding_analysis_status`, `run_analysis_status`, and per-finding `ai_explanation_status` / `ai_explanation_error`.
- **Report Schema (`backend/app/api/schemas/reports.py`)**: Added `fixture_privacy_version`, `privacy_compatible`, `regeneration_eligible`, `regeneration_reason`, and `format_availability`.

## 4. Verification Results

### 4.1 Automated Backend Regression Suite (Offline)
Command (from `backend/`):
```bash
.venv312/bin/pytest -rs -q --tb=short
```
- **Collected**: `411` (`395` baseline + `9` new V2.3.2 tests in `tests/test_v232_stabilization.py` + `7` opt-in skipped)
- **Passed**: `404` (`395` existing + `9` new V2.3.2 stabilization tests)
- **Failed**: `0`
- **Skipped**: `7` (opt-in integration tests: `test_real_chroma_store.py`, `test_real_local_lifecycle.py`, `test_real_mongo_legacy_migration.py`, `test_real_sentence_transformer.py`, `test_remote_controlled_assessment.py`, `test_remote_generation_acceptance.py`, `test_remote_mongo_migration.py`)

### 4.2 Real Vector Integration Tests (ChromaDB & Sentence Transformers)
Commands (from `backend/`):
```bash
COE_RUN_CHROMA=1 .venv312/bin/pytest tests/test_real_chroma_store.py -v
COE_RUN_SENTENCE_MODEL=1 .venv312/bin/pytest tests/test_real_sentence_transformer.py -v
```
- `test_real_chroma_store.py`: **1 passed** (1.94s)
- `test_real_sentence_transformer.py`: **1 passed** (29.22s, `all-MiniLM-L6-v2`, 384-dim embeddings)

### 4.3 Frontend Build & Playwright Behavioral Tests
Commands (from `frontend/`):
```bash
npm run build
node --test tests/v232-stabilization.mjs
```
- `npm run build` (`tsc && vite build`): **Passed** (0 TypeScript errors, bundle built in 1.82s).
- `tests/v232-stabilization.mjs` (headless Chrome against `dist/`): **1 passed, 0 failed** — verified single-render structured 12-section analysis, hidden-by-default technical JSON toggle, reload persistence, multi-dimensional KB readiness display, and format-specific + legacy report availability UI.

### 4.4 Controlled Assessments (A & B)
- **Assessment A (`python -m eval.response_lab_eval`)**: **Passed** — `precision: 1.0`, `recall: 1.0`, `f1: 1.0`, `6` true positives, `0` false positives, `0` false negatives, `14/14` correctly classified cases.
- **Assessment B (Bounded Live Cloud AI + Hybrid RAG + WeasyPrint PDF/HTML/JSON)**:
  - **RAG Indexing & Hybrid Retrieval**: `SentenceTransformerEmbedder:all-MiniLM-L6-v2:dim=384` + `ChromaStore` indexed `13` docs (`39` chunks, `active_revision=1`, `vidx-532d60f7305405ab`); `retrieve()` returned `status="retrieved"`, `method="hybrid"`, `4` chunks.
  - **Generation**: Deterministic baseline produced `1` case covering the single `GET /orders/{order_id}` endpoint (no unnecessary AI generation call forced).
  - **Live Cloud AI Triage (`openrouter` / `nvidia/nemotron-3-ultra-550b-a55b:free`, fallback disabled)**: Contacted OpenRouter (`2` attempts recorded in `ai_calls`), which returned `error_code=truncated` within the bounded output limit (`350` tokens). Result 1 (passed) cleanly reported `deterministic_assessment_status="completed"`, `result_ai_analysis_status="not_required"`; Result 2 (failed with finding) reported `deterministic_assessment_status="completed"`, `result_ai_analysis_status="provider_unavailable"`.
  - **Reports**: Generated HTML (`22,735` bytes), PDF via WeasyPrint (`88,460` bytes), and JSON (`40,270` bytes).

## 5. Remaining Limitations & Honest Blockers

- **Live reasoning-model truncation**: Free-tier reasoning models (such as `nvidia/nemotron-3-ultra-550b-a55b:free`) may exhaust bounded `max_tokens` during reasoning before emitting complete JSON, resulting in `truncated` provider errors; this is handled gracefully without failing deterministic assessment or overwriting completed explanations.
- **Single-process architecture**: Per-session admission locks and active-reader tracking are process-local (`asyncio.Lock` + in-memory counters), matching the documented single-worker modular monolith constraint.
- **Conservative token ceiling**: Pre-dispatch token reservations are conservative estimates; if a provider reports higher actual usage post-dispatch, the overrun is recorded in `ai_calls` and `sessions.ai_usage.reservation_overruns` and subsequent inadmissible calls are blocked.

## 6. Portable Local Execution Commands

```bash
# Backend offline regression suite
cd backend && .venv312/bin/pytest -rs -q

# Real ChromaDB & Sentence Transformers checks
cd backend && COE_RUN_CHROMA=1 .venv312/bin/pytest tests/test_real_chroma_store.py -v
cd backend && COE_RUN_SENTENCE_MODEL=1 .venv312/bin/pytest tests/test_real_sentence_transformer.py -v

# Frontend build & behavioral Playwright check
cd frontend && npm run build && node --test tests/v232-stabilization.mjs
```
