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
        "admin": bool(session.get("admin_auth_token_encrypted")),
        "anonymous": True,
    }


def _schema_errors(value, schema: dict, location: str, depth: int = 0) -> list[tuple[str, str]]:
    """Validate a bounded, common subset of OpenAPI input constraints."""
    if depth > 20:
        return [(location, "Schema nesting exceeds the validation limit")]
    if not isinstance(schema, dict):
        return [(location, f"{location} has an unsupported schema")]
    # ``pattern`` stays unsupported: evaluating untrusted regular expressions has unbounded runtime.
    unsupported = UNSUPPORTED_SCHEMA_KEYWORDS.intersection(schema)
    if unsupported:
        return [(location, f"Cannot automatically validate {location}: unsupported schema constraints {', '.join(sorted(unsupported))}")]
    if isinstance(value, str) and re.fullmatch(r"\{\{[A-Za-z_][A-Za-z0-9_]*\}\}", value):
        return []  # the workflow validator verifies provenance and dependency
    if value is None and schema.get("nullable"):
        return []
    composition = _composition_errors(value, schema, location, depth)
    if composition is not None:
        return composition
    kind = schema.get("type")
    types = {"object": dict, "array": list, "string": str, "integer": int, "number": (int, float), "boolean": bool}
    if kind is not None and (not isinstance(kind, str) or kind not in types):
        return [(location, f"{location} has an unsupported schema type")]
    if kind in types and (not isinstance(value, types[kind]) or (kind in {"integer", "number"} and isinstance(value, bool))):
        return [(location, f"{location} must be {kind}")]
    errors = []
    if "enum" in schema and (not isinstance(schema["enum"], list) or value not in schema["enum"]):
        errors.append((location, f"{location} is outside the documented enum"))
    if "const" in schema and value != schema["const"]:
        errors.append((location, f"{location} differs from the documented constant"))
    if isinstance(value, dict):
        for bound, relation in (("minProperties", lambda n, b: n < b), ("maxProperties", lambda n, b: n > b)):
            if bound in schema and (not isinstance(schema[bound], int) or relation(len(value), schema[bound])):
                errors.append((location, f"{location} violates {bound}"))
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
        if schema.get("uniqueItems") is True:
            encoded = [json.dumps(item, sort_keys=True, default=str) for item in value[:1000]]
            if len(set(encoded)) != len(encoded):
                errors.append((location, f"{location} violates uniqueItems"))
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
        low, low_exclusive = exclusive_bound(schema, "minimum", "exclusiveMinimum")
        high, high_exclusive = exclusive_bound(schema, "maximum", "exclusiveMaximum")
        if low is not None and low_exclusive and value <= low:
            errors.append((location, f"{location} is not above the documented exclusive minimum"))
        if high is not None and high_exclusive and value >= high:
            errors.append((location, f"{location} is not below the documented exclusive maximum"))
        multiple = schema.get("multipleOf")
        if multiple is not None:
            if not isinstance(multiple, (int, float)) or isinstance(multiple, bool) or multiple <= 0:
                return [(location, f"Cannot automatically validate {location}: malformed multipleOf")]
            quotient = value / multiple
            if abs(quotient - round(quotient)) > 1e-9:
                errors.append((location, f"{location} is not a multiple of {multiple}"))
    return errors


UNSUPPORTED_SCHEMA_KEYWORDS = frozenset({
    "$ref", "$dynamicRef", "$recursiveRef", "not", "if", "then", "else", "pattern", "patternProperties",
    "propertyNames", "dependentRequired", "dependentSchemas", "dependencies", "unevaluatedProperties",
    "unevaluatedItems", "contains", "minContains", "maxContains", "prefixItems",
})


def exclusive_bound(schema: dict, inclusive: str, exclusive: str):
    """Return ``(bound, is_exclusive)`` for OpenAPI 3.0 boolean and 3.1 numeric exclusive bounds."""
    flag = schema.get(exclusive)
    if isinstance(flag, (int, float)) and not isinstance(flag, bool):
        return flag, True
    bound = schema.get(inclusive)
    if isinstance(bound, (int, float)) and not isinstance(bound, bool):
        return bound, flag is True
    return None, False


