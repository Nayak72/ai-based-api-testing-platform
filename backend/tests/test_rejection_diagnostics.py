"""Rejected AI candidates are counted without retaining their contents."""
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import mongomock_motor
import pytest
from bson import ObjectId
from fastapi import BackgroundTasks, HTTPException

from app.db import mongo
from app.generators.diagnostics import merge_diagnostics


def test_diagnostics_discard_untrusted_fields_and_are_bounded():
    result = merge_diagnostics(None, {"raw_model_scenarios": 5, "unknown_responses": 1,
        "raw_model_text": "private-secret", "reason_counts": {"invalid_structure": 1, "private-secret": 99},
        "semantically_rejected": -3})
    assert result["raw_model_scenarios"] == 5 and result["semantically_rejected"] == 0
    assert result["reason_counts"] == {"invalid_structure": 1}
    assert "private-secret" not in str(result)


@pytest.mark.asyncio
async def test_enhancer_never_returns_raw_rejection_errors(monkeypatch):
    from app.generators.enhancer import EndpointEnhancer

    class FakeAI:
        async def generate(self, request, validator):
            response = SimpleNamespace(content=json.dumps({"scenarios": [{"anything": "secret"}]}),
                provider="fixture", model="fixture", raw_response={}, completion_tokens=None, tokens_used=None)
            return response, validator(response)

    enhancer = EndpointEnhancer(FakeAI())
    def invalid(*args, **kwargs):
        raise ValueError("raw private-secret from model")
    monkeypatch.setattr(enhancer, "_to_case", invalid)
    result = await enhancer.enhance(spec_id=ObjectId(), endpoint={"endpoint_id": "get_items", "method": "GET",
        "path": "/items", "responses": {"200": {}}}, gaps=[], baseline=[], identities={}, fixtures={},
        passages=[], max_cases=1, knowledge_version=None)
    assert result.raw_scenarios == 1
    assert result.rejected == [{"index": 0, "code": "invalid_structure"}]
    assert "private-secret" not in str(result)


@pytest.mark.asyncio
async def test_first_batch_diagnostics_survive_a_later_provider_failure(monkeypatch):
    from app.config import Settings
    from app.db.models import TestCaseCreate
    from app.db.repositories import test_case_repository
    from app.generators import orchestrator as module

    settings = Settings(_env_file=None, ai_enabled=False, rag_enabled=False, generation_cache_enabled=False)
    settings.ai_max_calls_per_endpoint = 2
    settings.ai_max_additional_cases_per_endpoint = 3
    monkeypatch.setattr(module, "get_settings", lambda: settings)
    worker = module.GenerationOrchestrator()
    spec = ObjectId()
    def case(title):
        return TestCaseCreate(spec_id=spec, endpoint_id="get_items", category="functional", subcategory="success",
            title=title, description="private-secret", request={"method": "GET", "path": "/items"},
            expected={"status_code": 200}, metadata={"generated_by": "fixture", "generation_prompt_hash": "x",
            "tokens_used": None, "request_hash": title})
    worker.enhancer.enhance = AsyncMock(side_effect=[SimpleNamespace(cases=[case("good"), case("bad")],
        rejected=[{"code": "invalid_structure"}], raw_scenarios=3, provider="fixture", model="fixture",
        total_tokens=1, prompt_tokens=1, completion_tokens=0), TimeoutError()])
    monkeypatch.setattr(test_case_repository, "bulk_upsert", AsyncMock(return_value=1))
    monkeypatch.setattr(module, "build_matrix", lambda checks, cases, accepted: cases)
    gaps = [SimpleNamespace(check_id="first"), SimpleNamespace(check_id="second")]
    monkeypatch.setattr(module, "coverage_gaps", lambda matrix, checks, strategy: gaps[1:] if matrix else gaps)
    context = SimpleNamespace(provider_configuration_snapshot={}, specification_hash="h", available_identity_references={},
                              declared_fixtures={})
    validation = SimpleNamespace(validate=lambda value: ["private-secret violates contract"] if value["title"] == "bad" else [])
    record = {"generation_cache_lookups": 0, "generation_cache_hits": 0, "ai_calls": 0, "tokens": 0,
              "prompt_tokens": None, "completion_tokens": None, "generated_cases": 0, "duplicate_cases": 0}
    events, stored = [], []
    async def report(*args): events.append(args[-1])
    try:
        with pytest.raises(TimeoutError):
            await worker._enhance(endpoint={"endpoint_id": "get_items", "method": "GET", "path": "/items"},
                context=context, validation=validation, uncovered={"first", "second"}, spec_obj_id=spec,
                session_id=None, unit_id=None, user_id="owner", gaps=gaps, checks=[], baseline=[], accepted=set(),
                rejected=set(), reasons={}, record=record, timings=module.Timings(), activity={}, cancel_token=None,
                force_regenerate=True, knowledge_version=None, report=report, stored=stored, unit=None, dry_run=False, notes=[])
        delta = next(event["ai_rejection_delta"] for event in events if "ai_rejection_delta" in event)
        assert (delta["raw_model_scenarios"], delta["structurally_rejected"], delta["semantically_rejected"]) == (3, 1, 1)
        assert delta["reason_counts"] == {"invalid_structure": 1, "contract_or_safety": 1}
        assert "private-secret" not in str(delta)
        assert len(stored) == 1 and test_case_repository.bulk_upsert.await_count == 1
    finally:
        await worker.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure,expected", [
    ("preflight", "preflight_failures"), ("budget", "admission_failures"), ("timeout", "unknown_responses")])
