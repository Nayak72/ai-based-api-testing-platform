import json
from typing import Any

import structlog
from jsonpath_ng import parse as jsonpath_parse
from jsonschema.validators import validator_for
from referencing import Registry

from app.db.models import Assertion, AssertionResult

logger = structlog.get_logger()


_VALID_OPERATORS = {"eq", "ne", "gt", "gte", "lt", "lte", "contains", "startswith", "endswith", "exists", "is_array",
                    "is_object", "is_null", "not_null", "in"}


def definition_problem(assertion: Assertion | dict) -> str | None:
    """Return why an assertion *definition* is invalid, independent of any response."""
    data = assertion.model_dump() if isinstance(assertion, Assertion) else dict(assertion or {})
    kind, operator = data.get("type"), data.get("operator")
    if kind not in {"status_code", "header", "json_path", "schema", "response_time"}:
        return "Unsupported assertion type"
    if kind == "schema":
        return None if operator in {None, "valid"} else "Unsupported schema assertion operator"
    if operator not in _VALID_OPERATORS:
        return "Unsupported assertion operator"
    if operator == "in" and not isinstance(data.get("value"), list):
        return "The 'in' operator requires a list"
    if kind == "json_path":
        try:
            jsonpath_parse(str(data.get("path") or ""))
        except Exception:
            return "Invalid JSONPath expression"
    if kind == "header" and not data.get("path"):
        return "A header assertion requires a header name"
    return None


def evaluate_assertions(
    assertions: list[Assertion],
    status_code: int,
    headers: dict,
    body: str | None,
    response_schema: dict | None = None,
    expected_status_code: int | None = None,
    duration_ms: int | None = None,
    response_truncated: bool = False,
    *,
    allowed_status_codes: list[int] | None = None,
) -> list[AssertionResult]:
    # HTTP field names are case-insensitive, including for direct callers.
    headers = {str(name).lower(): value for name, value in headers.items()}
    results = []

    # Scenario-specific documented statuses: one of the allowed codes passes.
    allowed = [code for code in (allowed_status_codes or []) if isinstance(code, int)]
    if len(allowed) > 1:
        status_assertion = Assertion(type="status_code", path="", operator="in", value=allowed, origin="contract")
        results.append(_build_result(status_assertion, status_code, headers, body, response_schema, duration_ms))
    elif expected_status_code is not None or allowed:
        value = allowed[0] if allowed else expected_status_code
        status_assertion = Assertion(type="status_code", path="", operator="eq", value=value)
        results.append(_build_result(status_assertion, status_code, headers, body, response_schema, duration_ms))

    for assertion in assertions:
        problem = definition_problem(assertion)
        if problem:
            # A broken test definition is a test defect, never a target defect.
            results.append(AssertionResult(
                assertion=assertion, result=False, outcome="invalid_definition", name=_assertion_name(assertion),
                assertion_type=assertion.type, path=assertion.path, operator=assertion.operator,
                expected=assertion.value, actual=None, message=f"Invalid assertion definition: {problem}",
            ))
            continue
        try:
            _validate_definition(assertion, body, response_schema, duration_ms, response_truncated)
            results.append(_build_result(assertion, status_code, headers, body, response_schema, duration_ms))
        except Exception as e:
            logger.warning("Assertion evaluation error", assertion_type=assertion.type, error_type=type(e).__name__)
            results.append(AssertionResult(
                assertion=assertion, result=False, outcome="not_evaluable", name=_assertion_name(assertion),
                assertion_type=assertion.type, path=assertion.path, operator=assertion.operator,
                expected=assertion.value, actual=None, message=f"Assertion could not be evaluated: {type(e).__name__}",
            ))

    # A schema supplied by a test case is itself an assertion, even when the
    # generator did not emit a redundant explicit schema assertion.
    if response_schema is not None and not any(item.assertion.type == "schema" for item in results):
        schema_assertion = Assertion(type="schema", path="$", operator="valid", value=True)
        try:
            _validate_definition(schema_assertion, body, response_schema, duration_ms, response_truncated)
            results.append(_build_result(schema_assertion, status_code, headers, body, response_schema, duration_ms))
        except Exception as exc:
            results.append(AssertionResult(assertion=schema_assertion, result=False, outcome="not_evaluable",
                                           name=_assertion_name(schema_assertion), message=f"Assertion could not be evaluated: {type(exc).__name__}"))

    return results


