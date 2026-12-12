"""Deterministic check catalogue: which checks apply to an endpoint, and what they need.

Supports both contract-based and safe exploratory testing strategies:
- Contract checks rely on documented schemas, bounds, and response codes.
- Exploratory checks provide bounded variations when contracts are incomplete
  (e.g. missing 400/422 responses or explicit numeric bounds) without inventing
  contract expectations.

Retrieved knowledge supplies rationale and supporting references; it never adds
or removes checks.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Literal

from app.generators.values import boundary_variants, synthesize

CATALOGUE_VERSION = "catalogue-v3.0"

ApplicabilityStatus = Literal[
    "applicable",
    "not_applicable",
    "requires_fixture",
    "requires_identity",
    "unsupported",
    "blocked_by_policy",
]
TestingApproach = Literal["contract", "exploratory", "hybrid"]
SafetyClassification = Literal["read_only", "state_changing", "simulated_security", "restricted"]

SUCCESS_RANGE = range(200, 300)
VALIDATION_CODES = (400, 422)
MAX_TARGETS = 2

_PAGINATION_NAMES = frozenset({"limit", "skip", "offset", "page", "per_page", "pagesize", "page_size", "_limit", "_page"})
_SENSITIVE_RESPONSE_HINTS = ("secret", "password", "token", "private", "api_key", "ssn")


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
    testing_approach: TestingApproach = "contract"
    simulated: bool = False


CHECKS: dict[str, CheckDefinition] = {check.check_id: check for check in (
    # ── Functional ──────────────────────────────────────────────────────
    CheckDefinition(
        "functional.documented_success", "functional", "happy_path", "Documented success response",
        "A 2xx response is documented", ("responses.2xx",), "primary",
        ("prepared request", "HTTP status in documented success codes"),
        "2xx success status codes expected response for valid requests",
        ai_capable=False, scenario_intents=("positive.documented_success",), testing_approach="contract",
    ),
    CheckDefinition(
        "functional.response_contract", "functional", "happy_path", "Response body matches contract",
        "A 2xx JSON response schema is documented", ("responses.2xx.content.application/json.schema",),
        "primary", ("complete JSON response body", "schema of the received documented status"),
        "response schema validation assertion patterns required properties types",
        ai_capable=False, scenario_intents=("positive.documented_success",), testing_approach="contract",
    ),
    CheckDefinition(
        "functional.enum_values", "functional", "enum_values", "Documented allowed values",
        "A parameter or body property documents two or more enum values", ("enum",), "primary",
        ("HTTP status in documented success codes",), "allowed values enum parameters valid input",
        scenario_intents=("positive.allowed_value",), testing_approach="contract",
    ),
    CheckDefinition(
        "functional.optional_parameters", "functional", "optional_params", "Optional parameters handling",
        "An endpoint accepts optional query or body parameters", ("parameters.optional",), "primary",
        ("prepared request with optional parameter", "HTTP status in documented success codes"),
        "optional query parameters optional request fields handling",
        scenario_intents=("positive.optional_parameter",), testing_approach="contract",
    ),
    CheckDefinition(
        "functional.pagination", "functional", "pagination", "Pagination parameters",
        "An endpoint exposes pagination query parameters", ("parameters.pagination",), "primary",
        ("prepared request with pagination values", "HTTP status in documented success codes"),
        "pagination limit offset page query parameters list endpoint",
        scenario_intents=("positive.pagination",), testing_approach="contract",
    ),
    CheckDefinition(
        "functional.not_found_resource", "functional", "not_found", "Documented resource not found",
        "A path-parameter endpoint documents 404 Not Found", ("responses.404",), "primary",
        ("prepared request with non-existent resource identifier", "HTTP status 404"),
        "404 not found missing resource path parameter",
        scenario_intents=("positive.not_found",), testing_approach="contract",
    ),

    # ── Edge ────────────────────────────────────────────────────────────
    CheckDefinition(
        "edge.numeric_boundary", "edge", "boundary_values", "Numeric boundaries",
        "A numeric input documents minimum or maximum", ("minimum", "maximum"), "primary",
        ("HTTP status matching the boundary side",), "boundary values minimum maximum off by one numeric",
        scenario_intents=("edge.boundary_valid", "negative.boundary_violation"), testing_approach="contract",
    ),
    CheckDefinition(
        "edge.string_boundary", "edge", "string_length", "String length boundaries",
        "A string input documents minLength or maxLength", ("minLength", "maxLength"), "primary",
        ("HTTP status matching the boundary side",), "string length boundary maxLength minLength empty string",
        scenario_intents=("edge.boundary_valid", "negative.boundary_violation"), testing_approach="contract",
    ),
    CheckDefinition(
        "edge.array_boundary", "edge", "array_size", "Array size boundaries",
        "An array input documents minItems or maxItems", ("minItems", "maxItems"), "primary",
        ("HTTP status matching the boundary side",), "array size limits minItems maxItems",
        scenario_intents=("edge.boundary_valid", "negative.boundary_violation"), testing_approach="contract",
    ),
    CheckDefinition(
        "edge.empty_string", "edge", "empty_string", "Empty string input handling",
        "A string input without minLength>0 or enum is accepted", ("type:string",), "primary",
        ("HTTP response observed for empty string input",),
        "empty string edge case validation blank input",
        scenario_intents=("edge.exploratory_empty_string",), testing_approach="exploratory",
    ),
    CheckDefinition(
        "edge.zero_negative_number", "edge", "numeric_precision", "Zero and negative numeric handling",
        "A numeric input lacks explicit minimum/maximum bounds", ("type:integer|number",), "primary",
        ("HTTP response observed for zero or negative input",),
        "zero negative integer boundary edge case pagination",
        scenario_intents=("edge.exploratory_numeric_zero", "edge.exploratory_numeric_negative"),
        testing_approach="exploratory",
    ),
    CheckDefinition(
        "edge.unicode_input", "edge", "unicode", "Unicode string handling",
        "A string input is present for exploratory boundary assessment", ("type:string",), "primary",
        ("HTTP response observed for valid UTF-8 unicode text",),
        "unicode utf8 string encoding edge case",
        scenario_intents=("edge.exploratory_unicode",), testing_approach="exploratory",
    ),
    CheckDefinition(
        "edge.pagination_boundary", "edge", "pagination", "Exploratory pagination boundaries",
        "A pagination parameter exists without explicit bounds", ("parameters.pagination",), "primary",
        ("HTTP response observed for representative small pagination bounds",),
        "pagination zero limit single item boundary",
        scenario_intents=("edge.exploratory_pagination",), testing_approach="exploratory",
    ),
    CheckDefinition(
        "edge.nullable_field", "edge", "nullable", "Documented nullable field",
        "A body property explicitly permits null", ("nullable",), "primary",
        ("HTTP status in documented success codes",),
        "nullable field null handling openapi",
        scenario_intents=("edge.nullable_valid",), testing_approach="contract",
    ),
    CheckDefinition(
        "edge.empty_object_body", "edge", "empty_object", "Empty JSON object body handling",
        "The operation accepts a JSON object body without required properties", ("requestBody.schema",), "primary",
        ("HTTP response observed for empty JSON object {}",),
        "empty json object body boundary edge case",
        scenario_intents=("edge.exploratory_empty_object",), testing_approach="exploratory",
    ),

    # ── Malformed ───────────────────────────────────────────────────────
    CheckDefinition(
        "malformed.missing_required", "malformed", "missing_required", "Missing required input",
        "A required parameter or body property is documented",
        ("required",), "primary",
        ("request omitted exactly one required input", "HTTP response observed"),
        "400 bad request 422 unprocessable entity missing required field validation error",
        scenario_intents=("negative.missing_required", "exploratory.missing_required"),
        testing_approach="hybrid",
    ),
    CheckDefinition(
        "malformed.type_validation", "malformed", "wrong_type", "Wrong input type",
        "A typed query or body input is documented",
        ("type",), "primary",
        ("request changed exactly one input type", "HTTP response observed"),
        "type mismatch invalid input 400 422 validation error response",
        scenario_intents=("negative.type_mismatch", "exploratory.type_mismatch"),
        testing_approach="hybrid",
    ),
    CheckDefinition(
        "malformed.path_type_validation", "malformed", "path_type", "Wrong path parameter type",
        "A typed path parameter (e.g. integer or boolean) is documented",
        ("path.type",), "primary",
        ("request sent invalid type in path parameter", "HTTP response observed"),
        "path parameter type mismatch integer validation 400 422",
        scenario_intents=("negative.path_type_mismatch", "exploratory.path_type_mismatch"),
        testing_approach="hybrid",
    ),
    CheckDefinition(
        "malformed.invalid_enum", "malformed", "invalid_enum", "Value outside allowed set",
        "An enum-constrained input is documented", ("enum",),
        "primary", ("request sent value outside documented enum", "HTTP response observed"),
        "invalid enum value validation 400 422 error",
        scenario_intents=("negative.invalid_enum", "exploratory.invalid_enum"),
        testing_approach="hybrid",
    ),
    CheckDefinition(
        "malformed.malformed_json", "malformed", "malformed_json", "Syntactically malformed JSON body",
        "The operation accepts an application/json request body", ("requestBody.application/json",), "primary",
        ("request sent raw syntactically invalid JSON", "HTTP response observed"),
        "malformed json syntax error 400 bad request parser",
        scenario_intents=("negative.malformed_json", "exploratory.malformed_json"),
        testing_approach="hybrid",
    ),
    CheckDefinition(
        "malformed.empty_body", "malformed", "empty_body", "Empty JSON request body",
        "The operation expects an application/json request body", ("requestBody.application/json",), "primary",
        ("request sent empty body with application/json content type", "HTTP response observed"),
        "empty request body missing json payload 400 422",
        scenario_intents=("negative.empty_body", "exploratory.empty_body"),
        testing_approach="hybrid",
    ),
    CheckDefinition(
        "malformed.null_non_nullable", "malformed", "null_body", "Explicit JSON null body",
        "The operation expects a non-nullable JSON object body", ("requestBody.application/json",), "primary",
        ("request sent literal JSON null body", "HTTP response observed"),
        "json null body validation 400 422",
        scenario_intents=("negative.null_body", "exploratory.null_body"),
        testing_approach="hybrid",
    ),
    CheckDefinition(
        "malformed.invalid_content_type", "malformed", "invalid_content_type", "Unsupported Content-Type header",
        "The operation expects application/json body", ("requestBody.content_type",), "primary",
        ("request sent text/plain content type", "HTTP response observed"),
        "415 unsupported media type invalid content type header",
        scenario_intents=("negative.invalid_content_type", "exploratory.invalid_content_type"),
        testing_approach="hybrid",
    ),
    CheckDefinition(
        "malformed.unexpected_properties", "malformed", "unexpected_properties", "Unexpected additional properties",
        "The operation accepts a JSON object body", ("requestBody.schema",), "primary",
        ("request included an undocumented property", "HTTP response observed"),
        "additionalProperties false unexpected field validation",
        scenario_intents=("negative.unexpected_property", "exploratory.unexpected_property"),
        testing_approach="hybrid",
    ),

    # ── Security (OWASP API Security Top 10 2023) ──────────────────────
    CheckDefinition(
        "security.object_level_authorization", "security", "bola", "Object-level authorization (API1)",
        "A secured operation addresses an object by path parameter",
        ("security", "path parameter"), "secondary",
        ("second identity", "object fixture owned by the primary identity", "HTTP status 403/404"),
        "API1 BOLA broken object level authorization other user's object id 403 404",
        owasp_category="API1:2023", scenario_intents=("security.cross_identity_access",),
        testing_approach="hybrid",
    ),
    CheckDefinition(
        "security.authentication_required", "security", "broken_auth", "Authentication enforced (API2)",
        "The operation requires authentication", ("security",),
        "anonymous", ("request sent without credentials", "HTTP status 401/403"),
        "API2 broken authentication missing token unauthenticated request 401",
        owasp_category="API2:2023", scenario_intents=("security.unauthenticated_access",),
        testing_approach="hybrid",
    ),
    CheckDefinition(
        "security.credential_lifecycle", "security", "broken_auth", "Credential & auth endpoint hardening (API2)",
        "The operation is an authentication or token endpoint", ("path.auth",),
        "anonymous", ("bounded invalid credential attempt", "HTTP response observed"),
        "API2 broken authentication brute force credential stuffing rate limit headers",
        owasp_category="API2:2023", scenario_intents=("security.auth_hardening",),
        testing_approach="exploratory",
    ),
    CheckDefinition(
        "security.mass_assignment", "security", "bopla", "Restricted object property assignment (API3)",
        "A secured state-changing operation accepts a JSON object body", ("requestBody.schema.properties",),
        "primary", ("request with one undocumented privileged property", "documented response", "manual review"),
        "API3 BOPLA mass assignment undocumented property role admin excessive data exposure",
        deterministic=False, owasp_category="API3:2023", scenario_intents=("security.mass_assignment",),
        testing_approach="hybrid",
    ),
    CheckDefinition(
        "security.excessive_data_exposure", "security", "bopla", "Excessive sensitive property exposure (API3)",
        "A secured user/account read operation returns object properties", ("security", "path.user"),
        "primary", ("authenticated read request", "response inspected for sensitive properties"),
        "API3 BOPLA excessive data exposure sensitive field secret password_hash",
        owasp_category="API3:2023", scenario_intents=("security.excessive_data_exposure",),
        testing_approach="exploratory",
    ),
    CheckDefinition(
        "security.resource_limit_pagination", "security", "resource_consumption", "Bounded pagination resource policy (API4)",
        "An endpoint exposes a numeric pagination limit parameter", ("parameters.pagination",),
        "primary", ("bounded high limit probe (e.g. 250)", "response size / count observed"),
        "API4 unrestricted resource consumption pagination limit cap max items",
        owasp_category="API4:2023", scenario_intents=("security.resource_limit",),
        testing_approach="exploratory",
    ),
    CheckDefinition(
        "security.function_level_authorization", "security", "bfla", "Function-level role authorization (API5)",
        "An administrative or privileged function path is secured", ("security", "path.admin"),
        "primary", ("non-admin primary identity request", "HTTP status 403 expected"),
        "API5 BFLA broken function level authorization admin endpoint regular user 403",
        owasp_category="API5:2023", scenario_intents=("security.function_level_auth",),
        testing_approach="hybrid",
    ),
    CheckDefinition(
        "security.business_flow_restriction", "security", "business_flow", "Sensitive business flow abuse policy (API6)",
        "An operation represents a checkout, coupon, order, or state workflow", ("path.business_flow",),
        "primary", ("abuse/negative-quantity or repeat coupon payload", "HTTP 400/409/422 expected"),
        "API6 unrestricted access sensitive business flows coupon stacking negative quantity idempotency",
        owasp_category="API6:2023", scenario_intents=("security.business_flow_abuse",),
        testing_approach="exploratory",
    ),
    CheckDefinition(
        "security.simulated_ssrf", "security", "ssrf", "Simulated SSRF URL handling (API7)",
        "An operation accepts a URL/callback/webhook input field", ("body.url",),
        "primary", ("benign internal loopback URL probe (target-isolated simulation)", "response observed"),
        "API7 SSRF server side request forgery internal localhost url validation",
        owasp_category="API7:2023", scenario_intents=("security.simulated_ssrf",),
        testing_approach="exploratory", simulated=True,
    ),
    CheckDefinition(
        "security.configuration_disclosure", "security", "misconfiguration", "Security configuration & debug disclosure (API8)",
        "An endpoint exposes diagnostics, debug, or configuration details", ("path.debug_or_config",),
        "anonymous", ("unauthenticated probe to diagnostic endpoint", "HTTP 401/403/404 or absence of stack trace"),
        "API8 security misconfiguration debug endpoint stack trace environment disclosure",
        owasp_category="API8:2023", scenario_intents=("security.misconfiguration_probe",),
        testing_approach="exploratory",
    ),
    CheckDefinition(
        "security.inventory_management", "security", "inventory", "Deprecated/legacy API inventory control (API9)",
        "An endpoint path indicates legacy or versioned API inventory (v1/legacy/deprecated)", ("path.versioned_inventory",),
        "anonymous", ("probe to legacy/versioned route", "auth/deprecation enforcement observed"),
        "API9 improper inventory management deprecated v1 endpoint shadow api",
        owasp_category="API9:2023", scenario_intents=("security.inventory_probe",),
        testing_approach="exploratory",
    ),
    CheckDefinition(
        "security.unsafe_upstream_consumption", "security", "unsafe_consumption", "Third-party/upstream response validation (API10)",
        "An operation integrates with an upstream/mock third-party service", ("path.integration",),
        "primary", ("anomalous upstream payload probe (simulated mock)", "strict schema/range validation expected"),
        "API10 unsafe consumption of APIs third party response validation mock",
        owasp_category="API10:2023", scenario_intents=("security.unsafe_consumption",),
        testing_approach="exploratory", simulated=True,
    ),
)}


def derive_safety_classification(method: str, check: CheckDefinition | None = None, *, blocked: bool = False) -> SafetyClassification:
    """Derive safety classification from trusted backend policy and HTTP method."""
    if blocked:
        return "restricted"
    if check is not None and check.simulated:
        return "simulated_security"
    if str(method).upper() in {"GET", "HEAD", "OPTIONS"}:
        return "read_only"
    return "state_changing"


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
    testing_approach: TestingApproach = "contract"
    expectation_source: TestingApproach = "contract"
    safety_classification: SafetyClassification = "read_only"
    owasp_category: str | None = None
    simulated: bool = False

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
    codes = sorted(int(code) for code in documented_codes(endpoint) if code.isdigit() and int(code) in SUCCESS_RANGE)
    if not codes and "DEFAULT" in documented_codes(endpoint):
        return [200]
    return codes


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


def accepts_json_body(endpoint: dict) -> bool:
    body = endpoint.get("request_body") or {}
    content = body.get("content") or {}
    return isinstance(content, dict) and "application/json" in content


def input_targets(endpoint: dict, *, include_path: bool = True) -> list[tuple[str, str, dict, bool]]:
    """``(location, name, schema, required)`` for path, query, header parameters and body properties."""
    targets: list[tuple[str, str, dict, bool]] = []
    for parameter in endpoint.get("parameters") or []:
        location = parameter.get("in")
        name = parameter.get("name")
        if not name:
            continue
        if location == "path" and include_path:
            targets.append(("path", name, parameter.get("schema") or {}, True))
        elif location in {"query", "header"} and name.casefold() not in {"authorization", "cookie", "x-api-key"}:
            targets.append((location, name, parameter.get("schema") or {}, bool(parameter.get("required"))))
    schema = body_schema(endpoint)
    required = set(schema.get("required") or [])
    nested: list[tuple[str, str, dict, bool]] = []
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


def evaluate_checks(
    endpoint: dict,
    *,
    categories: list[str],
    identities: dict[str, bool] | None = None,
    fixtures: dict[str, str] | None = None,
    intensity: str = "standard",
    workflow_fixtures: set[str] | None = None,
    testing_strategy: TestingApproach = "hybrid",
    mode: str = "local",
    owned_host_attestation: bool = False,
) -> list[CheckApplicability]:
    """Deterministically decide every catalogue check for one endpoint."""
    identities = identities or {"primary": False, "secondary": False, "anonymous": True}
    endpoint_id = endpoint["endpoint_id"]
    method = str(endpoint.get("method", "GET")).upper()
    path = str(endpoint.get("path", "/"))
    path_lower = path.lower()
    targets_all = input_targets(endpoint, include_path=True)
    non_path_targets = [t for t in targets_all if t[0] != "path"]
    path_targets = [t for t in targets_all if t[0] == "path"]
    successes = success_codes(endpoint)
    validations = validation_codes(endpoint)
    authenticated = requires_authentication(endpoint)
    missing_paths = [name for name in path_fixture_needs(endpoint, fixtures) if name not in (workflow_fixtures or set())]
    body = body_schema(endpoint)
    has_json_body = accepts_json_body(endpoint)
    body_required = bool((endpoint.get("request_body") or {}).get("required"))
    body_synthesis = synthesize(body, "body") if body_required and body else None
    baseline_fixtures = list(missing_paths) + (
        list(body_synthesis.fixtures or ["body"]) if body_synthesis is not None and not body_synthesis.ok else []
    )
    allow_exploratory = testing_strategy in {"exploratory", "hybrid"}
    decisions: list[CheckApplicability] = []

    def add(
        check_id: str,
        status: ApplicabilityStatus,
        reason: str,
        *,
        targets_: list[str] | None = None,
        fixtures_: list[str] | None = None,
        estimate: int = 1,
        approach: TestingApproach | None = None,
    ) -> None:
        check = CHECKS[check_id]
        chosen_approach = approach or check.testing_approach
        if chosen_approach == "hybrid":
            chosen_approach = "contract" if validations else "exploratory"
        if check.category not in categories and status != "not_applicable":
            status, reason = "not_applicable", f"Category {check.category} is not selected for this assessment"
        if status == "applicable" and intensity == "safe" and method not in {"GET", "HEAD", "OPTIONS"}:
            status, reason = "blocked_by_policy", "Safe intensity permits read-only requests only"
        if status == "applicable" and check.category == "security" and mode == "online" and not owned_host_attestation:
            status, reason = "blocked_by_policy", "Online security checks require explicit ownership attestation"
        if status == "applicable" and check.simulated and mode == "online" and not owned_host_attestation:
            status, reason = "blocked_by_policy", "Simulated security probes are restricted to authorized targets"
        identity = check.required_identity
        if status == "applicable" and identity == "secondary" and not identities.get("secondary"):
            status, reason = "requires_identity", "A secondary identity is required and is not configured"
        elif status == "applicable" and identity == "primary" and authenticated and not identities.get("primary"):
            status, reason = "requires_identity", "The operation requires authentication; no primary identity is configured"
        if status == "applicable" and fixtures_:
            status = "requires_fixture"
            reason = f"{reason}. Requires fixture values for: {', '.join(fixtures_)}"
        safety = derive_safety_classification(method, check, blocked=(status == "blocked_by_policy"))
        decisions.append(CheckApplicability(
            check_id=check_id,
            endpoint_id=endpoint_id,
            category=check.category,
            status=status,
            reason=reason,
            targets=targets_ or [],
            required_fixtures=list(fixtures_ or []),
            required_identity=identity,
            evidence_requirements=list(check.evidence_requirements),
            reference_topics=check.reference_topics,
            deterministic_capable=check.deterministic,
            ai_capable=check.ai_capable,
            estimated_cases=estimate if status == "applicable" else 0,
            testing_approach=chosen_approach,
            expectation_source="exploratory" if chosen_approach == "exploratory" else "contract",
            safety_classification=safety,
            owasp_category=check.owasp_category,
            simulated=check.simulated,
        ))

    # ── Functional ──────────────────────────────────────────────────────
    if successes:
        add("functional.documented_success", "applicable", f"Documents success status {', '.join(map(str, successes))}",
            fixtures_=baseline_fixtures, approach="contract")
    else:
        add("functional.documented_success", "not_applicable", "No 2xx response is documented")

    schema_codes = [code for code in successes if json_response_schema(endpoint, code) is not None]
    if schema_codes:
        add("functional.response_contract", "applicable", f"Documents a JSON schema for {', '.join(map(str, schema_codes))}",
            fixtures_=baseline_fixtures, estimate=0, approach="contract")
    else:
        add("functional.response_contract", "not_applicable", "No JSON success schema is documented")

    enum_targets = [name for _, name, schema, _ in non_path_targets if isinstance(schema.get("enum"), list) and len(schema["enum"]) > 1]
    if enum_targets and successes:
        add("functional.enum_values", "applicable", "Documents enumerated input values",
            targets_=enum_targets[:MAX_TARGETS], fixtures_=baseline_fixtures, estimate=min(2, len(enum_targets)), approach="contract")
    else:
        add("functional.enum_values", "not_applicable", "No enumerated input with a documented success response")

    optional_targets = [name for loc, name, _, required in non_path_targets if not required and loc in {"query", "body"}]
    if optional_targets and successes:
        add("functional.optional_parameters", "applicable", "Documents optional query or body inputs",
            targets_=optional_targets[:MAX_TARGETS], fixtures_=baseline_fixtures, estimate=1, approach="contract")
    else:
        add("functional.optional_parameters", "not_applicable", "No optional query or body parameters documented")

    pagination_targets = [name for loc, name, schema, _ in non_path_targets
                          if loc == "query" and name.casefold() in _PAGINATION_NAMES and schema.get("type") in {"integer", "number", None}]
    if pagination_targets and successes:
        add("functional.pagination", "applicable", "Exposes pagination query parameters",
            targets_=pagination_targets[:MAX_TARGETS], fixtures_=baseline_fixtures, estimate=1, approach="contract")
    else:
        add("functional.pagination", "not_applicable", "No pagination query parameters documented")

    if path_targets and 404 in documented_subset(endpoint, (404,)):
        add("functional.not_found_resource", "applicable", "Path endpoint documents 404 Not Found",
            targets_=[t[1] for t in path_targets[:1]], estimate=1, approach="contract")
    else:
        add("functional.not_found_resource", "not_applicable", "No path parameter with documented 404 response")

    # ── Edge ────────────────────────────────────────────────────────────
    for check_id, kinds in (("edge.numeric_boundary", {"integer", "number"}), ("edge.string_boundary", {"string"}),
                            ("edge.array_boundary", {"array"})):
        names = [name for _, name, schema, _ in non_path_targets if schema.get("type") in kinds and boundary_variants(schema, name)]
        if names and successes:
            add(check_id, "applicable", "Documents boundary constraints", targets_=names[:MAX_TARGETS],
                fixtures_=baseline_fixtures, estimate=2 * min(MAX_TARGETS, len(names)), approach="contract")
        else:
            add(check_id, "not_applicable", "No documented boundary constraint" if not names else "No documented success response")

    nullable_targets = [name for loc, name, schema, _ in non_path_targets if loc == "body" and schema.get("nullable") is True]
    if nullable_targets and successes:
        add("edge.nullable_field", "applicable", "Documents nullable body properties",
            targets_=nullable_targets[:1], fixtures_=baseline_fixtures, estimate=1, approach="contract")
    else:
        add("edge.nullable_field", "not_applicable", "No documented nullable body field")

    # Exploratory edge checks when contract bounds are incomplete
    string_exploratory = [name for loc, name, schema, _ in non_path_targets
                          if loc != "header" and schema.get("type") == "string" and not schema.get("enum")
                          and not schema.get("format") and (schema.get("minLength") or 0) == 0]
    if allow_exploratory and string_exploratory and successes:
        add("edge.empty_string", "applicable", "Exploratory empty string variation for string input",
            targets_=string_exploratory[:1], fixtures_=baseline_fixtures, estimate=1, approach="exploratory")
        add("edge.unicode_input", "applicable", "Exploratory UTF-8 unicode variation for string input",
            targets_=string_exploratory[:1], fixtures_=baseline_fixtures, estimate=1, approach="exploratory")
    else:
        add("edge.empty_string", "not_applicable", "Requires exploratory strategy and eligible string input")
        add("edge.unicode_input", "not_applicable", "Requires exploratory strategy and eligible string input")

    numeric_unbounded = [name for loc, name, schema, _ in non_path_targets
                         if loc != "header" and schema.get("type") in {"integer", "number"}
                         and "minimum" not in schema and "exclusiveMinimum" not in schema]
    if allow_exploratory and numeric_unbounded and successes:
        add("edge.zero_negative_number", "applicable", "Exploratory zero/negative variations for unbounded numeric input",
            targets_=numeric_unbounded[:1], fixtures_=baseline_fixtures, estimate=1, approach="exploratory")
    else:
        add("edge.zero_negative_number", "not_applicable", "No unbounded numeric input for exploratory testing")

    unbounded_pagination = [name for name in pagination_targets
                            if any(n == name and "minimum" not in s and "maximum" not in s for _, n, s, _ in non_path_targets)]
    if allow_exploratory and unbounded_pagination and successes:
        add("edge.pagination_boundary", "applicable", "Exploratory representative pagination values without explicit bounds",
            targets_=unbounded_pagination[:1], fixtures_=baseline_fixtures, estimate=1, approach="exploratory")
    else:
        add("edge.pagination_boundary", "not_applicable", "No unbounded pagination parameter")

    if allow_exploratory and has_json_body and method in {"POST", "PUT", "PATCH"} and not (body.get("required") or []) and successes:
        add("edge.empty_object_body", "applicable", "Exploratory empty JSON object body {} where no body fields are required",
            fixtures_=missing_paths, estimate=1, approach="exploratory")
    else:
        add("edge.empty_object_body", "not_applicable", "Requires exploratory JSON object body with no required properties")

    # ── Malformed ───────────────────────────────────────────────────────
    required_targets = [name for _, name, _, required in non_path_targets if required]
    if required_targets and (validations or allow_exploratory):
        add("malformed.missing_required", "applicable",
            f"Required inputs with documented {validations} responses" if validations else "Exploratory missing-required check (400/422 undocumented)",
            targets_=required_targets[:MAX_TARGETS], fixtures_=missing_paths, estimate=min(MAX_TARGETS, len(required_targets)),
            approach="contract" if validations else "exploratory")
    else:
        add("malformed.missing_required", "not_applicable",
            "No required input" if not required_targets else "No 400/422 validation response documented for contract-only strategy")

    typed_targets = [name for _, name, schema, _ in non_path_targets
                     if schema.get("type") in {"integer", "number", "boolean", "string", "array", "object"}]
    if typed_targets and (validations or allow_exploratory):
        add("malformed.type_validation", "applicable",
            "Typed inputs with documented validation responses" if validations else "Exploratory wrong-type check (400/422 undocumented)",
            targets_=typed_targets[:MAX_TARGETS], fixtures_=baseline_fixtures, estimate=min(MAX_TARGETS, len(typed_targets)),
            approach="contract" if validations else "exploratory")
    else:
        add("malformed.type_validation", "not_applicable",
            "No typed non-path input" if not typed_targets else "No 400/422 validation response documented")

    typed_path_targets = [name for _, name, schema, _ in path_targets if schema.get("type") in {"integer", "number", "boolean"}]
    if typed_path_targets and (validations or allow_exploratory):
        add("malformed.path_type_validation", "applicable",
            "Typed path parameters validated for type mismatch",
            targets_=typed_path_targets[:1], fixtures_=[], estimate=1,
            approach="contract" if validations else "exploratory")
    else:
        add("malformed.path_type_validation", "not_applicable", "No typed integer/number/boolean path parameter")

    if enum_targets and (validations or allow_exploratory):
        add("malformed.invalid_enum", "applicable",
            "Enumerated inputs tested with out-of-set value",
            targets_=enum_targets[:1], fixtures_=baseline_fixtures, estimate=1,
            approach="contract" if validations else "exploratory")
    else:
        add("malformed.invalid_enum", "not_applicable", "No enumerated input")

    if has_json_body and method in {"POST", "PUT", "PATCH"} and (validations or allow_exploratory):
        approach = "contract" if validations else "exploratory"
        add("malformed.malformed_json", "applicable", "Tests syntactically invalid JSON payload",
            fixtures_=missing_paths, estimate=1, approach=approach)
        add("malformed.empty_body", "applicable", "Tests empty body with application/json Content-Type",
            fixtures_=missing_paths, estimate=1, approach=approach)
        add("malformed.null_non_nullable", "applicable", "Tests explicit JSON null request body",
            fixtures_=missing_paths, estimate=1, approach=approach)
        add("malformed.invalid_content_type", "applicable", "Tests unsupported text/plain Content-Type",
            fixtures_=baseline_fixtures, estimate=1, approach=approach)
        if body.get("type") == "object" or "properties" in body:
            strict_additional = body.get("additionalProperties") is False
            add("malformed.unexpected_properties", "applicable",
                "Tests unexpected property against object schema",
                fixtures_=baseline_fixtures, estimate=1,
                approach="contract" if (strict_additional and validations) else "exploratory")
        else:
            add("malformed.unexpected_properties", "not_applicable", "Body schema is not a JSON object")
    else:
        for check_id in ("malformed.malformed_json", "malformed.empty_body", "malformed.null_non_nullable",
                         "malformed.invalid_content_type", "malformed.unexpected_properties"):
            add(check_id, "not_applicable", "Operation does not accept a state-changing JSON request body")

    # ── Security (OWASP API Top 10 2023) ────────────────────────────────
    auth_codes = documented_subset(endpoint, (401, 403))
    if authenticated and (auth_codes or allow_exploratory):
        add("security.authentication_required", "applicable",
            f"Requires authentication; documents {auth_codes}" if auth_codes else "Requires authentication (exploratory 401/403 check)",
            fixtures_=missing_paths, approach="contract" if auth_codes else "exploratory")
    else:
        add("security.authentication_required", "not_applicable",
            "Operation does not require authentication" if not authenticated else "No 401/403 response documented")

    if allow_exploratory and any(tok in path_lower for tok in ("/login", "/auth", "/token")) and method == "POST":
        add("security.credential_lifecycle", "applicable", "Authentication endpoint checked for credential error/hardening behavior",
            estimate=1, approach="exploratory")
    else:
        add("security.credential_lifecycle", "not_applicable", "Not an authentication lifecycle endpoint")

    denial = documented_subset(endpoint, (403, 404))
    if authenticated and endpoint.get("path_parameters") and (denial or allow_exploratory):
        object_fixtures = [p.get("name") for p in endpoint["path_parameters"] if not (fixtures or {}).get(p.get("name"))]
        add("security.object_level_authorization", "applicable", "Secured object addressed by path parameter",
            fixtures_=object_fixtures, approach="contract" if denial else "exploratory")
    else:
        add("security.object_level_authorization", "not_applicable", "No secured object path for BOLA verification")

    if authenticated and method in {"POST", "PUT", "PATCH"} and (body.get("properties") or (allow_exploratory and has_json_body)):
        add("security.mass_assignment", "applicable", "Secured state-changing JSON object body",
            fixtures_=missing_paths, approach="contract" if body.get("properties") else "exploratory")
    else:
        add("security.mass_assignment", "not_applicable", "No secured state-changing JSON object body")

    if allow_exploratory and authenticated and method == "GET" and any(tok in path_lower for tok in ("/user", "/account", "/profile")):
        add("security.excessive_data_exposure", "applicable", "Secured user/account GET response checked for sensitive property exposure",
            fixtures_=baseline_fixtures, estimate=1, approach="exploratory")
    else:
        add("security.excessive_data_exposure", "not_applicable", "Not a secured user/account profile read operation")

    if allow_exploratory and any(n.casefold() in {"limit", "per_page", "page_size", "pagesize"} for n in pagination_targets):
        add("security.resource_limit_pagination", "applicable", "Pagination limit parameter probed with bounded cap check",
            targets_=[n for n in pagination_targets if n.casefold() in {"limit", "per_page", "page_size", "pagesize"}][:1],
            fixtures_=baseline_fixtures, estimate=1, approach="exploratory")
    else:
        add("security.resource_limit_pagination", "not_applicable", "No bounded pagination limit parameter")

    if authenticated and any(tok in path_lower for tok in ("/admin", "/internal", "/manage")):
        add("security.function_level_authorization", "applicable", "Privileged/admin function checked for non-admin role enforcement",
            fixtures_=baseline_fixtures, estimate=1, approach="contract" if 403 in documented_subset(endpoint, (403,)) else "exploratory")
    else:
        add("security.function_level_authorization", "not_applicable", "Not an administrative or privileged function path")

    if allow_exploratory and method in {"POST", "PUT", "PATCH"} and any(tok in path_lower for tok in ("/checkout", "/coupon", "/order", "/payment", "/transfer")):
        add("security.business_flow_restriction", "applicable", "Sensitive business workflow checked for abuse/validation policy",
            fixtures_=baseline_fixtures, estimate=1, approach="exploratory")
    else:
        add("security.business_flow_restriction", "not_applicable", "Not a sensitive business workflow endpoint")

    url_props = [name for loc, name, _, _ in non_path_targets if loc == "body" and any(h in name.casefold() for h in ("url", "uri", "callback", "webhook", "fetch"))]
    if allow_exploratory and has_json_body and (url_props or "/fetch" in path_lower or "/webhook" in path_lower):
        add("security.simulated_ssrf", "applicable", "URL-accepting endpoint probed with target-isolated SSRF simulation",
            targets_=url_props[:1] or ["url"], fixtures_=baseline_fixtures, estimate=1, approach="exploratory")
    else:
        add("security.simulated_ssrf", "not_applicable", "No URL/callback input for SSRF simulation")

    if allow_exploratory and method == "GET" and any(tok in path_lower for tok in ("/debug", "/config", "/env", "/actuator", "/trace")):
        add("security.configuration_disclosure", "applicable", "Diagnostic/debug endpoint checked for internal configuration exposure",
            fixtures_=baseline_fixtures, estimate=1, approach="exploratory")
    else:
        add("security.configuration_disclosure", "not_applicable", "Not a diagnostic or configuration endpoint")

    if allow_exploratory and any(tok in path_lower for tok in ("/v1/", "/legacy/", "/deprecated/")):
        add("security.inventory_management", "applicable", "Legacy/versioned inventory route checked for auth and deprecation controls",
            fixtures_=baseline_fixtures, estimate=1, approach="exploratory")
    else:
        add("security.inventory_management", "not_applicable", "Not a legacy or deprecated inventory route")

    if allow_exploratory and any(tok in path_lower for tok in ("/integration", "/shipping-quote", "/upstream", "/external", "/proxy")):
        add("security.unsafe_upstream_consumption", "applicable", "Upstream/third-party integration checked for strict response validation",
            fixtures_=baseline_fixtures, estimate=1, approach="exploratory")
    else:
        add("security.unsafe_upstream_consumption", "not_applicable", "Not an upstream integration endpoint")

    return decisions
