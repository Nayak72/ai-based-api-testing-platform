"""Validation and fingerprinting for the generated suite approval gate."""
from __future__ import annotations

import hashlib
import asyncio
import json
import re
import math
from contextlib import asynccontextmanager
from urllib.parse import unquote, urlsplit

from app.safety.redaction import redact as redact_sensitive

_SUITE_LOCKS: dict[str, asyncio.Lock] = {}


class SuiteWriteReservation:
    def __init__(self, token):
        self.token = token
        self.write_in_flight = False

    def begin_write(self):
        self.write_in_flight = True

    def complete_write(self):
        self.write_in_flight = False


def suite_lock(session_id: str) -> asyncio.Lock:
    """Avoid avoidable contention between requests in the same worker."""
    return _SUITE_LOCKS.setdefault(session_id, asyncio.Lock())


async def reconcile_suite_write(session, user_id):
    """Release only a stale, identifiable operation whose commit is observable."""
    from bson import ObjectId
    from datetime import UTC, datetime, timedelta
    from app.db.mongo import get_collection

    token = session.get("suite_write_pending")
    operation = session.get("suite_write_operation")
    case_id = session.get("suite_write_case_id")
    if not ObjectId.is_valid(token) or not case_id or operation not in {"edit", "delete"}:
        return False
    if datetime.now(UTC) - ObjectId(token).generation_time < timedelta(minutes=5):
        return False
    record = await get_collection("test_cases").find_one({"_id": case_id}, {"last_suite_write": 1})
    complete = (record is None if operation == "delete" else record and record.get("last_suite_write") == token)
    if not complete:
        return False
    query = {"_id": session["_id"], "user_id": user_id, "status": "waiting_approval",
             "suite_approved": {"$ne": True}, "suite_write_pending": token, "suite_version": session["suite_version"]}
    outcome = await get_collection("sessions").update_one(query, {"$unset": {
        "suite_write_pending": "", "suite_write_operation": "", "suite_write_case_id": ""},
        "$inc": {"suite_version": 1}})
    return outcome.modified_count == 1


@asynccontextmanager
async def reserve_suite_write(session_id: str, user_id, *, operation=None, case_id=None):
    """Block approval across workers while a case mutation is in progress.

    The reservation intentionally has no automatic expiry: an interrupted
    database write has an unknown outcome and must not be approved silently.
    """
    from bson import ObjectId
    from fastapi import HTTPException
    from app.db.mongo import get_collection

    token = str(ObjectId())
    sessions = get_collection("sessions")
    result = await sessions.update_one(
        {"_id": ObjectId(session_id), "user_id": user_id, "status": "waiting_approval",
         "waiting_reason": "suite_approval", "suite_approved": {"$ne": True},
         "suite_write_pending": {"$exists": False}},
        {"$set": {"suite_write_pending": token, "suite_write_operation": operation, "suite_write_case_id": case_id}, "$inc": {"suite_version": 1}},
    )
    if result.modified_count != 1:
        raise HTTPException(status_code=409, detail="Suite is unavailable or being edited; reload before continuing")
    reservation = SuiteWriteReservation(token)
    try:
        yield reservation
    finally:
        if not reservation.write_in_flight:
            await sessions.update_one(
                {"_id": ObjectId(session_id), "suite_write_pending": token},
                {"$unset": {"suite_write_pending": "", "suite_write_operation": "", "suite_write_case_id": ""}},
            )


def within_plan(case: dict, plan: dict) -> bool:
    return any(item.get("endpoint_id") == case.get("endpoint_id") and case.get("category") in item.get("categories", [])
               for item in plan.get("endpoints", []))


def identity_availability(session: dict, spec) -> dict[str, bool]:
    """Check credential availability without disclosing or decrypting secrets."""
    import os

    auth = getattr(spec, "auth_config", None)
    env_var = getattr(auth, "token_env_var", None) if auth else None
    return {
        "primary": bool(session.get("auth_type") and session.get("auth_token_encrypted"))
        or bool(env_var and os.environ.get(env_var)),
        "secondary": bool(session.get("secondary_auth_type") and session.get("secondary_auth_token_encrypted")),
        "anonymous": True,
    }


