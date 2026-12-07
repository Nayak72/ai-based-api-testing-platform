"""Session AI accounting against an isolated Mongo fixture and fake providers."""
import asyncio
from types import SimpleNamespace

import pytest
from bson import ObjectId

mongomock_motor = pytest.importorskip("mongomock_motor")

from app.ai.budget import SessionAIBudget, token_reservation
from app.ai.orchestrator import AIOrchestrator
from app.ai.providers.base import GenerationRequest, GenerationResponse, ProviderError, ProviderName


class FakeProvider:
    def __init__(self, name, *, tokens=10, failure=None):
        self.name = name
        self.default_model = f"{name.value}-model"
        self.tokens = tokens
        self.failure = failure
        self.requests = []

    async def generate(self, request):
        self.requests.append(request)
        if self.failure:
            raise ProviderError(self.name, self.failure, "do not persist provider secrets")
        return GenerationResponse(content='{"ok":true}', provider=self.name, model=self.default_model,
                                  tokens_used=self.tokens, latency_ms=1, raw_response={})

    async def close(self):
        pass


@pytest.fixture
async def accounting_db(monkeypatch):
    from app.db import mongo
    db = mongomock_motor.AsyncMongoMockClient()["ai_accounting"]
    monkeypatch.setattr(mongo, "_db", db)
    return db


async def create_budget(db, *, calls=4, tokens=10000):
    session_id = ObjectId()
    await db.sessions.insert_one({"_id": session_id, "status": "running", "ai_config_snapshot": {"max_calls": calls, "max_tokens": tokens}})
    return session_id, SessionAIBudget(str(session_id), calls, tokens)


@pytest.mark.asyncio
async def test_attempts_are_durable_and_concurrently_bounded(accounting_db):
    session_id, budget = await create_budget(accounting_db, calls=2)
    primary = FakeProvider(ProviderName.NVIDIA_NIM, tokens=7)
    gateway = AIOrchestrator(primary, max_retries_per_provider=0, budget=budget)
    request = GenerationRequest(prompt="hello", max_tokens=20, stage="generation")
    results = await asyncio.gather(*(gateway.generate(request) for _ in range(8)), return_exceptions=True)
    assert sum(isinstance(result, GenerationResponse) for result in results) == 2
    assert all(getattr(result, "code", None) == "budget_exhausted" for result in results if isinstance(result, Exception))
    assert len(primary.requests) == 2
    session = await accounting_db.sessions.find_one({"_id": session_id})
    assert session["ai_usage"]["attempts"] == 2
    assert session["ai_usage"]["actual_tokens"] == 14
    assert session["ai_usage"]["reserved_tokens"] == 0
    calls = await accounting_db.ai_calls.find({}).to_list(length=10)
    assert len(calls) == 2
    assert all(call["stage"] == "generation" and call["tokens_used"] == 7 for call in calls)


@pytest.mark.asyncio
async def test_unknown_usage_is_not_invented_and_reservation_remains(accounting_db):
    request = GenerationRequest(prompt="hello", max_tokens=20, stage="generation")
    reserved = token_reservation(request)
    session_id, budget = await create_budget(accounting_db, calls=5, tokens=reserved)
    provider = FakeProvider(ProviderName.NVIDIA_NIM, tokens=None)
    gateway = AIOrchestrator(provider, max_retries_per_provider=0, budget=budget)
    response = await gateway.generate(request)
    assert response.tokens_used is None
    with pytest.raises(ProviderError, match="budget") as exc:
        await gateway.generate(request)
    assert exc.value.code == "budget_exhausted"
    session = await accounting_db.sessions.find_one({"_id": session_id})
    assert session["ai_usage"]["unknown_usage_attempts"] == 1
    assert session["ai_usage"]["reserved_tokens"] == reserved
    assert "actual_tokens" not in session["ai_usage"]
    record = await accounting_db.ai_calls.find_one({})
    assert record["tokens_used"] is None and record["actual_model"] == provider.default_model


@pytest.mark.asyncio
async def test_fallback_records_actual_route_and_never_persists_error_text(accounting_db):
    _, budget = await create_budget(accounting_db, calls=3)
    primary = FakeProvider(ProviderName.NVIDIA_NIM, failure="config_error")
    fallback = FakeProvider(ProviderName.OPENROUTER, tokens=9)
    gateway = AIOrchestrator(primary, fallback, max_retries_per_provider=0, budget=budget)
    response = await gateway.generate(GenerationRequest(prompt="private prompt", model=primary.default_model, max_tokens=20, stage="generation"))
    assert response.provider == ProviderName.OPENROUTER
    assert fallback.requests[0].model == fallback.default_model
    calls = await accounting_db.ai_calls.find({}).sort("started_at", 1).to_list(length=10)
    assert [record["fallback"] for record in calls] == [False, True]
    assert calls[0]["error_category"] == "config_error" and calls[0]["tokens_used"] is None
    assert calls[1]["actual_provider"] == "openrouter" and calls[1]["actual_model"] == fallback.default_model
    assert "private prompt" not in str(calls) and "provider secrets" not in str(calls)