def _composition_errors(value, schema: dict, location: str, depth: int):
    """Evaluate allOf/anyOf/oneOf; ``None`` when the schema has no composition keyword."""
    keys = [key for key in ("allOf", "anyOf", "oneOf") if key in schema]
    if not keys:
        return None
    base = {key: item for key, item in schema.items() if key not in {"allOf", "anyOf", "oneOf"}}
    errors = _schema_errors(value, base, location, depth + 1) if base else []
    for key in keys:
        branches = schema[key]
        if not isinstance(branches, list) or not branches or not all(isinstance(b, dict) for b in branches):
            return [(location, f"Cannot automatically validate {location}: malformed {key}")]
        results = [_schema_errors(value, branch, location, depth + 1) for branch in branches]
        unknown = [e for result in results for e in result if e[1].startswith("Cannot automatically validate")]
        if key == "allOf":
            errors.extend(e for result in results for e in result)
            continue
        valid = sum(not result for result in results)
        if unknown and not valid:
            errors.extend(unknown[:1])
        elif key == "anyOf" and not valid:
            errors.append((location, f"{location} matches none of the documented alternatives"))
        elif key == "oneOf" and valid != 1:
            errors.append((location, f"{location} must match exactly one documented alternative"))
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


NEGATIVE_INTENTS = frozenset({
    "negative.missing_required",
    "negative.type_mismatch",
    "negative.path_type_mismatch",
    "negative.invalid_enum",
    "negative.boundary_violation",
    "negative.malformed_json",
    "negative.empty_body",
    "negative.null_body",
    "negative.invalid_content_type",
    "negative.unexpected_property",
    "security.mass_assignment",
})
EXPLORATORY_NEGATIVE_INTENTS = frozenset({
    "exploratory.missing_required",
    "exploratory.type_mismatch",
    "exploratory.path_type_mismatch",
    "exploratory.invalid_enum",
    "exploratory.malformed_json",
    "exploratory.empty_body",
    "exploratory.null_body",
    "exploratory.invalid_content_type",
    "exploratory.unexpected_property",
})


def _negative_intent_error(case: dict, endpoint: dict, violations: list[tuple[str, str]]) -> str | None:
    """Check an explicit negative against the actual documented input and mutation.

    Titles, descriptions and model-provided labels are never proof of a violation.
    Ambiguous names and unsupported/nested schema shapes fail closed for review.
    """
    metadata = case.get("metadata") or {}
    intent = metadata.get("scenario_intent")
    if not isinstance(intent, str) or not (intent.startswith("negative.") or intent.startswith("exploratory.")):
        return None
    if intent not in NEGATIVE_INTENTS and intent not in EXPLORATORY_NEGATIVE_INTENTS:
        return "Negative scenario intent is unsupported"
    suffix = intent.split(".", 1)[1]
    request = case.get("request") or {}
    if suffix == "malformed_json":
        raw = request.get("raw_body")
        if not isinstance(raw, str) or not raw.strip():
            return "Malformed JSON scenario must provide a non-empty raw_body"
        try:
            json.loads(raw)
            return "Malformed JSON scenario raw_body is valid JSON"
        except ValueError:
            return None
    if suffix == "empty_body":
        if request.get("raw_body") == "" and request.get("body") is None and not request.get("json_null"):
            return None
        return "Empty body scenario must use an empty raw_body"
    if suffix == "null_body":
        if request.get("json_null") is True and request.get("body") is None and request.get("raw_body") is None:
            return None
        return "Null body scenario must set json_null=True"
    if suffix == "invalid_content_type":
        ct = str(request.get("content_type") or "").partition(";")[0].strip().lower()
        if ct and ct != "application/json" and not ct.endswith("+json"):
            return None
        return "Invalid content-type scenario must use a non-JSON content_type"
    if suffix == "unexpected_property":
        body = request.get("body")
        props = (endpoint.get("request_schema") or {}).get("properties") or {}
        if isinstance(body, dict) and any(k not in props for k in body):
            return None
        return "Unexpected property scenario must include at least one undocumented body property"

    target = metadata.get("negative_target") or metadata.get("target_field")
    location = metadata.get("target_location")
    if not isinstance(target, str) or not target:
        return "Negative scenario must identify its documented target input"
    from app.generators.catalogue import input_targets
    matches = [(place, schema, required) for place, name, schema, required in input_targets(endpoint, include_path=True)
               if name == target and (not location or place == location)]
    if len(matches) != 1:
        return "Negative scenario target is absent from or ambiguous in the documented contract"
    place, schema, required = matches[0]
    sentinel = object()
    if place == "path":
        template_segments = str(endpoint.get("path") or "").split("/")
        request_segments = unquote(str(request.get("path") or "")).split("/")
        pos = next((i for i, seg in enumerate(template_segments) if seg == "{" + target + "}"), None)
        value = request_segments[pos] if pos is not None and pos < len(request_segments) else sentinel
    elif place == "query":
        value = (request.get("query_params") or {}).get(target, sentinel)
    elif place == "header":
        headers = {str(key).casefold(): value for key, value in (request.get("headers") or {}).items()}
        value = headers.get(target.casefold(), sentinel)
    else:
        value = request.get("body", sentinel)
        for part in target.split("."):
            value = value.get(part, sentinel) if isinstance(value, dict) else sentinel
    if len(violations) != 1:
        return "Negative scenario must violate exactly one documented input constraint"
    if suffix == "missing_required":
        if required and value is sentinel:
            return None
        return "Negative scenario does not omit the specified required input"
    if value is sentinel:
        return "Negative scenario target value is missing instead of violating the specified constraint"
    if place in {"path", "query", "header"}:
        value = _parameter_value(value, schema)
    target_errors = _schema_errors(value, schema, target)
    if len(target_errors) != 1:
        return "Negative scenario does not violate exactly one supported constraint on its target"
    message = target_errors[0][1]
    valid = ((suffix in {"type_mismatch", "path_type_mismatch"} and " must be " in message)
             or (suffix == "invalid_enum" and "outside the documented enum" in message)
             or (suffix == "boundary_violation" and any(part in message for part in (
                 "below the documented minimum", "above the documented maximum", "documented exclusive minimum",
                 "documented exclusive maximum", "violates minLength", "violates maxLength",
                 "violates minItems", "violates maxItems"))))
    return None if valid else "Negative scenario mutation does not match its declared constraint violation"


