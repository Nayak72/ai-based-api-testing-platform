"""Evidence-based interpretation and cross-case correlation of execution results.

Each failed or unevaluable attempt is decomposed into *observations*. An
observation is confirmed only when all preconditions hold: the test definition
is valid, prerequisites were satisfied, the request was dispatched, the
received status is documented with an authoritative contract, the response
evidence is complete and the relevant assertion was evaluable. Otherwise it is
suspected, a specification drift, a test or environment problem, inconclusive,
or left for manual review. Security observations are never confirmed
automatically, and no model output can change these states.

Observations of the same underlying mismatch are correlated across test cases
by ``(endpoint, contract constraint, finding type, observed mismatch, context)``,
where the context includes identity and scenario only when they change the
interpretation (authentication and authorization checks).
"""
from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime

from app.safety.redaction import redact_assertion, redact_url

INTERPRETATIONS = ("confirmed_contract_violation", "suspected_defect", "test_definition_error", "environment_error",
                   "specification_drift", "inconclusive_observation", "review_required")
CONFIRMATION = {"confirmed_contract_violation": "confirmed", "suspected_defect": "suspected",
                "specification_drift": "suspected"}
TRIAGE_VERSION = 3
_JSON_TYPES = {"object": dict, "array": list, "string": str, "integer": int, "number": (int, float), "boolean": bool}


def _failed(result) -> list[dict]:
    return [redact_assertion(item.model_dump()) for item in result.assertions
            if item.outcome != "passed" and (item.outcome is not None or not item.result)]


def _origin(item: dict) -> str | None:
    return (item.get("assertion") or {}).get("origin")


def _type_ok(value, kind: str) -> bool:
    expected = _JSON_TYPES.get(kind)
    if expected is None:
        return True
    if kind in {"integer", "number"} and isinstance(value, bool):
        return False
    return isinstance(value, expected)


def _constraint_violations(name: str, value, constraints: dict) -> list[tuple[str, str]]:
    problems = []
    if "enum" in constraints and isinstance(constraints["enum"], list) and value not in constraints["enum"]:
        problems.append(("enum", f"{name} is outside the documented enum"))
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if isinstance(constraints.get("minimum"), (int, float)) and value < constraints["minimum"]:
            problems.append(("minimum", f"{name} is below the documented minimum"))
        if isinstance(constraints.get("maximum"), (int, float)) and value > constraints["maximum"]:
            problems.append(("maximum", f"{name} is above the documented maximum"))
    if isinstance(value, str):
        if isinstance(constraints.get("minLength"), int) and len(value) < constraints["minLength"]:
            problems.append(("minLength", f"{name} is shorter than the documented minLength"))
        if isinstance(constraints.get("maxLength"), int) and len(value) > constraints["maxLength"]:
            problems.append(("maxLength", f"{name} is longer than the documented maxLength"))
    return problems


def _body(result):
    evidence = result.response.body_evidence if result.response else None
    complete = bool(evidence and evidence.body_present and not evidence.body_truncated and not evidence.body_unavailable_reason)
    return evidence, complete


