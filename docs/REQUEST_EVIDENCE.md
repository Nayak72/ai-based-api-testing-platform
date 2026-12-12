# HTTP request evidence and migration

Session fixture values are redacted from newly recorded request and response evidence. During a live run, an approved workflow can use a required extracted value held transiently in process before the redacted result is persisted. After an interruption, a value that was intentionally redacted from the persisted response cannot be reconstructed from that evidence; dependent work is skipped rather than replaying the producer or guessing the missing value. A fresh reviewed assessment may be needed. Historical report snapshots are not rewritten automatically.

Historical runs without a session remain readable using standard secret redaction. Because no associated fixture context exists, arbitrary historical fixture values cannot be identified or reconstructed for additional fixture-specific redaction. When a run references a session that is missing or outside the owner's specification, result evidence is withheld until its context is available.

An execution result is one attempt. Its MongoDB ObjectId doubles as the stable attempt ID for version 2. The owner-scoped result detail includes a history of other persisted attempts for the same run and case. New sessions begin their own histories. Standalone replay is disabled.

```mermaid
sequenceDiagram
    participant S as Approved suite
    participant W as Workflow validator
    participant E as Executor
    participant H as HTTPX
    participant M as MongoDB
    S->>W: Original template and identity reference
    alt Prerequisite, policy or budget prevents execution
        W->>M: Plan, outcome and reason
    else Eligible case
        W->>E: Resolved request
        E->>H: Build request with approved credentials
        H-->>E: Effective headers, URL and serialized bytes
        E->>E: Capture sanitized prepared evidence
        E->>H: Mark dispatch attempted and send
        alt Response headers received
            H-->>E: HTTP status and headers, bounded body stream
        else Transport failure or cancellation
            H-->>E: Error or interruption
        end
        E->>M: Attempt, original plan, available evidence and elapsed time
    end
```

The request view distinguishes the approved template and the prepared message. The client rejects response cookies, excludes unapproved credential headers and disables client-default authentication at send time. Approved identity credentials are resolved in the worker. TCP connections can be reused. Delivery to the server can remain unknown after a timeout.

A missing body, an empty payload and a serialized JSON value have distinct evidence. Set `json_null: true` in an approved request to send JSON null. Older templates with `body: null` keep their original absent-body behavior. A raw payload with a declared media type is decoded only for supported text, JSON and form types. Incomplete structured content, unsupported binary data and oversized bodies are omitted. A stream interruption can preserve response headers while leaving body availability unknown. Elapsed time uses the monotonic clock from case entry, including local waiting and preparation. Response latency measures the interval from entering send through the bounded body read.

Known credential values and common secret field names are masked in structured headers, parameters, bodies and assertions. Userinfo and sensitive query parameters are masked in URLs. Redaction can miss unrecognized personal data, free text, encoded credentials or secrets supplied under unfamiliar names. The report includes short body excerpts. Its versioned JSON carries the fuller bounded representation. Execution evidence is kept out of external analysis prompts.

## Database upgrade

1. Keep a backup of the MongoDB database **and** the existing reports directory. Stop old application workers before upgrading so an old worker cannot replace a report.
2. Start the new backend against the same database and reports directory. Startup installs the new report lookup index and removes the old single-field unique run index if present. This preserves the existing report records and files. The database role must allow index creation and removal.
3. Open an earlier run. Legacy records are normalized on read. A recorded positive HTTP status establishes a response. A historical zero status becomes an absent response. A legacy request remains explicitly incomplete and its unknown dispatch history stays unknown.
4. Generate a new report and compare its stable report ID, file name and SHA-256 hash with the prior version. The version identifier is an ObjectId string. Downloads require the report owner and the expected filename under the configured report directory.

A worker crash before the completed attempt is inserted can leave no durable record. For crash-safe dispatch accounting, execution uses a durable pre-dispatch attempt journal (`dispatch_reserved` / `outcome_unknown`) so interrupted requests are never silently replayed. Interrupted execution requires review.
