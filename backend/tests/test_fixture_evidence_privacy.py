"""Fixture values stay private in persisted evidence and AI prompts."""
import json
from types import SimpleNamespace

import httpx
import mongomock_motor
import pytest
from bson import ObjectId

from app.db.models import RunConfig, TestCaseInDB
from app.executor.engine import TestExecutor as Executor
from app.executor.runner import RunContext
from app.executor.workflows import run_workflow_cases


def make_case(path="/items", *, method="POST", body=None, query=None, extract=None, depends=None):
    return TestCaseInDB(_id=ObjectId(), spec_id=ObjectId(), endpoint_id="fixture", category="functional",
        subcategory="test", title="Fixture case", description="Verify fixture", request={"method": method,
        "path": path, "body": body, "query_params": query or {}}, expected={"status_code": 200},
        metadata={"generated_by": "manual", "generation_prompt_hash": "fixture", "tokens_used": None,
                  "request_hash": str(ObjectId()), "extract": extract or [], "depends_on": depends or []})


@pytest.mark.asyncio
async def test_fixture_redaction_covers_request_response_and_numeric_body_without_changing_dispatch():
    sent = []
    def handler(request):
        sent.append(request)
        return httpx.Response(200, json={"opaque": [7654321, {"name": "private-fixture"}], "flag": True})

    context = RunContext(ObjectId(), RunConfig(base_url_override="http://127.0.0.1:8001"))
    context.known_fixtures = {"1", "7654321", "private-fixture"}
    case = make_case("/items/1", body={"opaque": [7654321, "private-fixture"], "flag": True},
                     query={"id": "1", "ref": "7654321"})
    executor = Executor(transport=httpx.MockTransport(handler))
    try:
        result = await executor.execute_test_case(case, context)
    finally:
        await executor.close()
    assert str(sent[0].url).startswith("http://127.0.0.1:8001/items/1")
    assert json.loads(sent[0].content)["opaque"] == [7654321, "private-fixture"]
    evidence = result.model_dump_json()
    assert "7654321" not in evidence and "private-fixture" not in evidence
    assert result.prepared_request.url.startswith("http://127.0.0.1:8001/items/")
    assert result.prepared_request.query_params["id"] == ["[REDACTED]"]
    assert result.response.body_evidence.body_content["opaque"][0] == "[REDACTED]"
    assert result.response.body_evidence.body_content["flag"] is True


def test_fixture_redaction_masks_embedded_escaped_values_and_colliding_keys():
    from app.safety.redaction import redact_fixtures, redact_fixture_url

    assert "private data" not in redact_fixtures("opaque=private%20data", ["private data"])
    assert redact_fixtures("opaque=private%2525252520data", ["private data"]) == "[REDACTED]"
    assert "7654321" not in redact_fixtures(r'opaque=\u0037\u0036\u0035\u0034\u0033\u0032\u0031', ["7654321"])
    assert redact_fixtures("opaque=1, other=21", ["1"]) == "opaque=[REDACTED], other=21"
    assert redact_fixtures({"private-one": "a", "private-two": "b"}, ["private-one", "private-two"]) == "[REDACTED]"
    safe_url = redact_fixture_url("http://127.0.0.1:8001/items/1?x=1&other=21#id=1", ["1"])
    assert safe_url.startswith("http://127.0.0.1:8001/items/") and "other=21" in safe_url
    assert "/items/1" not in safe_url and "x=1" not in safe_url and "#id=1" not in safe_url


@pytest.mark.asyncio
async def test_raw_and_text_body_fixture_redaction_preserves_request_bytes():
    sent = []
    def handler(request):
        sent.append(request.content.decode())
        return httpx.Response(200, text="return id=1; reference=private%20data")
    context = RunContext(ObjectId(), RunConfig(base_url_override="http://127.0.0.1:8001"))
    context.known_fixtures = {"1", "private data"}
    case = make_case("/items", body=None)
    case.request.raw_body = "id=1&reference=private%20data"
    case.request.content_type = "text/plain"
    executor = Executor(transport=httpx.MockTransport(handler))
    try:
        result = await executor.execute_test_case(case, context)
    finally:
        await executor.close()
    assert sent == ["id=1&reference=private%20data"]
    evidence = result.model_dump_json()
    assert "private%20data" not in evidence and "private data" not in evidence
    assert "id=1" not in evidence
    assert result.response.body_evidence.body_redacted