def _observations(result) -> list[dict]:
    """Decompose one attempt into typed observations with their preconditions."""
    failed = _failed(result)
    response_status = result.response.status_code if result.response else None
    contract = result.validated_contract or {}
    intent = contract.get("scenario_intent") or (result.planned_request or {}).get("scenario_intent")
    security = result.category == "security" or str(intent or "").startswith("security.")
    dispatched = bool(result.prepared_request) and result.dispatch_attempted is not False
    evidence, complete = _body(result)
    media = (result.response.headers.get("content-type", "") if result.response else "").split(";")[0].strip().lower()
    json_body = complete and isinstance(evidence.body_content, (dict, list)) and (media == "application/json" or media.endswith("+json"))
    invalid_definition = [a for a in failed if a.get("outcome") == "invalid_definition"
                          or (a.get("assertion") or {}).get("type") not in {"status_code", "header", "json_path", "schema", "response_time"}]
    preconditions = {"definition_valid": not invalid_definition, "prerequisites_satisfied": result.status != "skipped",
                     "dispatched": dispatched, "documented_expectation": bool(contract.get("documented", "status" in contract)),
                     "evidence_complete": complete, "evaluable": not any(a.get("outcome") == "not_evaluable" for a in failed)}
    base = {"intent": intent, "security": security, "preconditions": preconditions, "failed": failed,
            "response_status": response_status}
    observations: list[dict] = []

    def add(interpretation: str, finding_type: str, mismatch: str, constraint: str, reason: str, recommendation: str):
        observations.append({**base, "interpretation": interpretation, "finding_type": finding_type,
                             "observed_mismatch": mismatch, "constraint": constraint, "reason": reason,
                             "recommendation": recommendation})

    if result.status in {"interrupted"} or result.dispatch_state == "outcome_unknown":
        add("environment_error", "environment_error", "dispatch_outcome_unknown", "dispatch",
            "The process stopped after dispatch was reserved; whether the target received the request is unknown.",
            "Inspect the target state before authorising another request; the attempt was not replayed.")
        return observations
    if response_status is None:
        if result.status == "error":
            add("environment_error", "environment_error", f"transport:{result.error or 'unknown'}", "transport",
                "No HTTP response was recorded; target behavior cannot be determined.",
                "Check client and service logs for the recorded execution interval.")
        return observations
    if invalid_definition:
        add("test_definition_error", "test_definition_error", "invalid_assertion_definition", "assertion",
            "An assertion definition is invalid or unsupported; this execution provides no evaluable result for it.",
            "Correct the assertion and submit the revised definition for review.")

    schema_reference = contract.get("schema_reference") or (f"{result.endpoint_id}#/responses/{contract.get('status')}"
                                                            if contract.get("required_properties") is not None else None)
    status_failed = any((a.get("assertion") or {}).get("type") == "status_code" and a.get("outcome") == "failed" for a in failed)
    schema_failed = any((a.get("assertion") or {}).get("type") == "schema" and a.get("outcome") == "failed" for a in failed)

    if status_failed:
        allowed = contract.get("allowed_statuses") or [contract.get("expected_status")]
        documented = contract.get("documented")
        mismatch = f"status:{response_status}"
        if documented is False and response_status >= 500:
            add("suspected_defect", "functional_defect", mismatch, f"{result.endpoint_id}#/responses",
                f"The service returned an undocumented server error {response_status}.",
                "Investigate the server-side error for the recorded request.")
        elif documented is False:
            add("specification_drift", "specification_drift", mismatch, f"{result.endpoint_id}#/responses",
                f"The service returned {response_status}, which the contract does not document for this operation.",
                "Reconcile the documented responses with the implemented behavior.")
        elif security and 200 <= response_status < 300:
            add("review_required", "security_finding", mismatch, f"{result.endpoint_id}#/security",
                f"A {intent or 'security'} scenario expected {allowed} but received {response_status}.",
                "Ask the control owner to review the identity, object ownership and expected policy.")
        elif str(intent or "").startswith("negative.") and 200 <= response_status < 300:
            add("suspected_defect", "functional_defect", f"accepted_invalid_input:{response_status}",
                f"{result.endpoint_id}#/requestBody", "Input that violates a documented constraint was accepted "
                f"with {response_status}; the contract documents {allowed} for this scenario.",
                "Verify server-side validation of the documented constraint.")
        else:
            add("inconclusive_observation", "security_finding" if security else "functional_defect", mismatch,
                f"{result.endpoint_id}#/responses", f"Expected one of {allowed}; received documented status {response_status}.",
                "Review prerequisites, fixtures and the scenario's expected outcome before treating this as a defect.")

    if schema_failed:
        confirmed_ready = (all(preconditions[k] for k in ("definition_valid", "dispatched", "evaluable")) and json_body
                           and contract.get("status") == response_status and schema_reference is not None)
        specific = []
        body = evidence.body_content if evidence else None
        recorded = contract.get("mismatches")
        if confirmed_ready and isinstance(recorded, list) and schema_reference:
            # V2.2 evidence: located mismatches computed at execution against the contract schema.
            for item in recorded:
                kind, path, detail = item.get("kind"), item.get("path"), item.get("detail")
                constraint = schema_reference + (item.get("schema_pointer") or "")
                if kind == "missing_property":
                    reason = f"The documented {response_status} response is missing the required property {path}."
                elif kind == "type":
                    reason = f"{path} is not of the documented type {detail}."
                elif kind == "undocumented_property":
                    reason = f"{path} is not documented and the schema disallows additional properties."
                else:
                    reason = f"{path} violates the documented {detail}."
                if kind == "missing_property":
                    constraint = f"{schema_reference}{item.get('schema_pointer')}/{path.rsplit('.', 1)[-1]}"
                specific.append((item["mismatch"], constraint, reason))
        elif confirmed_ready and isinstance(body, dict):
            for name in sorted(set(contract.get("required_properties") or []) - body.keys()):
                specific.append((f"missing_property:{name}", f"{schema_reference}/required/{name}",
                                 f"The documented {response_status} response is missing the required property {name}."))
            for name, kind in (contract.get("property_types") or {}).items():
                if name in body and body[name] is not None and not _type_ok(body[name], kind):
                    specific.append((f"type:{name}:{kind}", f"{schema_reference}/properties/{name}/type",
                                     f"Property {name} is not of the documented type {kind}."))
            for name, constraints in (contract.get("property_constraints") or {}).items():
                if name in body and body[name] is not None:
                    for constraint, message in _constraint_violations(name, body[name], constraints):
                        specific.append((f"constraint:{name}:{constraint}", f"{schema_reference}/properties/{name}/{constraint}",
                                         message + "."))
        for mismatch, constraint, reason in specific:
            add("confirmed_contract_violation", "contract_violation", mismatch, constraint, reason,
                "Reconcile the response with the published contract, or update the contract with its owner.")
        if not specific:
            add("suspected_defect" if confirmed_ready else "inconclusive_observation", "functional_defect",
                "schema_mismatch", schema_reference or f"{result.endpoint_id}#/responses",
                "The response did not validate against the documented schema; the exact mismatch is nested or the "
                "evidence is incomplete." if confirmed_ready else
                "The recorded result requires review of the test definition, prerequisites and response evidence.",
                "Compare the recorded body with the documented schema for the received status.")

    if result.response and contract.get("required_headers") and contract.get("status") == response_status:
        present = {name.lower() for name in (result.response.headers or {})}
        for header in contract["required_headers"]:
            if header.lower() not in present:
                add("confirmed_contract_violation" if dispatched else "inconclusive_observation", "contract_violation",
                    f"missing_header:{header.lower()}", f"{result.endpoint_id}#/responses/{response_status}/headers/{header}",
                    f"The documented {response_status} response omits the required header {header}.",
                    "Return the documented response header or correct the contract.")

    suggestion_failures = [a for a in failed if _origin(a) == "model_suggestion" and a.get("outcome") == "failed"]
    if suggestion_failures:
        add("review_required", "functional_defect", "model_suggested_assertion", f"{result.endpoint_id}#/assertions",
            "A model-suggested assertion failed; suggestions are not contract requirements.",
            "Decide whether the suggested expectation is valid before acting on it.")
    other = [a for a in failed if (a.get("assertion") or {}).get("type") in {"json_path", "header", "response_time"}
             and _origin(a) != "model_suggestion" and a.get("outcome") == "failed"]
    unevaluable = [a for a in failed if a.get("outcome") == "not_evaluable"]
    if (other or unevaluable) and not observations:
        add("inconclusive_observation", "security_finding" if security else "functional_defect",
            "assertion_failed" if other else "not_evaluable", f"{result.endpoint_id}#/assertions",
            "An assertion failed or could not be evaluated; it does not by itself establish a target defect.",
            "Verify that each assertion applies to this response before treating the discrepancy as a defect.")
    if security:
        for observation in observations:
            # Security conclusions always require a human reviewer.
            if observation["interpretation"] in {"confirmed_contract_violation", "suspected_defect"} \
                    and observation["finding_type"] != "contract_violation":
                observation["interpretation"] = "review_required"
    if not observations and result.status in {"failed", "error"}:
        add("inconclusive_observation", "security_finding" if security else "functional_defect", f"outcome:{result.status}",
            f"{result.endpoint_id}#/responses", "The recorded result requires review of the test definition, prerequisites "
            "and response evidence.", "Review the request, expected behavior, prerequisites, assertions and recorded response.")
    return observations