def _validate_definition(assertion: Assertion, body: str | None, response_schema: dict | None, duration_ms: int | None, truncated: bool) -> None:
    if assertion.type not in {"status_code", "header", "json_path", "schema", "response_time"}:
        raise ValueError("Unsupported assertion type")
    if assertion.type != "schema" and assertion.operator not in _VALID_OPERATORS:
        raise ValueError("Unsupported assertion operator")
    if assertion.type in {"json_path", "schema"}:
        if truncated or body is None:
            raise ValueError("Response body is incomplete or unavailable")
        json.loads(body)
    if assertion.type == "json_path":
        jsonpath_parse(assertion.path)
    if assertion.type == "schema":
        if response_schema is None:
            raise ValueError("Response schema is missing")
        _reject_external_schema_references(response_schema)
        schema = _json_schema_for_openapi(response_schema)
        validator_for(schema).check_schema(schema)
    if assertion.type == "response_time" and duration_ms is None:
        raise ValueError("Response time is unavailable")


def _assertion_name(assertion: Assertion) -> str:
    if assertion.type == "status_code" and assertion.operator == "in":
        return "Response status is one of the documented expected statuses"
    if assertion.type == "status_code":
        return "Response status matches expected outcome"
    if assertion.type == "header":
        return f"Response header {assertion.path}"
    if assertion.type == "json_path":
        return f"Response value at {assertion.path}"
    if assertion.type == "schema":
        return "Response matches documented schema"
    if assertion.type == "response_time":
        return "Response time constraint"
    return assertion.type


def _reject_external_schema_references(value: Any) -> None:
    """Do not let an imported or generated schema fetch external resources."""
    if isinstance(value, dict):
        for key, nested in value.items():
            if key in {"pattern", "patternProperties"}:
                raise ValueError("Regular expressions in response schemas are not supported")
            if key in {"$ref", "$dynamicRef", "$recursiveRef"} and (
                not isinstance(nested, str) or not nested.startswith("#")
            ):
                raise ValueError("External schema references are not supported")
            _reject_external_schema_references(nested)
    elif isinstance(value, list):
        for nested in value:
            _reject_external_schema_references(nested)


def _json_schema_for_openapi(schema: dict) -> dict:
    """Translate OpenAPI 3.0 nullable types while retaining other constraints.

    ``nullable`` modifies the declared type only; enum, composition and other
    constraints remain in force. Convert schema locations, not arbitrary example,
    default or enum data. The original contract remains unchanged for evidence.
    """
    from copy import deepcopy

    result = deepcopy(schema)

    def visit(node):
        if isinstance(node, bool) or not isinstance(node, dict):
            return
        kind = node.get("type")
        if node.get("nullable") is True and isinstance(kind, str) and kind != "null":
            node["type"] = [kind, "null"]
        for key in ("properties", "patternProperties", "definitions", "$defs", "dependentSchemas"):
            values = node.get(key)
            if isinstance(values, dict):
                for nested in values.values():
                    visit(nested)
        for key in ("items", "additionalProperties", "additionalItems", "contains", "not", "if", "then", "else",
                    "propertyNames", "unevaluatedProperties", "unevaluatedItems"):
            nested = node.get(key)
            if isinstance(nested, dict):
                visit(nested)
            elif isinstance(nested, list):
                for child in nested:
                    visit(child)
        for key in ("allOf", "anyOf", "oneOf", "prefixItems"):
            if isinstance(node.get(key), list):
                for nested in node[key]:
                    visit(nested)

    visit(result)
    return result


