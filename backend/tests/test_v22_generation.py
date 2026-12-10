"""V2.2 generation: constraint-aware baselines, gap-driven enhancement, caching, provenance and validation."""
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from bson import ObjectId

from app.agents.suite_review import ValidationContext, _schema_errors
from app.config import Settings
from app.generators.catalogue import evaluate_checks
from app.generators.deterministic import DeterministicGenerator
from app.generators.values import boundary_variants, synthesize

ITEM_SCHEMA = {"type": "object", "required": ["name", "quantity", "tags", "kind", "owner"], "additionalProperties": False,
               "properties": {"name": {"type": "string", "minLength": 8, "maxLength": 12},
                              "quantity": {"type": "integer", "minimum": 5, "maximum": 9},
                              "tags": {"type": "array", "minItems": 2, "maxItems": 3, "items": {"type": "string", "maxLength": 3}},
                              "kind": {"type": "string", "enum": ["book", "pen"]},
                              "owner": {"type": "object", "required": ["email"], "properties": {"email": {"type": "string", "format": "email"}}},
                              "note": {"type": "string", "nullable": True}}}


def items_endpoint(**extra):
    endpoint = {"endpoint_id": "post_items", "method": "POST", "path": "/items", "parameters": [],
                "path_parameters": [], "request_body": {"required": True, "content": {"application/json": {"schema": ITEM_SCHEMA}}},
                "request_schema": ITEM_SCHEMA, "security_requirements": [],
                "responses": {"201": {"description": "Created", "content": {"application/json": {"schema": {
                    "type": "object", "required": ["id"], "properties": {"id": {"type": "string"}}}}}},
                              "422": {"description": "Invalid"}}}
    endpoint.update(extra)
    return endpoint


def test_synthesized_values_satisfy_documented_constraints():
    result = synthesize(ITEM_SCHEMA, "body")
    assert result.ok and _schema_errors(result.value, ITEM_SCHEMA, "body") == []
    assert 8 <= len(result.value["name"]) <= 12 and 5 <= result.value["quantity"] <= 9
    assert len(result.value["tags"]) == 2 and result.value["kind"] == "book" and "@" in result.value["owner"]["email"]
    assert "note" not in result.value, "optional properties are not invented"
    assert synthesize({"type": "string", "maxLength": 3}).value == "sam"
    assert synthesize({"type": "integer", "maximum": -4}).value == -4
    assert synthesize({"type": "string", "example": "ok-1", "maxLength": 4}).source == "example"
    assert synthesize({"type": "integer", "default": 99, "maximum": 10}).value == 1, "an invalid default is not used"


@pytest.mark.parametrize("schema,name", [({"type": "string", "pattern": "^[A-Z]{3}$"}, "code"),
                                         ({"type": "string"}, "password"),
                                         ({"type": "string", "format": "uri"}, "callback")])
def test_values_that_cannot_be_generated_reliably_require_a_fixture(schema, name):
    result = synthesize(schema, name)
    assert not result.ok and result.reason and result.fixtures == [name]


def test_boundaries_cover_both_sides_of_documented_limits():
    numeric = {(v.value, v.valid) for v in boundary_variants({"type": "integer", "minimum": 1, "maximum": 100}, "limit")}
    assert numeric == {(1, True), (0, False), (100, True), (101, False)}
    strings = {(len(v.value), v.valid) for v in boundary_variants({"type": "string", "minLength": 2, "maxLength": 4}, "s")}
    assert strings == {(2, True), (1, False), (4, True), (5, False)}
    assert {(len(v.value), v.valid) for v in boundary_variants(ITEM_SCHEMA["properties"]["tags"], "tags")} == \
        {(2, True), (1, False), (3, True), (4, False)}


def test_deterministic_cases_are_valid_bounded_and_structured():
    endpoint = items_endpoint()
    checks = evaluate_checks(endpoint, categories=["functional", "malformed", "edge"])
    result = DeterministicGenerator().generate_for_checks(spec_id=ObjectId(), endpoint=endpoint, checks=checks)
    validation = ValidationContext(endpoints={"post_items": endpoint}, identities={"primary": True, "secondary": False, "anonymous": True})
    by_intent = {}
    for case in result.cases:
        assert validation.validate({**case.model_dump(), "id": "x"}, check_plan=False) == [], case.title
        by_intent.setdefault(case.metadata.scenario_intent, []).append(case)
    assert len(result.cases) <= 12 and len({c.metadata.request_hash for c in result.cases}) == len(result.cases)
    assert by_intent["positive.documented_success"][0].expected.allowed_status_codes == [201]
    missing = by_intent["negative.missing_required"]
    assert {c.metadata.negative_target for c in missing} == {"name", "quantity"}
    assert all(c.expected.allowed_status_codes == [422] for c in missing)
    assert by_intent["negative.boundary_violation"] and by_intent["edge.boundary_valid"]
    assert all(c.metadata.coverage_check_ids for c in result.cases)


