# V2.2 audit and verification

V2.1 delivered request/response evidence, report versioning, identity isolation and baseline persistence. This iteration audited the code (not the documentation) against the outstanding generation and retrieval requirements and implemented them without reverting V2.1 behaviour. The requirement-by-requirement record is in the [implementation matrix](IMPLEMENTATION_MATRIX.md).

## Audit: what V2.1 actually did

| Area | Observed in code |
| --- | --- |
| Knowledge ingestion | `ingest_kb.py` embedded `text[:4000]` per file, re-embedded everything on every run, never removed stale chunks and always reported `skipped=0`. |
| KB search | `/kb/search` built a new Sentence Transformer and Chroma client per request and queried `spec_chunks` with a caller-supplied `spec_id` without checking ownership. |
| Scoring | Implicit Chroma L2 distance, `score = 1 - distance`, fixed `score > 0.15` filter; collection failures returned 0 counts or empty lists. |
| Caching | `lru_cache(maxsize=1)` cached the retriever object only; generation cache reads/writes were disabled. |
| Planning | Category booleans per endpoint; `depends_on` always `[]`; no retrieval. |
| Deterministic generation | `"sample"`/`1` regardless of constraints; one success case, one missing query/header parameter, one numeric minimum. |
| AI generation | One request per endpoint × category × subcategory; prompts serialized the full parsed specification; every retrieved source attached to every case. |
| Validation | Generation-time validation received no identity availability, approval did — the same case could pass one and fail the other. Negative intent inferred from title text. |
| Expectations | One `status_code`; response schema carried on the case. |
| Execution | Result inserted only after the response; budget `max_total_requests - len(existing)` counted blocked and skipped rows and truncated up front. |
| Findings | Only a missing required property could be confirmed; the fingerprint included the test-case ID, so equal defects across cases were not correlated. |
| Triage knowledge | Static section lookup only. |

## Verified defects fixed

1. Unowned specification IDs could query private `spec_chunks` (`/kb/search`). Now 404 for foreign IDs and an explicit `user_id + spec_id + spec_hash` scope; legacy unscoped vectors are never returned.
2. Generation and approval validation disagreed on identities; both now use one `ValidationContext`.
3. Blocked and skipped cases consumed request budget; budget now counts dispatches and unresolved reservations.
4. A crash between dispatch and result insertion left no record; attempts are journaled before `send` and recovered as `interrupted/outcome_unknown`.
5. Every knowledge-base run re-embedded all documents and reported `skipped=0`; ingestion is incremental with accurate counters.
6. Collection failures were reported as zero counts; they are now typed failures with diagnostics.
7. Invalid assertion definitions were `not_evaluable`, indistinguishable from incomplete evidence; they are `invalid_definition` → `test_definition_error`.
8. Case-carried (possibly model-written) schemas decided schema assertions; the contract now decides.
9. All retrieved sources were attributed to every generated case; attribution is case-specific and validated.
10. The AI prompt listed declared fixture names without values, so a model could not build a valid object path (found by the benchmark); values of declared, non-secret fixtures are now included.
11. A failed AI enhancement marked the unit failed even when its validated baseline was usable; it is now `degraded` and counts as covered.
12. Private specification indexing existed but was never invoked; it now runs once per specification version when enabled and also works lexically.
13. Pre-V2.2 sessions were interrupted even when nothing they recorded had changed; compatible snapshots are now upgraded.
14. The `comprehensive` strategy could leave a gap uncovered by spending its budget on covered checks; uncovered checks now go first.

## Verification

