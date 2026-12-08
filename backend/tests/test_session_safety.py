"""Focused integration tests using in-memory repositories and HTTPX MockTransport."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from bson import ObjectId
from fastapi import BackgroundTasks, HTTPException

from app.api.routes import sessions
from app.agents.suite_review import suite_hash
from app.db.models import AuthConfig, RunConfig, TestCaseInDB
from app.db.repositories import spec_repository, test_case_repository
from app.executor.engine import TestExecutor as HTTPExecutor
from app.executor.runner import RunContext
from app.executor.assertions import evaluate_assertions
from app.db.models import Assertion


def make_case(*, session_id=None, identity="primary"):
    return TestCaseInDB(
        _id=ObjectId(), spec_id=ObjectId(), endpoint_id="get_users", category="functional", subcategory="happy_path",
        title="List users", description="Exercise the documented request", session_id=session_id,
        request={"method": "GET", "path": "/users"}, expected={"status_code": 200},
        metadata={"generated_by": "deterministic", "generation_prompt_hash": "hash", "tokens_used": 0,
                  "request_hash": "hash", "identity": identity},
    )


class FakeSessions:
    def __init__(self, doc):
        self.doc = doc
        self.update = None

    async def find_one(self, query, *args):
        return self.doc if query.get("_id") == self.doc["_id"] and query.get("user_id") == self.doc["user_id"] else None

    async def update_one(self, query, update):
        self.update = update
        return SimpleNamespace(modified_count=1)


@pytest.mark.asyncio
async def test_approval_freezes_only_selected_cases(monkeypatch):
    session_id, user_id, spec_id = ObjectId(), ObjectId(), ObjectId()
    first, second = make_case(session_id=str(session_id)), make_case(session_id=str(session_id))
    doc = {"_id": session_id, "user_id": user_id, "spec_id": spec_id, "status": "waiting_approval",
           "waiting_reason": "suite_approval", "suite_version": 4, "intensity": "safe",
           "plan": {"endpoints": [{"endpoint_id": "get_users", "categories": ["functional"]}]}}
    collection = FakeSessions(doc)
    monkeypatch.setattr(sessions, "get_collection", lambda _: collection)
    monkeypatch.setattr(spec_repository, "get_by_id", AsyncMock(return_value=SimpleNamespace(parsed_spec={"paths": {"/users": {"get": {"responses": {"200": {}}}}}})))
    monkeypatch.setattr(test_case_repository, "list_by_session", AsyncMock(return_value=[first, second]))

    body = sessions.SuiteApproval(suite_version=4, test_case_ids=[str(first.id)])
    result = await sessions.approve_suite(str(session_id), body, BackgroundTasks(), user_id)

    fields = collection.update["$set"]
    assert result["count"] == 1
    assert fields["approved_test_case_ids"] == [str(first.id)]
    assert len(fields["approved_suite_snapshot"]) == 1
    restored = TestCaseInDB(**fields["approved_suite_snapshot"][0])
    expected = {**restored.model_dump(exclude={"id"}), "id": str(restored.id)}
    assert fields["approved_suite_hash"] == suite_hash([expected])
    first.request.path = "/changed"
    assert fields["approved_suite_snapshot"][0]["request"]["path"] == "/users"


@pytest.mark.asyncio
async def test_approval_rejects_stale_versions_and_out_of_plan_cases(monkeypatch):
    session_id, user_id, spec_id = ObjectId(), ObjectId(), ObjectId()
    case = make_case(session_id=str(session_id))
    doc = {"_id": session_id, "user_id": user_id, "spec_id": spec_id, "status": "waiting_approval",
           "waiting_reason": "suite_approval", "suite_version": 2, "intensity": "safe", "plan": {"endpoints": []}}
    monkeypatch.setattr(sessions, "get_collection", lambda _: FakeSessions(doc))
    monkeypatch.setattr(spec_repository, "get_by_id", AsyncMock(return_value=SimpleNamespace(parsed_spec={"paths": {"/users": {"get": {}}}})))
    monkeypatch.setattr(test_case_repository, "list_by_session", AsyncMock(return_value=[case]))
    with pytest.raises(HTTPException) as stale:
        await sessions.approve_suite(str(session_id), sessions.SuiteApproval(suite_version=1, test_case_ids=[str(case.id)]), BackgroundTasks(), user_id)
    assert stale.value.status_code == 409
    with pytest.raises(HTTPException) as invalid:
        await sessions.approve_suite(str(session_id), sessions.SuiteApproval(suite_version=2, test_case_ids=[str(case.id)]), BackgroundTasks(), user_id)
    assert invalid.value.status_code == 422


@pytest.mark.asyncio
@pytest.mark.parametrize("identity,expected_authorization", [("primary", "Bearer primary-secret"), ("anonymous", None)])
async def test_mocked_execution_uses_identity_and_redacts_evidence(identity, expected_authorization):
    requests = []
    def handler(request):
        requests.append(request)
        return httpx.Response(200, json={"access_token": "response-secret", "message": "primary-secret"})

    case = make_case(identity=identity)
    config = RunConfig(mode="local", base_url_override="http://127.0.0.1:8001", auth_override=AuthConfig(type="bearer", token="primary-secret"))
    executor = HTTPExecutor(max_retries=0)
    await executor.client.aclose()
    executor.client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        result = await executor.execute_test_case(case, RunContext(ObjectId(), config))
    finally:
        await executor.close()
    assert result.status == "passed"
    assert requests[0].headers.get("authorization") == expected_authorization
    assert "response-secret" not in str(result.model_dump())
    if identity == "primary":
        assert "primary-secret" not in str(result.model_dump())


@pytest.mark.asyncio
async def test_missing_secondary_identity_sends_no_request():
    calls = []
    executor = HTTPExecutor(max_retries=0)
    await executor.client.aclose()
    executor.client = httpx.AsyncClient(transport=httpx.MockTransport(lambda request: calls.append(request)))
    config = RunConfig(mode="local", base_url_override="http://127.0.0.1:8001", auth_override=AuthConfig(type="bearer", token="primary-secret"))
    try:
        result = await executor.execute_test_case(make_case(identity="secondary"), RunContext(ObjectId(), config))
    finally:
        await executor.close()
    assert result.status == "skipped"
    assert calls == []


@pytest.mark.asyncio
async def test_deterministic_generation_does_not_call_ai(monkeypatch):
    from app.config import Settings
    import app.generators.orchestrator as generation

    settings = Settings(_env_file=None, ai_enabled=False, rag_enabled=False)
    monkeypatch.setattr(generation, "get_settings", lambda: settings)
    monkeypatch.setattr(spec_repository, "get_by_id", AsyncMock(return_value=SimpleNamespace(parsed_spec={"paths": {
        "/users": {"get": {"responses": {"200": {"description": "OK"}}}}
    }})))
    generator = generation.GenerationOrchestrator()
    generator.generators["functional"].generate_for_endpoint = AsyncMock(side_effect=AssertionError("AI must not be called"))
    generator.enhancer.enhance = AsyncMock(side_effect=AssertionError("AI must not be called"))
    messages = []
    async def progress(category, status, message, metrics):
        messages.append(message)

    try:
        outcome = await generator.generate_for_spec(str(ObjectId()), str(ObjectId()), ["functional"], dry_run=True, progress_callback=progress)
    finally:
        await generator.close()
    assert outcome["done"] == 1 and outcome["failed"] == 0
    assert any("Generated 1 tests" in message for message in messages)
    generator.generators["functional"].generate_for_endpoint.assert_not_awaited()


@pytest.mark.asyncio
async def test_ai_failure_does_not_report_successful_generation(monkeypatch):
    from app.ai.providers.base import ProviderError, ProviderName
    from app.config import Settings
    import app.generators.orchestrator as generation

    settings = Settings(_env_file=None, ai_enabled=False, rag_enabled=False, ai_generation_strategy="comprehensive")
    settings.ai_enabled = True
    monkeypatch.setattr(generation, "get_settings", lambda: settings)
    monkeypatch.setattr(spec_repository, "get_by_id", AsyncMock(return_value=SimpleNamespace(parsed_spec={"paths": {"/items": {"get": {
        "parameters": [{"name": "limit", "in": "query", "required": True,
                        "schema": {"type": "integer", "minimum": 1, "maximum": 100}}],
        "responses": {"200": {"description": "OK"}, "400": {"description": "Invalid"}}}}}})))
    generator = generation.GenerationOrchestrator()
    generator.enhancer.enhance = AsyncMock(side_effect=ProviderError(ProviderName.NVIDIA_NIM, "timeout", "unavailable"))
    try:
        outcome = await generator.generate_for_spec(str(ObjectId()), str(ObjectId()), ["functional", "malformed"], dry_run=True)
    finally:
        await generator.close()
    # A failed enhancement is reported as degraded; it never marks the validated baseline unusable,
    # and it is never reported as a successful AI generation.
    generator.enhancer.enhance.assert_awaited()
    assert outcome["degraded"] == 1 and outcome["failed"] == 0 and outcome["metrics"]["ai_calls"] == 0
    assert "deterministic cases retained" in outcome["errors"][0]


@pytest.mark.asyncio
async def test_disabled_provider_endpoint_requires_auth_and_does_not_probe(monkeypatch):
    from app.api.deps import get_current_user_id
    from app.config import Settings
    from app.main import app
    import app.config as config_module

    settings = Settings(_env_file=None, ai_enabled=False)
    monkeypatch.setattr(config_module, "get_settings", lambda: settings)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/api/v1/providers/active")
        assert response.status_code == 401
        async def fake_user():
            return ObjectId()
        app.dependency_overrides[get_current_user_id] = fake_user
        try:
            response = await client.get("/api/v1/providers/active")
            assert response.status_code == 200
            assert response.json()["enabled"] is False
            assert response.json()["provider"] is None
            assert (await client.post("/api/v1/providers/active/test")).status_code == 409
        finally:
            app.dependency_overrides.pop(get_current_user_id, None)


def test_invalid_assertions_and_truncated_responses_are_inconclusive():
    invalid = Assertion(type="json_path", path="$.items[", operator="eq", value=1)
    result = evaluate_assertions([invalid], 200, {}, '{"items": [1]}')
    # A malformed JSONPath is a test-definition defect, never a target failure.
    assert result[0].outcome == "invalid_definition" and result[0].result is False


@pytest.mark.asyncio
async def test_pdf_failure_keeps_html_and_reports_format_availability(monkeypatch, tmp_path):
    from app.db.models import RunConfig, TestRunInDB
    from app.db.repositories import report_repository, result_repository, run_repository
    from app.reports.generator import ReportGenerator
    import app.db.mongo as mongo

    run = TestRunInDB(_id=ObjectId(), user_id=ObjectId(), spec_id=ObjectId(), name="Test <script>", config=RunConfig())
    monkeypatch.setattr(run_repository, "get_by_id", AsyncMock(return_value=run))
    monkeypatch.setattr(result_repository, "list_by_run", AsyncMock(return_value=[]))
    save = AsyncMock()
    monkeypatch.setattr(report_repository, "create", save)
    class Cursor:
        async def to_list(self, length):
            return [{"endpoint_id": "<img>", "category": "security", "verdict": "inconclusive", "recommendation": "review"}]
    monkeypatch.setattr(mongo, "get_collection", lambda name: SimpleNamespace(find=lambda query: Cursor()))
    generator = ReportGenerator()
    generator.reports_dir = tmp_path
    def fail_pdf(*args):
        raise RuntimeError("PDF unavailable")
    monkeypatch.setattr(generator, "_generate_pdf_sync", fail_pdf)
    async def inline_to_thread(fn, *args):
        return fn(*args)
    monkeypatch.setattr("app.reports.generator.asyncio.to_thread", inline_to_thread)

    formats = await generator.generate(run.id, run.user_id, "both")

    assert formats == {"html_available": True, "pdf_available": False}
    html = next(tmp_path.glob(f"assessment_{run.id}_*.html")).read_text()
    assert "&lt;script&gt;" in html and "&lt;img&gt;" in html
    assert save.await_args.kwargs["pdf_path"] is None
    schema = {"type": "object", "required": ["name"]}
    result = evaluate_assertions([], 200, {}, '{"name": "ok"}', response_schema=schema, response_truncated=True)
    assert result[0].outcome == "not_evaluable"