async def test_enhancement_failures_distinguish_preflight_admission_and_unknown(monkeypatch, failure, expected):
    from app.ai.providers.base import ProviderError, ProviderName
    from app.config import Settings
    from app.generators.enhancer import PromptBuildError
    from app.generators import orchestrator as module

    settings = Settings(_env_file=None, ai_enabled=False, rag_enabled=False, generation_cache_enabled=False)
    monkeypatch.setattr(module, "get_settings", lambda: settings)
    worker = module.GenerationOrchestrator()
    failures = {"preflight": PromptBuildError("private preflight input"),
                "budget": ProviderError(ProviderName.NVIDIA_NIM, "budget_exhausted", "private budget detail"),
                "timeout": TimeoutError("private provider detail")}
    worker.enhancer.enhance = AsyncMock(side_effect=failures[failure])
    monkeypatch.setattr(module, "build_matrix", lambda *args: [])
    monkeypatch.setattr(module, "coverage_gaps", lambda *args, **kwargs: [SimpleNamespace(check_id="open")])
    context = SimpleNamespace(provider_configuration_snapshot={}, specification_hash="h", available_identity_references={},
                              declared_fixtures={})
    record = {"generation_cache_lookups": 0, "generation_cache_hits": 0, "ai_calls": 0, "tokens": 0,
              "prompt_tokens": None, "completion_tokens": None, "generated_cases": 0, "duplicate_cases": 0}
    events = []
    async def report(*args): events.append(args[-1])
    try:
        with pytest.raises(type(failures[failure])):
            await worker._enhance(endpoint={"endpoint_id": "get_items", "method": "GET", "path": "/items"},
                context=context, validation=SimpleNamespace(validate=lambda value: []), uncovered={"open"},
                spec_obj_id=ObjectId(), session_id=None, unit_id=None, user_id="owner",
                gaps=[SimpleNamespace(check_id="open")], checks=[], baseline=[], accepted=set(), rejected=set(),
                reasons={}, record=record, timings=module.Timings(), activity={}, cancel_token=None,
                force_regenerate=True, knowledge_version=None, report=report, stored=[], unit=None, dry_run=False, notes=[])
        delta = next(event["ai_rejection_delta"] for event in events if "ai_rejection_delta" in event)
        assert delta == {expected: 1} and record["ai_rejection_diagnostics"][expected] == 1
        assert "private" not in str(record["ai_rejection_diagnostics"])
    finally:
        await worker.close()


