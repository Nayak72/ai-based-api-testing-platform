"""Standalone progress describes persisted state and respects lease fencing."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import mongomock_motor
import pytest
from bson import ObjectId
from fastapi import BackgroundTasks

from app.api.routes import test_cases as route
from app.api.schemas.test_cases import TestCaseGenerateRequest
from app.db import mongo


@pytest.mark.asyncio
async def test_job_progress_is_persisted_and_visible_before_completion(monkeypatch):
    db = mongomock_motor.AsyncMongoMockClient()["job_progress"]
    monkeypatch.setattr(mongo, "_db", db)
    spec_id, owner = ObjectId(), ObjectId()
    await db.api_specs.insert_one({"_id": spec_id, "user_id": owner})
    monkeypatch.setattr(route.spec_repository, "get_by_id", AsyncMock(return_value=SimpleNamespace(status="ready")))
    snapshots = []

    class Generator:
        def __init__(self, **kwargs):
            pass

        async def generate_for_spec(self, **kwargs):
            await db.test_cases.insert_one({"spec_id": spec_id, "session_id": None})
            await kwargs["progress_callback"]("endpoint", "progress", "ignored private content", {
                "total": 2, "done": 1, "failed": 1, "generated_cases": 3, "validated_cases": 1,
                "rejected_cases": 2, "error_code": "requires_prerequisites"})
            snapshots.append(await db.api_specs.find_one({"_id": spec_id}))
            return {"total": 2, "failed": 1, "metrics": {"validated_cases": 1, "generated_cases": 3,
                    "rejected_cases": 2}, "degraded": 0}

        async def close(self):
            pass

    monkeypatch.setattr(route, "GenerationOrchestrator", Generator)
    tasks = BackgroundTasks()
    await route.generate_test_cases(str(spec_id), owner, TestCaseGenerateRequest(), tasks)
    await tasks()
    progress = snapshots[0]["test_generation_summary"]
    assert snapshots[0]["test_generation_status"] == "running"
    assert (progress["processed_endpoints"], progress["total_endpoints"]) == (1, 2)
    assert (progress["generated_candidates"], progress["validated_cases"], progress["rejected_cases"]) == (3, 1, 2)
    assert progress["persisted_cases"] == 1 and progress["error_codes"] == ["requires_prerequisites"]
    assert "ignored private content" not in str(progress)
    completed = await db.api_specs.find_one({"_id": spec_id})
    assert completed["test_generation_status"] == "completed_with_errors"
    assert completed["test_generation_summary"]["processed_endpoints"] == 2


@pytest.mark.asyncio
async def test_listing_returns_job_progress_for_owner(monkeypatch):
    from app.db.repositories import test_case_repository

    db = mongomock_motor.AsyncMongoMockClient()["listing_progress"]
    monkeypatch.setattr(mongo, "_db", db)
    monkeypatch.setattr(test_case_repository, "_collection", db.test_cases)
    spec_id, owner = ObjectId(), ObjectId()
    await db.api_specs.insert_one({"_id": spec_id, "user_id": owner, "test_generation_status": "running",
        "test_generation_summary": {"processed_endpoints": 1, "total_endpoints": 2, "persisted_cases": 3}})
    monkeypatch.setattr(route.spec_repository, "get_by_id", AsyncMock(return_value=SimpleNamespace(status="ready")))
    response = await route.list_test_cases(str(spec_id), owner, endpoint_id=None, category=None, session_id=None,
                                           generation_scope=None, generation_source=None, page=1, page_size=50)
    assert response.generation_status == "running"
    assert response.generation_summary["processed_endpoints"] == 1
    assert response.generation_summary["persisted_cases"] == 3


@pytest.mark.asyncio
async def test_replaced_job_cannot_write_progress_or_final_status(monkeypatch):
    db = mongomock_motor.AsyncMongoMockClient()["job_progress_fence"]
    monkeypatch.setattr(mongo, "_db", db)
    spec_id, owner = ObjectId(), ObjectId()
    await db.api_specs.insert_one({"_id": spec_id, "user_id": owner})
    monkeypatch.setattr(route.spec_repository, "get_by_id", AsyncMock(return_value=SimpleNamespace(status="ready")))

    class Generator:
        def __init__(self, **kwargs):
            pass

        async def generate_for_spec(self, **kwargs):
            await db.api_specs.update_one({"_id": spec_id}, {"$set": {"test_generation_job_id": "new-job",
                "test_generation_status": "running", "test_generation_summary": {"marker": "new"}}})
            await kwargs["progress_callback"]("endpoint", "progress", "old job", {"done": 1, "total": 1})
            raise AssertionError("lost lease must stop work")

        async def close(self):
            pass

    monkeypatch.setattr(route, "GenerationOrchestrator", Generator)
    tasks = BackgroundTasks()
    await route.generate_test_cases(str(spec_id), owner, TestCaseGenerateRequest(), tasks)
    import asyncio
    with pytest.raises(asyncio.CancelledError):
        await tasks()
    state = await db.api_specs.find_one({"_id": spec_id})
    assert state["test_generation_job_id"] == "new-job" and state["test_generation_status"] == "running"
    assert state["test_generation_summary"] == {"marker": "new"}
