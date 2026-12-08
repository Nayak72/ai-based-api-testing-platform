"""Stale job leases recover without taking another worker's active work."""
import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import mongomock_motor
import pytest
from bson import ObjectId

from app.db import mongo
from app.job_recovery import LEASE_SECONDS, heartbeat, recover_stale_jobs


@pytest.mark.asyncio
async def test_recovery_interrupts_expired_leases_only(monkeypatch):
    db = mongomock_motor.AsyncMongoMockClient()["job_recovery"]
    monkeypatch.setattr(mongo, "_db", db)
    now = datetime.now(UTC)
    expired = now - timedelta(seconds=LEASE_SECONDS + 1)
    stale_spec, live_spec, legacy_spec = ObjectId(), ObjectId(), ObjectId()
    stale_run, live_run, legacy_run = ObjectId(), ObjectId(), ObjectId()
    await db.api_specs.insert_many([
        {"_id": stale_spec, "test_generation_status": "queued", "test_generation_heartbeat": expired},
        {"_id": live_spec, "test_generation_status": "running", "test_generation_heartbeat": now},
        {"_id": legacy_spec, "test_generation_status": "running"},
    ])
    await db.test_runs.insert_many([
        {"_id": stale_run, "analysis_status": "running", "analysis_heartbeat": expired},
        {"_id": live_run, "analysis_status": "running", "analysis_heartbeat": now},
        {"_id": legacy_run, "analysis_status": "running"},
    ])
    assert await recover_stale_jobs(now) == (1, 1)
    assert (await db.api_specs.find_one({"_id": stale_spec}))["test_generation_status"] == "interrupted"
    assert (await db.test_runs.find_one({"_id": stale_run}))["analysis_error"] == "interrupted"
    for spec_id in (live_spec, legacy_spec):
        assert (await db.api_specs.find_one({"_id": spec_id}))["test_generation_status"] == "running"
    for run_id in (live_run, legacy_run):
        assert (await db.test_runs.find_one({"_id": run_id}))["analysis_status"] == "running"
    assert await recover_stale_jobs(now) == (0, 0)


@pytest.mark.asyncio
async def test_lost_analysis_lease_does_not_start_or_overwrite_new_job(monkeypatch):
    from app.analyzer import review

    db = mongomock_motor.AsyncMongoMockClient()["job_fence"]
    monkeypatch.setattr(mongo, "_db", db)
    run_id, owner = ObjectId(), ObjectId()
    await db.test_runs.insert_one({"_id": run_id, "user_id": owner, "analysis_status": "running",
                                   "analysis_job_id": "new-job"})
    review_run = AsyncMock()
    monkeypatch.setattr(review, "review_run", review_run)
    await review.manual_review(run_id, owner, "old-job")
    review_run.assert_not_awaited()
    assert (await db.test_runs.find_one({"_id": run_id}))["analysis_job_id"] == "new-job"


@pytest.mark.asyncio
async def test_recovered_queued_generation_cannot_start_later(monkeypatch):
    from fastapi import BackgroundTasks
    from app.api.routes import test_cases
    from app.api.schemas.test_cases import TestCaseGenerateRequest

    db = mongomock_motor.AsyncMongoMockClient()["queued_generation"]
    monkeypatch.setattr(mongo, "_db", db)
    owner, spec_id = ObjectId(), ObjectId()
    await db.api_specs.insert_one({"_id": spec_id, "user_id": owner})
    monkeypatch.setattr(test_cases.spec_repository, "get_by_id", AsyncMock(return_value=SimpleNamespace(status="ready")))
    make_orchestrator = AsyncMock()
    monkeypatch.setattr(test_cases, "GenerationOrchestrator", make_orchestrator)
    tasks = BackgroundTasks()
    await test_cases.generate_test_cases(str(spec_id), owner, TestCaseGenerateRequest(), tasks)
    await db.api_specs.update_one({"_id": spec_id}, {"$set": {
        "test_generation_heartbeat": datetime.now(UTC) - timedelta(seconds=LEASE_SECONDS + 1)}})
    assert (await recover_stale_jobs())[0] == 1
    await tasks()
    make_orchestrator.assert_not_called()
    assert (await db.api_specs.find_one({"_id": spec_id}))["test_generation_status"] == "interrupted"


@pytest.mark.asyncio
async def test_heartbeat_cancels_worker_after_ownership_loss(monkeypatch):
    from app import job_recovery

    monkeypatch.setattr(job_recovery, "HEARTBEAT_SECONDS", 0.01)
    db = mongomock_motor.AsyncMongoMockClient()["job_heartbeat"]
    worker = asyncio.create_task(asyncio.sleep(10))
    await heartbeat(db.test_runs, {"analysis_job_id": "missing"}, "analysis_heartbeat", worker)
    with pytest.raises(asyncio.CancelledError):
        await worker
