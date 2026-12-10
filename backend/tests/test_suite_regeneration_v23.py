"""Regeneration is scoped, never executes a target, and requires fresh approval."""
from types import SimpleNamespace
from unittest.mock import AsyncMock
import asyncio

import pytest
from bson import ObjectId
from fastapi import BackgroundTasks, HTTPException

mongomock_motor = pytest.importorskip("mongomock_motor")


@pytest.mark.asyncio
async def test_regeneration_claims_editable_suite_and_rejects_stale_or_executed(monkeypatch):
    import app.parsers
    from app.api.routes.sessions import SuiteRegeneration, regenerate_suite
    from app.db import mongo
    from app.db.repositories import spec_repository

    db = mongomock_motor.AsyncMongoMockClient()["regeneration"]
    monkeypatch.setattr(mongo, "_db", db)
    user, session, spec_id = ObjectId(), ObjectId(), ObjectId()
    doc = {"_id": session, "user_id": user, "spec_id": spec_id, "status": "waiting_approval",
           "waiting_reason": "suite_approval", "suite_version": 2, "suite_approved": False,
           "plan": {"endpoints": [{"endpoint_id": "get_a", "categories": ["functional"]}]}}
    await db.sessions.insert_one(doc)
    monkeypatch.setattr(spec_repository, "get_by_id", AsyncMock(return_value=SimpleNamespace(parsed_spec={"paths": {}})))
    monkeypatch.setattr(app.parsers, "extract_endpoints", lambda _: [{"endpoint_id": "get_a"}])
    body = SuiteRegeneration(suite_version=2, endpoint_id="get_a", category="functional", authorize=True, bypass_cache=False)
    tasks = BackgroundTasks()
    response = await regenerate_suite(str(session), body, tasks, user)
    assert response == {"status": "regenerating", "suite_version": 3}
    current = await db.sessions.find_one({"_id": session})
    assert current["status"] == "running" and current["suite_approved"] is False
    assert current["suite_regeneration"]["bypass_cache"] is False
    assert len(tasks.tasks) == 1
    assert tasks.tasks[0].kwargs["selected_endpoint_id"] == "get_a"
    assert tasks.tasks[0].kwargs["regeneration_category"] == "functional"
    assert tasks.tasks[0].kwargs["force_regenerate"] is False
    with pytest.raises(HTTPException) as stale:
        await regenerate_suite(str(session), body, BackgroundTasks(), user)
    assert stale.value.status_code == 409
    await db.sessions.update_one({"_id": session}, {"$set": {"status": "waiting_approval", "waiting_reason": "suite_approval",
                                                             "suite_version": 2, "run_id": ObjectId()}})
    with pytest.raises(HTTPException) as executed:
        await regenerate_suite(str(session), body, BackgroundTasks(), user)
    assert executed.value.status_code == 409


@pytest.mark.asyncio
async def test_selected_endpoint_only_and_rejects_unplanned_category(monkeypatch):
    from app.config import Settings
    from app.generators import orchestrator as module
    from app.db.repositories import spec_repository

    settings = Settings(_env_file=None, ai_enabled=False, rag_enabled=False)
    monkeypatch.setattr(module, "get_settings", lambda: settings)
    monkeypatch.setattr(spec_repository, "get_by_id", AsyncMock(return_value=SimpleNamespace(parsed_spec={"paths": {}})))
    orchestrator = module.GenerationOrchestrator()
    context = SimpleNamespace(normalized_endpoints={"get_a": {"endpoint_id": "get_a"}, "get_b": {"endpoint_id": "get_b"}},
                              approved_scope={"get_a": ["functional"], "get_b": ["edge"]},
                              validation_context=lambda: object(), resource_relationships=[])
    calls = []

    async def unit(**kwargs):
        calls.append(kwargs)
        return {"status": "done", "endpoint_id": kwargs["endpoint"]["endpoint_id"], "category": module.ENDPOINT_UNIT,
                "ai_calls": 0, "generated_cases": 0}

    monkeypatch.setattr(orchestrator, "_endpoint_unit", unit)
    await orchestrator.generate_for_spec(str(ObjectId()), str(ObjectId()), [], dry_run=True, context=context,
                                         selected_endpoint_id="get_a", regeneration_category="functional")
    assert len(calls) == 1 and calls[0]["endpoint"]["endpoint_id"] == "get_a"
    assert calls[0]["regeneration_category"] == "functional"
    with pytest.raises(ValueError, match="outside the approved plan"):
        await orchestrator.generate_for_spec(str(ObjectId()), str(ObjectId()), [], dry_run=True, context=context,
                                             selected_endpoint_id="get_a", regeneration_category="edge")
    await orchestrator.close()


