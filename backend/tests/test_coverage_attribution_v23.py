"""AI coverage labels are claims, not evidence that a check was exercised."""
from bson import ObjectId
from types import SimpleNamespace

from app.db.models import TestCaseCreate
from app.generators.catalogue import CHECKS, CheckApplicability
from app.generators.coverage import attribute_ai_case, build_matrix


ENDPOINT = {"endpoint_id": "get_items", "method": "GET", "path": "/items", "responses": {"200": {}, "400": {}},
            "parameters": [{"name": "state", "in": "query", "required": True,
                            "schema": {"type": "string", "enum": ["open", "closed"]}}]}


def check(check_id, category, targets=None):
    return CheckApplicability(check_id=check_id, endpoint_id="get_items", category=category, status="applicable",
                              reason="", targets=targets or [],
                              evidence_requirements=list(CHECKS[check_id].evidence_requirements))


def item(value="closed"):
    return TestCaseCreate(spec_id=ObjectId(), endpoint_id="get_items", category="functional", subcategory="enum_values",
        title="Allowed state", description="An alternative documented state", request={"method": "GET", "path": "/items",
        "query_params": {"state": value}}, expected={"status_code": 200}, metadata={"generated_by": "ai",
        "generation_prompt_hash": "x", "tokens_used": None, "request_hash": "case", "identity": "primary",
        "scenario_intent": "positive.allowed_value", "negative_target": "state",
        "coverage_check_ids": ["functional.enum_values", "malformed.invalid_enum"],
        "evidence_requirements": list(CHECKS["functional.enum_values"].evidence_requirements)})


def test_only_verified_primary_label_counts_toward_coverage():
    case = item()
    checks = [check("functional.enum_values", "functional", ["state"]),
              check("malformed.invalid_enum", "malformed", ["state"])]
    verified, unverified = attribute_ai_case(case, checks, ENDPOINT)
    assert verified == ["functional.enum_values"] and unverified == ["malformed.invalid_enum"]
    case.metadata.coverage_check_ids = verified
    matrix = build_matrix(checks, [case], {"case"})
    assert matrix[0].validated_case_ids == ["case"]
    assert matrix[1].validated_case_ids == []


def test_unrelated_identity_target_and_non_alternative_value_cannot_claim_coverage():
    checks = [check("functional.enum_values", "functional", ["state"])]
    case = item("open")  # Synthesized baseline is already the first documented value.
    assert attribute_ai_case(case, checks, ENDPOINT)[0] == []
    case = item()
    case.metadata.identity = "anonymous"
    assert attribute_ai_case(case, checks, ENDPOINT)[0] == []
    case.metadata.identity = "primary"
    case.metadata.negative_target = "unrelated"
    assert attribute_ai_case(case, checks, ENDPOINT)[0] == []


def test_blocked_and_other_endpoint_checks_are_never_credited():
    case = item()
    applicability = check("functional.enum_values", "functional", ["state"])
    applicability.status = "requires_fixture"
    assert attribute_ai_case(case, [applicability], ENDPOINT)[0] == []
    applicability.status = "applicable"
    applicability.endpoint_id = "get_other"
    assert attribute_ai_case(case, [applicability], ENDPOINT)[0] == []


def test_generation_acceptance_records_unverified_claims_before_persistence():
    from app.generators.orchestrator import GenerationOrchestrator, Timings

    case = item()
    checks = [check("functional.enum_values", "functional", ["state"]),
              check("malformed.invalid_enum", "malformed", ["state"])]
    accepted = set()
    kept = GenerationOrchestrator._accept([case], SimpleNamespace(validate=lambda _: []), set(), accepted, set(), {},
                                          {"duplicate_cases": 0}, Timings(), checks=checks, endpoint=ENDPOINT)
    assert kept == [case] and accepted == {"case"}
    assert case.metadata.coverage_check_ids == ["functional.enum_values"]
    assert case.metadata.generation["unverified_coverage_check_ids"] == ["malformed.invalid_enum"]
