# Assessment review guidance

## contract_violation
Compare the recorded JSON object with the required properties of the documented success response. Correct the missing property or review the specification with its owner if the contract has changed. This evidence identifies the response mismatch. Establishing its internal cause requires application-side evidence.

## environment_error
Check the captured timing and error class against client and service logs from the same interval. A timeout leaves server receipt uncertain. Review the target state before authorizing another request.

## test_definition_error
Correct the unsupported assertion in the suite and submit the revised definition for review. This execution provides no evaluable result for that assertion.

## functional_defect
Compare the intended operation, fixtures and expected response with the applicable specification revision. Verify that each assertion applies to this particular response before treating the discrepancy as a defect.

## security_finding
Ask the control owner to review the recorded operation, approved identity and expected policy. An unexpected status or failed assertion alone leaves the control outcome inconclusive.

## specification_drift
The service returned a status or behavior that the published contract does not document for this operation. Confirm which revision of the specification the deployment implements, then either document the behavior or change the implementation. Drift is a contract-alignment issue; it does not by itself establish incorrect business behavior.
