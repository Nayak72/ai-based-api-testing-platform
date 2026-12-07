"""Startup recovery checks with in-memory MongoDB and no target requests."""
import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from bson import ObjectId

mongomock_motor = pytest.importorskip("mongomock_motor")


@pytest.mark.asyncio
async def test_second_sweep_recovers_only_captured_stale_sessions(monkeypatch):
    from app.agents import pipeline
    from app.agents.events import subscribe, unsubscribe
    from app.db import mongo
    import app.config as config

    db = mongomock_motor.AsyncMongoMockClient()["startup_recovery"]
    monkeypatch.setattr(mongo, "_db", db)
    monkeypatch.setattr(config, "get_settings", lambda: SimpleNamespace(resume_sessions_on_startup=True))
    run = AsyncMock()
    monkeypatch.setattr(pipeline.PipelineRunner, "run", run)
    pending, generate, execute, newer = [ObjectId() for _ in range(4)]
    now = datetime.now(UTC)
    await db.sessions.insert_many([
        {"_id": pending, "status": "pending", "current_stage": "ingest", "heartbeat_at": now},
        {"_id": generate, "status": "running", "current_stage": "generate", "heartbeat_at": now},
        {"_id": execute, "status": "running", "current_stage": "execute", "heartbeat_at": now},
    ])
    await db.generation_units.insert_one({"session_id": str(generate), "status": "running"})
    candidates = await pipeline.startup_recovery_candidates()
    assert await pipeline.recover_stale_sessions(candidates) == 1
    await asyncio.sleep(0)
    run.assert_awaited_once_with(str(pending), from_stage="ingest")
    old = now - timedelta(seconds=70)
    await db.sessions.update_many({"_id": {"$in": [generate, execute]}}, {"$set": {"heartbeat_at": old}})
    await db.sessions.insert_one({"_id": newer, "status": "running", "current_stage": "execute", "heartbeat_at": old})
    queue = subscribe(str(execute))
    try:
        assert await pipeline.recover_stale_sessions(candidates) == 2
        event = await asyncio.wait_for(queue.get(), timeout=1)
        assert event.step == "session_interrupted" and event.status == "interrupted"
        assert await pipeline.recover_stale_sessions(candidates) == 0
        assert queue.empty()
    finally:
        unsubscribe(str(execute), queue)
    await asyncio.sleep(0)
    assert run.await_count == 2
    run.assert_any_await(str(generate), from_stage="generate")
    assert (await db.sessions.find_one({"_id": execute}))["status"] == "interrupted"
    assert (await db.sessions.find_one({"_id": newer}))["status"] == "running"
    assert (await db.generation_units.find_one({"session_id": str(generate)}))["status"] == "pending"


@pytest.mark.asyncio
async def test_recovery_does_not_interrupt_refreshed_worker(monkeypatch):
    from app.agents import pipeline
    from app.db import mongo
    import app.config as config

    db = mongomock_motor.AsyncMongoMockClient()["startup_heartbeat_race"]
    monkeypatch.setattr(mongo, "_db", db)
    monkeypatch.setattr(config, "get_settings", lambda: SimpleNamespace(resume_sessions_on_startup=True))
    session_id = ObjectId()
    await db.sessions.insert_one({"_id": session_id, "status": "running", "current_stage": "execute",
                                  "heartbeat_at": datetime.now(UTC) - timedelta(seconds=70)})

    class RefreshBeforeUpdate:
        def find(self, *args, **kwargs):
            return db.sessions.find(*args, **kwargs)

        async def update_one(self, query, update):
            await db.sessions.update_one({"_id": session_id}, {"$set": {"heartbeat_at": datetime.now(UTC)}})
            return await db.sessions.update_one(query, update)

    original_collection = pipeline.get_collection
    monkeypatch.setattr(pipeline, "get_collection", lambda name: RefreshBeforeUpdate() if name == "sessions" else original_collection(name))
    assert await pipeline.recover_stale_sessions([session_id]) == 0
    assert (await db.sessions.find_one({"_id": session_id}))["status"] == "running"