def _actual_value(assertion: Assertion, status_code: int, headers: dict, body: str | None, duration_ms: int | None) -> Any:
    if assertion.type == "status_code":
        return status_code
    if assertion.type == "header":
        return headers.get(assertion.path.lower())
    if assertion.type == "response_time":
        return duration_ms
    if assertion.type == "json_path" and body:
        try:
            matches = [match.value for match in jsonpath_parse(assertion.path).find(json.loads(body))]
            return matches[0] if len(matches) == 1 else matches
        except Exception:
            return None
    return None


def _build_result(assertion: Assertion, status_code: int, headers: dict, body: str | None, response_schema: dict | None, duration_ms: int | None) -> AssertionResult:
    actual = _actual_value(assertion, status_code, headers, body, duration_ms)
    passed = _evaluate_single_assertion(assertion, status_code, headers, body, response_schema, duration_ms)
    message = None if passed else f"Expected {assertion.operator} {assertion.value!r}; received {actual!r}."
    if assertion.type == "schema" and not passed:
        message = "The response body did not validate against the documented response schema."
    return AssertionResult(
        assertion=assertion, result=passed, outcome="passed" if passed else "failed", name=_assertion_name(assertion), assertion_type=assertion.type,
        path=assertion.path, operator=assertion.operator, expected=assertion.value,
        actual=actual, message=message, evidence={"status_code": status_code, "duration_ms": duration_ms},
    )


def _evaluate_single_assertion(
    assertion: Assertion,
    status_code: int,
    headers: dict,
    body: str | None,
    response_schema: dict | None = None,
    duration_ms: int | None = None,
) -> bool:
    if assertion.type == "status_code":
        return _compare(status_code, assertion.operator, assertion.value)

    if assertion.type == "header":
        name = assertion.path.lower()
        if assertion.operator == "exists":
            return name in headers
        header_value = headers.get(name)
        return _compare(header_value, assertion.operator, assertion.value)

    if assertion.type == "json_path":
        if not body:
            return False
        data = json.loads(body)
        jsonpath_expr = jsonpath_parse(assertion.path)
        matches = [match.value for match in jsonpath_expr.find(data)]

        if not matches:
            return False
        if assertion.operator == "exists":
            return True
        if assertion.operator == "is_array":
            return isinstance(matches[0], list)
        if assertion.operator == "is_object":
            return isinstance(matches[0], dict)
        if len(matches) == 1:
            return _compare(matches[0], assertion.operator, assertion.value)
        return any(_compare(m, assertion.operator, assertion.value) for m in matches)

    elif assertion.type == "schema":
        if not body or response_schema is None:
            return False
        data = json.loads(body)
        # An empty registry has no network retrieval callback. This also blocks
        # retrieval if a local reference inherits an external schema base URI.
        schema = _json_schema_for_openapi(response_schema)
        validator = validator_for(schema)(schema, registry=Registry())
        return validator.is_valid(data)

    elif assertion.type == "response_time":
        if duration_ms is None:
            return False
        return _compare(duration_ms, assertion.operator, assertion.value)

    return False


def _compare(actual: Any, operator: str, expected: Any) -> bool:
    if operator == "in":
        return isinstance(expected, list) and actual in expected
    if operator == "eq":
        return actual == expected
    if operator == "ne":
        return actual != expected
    if operator == "gt":
        return actual > expected
    if operator == "gte":
        return actual >= expected
    if operator == "lt":
        return actual < expected
    if operator == "lte":
        return actual <= expected
    if operator == "contains":
        if (isinstance(actual, str) and isinstance(expected, str)) or isinstance(actual, (list, tuple)):
            return expected in actual
        return False
    if operator == "startswith":
        return isinstance(actual, str) and actual.startswith(str(expected))
    if operator == "endswith":
        return isinstance(actual, str) and actual.endswith(str(expected))
    if operator == "is_array":
        return isinstance(actual, list)
    if operator == "is_object":
        return isinstance(actual, dict)
    if operator == "is_null":
        return actual is None
    if operator == "not_null":
        return actual is not None
    return False
