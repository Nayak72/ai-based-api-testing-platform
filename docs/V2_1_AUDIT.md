# Evidence redesign audit

The comparison revision is `b84c5dbc1de4d14087ce2c9c965c706afa4dc876`. This review traced the result lifecycle through generation, suite approval, workflow resolution, HTTPX, MongoDB, classification, the React workspace and report downloads. The implementation covers the evidence and post-run review changes below. The complete acceptance list in sections 21–43 remains open.

## Findings and corrections

| Area | Earlier behavior | Implemented correction and evidence |
| --- | --- | --- |
| Request capture | Result construction copied the template body and pre-serialization headers. | The executor records the HTTPX request after serialization. Tests compare prepared content lengths and JSON values against the mock transport. |
| Blocked, skipped and errored requests | Several paths synthesized status zero and zero elapsed time. | New attempts retain the approved plan, reason and dispatch state, with a nullable response and monotonic duration. A read error after headers preserves the status. |
| Workflow evidence | Resolved values could obscure the original approval. | The scheduler attaches the original template to the final result. Tests cover prerequisite failure and cancellation. |
| Identities | One client accepted response cookies for subsequent cases. | A stateless cookie policy, explicit credential headers and per-request auth selection prevent session bleed. Encrypted credentials are resolved on demand. |
| History and replay | A legacy retry worker could replace prior evidence. The UI offered an unavailable retry action. | Execution rows use stable attempt IDs and inserts. Removed the overwrite/replay path. A new assessment enters suite review. Prior attempts are linked in result detail. |
| Redaction | The legacy analyzer included full request and response values in its prompt. Evidence redaction varied by surface. | Removed the per-result external analyzer. Central redaction covers stored HTTP evidence, read paths, SSE frames and suite displays. Binary and oversized body contents are omitted. |
| Generation failure | Deterministic cases were normally written after provider completion. A deadline could erase the baseline. | Baselines are upserted before optional work in the unit. Tests interrupt a provider after verifying the baseline write. Validated fingerprints drive unit coverage after retries. |
| Session integrity | Terminal runs could be overwritten. Interrupted suite reservations could block indefinitely after a successful write. | Run start and terminal transitions use conditional writes. Review reconciles a stale reservation only after verifying the committed edit token or deletion. Ambiguous writes remain blocked. |
| Finding interpretation | Manual analysis and session triage followed different paths. All automated findings remained inconclusive. | Both use stored evidence and a deterministic classifier. Confirmation is limited to the verified required-property mismatch described in the methodology. Security observations remain reviewable. |
| Retrieval | A generation failure and a search without relevant passages could both produce an empty list. | The generation-unit record distinguishes failures, disabled retrieval, missing context and supplied context. Post-run guidance stores exact source IDs and passages. Local embedding initialization runs off the event loop. |
| Metrics | Result duplicates could inflate outcome totals. Restarted generation could count skipped units as successful. | Execution outcome metrics use the latest record per case and distinct cases with dispatch or response evidence. Generation records distinguish validated baseline and enhanced cases. Unknown denominators return null. |
| Reports | False-like bodies disappeared, the run filename was overwritten and a PDF error could fail the session. | The same collected snapshot drives HTML, PDF and JSON. Report metadata records the version, hash and per-format status. Owner and path checks guard downloads. |
| Frontend | Results described a template as sent and assumed an HTTP response. | The two-panel viewer exposes the plan, prepared request, body, dispatch information, response, assertions and attempt history. Completed session and report views include finding filters, execution links and retrieval activity. |

## Verification

| Check | Observed result |
| --- | --- |
| Backend regression suite | 223 passed, 1 opt-in live test skipped. The command excluded the deliberately vulnerable demo reproduction test. One existing FastAPI/Starlette deprecation warning was emitted. |
| Live integration | 1 passed on an isolated MongoDB 7 container and a loopback demo server. It retained an old report record during the unique-index migration, ran one approved health request, generated two versions, preserved the first snapshot and kept the result count at one. |
| Browser workflow | Passed in headless Chrome against the production build and a controlled API fixture. Exercised navigation, meaningful body values, history, rejected-case review, download filename, SSE reconnection and deduplication. |
| TypeScript and production build | Passed. Vite reported its native config loader notice and a large main JavaScript chunk. |
| Export layout | A six-page A4 fixture contained a long URL, nested JSON and three observations. All pages were rendered with Poppler and visually inspected. The excerpts wrapped, table headings repeated and page numbers were visible. |
| Guidance lookup | Five recognized categories returned the matching versioned section. One unmatched category returned no reference. |
| Executor benchmark | 420 of 420 revised exchanges recorded serialized-body and effective-length evidence. The original recorded zero. Median batch times were 25.749 ms before and 37.079 ms after. |
| Provider and API verification | Existing mocked gateway and session-budget regressions ran. External provider credentials and live inference were not used. The installed Postman CLI lacks the status command. Cross-workspace dependency discovery was unverified. |

## Outstanding acceptance items