@pytest.mark.asyncio
async def test_sensitive_workflow_variable_is_resolved_in_memory_without_persisting_value():
    producer = make_case("/create", extract=[{"name": "item_id", "path": "$.id"}])
    child = make_case("/items/{{item_id}}", method="GET", depends=[str(producer.id)])
    context = RunContext(ObjectId(), RunConfig(base_url_override="http://127.0.0.1:8001"))
    context.known_fixtures.add("fixture-private-42")
    sent, saved = [], []
    def handler(request):
        sent.append(str(request.url))
        return httpx.Response(200, json={"id": "fixture-private-42"})
    executor = Executor(transport=httpx.MockTransport(handler))
    async def execute(case):
        return await executor.execute_test_case(case, context)
    async def persist(result):
        saved.append(result.model_dump_json())
        return True
    async def cancelled():
        return False
    try:
        await run_workflow_cases(cases=[producer, child], scheduled_ids={str(producer.id), str(child.id)},
            existing=[], budget_skipped_ids=set(), context=context, execute=execute, persist=persist,
            cancelled=cancelled, concurrency=1)
    finally:
        await executor.close()
    assert any(url.endswith("/items/fixture-private-42") for url in sent)
    assert all("fixture-private-42" not in item for item in saved)
    assert context.workflow_extractions == {}


@pytest.mark.asyncio
async def test_resume_does_not_replay_producer_or_dispatch_child_when_variable_was_redacted():
    from app.db.models import TestResultInDB

    producer = make_case("/create", extract=[{"name": "item_id", "path": "$.id"}])
    child = make_case("/items/{{item_id}}", method="GET", depends=[str(producer.id)])
    prior = TestResultInDB(_id=ObjectId(), run_id=ObjectId(), test_case_id=producer.id,
        endpoint_id=producer.endpoint_id, category="functional", status="passed",
        response={"status_code": 200, "body": '{"id":"[REDACTED]"}', "duration_ms": 1})
    context = RunContext(ObjectId(), RunConfig(base_url_override="http://127.0.0.1:8001"))
    dispatched, saved = [], []
    async def execute(case):
        dispatched.append(case.id)
        raise AssertionError("Neither producer nor blocked child should dispatch")
    async def persist(result):
        saved.append(result)
        return True
    async def cancelled():
        return False
    await run_workflow_cases(cases=[producer, child], scheduled_ids={str(child.id)}, existing=[prior],
        budget_skipped_ids=set(), context=context, execute=execute, persist=persist,
        cancelled=cancelled, concurrency=1)
    assert not dispatched and len(saved) == 1 and saved[0].status == "skipped"


