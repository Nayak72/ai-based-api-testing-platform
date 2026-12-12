"""Dependency-light regression checks; no database, network, or AI required."""
import importlib.util
from pathlib import Path
import sys
import types
import asyncio

import pytest


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


BACKEND = Path(__file__).resolve().parents[1]
common = load_module("contract_common", BACKEND / "app/parsers/common.py")
evaluation = load_module("evaluation", BACKEND / "eval/run_eval.py")
review = load_module("suite_review", BACKEND / "app/agents/suite_review.py")
redaction = load_module("evidence_redaction", BACKEND / "app/safety/redaction.py")


def test_endpoint_normalization_merges_overrides_and_inherits_security():
    spec = {
        "security": [{"bearer": []}],
        "paths": {"/users/{id}": {
            "parameters": [
                {"name": "id", "in": "path", "required": True, "schema": {"type": "string"}},
                {"name": "q", "in": "query", "required": False},
            ],
            "get": {"parameters": [{"name": "q", "in": "query", "required": True}],
                    "responses": {"200": {"description": "ok"}}},
            "post": {"security": [], "requestBody": {"required": True, "content": {
                "application/json": {"schema": {"type": "object", "required": ["name"]}}}},
                     "responses": {"201": {"description": "created"}}},
        }},
    }
    get, post = common.extract_endpoints(spec)
    assert get["endpoint_id"] == "get_users_{id}"
    assert get["path_parameters"][0]["name"] == "id"
    assert get["query_parameters"][0]["required"] is True
    assert get["security_requirements"] == [{"bearer": []}]
    assert get["responses"] == {"200": {"description": "ok"}}
    assert post["security_requirements"] == []
    assert post["request_schema"]["required"] == ["name"]
    assert post["is_state_changing"] is True


def test_endpoint_id_collisions_fail_instead_of_merging_operations():
    spec = {"paths": {"/a/b": {"get": {}}, "/a_b": {"get": {}}}}
    with pytest.raises(ValueError, match="collision"):
        common.extract_endpoints(spec)


def test_url_redaction_masks_userinfo_and_handles_malformed_authorities():
    from app.safety.redaction import redact_url

    url = redact_url("http://user:private-value@localhost/items?token=other-secret")
    assert "private-value" not in url and "other-secret" not in url
    assert "localhost/items" in url
    assert redact_url("http://user:secret@[invalid") == "[invalid URL]"


def test_evaluation_scores_unique_confirmed_security_findings_only():
    ground_truth = [{"id": "one"}, {"id": "two"}]
    findings = [
        {"category": "security", "confirmation_status": "confirmed", "finding_id": "one"},
        {"category": "security", "confirmation_status": "confirmed", "finding_id": "one"},
        {"category": "security", "confirmation_status": "confirmed", "finding_id": "extra"},
        {"category": "security", "confirmation_status": "suspected", "finding_id": "two"},
        {"category": "functional", "confirmation_status": "confirmed", "finding_id": "two"},
        {"status": "failed", "category": "security", "finding_id": "two"},
    ]
    score = evaluation.score_results(findings, ground_truth)
    assert score["matched_confirmed"] == ["one"]
    assert score["unmatched_confirmed"] == ["extra"]
    assert score["unmatched_ground_truth"] == ["two"]
    assert score["suspected"] == ["two"]
    assert score["true_positives"] is score["false_positives"] is score["false_negatives"] is None
    assert score["precision"] is score["recall"] is score["f1"] is None
    assert score["scope_verified"] is False


def test_evaluation_undefined_precision_and_real_ground_truth():
    score = evaluation.score_results([], evaluation.load_ground_truth())
    assert len(score["unmatched_ground_truth"]) == 12
    assert score["false_negatives"] is None
    assert score["precision"] is None
    assert score["recall"] is None
    assert score["f1"] is None


def test_suite_validation_blocks_out_of_scope_requests_and_secret_fields():
    endpoint = {"method": "GET", "path": "/users/{id}", "parameters": [], "responses": {"200": {}}}
    case = {"id": "one", "endpoint_id": "users", "category": "functional",
            "metadata": {"generated_by": "ai"}, "request": {"method": "GET", "path": "/users/1", "headers": {}, "query_params": {}},
            "expected": {"status_code": 200, "assertions": []}}
    assert review.validate_case(case, endpoint, "safe") == []
    for bad_path in ("https://example.com/users/1", "/users/../admin", "/users/%252e%252e", "//other/users/1"):
        modified = {**case, "request": {**case["request"], "path": bad_path}}
        assert review.validate_case(modified, endpoint, "safe")
    modified = {**case, "request": {**case["request"], "headers": {"Host": "evil.test"}, "query_params": {"token": "secret"}}}
    assert review.validate_case(modified, endpoint, "safe")
    assert review.redact_sensitive(modified)["request"]["query_params"]["token"] == "[REDACTED]"


