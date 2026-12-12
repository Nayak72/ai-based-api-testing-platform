"""V3.0 AI reliability, 4-pool budget isolation, structured repair & retry API regression tests."""
from __future__ import annotations

import json
import socket
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from bson import ObjectId


@pytest.mark.asyncio
async def test_orchestrator_stops_on_invalid_credentials_and_honors_retry_after(monkeypatch):
    from app.ai.orchestrator import AIOrchestrator
    from app.ai.providers.base import AIProvider, GenerationRequest, GenerationResponse, ProviderError, ProviderName

    class FlakyProvider(AIProvider):
        def __init__(self):
            self.calls = 0

        @property
        def name(self):
            return ProviderName.NVIDIA_NIM

        @property
        def default_model(self):
            return "test-model"

        def supports_json_mode(self) -> bool:
            return True

        async def generate(self, request: GenerationRequest) -> GenerationResponse:
            self.calls += 1
            if self.calls == 1:
                raise ProviderError(self.name, "rate_limit", "429", retry_after=1)
            return GenerationResponse(content='{"scenarios": []}', provider=self.name, model=self.default_model, tokens_used=10, latency_ms=5, raw_response={})

        async def health_check(self) -> bool:
            return True

        async def close(self) -> None:
            return None

    slept = []
    async def fake_sleep(sec):
        slept.append(sec)

    import asyncio
    monkeypatch.setattr(asyncio, "sleep", fake_sleep)

    flaky = FlakyProvider()
    orch = AIOrchestrator(primary=flaky, max_retries_per_provider=2)
    resp = await orch.generate(GenerationRequest(prompt="hi", model="test-model"))
    assert resp.content == '{"scenarios": []}'
    assert flaky.calls == 2
    assert slept and slept[0] >= 1.0

    class AuthBadProvider(AIProvider):
        def __init__(self):
            self.calls = 0

        @property
        def name(self):
            return ProviderName.NVIDIA_NIM

        @property
        def default_model(self):
            return "test-model"

        def supports_json_mode(self) -> bool:
            return True

        async def generate(self, request: GenerationRequest) -> GenerationResponse:
            self.calls += 1
            raise ProviderError(self.name, "invalid_credentials", "Unauthorized")

        async def health_check(self) -> bool:
            return False

        async def close(self) -> None:
            return None

    bad = AuthBadProvider()
    orch2 = AIOrchestrator(primary=bad, max_retries_per_provider=3)
    with pytest.raises(ProviderError) as exc_info:
        await orch2.generate(GenerationRequest(prompt="hi", model="test-model"))
    assert exc_info.value.code == "invalid_credentials"
    assert bad.calls == 1  # Never retried invalid credentials