def test_missing_path_fixture_is_identified_before_generation_and_blocks_execution():
    endpoint = {"endpoint_id": "get_items_id", "method": "GET", "path": "/items/{id}", "security_requirements": [],
                "parameters": [{"name": "id", "in": "path", "required": True, "schema": {"type": "string"}}],
                "path_parameters": [{"name": "id", "in": "path", "required": True, "schema": {"type": "string"}}],
                "responses": {"200": {"description": "ok"}}}
    checks = evaluate_checks(endpoint, categories=["functional"])
    success = next(c for c in checks if c.check_id == "functional.documented_success")
    assert success.status == "requires_fixture" and success.required_fixtures == ["id"]
    case = DeterministicGenerator().generate_for_checks(spec_id=ObjectId(), endpoint=endpoint, checks=checks).cases[0]
    context = ValidationContext(endpoints={"get_items_id": endpoint}, identities={"primary": True})
    assert case.metadata.required_fixtures == ["id"]
    assert any("fixture" in error for error in context.validate({**case.model_dump(), "id": "x"}, check_plan=False))
    declared = ValidationContext(endpoints={"get_items_id": endpoint}, identities={"primary": True}, declared_fixtures={"id": "item-7"})
    fixed = DeterministicGenerator().generate_for_checks(spec_id=ObjectId(), endpoint=endpoint,
                                                         checks=evaluate_checks(endpoint, categories=["functional"], fixtures={"id": "item-7"}),
                                                         fixtures={"id": "item-7"}).cases[0]
    assert fixed.request.path == "/items/item-7" and declared.validate({**fixed.model_dump(), "id": "x"}, check_plan=False) == []


def test_generation_and_approval_validation_agree_for_the_same_session():
    endpoint = {"endpoint_id": "get_secret", "method": "GET", "path": "/secret", "parameters": [], "path_parameters": [],
                "security_requirements": [{"bearer": []}], "responses": {"200": {"description": "ok"}, "401": {"description": "no"}}}
    spec = SimpleNamespace(parsed_spec={"paths": {"/secret": {"get": {"security": [{"bearer": []}],
                                                                       "responses": {"200": {"description": "ok"}, "401": {"description": "no"}}}}}},
                           auth_config=None)
    session = {"_id": ObjectId(), "intensity": "standard", "plan": {"endpoints": [{"endpoint_id": "get_secret", "categories": ["functional", "security"]}]}}
    from app.assessment.context import build_assessment_context
    context = build_assessment_context(session, spec, user_id="u", settings=Settings(_env_file=None, ai_enabled=False))
    generation_view = context.validation_context()
    approval_view = ValidationContext.from_session(session, spec)
    checks = context.checks_for("get_secret")
    assert {c.check_id: c.status for c in checks}["functional.documented_success"] == "requires_identity"
    cases = DeterministicGenerator().generate_for_checks(spec_id=ObjectId(), endpoint=endpoint,
                                                         checks=evaluate_checks(endpoint, categories=["functional", "security"],
                                                                                identities={"primary": True, "anonymous": True})).cases
    for case in cases:
        data = {**case.model_dump(), "id": "x"}
        assert generation_view.validate(data) == approval_view.validate(data)
    anonymous = next(c for c in cases if c.metadata.identity == "anonymous")
    assert generation_view.validate({**anonymous.model_dump(), "id": "x"}) == []


def make_orchestrator(monkeypatch, *, strategy="gap_based", ai=True, spec=None, cache=None, rag=False):
    import app.generators.orchestrator as generation
    from app.db.repositories import spec_repository

    settings = Settings(_env_file=None, ai_enabled=False, rag_enabled=rag, ai_generation_strategy=strategy,
                        generation_cache_enabled=cache is not None)
    settings.ai_enabled = ai
    monkeypatch.setattr(generation, "get_settings", lambda: settings)
    monkeypatch.setattr(spec_repository, "get_by_id", AsyncMock(return_value=SimpleNamespace(parsed_spec=spec)))
    return generation.GenerationOrchestrator(generation_cache=cache), settings