def _schema_errors(value, schema: dict, location: str, depth: int = 0) -> list[tuple[str, str]]:
    """Validate a bounded, common subset of OpenAPI input constraints."""
    if depth > 20:
        return [(location, "Schema nesting exceeds the validation limit")]
    if not isinstance(schema, dict):
        return [(location, f"{location} has an unsupported schema")]
    unsupported = {
        "$ref", "$dynamicRef", "$recursiveRef", "oneOf", "anyOf", "allOf", "not", "if", "then", "else",
        "pattern", "patternProperties", "propertyNames", "dependentRequired", "dependentSchemas", "dependencies",
        "minProperties", "maxProperties", "unevaluatedProperties", "unevaluatedItems", "uniqueItems",
        "contains", "minContains", "maxContains", "prefixItems", "const", "exclusiveMinimum", "exclusiveMaximum", "multipleOf",
    }.intersection(schema)
    if unsupported:
        return [(location, f"Cannot automatically validate {location}: unsupported schema constraints {', '.join(sorted(unsupported))}")]
    if isinstance(value, str) and re.fullmatch(r"\{\{[A-Za-z_][A-Za-z0-9_]*\}\}", value):
        return []  # the workflow validator verifies provenance and dependency
    if value is None and schema.get("nullable"):
        return []
    kind = schema.get("type")
    types = {"object": dict, "array": list, "string": str, "integer": int, "number": (int, float), "boolean": bool}
    if kind is not None and (not isinstance(kind, str) or kind not in types):
        return [(location, f"{location} has an unsupported schema type")]
    if kind in types and (not isinstance(value, types[kind]) or (kind in {"integer", "number"} and isinstance(value, bool))):
        return [(location, f"{location} must be {kind}")]
    errors = []
    if "enum" in schema and (not isinstance(schema["enum"], list) or value not in schema["enum"]):
        errors.append((location, f"{location} is outside the documented enum"))
    if isinstance(value, dict):
        properties = schema.get("properties") or {}
        required = schema.get("required") or []
        additional = schema.get("additionalProperties", True)
        if not isinstance(properties, dict) or not isinstance(required, list) or any(not isinstance(key, str) for key in required) or not isinstance(additional, (bool, dict)):
            return [(location, f"Cannot automatically validate {location}: malformed object schema")]
        for key in required:
            if key not in value:
                errors.append((key, f"Required body field {key} is missing"))
        for key, item in value.items():
            if key in properties:
                errors.extend(_schema_errors(item, properties[key], key, depth + 1))
            elif additional is False:
                errors.append((key, f"Body field {key} is not documented"))
            elif isinstance(additional, dict):
                errors.extend(_schema_errors(item, additional, key, depth + 1))
    elif isinstance(value, list):
        if len(value) > 1000:
            errors.append((location, f"{location} exceeds the 1000 item validation limit"))
        for bound, relation in (("minItems", lambda n, b: n < b), ("maxItems", lambda n, b: n > b)):
            if bound in schema and (not isinstance(schema[bound], int) or relation(len(value), schema[bound])):
                errors.append((location, f"{location} violates {bound}"))
        items_schema = schema.get("items", {})
        if not isinstance(items_schema, dict):
            return [(location, f"Cannot automatically validate {location}: unsupported array items schema")]
        for item in value[:1000]:
            errors.extend(_schema_errors(item, items_schema, location, depth + 1))
    elif isinstance(value, str):
        format_name = schema.get("format")
        if format_name is not None and not isinstance(format_name, str):
            return [(location, f"Cannot automatically validate {location}: malformed format")]
        if format_name in {"uuid", "date", "date-time", "email"}:
            try:
                if format_name == "uuid":
                    from uuid import UUID
                    UUID(value)
                elif format_name == "date":
                    from datetime import date
                    date.fromisoformat(value)
                elif format_name == "date-time":
                    from datetime import datetime
                    parsed_date = datetime.fromisoformat(value.replace("Z", "+00:00"))
                    if parsed_date.tzinfo is None:
                        raise ValueError("Timezone is required")
                elif not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", value):
                    raise ValueError("Invalid email")
            except (ValueError, TypeError):
                errors.append((location, f"{location} violates the documented {format_name} format"))
        elif format_name not in {None, "password"}:
            errors.append((location, f"Cannot automatically validate {location}: unsupported format {format_name}"))
        for bound, relation in (("minLength", lambda n, b: n < b), ("maxLength", lambda n, b: n > b)):
            if bound in schema and (not isinstance(schema[bound], int) or relation(len(value), schema[bound])):
                errors.append((location, f"{location} violates {bound}"))
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        if isinstance(value, float) and not math.isfinite(value):
            return [(location, f"{location} must be a finite number")]
        if "minimum" in schema and (not isinstance(schema["minimum"], (int, float)) or value < schema["minimum"]):
            errors.append((location, f"{location} is below the documented minimum"))
        if "maximum" in schema and (not isinstance(schema["maximum"], (int, float)) or value > schema["maximum"]):
            errors.append((location, f"{location} is above the documented maximum"))
    return errors