def correlation_key(endpoint_id: str, observation: dict, identity: str | None) -> str:
    material_context = (identity, observation["intent"]) if observation["security"] else None
    payload = {"endpoint": endpoint_id, "constraint": observation["constraint"], "type": observation["finding_type"],
               "mismatch": observation["observed_mismatch"], "context": material_context}
    return "obs-" + hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()[:20]


def classify_results(results: list, *, user_id: str, session_id: str | None, run_id: str) -> list[dict]:
    findings: dict[str, dict] = {}
    for result in results:
        if result.status not in {"failed", "error", "inconclusive", "interrupted"} and result.dispatch_state != "outcome_unknown":
            continue
        identity = (result.prepared_request.identity_reference if result.prepared_request
                    else (result.planned_request or {}).get("identity_reference"))
        for observation in _observations(result):
            finding_id = correlation_key(result.endpoint_id, observation, identity)
            existing = findings.get(finding_id)
            if existing:
                # The same underlying mismatch observed in another attempt or test case.
                if str(result.id) not in existing["evidence_result_ids"]:
                    existing["evidence_result_ids"].append(str(result.id))
                if str(result.test_case_id) not in existing["supporting_case_ids"]:
                    existing["supporting_case_ids"].append(str(result.test_case_id))
                for key, value in (("identities", identity), ("scenario_intents", observation["intent"])):
                    if value and value not in existing[key]:
                        existing[key].append(value)
                existing["occurrences"] += 1
                continue
            interpretation = observation["interpretation"]
            confirmation = CONFIRMATION.get(interpretation, "inconclusive")
            classification = "security" if observation["security"] else "functional"
            verdict = {"confirmed_contract_violation": "functional", "environment_error": "environment",
                       "test_definition_error": "test_definition", "specification_drift": "spec_drift"}.get(interpretation, "inconclusive")
            now = datetime.now(UTC)
            titles = {"confirmed_contract_violation": "Documented response contract violated",
                      "suspected_defect": "Suspected functional defect", "test_definition_error": "Test definition error",
                      "environment_error": "Request could not be evaluated", "specification_drift": "Behavior differs from the specification",
                      "inconclusive_observation": "Result requires review", "review_required": "Manual review required"}
            findings[finding_id] = {
                "finding_id": finding_id, "result_id": str(result.id),
                "user_id": user_id, "session_id": session_id, "run_id": run_id,
                "endpoint_id": result.endpoint_id, "category": result.category, "classification": classification,
                "finding_type": observation["finding_type"], "interpretation": interpretation,
                "title": titles[interpretation], "severity": "unknown", "risk_level": "unknown",
                "confirmation_status": confirmation, "status": confirmation, "verdict": verdict,
                "requires_review": interpretation in {"review_required", "inconclusive_observation", "suspected_defect"},
                "review_state": "unreviewed", "automatic_confirmation": confirmation == "confirmed",
                "description": observation["reason"], "confidence_reason": observation["reason"],
                "contract_constraint_reference": observation["constraint"], "observed_mismatch": observation["observed_mismatch"],
                "preconditions": observation["preconditions"],
                "expected_behaviour": [item.get("expected") for item in observation["failed"]],
                "observed_behaviour": {"outcome": result.status, "http_status": observation["response_status"]},
                "evidence": f"Outcome: {result.status}; HTTP status: {observation['response_status'] or 'unavailable'}",
                "evidence_result_ids": [str(result.id)], "supporting_case_ids": [str(result.test_case_id)],
                "identities": [identity] if identity else [], "scenario_intents": [observation["intent"]] if observation["intent"] else [],
                "occurrences": 1, "failed_assertions": observation["failed"],
                "request": {"method": result.request_sent.method if result.request_sent else None,
                            "url": redact_url(result.request_sent.url) if result.request_sent and result.request_sent.url else ""},
                "owasp_category": None, "recommendation": observation["recommendation"],
                "remediation": "Determine the cause after reviewing the recorded evidence.",
                "rag_sources": [], "triage_version": TRIAGE_VERSION, "created_at": now, "updated_at": now,
            }
    return list(findings.values())
