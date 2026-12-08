"""Opt-in isolated remote MongoDB generation/listing integration.

Set COE_REMOTE_DB_CHECK=1 and configure MONGODB_URI in backend/.env. A fresh
randomly named database is dropped in cleanup. No target API requests are sent.
"""
import os

import httpx
import pytest
from bson import ObjectId
from motor.motor_asyncio import AsyncIOMotorClient


@pytest.mark.asyncio
@pytest.mark.skipif(os.getenv("COE_REMOTE_DB_CHECK") != "1", reason="opt-in isolated remote MongoDB required")
async def test_remote_generation_persists_and_lists_cases(monkeypatch, tmp_path):
    import app.config as config
    import app.generators.base as generator_base
    import app.generators.orchestrator as generation
    import app.ai.orchestrator as gateway
    from app.api.deps import get_current_user_id
    from app.api.routes import test_cases as route
    from app.config import Settings
    from app.db import mongo
    from app.db.repositories import spec_repository, test_case_repository
    from app.main import app

    configured = config.get_settings()
    client = AsyncIOMotorClient(configured.mongodb_uri, serverSelectionTimeoutMS=5000)
    name = "coe_test_" + str(ObjectId())
    db = client[name]
    user_id, spec_id = ObjectId(), ObjectId()
    settings = Settings(_env_file=None, ai_enabled=False, rag_enabled=False, mongodb_db=name, reports_dir=str(tmp_path))
    monkeypatch.setattr(mongo, "_db", db)
    monkeypatch.setattr(spec_repository, "_collection", db.api_specs)
    monkeypatch.setattr(test_case_repository, "_collection", db.test_cases)
    for module in (config, generator_base, generation, gateway, route):
        monkeypatch.setattr(module, "get_settings", lambda: settings)

    async def owner():
        return user_id

    app.dependency_overrides[get_current_user_id] = owner
    spec = {"openapi": "3.0.3", "info": {"title": "Controlled fixture", "version": "1"}, "paths": {
        "/items": {"get": {"operationId": "listItems", "responses": {"200": {"description": "ok"}}}}}}
    try:
        await client.admin.command("ping")
        await db.api_specs.insert_one({"_id": spec_id, "user_id": user_id, "name": "fixture", "status": "ready",
            "source_type": "openapi", "source_format": "json", "parsed_spec": spec,
            "base_url": "http://127.0.0.1:8001"})
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://app") as api:
            started = await api.post(f"/api/v1/specs/{spec_id}/test-cases/generate", json={"categories": ["functional"]})
            assert started.status_code == 202, started.text
            stored = await db.test_cases.count_documents({"spec_id": spec_id, "session_id": None})
            listed = await api.get(f"/api/v1/specs/{spec_id}/test-cases")
            assert listed.status_code == 200, listed.text
            data = listed.json()
            assert stored > 0 and data["total"] == stored and len(data["test_cases"]) == stored
            assert data["generation_job_id"] == started.json()["generation_job_id"]
            assert data["generation_status"] in {"completed", "completed_with_errors"}
            assert all(case["generation_scope"] == "template" for case in data["test_cases"])
            # A new request reads MongoDB again, as after a page reload.
            assert (await api.get(f"/api/v1/specs/{spec_id}/test-cases")).json()["total"] == stored
        # Exercise the new standalone atomic reservation and durable ledger on
        # actual MongoDB without dispatching any external provider request.
        from app.ai.budget import BudgetError, StandaloneGenerationBudget
        from app.ai.providers.base import GenerationRequest

        budget_spec = ObjectId()
        snapshot = {"max_calls": 1, "max_tokens": 10000}
        await db.api_specs.insert_one({"_id": budget_spec, "user_id": user_id,
            "test_generation_status": "running", "test_generation_job_id": "isolated-job",
            "test_generation_ai_snapshot": snapshot, "test_generation_ai_usage": {}})
        budget = StandaloneGenerationBudget(budget_spec, user_id, "isolated-job", 1, 10000, snapshot)
        request = GenerationRequest(prompt="controlled fixture", stage="generation", max_tokens=100)
        args = dict(requested_provider="fixture", requested_model="fixture", provider="fixture",
                    model="fixture", retry_count=0, fallback=False)
        call_id, reservation = await budget.start_attempt(request, **args)
        with pytest.raises(BudgetError, match="budget is exhausted"):
            await budget.start_attempt(request, **args)
        await budget.finish_attempt(call_id, reservation, duration_ms=1, tokens_used=17,
                                    actual_model="fixture", error_category=None)
        record = await db.ai_calls.find_one({"_id": call_id})
        current = await db.api_specs.find_one({"_id": budget_spec})
        assert record["status"] == "completed" and record["tokens_used"] == 17
        assert current["test_generation_ai_usage"]["actual_tokens"] == 17
        assert current["test_generation_ai_usage"]["reserved_tokens"] == 0
    finally:
        app.dependency_overrides.pop(get_current_user_id, None)
        await client.drop_database(name)
        client.close()
