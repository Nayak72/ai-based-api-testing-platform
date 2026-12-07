"""Run reconciliation using an in-memory database and no target requests."""
from unittest.mock import AsyncMock

import pytest
from bson import ObjectId

mongomock_motor = pytest.importorskip("mongomock_motor")


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["error", "skipped", "blocked", "inconclusive"])
async def test_prior_incomplete_result_keeps_run_degraded(monkeypatch, outcome):
    from app.db import mongo
    from app.db.models import RunConfig, TestCaseInDB, TestResultBase, TestRunCreate
    from app.db.repositories import result_repository, run_repository, spec_repository, test_case_repository
    from app.executor.runner import RunOrchestrator

    database = mongomock_motor.AsyncMongoMockClient()["reconciliation"]
    monkeypatch.setattr(mongo, "_db", database)
    monkeypatch.setattr(run_repository, "_collection", database.test_runs)
    monkeypatch.setattr(result_repository, "_collection", database.test_results)
    monkeypatch.setattr(spec_repository, "get_by_id", AsyncMock(return_value=None))
    user_id, spec_id, case_id = ObjectId(), ObjectId(), ObjectId()
    case = TestCaseInDB(_id=case_id, spec_id=spec_id, endpoint_id="get_items", category="functional",
        subcategory="test", title="Case", description="Fixture", request={"method": "GET", "path": "/items"},
        expected={"status_code": 200}, metadata={"generated_by": "manual", "generation_prompt_hash": "test",
                                             "tokens_used": 0, "request_hash": "hash"})
    monkeypatch.setattr(test_case_repository, "list_by_spec", AsyncMock(return_value=[case]))
    run = await run_repository.create(TestRunCreate(spec_id=spec_id, name="Fixture", config=RunConfig()), user_id)
    await result_repository.create(TestResultBase(run_id=run.id, test_case_id=case.id, endpoint_id=case.endpoint_id,
        category=case.category, status=outcome, request_sent={"method": "GET", "url": "", "headers": {}},
        response={"status_code": 0, "duration_ms": 0}))

    await RunOrchestrator().execute_run(str(run.id), str(user_id))

    updated = await run_repository.get_by_id(run.id, user_id)
    assert updated.status == "completed_with_errors"
    assert await result_repository.count_by_run(run.id) == 1


@pytest.mark.asyncio
async def test_duplicate_rows_cannot_hide_a_missing_case_in_integrity(monkeypatch):
    from app.db.repositories import run_repository

    database = mongomock_motor.AsyncMongoMockClient()["missing_case"]
    monkeypatch.setattr(run_repository, "_collection", database.test_runs)
    run_id = ObjectId()
    await database.test_runs.insert_one({"_id": run_id})
    await run_repository.reconcile_results(run_id, selected_count=2, executed_count=2, persisted_count=2,
                                           summary_count=2, missing_count=1)
    assert (await database.test_runs.find_one({"_id": run_id}))["result_integrity"]["status"] == "inconsistent"