@pytest.mark.asyncio
async def test_prompt_failure_is_distinguished_before_calling_provider(monkeypatch):
    from app.generators.enhancer import EndpointEnhancer, PromptBuildError

    ai = SimpleNamespace(generate=AsyncMock())
    enhancer = EndpointEnhancer(ai)
    def fail(**kwargs):
        raise ValueError("context cannot fit")
    monkeypatch.setattr(enhancer, "build_prompt_result", fail)
    with pytest.raises(PromptBuildError):
        await enhancer.enhance(spec_id=ObjectId(), endpoint={}, gaps=[], baseline=[], identities={},
                               fixtures={}, passages=[], max_cases=1, knowledge_version=None)
    ai.generate.assert_not_awaited()


@pytest.mark.asyncio
async def test_job_persists_only_fenced_aggregate_diagnostics(monkeypatch):
    from app.api.routes import test_cases as route
    from app.api.schemas.test_cases import TestCaseGenerateRequest

    db = mongomock_motor.AsyncMongoMockClient()["candidate_job"]
    monkeypatch.setattr(mongo, "_db", db)
    spec_id, owner = ObjectId(), ObjectId()
    await db.api_specs.insert_one({"_id": spec_id, "user_id": owner})
    monkeypatch.setattr(route.spec_repository, "get_by_id", AsyncMock(return_value=SimpleNamespace(status="ready")))

    class Generator:
        def __init__(self, **kwargs): pass
        async def generate_for_spec(self, **kwargs):
            await kwargs["progress_callback"]("endpoint", "progress", "private-secret", {"ai_rejection_delta": {
                "raw_model_scenarios": 3, "structurally_rejected": 1, "semantically_rejected": 1,
                "raw_model_text": "private-secret", "reason_counts": {"invalid_structure": 1,
                    "identity_unavailable": 1, "private-secret": 1}}})
            await kwargs["progress_callback"]("endpoint", "progress", "error", {"ai_rejection_delta": {"unknown_responses": 1}})
            return {"total": 1, "failed": 0, "metrics": {"validated_cases": 0}, "degraded": 0}
        async def close(self): pass

    monkeypatch.setattr(route, "GenerationOrchestrator", Generator)
    tasks = BackgroundTasks()
    await route.generate_test_cases(str(spec_id), owner, TestCaseGenerateRequest(), tasks)
    await tasks()
    row = await db.api_specs.find_one({"_id": spec_id})
    diag = row["test_generation_summary"]["ai_rejection_diagnostics"]
    assert (diag["raw_model_scenarios"], diag["structurally_rejected"], diag["semantically_rejected"], diag["unknown_responses"]) == (3, 1, 1, 1)
    assert diag["reason_counts"] == {"invalid_structure": 1, "identity_unavailable": 1}
    assert "private-secret" not in str(row)


@pytest.mark.asyncio
async def test_session_suite_diagnostics_are_owner_scoped_and_sanitized(monkeypatch):
    from app.api.routes.sessions import _review_suite_locked
    from app.db.repositories import spec_repository, test_case_repository

    db = mongomock_motor.AsyncMongoMockClient()["candidate_session"]
    monkeypatch.setattr(mongo, "_db", db)
    monkeypatch.setattr(test_case_repository, "_collection", db.test_cases)
    owner, other, session, spec = ObjectId(), ObjectId(), ObjectId(), ObjectId()
    await db.sessions.insert_one({"_id": session, "user_id": owner, "spec_id": spec, "suite_version": 1})
    await db.generation_units.insert_many([
        {"session_id": str(session), "ai_rejection_diagnostics": {"raw_model_scenarios": 2,
         "reason_counts": {"invalid_structure": 1, "private-secret": 99}}},
        {"session_id": str(ObjectId()), "ai_rejection_diagnostics": {"raw_model_scenarios": 40}},
    ])
    monkeypatch.setattr(spec_repository, "get_by_id", AsyncMock(return_value=SimpleNamespace(parsed_spec={"paths": {}}, auth_config=None)))
    result = await _review_suite_locked(str(session), owner)
    assert result["ai_rejection_diagnostics"]["raw_model_scenarios"] == 2
    assert result["ai_rejection_diagnostics"]["reason_counts"] == {"invalid_structure": 1}
    assert "private-secret" not in str(result)
    with pytest.raises(HTTPException) as denied:
        await _review_suite_locked(str(session), other)
    assert denied.value.status_code == 404