SECURED_SPEC = {"paths": {"/orders": {"post": {
    "security": [{"bearer": []}],
    "requestBody": {"required": True, "content": {"application/json": {"schema": {
        "type": "object", "required": ["item"], "properties": {"item": {"type": "string", "maxLength": 20}}}}}},
    "responses": {"201": {"description": "Created"}, "400": {"description": "Bad"}, "401": {"description": "No auth"}}}}}}


def provider_response(scenarios, tokens=42, model="fixture-model"):
    from app.ai.providers.base import GenerationResponse, ProviderName
    return GenerationResponse(content=json.dumps({"scenarios": scenarios}), provider=ProviderName.NVIDIA_NIM, model=model,
                              tokens_used=tokens, latency_ms=3, raw_response={"usage": {"prompt_tokens": 30, "completion_tokens": 12}})


MASS_ASSIGNMENT = {"scenario_intent": "security.mass_assignment", "coverage_check_ids": ["security.mass_assignment"],
                   "required_identity": "primary", "title": "Undocumented role property", "description":
                   "Mass assignment probe adding a privileged role property", "negative_target": None,
                   "request_template": {"method": "POST", "path": "/orders", "body": {"item": "pen", "role": "admin"}},
                   "expected_outcomes": {"allowed_status_codes": [400, 201]},
                   "assertion_suggestions": [{"type": "json_path", "path": "$.role", "operator": "ne", "value": "admin"},
                                             {"type": "json_path", "path": "$.x", "operator": "matches", "value": ".*"}],
                   "referenced_knowledge_ids": ["supplied-1", "invented-9"]}


@pytest.mark.asyncio
async def test_existing_baseline_coverage_suppresses_ai_requests(monkeypatch):
    spec = {"paths": {"/items": {"get": {"responses": {"200": {"description": "OK"}}}}}}
    orchestrator, _ = make_orchestrator(monkeypatch, spec=spec)
    orchestrator.enhancer.enhance = AsyncMock(side_effect=AssertionError("no gaps: AI must not be called"))
    outcome = await orchestrator.generate_for_spec(str(ObjectId()), str(ObjectId()), ["functional"], dry_run=True)
    assert outcome["metrics"]["ai_calls"] == 0 and outcome["done"] == 1 and outcome["metrics"]["baseline_check_coverage"] == 100.0
    await orchestrator.close()


@pytest.mark.asyncio
async def test_gap_enhancement_respects_limits_provenance_and_references(monkeypatch):
    orchestrator, settings = make_orchestrator(monkeypatch, spec=SECURED_SPEC)
    settings.ai_max_calls_per_endpoint = 2
    settings.ai_max_additional_cases_per_endpoint = 1
    requests = []

    async def generate(request, validator=None):
        requests.append(request)
        response = provider_response([MASS_ASSIGNMENT, {**MASS_ASSIGNMENT, "title": "Second", "request_template":
                                                        {"method": "POST", "path": "/orders", "body": {"item": "pen", "is_admin": True}}}])
        return response, validator(response)

    orchestrator.ai_orchestrator.generate = generate
    from app.rag.schemas import RetrievedChunk
    passages = [RetrievedChunk(id="supplied-1", collection="owasp_kb", score=0.9, metadata={},
                               text="API3 > Mass assignment\n\nMass assignment lets a client set a privileged role property.")]
    monkeypatch.setattr(orchestrator, "_enhance", orchestrator._enhance)
    original = orchestrator.enhancer.enhance

    async def with_passages(**kwargs):
        kwargs["passages"] = passages
        return await original(**kwargs)

    orchestrator.enhancer.enhance = with_passages
    context_session = {"_id": ObjectId(), "auth_type": "bearer", "auth_token_encrypted": "x", "intensity": "standard",
                       "plan": {"endpoints": [{"endpoint_id": "post_orders", "categories": ["functional", "malformed", "security"]}]}}
    from app.assessment.context import build_assessment_context
    context = build_assessment_context(context_session, SimpleNamespace(parsed_spec=SECURED_SPEC, auth_config=None),
                                       user_id="u", settings=settings)
    outcome = await orchestrator.generate_for_spec(str(ObjectId()), str(ObjectId()), [], dry_run=True, context=context)
    assert len(requests) == 1, "the only open gap was closed by the first call"
    assert outcome["metrics"]["ai_calls"] == 1 and outcome["metrics"]["ai_enhanced_checks"] == 1
    prompt = requests[0].prompt
    assert "/orders" in prompt and "security.mass_assignment" in prompt and len(prompt) <= 12000
    assert '"paths"' not in prompt, "the full specification is not serialized into the prompt"
    unit = outcome["metrics"]
    assert unit["prompt_tokens"] == 30 and unit["completion_tokens"] == 12 and unit["tokens_total"] == 42
    await orchestrator.close()


