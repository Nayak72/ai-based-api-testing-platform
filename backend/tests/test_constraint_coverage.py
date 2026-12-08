"""Constraint coverage counts validated scenario/target pairs, not case titles."""
from bson import ObjectId
import json

from app.agents.suite_review import ValidationContext
from app.db.models import TestCaseInDB as Case
from app.generators.constraint_coverage import input_constraint_coverage


ENDPOINT = {"endpoint_id": "get_items", "method": "GET", "path": "/items", "security_requirements": [],
    "parameters": [{"name": "limit", "in": "query", "required": True,
                    "schema": {"type": "integer", "minimum": 1, "maximum": 3}},
                   {"name": "state", "in": "query", "required": True,
                    "schema": {"type": "string", "enum": ["open", "closed"]}}],
    "responses": {"200": {}, "400": {}}}
PLAN = {"endpoints": [{"endpoint_id": "get_items", "categories": ["functional", "edge", "malformed"]}]}


def case(intent, target, check, params, category="edge", *, source="deterministic", verified=()):
    return Case(_id=ObjectId(), spec_id=ObjectId(), endpoint_id="get_items", category=category,
        subcategory="fixture", title="Untrusted title", description="fixture", request={"method": "GET", "path": "/items",
        "query_params": params}, expected={"status_code": 400 if intent.startswith("negative.") else 200},
        metadata={"generated_by": source, "generation_prompt_hash": "test", "tokens_used": None,
                  "request_hash": str(ObjectId()), "scenario_intent": intent, "negative_target": target,
                  "identity": "primary", "coverage_check_ids": [check],
                  "generation": {"verified_coverage_check_ids": list(verified)}})


def calculate(cases, *, endpoint=ENDPOINT, plan=PLAN, limit=200):
    endpoints = {endpoint["endpoint_id"]: endpoint}
    validation = ValidationContext(endpoints=endpoints, intensity="standard", identities={"primary": True}, plan=plan)
    return input_constraint_coverage(endpoints, plan, cases, validation, limit=limit)


def test_distinct_bounds_are_not_hidden_by_broad_covered_check():
    first = case("negative.boundary_violation", "limit", "edge.numeric_boundary", {"limit": 0, "state": "open"})
    result = calculate([first])
    relevant = [row for row in result["entries"] if row["target"] == "limit" and row["intent"] == "negative.boundary_violation"]
    assert {row["constraint"] for row in relevant} == {"minimum", "maximum"}
    assert {row["constraint"] for row in relevant if row["case_ids"]} == {"minimum"}
    assert result["covered"] == 1 and result["denominator"] > 1


def test_invalid_or_unverified_cases_cannot_inflate_constraint_coverage():
    unrelated = case("negative.boundary_violation", "limit", "edge.numeric_boundary", {"limit": 0})
    merely_valid = case("negative.boundary_violation", "limit", "edge.numeric_boundary", {"limit": 2, "state": "open"})
    unverified = case("negative.boundary_violation", "limit", "edge.numeric_boundary", {"limit": 0, "state": "open"}, source="ai")
    assert calculate([unrelated, merely_valid, unverified])["covered"] == 0
    unverified.metadata.generation["verified_coverage_check_ids"] = ["edge.numeric_boundary"]
    assert calculate([unverified])["covered"] == 1


def test_enum_and_required_are_separate_and_unsupported_and_truncation_disclosed():
    missing = case("negative.missing_required", "state", "malformed.missing_required", {"limit": 2}, category="malformed")
    invalid = case("negative.invalid_enum", "state", "malformed.invalid_enum", {"limit": 2, "state": "unknown"}, category="malformed")
    result = calculate([missing, invalid])
    assert {(row["constraint"], row["intent"]) for row in result["entries"] if row["case_ids"]} == {
        ("required", "negative.missing_required"), ("enum", "negative.invalid_enum")}
    limited = calculate([], limit=2)
    assert limited["denominator"] == 2 and limited["omitted_due_to_limit"] == limited["enumerated_total"] - 2
    assert "Enumerated" in limited["denominator_label"] and "not exhaustive" in limited["limitations"].lower()
    endpoint = {**ENDPOINT, "parameters": [{"name": "x", "in": "query", "schema": {"type": "string", "pattern": ".*"}}]}
    unsupported = calculate([], endpoint=endpoint)
    assert unsupported["unsupported_targets_excluded"] == 1 and unsupported["denominator"] == 0


def test_missing_fixtures_identities_and_workflow_prerequisites_never_receive_credit():
    candidate = case("negative.boundary_violation", "limit", "edge.numeric_boundary", {"limit": 0, "state": "open"})
    candidate.metadata.required_fixtures = ["resource"]
    assert calculate([candidate])["covered"] == 0
    validation = ValidationContext(endpoints={"get_items": ENDPOINT}, intensity="standard", identities={"primary": True},
                                   plan=PLAN, declared_fixtures={"resource": "private-fixture-value"})
    result = input_constraint_coverage({"get_items": ENDPOINT}, PLAN, [candidate], validation)
    assert result["covered"] == 1
    assert "private-fixture-value" not in json.dumps(result)
    candidate.metadata.depends_on = ["unresolved-dependency"]
    assert input_constraint_coverage({"get_items": ENDPOINT}, PLAN, [candidate], validation)["covered"] == 0
    candidate.metadata.required_fixtures = []
    candidate.metadata.depends_on = []
    secured = {**ENDPOINT, "security_requirements": [{"bearer": []}]}
    unavailable = ValidationContext(endpoints={"get_items": secured}, intensity="standard", identities={"primary": False}, plan=PLAN)
    assert input_constraint_coverage({"get_items": secured}, PLAN, [candidate], unavailable)["covered"] == 0
