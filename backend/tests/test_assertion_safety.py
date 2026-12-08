"""Assertions evaluate local evidence without fetching untrusted schemas."""
from unittest.mock import Mock

import pytest

from app.db.models import Assertion
from app.executor.assertions import evaluate_assertions


@pytest.mark.parametrize("reference_key", ["$ref", "$dynamicRef", "$recursiveRef"])
def test_external_schema_reference_is_not_evaluable_and_never_fetched(monkeypatch, reference_key):
    import urllib.request

    fetch = Mock(side_effect=AssertionError("schema retrieval must not occur"))
    monkeypatch.setattr(urllib.request, "urlopen", fetch)
    schema = {"properties": {"item": {reference_key: "https://untrusted.example/schema.json"}}}
    result = evaluate_assertions([], 200, {}, '{"item": 1}', response_schema=schema)
    assert len(result) == 1 and result[0].outcome == "not_evaluable"
    fetch.assert_not_called()


@pytest.mark.parametrize("body,expected", [('3', 'passed'), ('"text"', 'failed')])
def test_local_schema_reference_still_validates(body, expected):
    schema = {"$defs": {"number": {"type": "integer"}}, "$ref": "#/$defs/number"}
    result = evaluate_assertions([], 200, {}, body, response_schema=schema)
    assert result[0].outcome == expected


def test_explicit_empty_schema_is_evaluated():
    result = evaluate_assertions([], 200, {}, '{"ok": true}', response_schema={})
    assert len(result) == 1 and result[0].outcome == "passed"


# An unsupported operator is a broken test definition (V2.2: ``invalid_definition``); a
# comparison that cannot be applied to the received value is ``not_evaluable``. Neither
# is an API failure.
@pytest.mark.parametrize("operator,value,outcome", [("gt", 1, "not_evaluable"), ("matches", "[", "invalid_definition")])
def test_jsonpath_comparison_errors_are_not_api_failures(operator, value, outcome):
    assertion = Assertion(type="json_path", path="$.item", operator=operator, value=value)
    result = evaluate_assertions([assertion], 200, {}, '{"item": "text"}')
    assert result[0].outcome == outcome and result[0].result is False


@pytest.mark.parametrize("schema", [
    {"type": "string", "pattern": "(a+)+$"},
    {"type": "object", "patternProperties": {"(a+)+$": {"type": "integer"}}},
])
def test_unbounded_schema_regex_is_not_evaluated(schema):
    result = evaluate_assertions([], 200, {}, '"aaaaa"', response_schema=schema)
    assert result[0].outcome == "not_evaluable"


def test_regex_assertions_are_not_evaluable():
    assertion = Assertion(type="header", path="X-Value", operator="matches", value="(a+)+$")
    result = evaluate_assertions([assertion], 200, {"X-Value": "a" * 100}, None)
    # Regex operators are unsupported definitions and are never executed.
    assert result[0].outcome == "invalid_definition" and result[0].result is False


@pytest.mark.parametrize("schema,body,outcome", [
    ({"type": "object", "required": ["value"], "properties": {"value": {"type": "string", "nullable": True}}},
     '{"value": null}', "passed"),
    ({"type": "object", "properties": {"value": {"type": "string"}}}, '{"value": null}', "failed"),
    ({"type": "object", "properties": {"value": {"type": "string", "nullable": True, "enum": ["a"]}}},
     '{"value": null}', "failed"),
    ({"type": "object", "properties": {"value": {"type": "string", "nullable": True, "enum": ["a", None]}}},
     '{"value": null}', "passed"),
    ({"$defs": {"item": {"type": "string", "nullable": True}}, "$ref": "#/$defs/item"}, "null", "passed"),
    ({"type": "array", "items": {"type": "string", "nullable": True}}, '[null, "ok"]', "passed"),
])
def test_openapi_nullable_preserves_constraints_and_supports_nested_schemas(schema, body, outcome):
    from copy import deepcopy

    original = deepcopy(schema)
    result = evaluate_assertions([], 200, {}, body, response_schema=schema)
    assert result[0].outcome == outcome
    assert schema == original, "the contract must not be changed for evidence or later requests"


def test_nullable_does_not_rewrite_data_inside_schema_enum_or_examples():
    schema = {"type": "object", "enum": [{"type": "string", "nullable": True}],
              "example": {"type": "string", "nullable": True}}
    result = evaluate_assertions([], 200, {}, '{"type": "string", "nullable": true}', response_schema=schema)
    assert result[0].outcome == "passed"