@pytest.mark.asyncio
async def test_four_pool_budget_prioritizes_run_analysis(monkeypatch):
    from app.ai.budget import BudgetError, SessionAIBudget
    from app.ai.providers.base import GenerationRequest

    session_id = ObjectId()
    session_doc = {
        "_id": session_id,
        "status": "running",
        "ai_config_snapshot": {"max_calls": 10, "max_tokens": 10000},
        "ai_usage": {"attempts": 0, "actual_tokens": 0, "reserved_tokens": 0},
    }
    ai_calls_store: list[dict] = []

    class FakeSessionsCol:
        async def find_one(self, query, proj=None):
            if query.get("_id") == session_id:
                return session_doc
            return None

        async def find_one_and_update(self, filt, update, return_document=None):
            expr = filt.get("$expr")
            if expr:
                and_clauses = expr["$and"]
                max_calls_allowed = and_clauses[0]["$lt"][1]
                max_tokens_allowed = and_clauses[1]["$lte"][1]
                if session_doc["ai_usage"]["attempts"] >= max_calls_allowed:
                    return None
                reserve = update["$inc"]["ai_usage.reserved_tokens"]
                total_tok = session_doc["ai_usage"]["actual_tokens"] + session_doc["ai_usage"]["reserved_tokens"] + reserve
                if total_tok > max_tokens_allowed:
                    return None
            for k, v in update.get("$inc", {}).items():
                field = k.split(".", 1)[1]
                session_doc["ai_usage"][field] = session_doc["ai_usage"].get(field, 0) + v
            return session_doc

        async def update_one(self, filt, update):
            for k, v in update.get("$inc", {}).items():
                field = k.split(".", 1)[1]
                session_doc["ai_usage"][field] = session_doc["ai_usage"].get(field, 0) + v
            return SimpleNamespace(matched_count=1)

    class FakeCursor:
        def __init__(self, rows):
            self.rows = rows

        async def to_list(self, length=None):
            return list(self.rows)

    class FakeCallsCol:
        def find(self, query, proj=None):
            return FakeCursor([r for r in ai_calls_store if r["stage"] == query.get("stage")])

        async def insert_one(self, rec):
            ai_calls_store.append(rec)
            return SimpleNamespace(inserted_id=rec["_id"])

        async def update_one(self, filt, update):
            for rec in ai_calls_store:
                if rec["_id"] == filt["_id"]:
                    rec.update(update["$set"])
                    return SimpleNamespace(modified_count=1)
            return SimpleNamespace(modified_count=0)

    import app.db.mongo as mongo
    monkeypatch.setattr(mongo, "get_collection", lambda name: FakeSessionsCol() if name == "sessions" else FakeCallsCol())

    budget = SessionAIBudget(
        str(session_id),
        max_calls=10,
        max_tokens=10000,
        snapshot={"max_calls": 10, "max_tokens": 10000},
        generation_max_calls=2,
        generation_max_tokens=5000,
        triage_max_calls=1,
        triage_max_tokens=2000,
        analysis_max_calls=2,
        analysis_max_tokens=3000,
        repair_max_calls=1,
        repair_max_tokens=1500,
    )

    # Spend both generation calls
    for _ in range(2):
        req = GenerationRequest(prompt="gen", max_tokens=200, stage="generation")
        cid, res = await budget.start_attempt(req, requested_provider="nim", requested_model="m", provider="nim", model="m", retry_count=0, fallback=False)
        await budget.finish_attempt(cid, res, duration_ms=10, tokens_used=300, actual_model="m", error_category=None)

    # Generation is now exhausted
    with pytest.raises(BudgetError):
        await budget.start_attempt(GenerationRequest(prompt="gen3", max_tokens=200, stage="generation"),
                                   requested_provider="nim", requested_model="m", provider="nim", model="m", retry_count=0, fallback=False)

    # Exhaust repair & triage too
    rcid, rres = await budget.start_attempt(GenerationRequest(prompt="fix", max_tokens=100, stage="repair"),
                                            requested_provider="nim", requested_model="m", provider="nim", model="m", retry_count=0, fallback=False)
    await budget.finish_attempt(rcid, rres, duration_ms=5, tokens_used=120, actual_model="m", error_category=None)
    tcid, tres = await budget.start_attempt(GenerationRequest(prompt="triage", max_tokens=100, stage="analysis"),
                                            requested_provider="nim", requested_model="m", provider="nim", model="m", retry_count=0, fallback=False)
    await budget.finish_attempt(tcid, tres, duration_ms=5, tokens_used=150, actual_model="m", error_category=None)

    # Run-level analysis MUST still succeed (even after session completes)
    session_doc["status"] = "completed"
    acid, ares = await budget.start_attempt(GenerationRequest(prompt="run summary", max_tokens=300, stage="run_analysis"),
                                            requested_provider="nim", requested_model="m", provider="nim", model="m", retry_count=0, fallback=False)
    await budget.finish_attempt(acid, ares, duration_ms=15, tokens_used=400, actual_model="m", error_category=None)
    assert len([c for c in ai_calls_store if c["stage"] == "run_analysis" and c["status"] == "completed"]) == 1