@pytest.mark.asyncio
async def test_missing_or_changed_snapshot_fails_closed(accounting_db):
    session_id, budget = await create_budget(accounting_db)
    await accounting_db.sessions.update_one({"_id": session_id}, {"$set": {"ai_config_snapshot.max_calls": 99}})
    primary = FakeProvider(ProviderName.NVIDIA_NIM)
    gateway = AIOrchestrator(primary, budget=budget)
    with pytest.raises(ProviderError) as exc:
        await gateway.generate(GenerationRequest(prompt="hello", max_tokens=20))
    assert exc.value.code == "budget_unavailable"
    assert primary.requests == []


@pytest.mark.asyncio
async def test_preflight_probe_is_accounted_and_uses_selected_provider(accounting_db):
    _, budget = await create_budget(accounting_db)
    primary = FakeProvider(ProviderName.NVIDIA_NIM, tokens=4)
    fallback = FakeProvider(ProviderName.OPENROUTER, tokens=5)
    gateway = AIOrchestrator(primary, fallback, budget=budget)
    response = await gateway.probe_provider(0)
    assert response.provider == ProviderName.NVIDIA_NIM
    assert len(primary.requests) == 1 and not fallback.requests
    record = await accounting_db.ai_calls.find_one({})
    assert record["stage"] == "preflight" and record["tokens_used"] == 4


@pytest.mark.asyncio
async def test_reported_usage_is_never_capped_or_invented(accounting_db):
    session_id, budget = await create_budget(accounting_db, calls=4, tokens=2000)
    provider = FakeProvider(ProviderName.NVIDIA_NIM, tokens=2400)
    gateway = AIOrchestrator(provider, max_retries_per_provider=0, budget=budget)
    await gateway.generate(GenerationRequest(prompt="hello", max_tokens=20))
    session = await accounting_db.sessions.find_one({"_id": session_id})
    assert session["ai_usage"]["actual_tokens"] == 2400
    assert session["ai_usage"]["reservation_overruns"] == 1
    assert (await accounting_db.ai_calls.find_one({}))["reservation_exceeded"] is True
    with pytest.raises(ProviderError) as exc:
        await gateway.generate(GenerationRequest(prompt="hello", max_tokens=20))
    assert exc.value.code == "budget_exhausted"


@pytest.mark.asyncio
async def test_openai_compatible_provider_reports_missing_usage_as_none(monkeypatch):
    from app.ai.providers.openai_compat import OpenAICompatProvider

    response = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="{}"), finish_reason="stop")],
                               usage=None, model="fixture-model")
    class Completions:
        async def create(self, **kwargs):
            return response
    client = SimpleNamespace(chat=SimpleNamespace(completions=Completions()))
    provider = OpenAICompatProvider(name="compatible", base_url="http://localhost:9999/v1",
                                    api_key=None, default_model="fixture-model")
    monkeypatch.setattr(provider, "_get_client", lambda: client)
    result = await provider.generate(GenerationRequest(prompt="test", max_tokens=10))
    assert result.tokens_used is None and result.completion_tokens is None


@pytest.mark.asyncio
async def test_cancelled_provider_call_keeps_reservation_and_records_no_usage(accounting_db):
    session_id, budget = await create_budget(accounting_db)
    started = asyncio.Event()
    class SlowProvider(FakeProvider):
        async def generate(self, request):
            started.set()
            await asyncio.Event().wait()
    gateway = AIOrchestrator(SlowProvider(ProviderName.NVIDIA_NIM), budget=budget)
    task = asyncio.create_task(gateway.generate(GenerationRequest(prompt="hello", max_tokens=20)))
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    session = await accounting_db.sessions.find_one({"_id": session_id})
    assert session["ai_usage"]["unknown_usage_attempts"] == 1
    assert session["ai_usage"]["reserved_tokens"] > 0
    record = await accounting_db.ai_calls.find_one({})
    assert record["error_category"] == "cancelled" and record["tokens_used"] is None


@pytest.mark.asyncio
async def test_completed_session_allows_analysis_but_not_new_generation(accounting_db):
    session_id, budget = await create_budget(accounting_db)
    await accounting_db.sessions.update_one({"_id": session_id}, {"$set": {"status": "completed"}})
    provider = FakeProvider(ProviderName.NVIDIA_NIM)
    gateway = AIOrchestrator(provider, budget=budget)
    await gateway.generate(GenerationRequest(prompt="analysis", max_tokens=20, stage="analysis"))
    with pytest.raises(ProviderError) as exc:
        await gateway.generate(GenerationRequest(prompt="generation", max_tokens=20, stage="generation"))
    assert exc.value.code == "budget_unavailable"
    assert len(provider.requests) == 1
