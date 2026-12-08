"""Contract-derived response assertions, with no target or provider calls."""
from bson import ObjectId

from app.executor.assertions import evaluate_assertions
from app.generators.deterministic import DeterministicGenerator


def endpoint(responses):
    return {"endpoint_id": "get_items", "method": "GET", "path": "/items", "parameters": [], "responses": responses}


def test_baseline_uses_only_the_selected_status_json_response_schema():
    responses = {
        "200": {"content": {"application/json": {"schema": {"type": "object", "required": ["id"]}}}},
        "400": {"content": {"application/json": {"schema": {"type": "object", "required": ["error"]}}}},
    }
    source = endpoint(responses)
    case = DeterministicGenerator().generate(spec_id=ObjectId(), endpoint=source, category="functional", subcategory="happy_path")[0]
    assert case.expected.response_schema == {"type": "object", "required": ["id"]}
    success = evaluate_assertions([], 200, {}, '{"id": 5}', response_schema=case.expected.response_schema)
    failure = evaluate_assertions([], 200, {}, '{"error": "wrong shape"}', response_schema=case.expected.response_schema)
    assert success[0].outcome == "passed" and failure[0].outcome == "failed"
    case.expected.response_schema["required"].append("modified")
    assert responses["200"]["content"]["application/json"]["schema"]["required"] == ["id"]


def test_empty_schema_is_retained_and_other_media_are_not_guessed():
    generator = DeterministicGenerator()
    empty = endpoint({"200": {"content": {"application/json": {"schema": {}}}}})
    case = generator.generate(spec_id=ObjectId(), endpoint=empty, category="functional", subcategory="happy_path")[0]
    assert case.expected.response_schema == {}
    text_only = endpoint({"200": {"content": {"text/plain": {"schema": {"type": "string"}}}}})
    case = generator.generate(spec_id=ObjectId(), endpoint=text_only, category="functional", subcategory="happy_path")[0]
    assert case.expected.response_schema is None


def test_response_schema_changes_the_case_fingerprint():
    generator = DeterministicGenerator()
    spec_id = ObjectId()
    first = endpoint({"200": {"content": {"application/json": {"schema": {"type": "object"}}}}})
    second = endpoint({"200": {"content": {"application/json": {"schema": {"type": "array"}}}}})
    cases = [generator.generate(spec_id=spec_id, endpoint=item, category="functional", subcategory="happy_path")[0]
             for item in (first, second)]
    assert cases[0].metadata.request_hash != cases[1].metadata.request_hash
