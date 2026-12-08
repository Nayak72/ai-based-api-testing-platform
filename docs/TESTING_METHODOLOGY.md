# Testing methodology

The specification supplies operation details and documented expectations. A deterministic planner selects applicable categories, and a baseline generator creates contract-derived cases. Optional AI generation can retrieve a small set of general OWASP and HTTP reference chunks. Retrieved text and imported descriptions are untrusted inputs, not instructions. If retrieval is unavailable, generation continues without sources. Private specification indexing and legacy generation caching are disabled.

Generated session cases are reviewed for endpoint and method scope, identity, request paths, documented status codes, a bounded subset of request schemas, assertion operators and intensity. Unsupported complex schema constraints are rejected. Users can attest to literal fixture IDs and declare dependencies with bounded response extraction; approval freezes the selected suite. The attestation does not verify fixture provenance. A failed assertion or a 200/500 response alone does not establish a security finding. Triage persists evidence-linked inconclusive observations; optional AI analysis remains an unverified suggestion.

Response schema assertions use local references without fetching external resources. Regex-based schema constraints and `matches` assertions are not evaluated because their runtime is not bounded; those assertions are marked not evaluable.

For deterministic functional and boundary cases, a documented `application/json` response schema for the selected success status is carried into response validation. A missing schema or a different media type is not guessed.