@pytest.mark.asyncio
async def test_enhancer_case_specific_attribution_and_suggestions():
    from app.generators.catalogue import CHECKS, CheckApplicability
    from app.generators.enhancer import EndpointEnhancer
    from app.rag.schemas import RetrievedChunk

    endpoint = {"endpoint_id": "post_orders", "method": "POST", "path": "/orders",
                "responses": {"201": {}, "400": {}, "401": {}}, "security_requirements": [{"bearer": []}]}
    gap = CheckApplicability(check_id="security.mass_assignment", endpoint_id="post_orders", category="security",
                             status="applicable", reason="", evidence_requirements=list(CHECKS["security.mass_assignment"].evidence_requirements))
    supplied = {"supplied-1": RetrievedChunk(id="supplied-1", collection="owasp_kb", score=1,
                                             metadata={"document_version": "doc-v1", "content_hash": "chunk-hash",
                                                       "chunking_version": "section-v1"},
                                             text="Mass assignment privileged role property admin"),
                "unrelated": RetrievedChunk(id="unrelated", collection="http_kb", score=1, metadata={},
                                            text="Caching headers and ETag revalidation")}
    item = {**MASS_ASSIGNMENT, "referenced_knowledge_ids": ["supplied-1", "unrelated", "invented-9"]}
    case = EndpointEnhancer._to_case(ObjectId(), endpoint, item, open_ids={gap.check_id},
                                     identities={"primary": True}, supplied=supplied)
    generation = case.metadata.generation
    assert generation["validated_reference_ids"] == ["supplied-1"]
    import hashlib
    reference = case.metadata.rag_sources[0]
    assert reference["document_version"] == "doc-v1" and reference["content_hash"] == "chunk-hash"
    assert reference["supplied_excerpt_hash"] == "sha256:" + hashlib.sha256(supplied["supplied-1"].text.encode()).hexdigest()
    assert generation["unverified_reference_ids"] == ["unrelated"] and generation["rejected_reference_ids"] == ["invented-9"]
    assert [a.origin for a in case.expected.assertions] == ["model_suggestion"] and generation["rejected_assertion_suggestions"] == 1
    assert case.expected.allowed_status_codes == [400, 201]
    with pytest.raises(ValueError):
        EndpointEnhancer._to_case(ObjectId(), endpoint, {**item, "coverage_check_ids": ["malformed.missing_required"]},
                                  open_ids={gap.check_id}, identities={"primary": True}, supplied=supplied)
    with pytest.raises(ValueError):
        EndpointEnhancer._to_case(ObjectId(), endpoint, {**item, "expected_outcomes": {"allowed_status_codes": [418]}},
                                  open_ids={gap.check_id}, identities={"primary": True}, supplied=supplied)
    null_body = {**item, "request_template": {"method": "POST", "path": "/orders", "json_null": True}}
    assert EndpointEnhancer._to_case(ObjectId(), endpoint, null_body, open_ids={gap.check_id},
                                     identities={"primary": True}, supplied=supplied).request.json_null is True


