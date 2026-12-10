"""Stored validation is an advisory snapshot; legacy and secret data stay safe."""
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import mongomock_motor
import pytest
from bson import ObjectId

from app.api.deps import get_current_user_id
from app.db import mongo
from app.db.repositories import spec_repository, test_case_repository
from app.main import app


@pytest.mark.asyncio
async def test_filters_validation_and_redacts_legacy_case_without_modification(monkeypatch):
    db = mongomock_motor.AsyncMongoMockClient()["validation_listing"]
    monkeypatch.setattr(mongo, "_db", db)
    monkeypatch.setattr(test_case_repository, "_collection", db.test_cases)
    owner, spec_id, session_id = ObjectId(), ObjectId(), ObjectId()
    await db.sessions.insert_one({"_id": session_id, "user_id": owner, "spec_id": spec_id, "path_fixtures": {}})
    ids = [ObjectId(), ObjectId(), ObjectId()]
    base = {"spec_id": spec_id, "endpoint_id": "get_items", "category": "functional", "subcategory": "success",
            "title": "Fixture", "description": "example", "created_at": datetime.now(UTC),
            "request": {"method": "GET", "path": "/items", "headers": {"Authorization": "Bearer local-secret"},
                        "query_params": {"token": "query-secret"}, "body": {"password": "body-secret"},
                        "raw_body": '{"password":"raw-secret"}'},
            "expected": {"status_code": 200, "assertions": [{"type": "json_path", "path": "$.password",
                       "operator": "eq", "value": "assertion-secret"}]},
            "metadata": {"generated_by": "deterministic", "generation_prompt_hash": "x", "tokens_used": None,
                         "request_hash": "x", "generation": {"token": "metadata-secret"}}}
    await db.test_cases.insert_many([{**base, "_id": ids[0], "session_id": None, "validation_status": "valid"},
        {**base, "_id": ids[1], "session_id": str(session_id), "validation_status": "invalid",
         "validation_errors": ["A verified fixture is required or invalid."]}, {**base, "_id": ids[2]}])
    monkeypatch.setattr(spec_repository, "get_by_id", AsyncMock(return_value=SimpleNamespace(status="ready")))

    async def as_owner():
        return owner
    app.dependency_overrides[get_current_user_id] = as_owner
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            url = f"/api/v1/specs/{spec_id}/test-cases"
            for status, expected in (("valid", ids[0]), ("invalid", ids[1]), ("unknown", ids[2])):
                response = await client.get(url, params={"validation_status": status})
                assert response.status_code == 200 and response.json()["total"] == 1
                case = response.json()["test_cases"][0]
                assert case["id"] == str(expected)
                assert all(secret not in response.text for secret in ("local-secret", "query-secret", "body-secret",
                                                                       "raw-secret", "assertion-secret", "metadata-secret"))
            detail = await client.get(f"{url}/{ids[0]}")
            assert detail.status_code == 200 and "local-secret" not in detail.text
            assert detail.json()["validation_status"] == "valid"
    finally:
        app.dependency_overrides.pop(get_current_user_id, None)
    stored = await db.test_cases.find_one({"_id": ids[0]})
    assert stored["request"]["headers"]["Authorization"] == "Bearer local-secret"
    assert "validation_status" not in await db.test_cases.find_one({"_id": ids[2]})


@pytest.mark.asyncio
async def test_generated_baseline_persists_validation_snapshot_for_both_scopes(monkeypatch):
    import asyncio
    from app.config import Settings
    from app.db.models import TestCaseCreate
    from app.generators import orchestrator as generation

    settings = Settings(_env_file=None, ai_enabled=False, rag_enabled=False)
    monkeypatch.setattr(generation, "get_settings", lambda: settings)
    worker = generation.GenerationOrchestrator()
    spec_id = ObjectId()
    def case(title):
        return TestCaseCreate(spec_id=spec_id, endpoint_id="get_items", category="functional", subcategory="success",
            title=title, description="fixture", request={"method": "GET", "path": "/items"},
            expected={"status_code": 200}, metadata={"generated_by": "deterministic", "generation_prompt_hash": "x",
            "tokens_used": None, "request_hash": title})
    saved = []
    async def bulk(cases):
        saved.extend(item.model_dump() for item in cases)
        return len(cases)
    monkeypatch.setattr(test_case_repository, "bulk_upsert", bulk)
    worker.deterministic.generate_for_checks = lambda **kw: SimpleNamespace(cases=[case("ok"), case("invalid")], notes=[])
    validation = SimpleNamespace(validate=lambda item: ["A verified fixture private-secret is required"] if item["title"] == "invalid" else [])
    context = SimpleNamespace(checks_for=lambda endpoint_id: [], declared_fixtures={})
    monkeypatch.setattr(generation.generation_unit_repository, "ensure", AsyncMock(return_value={"_id": ObjectId()}))
    monkeypatch.setattr(generation.generation_unit_repository, "start", AsyncMock())
    monkeypatch.setattr(generation.generation_unit_repository, "finish", AsyncMock())
    worker._persist_unit = AsyncMock()
    db = mongomock_motor.AsyncMongoMockClient()["validation_unit"]
    monkeypatch.setattr(mongo, "_db", db)
    monkeypatch.setattr(test_case_repository, "list_by_session", AsyncMock(return_value=[]))
    async def report(*args, **kwargs):
        pass
    try:
        for session in (None, str(ObjectId())):
            await worker._endpoint_unit(endpoint={"endpoint_id": "get_items"}, context=context, validation=validation,
                spec_obj_id=spec_id, session_id=session, user_id="owner", dry_run=False, only_failed=False,
                cancel_token=None, semaphore=asyncio.Semaphore(1), report=report, force_regenerate=False,
                knowledge_version=None)
        assert [item["validation_status"] for item in saved] == ["valid", "invalid", "valid", "invalid"]
        assert all("private-secret" not in str(item["validation_errors"]) for item in saved)
        assert saved[1]["validation_errors"] == ["A verified fixture is required or invalid."]
        assert saved[0]["session_id"] is None and saved[2]["session_id"] is not None
    finally:
        await worker.close()
