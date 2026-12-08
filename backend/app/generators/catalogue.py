"""Deterministic check catalogue: which checks apply to an endpoint, and what they need.

Applicability is decided from the normalized contract only. Retrieved knowledge
supplies rationale and supporting references; it never adds or removes checks.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Literal

from app.generators.values import boundary_variants, synthesize

ApplicabilityStatus = Literal["applicable", "not_applicable", "requires_fixture", "requires_identity",
                              "unsupported", "blocked_by_policy"]
SUCCESS_RANGE = range(200, 300)
VALIDATION_CODES = (400, 422)
MAX_TARGETS = 2


@dataclass(frozen=True)
class CheckDefinition:
    check_id: str
    category: str
    subcategory: str
    title: str
    applicability_conditions: str
    supported_contract_constraints: tuple[str, ...]
    required_identity: str
    evidence_requirements: tuple[str, ...]
    reference_topics: str
    deterministic: bool = True
    ai_capable: bool = True
    owasp_category: str | None = None
    scenario_intents: tuple[str, ...] = ()


CHECKS: dict[str, CheckDefinition] = {check.check_id: check for check in (
    CheckDefinition("functional.documented_success", "functional", "happy_path", "Documented success response",
                    "A 2xx response is documented", ("responses.2xx",), "primary",
                    ("prepared request", "HTTP status in documented success codes"),
                    "2xx success status codes expected response for valid requests",
                    ai_capable=False, scenario_intents=("positive.documented_success",)),
    CheckDefinition("functional.response_contract", "functional", "happy_path", "Response body matches contract",
                    "A 2xx JSON response schema is documented", ("responses.2xx.content.application/json.schema",),
                    "primary", ("complete JSON response body", "schema of the received documented status"),
                    "response schema validation assertion patterns required properties types",
                    ai_capable=False, scenario_intents=("positive.documented_success",)),
    CheckDefinition("functional.enum_values", "functional", "enum_values", "Documented allowed values",
                    "A parameter or body property documents two or more enum values", ("enum",), "primary",
                    ("HTTP status in documented success codes",), "allowed values enum parameters valid input",
                    scenario_intents=("positive.allowed_value",)),
    CheckDefinition("malformed.missing_required", "malformed", "missing_required", "Missing required input",
                    "A required parameter or body property and a 400/422 response are documented",
                    ("required", "responses.400|422"), "primary",
                    ("HTTP status in documented validation codes", "request omitted exactly one required input"),
                    "400 bad request 422 unprocessable entity missing required field validation error",
                    scenario_intents=("negative.missing_required",)),
    CheckDefinition("malformed.type_validation", "malformed", "wrong_type", "Wrong input type",
                    "A typed parameter or body property and a 400/422 response are documented",
                    ("type", "responses.400|422"), "primary",
                    ("HTTP status in documented validation codes", "request changed exactly one input type"),
                    "type mismatch invalid input 400 422 validation error response",
                    scenario_intents=("negative.type_mismatch",)),
    CheckDefinition("malformed.invalid_enum", "malformed", "invalid_enum", "Value outside allowed set",
                    "An enum-constrained input and a 400/422 response are documented", ("enum", "responses.400|422"),
                    "primary", ("HTTP status in documented validation codes",),
                    "invalid enum value validation 400 422 error", scenario_intents=("negative.invalid_enum",)),
    CheckDefinition("edge.numeric_boundary", "edge", "boundary_values", "Numeric boundaries",
                    "A numeric input documents minimum or maximum", ("minimum", "maximum"), "primary",
                    ("HTTP status matching the boundary side",), "boundary values minimum maximum off by one numeric",
                    scenario_intents=("edge.boundary_valid", "negative.boundary_violation")),
    CheckDefinition("edge.string_boundary", "edge", "string_length", "String length boundaries",
                    "A string input documents minLength or maxLength", ("minLength", "maxLength"), "primary",
                    ("HTTP status matching the boundary side",), "string length boundary maxLength minLength empty string",
                    scenario_intents=("edge.boundary_valid", "negative.boundary_violation")),
    CheckDefinition("edge.array_boundary", "edge", "array_size", "Array size boundaries",
                    "An array input documents minItems or maxItems", ("minItems", "maxItems"), "primary",
                    ("HTTP status matching the boundary side",), "array size limits minItems maxItems",
                    scenario_intents=("edge.boundary_valid", "negative.boundary_violation")),
    CheckDefinition("security.authentication_required", "security", "broken_auth", "Authentication enforced",
                    "The operation requires authentication and documents 401 or 403", ("security", "responses.401|403"),
                    "anonymous", ("request sent without credentials", "HTTP status 401/403"),
                    "API2 broken authentication missing token unauthenticated request 401",
                    owasp_category="API2:2023", scenario_intents=("security.unauthenticated_access",)),
    CheckDefinition("security.object_level_authorization", "security", "bola", "Object-level authorization",
                    "A secured operation addresses an object by path parameter and documents 403 or 404",
                    ("security", "path parameter", "responses.403|404"), "secondary",
                    ("second identity", "object fixture owned by the primary identity", "HTTP status 403/404"),
                    "API1 BOLA broken object level authorization other user's object id 403 404",
                    owasp_category="API1:2023", scenario_intents=("security.cross_identity_access",)),
    CheckDefinition("security.mass_assignment", "security", "bopla", "Undocumented property handling",
                    "A secured state-changing operation accepts a JSON object body", ("requestBody.schema.properties",),
                    "primary", ("request with one undocumented privileged property", "documented response", "manual review"),
                    "API3 BOPLA mass assignment undocumented property role admin excessive data exposure",
                    deterministic=False, owasp_category="API3:2023", scenario_intents=("security.mass_assignment",)),
)}


@dataclass
class CheckApplicability:
    check_id: str
    endpoint_id: str
    category: str
    status: ApplicabilityStatus
    reason: str
    targets: list[str] = field(default_factory=list)
    required_fixtures: list[str] = field(default_factory=list)
    required_identity: str = "primary"
    evidence_requirements: list[str] = field(default_factory=list)
    reference_topics: str = ""
    deterministic_capable: bool = True
    ai_capable: bool = True
    estimated_cases: int = 0

    @property
    def executable(self) -> bool:
        return self.status == "applicable"

    def as_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> CheckApplicability:
        return cls(**{key: data[key] for key in cls.__dataclass_fields__ if key in data})


def documented_codes(endpoint: dict) -> set[str]:
    return {str(code).upper() for code in (endpoint.get("responses") or {})}


def documented_subset(endpoint: dict, candidates) -> list[int]:
    documented = documented_codes(endpoint)
    return [code for code in candidates if str(code) in documented or f"{str(code)[0]}XX" in documented]


def success_codes(endpoint: dict) -> list[int]:
    return sorted(int(code) for code in documented_codes(endpoint) if code.isdigit() and int(code) in SUCCESS_RANGE)


def validation_codes(endpoint: dict) -> list[int]:
    return documented_subset(endpoint, VALIDATION_CODES)


def json_response_schema(endpoint: dict, status: int) -> dict | None:
    response = (endpoint.get("responses") or {}).get(str(status))
    if not isinstance(response, dict):
        return None
    media = (response.get("content") or {}).get("application/json") or {}
    return media.get("schema") if isinstance(media, dict) and isinstance(media.get("schema"), dict) else None


def requires_authentication(endpoint: dict) -> bool:
    security = endpoint.get("security_requirements") or []
    return bool(security) and all(bool(requirement) for requirement in security)


def body_schema(endpoint: dict) -> dict:
    body = endpoint.get("request_body") or {}
    if "application/json" not in (body.get("content") or {}):
        return {}
    schema = endpoint.get("request_schema") or {}
    return schema if isinstance(schema, dict) else {}


def input_targets(endpoint: dict) -> list[tuple[str, str, dict, bool]]:
    """``(location, name, schema, required)`` for query/header parameters and body properties.

    Body properties are listed top level first, then one level of nesting (``parent.child``)
    for required object properties, whose children are present in the baseline request.
    """
    targets = []
    for parameter in endpoint.get("parameters") or []:
        location = parameter.get("in")
        name = parameter.get("name")
        if location in {"query", "header"} and name and name.casefold() not in {"authorization", "cookie", "x-api-key"}:
            targets.append((location, name, parameter.get("schema") or {}, bool(parameter.get("required"))))
    schema = body_schema(endpoint)
    required = set(schema.get("required") or [])
    nested = []
    for name, prop in (schema.get("properties") or {}).items():
        if not isinstance(prop, dict):
            continue
        targets.append(("body", name, prop, name in required))
        if name in required and (prop.get("type") == "object" or "properties" in prop):
            child_required = set(prop.get("required") or [])
            for child, child_schema in (prop.get("properties") or {}).items():
                if isinstance(child_schema, dict):
                    nested.append(("body", f"{name}.{child}", child_schema, child in child_required))
    return targets + nested


def path_fixture_needs(endpoint: dict, fixtures: dict[str, str] | None) -> list[str]:
    """Path parameters for which no documented example, enum value or declared fixture exists."""
    missing = []
    for parameter in endpoint.get("path_parameters") or []:
        name = parameter.get("name")
        schema = parameter.get("schema") or {}
        if not name:
            continue
        if (fixtures or {}).get(name) is not None or schema.get("example") is not None or schema.get("enum") \
                or parameter.get("example") is not None:
            continue
        missing.append(name)
    return missing


def evaluate_checks(endpoint: dict, *, categories: list[str], identities: dict[str, bool] | None = None,
                    fixtures: dict[str, str] | None = None, intensity: str = "standard",
                    workflow_fixtures: set[str] | None = None) -> list[CheckApplicability]:
    """Deterministically decide every catalogue check for one endpoint."""
    identities = identities or {"primary": False, "secondary": False, "anonymous": True}
    endpoint_id = endpoint["endpoint_id"]
    method = str(endpoint.get("method", "GET")).upper()
    targets = input_targets(endpoint)
    successes = success_codes(endpoint)
    validations = validation_codes(endpoint)
    authenticated = requires_authentication(endpoint)
    missing_paths = [name for name in path_fixture_needs(endpoint, fixtures) if name not in (workflow_fixtures or set())]
    body = body_schema(endpoint)
    body_required = bool((endpoint.get("request_body") or {}).get("required"))
    body_synthesis = synthesize(body, "body") if body_required and body else None
    baseline_fixtures = list(missing_paths) + (list(body_synthesis.fixtures or ["body"])
                                               if body_synthesis is not None and not body_synthesis.ok else [])
    decisions: list[CheckApplicability] = []

    def add(check_id: str, status: ApplicabilityStatus, reason: str, *, targets_: list[str] | None = None,
            fixtures_: list[str] | None = None, estimate: int = 1) -> None:
        check = CHECKS[check_id]
        if check.category not in categories and status != "not_applicable":
            status, reason = "not_applicable", f"Category {check.category} is not selected for this assessment"
        if status == "applicable" and intensity == "safe" and method not in {"GET", "HEAD", "OPTIONS"}:
            status, reason = "blocked_by_policy", "Safe intensity permits read-only requests only"
        identity = check.required_identity
        if status == "applicable" and identity != "anonymous" and identity == "secondary" and not identities.get("secondary"):
            status, reason = "requires_identity", "A secondary identity is required and is not configured"
        elif status == "applicable" and identity == "primary" and authenticated and not identities.get("primary"):
            status, reason = "requires_identity", "The operation requires authentication; no primary identity is configured"
        if status == "applicable" and fixtures_:
            status = "requires_fixture"
            reason = f"{reason}. Requires fixture values for: {', '.join(fixtures_)}"
        decisions.append(CheckApplicability(
            check_id=check_id, endpoint_id=endpoint_id, category=check.category, status=status, reason=reason,
            targets=targets_ or [], required_fixtures=list(fixtures_ or []), required_identity=identity,
            evidence_requirements=list(check.evidence_requirements), reference_topics=check.reference_topics,
            deterministic_capable=check.deterministic, ai_capable=check.ai_capable,
            estimated_cases=estimate if status in {"applicable"} else 0))

    if successes:
        add("functional.documented_success", "applicable", f"Documents success status {', '.join(map(str, successes))}",
            fixtures_=baseline_fixtures)
    else:
        add("functional.documented_success", "not_applicable", "No 2xx response is documented")
    schema_codes = [code for code in successes if json_response_schema(endpoint, code) is not None]
    if schema_codes:
        add("functional.response_contract", "applicable", f"Documents a JSON schema for {', '.join(map(str, schema_codes))}",
            fixtures_=baseline_fixtures, estimate=0)
    else:
        add("functional.response_contract", "not_applicable", "No JSON success schema is documented")

    enum_targets = [name for _, name, schema, _ in targets if isinstance(schema.get("enum"), list) and len(schema["enum"]) > 1]
    if enum_targets and successes:
        add("functional.enum_values", "applicable", "Documents enumerated input values",
            targets_=enum_targets[:MAX_TARGETS], fixtures_=baseline_fixtures, estimate=min(2, len(enum_targets)))
    else:
        add("functional.enum_values", "not_applicable", "No enumerated input with a documented success response")

    required_targets = [name for _, name, _, required in targets if required]
    if required_targets and validations:
        add("malformed.missing_required", "applicable", f"Required inputs with documented {validations} responses",
            targets_=required_targets[:MAX_TARGETS], fixtures_=missing_paths, estimate=min(MAX_TARGETS, len(required_targets)))
    else:
        add("malformed.missing_required", "not_applicable",
            "No required input" if not required_targets else "No 400/422 validation response is documented")

    typed_targets = [name for _, name, schema, _ in targets if schema.get("type") in {"integer", "number", "boolean", "string", "array", "object"}]
    if typed_targets and validations:
        add("malformed.type_validation", "applicable", "Typed inputs with documented validation responses",
            targets_=typed_targets[:MAX_TARGETS], fixtures_=baseline_fixtures, estimate=min(MAX_TARGETS, len(typed_targets)))
    else:
        add("malformed.type_validation", "not_applicable",
            "No typed input" if not typed_targets else "No 400/422 validation response is documented")

    if enum_targets and validations:
        add("malformed.invalid_enum", "applicable", "Enumerated inputs with documented validation responses",
            targets_=enum_targets[:1], fixtures_=baseline_fixtures, estimate=1)
    else:
        add("malformed.invalid_enum", "not_applicable", "No enumerated input with a documented validation response")

    for check_id, kinds in (("edge.numeric_boundary", {"integer", "number"}), ("edge.string_boundary", {"string"}),
                            ("edge.array_boundary", {"array"})):
        names = [name for _, name, schema, _ in targets if schema.get("type") in kinds and boundary_variants(schema, name)]
        if names and successes:
            add(check_id, "applicable", "Documents boundary constraints", targets_=names[:MAX_TARGETS],
                fixtures_=baseline_fixtures, estimate=2 * min(MAX_TARGETS, len(names)))
        else:
            add(check_id, "not_applicable", "No documented boundary constraint" if not names else "No documented success response")

    auth_codes = documented_subset(endpoint, (401, 403))
    if authenticated and auth_codes:
        add("security.authentication_required", "applicable", f"Requires authentication; documents {auth_codes}",
            fixtures_=missing_paths)
    else:
        add("security.authentication_required", "not_applicable",
            "Operation does not require authentication" if not authenticated else "No 401/403 response is documented")

    denial = documented_subset(endpoint, (403, 404))
    if authenticated and endpoint.get("path_parameters") and denial:
        # The object must belong to the primary identity, so a declared fixture is always required.
        object_fixtures = [p.get("name") for p in endpoint["path_parameters"] if not (fixtures or {}).get(p.get("name"))]
        add("security.object_level_authorization", "applicable", "Secured object addressed by path parameter",
            fixtures_=object_fixtures)
    else:
        add("security.object_level_authorization", "not_applicable", "No secured object path with documented denial")

    if authenticated and method in {"POST", "PUT", "PATCH"} and body.get("properties"):
        add("security.mass_assignment", "applicable", "Secured state-changing JSON object body",
            fixtures_=missing_paths)
    else:
        add("security.mass_assignment", "not_applicable", "No secured state-changing JSON object body")
    return decisions
