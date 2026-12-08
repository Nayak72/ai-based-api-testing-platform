# Generation strategy (V2.2)

Generation is endpoint-centric and coverage-gap driven. Correctness comes from the normalized contract; the model is asked only for what the contract-derived baseline cannot cover.

```mermaid
flowchart TD
    Pre[Preflight] --> Norm[Specification normalization]
    Norm --> Ctx[AssessmentContext: scope, identities, fixtures, links, provider snapshot, knowledge version]
    Ctx --> Plan[Check catalogue + retrieved rationale]
    Plan -->|human approves plan| Base[Deterministic baseline per endpoint]
    Base --> Val1[Shared validation]
    Val1 -->|persisted before any AI work| Gap[Coverage matrix and open gaps]
    Gap -->|no executable gap or AI disabled| Final
    Gap -->|gaps| Cache{Validated template cache}
    Cache -->|hit: re-validate| Final
    Cache -->|miss| Ret[One endpoint retrieval]
    Ret --> AI[≤ AI_MAX_CALLS_PER_ENDPOINT bounded structured calls]
    AI --> Val2[Validate, de-duplicate, attribute sources]
    Val2 --> Final[Final suite + workflows from OpenAPI links]
    Final -->|human approves suite| Exec[Execution preparation]
```

## Check catalogue

`backend/app/generators/catalogue.py` defines twelve checks. Each has applicability conditions, the contract constraints it relies on, the identity it needs, its evidence requirements and the reference topics used for retrieval.

| Check | Applies when | Deterministic | AI |
| --- | --- | --- | --- |
| `functional.documented_success` | a 2xx response is documented | yes | no |
| `functional.response_contract` | a 2xx JSON schema is documented | yes (same case) | no |
| `functional.enum_values` | an input has ≥2 enum values | yes | yes |
| `malformed.missing_required` | a required input and 400/422 are documented | yes | yes |
| `malformed.type_validation` | a typed input and 400/422 are documented | yes | yes |
| `malformed.invalid_enum` | an enum input and 400/422 are documented | yes | yes |
| `edge.numeric_boundary` / `edge.string_boundary` / `edge.array_boundary` | min/max, length or item limits are documented | yes | yes |
| `security.authentication_required` | the operation is secured and 401/403 is documented | yes (anonymous identity) | yes |
| `security.object_level_authorization` | secured object path and 403/404 documented | yes (secondary identity + declared fixture) | yes |
| `security.mass_assignment` | secured state-changing JSON object body | no | yes |

A check is `applicable`, `not_applicable`, `requires_fixture`, `requires_identity`, `blocked_by_policy` (for example, safe intensity) or `unsupported`. The planner records the reason for every decision and never generates cases for a check merely to raise coverage.

## Deterministic baseline

Values come from `generators/values.py`, which honours examples, valid defaults, `const`, enumerations, inclusive and exclusive numeric limits (OpenAPI 3.0 and 3.1 forms), `multipleOf`, string lengths, `uuid`/`date`/`date-time`/`email` formats, required properties and `minProperties`, array sizes and `uniqueItems`, nesting, nullability and `allOf`/`anyOf`/`oneOf` composition. Every synthesized value is checked by the same schema subset the suite validator enforces. When a value cannot be produced reliably (a `pattern` without an example, a `uri` target, a credential field), the check is reported as requiring a fixture; credentials are never generated and regular expressions are never evaluated.

Scenarios use equivalence classes and one valid plus one invalid representative per boundary, with at most two targets per check and twelve cases per endpoint. Targets are query and header parameters, top-level body properties, then one level of nested properties of required objects (`owner.email`). Each case carries a structured `scenario_intent`, `negative_target`, `coverage_check_ids`, allowed documented statuses and evidence requirements.

## Gap analysis and AI enhancement

`coverage_gaps` returns executable, AI-capable checks without a validated case. Checks blocked by a missing fixture, identity or policy are excluded because no generated request can make them executable.

| `AI_GENERATION_STRATEGY` | Behaviour |
| --- | --- |
| `deterministic_only` | No model calls. |
| `gap_based` (default) | AI only for open gaps; no call when the baseline already covers every selected check. |
| `comprehensive` | Also offers covered AI-capable checks for extra representative scenarios, within the same per-endpoint call and case limits and the same validation and approval. Uncovered checks are always requested first. |
| `legacy_category` | The pre-V2.2 one-call-per-category behaviour, kept only as benchmark configuration A. |

The prompt (`prompts/endpoint_gap.j2`) contains a compact, redacted contract summary, the open gaps with their allowed intents, a one-line summary of baseline cases, the available identities and declared fixtures, and up to `RAG_TOP_K` passages. It is capped at 12,000 characters; passages are dropped first. The full specification is never serialized. Specification and knowledge text are marked as untrusted data.

Returned scenarios must target open gaps, use an intent valid for the check, list documented statuses consistent with that intent, match the endpoint method and require an available identity. Model assertions are kept only if their definition is valid and are labelled `model_suggestion`. Response schemas from the model are not accepted.

## Provenance

Every case records `metadata.generation`: source, actual provider and model (from the provider response), prompt version, knowledge version, retrieved chunk IDs, IDs the model referenced, IDs validated against the supplied passages, IDs kept but unverified (no distinctive term overlap), rejected IDs, coverage gap IDs, generation duration and cache hit. A valid source ID is not proof that the passage supports the scenario; the overlap check only separates *validated* from *unverified* references. Nothing measures model reasoning.

## Generation cache

Validated AI templates are stored in `generation_cache_v2`, scoped to the owner, under a key that includes the specification hash, normalized endpoint hash, applicable check IDs, gap hash, strategy, provider, resolved model, prompt version, knowledge version, retrieved-context hash and validation policy version. Templates with workflow variables, fixtures, credentials or failed validation are never stored. Cached templates are re-validated against the current session (identities, fixtures, scope, intensity) and labelled `cache:<provider>` with the original provider and model. `force_regenerate` in the session state bypasses the cache. Entries expire after `GENERATION_CACHE_TTL_SECONDS` through a MongoDB TTL index.

## Workflows

Only explicit OpenAPI links are used (`responses.<2xx>.links.<name>` naming an `operationId` and mapping a path parameter to `$response.body#/<pointer>`). The generator builds a setup case with an extraction rule and a dependent case whose path uses `{{variable}}`. When another link from the same producer documents a DELETE operation that is in scope, a cleanup case is added: it `depends_on` the setup step (no resource, no cleanup) and is ordered after the dependent step with `run_after`, which waits for completion regardless of outcome. All steps pass the workflow validator (cycles include ordering edges) and require suite approval. Endpoint-name similarity is never used.

## Metrics

`generation_metrics` on the session is recomputed from the persisted endpoint units after every generation pass, plus provider attempts, retries, fallbacks, failed attempts and actual models aggregated from the call ledger: applicable, blocked, deterministically covered, AI-enhanced and validated checks; baseline, overall and AI-enhancement coverage; generated, validated, rejected and duplicate cases; AI calls; provider-reported tokens (`null` when a provider does not report usage); retrieval operations and cache hits; generation cache lookups and hits; and stage timings. Concurrent endpoints add their stage times, so stage sums can exceed `total_generation_ms`. A unit whose AI enhancement failed is `degraded`, not failed: its validated baseline stays usable.
