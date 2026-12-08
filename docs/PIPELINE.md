# Session workflow

The current implementation persists session and stage state in MongoDB and publishes activity over SSE. It ingests the selected specification, makes a deterministic category plan, asks for plan approval, generates cases, and asks for approval of selected cases. The selected eligible cases are hashed and stored as a frozen snapshot. Execution reads that snapshot; later changes to test-case records cannot alter it.

```mermaid
sequenceDiagram
    actor User
    participant UI
    participant API
    participant DB as MongoDB
    participant Target
    User->>UI: Create session
    UI->>API: Submit specification and target
    API->>DB: Store configuration snapshot
    API->>UI: Plan for review
    User->>UI: Approve plan
    API->>DB: Save generated cases
    API->>UI: Display cases and validation errors
    User->>UI: Select and approve eligible cases
    API->>DB: Freeze approved snapshot
    API->>Target: Execute selected requests
    API->>DB: Persist sanitized results
```

Cases can declare dependencies and extract bounded scalar values from successful prerequisite responses. The selected suite is validated as a whole; dependent requests wait for prerequisites and resolved paths are checked against the contract before execution. Fixture confirmation is a user attestation.

Execution interrupted by a restart is marked interrupted rather than automatically replayed. Sessions present at startup with fresh heartbeats are rechecked after the timeout, so recovery can take about a minute. Generation can be resumed, and a failed reporting stage can be retried from persisted results without resending target requests. Manual run creation and retry are disabled until they use equivalent approval and attempt accounting. A database reservation and suite version check protect suite edits and approval across workers; review can reconcile stale reservations whose recorded writes are verifiably complete. Ambiguous writes remain blocked. Pipeline worker coordination remains process-local and the supported deployment uses one backend process.
