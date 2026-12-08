"""Classify completed observations using recorded contract and response evidence."""
from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime

from app.safety.redaction import redact_assertion, redact_url


def classify_results(results: list, *, user_id: str, session_id: str | None, run_id: str) -> list[dict]:
    findings: dict[str, dict] = {}
    for result in results:
        if result.status not in {"failed", "error", "inconclusive"}:
            continue
        failed = [
            redact_assertion(item.model_dump()) for item in result.assertions
            if item.outcome != "passed" and (item.outcome is not None or not item.result)
        ]
        response_status = result.response.status_code if result.response else None
        # Keep different test cases and identities distinct. Results for the same
        # test case with equivalent assertions can be grouped as repeat evidence.
        signature = {
            "contract": result.validated_contract,
            "missing_properties": sorted(set((result.validated_contract or {}).get("required_properties", []))
                                         - result.response.body_evidence.body_content.keys())
                if result.validated_contract and result.response and result.response.body_evidence
                and isinstance(result.response.body_evidence.body_content, dict) else None,
            "case": str(result.test_case_id), "endpoint": result.endpoint_id,
            "category": result.category, "status": result.status, "http": response_status,
            "assertions": [{"type": item.get("assertion_type"), "path": item.get("path"),
                            "operator": item.get("operator"), "expected": item.get("expected"),
                            "outcome": item.get("outcome")} for item in failed],
        }
        encoded = json.dumps(signature, sort_keys=True, default=str, separators=(",", ":")).encode()
        finding_id = "obs-" + hashlib.sha256(encoded).hexdigest()[:20]
        existing = findings.get(finding_id)
        if existing:
            existing["evidence_result_ids"].append(str(result.id))
            continue

        transport_error = result.status == "error" and not response_status
        classification = "security" if result.category == "security" else "functional"
        finding_type = "environment_error" if transport_error else (
            "security_finding" if classification == "security" else "functional_defect"
        )
        verdict = "environment" if transport_error else "inconclusive"
        reason = (
            "No HTTP response was recorded; target behavior cannot be determined."
            if transport_error else
            "The recorded result requires review of the test definition, prerequisites and response evidence."
        )
        confirmed = False
        recommendation = "Review the request, expected behavior, prerequisites, assertions and recorded response."
        contract = result.validated_contract
        body = result.response.body_evidence if result.response else None
        if (classification == "functional" and contract and result.status == "failed" and result.prepared_request
                and body and body.body_present and not body.body_truncated and not body.body_unavailable_reason
                and isinstance(body.body_content, dict) and result.response.headers.get("content-type", "").split(";")[0].strip().lower() == "application/json"
                and contract["status"] == response_status and any(a["assertion"]["type"] == "schema" and a["outcome"] == "failed" for a in failed)):
            missing = sorted(set(contract["required_properties"]) - body.body_content.keys())
            if missing:
                confirmed = True
                finding_type = "contract_violation"
                verdict = "functional"
                reason = "The documented success response is missing required properties: " + ", ".join(missing)
                recommendation = "Reconcile the required response properties with the published contract."
        if any(a["assertion"]["type"] not in {"status_code", "header", "response_time", "json_path", "schema"}
               for a in failed):
            finding_type = "test_definition_error"
            reason = "An assertion uses a type the evaluator does not support."
            recommendation = "Replace the unsupported assertion and review the revised test definition."
            confirmed = False
        elif transport_error:
            recommendation = "Check client and service logs for the recorded execution interval."
        now = datetime.now(UTC)
        findings[finding_id] = {
            "finding_id": finding_id,
            "result_id": str(result.id),  # compatibility with older records
            "user_id": user_id, "session_id": session_id, "run_id": run_id,
            "endpoint_id": result.endpoint_id, "category": result.category,
            "classification": classification, "finding_type": finding_type,
            "title": "Required response properties missing" if confirmed else "Request could not be evaluated" if transport_error else "Result requires review",
            "severity": "unknown", "risk_level": "unknown",
            "confirmation_status": "confirmed" if confirmed else "inconclusive", "status": "confirmed" if confirmed else "inconclusive", "verdict": verdict,
            "description": reason, "confidence_reason": reason,
            "expected_behaviour": [item.get("expected") for item in failed],
            "observed_behaviour": {"outcome": result.status, "http_status": response_status or None},
            "evidence": f"Outcome: {result.status}; HTTP status: {response_status or 'unavailable'}",
            "evidence_result_ids": [str(result.id)],
            "failed_assertions": failed,
            "request": {"method": result.request_sent.method if result.request_sent else None,
                        "url": redact_url(result.request_sent.url) if result.request_sent and result.request_sent.url else ""},
            "owasp_category": None,
            "recommendation": recommendation,
            "remediation": "Determine the cause after reviewing the recorded evidence.",
            "rag_sources": [], "triage_version": 2,
            "created_at": now, "updated_at": now,
        }
    return list(findings.values())
