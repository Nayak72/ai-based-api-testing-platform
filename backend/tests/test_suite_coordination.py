"""Cross-worker interleavings using Mongo's atomic session updates."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from bson import ObjectId
from fastapi import BackgroundTasks, HTTPException

mongomock_motor = pytest.importorskip("mongomock_motor")


@pytest.mark.asyncio
async def test_pending_write_blocks_other_workers_and_unknown_outcome_stays_blocked(monkeypatch):
    from app.agents.suite_review import reserve_suite_write
    from app.api.routes.sessions import SuiteApproval, _approve_suite_locked, _review_suite_locked
    from app.db import mongo

    db = mongomock_motor.AsyncMongoMockClient()["coordination"]
    monkeypatch.setattr(mongo, "_db", db)
    session_id, user_id, spec_id, case_id = ObjectId(), ObjectId(), ObjectId(), ObjectId()
    await db.sessions.insert_one({"_id": session_id, "user_id": user_id, "spec_id": spec_id,
        "status": "waiting_approval", "waiting_reason": "suite_approval", "suite_version": 3})
    async with reserve_suite_write(str(session_id), user_id):
        current = await db.sessions.find_one({"_id": session_id})
        assert current["suite_version"] == 4
        with pytest.raises(HTTPException) as competing:
            async with reserve_suite_write(str(session_id), user_id):
                pass
        assert competing.value.status_code == 409
        with pytest.raises(HTTPException) as approval:
            await _approve_suite_locked(str(session_id), SuiteApproval(suite_version=4, test_case_ids=[str(case_id)]), BackgroundTasks(), user_id)
        assert approval.value.status_code == 409
        with pytest.raises(HTTPException) as review:
            await _review_suite_locked(str(session_id), user_id)
        assert review.value.status_code == 409

    assert "suite_write_pending" not in await db.sessions.find_one({"_id": session_id})
    with pytest.raises(HTTPException) as stale:
        await _approve_suite_locked(str(session_id), SuiteApproval(suite_version=3, test_case_ids=[str(case_id)]), BackgroundTasks(), user_id)
    assert stale.value.status_code == 409

    with pytest.raises(RuntimeError):
        async with reserve_suite_write(str(session_id), user_id) as reservation:
            reservation.begin_write()
            raise RuntimeError("simulated unknown database write outcome")
    assert "suite_write_pending" in await db.sessions.find_one({"_id": session_id})
    with pytest.raises(HTTPException) as blocked:
        await _review_suite_locked(str(session_id), user_id)
    assert blocked.value.status_code == 409


@pytest.mark.asyncio
async def test_approval_rechecks_version_after_reading_cases(monkeypatch):
    from app.agents import suite_review
    from app.api.routes.sessions import SuiteApproval, _approve_suite_locked
    from app.db import mongo
    from app.db.models import TestCaseInDB
    from app.db.repositories import spec_repository, test_case_repository
    from app.executor import workflows
    import app.parsers

    db = mongomock_motor.AsyncMongoMockClient()["approval_race"]
    monkeypatch.setattr(mongo, "_db", db)
    session_id, user_id, spec_id = ObjectId(), ObjectId(), ObjectId()
    await db.sessions.insert_one({"_id": session_id, "user_id": user_id, "spec_id": spec_id,
        "status": "waiting_approval", "waiting_reason": "suite_approval", "suite_version": 2})
    case = TestCaseInDB(_id=ObjectId(), spec_id=spec_id, session_id=str(session_id), endpoint_id="get_users",
        category="functional", subcategory="happy_path", title="fixture", description="fixture",
        request={"method": "GET", "path": "/users"}, expected={"status_code": 200},
        metadata={"generated_by": "fixture", "generation_prompt_hash": "hash", "tokens_used": 0, "request_hash": "hash"})

    async def interleaving(*args, **kwargs):
        async with suite_review.reserve_suite_write(str(session_id), user_id):
            pass
        return [case]

    monkeypatch.setattr(test_case_repository, "list_by_session", interleaving)
    monkeypatch.setattr(spec_repository, "get_by_id", AsyncMock(return_value=SimpleNamespace(parsed_spec={"paths": {}})))
    monkeypatch.setattr(app.parsers, "extract_endpoints", lambda _: [])
    monkeypatch.setattr(suite_review, "validate_case", lambda *args, **kwargs: [])
    monkeypatch.setattr(suite_review, "within_plan", lambda *args: True)
    monkeypatch.setattr(workflows, "validate_workflow_suite", lambda *args: {})
    with pytest.raises(HTTPException) as conflict:
        await _approve_suite_locked(str(session_id), SuiteApproval(suite_version=2, test_case_ids=[str(case.id)]), BackgroundTasks(), user_id)
    assert conflict.value.status_code == 409
    doc = await db.sessions.find_one({"_id": session_id})
    assert doc["suite_version"] == 3 and not doc.get("suite_approved")