def test_suite_hash_tracks_requests_and_expectations_and_plan_scope():
    case = {"id": "1", "endpoint_id": "ep", "category": "functional", "request": {"method": "GET", "path": "/a"}, "expected": {"status_code": 200}, "metadata": {}}
    plan = {"endpoints": [{"endpoint_id": "ep", "categories": ["functional"]}]}
    assert review.within_plan(case, plan)
    assert not review.within_plan({**case, "category": "security"}, plan)
    changed = {**case, "expected": {"status_code": 201}}
    assert review.suite_hash([case]) != review.suite_hash([changed])
    second = {**changed, "id": "2"}
    assert review.suite_hash([case, second]) == review.suite_hash([second, case])


def test_safe_intensity_and_missing_path_fixture_are_not_eligible():
    endpoint = {"method": "POST", "path": "/users/{id}", "parameters": [{"name": "id", "in": "path", "required": True, "schema": {"type": "integer"}}]}
    case = {"request": {"method": "POST", "path": "/users/1"}, "metadata": {"generated_by": "deterministic"}, "expected": {"status_code": 200}}
    errors = review.validate_case(case, endpoint, "safe")
    assert any("fixture" in error for error in errors)
    assert any("read-only" in error for error in errors)


def test_validation_checks_contract_and_identity_without_blocking_explicit_negative_case():
    endpoint = {"method": "GET", "path": "/users", "security_requirements": [{"bearer": []}],
                "responses": {"200": {"description": "ok"}, "400": {"description": "bad"}},
                "parameters": [{"name": "limit", "in": "query", "required": True,
                                "schema": {"type": "integer", "minimum": 1, "maximum": 10}}]}
    case = {"category": "functional", "title": "List users", "description": "Documented request",
            "metadata": {"identity": "primary"}, "request": {"method": "GET", "path": "/users", "query_params": {"limit": 5}},
            "expected": {"status_code": 200, "assertions": []}}
    assert review.validate_case(case, endpoint, "safe", {"primary": True}) == []
    errors = review.validate_case(case, endpoint, "safe", {"primary": False})
    assert any("credentials" in error for error in errors)
    bad = {**case, "request": {**case["request"], "query_params": {"limit": 999}}}
    assert any("maximum" in error for error in review.validate_case(bad, endpoint, "safe", {"primary": True}))
    negative = {**bad, "category": "malformed", "title": "Limit above maximum", "description": "Reject invalid limit", "expected": {"status_code": 400}}
    assert review.validate_case(negative, endpoint, "safe", {"primary": True}) == []
    unrelated = {**negative, "request": {**negative["request"], "query_params": {"limit": 999, "other": "x"}}}
    assert len(review.validate_case(unrelated, endpoint, "safe", {"primary": True})) == 2


def test_validation_checks_request_body_and_documented_status():
    endpoint = {"method": "POST", "path": "/items", "responses": {"201": {"description": "created"}},
                "request_body": {"required": True, "content": {"application/json": {}}},
                "request_schema": {"type": "object", "required": ["name"], "properties": {"name": {"type": "string", "minLength": 2}}, "additionalProperties": False}}
    case = {"category": "functional", "metadata": {"identity": "primary"}, "request": {"method": "POST", "path": "/items", "body": {"name": "x", "role": "admin"}}, "expected": {"status_code": 200}}
    errors = review.validate_case(case, endpoint, "standard")
    assert any("status" in error for error in errors)
    assert any("minLength" in error for error in errors)
    assert any("role" in error for error in errors)


@pytest.mark.parametrize("schema,value", [
    ({"type": "string", "const": "allowed"}, "other"),
    ({"type": "array", "uniqueItems": True}, [1, 1]),
    ({"type": "object", "maxProperties": 0}, {"field": 1}),
    ({"type": "array", "items": False}, [1]),
    ({"type": "object", "additionalProperties": {"type": "integer"}}, {"extra": "invalid"}),
])
def test_request_schema_unsupported_or_nested_constraints_fail_closed(schema, value):
    assert review._schema_errors(value, schema, "body")