@pytest.mark.asyncio
async def test_enhancer_repairs_bad_json_and_isolates_invalid_candidates():
    from app.ai.providers.base import GenerationResponse, ProviderError, ProviderName
    from app.generators.catalogue import evaluate_checks
    from app.generators.enhancer import EndpointEnhancer
    from app.parsers import extract_endpoints

    endpoint = extract_endpoints({
        "openapi": "3.0.0",
        "paths": {
            "/items": {
                "post": {
                    "requestBody": {
                        "required": True,
                        "content": {
                            "application/json": {
                                "schema": {
                                    "type": "object",
                                    "required": ["name"],
                                    "properties": {"name": {"type": "string"}},
                                }
                            }
                        },
                    },
                    "responses": {"201": {"description": "Created"}, "400": {"description": "Invalid"}},
                }
            }
        },
    })[0]
    gaps = [c for c in evaluate_checks(endpoint, categories=["malformed"], testing_strategy="hybrid") if c.status == "applicable"][:1]
    assert gaps

    stages_seen = []
    class RepairAI:
        async def generate(self, request, validator=None):
            stages_seen.append(request.stage)
            if request.stage == "generation":
                bad_resp = GenerationResponse(content="Not JSON prose response at all!", provider=ProviderName.NVIDIA_NIM, model="m", tokens_used=10, latency_ms=5, raw_response={})
                try:
                    validator(bad_resp)
                except Exception:
                    raise ProviderError(ProviderName.NVIDIA_NIM, "invalid_output", "bad json")
            good_payload = {
                "scenarios": [
                    {"bad": "candidate missing fields"},
                    {
                        "scenario_intent": gaps[0].check_id if "negative" in gaps[0].check_id else "negative.missing_required",
                        "coverage_check_ids": [gaps[0].check_id],
                        "required_identity": "primary",
                        "title": "Recovered malformed scenario",
                        "description": "Valid scenario alongside a bad sibling",
                        "negative_target": "name",
                        "target_location": "body",
                        "request_template": {"method": "POST", "path": "/items", "query_params": {}, "headers": {}, "body": {}},
                        "expected_outcomes": {"allowed_status_codes": [400]},
                    },
                ]
            }
            if gaps[0].check_id == "malformed.type_validation":
                good_payload["scenarios"][1]["scenario_intent"] = "negative.type_mismatch"
                good_payload["scenarios"][1]["request_template"]["body"] = {"name": 123}
            elif gaps[0].check_id == "malformed.malformed_json":
                good_payload["scenarios"][1]["scenario_intent"] = "negative.malformed_json"
                good_payload["scenarios"][1]["request_template"]["raw_body"] = "{bad"
                good_payload["scenarios"][1]["request_template"]["body"] = None
            elif gaps[0].check_id == "malformed.empty_body":
                good_payload["scenarios"][1]["scenario_intent"] = "negative.empty_body"
                good_payload["scenarios"][1]["request_template"]["raw_body"] = ""
                good_payload["scenarios"][1]["request_template"]["body"] = None
            elif gaps[0].check_id == "malformed.null_non_nullable":
                good_payload["scenarios"][1]["scenario_intent"] = "negative.null_body"
                good_payload["scenarios"][1]["request_template"]["json_null"] = True
                good_payload["scenarios"][1]["request_template"]["body"] = None
            elif gaps[0].check_id == "malformed.invalid_content_type":
                good_payload["scenarios"][1]["scenario_intent"] = "negative.invalid_content_type"
                good_payload["scenarios"][1]["request_template"]["content_type"] = "text/plain"
                good_payload["scenarios"][1]["request_template"]["raw_body"] = "name=foo"
                good_payload["scenarios"][1]["request_template"]["body"] = None
            elif gaps[0].check_id == "malformed.unexpected_properties":
                good_payload["scenarios"][1]["scenario_intent"] = "negative.unexpected_property"
                good_payload["scenarios"][1]["request_template"]["body"] = {"name": "a", "extra": 1}

            good_resp = GenerationResponse(content=json.dumps(good_payload), provider=ProviderName.NVIDIA_NIM, model="m", tokens_used=55, latency_ms=5, raw_response={})
            return good_resp, validator(good_resp)

    res = await EndpointEnhancer(RepairAI()).enhance(
        spec_id=ObjectId(),
        endpoint=endpoint,
        gaps=gaps,
        baseline=[],
        identities={"primary": True, "secondary": False, "anonymous": True},
        fixtures={},
        passages=[],
        max_cases=3,
        knowledge_version="kv1",
        testing_strategy="hybrid",
    )
    assert stages_seen == ["generation", "repair"]
    assert len(res.cases) == 1
    assert len(res.rejected) == 1
    assert res.cases[0].title == "Recovered malformed scenario"


