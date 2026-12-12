from datetime import datetime
from enum import StrEnum
from typing import Annotated, Any, Literal

from bson import ObjectId
from pydantic import BaseModel, ConfigDict, Field, GetCoreSchemaHandler, GetJsonSchemaHandler, field_validator, model_validator
from pydantic.json_schema import JsonSchemaValue
from pydantic_core import core_schema


class _ObjectIdPydanticAnnotation:
    @classmethod
    def __get_pydantic_core_schema__(
        cls,
        _source_type: Any,
        _handler: GetCoreSchemaHandler,
    ) -> core_schema.CoreSchema:
        def validate_from_str(input_value: Any) -> ObjectId:
            if isinstance(input_value, ObjectId):
                return input_value
            if isinstance(input_value, str):
                if ObjectId.is_valid(input_value):
                    return ObjectId(input_value)
                raise ValueError("Invalid ObjectId string")
            raise ValueError("Invalid ObjectId type")

        return core_schema.json_or_python_schema(
            json_schema=core_schema.str_schema(),
            python_schema=core_schema.with_info_plain_validator_function(lambda v, _: validate_from_str(v)),
            serialization=core_schema.plain_serializer_function_ser_schema(lambda x: str(x)),
        )

    @classmethod
    def __get_pydantic_json_schema__(
        cls, _core_schema: core_schema.CoreSchema, handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        return handler(core_schema.str_schema())


PyObjectId = Annotated[ObjectId, _ObjectIdPydanticAnnotation]


class UserBase(BaseModel):
    email: str
    full_name: str | None = None


class UserCreate(UserBase):
    password: str


class UserUpdate(BaseModel):
    full_name: str | None = None
    password: str | None = None


class UserInDB(UserBase):
    id: PyObjectId = Field(alias="_id")
    password_hash: str
    is_active: bool = True
    is_superuser: bool = False
    created_at: datetime = Field(default_factory=lambda: datetime.now())
    updated_at: datetime = Field(default_factory=lambda: datetime.now())
    last_login: datetime | None = None
    refresh_tokens: list[str] = Field(default_factory=list)

    model_config = ConfigDict(populate_by_name=True, arbitrary_types_allowed=True)


class TokenBlocklist(BaseModel):
    id: PyObjectId = Field(alias="_id")
    token_hash: str
    user_id: PyObjectId
    expires_at: datetime
    created_at: datetime = Field(default_factory=lambda: datetime.now())

    model_config = ConfigDict(populate_by_name=True, arbitrary_types_allowed=True)


class ProviderPreset(StrEnum):
    OPENROUTER = "openrouter"
    NIM = "nim"
    OPENAI_COMPATIBLE = "openai_compatible"
    OLLAMA = "ollama"
    LMSTUDIO = "lmstudio"
    LLAMACPP = "llamacpp"


class ModelCapabilities(BaseModel):
    json_mode: bool = True
    json_schema: bool = False
    tools: bool = False
    context_window: int = 8192
    is_local: bool = False


class ProviderProfileBase(BaseModel):
    name: str
    preset: ProviderPreset
    base_url: str
    model: str
    embedding_model: str | None = None
    api_key_encrypted: str | None = None
    capabilities: ModelCapabilities = Field(default_factory=ModelCapabilities)
    is_default: bool = False


class ProviderProfileCreate(ProviderProfileBase):
    api_key: str | None = None


class ProviderProfileUpdate(BaseModel):
    name: str | None = None
    base_url: str | None = None
    model: str | None = None
    embedding_model: str | None = None
    api_key: str | None = None
    capabilities: ModelCapabilities | None = None
    is_default: bool | None = None


class ProviderProfileInDB(ProviderProfileBase):
    id: PyObjectId = Field(alias="_id")
    user_id: PyObjectId
    has_key: bool = False
    created_at: datetime = Field(default_factory=lambda: datetime.now())
    updated_at: datetime = Field(default_factory=lambda: datetime.now())

    model_config = ConfigDict(populate_by_name=True, arbitrary_types_allowed=True)


class AuthConfig(BaseModel):
    type: str = "bearer"
    token_env_var: str | None = None
    token: str | None = Field(default=None, exclude=True, repr=False)


class APISpecBase(BaseModel):
    name: str
    source_type: str = "openapi"
    source_format: str = "yaml"
    raw_content: str = ""
    auth_config: AuthConfig | None = None


class APISpecCreate(APISpecBase):
    pass


class APISpecInDB(APISpecBase):
    id: PyObjectId = Field(alias="_id")
    user_id: PyObjectId
    raw_content: str = ""
    parsed_spec: dict | None = None
    spec_hash: str = ""
    endpoints_count: int = 0
    spec_version: str | None = None
    base_url: str | None = None
    status: str = "pending"
    parse_error: str | None = None
    created_at: datetime = Field(default_factory=lambda: datetime.now())
    updated_at: datetime = Field(default_factory=lambda: datetime.now())

    model_config = ConfigDict(populate_by_name=True, arbitrary_types_allowed=True)


class GenerationCache(BaseModel):
    id: PyObjectId = Field(default_factory=PyObjectId, alias="_id")
    spec_id: PyObjectId
    endpoint_id: str
    category: str
    subcategory: str = "all"
    prompt_version: str
    prompt_hash: str
    spec_hash: str
    test_cases: list[dict]
    tokens_used: int
    provider: str
    model: str
    created_at: datetime = Field(default_factory=lambda: datetime.now())

    model_config = ConfigDict(populate_by_name=True, arbitrary_types_allowed=True)


class Assertion(BaseModel):
    type: str
    path: str
    operator: str
    value: Any | None = None
    # contract | model_suggestion | user. ``None`` is a historical assertion.
    origin: str | None = None


class ExpectedResponse(BaseModel):
    """Scenario-specific expectations.

    ``status_code`` is the primary expected status kept for historical records and
    older clients. ``allowed_status_codes`` is authoritative: a response passes the
    status check when its code is one of these documented, scenario-appropriate codes.
    Response schemas are resolved from the normalized contract at execution time;
    ``response_schema`` is retained only for historical cases.
    """
    status_code: int
    allowed_status_codes: list[int] = Field(default_factory=list)
    response_contract_references: list[str] = Field(default_factory=list)
    scenario_intent: str | None = None
    response_schema: dict | None = None
    assertions: list[Assertion] = Field(default_factory=list)
    assertion_suggestions: list[Assertion] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _primary_status(cls, values):
        if isinstance(values, dict) and values.get("status_code") is None and values.get("allowed_status_codes"):
            values = {**values, "status_code": values["allowed_status_codes"][0]}
        return values

    @model_validator(mode="after")
    def _allowed_statuses(self):
        allowed = [code for code in dict.fromkeys(self.allowed_status_codes) if isinstance(code, int)]
        if self.status_code not in allowed:
            allowed.insert(0, self.status_code)
        self.allowed_status_codes = allowed
        return self

    def accepted_statuses(self) -> list[int]:
        return list(self.allowed_status_codes or [self.status_code])


class RequestTemplate(BaseModel):
    method: str
    path: str
    headers: dict[str, str] = Field(default_factory=dict)
    query_params: dict[str, Any] = Field(default_factory=dict)
    body: Any | None = None
    json_null: bool = False
    raw_body: str | None = None
    content_type: str | None = None


    def fingerprint_data(self):
        fields = self.model_dump()
        if not self.json_null:
            fields.pop("json_null", None)
        return fields


class TestCaseMetadata(BaseModel):
    __test__ = False
    owasp_category: str | None = None
    severity: str = "medium"
    generated_by: str = "unknown"
    generation_prompt_hash: str = ""
    tokens_used: int | None = None
    request_hash: str = ""
    rag_sources: list[dict] = Field(default_factory=list)
    depends_on: list[str] = Field(default_factory=list)
    # Ordering-only predecessors: wait for them to finish, whatever their outcome (used by cleanup steps).
    run_after: list[str] = Field(default_factory=list)
    extract: list[dict] = Field(default_factory=list)
    agent: str | None = None
    identity: Literal["primary", "secondary", "anonymous"] = "primary"
    fixture_confirmed: bool = False
    repairs_used: int = 0
    # V2.2 structured intent and provenance. Historical cases keep the defaults.
    scenario_intent: str | None = None
    negative_target: str | None = None
    target_location: str | None = None
    target_field: str | None = None
    intended_constraint_violation: str | None = None
    coverage_check_ids: list[str] = Field(default_factory=list)
    contract_reference: str | None = None
    required_fixtures: list[str] = Field(default_factory=list)
    evidence_requirements: list[str] = Field(default_factory=list)
    workflow_id: str | None = None
    generation: dict = Field(default_factory=dict)
    # V3.0 hybrid testing approach, safety classification, and coverage provenance.
    test_category: str | None = None
    test_subcategory: str | None = None
    testing_approach: Literal["contract", "exploratory", "hybrid"] = "contract"
    expectation_source: Literal["contract", "exploratory", "hybrid"] = "contract"
    safety_classification: Literal["read_only", "state_changing", "simulated_security", "restricted"] = "read_only"
    coverage_status: str | None = None


class TestCaseBase(BaseModel):
    __test__ = False
    spec_id: PyObjectId
    endpoint_id: str
    category: str
    session_id: str | None = None
    unit_id: str | None = None
    subcategory: str
    title: str
    description: str
    request: RequestTemplate
    expected: ExpectedResponse
    metadata: TestCaseMetadata
    # Snapshot at generation or edit time, not the authoritative suite approval.
    validation_status: Literal["valid", "invalid"] | None = None
    validation_errors: list[str] = Field(default_factory=list)


class TestCaseCreate(TestCaseBase):
    __test__ = False
    pass


class TestCaseInDB(TestCaseBase):
    __test__ = False
    id: PyObjectId = Field(alias="_id")
    created_at: datetime = Field(default_factory=lambda: datetime.now())

    @field_validator("created_at", mode="before")
    @classmethod
    def _default_missing_created_at(cls, value: Any) -> Any:
        # Documents written by an earlier bug stored created_at=None.
        return datetime.now() if value is None else value

    model_config = ConfigDict(populate_by_name=True, arbitrary_types_allowed=True)


class RunConfig(BaseModel):
    concurrency: int = 10
    timeout_seconds: float = 30.0
    retry_failed: int = 1
    categories: list[str] = Field(default_factory=lambda: ["functional", "edge", "malformed", "security"])
    base_url_override: str | None = None
    auth_override: AuthConfig | None = None
    auth_secondary: AuthConfig | None = None  # second identity for BOLA/BFLA
    spec_base_url: str | None = None
    spec_auth_config: AuthConfig | None = None
    rate_limit_rps: float | None = None
    # Phase 1 additions
    mode: Literal["local", "online"] = "local"
    intensity: Literal["safe", "standard", "aggressive"] = "standard"
    max_total_requests: int = 200
    owned_host_attestation: bool = False
    routing: dict | None = None  # LLMRouter config
    auth_secret_ref: str | None = None  # owner-scoped session holding encrypted auth material
    test_case_ids: list[str] | None = None  # immutable session/run scope
    session_id: str | None = None


class RunSummary(BaseModel):
    cancelled: int = 0
    inconclusive: int = 0
    attempt_records: int | None = None
    prepared_cases: int | None = None
    dispatched_cases: int | None = None
    responses_received: int | None = None
    pass_rate: float | None = None
    response_coverage: float | None = None
    dispatch_coverage: float | None = None
    assertion_pass_rate: float | None = None
    total: int = 0
    passed: int = 0
    failed: int = 0
    observed: int = 0
    errors: int = 0
    skipped: int = 0
    blocked: int = 0
    duration_seconds: float = 0.0


class ResultStorageIntegrity(BaseModel):
    """Durable reconciliation between dispatched work and test_results."""
    status: Literal["valid", "inconsistent", "partially_persisted", "failed"] = "valid"
    selected_count: int = 0
    executed_count: int = 0
    persisted_count: int = 0
    summary_count: int = 0
    last_error: str | None = None
    reconciled_at: datetime | None = None


class OwaspCoverageAssessment(BaseModel):
    """Evidence-backed OWASP API Security Top 10 coverage for one run."""
    id: str
    name: str
    assessment: Literal["assessed", "partially_assessed", "not_assessed", "blocked_by_execution_policy"]
    applicable_endpoints: list[str] = Field(default_factory=list)
    generated_test_cases: int = 0
    executed_test_cases: int = 0
    passed_checks: int = 0
    failed_checks: int = 0
    blocked_checks: int = 0
    not_assessed_reason: str | None = None
    evidence_result_ids: list[str] = Field(default_factory=list)


class TestRunBase(BaseModel):
    __test__ = False
    spec_id: PyObjectId
    name: str
    trigger: str = "manual"
    config: RunConfig
    # Captured by the session pipeline at creation; absent on older runs.
    approved_constraint_coverage: dict | None = None


class TestRunCreate(TestRunBase):
    __test__ = False
    pass


class TestRunInDB(TestRunBase):
    __test__ = False
    id: PyObjectId = Field(alias="_id")
    user_id: PyObjectId
    status: str = "pending"
    summary: RunSummary = Field(default_factory=RunSummary)
    result_integrity: ResultStorageIntegrity = Field(default_factory=ResultStorageIntegrity)
    owasp_coverage: list[OwaspCoverageAssessment] = Field(default_factory=list)
    started_at: datetime | None = None
    completed_at: datetime | None = None
    analysis_status: str | None = None
    evidence_review_status: str | None = None
    ai_analysis_status: str | None = None
    analysis_revision: str | None = None
    analysis_job_id: str | None = None
    analysis_total: int = 0
    analysis_completed: int = 0
    analysis_error_count: int = 0
    analysis_error: str | None = None
    analysis_started_at: datetime | None = None
    analysis_completed_at: datetime | None = None
    created_at: datetime = Field(default_factory=lambda: datetime.now())

    model_config = ConfigDict(populate_by_name=True, arbitrary_types_allowed=True)


class RequestSent(BaseModel):
    method: str
    url: str
    headers: dict[str, str]
    body: Any | None = None


class BodyEvidence(BaseModel):
    body_present: bool
    body_format: str = "none"
    body_content: Any = None
    body_size_bytes: int | None = None
    body_truncated: bool = False
    body_redacted: bool = False
    body_unavailable_reason: str | None = None


class PreparedRequest(RequestSent):
    serialized_body: str | None = None
    identity_reference: str
    query_params: dict[str, list[str]]
    content_type: str | None
    body_evidence: BodyEvidence


class ResponseReceived(BaseModel):
    body_evidence: BodyEvidence | None = None
    status_code: int
    headers: dict[str, str] = Field(default_factory=dict)
    body: Any | None = None
    body_truncated: bool = False
    body_hash: str | None = None
    duration_ms: int


class AssertionResult(BaseModel):
    assertion: Assertion
    result: bool
    outcome: Literal["passed", "failed", "not_evaluable", "invalid_definition"] | None = None
    name: str | None = None
    assertion_type: str | None = None
    path: str | None = None
    operator: str | None = None
    expected: Any | None = None
    actual: Any | None = None
    message: str | None = None
    evidence: Any | None = None


class LLMAnalysis(BaseModel):
    risk_level: str = "low"
    summary: str
    findings: list[dict] = Field(default_factory=list)
    recommendations: list[str] = Field(default_factory=list)
    false_positive_likelihood: float | None = None
    # Phase 4 additions
    verdict: str | None = None  # "real_bug", "test_bug", "spec_drift", "flaky", "environment", "ok"
    owasp_category: str | None = None
    rag_sources: list[dict] = Field(default_factory=list)


class TestResultBase(BaseModel):
    __test__ = False
    run_id: PyObjectId
    test_case_id: PyObjectId
    endpoint_id: str
    category: str
    status: str
    session_id: str | None = None
    request_sent: RequestSent | None = None  # Compatibility projection or historical record.
    response: ResponseReceived | None = None
    validated_contract: dict | None = None
    planned_request: dict | None = None
    prepared_request: PreparedRequest | None = None
    # ``dispatch_reserved`` is journaled before the request leaves the process;
    # ``outcome_unknown`` marks a reservation whose response was never persisted.
    dispatch_state: Literal["not_prepared", "prepared", "dispatch_reserved", "dispatch_attempted", "response_received",
                            "transport_error", "cancelled", "outcome_unknown"] | None = None
    dispatch_attempted: bool | None = None
    evidence_version: int = 1
    attempt_id: str | None = None
    journaled: bool = False
    started_at: datetime | None = None
    finished_at: datetime | None = None
    duration_ms: float | None = None

    @model_validator(mode="before")
    @classmethod
    def normalize_legacy(cls, values):
        if not isinstance(values, dict) or values.get("evidence_version", 1) != 1:
            return values
        data = dict(values)
        response = data.get("response")
        if isinstance(response, BaseModel):
            response = response.model_dump()
        if response and response.get("status_code"):
            data.update(dispatch_state="response_received", dispatch_attempted=True,
                        duration_ms=response.get("duration_ms"))
        else:
            data["response"] = None
        if data.get("_id") or data.get("id"):
            data["attempt_id"] = str(data.get("_id") or data["id"])
        return data

    assertions: list[AssertionResult] = Field(default_factory=list)
    error: str | None = None
    llm_analysis: LLMAnalysis | None = None
    retried: bool = False
    attempt: int = 1


class TestResultInDB(TestResultBase):
    __test__ = False
    id: PyObjectId = Field(alias="_id")
    created_at: datetime = Field(default_factory=lambda: datetime.now())

    model_config = ConfigDict(populate_by_name=True, arbitrary_types_allowed=True)


class ReportBase(BaseModel):
    version: str | None = None
    session_id: str | None = None
    analysis_revision: str | None = None
    json_path: str | None = None
    report_data_hash: str | None = None
    fixture_privacy_version: int | None = None
    formats_available: list[str] = Field(default_factory=list)
    generation_status: str | None = None
    generation_errors: dict[str, str] = Field(default_factory=dict)
    run_id: PyObjectId
    user_id: PyObjectId
    format: str = "html"


class ReportInDB(ReportBase):
    id: PyObjectId = Field(alias="_id")
    html_path: str | None = None
    pdf_path: str | None = None
    generated_at: datetime = Field(default_factory=lambda: datetime.now())
    file_size_bytes: int = 0

    model_config = ConfigDict(populate_by_name=True, arbitrary_types_allowed=True)