def test_header_presence_assertion_is_allowed_for_review():
    endpoint = {"method": "GET", "path": "/items", "parameters": [], "responses": {"200": {}}}
    case = {"category": "functional", "metadata": {}, "request": {"method": "GET", "path": "/items"},
            "expected": {"status_code": 200, "assertions": [{"type": "header", "path": "X-Trace", "operator": "exists"}]}}
    assert review.validate_case(case, endpoint, "safe") == []


def test_evidence_redaction_masks_fields_and_known_tokens():
    data = '{"access_token": "abc", "nested": {"password": "xyz"}, "message": "bearer abc"}'
    result = redaction.redact_text(data, ["abc"])
    assert "abc" not in result and "xyz" not in result
    assert "[REDACTED]" in result
    url = redaction.redact_url("http://localhost/api?token=abc&foo=xyz", ["xyz"])
    assert "abc" not in url and "xyz" not in url


def test_provider_settings_validate_only_enabled_routes(monkeypatch):
    # Settings security validation only constructs Fernet for production. This
    # small shim keeps these config-only tests runnable without crypto packages.
    crypto = types.ModuleType("cryptography")
    fernet = types.ModuleType("cryptography.fernet")
    fernet.Fernet = object
    monkeypatch.setitem(sys.modules, "cryptography", crypto)
    monkeypatch.setitem(sys.modules, "cryptography.fernet", fernet)
    config = load_module("isolated_provider_config", BACKEND / "app/config.py")
    settings = config.Settings(_env_file=None, ai_enabled=False)
    assert settings.ai_snapshot()["provider"] is None
    settings = config.Settings(_env_file=None, ai_enabled=True, ai_provider="nim", nim_api_key="key", nim_default_model="model", ai_fallback_provider="openrouter", ai_enable_fallback=False)
    assert settings.ai_snapshot()["fallback_provider"] is None
    with pytest.raises(ValueError, match="conflicts"):
        config.Settings(_env_file=None, ai_provider="nim", ai_primary_provider="ollama", ai_enabled=False)
    with pytest.raises(ValueError, match="requires"):
        config.Settings(_env_file=None, ai_enabled=True, ai_provider="nim", nim_api_key="key", nim_default_model="model", ai_fallback_provider="openrouter", ai_enable_fallback=True)


def test_gateway_retry_isolation_without_provider_or_network(monkeypatch):
    logger = types.SimpleNamespace(warning=lambda *a, **k: None, info=lambda *a, **k: None)
    structlog = types.ModuleType("structlog")
    structlog.get_logger = lambda: logger
    monkeypatch.setitem(sys.modules, "structlog", structlog)
    base = load_module("isolated_provider_base", BACKEND / "app/ai/providers/base.py")
    monkeypatch.setitem(sys.modules, "app.ai.providers.base", base)
    nim = types.ModuleType("app.ai.providers.nim")
    nim.NIMProvider = object
    router = types.ModuleType("app.ai.providers.openrouter")
    router.OpenRouterProvider = object
    monkeypatch.setitem(sys.modules, "app.ai.providers.nim", nim)
    monkeypatch.setitem(sys.modules, "app.ai.providers.openrouter", router)
    config = types.ModuleType("app.config")
    config.get_settings = lambda: types.SimpleNamespace(provider_circuit_failures=3, provider_circuit_cooldown_seconds=30)
    monkeypatch.setitem(sys.modules, "app.config", config)
    gateway = load_module("isolated_gateway", BACKEND / "app/ai/orchestrator.py")

    class FakeProvider:
        def __init__(self, name, failures):
            self.name, self.failures, self.requests = name, failures, []
            self.default_model = f"{name.value}-model"
        async def generate(self, request):
            self.requests.append(request)
            if self.failures:
                raise base.ProviderError(self.name, self.failures.pop(0), "failure")
            return base.GenerationResponse(content="{}", provider=self.name, model=request.model or self.default_model,
                                           tokens_used=1, latency_ms=1, raw_response={})

    primary = FakeProvider(base.ProviderName.NVIDIA_NIM, ["unsupported_response_format", "config_error"])
    fallback = FakeProvider(base.ProviderName.OPENROUTER, [])
    original = base.GenerationRequest(prompt="example", model="nim-model", response_format="json_object")
    response = asyncio.run(gateway.AIOrchestrator(primary, fallback, max_retries_per_provider=1).generate(original))
    assert response.provider == base.ProviderName.OPENROUTER
    assert primary.requests[0].response_format == "json_object"
    assert primary.requests[1].response_format == "text"
    assert fallback.requests[0].response_format == "json_object"
    assert fallback.requests[0].model == "openrouter-model"
    assert original.model == "nim-model" and original.response_format == "json_object"