@pytest.mark.asyncio
@pytest.mark.parametrize("owner_matches", [True, False])
async def test_execution_recovery_marks_only_its_own_run_interrupted(monkeypatch, owner_matches):
    from app.agents import pipeline
    from app.db import mongo
    import app.config as config

    db = mongomock_motor.AsyncMongoMockClient()["interrupted_run"]
    monkeypatch.setattr(mongo, "_db", db)
    monkeypatch.setattr(config, "get_settings", lambda: SimpleNamespace(resume_sessions_on_startup=True))
    session_id, user_id, run_id = ObjectId(), ObjectId(), ObjectId()
    await db.sessions.insert_one({"_id": session_id, "user_id": user_id, "run_id": str(run_id),
        "status": "running", "current_stage": "execute", "heartbeat_at": datetime.now(UTC) - timedelta(seconds=70)})
    await db.test_runs.insert_one({"_id": run_id, "user_id": user_id if owner_matches else ObjectId(), "status": "running",
                                   "config": {"session_id": str(session_id)}})
    assert await pipeline.recover_stale_sessions([session_id]) == 1
    session = await db.sessions.find_one({"_id": session_id})
    assert session["stages"]["execute"]["status"] == "interrupted"
    assert (await db.test_runs.find_one({"_id": run_id}))["status"] == ("interrupted" if owner_matches else "running")


@pytest.mark.asyncio
async def test_recovery_skips_process_local_active_worker(monkeypatch):
    from app.agents import pipeline
    from app.db import mongo
    import app.config as config

    db = mongomock_motor.AsyncMongoMockClient()["startup_active_worker"]
    monkeypatch.setattr(mongo, "_db", db)
    monkeypatch.setattr(config, "get_settings", lambda: SimpleNamespace(resume_sessions_on_startup=True))
    session_id = ObjectId()
    await db.sessions.insert_one({"_id": session_id, "status": "running", "current_stage": "execute",
                                  "heartbeat_at": datetime.now(UTC) - timedelta(seconds=70)})
    lock = asyncio.Lock()
    await lock.acquire()
    monkeypatch.setitem(pipeline._session_locks, str(session_id), lock)
    try:
        assert await pipeline.recover_stale_sessions([session_id]) == 0
    finally:
        lock.release()
    assert (await db.sessions.find_one({"_id": session_id}))["status"] == "running"


@pytest.mark.asyncio
async def test_concurrent_recovery_sweeps_claim_pending_session_once(monkeypatch):
    from app.agents import pipeline
    from app.db import mongo
    import app.config as config

    db = mongomock_motor.AsyncMongoMockClient()["startup_claim"]
    monkeypatch.setattr(mongo, "_db", db)
    monkeypatch.setattr(config, "get_settings", lambda: SimpleNamespace(resume_sessions_on_startup=True))
    run = AsyncMock()
    monkeypatch.setattr(pipeline.PipelineRunner, "run", run)
    session_id = ObjectId()
    await db.sessions.insert_one({"_id": session_id, "status": "pending", "current_stage": "ingest"})
    recovered = await asyncio.gather(pipeline.recover_stale_sessions([session_id]), pipeline.recover_stale_sessions([session_id]))
    await asyncio.sleep(0)
    assert sum(recovered) == 1
    run.assert_awaited_once_with(str(session_id), from_stage="ingest")


@pytest.mark.asyncio
async def test_delayed_sweep_waits_for_heartbeat_timeout(monkeypatch):
    from app.agents import pipeline

    sleep = AsyncMock()
    recover = AsyncMock()
    monkeypatch.setattr(pipeline, "asyncio", SimpleNamespace(sleep=sleep))
    monkeypatch.setattr(pipeline, "recover_stale_sessions", recover)
    candidates = [ObjectId()]
    await pipeline.recover_after_heartbeat_timeout(candidates)
    sleep.assert_awaited_once_with(65)
    recover.assert_awaited_once_with(candidates)