class ValidationContext:
    """One validation context shared by generation, review, approval, editing and execution.

    It is built from the same session record and specification at every stage, so
    a case accepted during generation is judged identically at approval unless the
    context itself (identities, fixtures, plan) changed.
    """

    def __init__(self, *, endpoints: dict[str, dict], intensity: str = "standard",
                 identities: dict[str, bool] | None = None, plan: dict | None = None,
                 declared_fixtures: dict[str, str] | None = None) -> None:
        self.endpoints = endpoints
        self.intensity = intensity
        self.identities = identities
        self.plan = plan
        self.declared_fixtures = dict(declared_fixtures or {})

    @classmethod
    def from_session(cls, session: dict, spec, *, endpoints: dict[str, dict] | None = None) -> ValidationContext:
        if endpoints is None:
            from app.parsers import extract_endpoints
            endpoints = {ep["endpoint_id"]: ep for ep in extract_endpoints(spec.parsed_spec)} \
                if spec is not None and getattr(spec, "parsed_spec", None) else {}
        return cls(endpoints=endpoints, intensity=session.get("intensity", "standard"),
                   identities=identity_availability(session, spec), plan=session.get("plan") or {},
                   declared_fixtures=session.get("path_fixtures") or {})

    def validate(self, case: dict, *, check_plan: bool = True, resolved_path_fixtures: set[str] | None = None) -> list[str]:
        errors = validate_case(case, self.endpoints.get(case.get("endpoint_id")), self.intensity, self.identities,
                               resolved_path_fixtures=resolved_path_fixtures, declared_fixtures=self.declared_fixtures)
        if check_plan and self.plan is not None and not within_plan(case, self.plan):
            errors.append("Case is outside the approved plan")
        return errors

    def fingerprint(self) -> str:
        """Changes whenever an input that affects validation changes."""
        material = {"intensity": self.intensity, "identities": self.identities, "plan": self.plan,
                    "fixtures": sorted(self.declared_fixtures), "endpoints": sorted(self.endpoints)}
        return hashlib.sha256(json.dumps(material, sort_keys=True, default=str).encode()).hexdigest()[:16]


