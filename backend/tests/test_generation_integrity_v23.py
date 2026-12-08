"""Regression tests for generation scope and durable incremental enhancement."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from bson import ObjectId

from app.config import Settings
from app.db.models import TestCaseCreate
from app.db.repositories.test_cases import TestCaseRepository
from app.generators.orchestrator import GenerationOrchestrator, Timings


def case(spec_id, session_id=None):
    return TestCaseCreate(spec_id=spec_id, session_id=session_id, endpoint_id="get_items", category="functional",
                          subcategory="success", title="Get items", description="Documented success",
                          request={"method": "GET", "path": "/items"}, expected={"status_code": 200},
                          metadata={"generated_by": "test", "generation_prompt_hash": "x", "tokens_used": None,
                                    "request_hash": "sha256:case"})


@pytest.mark.asyncio
async def test_standalone_upserts_are_always_scoped_to_null_session():
    repo = TestCaseRepository()
    spec_id = ObjectId()
    item = case(spec_id)
    doc = {**item.model_dump(), "_id": ObjectId()}
    collection = SimpleNamespace(find_one_and_update=AsyncMock(return_value=doc), bulk_write=AsyncMock(
        return_value=SimpleNamespace(upserted_count=1, modified_count=0)))
    repo._collection = collection
    await repo.upsert(item)
    assert collection.find_one_and_update.await_args.args[0]["session_id"] is None
    await repo.bulk_upsert([item, case(spec_id, "session-1")])
    operations = collection.bulk_write.await_args.args[0]
    assert operations[0]._filter["session_id"] is None
    assert operations[1]._filter["session_id"] == "session-1"


@pytest.mark.asyncio
async def test_first_enhancement_batch_survives_second_provider_failure(monkeypatch):
    import app.generators.orchestrator as module
    from app.db.repositories import test_case_repository

    settings = Settings(_env_file=None, ai_enabled=False, rag_enabled=False, generation_cache_enabled=False)
    settings.ai_max_calls_per_endpoint = 2
    settings.ai_max_additional_cases_per_endpoint = 3
    monkeypatch.setattr(module, "get_settings", lambda: settings)
    orchestrator = GenerationOrchestrator()
    item = case(ObjectId())
    first = SimpleNamespace(cases=[item], provider="mock", model="mock", total_tokens=10,
                            prompt_tokens=5, completion_tokens=5)
    orchestrator.enhancer.enhance = AsyncMock(side_effect=[first, TimeoutError("mock timeout")])
    monkeypatch.setattr(test_case_repository, "bulk_upsert", AsyncMock(return_value=1))
    monkeypatch.setattr(module, "build_matrix", lambda checks, cases, accepted: cases)
    gaps = [SimpleNamespace(check_id="one"), SimpleNamespace(check_id="two")]
    monkeypatch.setattr(module, "coverage_gaps", lambda matrix, checks, strategy: gaps[1:] if matrix else gaps)
    context = SimpleNamespace(provider_configuration_snapshot={}, specification_hash="spec", available_identity_references={},
                              declared_fixtures={})
    saved = []
    record = {"generation_cache_lookups": 0, "generation_cache_hits": 0, "ai_calls": 0,
              "tokens": 0, "prompt_tokens": None, "completion_tokens": None, "generated_cases": 0,
              "duplicate_cases": 0}
    validation = SimpleNamespace(validate=lambda value: [])
    report = AsyncMock()
    with pytest.raises(TimeoutError):
        await orchestrator._enhance(endpoint={"endpoint_id": "get_items", "method": "GET", "path": "/items"},
            context=context, validation=validation, uncovered={"one", "two"}, spec_obj_id=item.spec_id,
            session_id=None, unit_id=None, user_id="owner", gaps=gaps, checks=[], baseline=[], accepted=set(),
            rejected=set(), reasons={}, record=record, timings=Timings(), activity={}, cancel_token=None,
            force_regenerate=True, knowledge_version="v1", report=report, stored=saved, unit=None,
            dry_run=False, notes=[])
    assert saved == [item]
    assert test_case_repository.bulk_upsert.await_count == 1
    assert orchestrator.enhancer.enhance.await_count == 2
    await orchestrator.close()


def test_prompt_omits_unseen_sources_and_never_serializes_fixture_values():
    from app.generators.enhancer import EndpointEnhancer
    chunks = [SimpleNamespace(id=f"chunk-{i}", text=f"passage {i} " + "x" * 590) for i in range(40)]
    built = EndpointEnhancer(object()).build_prompt_result(
        endpoint={"endpoint_id": "get_items", "method": "GET", "path": "/items", "responses": {"200": {}}},
        gaps=[], baseline=[], identities={}, fixtures={"unusual_identifier": "private-fixture-123"},
        passages=chunks, max_cases=2)
    assert built.omitted_chunk_ids
    assert set(built.supplied_chunk_ids).isdisjoint(built.omitted_chunk_ids)
    assert set(built.supplied_excerpt_hashes) == set(built.supplied_chunk_ids)
    assert all(f'reference id="{item}"' not in built.final_prompt for item in built.omitted_chunk_ids)
    assert "private-fixture-123" not in built.final_prompt


def test_fixture_value_in_optional_context_is_redacted_and_contract_fails_closed():
    from app.generators.enhancer import EndpointEnhancer

    item = case(ObjectId())
    item.title = "Example private-fixture-123"
    chunk = SimpleNamespace(id="safe-id", text="Paragraph mentioning private-fixture-123")
    enhancer = EndpointEnhancer(object())
    args = dict(endpoint={"endpoint_id": "get_items", "method": "GET", "path": "/items", "responses": {"200": {}}},
                gaps=[], baseline=[item], identities={}, fixtures={"unusual": "private-fixture-123"},
                passages=[chunk], max_cases=1)
    built = enhancer.build_prompt_result(**args)
    assert "private-fixture-123" not in built.final_prompt
    assert "[REDACTED]" in built.final_prompt
    args["endpoint"] = {**args["endpoint"], "path": "/items/private-fixture-123"}
    with pytest.raises(ValueError, match="fixture value"):
        enhancer.build_prompt_result(**args)


def test_endpoint_filter_escapes_regex_and_scopes_sources():
    query = TestCaseRepository._spec_query(ObjectId(), ".*", None, None, "template", "cache")
    assert query["endpoint_id"]["$regex"] == r"\.\*"
    assert query["session_id"] is None
    assert query["metadata.generation.cache_hit"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("failed,expected", [(0, "completed_no_cases"), (1, "failed")])
async def test_empty_generation_distinguishes_completed_from_failed(monkeypatch, failed, expected):
    import mongomock_motor
    from fastapi import BackgroundTasks
    from app.api.routes import test_cases as route
    from app.api.schemas.test_cases import TestCaseGenerateRequest
    from app.db import mongo

    db = mongomock_motor.AsyncMongoMockClient()["empty_generation"]
    monkeypatch.setattr(mongo, "_db", db)
    spec_id, owner = ObjectId(), ObjectId()
    await db.api_specs.insert_one({"_id": spec_id, "user_id": owner})
    monkeypatch.setattr(route.spec_repository, "get_by_id", AsyncMock(return_value=SimpleNamespace(status="ready")))
    generator = SimpleNamespace(generate_for_spec=AsyncMock(return_value={"metrics": {"validated_cases": 0},
                                                                            "failed": failed, "degraded": 0}),
                                close=AsyncMock())
    monkeypatch.setattr(route, "GenerationOrchestrator", lambda **kwargs: generator)
    tasks = BackgroundTasks()
    await route.generate_test_cases(str(spec_id), owner, TestCaseGenerateRequest(), tasks)
    await tasks()
    status = await db.api_specs.find_one({"_id": spec_id})
    assert status["test_generation_status"] == expected
    assert "no validated" in status["test_generation_error"].lower()
