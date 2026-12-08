# Known limitations

- A deterministic, read-only VulnShop lifecycle has been exercised against temporary local MongoDB and a loopback demo server. This covers one approved health-check case, not the full demo, provider connectivity or all database failure modes.
- The validator supports a bounded subset of schema constraints and rejects several unsupported complex constructs. Fixture confirmation is a user attestation, not proof of provenance. Workflow substitutions are restricted to approved dependencies and scalar values.
- Response schema assertions do not fetch external references; regular expressions in response schemas and `matches` assertions are disabled to avoid unbounded regex execution.
- Request retries and standalone run creation are disabled. Execution interrupted during a restart is marked interrupted. Request accounting after an unexpected in-flight failure is not durable.
- Startup recovery rechecks sessions present at startup after the heartbeat timeout. It does not periodically recover workers that fail later, and it is supported only with one backend process; multi-worker leases are not implemented.
- AI attempts reserve calls and an estimated token budget atomically per session. Failed or unknown-usage calls retain their reservations; a provider may report more tokens than reserved, so this is not a guaranteed provider-side spending ceiling. Comprehensive preflight remains unfinished.
- Private specification retrieval is disabled; general knowledge retrieval depends on an indexed local knowledge base and embedding model. Legacy generation cache reuse is disabled.
- Findings are conservative, evidence-linked observations shared across report formats; they are not automatically confirmed vulnerabilities. AI risk assessments are unverified suggestions. The evaluation tool is an offline scorer, not a lifecycle benchmark.
- Suite edits use a database reservation and version check to prevent approval during an in-flight edit. A crash or ambiguous database write can leave the suite blocked; create a new session if that occurs. Session worker admission is bounded within one process, but pipeline coordination and admission are not durable across processes.
- Evidence redaction covers common secret fields and known tokens but is not comprehensive. DNS validation is not bound to the HTTP transport's resolved address.
- Legacy sessions without configuration snapshots must be recreated. Do not use this in production or for testing targets without explicit authorization.