The requested expansion of autonomous vulnerability-test generation, security workflow execution and target vulnerability reproduction is outside this implementation. Generation remains category-based. The full applicable-check model, gap-driven AI enrichment, incremental general vector index, isolated private-spec index, versioned generation and retrieval caches, validated citations in model outputs, bounded grouped AI explanations and the five-configuration generation benchmark remain open. There is no measured precision, recall or F1 gain.

The report records available data, with some historical fields unknown. The dashboard does not expose every stage metric. A process crash between dispatch and result insertion can leave uncertain execution history. The supported deployment uses one backend worker. General redaction cannot identify every secret or personal datum. No new environment variables were added. The current behavior uses existing provider, RAG, timeout and body-size settings.

## Run locally

Follow the [native setup and service commands](../RUN_GUIDE.md), [database upgrade](REQUEST_EVIDENCE.md) and [read-only demo](DEMO_GUIDE.md). Use the existing environment configuration for provider selection. The repository's deterministic example uses `AI_ENABLED=false` and `RAG_ENABLED=false`. The provider selection and local embedding setup are documented separately in [provider configuration](AI_PROVIDER_CONFIGURATION.md) and the [retrieval workflow](RAG_PIPELINE.md).

From the repository root, with the backend development environment active and Chrome installed, the verification commands are:

```bash
python -m pytest -q backend/tests --ignore=backend/tests/test_vulnshop_demo.py
cd frontend
npm ci
npm run build
npm run test:evidence
```

The live health check uses its own temporary database. Its environment variables and command are in the [demo guide](DEMO_GUIDE.md). The [benchmark instructions and raw measurements](PERFORMANCE_BENCHMARK.md) reproduce the capture comparison.

## Changed files

- `README.md`
- `backend/app/agents/events.py`
- `backend/app/agents/graph.py`
- `backend/app/agents/reporter.py`
- `backend/app/agents/suite_review.py`
- `backend/app/agents/triage.py`
- `backend/app/analyzer/__init__.py`
- Removed `backend/app/analyzer/engine.py`
- `backend/app/analyzer/findings.py`
- `backend/app/analyzer/review.py`
- `backend/app/analyzer/review_guidance.md`
- `backend/app/api/routes/reports.py`
- `backend/app/api/routes/runs.py`
- `backend/app/api/routes/sessions.py`
- `backend/app/api/routes/test_cases.py`
- `backend/app/api/schemas/reports.py`
- `backend/app/api/schemas/runs.py`
- `backend/app/api/schemas/test_cases.py`
- `backend/app/db/models.py`
- `backend/app/db/mongo.py`
- `backend/app/db/repositories/reports.py`
- `backend/app/db/repositories/results.py`
- `backend/app/db/repositories/runs.py`
- `backend/app/executor/engine.py`
- `backend/app/executor/evidence.py`
- `backend/app/executor/metrics.py`
- `backend/app/executor/runner.py`
- `backend/app/executor/workflows.py`
- `backend/app/generators/base.py`
- `backend/app/generators/deterministic.py`
- `backend/app/generators/orchestrator.py`
- `backend/app/generators/policy.py`
- `backend/app/rag/embeddings.py`
- `backend/app/rag/retriever.py`
- `backend/app/reports/data.py`
- `backend/app/reports/generator.py`
- `backend/app/reports/styles/report.css`
- `backend/app/reports/templates/report.html`
- `backend/app/safety/redaction.py`
- `backend/eval/evidence_capture.py`
- `backend/eval/evidence_capture_results.json`
- `backend/tests/test_finding_reports.py`
- `backend/tests/test_http_evidence.py`
- `backend/tests/test_mocked_lifecycle.py`
- `backend/tests/test_optional_rag.py`
- `backend/tests/test_real_local_lifecycle.py`
- `backend/tests/test_result_api_redaction.py`
- `backend/tests/test_session_safety.py`
- `backend/tests/test_workflow_execution.py`
- `docs/ARCHITECTURE.md`
- `docs/DEMO_GUIDE.md`
- `docs/FINDING_METHODOLOGY.md`
- `docs/GENERATION_STRATEGY.md`
- `docs/KNOWN_LIMITATIONS.md`
- `docs/PERFORMANCE_BENCHMARK.md`
- `docs/PIPELINE.md`
- `docs/RAG_PIPELINE.md`
- `docs/REQUEST_EVIDENCE.md`
- `docs/V2_1_AUDIT.md`
- `frontend/package-lock.json`
- `frontend/package.json`
- `frontend/src/api/endpoints.ts`
- `frontend/src/components/AssessmentEvidence.tsx`
- `frontend/src/pages/KnowledgeBase.tsx`
- `frontend/src/pages/ReportView.tsx`
- `frontend/src/pages/RunDetail.tsx`
- `frontend/src/pages/RunHistory.tsx`
- `frontend/src/pages/RunResultDetail.tsx`
- `frontend/src/pages/SessionDetail.tsx`
- `frontend/tests/evidence-viewer.mjs`