def validate_case(case: dict, endpoint: dict | None, intensity: str, identities: dict[str, bool] | None = None, *,
                  resolved_path_fixtures: set[str] | None = None,
                  declared_fixtures: dict[str, str] | None = None) -> list[str]:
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
        intent_hint = str((case.get("metadata") or {}).get("scenario_intent") or "")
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
            declared = (declared_fixtures or {}).get(name)
            declared_match = declared is not None and actual is not None and actual == str(declared)
            is_negative_or_not_found = intent_hint in {"positive.not_found", "negative.path_type_mismatch", "exploratory.path_type_mismatch"}
            if not (is_workflow or declared_match or name in (resolved_path_fixtures or set()) or confirmed or (actual is not None and actual in examples) or is_negative_or_not_found):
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

        expected_data = case.get("expected") or {}
        expected = expected_data.get("status_code")
        allowed = expected_data.get("allowed_status_codes") or [expected]
        documented = {str(code).upper() for code in (endpoint.get("responses") or {})}
        undocumented = [code for code in allowed if str(code) not in documented and f"{str(code)[:1]}XX" not in documented]
        metadata_dict = case.get("metadata") or {}
        is_exploratory = (metadata_dict.get("testing_approach") == "exploratory"
                          or metadata_dict.get("expectation_source") == "exploratory")
        if case.get("category") in {"functional", "edge"} and undocumented and not is_exploratory:
            errors.append("Expected status is not documented for the operation")
        intent_value = metadata_dict.get("scenario_intent") or expected_data.get("scenario_intent")
        if intent_value and isinstance(intent_value, str):
            success = all(isinstance(code, int) and 200 <= code < 300 for code in allowed)
            if intent_value.startswith("negative.") and any(isinstance(code, int) and 200 <= code < 300 for code in allowed):
                errors.append("A negative scenario cannot accept a success status")
            if intent_value.startswith("negative.") and not is_exploratory:
                expected_neg_codes = {400, 422, 415} if intent_value == "negative.invalid_content_type" else {400, 422}
                if undocumented or any(code not in expected_neg_codes for code in allowed):
                    errors.append("A negative scenario must expect a documented 400 or 422 validation response")
            if intent_value.startswith("positive.") and not success and intent_value != "positive.not_found":
                errors.append("A positive scenario must expect documented success statuses only")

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
        metadata = case.get("metadata") or {}
        structured_intent = metadata.get("scenario_intent")
        negative_target = metadata.get("negative_target")
        intent_error = _negative_intent_error(case, endpoint, violations)
        if intent_error:
            errors.append(intent_error)
        intent = f"{case.get('title', '')} {case.get('description', '')} {case.get('subcategory', '')}".casefold()
        negative = case.get("category") in {"malformed", "security"} or structured_intent in NEGATIVE_INTENTS or structured_intent in EXPLORATORY_NEGATIVE_INTENTS
        for field, message in violations:
            if (structured_intent in NEGATIVE_INTENTS or structured_intent in EXPLORATORY_NEGATIVE_INTENTS) and negative_target:
                # Structured intent: exactly one deliberate violation, on the declared input.
                # Nested targets are named ``parent.child``; the validator reports the leaf name.
                deliberate = len(violations) == 1 and str(field) in {str(negative_target),
                                                                       str(negative_target).rsplit(".", 1)[-1]}
            elif structured_intent in {
                "negative.malformed_json", "exploratory.malformed_json",
                "negative.empty_body", "exploratory.empty_body",
                "negative.null_body", "exploratory.null_body",
                "negative.invalid_content_type", "exploratory.invalid_content_type",
                "negative.unexpected_property", "exploratory.unexpected_property",
            }:
                deliberate = len(violations) == 1 and str(field) == "body" or (
                    structured_intent in {"negative.unexpected_property", "exploratory.unexpected_property"}
                    and len(violations) == 1
                )
            else:
                # Historical cases: fall back to matching the field name in the description.
                deliberate = negative and str(field).casefold() in intent and len(violations) == 1
            if message.startswith("Cannot automatically validate") or not deliberate:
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
    expected_data = case.get("expected") or {}
    statuses = [expected_data.get("status_code")] + list(expected_data.get("allowed_status_codes") or [])
    if any(not isinstance(status, int) or isinstance(status, bool) or not 100 <= status <= 599 for status in statuses):
        errors.append("Expected HTTP status is invalid")
    elif len(set(statuses)) > 6:
        errors.append("A scenario may allow at most six documented status codes")
    numeric_ops = {"eq", "ne", "gt", "gte", "lt", "lte"}
    string_ops = {"eq", "ne", "contains", "startswith", "endswith"}
    type_operators = {
        "status_code": numeric_ops | {"in"},
        "header": string_ops | {"exists"},
        "json_path": numeric_ops | string_ops | {"exists", "is_array", "is_object", "is_null", "not_null"},
        "schema": {"valid"},
        "response_time": numeric_ops,
    }
    for assertion in (case.get("expected") or {}).get("assertions") or []:
        if assertion.get("operator") not in type_operators.get(assertion.get("type"), set()):
            errors.append("Assertion type or operator is unsupported")
    return errors


