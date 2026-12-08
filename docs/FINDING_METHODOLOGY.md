# Finding decisions

The session triage stage and manual analysis action call the same persisted-evidence review service. Review sends no target requests and makes no model calls. Historical AI explanations remain available as annotations.

| Evidence | Decision |
| --- | --- |
| An approved, validated functional request receives the expected successful status and JSON media type. An evaluable schema assertion fails and the complete JSON object lacks a property required by the specification for this exact status. | Confirm a functional response-contract violation. Record the missing property and specification reference. |
| A test contains an unsupported assertion type | Record a test-definition problem for review. |
| A request has no HTTP response and execution errored | Record an environmental observation. Server behavior can remain unknown. |
| A failed security assertion or an ambiguous functional discrepancy | Keep the observation inconclusive for human review. |

Repeated equivalent results for one case can share a finding linked to all supporting result IDs. Different cases, contracts and missing-property sets retain separate evidence. Previously confirmed or dismissed records retain their decisions. Reviewers can inspect linked attempts, applicable guidance and its source ID in the findings explorer. Cross-case baseline correlation, deduplicated recommendations across different findings and a review-decision editing interface remain open.