def _parameter_value(value, schema):
    if isinstance(value, str) and not re.fullmatch(r"\{\{[A-Za-z_][A-Za-z0-9_]*\}\}", value):
        try:
            if schema.get("type") == "integer":
                return int(value)
            if schema.get("type") == "number":
                return float(value)
            if schema.get("type") == "boolean" and value.lower() in {"true", "false"}:
                return value.lower() == "true"
        except (ValueError, TypeError):
            pass
    return value


def validate_case(case: dict, endpoint: dict | None, intensity: str, identities: dict[str, bool] | None = None, *, resolved_path_fixtures: set[str] | None = None) -> list[str]:
    errors = []
    violations = []
    request = case.get("request") or {}
    method = str(request.get("method", "")).upper()
    if method not in {"GET", "HEAD", "OPTIONS", "POST", "PUT", "PATCH", "DELETE"}:
        errors.append("Request method is not supported for execution")
    path = str(request.get("path", ""))
    decoded = unquote(path)
    try:
        parsed = urlsplit(decoded)
    except ValueError:
        errors.append("Request path is malformed")
        parsed = urlsplit("")
    if not endpoint:
        errors.append("Endpoint is absent from the specification")
    elif method != endpoint["method"]:
        errors.append("Request method does not match the endpoint")
    if parsed.scheme or parsed.netloc or parsed.query or parsed.fragment or not decoded.startswith("/") or "\\" in decoded or "%" in decoded or any(ord(c) < 32 or ord(c) == 127 for c in decoded):
        errors.append("Request path must be a relative path without a query or fragment")
    parts = decoded.split("/")
    variable_segments = [part for part in parts if re.fullmatch(r"\{\{[A-Za-z_][A-Za-z0-9_]*\}\}", part)]
    if variable_segments and not (case.get("metadata") or {}).get("depends_on"):
        errors.append("Workflow variables require approved prerequisite cases")
    comparison_path = "/".join("fixture" if part in variable_segments else part for part in parts)
    if any(part in {".", ".."} for part in parts) or "{" in comparison_path or "}" in comparison_path:
        errors.append("Request path has unresolved parameters or traversal")
    if endpoint:
        template = endpoint["path"]
        parts = re.split(r"(\{[^{}]+\})", template)
        pattern = "".join(r"[^/]+" if part.startswith("{") and part.endswith("}") else re.escape(part) for part in parts)
        if not re.fullmatch(pattern, comparison_path):
            errors.append("Request path does not match the endpoint template")
        # A literal generated ID is not proof that a target resource exists.
        template_segments = template.split("/")
        request_segments = decoded.split("/")
        for param in endpoint.get("parameters", []):
            if not param.get("required") or param.get("in") != "path":
                continue
            name = param.get("name", "")
            schema = param.get("schema") or {}
            position = next((i for i, part in enumerate(template_segments) if part == "{" + name + "}"), None)
            actual = request_segments[position] if position is not None and position < len(request_segments) else None
            is_workflow = bool(actual and re.fullmatch(r"\{\{[A-Za-z_][A-Za-z0-9_]*\}\}", actual) and (case.get("metadata") or {}).get("depends_on"))
            examples = ([str(schema["example"])] if schema.get("example") is not None else []) + [str(value) for value in (schema.get("enum") or [])]
            confirmed = (case.get("metadata") or {}).get("fixture_confirmed") is True
            if not (is_workflow or name in (resolved_path_fixtures or set()) or confirmed or (actual is not None and actual in examples)):
                errors.append(f"A verified fixture is required for path parameter {name}")
            if actual is not None:
                violations.extend(_schema_errors(_parameter_value(actual, schema), schema, name))
        identity = (case.get("metadata") or {}).get("identity", "primary")
        legacy_identity = (case.get("metadata") or {}).get("agent")
        if identity not in {"primary", "secondary", "anonymous"}:
            errors.append("Identity reference is unsupported")
        if legacy_identity in {"anonymous", "secondary"} and identity != legacy_identity:
            errors.append("Legacy identity conflicts with the explicit identity; review and update the case")
        if identities is not None and identity == "secondary" and not identities.get("secondary"):
            errors.append("Secondary identity credentials are required")
        security = endpoint.get("security_requirements") or []
        authentication_required = bool(security) and all(bool(requirement) for requirement in security)
        if authentication_required and identity == "anonymous" and case.get("category") not in {"security", "malformed"}:
            errors.append("Authenticated identity is required by the operation")
        if authentication_required and identity != "anonymous" and identities is not None and not identities.get(identity):
            errors.append(f"{identity.title()} identity credentials are required")

        expected = (case.get("expected") or {}).get("status_code")
        documented = {str(code).upper() for code in (endpoint.get("responses") or {})}
        if case.get("category") in {"functional", "edge"} and str(expected) not in documented and f"{str(expected)[:1]}XX" not in documented:
            errors.append("Expected status is not documented for the operation")

        query = request.get("query_params") or {}
        headers_lower = {str(key).casefold(): value for key, value in (request.get("headers") or {}).items()}
        documented_query = {p.get("name") for p in endpoint.get("parameters", []) if p.get("in") == "query"}
        for name in query:
            if name not in documented_query:
                violations.append((str(name), f"Query parameter {name} is not documented"))
        for parameter in endpoint.get("parameters", []):
            name, location = parameter.get("name"), parameter.get("in")
            if not name or location not in {"query", "header"}:
                continue
            values = query if location == "query" else headers_lower
            key = name if location == "query" else name.casefold()
            if parameter.get("required") and key not in values:
                violations.append((name, f"Required {location} parameter {name} is missing"))
            elif key in values:
                schema = parameter.get("schema") or {}
                value = _parameter_value(values[key], schema)
                violations.extend(_schema_errors(value, schema, name))
        body_spec = endpoint.get("request_body") or {}
        body, raw_body = request.get("body"), request.get("raw_body")
        json_null = request.get("json_null", False)
        if json_null and (body is not None or raw_body is not None):
            errors.append("Conflicting body representations")
        if body_spec.get("required") and body is None and raw_body is None and not json_null:
            violations.append(("body", "Required request body is missing"))
        if body is not None or json_null:
            content = body_spec.get("content") or {}
            content_type = request.get("content_type") or "application/json"
            if content_type != "application/json" or content_type not in content:
                violations.append(("body", "JSON request body is not documented for this operation"))
            elif endpoint.get("request_schema"):
                violations.extend(_schema_errors(body, endpoint["request_schema"], "body"))
        if raw_body is not None and case.get("category") not in {"malformed", "security"}:
            violations.append(("body", "Raw request bodies require an explicit negative scenario"))
        intent = f"{case.get('title', '')} {case.get('description', '')} {case.get('subcategory', '')}".casefold()
        negative = case.get("category") in {"malformed", "security"}
        for field, message in violations:
            if message.startswith("Cannot automatically validate") or not negative or str(field).casefold() not in intent or len(violations) != 1:
                errors.append(message)
    if intensity == "safe" and method not in {"GET", "HEAD", "OPTIONS"}:
        errors.append("Safe intensity permits read-only requests only")
    headers = request.get("headers") or {}
    if any(str(k).casefold() in {"host", "x-base-url", "x-test-identity", "authorization", "proxy-authorization", "cookie", "x-api-key"} for k in headers):
        errors.append("Credentials and target overrides cannot be supplied in generated headers")
    if redact_sensitive(request.get("query_params") or {}) != (request.get("query_params") or {}):
        errors.append("Sensitive query parameters must be supplied through an identity configuration")
    if redact_sensitive(request.get("body")) != request.get("body"):
        errors.append("Request bodies containing credential fields require manual review")
    if redact_sensitive(request.get("raw_body")) != request.get("raw_body"):
        errors.append("Raw request body contains a credential field")
    encoded = json.dumps(request, default=str)
    if len(encoded.encode()) > 65536:
        errors.append("Request exceeds the 64 KiB review limit")
    status = (case.get("expected") or {}).get("status_code")
    if not isinstance(status, int) or isinstance(status, bool) or not 100 <= status <= 599:
        errors.append("Expected HTTP status is invalid")
    numeric_ops = {"eq", "ne", "gt", "gte", "lt", "lte"}
    string_ops = {"eq", "ne", "contains", "startswith", "endswith"}
    type_operators = {
        "status_code": numeric_ops,
        "header": string_ops | {"exists"},
        "json_path": numeric_ops | string_ops | {"exists", "is_array", "is_object", "is_null", "not_null"},
        "schema": {"valid"},
        "response_time": numeric_ops,
    }
    for assertion in (case.get("expected") or {}).get("assertions") or []:
        if assertion.get("operator") not in type_operators.get(assertion.get("type"), set()):
            errors.append("Assertion type or operator is unsupported")
    return errors


def suite_hash(cases: list[dict]) -> str:
    relevant = [{key: case.get(key) for key in ("id", "endpoint_id", "category", "subcategory", "request", "expected", "metadata")} for case in cases]
    for item in relevant:
        request = item.get("request")
        if isinstance(request, dict) and request.get("json_null") is False:
            # Preserve approved hashes created before explicit JSON null was supported.
            item["request"] = {key: value for key, value in request.items() if key != "json_null"}
    relevant.sort(key=lambda item: item["id"])
    encoded = json.dumps(relevant, sort_keys=True, separators=(",", ":"), default=str).encode()
    return hashlib.sha256(encoded).hexdigest()
