# Known limitations (V2.3.2)

For the authoritative V2.3.2 verification record, see [V2_3_2_FINAL_VERIFICATION.md](V2_3_2_FINAL_VERIFICATION.md). Limitations that could be closed in code have been closed. What remains either needs an action on your side or is an inherent design boundary.

## Needs an action on your side

| Limitation | What to do |
| --- | --- |
| Live AI providers were bounded-verified with OpenRouter in V2.3 / V2.3.2, but free-tier reasoning models (e.g. `nvidia/nemotron-3-ultra-550b-a55b:free`) can truncate before emitting JSON under tight token caps (`error_code=truncated`). Broad multi-provider latency, cost, and quality benchmarks remain environment-dependent. | Ensure valid credentials in `backend/.env` and use a non-truncating model or higher output token cap when running live assessments. |
| Real ChromaDB + Sentence Transformers (`all-MiniLM-L6-v2`, 384-dim) indexing and hybrid retrieval are verified in V2.3.2 on the 27+6 retrieval set (`eval/retrieval_eval_real_20261210.json` and `tests/test_real_*`), but broad semantic quality beyond this curated set is unverified. | Run `COE_RUN_CHROMA=1 COE_RUN_SENTENCE_MODEL=1 .venv312/bin/pytest tests/test_real_chroma_store.py tests/test_real_sentence_transformer.py` after installing `.[rag]`. |
| Automated offline regression tests use `mongomock-motor`; opt-in real MongoDB migration and acceptance checks require a running MongoDB instance. | Configure `MONGODB_URI` / `COE_LOCAL_MONGO_URI` and run the opt-in `test_remote_mongo_migration.py` or `test_real_local_lifecycle.py` tests in [RUN_GUIDE.md](../RUN_GUIDE.md). |
| PDF export is verified via WeasyPrint (`88,460` bytes in V2.3.2), but requires native GTK/Pango/WeasyPrint libraries on the host; when unavailable, HTML and JSON remain available independently. | Install WeasyPrint system libraries if PDF export is needed on a fresh host. |
| The retrieval set (24 positive, 4 negative queries) and the ContractShop fixture were authored during this implementation. Thresholds are now chosen on a tuning split and reported on a held-out split, but both splits come from the same author and corpus. | For an independent estimate, have someone else label queries or point the accuracy harness at an API with independently reviewed defects. |
| VulnShop's generated specification omits security denial responses and typed bodies, yielding 0/7 security review-candidate recall in the original evaluation. A separate proposed assessment policy now yields 1/7 in a narrower read-only comparison; it has not been independently approved and the candidate has not been independently reviewed. | Review intended policies with the fixture owner and assess the untested checks separately; do not treat candidate recall as confirmed security coverage. |

## Design boundaries (not bugs)

- `pattern` constraints are never evaluated or generated without an example (unbounded regular-expression runtime); `uri` values are never generated (a generated URL can make the target call an arbitrary host); credentials always come from identities or fixtures. `not` and `if/then/else` are not supported by the validator.
- Deterministic scenarios use at most two targets per check, twelve cases per endpoint and one level of nested body properties.
- Workflows come only from explicit OpenAPI links; endpoint-name similarity is never used. A cleanup step exists only when a link documents the DELETE operation, and it is skipped if the setup step failed.
- A *validated* model citation shares distinctive terms with the supplied passage; that does not prove the passage supports the scenario.
- Security observations always require human review; AI never confirms a finding.
- The journal records a reservation before dispatch; no client can guarantee exactly-once delivery. A crash between send and finalization leaves an `interrupted / outcome_unknown` attempt that is never replayed and conservatively consumes budget.
- The deployment is single-process: the retrieval cache, knowledge-version detection, private-specification lexical index, request budget and startup recovery are per process. Multi-worker coordination would need shared infrastructure the project intentionally avoids.
- AI budgets reserve tokens before a call; a provider can report more than reserved.
- Redaction covers common secret fields and known tokens but is not comprehensive. DNS validation is not bound to the HTTP transport's resolved address.
- Do not use this platform against targets without explicit authorization, or in production.

## Closed in V2.2

| Former limitation | Change |
| --- | --- |
| `allOf`/`anyOf`/`oneOf`, `multipleOf`, exclusive bounds (3.0 and 3.1 forms), `const`, `uniqueItems`, `min/maxProperties` were rejected | Supported by the shared validator, the value synthesizer and boundary generation |
| Nested body properties were never targeted | One level of nested properties (`parent.child`) for missing-required, type, enum and boundary scenarios |
| Workflows had no cleanup | A documented DELETE link becomes a cleanup step with `depends_on` the setup and ordering-only `run_after` the dependent step, so it still runs when the dependent step fails |
| `comprehensive` could spend its budget on covered checks | Uncovered checks are always requested first (benchmark: 100% executable coverage, was 95%) |
| Nested response mismatches were only `suspected_defect` | Located mismatches (`items.*.price`) are computed at execution against the contract schema (paths and keywords only, no values) and confirmed with JSON-pointer constraint references |
| Private specification retrieval was vector-only and never indexed | Indexed once per specification version when `RAG_SPEC_CONTEXT_ENABLED=true` (session pipeline and KB search), with a lexical index so it works without embeddings; generation retrieval uses the owner scope |
| Provider retries/fallbacks were not in `generation_metrics` | `provider_attempts`, `provider_retries`, `provider_fallbacks`, `provider_failed_attempts`, `actual_models` aggregated from the call ledger |
| Pre-V2.2 sessions were always interrupted on resume | Their snapshot is upgraded when it only lacks newer keys and every recorded value is unchanged; any changed value still interrupts |
| Thresholds were tuned and reported on the same queries | Tuning and held-out splits |
| The provider-settings test needed a configured `backend/.env` | It sets its own environment; `tests/conftest.py` defaults `AI_ENABLED=false` so the suite never uses keys from `.env` |
