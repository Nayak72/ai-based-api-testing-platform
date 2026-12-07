"""Single-process admission checks with in-memory sessions and no target calls."""
import asyncio
import hashlib
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from bson import ObjectId

mongomock_motor = pytest.importorskip("mongomock_motor")


@pytest.mark.asyncio
async def test_only_one_session_worker_runs_and_cancelled_queue_entry_does_not_start(monkeypatch):
    import app.config as config
    from app.agents import graph, pipeline
    from app.db import mongo
    from app.db.repositories import spec_repository

    db = mongomock_motor.AsyncMongoMockClient()["session_admission"]
    monkeypatch.setattr(mongo, "_db", db)
    monkeypatch.setattr(config, "get_settings", lambda: SimpleNamespace(max_active_sessions=1, ai_snapshot=lambda: {}))
    spec = {"paths": {"/items": {"get": {}}}}
    spec_hash = hashlib.sha256(json.dumps(spec, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()
    monkeypatch.setattr(spec_repository, "get_by_id", AsyncMock(return_value=SimpleNamespace(parsed_spec=spec)))
    first, second = ObjectId(), ObjectId()
    await db.sessions.insert_many([{"_id": item, "status": "pending", "current_stage": "ingest", "spec_id": ObjectId(),
                                    "user_id": ObjectId(), "ai_config_snapshot": {}, "specification_hash": spec_hash}
                                   for item in (first, second)])
    entered = asyncio.Event()
    release = asyncio.Event()
    started = []

    async def worker(state):
        started.append(state["session_id"])
        entered.set()
        await release.wait()

    monkeypatch.setattr(graph, "run_agentic_pipeline", worker)
    first_task = asyncio.create_task(pipeline.PipelineRunner.run(str(first)))
    await asyncio.wait_for(entered.wait(), timeout=1)
    second_task = asyncio.create_task(pipeline.PipelineRunner.run(str(second)))
    await asyncio.sleep(0)
    assert started == [str(first)] and not second_task.done()
    await db.sessions.update_one({"_id": second}, {"$set": {"status": "cancelled"}})
    release.set()
    await asyncio.gather(first_task, second_task)
    assert started == [str(first)]
    assert not pipeline._session_locks[str(second)].locked()


@pytest.mark.asyncio
async def test_configured_admission_limit_allows_two_workers(monkeypatch):
    import app.config as config
    from app.agents import graph, pipeline
    from app.db import mongo
    from app.db.repositories import spec_repository

    db = mongomock_motor.AsyncMongoMockClient()["two_session_admission"]
    monkeypatch.setattr(mongo, "_db", db)
    monkeypatch.setattr(config, "get_settings", lambda: SimpleNamespace(max_active_sessions=2, ai_snapshot=lambda: {}))
    spec = {"paths": {}}
    spec_hash = hashlib.sha256(json.dumps(spec, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()
    monkeypatch.setattr(spec_repository, "get_by_id", AsyncMock(return_value=SimpleNamespace(parsed_spec=spec)))
    session_ids = [ObjectId(), ObjectId()]
    await db.sessions.insert_many([{"_id": item, "status": "pending", "current_stage": "ingest", "spec_id": ObjectId(),
                                    "user_id": ObjectId(), "ai_config_snapshot": {}, "specification_hash": spec_hash}
                                   for item in session_ids])
    entered = asyncio.Event()
    release = asyncio.Event()
    started = []

    async def worker(state):
        started.append(state["session_id"])
        if len(started) == 2:
            entered.set()
        await release.wait()

    monkeypatch.setattr(graph, "run_agentic_pipeline", worker)
    tasks = [asyncio.create_task(pipeline.PipelineRunner.run(str(item))) for item in session_ids]
    try:
        await asyncio.wait_for(entered.wait(), timeout=1)
        assert set(started) == {str(item) for item in session_ids}
    finally:
        release.set()
        await asyncio.gather(*tasks)
