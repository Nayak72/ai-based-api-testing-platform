"""Regression tests for limitations closed after the first V2.2 pass."""
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from bson import ObjectId

mongomock_motor = pytest.importorskip("mongomock_motor")


@pytest.mark.asyncio
async def test_pre_v22_snapshots_upgrade_only_when_nothing_recorded_changed(monkeypatch):
    from app.agents.pipeline import upgrade_snapshot
    from app.db import mongo

    database = mongomock_motor.AsyncMongoMockClient()["snapshots"]
    monkeypatch.setattr(mongo, "_db", database)
    current = {"enabled": False, "provider": None, "max_calls": 60, "generation_strategy": "gap_based"}
    old = {"enabled": False, "provider": None, "max_calls": 60}
    changed = {"enabled": False, "provider": None, "max_calls": 10}
    for snapshot, expected in ((old, True), (changed, False), (None, False)):
        doc = {"_id": ObjectId(), "ai_config_snapshot": snapshot}
        await database.sessions.insert_one(dict(doc))
        assert await upgrade_snapshot(doc, snapshot, current) is expected
        stored = await database.sessions.find_one({"_id": doc["_id"]})
        assert stored["ai_config_snapshot"] == (current if expected else snapshot)


@pytest.mark.asyncio
async def test_cleanup_runs_after_a_failed_dependent_but_not_without_setup():
    from app.db.models import RunConfig, TestCaseInDB
    from app.executor.evidence import undispatched
    from app.executor.runner import RunContext
    from app.executor.workflows import run_workflow_cases, validate_workflow_suite

    def make(title, method, path, **metadata):
        return TestCaseInDB(_id=ObjectId(), spec_id=ObjectId(), endpoint_id=title, category="functional",
                            subcategory="workflow", title=title, description=title,
                            request={"method": method, "path": path}, expected={"status_code": 200},
                            metadata={"generated_by": "deterministic", "generation_prompt_hash": "", "tokens_used": 0,
                                      "request_hash": title, **metadata})

    for setup_status, expected_cleanup in (("passed", "passed"), ("failed", "skipped")):
        setup = make("setup", "POST", "/items")
        dependent = make("dependent", "GET", "/items/1", depends_on=[str(setup.id)])
        cleanup = make("cleanup", "DELETE", "/items/1", depends_on=[str(setup.id)], run_after=[str(dependent.id)])
        cases = [setup, dependent, cleanup]
        assert validate_workflow_suite(cases) == {}
        context = RunContext(ObjectId(), RunConfig())
        order, persisted = [], {}

        async def execute(case, status=setup_status):
            order.append(case.title)
            outcome = {"setup": status, "dependent": "failed"}.get(case.title, "passed")
            result = undispatched(case, context, outcome, None)
            return result

        async def persist(result):
            persisted[result.endpoint_id] = result.status
            return True

        async def cancelled():
            return False

        await run_workflow_cases(cases=cases, scheduled_ids={str(c.id) for c in cases}, existing=[],
                                 budget_skipped_ids=set(), context=context, execute=execute, persist=persist,
                                 cancelled=cancelled, concurrency=3)
        assert persisted["cleanup"] == expected_cleanup
        if expected_cleanup == "passed":
            assert order.index("cleanup") > order.index("dependent")
    cyclic = make("a", "GET", "/a")
    other = make("b", "GET", "/b", run_after=[str(cyclic.id)])
    cyclic.metadata.run_after = [str(other.id)]
    assert validate_workflow_suite([cyclic, other]), "ordering cycles are rejected"


@pytest.mark.asyncio
async def test_comprehensive_strategy_sends_uncovered_checks_first(monkeypatch):
    import app.generators.orchestrator as generation
    from app.config import Settings
    from app.db.repositories import spec_repository

    spec = {"paths": {"/orders": {"post": {
        "security": [{"bearer": []}],
        "requestBody": {"required": True, "content": {"application/json": {"schema": {
            "type": "object", "required": ["item"], "properties": {"item": {"type": "string", "maxLength": 20}}}}}},
        "responses": {"201": {"description": "Created"}, "400": {"description": "Bad"}, "401": {"description": "No"}}}}}}
    settings = Settings(_env_file=None, ai_enabled=False, rag_enabled=False, ai_generation_strategy="comprehensive",
                        generation_cache_enabled=False)
    settings.ai_enabled = True
    monkeypatch.setattr(generation, "get_settings", lambda: settings)
    monkeypatch.setattr(spec_repository, "get_by_id", AsyncMock(return_value=SimpleNamespace(parsed_spec=spec)))
    orchestrator = generation.GenerationOrchestrator()
    requested = []

    async def enhance(**kwargs):
        requested.append([gap.check_id for gap in kwargs["gaps"]])
        from app.generators.enhancer import EnhancementResult
        return EnhancementResult()

    orchestrator.enhancer.enhance = enhance
    from app.assessment.context import build_assessment_context
    session = {"_id": ObjectId(), "auth_type": "bearer", "auth_token_encrypted": "x", "intensity": "standard",
               "plan": {"endpoints": [{"endpoint_id": "post_orders", "categories": ["functional", "malformed", "edge", "security"]}]}}
    context = build_assessment_context(session, SimpleNamespace(parsed_spec=spec, auth_config=None), user_id="u",
                                       settings=settings)
    await orchestrator.generate_for_spec(str(ObjectId()), str(ObjectId()), [], dry_run=True, context=context)
    await orchestrator.close()
    assert requested[0] == ["security.mass_assignment"], "the only uncovered check is requested before covered ones"


def test_extended_schema_keywords_validate_and_generate():
    from app.agents.suite_review import _schema_errors
    from app.generators.values import boundary_variants, synthesize

    schema = {"type": "object", "required": ["payment", "amount", "tags"], "minProperties": 3, "properties": {
        "payment": {"oneOf": [{"type": "object", "required": ["card"], "properties": {"card": {"type": "string", "minLength": 12}}},
                              {"type": "object", "required": ["iban"], "properties": {"iban": {"type": "string"}}}]},
        "amount": {"type": "number", "exclusiveMinimum": 0, "multipleOf": 0.5},
        "tags": {"type": "array", "minItems": 2, "uniqueItems": True, "items": {"type": "string", "maxLength": 5}},
        "version": {"const": "v1"}}}
    result = synthesize(schema, "body")
    assert result.ok and _schema_errors(result.value, schema, "body") == []
    assert len(set(result.value["tags"])) == 2 and result.value["amount"] > 0
    assert _schema_errors({**result.value, "tags": ["a", "a"]}, schema, "body")
    assert {(v.value, v.valid) for v in boundary_variants({"type": "integer", "exclusiveMaximum": 10}, "n")} == {(9, True), (10, False)}
    assert not synthesize({"type": "string", "pattern": "^[A-Z]+$"}, "code").ok, "patterns are never evaluated"
