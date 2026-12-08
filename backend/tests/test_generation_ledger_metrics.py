"""Provider metrics distinguish attempts, successes, retries and unknown usage."""
import pytest

from app.agents.graph import provider_call_metrics


@pytest.mark.asyncio
async def test_generation_metrics_come_from_ledger_and_exclude_other_stages(monkeypatch):
    mongomock = pytest.importorskip("mongomock_motor")
    from app.db import mongo

    db = mongomock.AsyncMongoMockClient()["ledger_metrics"]
    monkeypatch.setattr(mongo, "_db", db)
    await db.ai_calls.insert_many([
        {"session_id": "one", "stage": "generation", "status": "failed", "retry_count": 0,
         "fallback": False, "tokens_used": None, "token_reservation": 100},
        {"session_id": "one", "stage": "generation", "status": "completed", "retry_count": 1,
         "fallback": False, "tokens_used": 7, "actual_provider": "primary", "actual_model": "m"},
        {"session_id": "one", "stage": "generation", "status": "completed", "retry_count": 0,
         "fallback": True, "tokens_used": 8, "actual_provider": "fallback", "actual_model": "f"},
        {"session_id": "one", "stage": "generation", "status": "started", "retry_count": 0,
         "fallback": False, "tokens_used": None, "token_reservation": 200},
        {"session_id": "one", "stage": "analysis", "status": "completed", "tokens_used": 999},
        {"session_id": "other", "stage": "generation", "status": "completed", "tokens_used": 999},
    ])
    metrics = await provider_call_metrics("one", "generation")
    assert metrics["provider_metrics_source"] == "session_ledger"
    assert metrics["provider_attempts"] == 4
    assert metrics["completed_provider_calls"] == metrics["ai_calls"] == 2
    assert metrics["failed_provider_calls"] == 1 and metrics["unresolved_provider_calls"] == 1
    assert metrics["provider_retries"] == 1 and metrics["fallback_calls"] == 1
    assert metrics["actual_reported_tokens"] == 15 and metrics["tokens_total"] is None
    assert metrics["unresolved_usage_attempts"] == 2 and metrics["unresolved_token_reservations"] == 300
    assert metrics["actual_models"] == ["fallback/f", "primary/m"]


@pytest.mark.asyncio
async def test_empty_and_fully_reported_usage_are_not_confused(monkeypatch):
    mongomock = pytest.importorskip("mongomock_motor")
    from app.db import mongo

    db = mongomock.AsyncMongoMockClient()["empty_ledger_metrics"]
    monkeypatch.setattr(mongo, "_db", db)
    empty = await provider_call_metrics("one", "generation")
    assert empty["provider_attempts"] == 0 and empty["tokens_total"] == 0
    await db.ai_calls.insert_one({"session_id": "one", "stage": "generation", "status": "completed",
                                  "tokens_used": 17, "retry_count": 0, "fallback": False})
    metrics = await provider_call_metrics("one", "generation")
    assert metrics["tokens_total"] == metrics["actual_reported_tokens"] == 17
    assert metrics["unresolved_usage_attempts"] == 0
