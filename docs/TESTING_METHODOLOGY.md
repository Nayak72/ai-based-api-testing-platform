# Testing methodology (V2.2)

## What a test means

The normalized OpenAPI contract is the source of truth. A test case is a request template plus a scenario intent (`positive.documented_success`, `negative.missing_required`, `edge.boundary_valid`, `security.unauthenticated_access`, …), the documented statuses that intent allows, the checks it covers and the evidence it must produce. Response schemas are taken from the contract for the status actually received; a schema carried on a case never overrides the contract.

Retrieved knowledge and imported descriptions are untrusted reference data. They inform rationale, prompts and remediation text; they never change applicability, scope, expected statuses or classification.

## Lifecycle

1. **Preflight and normalization** – the specification is parsed once; its hash pins the session.
2. **Assessment context** – scope, identity availability (flags only), declared fixtures, OpenAPI link relationships, provider snapshot and knowledge version.
3. **Knowledge-grounded planning** – the check catalogue decides applicability deterministically; retrieval adds supporting passages per check. The plan lists blocked checks and their missing prerequisites. A human approves the plan.
4. **Generation** – deterministic baseline → validation → coverage gaps → optional bounded AI enhancement → final validation (see [generation strategy](GENERATION_STRATEGY.md)).
5. **Suite review** – every case is validated with the same `ValidationContext` used during generation (scope, identities, fixtures, intensity, documented statuses, schema subset, credential and host rules, workflow graph). Cases show intent, checks, contract reference, source and model, fixtures, knowledge references and warnings (model-suggested assertions, unverified citations). A human approves a selection; the snapshot, its hash and its execution requirements are frozen.
6. **Execution** – deterministic request preparation; budget reserved and the attempt journaled before dispatch; stateless cookies; per-request identity; authoritative contract schema; no retrieval or model calls during dispatch.
7. **Interpretation** – deterministic classification with preconditions, correlation, knowledge-grounded guidance and optional grouped explanations ([finding methodology](FINDING_METHODOLOGY.md)).
8. **Reporting** – one data snapshot drives HTML, PDF and JSON.

AI and RAG are independent switches. All four combinations run the complete lifecycle in `tests/test_v22_lifecycle.py`.

## Assertions

| Outcome | Meaning |
| --- | --- |
| `passed` / `failed` | evaluated against complete evidence |
| `not_evaluable` | the definition is valid but the evidence is incomplete (truncated or undecodable body, missing timing) or the comparison cannot apply |
| `invalid_definition` | unsupported type or operator, malformed JSONPath or schema — a test defect, never a target defect |

Regex-based schema constraints and `matches` operators are not executed (unbounded runtime), and response schemas never fetch external references.

## Accuracy evaluation

`backend/eval/accuracy_eval.py` runs the deterministic pipeline (catalogue, baseline generation, shared validation, execution with contract resolution, interpretation and correlation) against controlled in-process targets. Ground truth is read only by the scorer.

**ContractShop** (`eval/fixtures/contractshop*.{json,py}`) — 8 operations, 5 seeded defects reviewed against the handler code. 42 cases were approved and executed (38 passed, 4 failed).

| Level | Counted interpretations | TP | FP | FN | Precision | Recall | F1 |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| confirmed | `confirmed_contract_violation` (3 defects) | 3 | 0 | 0 | 1.00 | 1.00 | 1.00 |
| flagged | confirmed + suspected + drift (5 defects) | 5 | 0 | 0 | 1.00 | 1.00 | 1.00 |

Detected: price returned as a string, missing required `X-Request-Id` header, order state outside its enum (confirmed); out-of-range `limit` accepted and a wrong-type `quantity` causing an undocumented 500 (suspected). No inconclusive or review-only observations were produced.

These scores establish that the supported checks work end to end on a fixture **designed alongside them**; they are not an estimate of accuracy on arbitrary APIs. The fixture's correct paths (validation errors, 401s, boundaries, enums) were all exercised and none produced a false positive.

**VulnShop** (the bundled deliberately vulnerable app, run in-process through `httpx.ASGITransport`) — 11 cases executed, 2 observations, both specification drift (an undocumented 401 from `/login` and 400 from `/fetch`). Flagged-for-review recall against its 7 security ground-truth items is **0.0**: its generated specification documents only 200/422 responses and untyped bodies, so the contract-driven catalogue has no documented denial status or property constraint to test the authorization, mass-assignment and resource flaws against, and security observations are never auto-confirmed. Precision is not reported because unmatched observations have no reviewed mapping. AI-generated security scenarios were not scored because no live model was used.

**V2.3 read-only security comparison:** `python -m eval.vulnshop_security_eval --output eval/results/vulnshop_security_v23.json` uses the original contract and a separate proposed intended policy, the same two demo identities, Alice's object fixture, and deterministic security cases on GET endpoints only. Flaw descriptions are removed from the historical specification before planning. The original contract yielded 0 applicable checks, 0 dispatched checks and 0/7 review-candidate recall in this narrower scope, preserving the prior 0/7 result above. The proposed policy yielded 8 applicable catalogue checks; 2 were executed, 6 excluded by the read-only scope, and 2 of the 8 require manual assessment (these categories overlap). No checks were blocked by missing prerequisites. One candidate was generated for a secondary identity accessing Alice's object; the narrow scenario-aware mapping matches 1 of 7 ground-truth items, giving **1/7 review-candidate recall**. Zero findings have undergone independent human review, and none are represented as confirmed. There were 0 inconclusive observations. The ground truth is loaded only after both executions and classifications. The proposed policy has not been independently approved by an API owner, and precision is not reported. The other six ground-truth items, write operations, rate limiting and real SSRF are outside this assessment; this is not a complete security audit.

Reproduce from `backend/`: `python -m eval.accuracy_eval` (writes `eval/results/accuracy_eval.json`).

## Regression suites

| Suite | Scope |
| --- | --- |
| `tests/test_v22_retrieval.py` | chunking, incremental indexing, rebuilds, locking, cache, diagnostics, lexical fallback, private scoping, KB routes |
| `tests/test_v22_generation.py` | value synthesis, boundaries, fixtures, deterministic scenarios, shared validation, gap suppression, call limits, provenance, citations, generation cache, multi-status and contract schemas |
| `tests/test_v22_execution_findings.py` | journaling, interrupted attempts, budget, confirmed violations, correlation, incomplete evidence, security review, reviewer decisions, central triage retrieval, grouped explanations |
| `tests/test_v22_lifecycle.py` | full API lifecycle in four AI × RAG configurations with link-based setup, dependent and cleanup steps |
| `tests/test_v22_limitations.py` | snapshot upgrade, cleanup ordering, comprehensive gap priority, composition and extended schema keywords |
| existing suites | HTTP evidence, identity isolation, redaction, versioned reports, session safety, cancellation, recovery, budgets |