@pytest.mark.asyncio
async def test_generic_test_case_list_and_detail_mask_only_owner_session_fixtures(monkeypatch):
    from fastapi import HTTPException
    from app.api.routes import test_cases as route
    from app.db import mongo
    from app.db.repositories.test_cases import TestCaseRepository

    db = mongomock_motor.AsyncMongoMockClient()["case_fixture_privacy"]
    monkeypatch.setattr(mongo, "_db", db)
    repo = TestCaseRepository()
    repo._collection = db.test_cases
    monkeypatch.setattr(route, "test_case_repository", repo)
    from unittest.mock import AsyncMock
    monkeypatch.setattr(route.spec_repository, "get_by_id", AsyncMock(return_value=SimpleNamespace()))
    spec_id, owner, session_id = ObjectId(), ObjectId(), ObjectId()
    await db.api_specs.insert_one({"_id": spec_id, "user_id": owner})
    await db.sessions.insert_one({"_id": session_id, "user_id": owner, "spec_id": spec_id,
                                  "path_fixtures": {"opaque": "private-fixture", "id": "7654321"}})
    case = make_case("/items/private-fixture", body={"other": 7654321}, query={"ref": "private-fixture"})
    case.spec_id, case.session_id = spec_id, str(session_id)
    case.title = "Example private-fixture"
    await db.test_cases.insert_one({**case.model_dump(by_alias=True), "_id": case.id, "spec_id": spec_id})
    listing = await route.list_test_cases(str(spec_id), owner, endpoint_id=None, category=None, session_id=None,
                                         generation_scope=None, generation_source=None, page=1, page_size=50)
    assert len(listing.test_cases) == 1
    assert "private-fixture" not in listing.model_dump_json() and "7654321" not in listing.model_dump_json()
    detail = await route.get_test_case(str(spec_id), str(case.id), owner)
    assert "private-fixture" not in detail.model_dump_json() and "7654321" not in detail.model_dump_json()
    await db.sessions.update_one({"_id": session_id}, {"$set": {"user_id": ObjectId()}})
    listing = await route.list_test_cases(str(spec_id), owner, endpoint_id=None, category=None, session_id=None,
                                         generation_scope=None, generation_source=None, page=1, page_size=50)
    assert listing.test_cases == [] and listing.unreadable_records_on_page == 1
    with pytest.raises(HTTPException) as denied:
        await route.get_test_case(str(spec_id), str(case.id), owner)
    assert denied.value.status_code == 404


@pytest.mark.asyncio
async def test_grouped_explanation_scrubs_owner_fixtures_and_rejects_foreign_session(monkeypatch):
    from app.ai.providers.base import GenerationResponse, ProviderName
    from app.analyzer import explanations
    from app.config import Settings
    from app.db import mongo

    db = mongomock_motor.AsyncMongoMockClient()["fixture_privacy"]
    monkeypatch.setattr(mongo, "_db", db)
    owner, session_id, run_id = ObjectId(), ObjectId(), ObjectId()
    await db.sessions.insert_one({"_id": session_id, "user_id": owner,
                                  "path_fixtures": {"opaque": "private-fixture", "number": "7654321"}})
    await db.assessment_findings.insert_one({"run_id": str(run_id), "user_id": str(owner), "finding_id": "finding-a",
        "description": "value private-fixture", "title": "example 7654321", "interpretation": "review_required",
        "rag_sources": [{"id": "ref-a", "text": "example private-fixture and 7654321"}]})
    settings = Settings(_env_file=None, ai_enabled=False)
    settings.ai_enabled = settings.ai_triage_enabled = True
    monkeypatch.setattr(explanations, "get_settings", lambda: settings)
    calls = []
    class FakeAI:
        async def generate(self, request, validator=None):
            calls.append(request.prompt)
            payload = {"explanations": [{"finding_id": "finding-a", "plain_language": "private-fixture"}]}
            response = GenerationResponse(content=json.dumps(payload), provider=ProviderName.NVIDIA_NIM,
                model="mock", tokens_used=1, latency_ms=0, raw_response={})
            return response, validator(response)
        async def close(self):
            pass
    monkeypatch.setattr(explanations, "create_orchestrator", lambda **kwargs: FakeAI())
    run = SimpleNamespace(id=run_id, config=SimpleNamespace(session_id=str(session_id)))
    result = await explanations.explain_findings(run, owner, db.assessment_findings)
    assert result["calls"] == 1 and "private-fixture" not in calls[0] and "7654321" not in calls[0]
    saved = await db.assessment_findings.find_one({"finding_id": "finding-a"})
    assert saved["ai_explanation"]["plain_language"] == "[REDACTED]"
    await db.assessment_findings.update_one({"finding_id": "finding-a"}, {"$unset": {"ai_explanation": ""}})
    await db.sessions.update_one({"_id": session_id}, {"$set": {"user_id": ObjectId()}})
    denied = await explanations.explain_findings(run, owner, db.assessment_findings)
    assert denied["error"] == "fixture_context_unavailable" and len(calls) == 1
