"""Cancellation races against persisted stages and a mocked provider."""
from types import SimpleNamespace

import asyncio
import pytest
from bson import ObjectId

mongomock_motor = pytest.importorskip("mongomock_motor")


@pytest.mark.asyncio
async def test_run_created_after_cancellation_is_never_attached_or_started(monkeypatch):
    from app.agents.graph import _attach_created_run
    from app.db import mongo
    from app.db.repositories import run_repository

    database = mongomock_motor.AsyncMongoMockClient()["run_creation_cancellation"]
    monkeypatch.setattr(mongo, "_db", database)
    monkeypatch.setattr(run_repository, "_collection", database.test_runs)
    session_id, run_id = ObjectId(), ObjectId()
    await database.sessions.insert_one({"_id": session_id, "status": "cancelled"})
    await database.test_runs.insert_one({"_id": run_id, "status": "pending"})

    assert not await _attach_created_run(str(session_id), run_id)
    session = await database.sessions.find_one({"_id": session_id})
    run = await database.test_runs.find_one({"_id": run_id})
    assert session["status"] == "cancelled" and "run_id" not in session
    assert run["status"] == "cancelled"


@pytest.mark.asyncio
async def test_only_one_concurrent_run_is_attached(monkeypatch):
    from app.agents.graph import _attach_created_run
    from app.db import mongo
    from app.db.repositories import run_repository

    database = mongomock_motor.AsyncMongoMockClient()["run_creation_race"]
    monkeypatch.setattr(mongo, "_db", database)
    monkeypatch.setattr(run_repository, "_collection", database.test_runs)
    session_id, first, second = ObjectId(), ObjectId(), ObjectId()
    await database.sessions.insert_one({"_id": session_id, "status": "running", "run_id": None})
    await database.test_runs.insert_many([{"_id": first, "status": "pending"}, {"_id": second, "status": "pending"}])

    outcomes = await asyncio.gather(_attach_created_run(str(session_id), first), _attach_created_run(str(session_id), second))
    assert sorted(outcomes) == [False, True]
    session = await database.sessions.find_one({"_id": session_id})
    assert (await database.test_runs.find_one({"_id": ObjectId(session["run_id"])}))["status"] == "pending"
    assert await database.test_runs.count_documents({"status": "cancelled"}) == 1


@pytest.mark.asyncio
async def test_late_worker_progress_and_finish_do_not_overwrite_cancelled_stage(monkeypatch):
    from app.agents.stages import StageTracker, initial_stages
    from app.api.routes.sessions import cancel_session
    from app.db import mongo

    database = mongomock_motor.AsyncMongoMockClient()["cancellation"]
    monkeypatch.setattr(mongo, "_db", database)
    session_id, user_id = ObjectId(), ObjectId()
    await database.sessions.insert_one({"_id": session_id, "user_id": user_id,
                                        "status": "pending", "stages": initial_stages()})
    worker = StageTracker(str(session_id))
    await worker.start("generate")
    await cancel_session(str(session_id), user_id)

    with pytest.raises(asyncio.CancelledError):
        await worker.progress("generate", 1, 0, 1)
    with pytest.raises(asyncio.CancelledError):
        await worker.finish("generate", "completed")

    session = await database.sessions.find_one({"_id": session_id})
    assert session["status"] == "cancelled"
    assert session["stages"]["generate"]["status"] == "cancelled"
    assert session["terminal_event"] == "session_cancelled"
    assert not await database.agent_events.find_one({"session_id": str(session_id), "message": "generate stage completed"})


@pytest.mark.asyncio
async def test_cancel_during_failing_preflight_does_not_turn_session_failed(monkeypatch):
    from app.agents import graph
    from app.agents.ingest import IngestAgent
    from app.agents.planner import PlannerAgent
    from app.agents.stages import initial_stages
    from app.api.routes.sessions import cancel_session
    from app.db import mongo
    import app.ai as ai
    import app.config as config

    database = mongomock_motor.AsyncMongoMockClient()["preflight_cancellation"]
    monkeypatch.setattr(mongo, "_db", database)
    session_id, user_id = ObjectId(), ObjectId()
    await database.sessions.insert_one({"_id": session_id, "user_id": user_id,
                                        "status": "pending", "stages": initial_stages()})
    async def unchanged(self, state):
        return state
    monkeypatch.setattr(IngestAgent, "run", unchanged)
    monkeypatch.setattr(PlannerAgent, "run", unchanged)
    monkeypatch.setattr(config, "get_settings", lambda: SimpleNamespace(ai_enabled=True, ai_failure_policy="fail"))

    class FailingProvider:
        providers = [SimpleNamespace(name=SimpleNamespace(value="fixture"), default_model="model")]

        async def probe_provider(self, index, stage):
            await cancel_session(str(session_id), user_id)
            raise RuntimeError("unavailable")

        async def close(self):
            pass

    monkeypatch.setattr(ai, "create_orchestrator", lambda **kwargs: FailingProvider())
    await graph.run_agentic_pipeline({"session_id": str(session_id), "errors": []})

    session = await database.sessions.find_one({"_id": session_id})
    assert session["status"] == "cancelled"
    assert session["stages"]["plan"]["status"] == "cancelled"
    assert session["terminal_event"] == "session_cancelled"
    assert not await database.agent_events.find_one({"session_id": str(session_id), "step": "session_error"})


@pytest.mark.asyncio
@pytest.mark.parametrize("error_code,expected", [("invalid_credentials", "invalid_credentials"),
                                                 ("secret-code-value", "unavailable")])
async def test_preflight_failure_reports_safe_category_without_provider_message(monkeypatch, error_code, expected):
    from app.agents import graph
    from app.agents.ingest import IngestAgent
    from app.agents.planner import PlannerAgent
    from app.agents.stages import initial_stages
    from app.ai.providers.base import ProviderError, ProviderName
    from app.db import mongo
    import app.ai as ai
    import app.config as config

    database = mongomock_motor.AsyncMongoMockClient()["preflight_error"]
    monkeypatch.setattr(mongo, "_db", database)
    session_id = ObjectId()
    await database.sessions.insert_one({"_id": session_id, "status": "pending", "stages": initial_stages()})
    async def unchanged(self, state):
        return state
    monkeypatch.setattr(IngestAgent, "run", unchanged)
    monkeypatch.setattr(PlannerAgent, "run", unchanged)
    monkeypatch.setattr(config, "get_settings", lambda: SimpleNamespace(ai_enabled=True, ai_failure_policy="fail"))

    class FailingProvider:
        providers = [SimpleNamespace(name=ProviderName.NVIDIA_NIM, default_model="fixture")]

        async def probe_provider(self, index, stage):
            raise ProviderError(ProviderName.NVIDIA_NIM, error_code, "secret-provider-message")

        async def close(self):
            pass

    monkeypatch.setattr(ai, "create_orchestrator", lambda **kwargs: FailingProvider())
    await graph.run_agentic_pipeline({"session_id": str(session_id), "errors": []})

    session = await database.sessions.find_one({"_id": session_id})
    events = await database.agent_events.find({"session_id": str(session_id)}).to_list(length=50)
    assert session["status"] == "failed" and session["terminal_event"] == "session_error"
    assert session["stages"]["plan"]["status"] == "failed"
    assert session["error"] == f"nim: {expected}"
    assert session["provider_health"]["nim"]["error_code"] == expected
    assert "secret-provider-message" not in str(session) + str(events)
    assert "secret-code-value" not in str(session) + str(events)