def assertion_definition_errors(assertion: dict) -> list[str]:
    """Validate one assertion definition with the evaluator's supported grammar."""
    from app.executor.assertions import definition_problem
    return [problem] if (problem := definition_problem(assertion)) else []


def suite_hash(cases: list[dict]) -> str:
    relevant = [{key: case.get(key) for key in ("id", "endpoint_id", "category", "subcategory", "request", "expected", "metadata")} for case in cases]
    for item in relevant:
        request = item.get("request")
        if isinstance(request, dict) and request.get("json_null") is False:
            # Preserve approved hashes created before explicit JSON null was supported.
            item["request"] = {key: value for key, value in request.items() if key != "json_null"}
        metadata = item.get("metadata")
        if isinstance(metadata, dict):
            # Preserve hashes frozen before optional V2.3/V3.0 structured fields existed.
            v3_defaults = {
                "target_location": None,
                "target_field": None,
                "intended_constraint_violation": None,
                "test_category": None,
                "test_subcategory": None,
                "coverage_status": None,
                "testing_approach": "contract",
                "expectation_source": "contract",
                "safety_classification": "read_only",
            }
            item["metadata"] = {
                key: value
                for key, value in metadata.items()
                if not (key in v3_defaults and value == v3_defaults[key])
            }
    relevant.sort(key=lambda item: item["id"])
    encoded = json.dumps(relevant, sort_keys=True, separators=(",", ":"), default=str).encode()
    return hashlib.sha256(encoded).hexdigest()


def execution_requirements(cases) -> list[dict]:
    """Validated execution metadata frozen at approval (no credentials, no runtime values)."""
    rows = []
    for case in cases:
        metadata, expected = case.metadata, case.expected
        rows.append({
            "test_case_id": str(case.id), "endpoint_id": case.endpoint_id,
            "scenario_intent": metadata.scenario_intent or expected.scenario_intent,
            "coverage_check_ids": list(metadata.coverage_check_ids), "allowed_status_codes": expected.accepted_statuses(),
            "contract_references": list(expected.response_contract_references),
            "evidence_requirements": list(metadata.evidence_requirements),
            "required_fixtures": list(metadata.required_fixtures), "identity_reference": metadata.identity,
            "depends_on": list(metadata.depends_on), "workflow_id": metadata.workflow_id,
            "knowledge_references": [source.get("id") for source in metadata.rag_sources if isinstance(source, dict)],
            "validated_knowledge_references": list((metadata.generation or {}).get("validated_reference_ids") or []),
            "generation_source": metadata.generated_by,
            "testing_approach": getattr(metadata, "testing_approach", "contract"),
            "expectation_source": getattr(metadata, "expectation_source", "contract"),
            "safety_classification": getattr(metadata, "safety_classification", "read_only"),
        })
    return rows


async def suite_coverage(session_id: str) -> dict:
    """Check-level and category-level coverage for the generated suite."""
    from app.db.repositories import generation_unit_repository
    from app.generators.coverage import BLOCKED_STATUSES, summarize

    units = await generation_unit_repository.list_for_session(session_id)
    entries = [entry for unit in units for entry in unit.get("coverage") or []]
    by_category: dict[str, dict] = {}
    for cat in ("functional", "edge", "malformed", "security"):
        cat_entries = [e for e in entries if e.get("category") == cat]
        applicable = [e for e in cat_entries if e.get("applicability_status") == "applicable"]
        validated = [e for e in applicable if e.get("validated_case_ids")]
        blocked = [e for e in cat_entries if e.get("applicability_status") in BLOCKED_STATUSES]
        failed_units = [u for u in units if cat in (u.get("failed_categories") or [])]
        pending_units = [u for u in units if u.get("status") in {"pending", "running"} and not cat_entries]
        reasons = sorted({
            str(e.get("reason") or "")
            for e in cat_entries
            if e.get("applicability_status") in BLOCKED_STATUSES and e.get("reason")
        })
        by_category[cat] = {
            "category": cat,
            "planned": len(applicable),
            "validated": len(validated),
            "pending": len(pending_units),
            "blocked": len(blocked),
            "failed": len(failed_units) + max(0, len(applicable) - len(validated)) if failed_units else 0,
            "uncovered": max(0, len(applicable) - len(validated)),
            "reasons": reasons,
        }
    return {
        "summary": summarize(entries) if entries else None,
        "entries": entries,
        "categories": by_category,
        "complete": bool(units) and all("coverage" in unit for unit in units),
    }
