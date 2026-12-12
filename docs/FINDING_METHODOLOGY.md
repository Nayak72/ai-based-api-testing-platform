# Finding methodology (V2.3.2)

Session triage and the manual "analyze" action call the same service (`analyzer/review.py`). It reads persisted attempts only; it never sends target requests. Classification is deterministic. Retrieved knowledge and optional AI explanations are attached afterwards (with fixture-value redaction and cumulative AI triage budget enforcement) and cannot change a classification. Individual result analysis (`analyzer/result_analysis.py`) reports `deterministic_assessment_status`, `result_ai_analysis_status`, `related_finding_analysis_status`, and `run_analysis_status` independently.

## Preconditions

Each observation records whether the test definition was valid, prerequisites were satisfied, the request was dispatched, the received status is documented, the response evidence is complete and the relevant assertion was evaluable. Confirmation requires all of them.

## Interpretations

| Interpretation | Evidence | Confirmation status |
| --- | --- | --- |
| `confirmed_contract_violation` | Received status documented with a JSON schema from the normalized contract; complete JSON body and JSON media type; schema assertion evaluated and failed; and a specific mismatch is located: missing required property, wrong documented type, enum/minimum/maximum/length/item-count violation or undocumented property (with `additionalProperties: false`) at any depth, or a missing required response header | confirmed (until a reviewer decides otherwise) |
| `suspected_defect` | A negative scenario's invalid input was accepted with 2xx; an undocumented 5xx; or a schema failure without a locatable mismatch (for example inside a composed subschema) | suspected |
| `specification_drift` | A status the contract does not document for the operation (non-5xx) | suspected |
| `test_definition_error` | An assertion definition is invalid or unsupported (`invalid_definition`) | inconclusive |
| `environment_error` | No response (transport error) or a journaled dispatch whose outcome is unknown | inconclusive |
| `review_required` | Security scenarios that received a success status; failed model-suggested assertions | inconclusive, `requires_review` |
| `inconclusive_observation` | Anything else, including truncated or undecodable bodies | inconclusive |

Security observations are never confirmed automatically. A failed assertion alone is never treated as an API defect.

Located mismatches are computed at execution time by walking the body against the contract schema for the received status. Only paths and keywords are stored (`type:items.*.price:number`), never values; array indices become `*`, so the same defect in many elements is one finding. Composition and unsupported keywords are skipped rather than guessed.

## Correlation

The finding ID is a hash of the endpoint, the contract-constraint reference (for example `get_products_{productId}#/responses/200/content/application~1json/schema/properties/price/type`), the finding type, the observed mismatch and — only for security observations — the identity and scenario intent. Different test cases that demonstrate the same mismatch therefore form one finding listing all supporting result and case IDs with an occurrence count, while unrelated mismatches stay separate.

Findings are upserted by `(run_id, user_id, finding_id)`. Automatic records carry `review_state: "unreviewed"` and are refreshed on re-analysis. Once a reviewer confirms or dismisses a finding (`POST /api/v1/runs/{run_id}/findings/{finding_id}/review`), re-analysis only appends new supporting evidence. Historical confirmed or dismissed records without `review_state` are treated as reviewed.

## Knowledge-grounded guidance

| Method | Source | When |
| --- | --- | --- |
| `contract_lookup` | the normalized specification constraint | every confirmed contract violation |
| `vector_retrieval` / `lexical_retrieval` | the central RAG service, `purpose=remediation` | RAG enabled; query built from interpretation, finding type, mismatch kind, status and intent (no request values, bodies, identities or URLs) |
| `section_lookup` | `analyzer/review_guidance.md` | RAG enabled but semantic retrieval unavailable or without relevant context (recorded with `fallback_from`) |

Each activity is stored with its method, status, references, cache/reuse flag and duration, and the report and UI label methods exactly as recorded. Retrieved passages support remediation text; they are not evidence that a defect exists.

## Grouped AI explanations

With `AI_ENABLED=true` and `AI_TRIAGE_ENABLED=true`, unexplained findings (except environment errors) are sorted by interpretation, type and endpoint and batched (`AI_TRIAGE_BATCH_SIZE`). At most `AI_MAX_TRIAGE_CALLS_PER_SESSION` calls are made through the gateway, within the session AI budget and `TRIAGE_MAX_TOKENS_PER_SESSION`. The prompt carries sanitized summaries and the passages already attached to each finding. Output is validated (finding IDs must be in the batch; cited IDs must have been supplied) and stored only under `ai_explanation` with provider, model and prompt version. A failure leaves findings and reports unchanged.