@pytest.mark.asyncio
async def test_ingest_recovery_restarts_ingest_and_planning(monkeypatch):
    import hashlib
    import json
    import app.config as config
    from app.agents import graph, pipeline
    from app.db import mongo
    from app.db.repositories import spec_repository

    db = mongomock_motor.AsyncMongoMockClient()["startup_ingest"]
    monkeypatch.setattr(mongo, "_db", db)
    spec = {"paths": {"/items": {"get": {}}}}
    checksum = hashlib.sha256(json.dumps(spec, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()
    monkeypatch.setattr(config, "get_settings", lambda: SimpleNamespace(ai_snapshot=lambda: {}))
    monkeypatch.setattr(spec_repository, "get_by_id", AsyncMock(return_value=SimpleNamespace(parsed_spec=spec)))
    start, resume = AsyncMock(), AsyncMock()
    monkeypatch.setattr(graph, "run_agentic_pipeline", start)
    monkeypatch.setattr(graph, "resume_after_plan_approval", resume)
    session_id = ObjectId()
    await db.sessions.insert_one({"_id": session_id, "spec_id": ObjectId(), "user_id": ObjectId(),
                                  "status": "running", "current_stage": "ingest", "ai_config_snapshot": {},
                                  "specification_hash": checksum})
    await pipeline.PipelineRunner.run(str(session_id), from_stage="ingest")
    start.assert_awaited_once()
    resume.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["configuration", "specification", "worker"])
async def test_abnormal_worker_exit_persists_and_emits_a_terminal_event(monkeypatch, failure):
    import app.config as config
    from app.agents import pipeline
    from app.agents.events import subscribe, unsubscribe
    from app.db import mongo
    from app.db.repositories import spec_repository

    db = mongomock_motor.AsyncMongoMockClient()["abnormal_worker"]
    monkeypatch.setattr(mongo, "_db", db)
    if failure == "worker":
        monkeypatch.setattr(config, "get_settings", lambda: (_ for _ in ()).throw(RuntimeError("private details")))
    else:
        snapshot = {"provider": "changed"} if failure == "configuration" else {}
        monkeypatch.setattr(config, "get_settings", lambda: SimpleNamespace(ai_snapshot=lambda: snapshot))
        monkeypatch.setattr(spec_repository, "get_by_id", AsyncMock(return_value=None))
    session_id = ObjectId()
    await db.sessions.insert_one({"_id": session_id, "spec_id": ObjectId(), "user_id": ObjectId(),
                                  "status": "running", "current_stage": "generate", "ai_config_snapshot": {}})
    queue = subscribe(str(session_id))
    try:
        await pipeline.PipelineRunner.run(str(session_id))
        event = await asyncio.wait_for(queue.get(), timeout=1)
    finally:
        unsubscribe(str(session_id), queue)
    expected = "failed" if failure == "worker" else "interrupted"
    saved = await db.sessions.find_one({"_id": session_id})
    assert saved["status"] == saved["stages"]["generate"]["status"] == expected
    assert event.status == expected
    assert event.step == ("session_error" if failure == "worker" else "session_interrupted")
    assert "private details" not in event.message and "private details" not in saved["error"]


@pytest.mark.asyncio
async def test_abnormal_worker_exit_cannot_overwrite_cancellation(monkeypatch):
    from app.agents import pipeline
    from app.agents.events import subscribe, unsubscribe
    from app.db import mongo

    db = mongomock_motor.AsyncMongoMockClient()["terminal_cancellation"]
    monkeypatch.setattr(mongo, "_db", db)
    session_id = ObjectId()
    await db.sessions.insert_one({"_id": session_id, "status": "cancelled", "current_stage": "generate"})
    queue = subscribe(str(session_id))
    try:
        assert not await pipeline._terminate_worker(str(session_id), "failed", "worker crash")
        assert queue.empty()
    finally:
        unsubscribe(str(session_id), queue)
    assert (await db.sessions.find_one({"_id": session_id}))["status"] == "cancelled"
