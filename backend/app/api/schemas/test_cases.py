from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class AssertionSchema(BaseModel):
    type: str
    path: str
    operator: str
    value: Any | None = None


class ExpectedResponseSchema(BaseModel):
    status_code: int
    allowed_status_codes: list[int] = Field(default_factory=list)
    response_contract_references: list[str] = Field(default_factory=list)
    scenario_intent: str | None = None
    assertion_suggestions: list[AssertionSchema] = Field(default_factory=list)
    response_schema: dict | None = None
    assertions: list[AssertionSchema] = []


class RequestTemplateSchema(BaseModel):
    model_config = ConfigDict(extra="forbid")
    method: str
    path: str
    headers: dict[str, str] = {}
    query_params: dict[str, Any] = {}
    body: Any | None = None
    json_null: bool = False
    raw_body: str | None = None
    content_type: str | None = None


class TestCaseMetadataSchema(BaseModel):
    __test__ = False
    owasp_category: str | None = None
    severity: str = "medium"
    generated_by: str = "unknown"
    generation_prompt_hash: str = ""
    tokens_used: int | None = None
    request_hash: str = ""
    identity: Literal["primary", "secondary", "anonymous"] = "primary"
    fixture_confirmed: bool = False
    depends_on: list[str] = Field(default_factory=list)
    extract: list[dict] = Field(default_factory=list)
    rag_sources: list[dict] = Field(default_factory=list)
    scenario_intent: str | None = None
    negative_target: str | None = None
    coverage_check_ids: list[str] = Field(default_factory=list)
    contract_reference: str | None = None
    required_fixtures: list[str] = Field(default_factory=list)
    evidence_requirements: list[str] = Field(default_factory=list)
    workflow_id: str | None = None
    run_after: list[str] = Field(default_factory=list)
    generation: dict = Field(default_factory=dict)
    test_category: str | None = None
    test_subcategory: str | None = None
    testing_approach: Literal["contract", "exploratory", "hybrid"] = "contract"
    expectation_source: Literal["contract", "exploratory", "hybrid"] = "contract"
    safety_classification: Literal["read_only", "state_changing", "simulated_security", "restricted"] = "read_only"
    coverage_status: str | None = None


class ExtractionRuleSchema(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=64)
    path: str = Field(min_length=3, max_length=256)


class WorkflowMetadataUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    identity: Literal["primary", "secondary", "anonymous"] | None = None
    fixture_confirmed: bool | None = None
    depends_on: list[str] | None = Field(default=None, max_length=50)
    extract: list[ExtractionRuleSchema] | None = Field(default=None, max_length=10)


class TestCaseGenerateRequest(BaseModel):
    __test__ = False
    model_config = ConfigDict(extra="forbid")
    categories: list[str] | None = None
    prompt_version: str = "v2"
    dry_run: bool = False


class TestCaseResponse(BaseModel):
    __test__ = False
    id: str
    spec_id: str
    session_id: str | None = None
    unit_id: str | None = None
    generation_scope: str = "template"
    endpoint_id: str
    category: str
    subcategory: str
    title: str
    description: str
    request: RequestTemplateSchema
    expected: ExpectedResponseSchema
    metadata: TestCaseMetadataSchema
    created_at: datetime
    validation_status: Literal["valid", "invalid"] | None = None
    validation_errors: list[str] = Field(default_factory=list)
    required_fixtures: list[str] = Field(default_factory=list)
    approval_status: str | None = None


class TestCaseUpdateRequest(BaseModel):
    __test__ = False
    model_config = ConfigDict(extra="forbid")
    title: str | None = None
    description: str | None = None
    request: RequestTemplateSchema | None = None
    expected: ExpectedResponseSchema | None = None
    metadata: WorkflowMetadataUpdate | None = None


class TestCaseListResponse(BaseModel):
    __test__ = False
    test_cases: list[TestCaseResponse]
    total: int
    page: int
    page_size: int
    generation_status: str | None = None
    generation_error: str | None = None
    generation_job_id: str | None = None
    generation_summary: dict | None = None
    unreadable_records_on_page: int = 0
