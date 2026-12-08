"""Standalone generation budgets fence owner and job, and account every attempt."""
import asyncio

import mongomock_motor
import pytest
from bson import ObjectId

from app.ai.budget import BudgetError, StandaloneGenerationBudget, token_reservation
from app.ai.metrics import provider_call_metrics_for_scope
from app.ai.orchestrator import AIOrchestrator
from app.ai.providers.base import GenerationRequest, GenerationResponse, ProviderError, ProviderName
from app.db import mongo


class FakeProvider:
    name = ProviderName.NVIDIA_NIM
    default_model = "fixture-model"

    def __init__(self, tokens=10):
        self.tokens = tokens
        self.calls = 0

    async def generate(self, request):
        self.calls += 1
        return GenerationResponse(content="{}", provider=self.name, model=self.default_model,
                                  tokens_used=self.tokens, latency_ms=1, raw_response={})


async def setup(monkeypatch, *, calls=2, tokens=10000):
    db = mongomock_motor.AsyncMongoMockClient()["standalone_budget"]
    monkeypatch.setattr(mongo, "_db", db)
    spec_id, owner, job_id = ObjectId(), ObjectId(), "job-one"
    snapshot = {"provider": "nim", "model": "fixture-model", "max_calls": calls, "max_tokens": tokens}
    await db.api_specs.insert_one({"_id": spec_id, "user_id": owner, "test_generation_job_id": job_id,
        "test_generation_status": "running", "test_generation_ai_snapshot": snapshot, "test_generation_ai_usage": {}})
    return db, spec_id, owner, job_id, snapshot, StandaloneGenerationBudget(spec_id, owner, job_id, calls, tokens, snapshot)


@pytest.mark.asyncio
async def test_concurrent_attempts_are_bounded_and_recorded_without_prompt(monkeypatch):
    db, spec_id, owner, job_id, _, budget = await setup(monkeypatch)
    provider = FakeProvider()
    gateway = AIOrchestrator(provider, budget=budget, max_retries_per_provider=0)
    request = GenerationRequest(prompt="private fixture value", max_tokens=10, stage="generation")
    outcomes = await asyncio.gather(*(gateway.generate(request) for _ in range(8)), return_exceptions=True)
    assert provider.calls == 2
    assert sum(isinstance(value, GenerationResponse) for value in outcomes) == 2
    assert all(value.code == "budget_exhausted" for value in outcomes if isinstance(value, ProviderError))
    calls = await db.ai_calls.find({}).to_list(length=10)
    assert len(calls) == 2 and "private fixture value" not in str(calls)
    assert all(call["generation_job_id"] == job_id and call["user_id"] == str(owner) for call in calls)
    state = await db.api_specs.find_one({"_id": spec_id})
    assert state["test_generation_ai_usage"]["attempts"] == 2
    assert state["test_generation_ai_usage"]["actual_tokens"] == 20
    metrics = await provider_call_metrics_for_scope({"generation_job_id": job_id, "spec_id": str(spec_id),
        "user_id": str(owner), "generation_scope": "standalone"}, "generation", "standalone_job_ledger")
    assert metrics["provider_attempts"] == metrics["completed_provider_calls"] == 2


@pytest.mark.asyncio
async def test_unknown_usage_remains_reserved_and_wrong_owner_is_rejected(monkeypatch):
    request = GenerationRequest(prompt="hello", max_tokens=10, stage="generation")
    db, spec_id, owner, job_id, snapshot, budget = await setup(monkeypatch, tokens=token_reservation(request))
    gateway = AIOrchestrator(FakeProvider(tokens=None), budget=budget, max_retries_per_provider=0)
    await gateway.generate(request)
    with pytest.raises(ProviderError) as exc:
        await gateway.generate(request)
    assert exc.value.code == "budget_exhausted"
    doc = await db.api_specs.find_one({"_id": spec_id})
    assert doc["test_generation_ai_usage"]["reserved_tokens"] == token_reservation(request)
    assert "actual_tokens" not in doc["test_generation_ai_usage"]
    wrong = StandaloneGenerationBudget(spec_id, ObjectId(), job_id, 2, 10000, snapshot)
    with pytest.raises(BudgetError) as denied:
        await wrong.start_attempt(request, requested_provider="nim", requested_model="fixture-model",
                                  provider="nim", model="fixture-model", retry_count=0, fallback=False)
    assert denied.value.code == "budget_unavailable"


@pytest.mark.asyncio
async def test_replaced_job_cannot_spend_or_modify_replacement_usage(monkeypatch):
    db, spec_id, _, _, _, budget = await setup(monkeypatch)
    request = GenerationRequest(prompt="hello", max_tokens=10, stage="generation")
    call_id, reserved = await budget.start_attempt(request, requested_provider="nim", requested_model="fixture-model",
        provider="nim", model="fixture-model", retry_count=0, fallback=False)
    await db.api_specs.update_one({"_id": spec_id}, {"$set": {"test_generation_job_id": "new-job",
        "test_generation_ai_usage": {"attempts": 0, "reserved_tokens": 0}}})
    with pytest.raises(BudgetError):
        await budget.start_attempt(request, requested_provider="nim", requested_model="fixture-model",
                                   provider="nim", model="fixture-model", retry_count=0, fallback=False)
    with pytest.raises(BudgetError):
        await budget.finish_attempt(call_id, reserved, duration_ms=1, tokens_used=5,
                                    actual_model="fixture-model", error_category=None)
    state = await db.api_specs.find_one({"_id": spec_id})
    assert state["test_generation_ai_usage"] == {"attempts": 0, "reserved_tokens": 0}
    assert (await db.ai_calls.find_one({"_id": call_id}))["tokens_used"] == 5


@pytest.mark.asyncio
async def test_ledger_write_failure_fails_closed_without_provider_dispatch(monkeypatch):
    db, spec_id, _, _, _, budget = await setup(monkeypatch)
    from unittest.mock import AsyncMock
    from types import SimpleNamespace

    monkeypatch.setattr(StandaloneGenerationBudget, "calls", property(lambda self: SimpleNamespace(
        insert_one=AsyncMock(side_effect=RuntimeError("storage failure")))))
    provider = FakeProvider()
    gateway = AIOrchestrator(provider, budget=budget, max_retries_per_provider=0)
    with pytest.raises(ProviderError) as exc:
        await gateway.generate(GenerationRequest(prompt="private", max_tokens=10, stage="generation"))
    assert exc.value.code == "budget_unavailable" and provider.calls == 0
    state = await db.api_specs.find_one({"_id": spec_id})
    assert state["test_generation_ai_usage"]["attempts"] == 1
    assert state["test_generation_ai_usage"]["reserved_tokens"] > 0