@pytest.mark.asyncio
async def test_legacy_run_without_session_run_id_blocks_regeneration(monkeypatch):
    import app.parsers
    from app.api.routes.sessions import SuiteRegeneration, regenerate_suite
    from app.db import mongo
    from app.db.repositories import spec_repository

    db = mongomock_motor.AsyncMongoMockClient()["legacy_regeneration"]
    monkeypatch.setattr(mongo, "_db", db)
    user, session, spec_id = ObjectId(), ObjectId(), ObjectId()
    await db.sessions.insert_one({"_id": session, "user_id": user, "spec_id": spec_id,
        "status": "waiting_approval", "waiting_reason": "suite_approval", "suite_version": 1,
        "plan": {"endpoints": [{"endpoint_id": "get_a", "categories": ["functional"]}]}})
    await db.test_runs.insert_one({"user_id": user, "config": {"session_id": str(session)}, "status": "completed"})
    monkeypatch.setattr(spec_repository, "get_by_id", AsyncMock(return_value=SimpleNamespace(parsed_spec={"paths": {}})))
    monkeypatch.setattr(app.parsers, "extract_endpoints", lambda _: [{"endpoint_id": "get_a"}])
    body = SuiteRegeneration(suite_version=1, endpoint_id="get_a", category="functional", authorize=True)
    tasks = BackgroundTasks()
    with pytest.raises(HTTPException) as denied:
        await regenerate_suite(str(session), body, tasks, user)
    assert denied.value.status_code == 409
    assert not tasks.tasks
    assert (await db.sessions.find_one({"_id": session}))["suite_version"] == 1


@pytest.mark.asyncio
async def test_competing_regeneration_requests_cannot_both_claim_suite(monkeypatch):
    import app.parsers
    from app.api.routes.sessions import SuiteRegeneration, regenerate_suite
    from app.db import mongo
    from app.db.repositories import spec_repository

    db = mongomock_motor.AsyncMongoMockClient()["racing_regeneration"]
    monkeypatch.setattr(mongo, "_db", db)
    user, session, spec_id = ObjectId(), ObjectId(), ObjectId()
    await db.sessions.insert_one({"_id": session, "user_id": user, "spec_id": spec_id,
        "status": "waiting_approval", "waiting_reason": "suite_approval", "suite_version": 1,
        "plan": {"endpoints": [{"endpoint_id": "get_a", "categories": ["functional"]}]}})
    monkeypatch.setattr(spec_repository, "get_by_id", AsyncMock(return_value=SimpleNamespace(parsed_spec={"paths": {}})))
    monkeypatch.setattr(app.parsers, "extract_endpoints", lambda _: [{"endpoint_id": "get_a"}])
    body = SuiteRegeneration(suite_version=1, endpoint_id="get_a", category="functional", authorize=True)
    first, second = BackgroundTasks(), BackgroundTasks()
    results = await asyncio.gather(regenerate_suite(str(session), body, first, user),
                                   regenerate_suite(str(session), body, second, user), return_exceptions=True)
    assert sum(isinstance(result, HTTPException) and result.status_code == 409 for result in results) == 1
    assert len(first.tasks) + len(second.tasks) == 1
    assert (await db.sessions.find_one({"_id": session}))["suite_version"] == 2


