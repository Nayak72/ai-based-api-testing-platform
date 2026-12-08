"""Structured negatives must contain the claimed contract violation."""
from copy import deepcopy

from app.agents.suite_review import validate_case


ENDPOINT = {"endpoint_id": "post_items", "method": "POST", "path": "/items", "security_requirements": [],
    "parameters": [{"in": "query", "name": "limit", "required": True, "schema": {"type": "integer", "minimum": 1}}],
    "request_body": {"required": True, "content": {"application/json": {}}},
    "request_schema": {"type": "object", "required": ["item", "quantity"], "properties": {
        "item": {"type": "string", "enum": ["pen", "book"]}, "quantity": {"type": "integer", "minimum": 1}}},
    "responses": {"201": {}, "400": {}, "401": {}}}


def scenario(intent, target, body=None, query=None, *, target_location=None, status=400):
    return {"endpoint_id": "post_items", "category": "malformed", "title": "Claims a negative case",
        "request": {"method": "POST", "path": "/items", "headers": {},
                    "query_params": {"limit": 2} if query is None else query,
                    "body": {"item": "pen", "quantity": 2} if body is None else body,
                    "content_type": "application/json"},
        "expected": {"status_code": status, "allowed_status_codes": [status]},
        "metadata": {"identity": "primary", "scenario_intent": intent, "negative_target": target,
                     "target_location": target_location}}


def validate(case, endpoint=ENDPOINT):
    return validate_case(case, endpoint, "standard", {"primary": True, "anonymous": True})


def test_label_alone_cannot_turn_a_valid_request_into_a_negative():
    assert any("exactly one" in e for e in validate(scenario("negative.missing_required", "item")))


def test_each_negative_must_violate_the_named_constraint_kind():
    assert not validate(scenario("negative.missing_required", "item", {"quantity": 2}))
    assert not validate(scenario("negative.type_mismatch", "quantity", {"item": "pen", "quantity": "bad"}))
    assert not validate(scenario("negative.invalid_enum", "item", {"item": "bad", "quantity": 2}))
    assert not validate(scenario("negative.boundary_violation", "quantity", {"item": "pen", "quantity": 0}))
    disguised = scenario("negative.invalid_enum", "item", {"item": 4, "quantity": 2})
    assert validate(disguised), "wrong type must not be credited as an enum test"
    disguised = scenario("negative.type_mismatch", "quantity", {"item": "pen", "quantity": 0})
    assert any("does not match" in e for e in validate(disguised))


def test_unrelated_required_inputs_and_status_are_not_excused():
    case = scenario("negative.boundary_violation", "quantity", {"item": "pen", "quantity": 0}, query={})
    assert validate(case)
    case = scenario("negative.boundary_violation", "quantity", {"item": "pen", "quantity": 0}, status=401)
    assert any("documented 400 or 422" in e for e in validate(case))


def test_ambiguous_target_requires_a_location_and_mutation_at_that_location():
    endpoint = deepcopy(ENDPOINT)
    endpoint["request_schema"]["properties"]["limit"] = {"type": "integer", "minimum": 1}
    case = scenario("negative.boundary_violation", "limit", {"item": "pen", "quantity": 2, "limit": 2}, {"limit": 0})
    assert any("ambiguous" in e for e in validate(case, endpoint))
    case["metadata"]["target_location"] = "query"
    assert not validate(case, endpoint)
    case["metadata"]["target_location"] = "body"
    assert any("does not violate" in e for e in validate(case, endpoint))


def test_new_optional_target_fields_preserve_existing_approved_suite_hash():
    from app.agents.suite_review import suite_hash

    case = scenario("negative.boundary_violation", "quantity", {"item": "pen", "quantity": 0})
    case["id"] = "one"
    case["metadata"].pop("target_location")
    old_hash = suite_hash([case])
    for field in ("target_location", "target_field", "intended_constraint_violation"):
        case["metadata"][field] = None
    assert suite_hash([case]) == old_hash
    case["metadata"]["target_location"] = "body"
    assert suite_hash([case]) != old_hash
