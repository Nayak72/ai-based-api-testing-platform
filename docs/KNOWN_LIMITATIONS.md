# Known limitations

- A deterministic, read-only VulnShop lifecycle has been exercised against temporary local MongoDB and a loopback demo server. This covers one approved health-check case, not the full demo, provider connectivity or all database failure modes.
- The validator supports a bounded subset of schema constraints and rejects several unsupported complex constructs. Fixture confirmation is a user attestation, not proof of provenance. Workflow substitutions are restricted to approved dependencies and scalar values.
- Response schema assertions do not fetch external references; regular expressions in response schemas and `matches` assertions are disabled to avoid unbounded regex execution.
- Request retries and standalone run creation are disabled. Execution interrupted during a restart is marked interrupted. Request accounting after an unexpected in-flight failure is not durable.
- Startup recovery rechecks sessions present at startup after the heartbeat timeout. It does not periodically recover workers that fail later, and it is supported only with one backend process; multi-worker leases are not implemented.
- AI attempts reserve calls and an estimated token budget atomically per session. Failed or unknown-usage calls retain their reservations; a provider may report more tokens than reserved, so this is not a guaranteed provider-side spending ceiling. Comprehensive preflight remains unfinished.
- Private specification retrieval is disabled; general knowledge retrieval depends on an indexed local knowledge base and embedding model. Legacy generation cache reuse is disabled.
- Findings are conservative, evidence-linked observations shared across report formats; they are not automatically confirmed vulnerabilities. AI risk assessments are unverified suggestions. The evaluation tool is an offline scorer, not a lifecycle benchmark.
- Suite edits use a database reservation and version check to prevent approval during an in-flight edit. A write with an unverifiable outcome can leave the suite blocked. Session worker admission is bounded within one process, but pipeline coordination and admission are not durable across processes.
- Evidence redaction covers common secret fields and known tokens but is not comprehensive. DNS validation is not bound to the HTTP transport's resolved address.
- Legacy sessions without configuration snapshots must be recreated. Do not use this in production or for testing targets without explicit authorization.

## Evidence update

- New attempts record the plan, prepared message, dispatch boundary and received response independently. A crash before the result insert can still leave an unknown outcome. Whole-session replays require a new approval.
- A stale suite edit or deletion can be reconciled at review time when its committed effect and reservation token are verifiable. An ambiguous outcome or an old reservation lacking an operation record continues to block approval.
- Report versions use immutable filenames. Legacy rows with zero status have no usable HTTP response or measured error duration. Report collection pages through execution results and currently limits each auxiliary findings or generation-unit query to 10,000 records.
- Confirmed functional findings cover a missing required JSON property under a matched contract. Other mismatches need review. External AI explanations are historical data. Current post-run interpretation and guidance use recorded evidence and local methodology.
- Generation validation coverage uses planned endpoint/category units. The finer applicable-check matrix, isolated private-spec retrieval, validated generation caches and reviewed-ground-truth comparison across configurations remain outstanding.
