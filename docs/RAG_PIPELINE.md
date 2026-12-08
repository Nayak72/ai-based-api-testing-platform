# Retrieval in an assessment

```mermaid
flowchart TD
    Plan[Plan and scope approval] --> Gen[Generate cases]
    Gen -->|AI generation and retrieval enabled| Search[Optional general vector search]
    Search --> Prompt[Bounded excerpts in generation prompt]
    Prompt --> Cases[Generated cases and supplied source metadata]
    Cases --> Approval[Suite review]
    Approval --> Execute[Deterministic HTTP execution]
    Execute --> Findings[Classify stored observations]
    Findings -->|Retrieval enabled| Guide[Look up methodology section by finding type]
    Guide --> Report[Store passage, content version and reference with finding]
    Findings -->|Retrieval disabled| Report
```

Generation units record queried collections, elapsed time, passage IDs, scores, failure categories and whether context reached a completed generator call. A failed call can leave the last observed state at retrieval. Source metadata on a generated case describes supplied passages. It does not establish that the model cited a source or used it in reasoning.

Post-run review uses an exact section lookup in the bundled review methodology. The section’s content hash identifies its version. Equivalent finding types reuse that lookup within one review run. Its passage supports review guidance. Confirmation comes from the attempt and matching contract. The report and completed session workspace show recorded retrieval activity. Legacy units can lack telemetry.

Planning uses the specification directly. Execution carries forward the approved case's source metadata. Private specification indexing and generation-cache reuse are disabled. The existing general vector ingestion still limits document input to 4,000 characters and lacks incremental stale-chunk reconciliation. Generation retrieval cache and knowledge version fields are unavailable. Local embedding initialization and encoding run in a worker thread and share one model per retriever instance. Text generation uses the configured AI gateway.