@pytest.mark.asyncio
async def test_vulnshop_session_excludes_login_by_default_and_never_leaks_tokens(monkeypatch):
    from app.api.deps import get_current_user_id
    from app.api.routes import sessions
    from app.assessment.context import build_assessment_context
    from app.config import Settings
    from app.db.repositories import spec_repository
    from app.main import app

    spec_id = ObjectId()
    user_id = ObjectId()
    parsed_spec = {
        "openapi": "3.0.0",
        "info": {"title": "VulnShop", "version": "2.0.0"},
        "paths": {
            "/login": {"post": {"requestBody": {"content": {"application/json": {"schema": {"type": "object"}}}}, "responses": {"200": {"description": "OK"}}}},
            "/products": {"get": {"responses": {"200": {"description": "OK"}}}},
        },
    }
    monkeypatch.setattr(spec_repository, "get_by_id", AsyncMock(return_value=SimpleNamespace(id=spec_id, status="ready", parsed_spec=parsed_spec, base_url=None)))
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [(None, None, None, None, ("127.0.0.1", 0))])

    saved_docs = []
    async def fake_insert(doc):
        oid = ObjectId()
        doc["_id"] = oid
        saved_docs.append(doc)
        return SimpleNamespace(inserted_id=oid)

    async def fake_find_one(query, proj=None):
        for d in saved_docs:
            if d["_id"] == query.get("_id"):
                return dict(d)
        return None

    monkeypatch.setattr(sessions, "get_collection", lambda name: SimpleNamespace(insert_one=fake_insert, find_one=fake_find_one))
    monkeypatch.setattr(sessions.PipelineRunner, "run", AsyncMock())
    app.dependency_overrides[get_current_user_id] = lambda: user_id

    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://app") as client:
            resp = await client.post("/api/v1/sessions", json={
                "spec_id": str(spec_id),
                "name": "VulnShop Demo",
                "mode": "local",
                "demo_preset": "vulnshop",
            })
            assert resp.status_code == 201
            sid = resp.json()["session_id"]
            detail = await client.get(f"/api/v1/sessions/{sid}")
            assert detail.status_code == 200
            body = detail.json()
            assert body["identity_readiness"] == {"primary": True, "secondary": True, "admin": True, "anonymous": True}
            assert "order_id" in body["fixture_readiness"]["configured_names"]
            # Tokens must NEVER appear in GET session output
            text = detail.text
            assert "vulnshop-alice-token-secret" not in text
            assert "auth_token_encrypted" not in body
            assert "admin_auth_token_encrypted" not in body

            # Context building excludes POST /login unless include_auth_demo=True
            ctx_default = build_assessment_context(saved_docs[0], SimpleNamespace(id=spec_id, parsed_spec=parsed_spec, spec_version="2.0.0"), user_id=str(user_id), settings=Settings(ai_enabled=False))
            assert not any(ep["path"] == "/login" for ep in ctx_default.normalized_endpoints.values() if ep["endpoint_id"] in ctx_default.approved_scope)

            saved_with_auth = {**saved_docs[0], "include_auth_demo": True}
            ctx_auth = build_assessment_context(saved_with_auth, SimpleNamespace(id=spec_id, parsed_spec=parsed_spec, spec_version="2.0.0"), user_id=str(user_id), settings=Settings(ai_enabled=False))
            assert any(ctx_auth.normalized_endpoints[eid]["path"] == "/login" for eid in ctx_auth.approved_scope)
    finally:
        app.dependency_overrides.pop(get_current_user_id, None)


@pytest.mark.asyncio
async def test_retry_generation_and_configure_prerequisites_endpoints(monkeypatch):
    from app.api.deps import get_current_user_id
    from app.api.routes import sessions
    from app.main import app

    user_id = ObjectId()
    sid = ObjectId()
    session_doc = {
        "_id": sid,
        "user_id": user_id,
        "status": "waiting_approval",
        "waiting_reason": "generation_partial",
        "suite_approved": False,
        "path_fixtures": {},
    }

    async def fake_find_one(query, proj=None):
        if query.get("_id") == sid and query.get("user_id") == user_id:
            return dict(session_doc)
        return None

    async def fake_update_one(query, update):
        if query.get("_id") != sid or query.get("user_id") != user_id:
            return SimpleNamespace(modified_count=0)
        if "status" in query:
            expected_status = query["status"]
            if session_doc["status"] != expected_status:
                return SimpleNamespace(modified_count=0)
        session_doc.update(update.get("$set", {}))
        return SimpleNamespace(modified_count=1)

    monkeypatch.setattr(sessions, "get_collection", lambda name: SimpleNamespace(find_one=fake_find_one, update_one=fake_update_one))
    run_mock = AsyncMock()
    monkeypatch.setattr(sessions.PipelineRunner, "run", run_mock)
    app.dependency_overrides[get_current_user_id] = lambda: user_id

    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://app") as client:
            r1 = await client.post(f"/api/v1/sessions/{sid}/retry-generation", json={
                "mode": "missing_checks",
                "check_ids": ["malformed.malformed_json"],
            })
            assert r1.status_code == 200
            assert r1.json()["mode"] == "missing_checks"
            assert run_mock.await_args.kwargs["regeneration_checks"] == ["malformed.malformed_json"]

            session_doc["status"] = "waiting_approval"
            session_doc["waiting_reason"] = "suite_approval"
            r2 = await client.post(f"/api/v1/sessions/{sid}/configure-prerequisites", json={
                "path_fixtures": {"id": "42"},
                "retry_missing": True,
            })
            assert r2.status_code == 200
            assert r2.json()["status"] == "retrying"
            assert session_doc["path_fixtures"] == {"id": "42"}
    finally:
        app.dependency_overrides.pop(get_current_user_id, None)