| Check | Result |
| --- | --- |
| Backend regression suite (`pytest`, VulnShop reproduction test excluded as before) | **266 passed, 1 skipped, 0 failed.** The formerly `.env`-dependent provider test now supplies its own environment, and `tests/conftest.py` defaults `AI_ENABLED=false`. |
| New V2.2 suites | retrieval 11, generation 14, execution/findings 10, lifecycle 4 (all four AI × RAG configurations end to end, including link-based setup, dependent and cleanup steps), closed limitations 4 — all passing |
| Updated existing tests | 7 assertions changed to the new contract: `invalid_definition` for malformed/unsupported assertion definitions (3), `degraded` instead of `failed` for AI failures with a retained baseline (2), no generation call when the baseline closes every gap (1), a validation stub accepting keyword arguments (1) |
| Frontend | `npm run build` (TypeScript `tsc` + Vite): passed, with Vite's existing native-config notice and a 663 kB main-chunk warning. `npm run test:evidence` (Playwright, headless Chrome): passed after updating one expected label to include the recorded retrieval method. |
| Retrieval evaluation | see [RAG pipeline](RAG_PIPELINE.md#evaluation) |
| Generation benchmark | simulated provider, configurations A–F, 3 repeats: [performance benchmark](PERFORMANCE_BENCHMARK.md) |
| Accuracy evaluation | ContractShop precision/recall/F1 1.0 at both levels (controlled fixture); VulnShop security recall 0/7 deterministic: [testing methodology](TESTING_METHODOLOGY.md#accuracy-evaluation) |
| Not run (need your action, see [known limitations](KNOWN_LIMITATIONS.md#needs-an-action-on-your-side)) | live provider calls, the real-MongoDB lifecycle test, PDF rendering with WeasyPrint system libraries, vector retrieval evaluation (the embedding install was stopped) |

Environment used: Windows 11, Python 3.11.9 virtual environment, Node 26, `mongomock-motor` for MongoDB in tests.

## Migration

Back up MongoDB before upgrading (`mongodump --uri "$MONGODB_URI" --out backup-before-v2.2`). Nothing is deleted at startup.

| Data | Action |
| --- | --- |
| Users, specifications, sessions, test cases, runs, results, findings, reports, credentials | Preserved and readable. Historical cases default `allowed_status_codes` to `[status_code]`; historical results keep their dispatch states; historical findings (triage version 2) are still shown and their review decisions are respected. Missing V2.2 fields are reported as unavailable, never inferred. |
| Sessions in progress or awaiting approval | Their AI configuration snapshot lacks the V2.2 generation fields. On resume it is upgraded automatically if every value it recorded still matches `backend/.env` (`snapshot_upgraded_from` lists the old keys); if any recorded value changed, the session is interrupted and must be recreated. |
| Indexes | Created automatically at startup: `generation_cache_v2` (unique `key+owner`, TTL on `expires_at`) and two `assessment_findings` lookup indexes. |
| Old `generation_cache` collection | No longer read or written; may be dropped manually. |
| Chroma collections | Derived data. Run `python -m app.rag.ingest_kb` (or **Re-index KB**); legacy L2 collections and changed embedding settings are rebuilt automatically. `--rebuild` forces a full rebuild. Old `spec_chunks` vectors lack owner metadata and are never returned; delete `VECTOR_DIR` to remove them. |
| Configuration | New optional settings with defaults (see `backend/.env.example`): `AI_GENERATION_STRATEGY`, `AI_MAX_CALLS_PER_ENDPOINT`, `AI_MAX_ADDITIONAL_CASES_PER_ENDPOINT`, `GENERATION_CACHE_ENABLED`, `GENERATION_CACHE_TTL_SECONDS`, `RAG_CHUNK_SIZE`, `RAG_CHUNK_OVERLAP`, `RAG_SPEC_CONTEXT_ENABLED`, `RAG_LEXICAL_FALLBACK_ENABLED`, `RAG_CACHE_ENABLED`, `RAG_CACHE_MAX_ENTRIES`, `RAG_CACHE_TTL_SECONDS`, `AI_TRIAGE_ENABLED`, `AI_MAX_TRIAGE_CALLS_PER_SESSION`, `AI_TRIAGE_BATCH_SIZE`, `PIPELINE_TIMING_ENABLED`. `EMBEDDING_PROVIDER` now accepts only `sentence_transformers` or `none`. |
| Reports | Existing files stay downloadable. Regenerate to include V2.2 sections. |

## Changed files

Backend (new): `tests/conftest.py`, `tests/test_v22_limitations.py`, `app/assessment/{__init__,context}.py`, `app/rag/{schemas,lexical,cache,manifest,service}.py`, `app/generators/{values,catalogue,coverage,enhancer,cache,workflows}.py`, `app/generators/prompts/endpoint_gap.j2`, `app/executor/contract.py`, `app/analyzer/explanations.py`, `eval/{retrieval_eval,generation_benchmark,accuracy_eval}.py`, `eval/retrieval_dataset.json`, `eval/fixtures/*`, `eval/results/*`, `tests/test_v22_{retrieval,generation,execution_findings,lifecycle}.py`.

Backend (modified): `app/config.py`, `app/rag/{chunker,store,embeddings,ingest_kb}.py`, `app/api/routes/{kb,sessions,test_cases,runs,providers}.py`, `app/db/{models,mongo}.py`, `app/db/repositories/results.py`, `app/agents/{planner,graph,pipeline,suite_review}.py`, `app/generators/{deterministic,orchestrator}.py`, `app/executor/{assertions,engine,runner}.py`, `app/analyzer/{findings,review}.py`, `app/analyzer/review_guidance.md`, `app/reports/{data,generator}.py`, `app/reports/templates/report.html`, `.env.example`, `tests/test_{assertion_safety,backend,http_evidence,mocked_lifecycle,session_safety,suite_coordination}.py`.

Frontend (modified): `src/api/endpoints.ts`, `src/components/AssessmentEvidence.tsx`, `src/pages/{KnowledgeBase,NewSession,RunResultDetail,SessionDetail,Settings}.tsx`, `tests/evidence-viewer.mjs`.

Documentation: `README.md`, `RUN_GUIDE.md`, `docs/{V2_2_AUDIT,IMPLEMENTATION_MATRIX,ARCHITECTURE,RAG_PIPELINE,GENERATION_STRATEGY,TESTING_METHODOLOGY,PERFORMANCE_BENCHMARK,FINDING_METHODOLOGY,KNOWN_LIMITATIONS}.md`.