@pytest.mark.asyncio
async def test_security_regeneration_requires_plan_scope_and_online_ownership(monkeypatch):
    import app.parsers
    from app.api.routes.sessions import SuiteRegeneration, regenerate_suite
    from app.db import mongo
    from app.db.repositories import spec_repository
    from app.agents.pipeline import PipelineRunner

    db = mongomock_motor.AsyncMongoMockClient()["security_regeneration"]
    monkeypatch.setattr(mongo, "_db", db)
    user, session, spec_id = ObjectId(), ObjectId(), ObjectId()
    await db.sessions.insert_one({"_id": session, "user_id": user, "spec_id": spec_id, "mode": "online",
        "status": "waiting_approval", "waiting_reason": "suite_approval", "suite_version": 1,
        "suite_approved": False, "owned_host_attestation": False,
        "plan": {"endpoints": [{"endpoint_id": "get_a", "categories": ["functional", "security"]}]}})
    monkeypatch.setattr(spec_repository, "get_by_id", AsyncMock(return_value=SimpleNamespace(parsed_spec={"paths": {}})))
    monkeypatch.setattr(app.parsers, "extract_endpoints", lambda _: [{"endpoint_id": "get_a"}])
    worker = AsyncMock()
    monkeypatch.setattr(PipelineRunner, "run", worker)
    body = SuiteRegeneration(suite_version=1, endpoint_id="get_a", category="security", authorize=True)
    with pytest.raises(HTTPException) as denied:
        await regenerate_suite(str(session), body, BackgroundTasks(), user)
    assert denied.value.status_code == 403
    await db.sessions.update_one({"_id": session}, {"$set": {"owned_host_attestation": True,
        "plan.endpoints": [{"endpoint_id": "get_a", "categories": ["functional"]}]}})
    with pytest.raises(HTTPException) as unplanned:
        await regenerate_suite(str(session), body, BackgroundTasks(), user)
    assert unplanned.value.status_code == 422
    await db.sessions.update_one({"_id": session}, {"$set": {"plan.endpoints": [{"endpoint_id": "get_a", "categories": ["security"]}]}})
    tasks = BackgroundTasks()
    response = await regenerate_suite(str(session), body, tasks, user)
    assert response["suite_version"] == 2 and len(tasks.tasks) == 1
    assert tasks.tasks[0].kwargs["regeneration_category"] == "security"
    assert tasks.tasks[0].args[1] == "generate"
    worker.assert_not_awaited()
    current = await db.sessions.find_one({"_id": session})
    assert current["suite_approved"] is False and "run_id" not in current


@pytest.mark.asyncio
async def test_regeneration_keeps_edited_baseline_and_unrelated_coverage(monkeypatch):
    from app.config import Settings
    from app.db import mongo
    from app.db.models import TestCaseCreate, TestCaseInDB
    from app.db.repositories import test_case_repository
    from app.generators import orchestrator as module
    from app.generators.catalogue import CheckApplicability

    db = mongomock_motor.AsyncMongoMockClient()["preserve"]
    monkeypatch.setattr(mongo, "_db", db)
    settings = Settings(_env_file=None, ai_enabled=False, rag_enabled=False)
    monkeypatch.setattr(module, "get_settings", lambda: settings)
    orchestrator = module.GenerationOrchestrator()
    spec_id, unit_id, session = ObjectId(), ObjectId(), str(ObjectId())
    original_coverage = {"check_id": "edge.example", "endpoint_id": "get_a", "category": "edge"}
    await db.generation_units.insert_one({"_id": unit_id, "session_id": session, "spec_id": spec_id,
        "endpoint_id": "get_a", "category": module.ENDPOINT_UNIT, "subcategory": "all", "status": "done",
        "coverage": [original_coverage], "attempts": 1})
    common = dict(spec_id=spec_id, session_id=session, unit_id=str(unit_id), endpoint_id="get_a",
        category="functional", subcategory="happy_path", description="fixture", request={"method": "GET", "path": "/a"},
        expected={"status_code": 200}, metadata={"generated_by": "deterministic", "generation_prompt_hash": "x",
        "tokens_used": None, "request_hash": "same", "coverage_check_ids": ["functional.documented_success"]})
    existing = TestCaseInDB(**common, _id=ObjectId(), title="User-edited title")
    generated = TestCaseCreate(**common, title="Generated title")
    monkeypatch.setattr(test_case_repository, "list_by_session", AsyncMock(return_value=[existing]))
    monkeypatch.setattr(test_case_repository, "bulk_upsert", AsyncMock())
    monkeypatch.setattr(orchestrator.deterministic, "generate_for_checks",
                        lambda **kwargs: SimpleNamespace(cases=[generated], notes=[]))
    check = CheckApplicability(check_id="functional.documented_success", endpoint_id="get_a", category="functional",
                               status="applicable", reason="", evidence_requirements=[])
    context = SimpleNamespace(checks_for=lambda _: [check], declared_fixtures={})
    result = await orchestrator._endpoint_unit(endpoint={"endpoint_id": "get_a"}, context=context,
        validation=SimpleNamespace(validate=lambda _: []), spec_obj_id=spec_id, session_id=session, user_id="owner",
        dry_run=False, only_failed=False, cancel_token=None, semaphore=asyncio.Semaphore(1), report=AsyncMock(),
        force_regenerate=False, knowledge_version=None, regeneration_category="functional")
    assert result["status"] == "done"
    test_case_repository.bulk_upsert.assert_not_awaited()
    assert existing.title == "User-edited title"
    unit = await db.generation_units.find_one({"_id": unit_id})
    assert original_coverage in unit["coverage"]
    assert unit["attempts"] == 2
    await orchestrator.close()