@pytest.mark.asyncio
async def test_generation_cache_avoids_model_calls_and_revalidates(monkeypatch):
    mongomock_motor = pytest.importorskip("mongomock_motor")
    from app.generators.cache import GenerationCache

    collection = mongomock_motor.AsyncMongoMockClient()["cache"]["generation_cache_v2"]
    cache = GenerationCache(collection)
    calls = []

    async def generate(request, validator=None):
        calls.append(request)
        response = provider_response([MASS_ASSIGNMENT])
        return response, validator(response)

    session = {"_id": ObjectId(), "auth_type": "bearer", "auth_token_encrypted": "x", "intensity": "standard",
               "plan": {"endpoints": [{"endpoint_id": "post_orders", "categories": ["security"]}]}}
    from app.assessment.context import build_assessment_context, clear_context_cache
    owner = str(ObjectId())
    results = []
    for _ in range(2):
        orchestrator, settings = make_orchestrator(monkeypatch, spec=SECURED_SPEC, cache=cache)
        # The response below is a NIM fixture; cache reuse requires a matching
        # configured primary and model rather than unknown provider provenance.
        settings.ai_provider, settings.nim_default_model = "nim", "fixture-model"
        orchestrator.ai_orchestrator.generate = generate
        context = build_assessment_context(session, SimpleNamespace(parsed_spec=SECURED_SPEC, auth_config=None),
                                           user_id=owner, settings=settings)
        results.append(await orchestrator.generate_for_spec(str(ObjectId()), owner, [], dry_run=True, context=context))
        await orchestrator.close()
    assert len(calls) == 1, "the warm run reuses validated templates instead of calling the model"
    assert results[1]["metrics"]["generation_cache_hits"] == 1 and results[1]["metrics"]["ai_calls"] == 0
    stored = await collection.find_one({})
    assert stored["owner"] == owner and stored["model"] == "fixture-model" and "auth_token" not in json.dumps(stored, default=str)
    # Re-validation: the same cached template is rejected once the session policy no longer allows it.
    clear_context_cache()
    orchestrator, settings = make_orchestrator(monkeypatch, spec=SECURED_SPEC, cache=cache)
    settings.ai_provider, settings.nim_default_model = "nim", "fixture-model"
    orchestrator.ai_orchestrator.generate = generate
    safe = {**session, "_id": ObjectId(), "intensity": "safe"}
    context = build_assessment_context(safe, SimpleNamespace(parsed_spec=SECURED_SPEC, auth_config=None), user_id=owner,
                                       settings=settings)
    blocked = await orchestrator.generate_for_spec(str(ObjectId()), owner, [], dry_run=True, context=context)
    assert blocked["metrics"]["validated_cases"] == 0 and len(calls) == 1
    await orchestrator.close()
    other_owner = await cache.lookup((await collection.find_one({}))["key_fields"], owner=str(ObjectId()))
    assert other_owner is None, "cached templates are owner-scoped"


def test_multiple_documented_statuses_and_authoritative_contract_schema():
    from app.db.models import TestCaseInDB
    from app.executor.assertions import evaluate_assertions
    from app.executor.contract import build_contract_resolver

    passed = evaluate_assertions([], 201, {}, None, allowed_status_codes=[200, 201])
    failed = evaluate_assertions([], 400, {}, None, allowed_status_codes=[200, 201])
    assert passed[0].outcome == "passed" and failed[0].outcome == "failed" and passed[0].assertion.operator == "in"
    endpoint = items_endpoint()
    case = TestCaseInDB(_id=ObjectId(), spec_id=ObjectId(), endpoint_id="post_items", category="functional",
                        subcategory="happy_path", title="t", description="d", request={"method": "POST", "path": "/items"},
                        expected={"status_code": 201, "response_schema": {"type": "object", "required": ["model_invented"]}},
                        metadata={"generated_by": "ai", "generation_prompt_hash": "", "tokens_used": 0, "request_hash": "h"})
    schema, contract = build_contract_resolver({"post_items": endpoint})(case, 201, "application/json")
    assert schema["required"] == ["id"] and contract["ignored_case_schema"] is True
    result = evaluate_assertions([], 201, {}, '{"id": "a"}', schema, allowed_status_codes=[201])
    assert all(item.outcome == "passed" for item in result), "the model schema cannot fail a contract-conforming body"
    undocumented, contract = build_contract_resolver({"post_items": endpoint})(case, 500, "application/json")
    assert undocumented is None and contract["documented"] is False


def test_legacy_expected_status_records_remain_readable():
    from app.db.models import ExpectedResponse
    legacy = ExpectedResponse.model_validate({"status_code": 404})
    assert legacy.accepted_statuses() == [404]
    modern = ExpectedResponse.model_validate({"allowed_status_codes": [403, 404]})
    assert modern.status_code == 403 and modern.accepted_statuses() == [403, 404]
