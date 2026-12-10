"""V2.2 execution journaling, budget accounting, finding interpretation, correlation and triage."""
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from bson import ObjectId

from app.db.models import RunConfig, TestCaseInDB, TestResultInDB, TestRunInDB
from app.executor.engine import TestExecutor as HTTPExecutor
from app.executor.runner import RunContext, dispatch_consumed

mongomock_motor = pytest.importorskip("mongomock_motor")

ENDPOINT = {"endpoint_id": "get_items", "method": "GET", "path": "/items", "parameters": [],
            "responses": {"200": {"description": "ok", "headers": {"X-Request-Id": {"required": True}},
                                  "content": {"application/json": {"schema": {
                                      "type": "object", "required": ["id", "count"],
                                      "properties": {"id": {"type": "string"},
                                                     "count": {"type": "integer", "minimum": 0},
                                                     "state": {"type": "string", "enum": ["open", "closed"]}}}}}}}}


def make_case(identity="primary", **expected):
    return TestCaseInDB(_id=ObjectId(), spec_id=ObjectId(), endpoint_id="get_items", category="functional",
                        subcategory="happy_path", title="Read items", description="Documented request",
                        request={"method": "GET", "path": "/items"}, expected={"status_code": 200} | expected,
                        metadata={"identity": identity, "generated_by": "deterministic", "generation_prompt_hash": "",
                                  "tokens_used": 0, "request_hash": "h", "scenario_intent": "positive.documented_success"})


def context(journal=None, budget=None):
    from app.executor.contract import build_contract_resolver
    ctx = RunContext(ObjectId(), RunConfig(base_url_override="http://127.0.0.1:8001"))
    ctx.journal, ctx.dispatch_budget = journal, budget
    ctx.contract_resolver = build_contract_resolver({"get_items": ENDPOINT}, "spec")
    return ctx


async def run_case(handler, case=None, ctx=None):
    executor = HTTPExecutor(transport=httpx.MockTransport(handler))
    try:
        result = await executor.execute_test_case(case or make_case(), ctx or context())
    finally:
        await executor.close()
    return TestResultInDB(_id=ObjectId(result.attempt_id), **result.model_dump())


@pytest.mark.asyncio
async def test_attempt_is_journaled_before_dispatch_and_finalized_once(monkeypatch):
    from app.db import mongo
    from app.db.repositories import result_repository

    database = mongomock_motor.AsyncMongoMockClient()["journal"]
    monkeypatch.setattr(mongo, "_db", database)
    monkeypatch.setattr(result_repository, "_collection", database["test_results"])
    seen_before_dispatch = []

    async def handler(request):
        seen_before_dispatch.append(await database.test_results.find_one({}))
        return httpx.Response(200, json={"id": "a", "count": 1}, headers={"X-Request-Id": "r"})

    executor = HTTPExecutor(transport=httpx.MockTransport(handler))
    ctx = context(journal=result_repository.reserve)
    try:
        result = await executor.execute_test_case(make_case(), ctx)
    finally:
        await executor.close()
    journal = seen_before_dispatch[0]
    assert journal["status"] == "in_progress" and journal["dispatch_state"] == "dispatch_reserved"
    assert journal["prepared_request"]["url"].startswith("http://127.0.0.1:8001/items") and journal["planned_request"]
    saved = await result_repository.finalize(result)
    assert saved.status == "passed" and saved.dispatch_state == "response_received"
    with pytest.raises(RuntimeError):
        await result_repository.finalize(result)  # never overwrite a finalized attempt
    assert await database.test_results.count_documents({}) == 1


@pytest.mark.asyncio
async def test_interrupted_reservations_stay_visible_and_are_not_replayed(monkeypatch):
    from app.db import mongo
    from app.db.repositories import result_repository

    database = mongomock_motor.AsyncMongoMockClient()["interrupted"]
    monkeypatch.setattr(mongo, "_db", database)
    monkeypatch.setattr(result_repository, "_collection", database["test_results"])
    case = make_case()
    run_id = ObjectId()
    from app.executor.evidence import new_attempt
    pending = new_attempt(case, SimpleNamespace(run_id=run_id, config=RunConfig()))
    await result_repository.reserve(pending)
    assert await result_repository.mark_unfinished(run_id) == 1
    rows = await result_repository.all_by_run(run_id)
    assert rows[0].status == "interrupted" and rows[0].dispatch_state == "outcome_unknown"
    assert dispatch_consumed(rows[0]), "an unknown outcome conservatively consumes request budget"
    from app.analyzer.findings import classify_results
    finding = classify_results(rows, user_id="u", session_id=None, run_id=str(run_id))[0]
    assert finding["interpretation"] == "environment_error" and finding["observed_mismatch"] == "dispatch_outcome_unknown"


@pytest.mark.asyncio
async def test_blocked_and_skipped_cases_do_not_consume_request_budget():
    calls = []
    ctx = context(budget=1)
    blocked = make_case()
    blocked.request.headers = {"Content-Type": "text/xml"}  # rejected before dispatch
    first = await run_case(lambda r: calls.append(r) or httpx.Response(200, json={}), blocked, ctx)
    second = await run_case(lambda r: calls.append(r) or httpx.Response(200, json={"id": "a", "count": 1}), None, ctx)
    third = await run_case(lambda r: calls.append(r) or httpx.Response(200, json={}), None, ctx)
    assert first.status == "blocked" and not dispatch_consumed(first)
    assert second.dispatch_attempted and len(calls) == 1
    assert third.status == "skipped" and third.error == "Request budget exhausted" and not third.dispatch_attempted
    assert [dispatch_consumed(r) for r in (first, second, third)] == [False, True, False]


@pytest.mark.asyncio
async def test_supported_functional_contract_violations_are_confirmed_and_grouped():
    from app.analyzer.findings import classify_results

    body = {"id": 7, "count": -1, "state": "lost"}  # wrong type, below minimum, outside enum, missing nothing
    results = [await run_case(lambda r: httpx.Response(200, json=body)) for _ in range(2)]
    findings = classify_results(results, user_id="u", session_id=None, run_id="r")
    by_mismatch = {f["observed_mismatch"]: f for f in findings}
    assert {"type:id:string", "constraint:count:minimum", "constraint:state:enum", "missing_header:x-request-id"} <= set(by_mismatch)
    assert all(f["confirmation_status"] == "confirmed" and f["interpretation"] == "confirmed_contract_violation"
               for f in by_mismatch.values())
    grouped = by_mismatch["type:id:string"]
    assert grouped["occurrences"] == 2 and len(grouped["supporting_case_ids"]) == 2 and len(grouped["evidence_result_ids"]) == 2
    assert grouped["contract_constraint_reference"].endswith("/properties/id/type")


@pytest.mark.asyncio
async def test_missing_required_header_fails_otherwise_valid_response_case_insensitively():
    from app.analyzer.findings import classify_results

    body = {"id": "a", "count": 1}
    present = await run_case(lambda r: httpx.Response(200, json=body, headers={"x-ReQueSt-iD": "fixture"}))
    assert present.status == "passed"
    assert classify_results([present], user_id="u", session_id=None, run_id="r") == []
    missing = await run_case(lambda r: httpx.Response(200, json=body))
    assert missing.status == "failed"
    findings = classify_results([missing], user_id="u", session_id=None, run_id="r")
    assert [(f["interpretation"], f["observed_mismatch"]) for f in findings] == [
        ("confirmed_contract_violation", "missing_header:x-request-id")]


@pytest.mark.asyncio
async def test_required_header_is_not_a_defect_when_no_response_was_received():
    from app.analyzer.findings import classify_results

    def disconnected(request):
        raise httpx.ConnectError("controlled disconnect", request=request)

    result = await run_case(disconnected)
    findings = classify_results([result], user_id="u", session_id=None, run_id="r")
    assert result.status == "error" and result.response is None
    assert {f["interpretation"] for f in findings} == {"environment_error"}


@pytest.mark.asyncio
async def test_incomplete_evidence_and_invalid_definitions_are_not_defects():
    from app.analyzer.findings import classify_results
    from app.db.models import Assertion

    truncated = await run_case(lambda r: httpx.Response(200, text="{", headers={"Content-Type": "application/json",
                                                                               "X-Request-Id": "r"}))
    findings = classify_results([truncated], user_id="u", session_id=None, run_id="r")
    assert findings and all(f["confirmation_status"] != "confirmed" for f in findings)
    case = make_case(assertions=[{"type": "json_path", "path": "$.items[", "operator": "eq", "value": 1}])
    broken = await run_case(lambda r: httpx.Response(200, json={"id": "a", "count": 1}, headers={"X-Request-Id": "r"}), case)
    kinds = {f["interpretation"] for f in classify_results([broken], user_id="u", session_id=None, run_id="r")}
    assert kinds == {"test_definition_error"}
    undocumented = await run_case(lambda r: httpx.Response(503, json={}))
    drift = classify_results([undocumented], user_id="u", session_id=None, run_id="r")
    assert {f["interpretation"] for f in drift} == {"suspected_defect"}


@pytest.mark.asyncio
async def test_security_observations_require_review_and_identity_stays_distinct():
    from app.analyzer.findings import classify_results

    case = make_case(identity="anonymous", status_code=401, allowed_status_codes=[401])
    case.category = "security"
    case.metadata.scenario_intent = "security.unauthenticated_access"
    result = await run_case(lambda r: httpx.Response(200, json={"id": "a", "count": 1}, headers={"X-Request-Id": "r"}), case)
    finding = classify_results([result], user_id="u", session_id=None, run_id="r")[0]
    assert finding["interpretation"] == "review_required" and finding["confirmation_status"] == "inconclusive"
    assert finding["identities"] == ["anonymous"]


@pytest.mark.asyncio
async def test_review_preserves_reviewer_decisions_and_uses_central_retrieval(monkeypatch):
    from app.analyzer import review
    from app.config import Settings
    from app.db import mongo
    from app.db.repositories import result_repository, run_repository
    from app.rag.schemas import RetrievalOutcome, RetrievedChunk

    database = mongomock_motor.AsyncMongoMockClient()["review"]
    monkeypatch.setattr(mongo, "_db", database)
    owner, run_id = ObjectId(), ObjectId()
    run = TestRunInDB(_id=run_id, user_id=owner, spec_id=ObjectId(), name="Fixture", config=RunConfig())
    results = [await run_case(lambda r: httpx.Response(200, json={"id": 3, "count": 1}, headers={"X-Request-Id": "r"}))]
    monkeypatch.setattr(run_repository, "get_by_id", AsyncMock(return_value=run))
    monkeypatch.setattr(result_repository, "all_by_run", AsyncMock(return_value=results))
    monkeypatch.setattr(review, "get_settings", lambda: Settings(_env_file=None, ai_enabled=False, rag_enabled=True))
    queries = []

    class FakeService:
        async def retrieve(self, query, **kwargs):
            queries.append((query, kwargs))
            return RetrievalOutcome(status="retrieved", method="lexical", purpose="remediation", query=query,
                                    chunks=[RetrievedChunk(id="kb:http/assert:000:x", collection="http_kb", score=1,
                                                           metadata={}, text="Header > Types\n\nCompare response field types.")])

    import app.rag.service as service_module
    monkeypatch.setattr(service_module, "get_rag_service", lambda: FakeService())
    first = await review.review_run(run_id, owner)
    assert queries and queries[0][1]["purpose"] == "remediation" and "3" not in queries[0][0].split()
    finding = first[0]
    assert finding["rag_sources"][0]["method"] == "lexical_retrieval"
    assert {a["method"] for a in finding["knowledge_activity"]} == {"contract_lookup", "lexical_retrieval"}
    await database.assessment_findings.update_one({"finding_id": finding["finding_id"]},
                                                   {"$set": {"review_state": "reviewed", "confirmation_status": "dismissed"}})
    second = await review.review_run(run_id, owner)
    assert second[0]["confirmation_status"] == "dismissed", "re-analysis never overwrites a reviewer decision"
    assert await database.assessment_findings.count_documents({}) == 1, "stable IDs prevent duplicates"


@pytest.mark.asyncio
async def test_grouped_ai_explanations_cannot_change_confirmation(monkeypatch):
    from app.ai.providers.base import GenerationResponse, ProviderName
    from app.analyzer import explanations
    from app.config import Settings

    database = mongomock_motor.AsyncMongoMockClient()["explain"]
    collection = database.assessment_findings
    run = SimpleNamespace(id=ObjectId(), config=SimpleNamespace(session_id=str(ObjectId())))
    owner = ObjectId()
    for index in range(5):
        await collection.insert_one({"run_id": str(run.id), "user_id": str(owner), "finding_id": f"f{index}",
                                     "interpretation": "inconclusive_observation", "confirmation_status": "inconclusive",
                                     "finding_type": "functional_defect", "rag_sources": [{"id": "ref-1", "text": "t"}]})
    settings = Settings(_env_file=None, ai_enabled=False, ai_triage_batch_size=2, ai_max_triage_calls_per_session=2)
    settings.ai_enabled = True
    monkeypatch.setattr(explanations, "get_settings", lambda: settings)
    calls = []

    class FakeAI:
        async def generate(self, request, validator=None):
            ids = [item["finding_id"] for item in json.loads(request.prompt)["observations"]]
            calls.append(ids)
            payload = {"explanations": [{"finding_id": fid, "plain_language": "Explained", "confirmation_status": "confirmed",
                                         "referenced_knowledge_ids": ["ref-1", "made-up"]} for fid in ids]}
            response = GenerationResponse(content=json.dumps(payload), provider=ProviderName.NVIDIA_NIM, model="m",
                                          tokens_used=10, latency_ms=1, raw_response={})
            return response, validator(response)

        async def close(self):
            pass

    monkeypatch.setattr(explanations, "create_orchestrator", lambda **kwargs: FakeAI())
    monkeypatch.setattr(explanations, "_owned_fixture_values", AsyncMock(return_value=()))
    stats = await explanations.explain_findings(run, owner, collection)
    assert stats["calls"] == 2 and [len(batch) for batch in calls] == [2, 2], "bounded calls and batch size"
    rows = await collection.find({}).to_list(length=10)
    assert all(row["confirmation_status"] == "inconclusive" for row in rows)
    explained = [row for row in rows if "ai_explanation" in row]
    assert len(explained) == 4 and explained[0]["ai_explanation"]["referenced_knowledge_ids"] == ["ref-1"]
    assert "confirmation_status" not in explained[0]["ai_explanation"]


@pytest.mark.asyncio
async def test_finding_review_endpoint_is_owner_scoped_and_config_is_read_only(monkeypatch):
    from app.api.deps import get_current_user_id
    from app.db import mongo
    from app.db.repositories import run_repository
    from app.main import app

    database = mongomock_motor.AsyncMongoMockClient()["review_api"]
    monkeypatch.setattr(mongo, "_db", database)
    monkeypatch.setattr(run_repository, "_collection", database["test_runs"])
    owner, intruder, run_id = ObjectId(), ObjectId(), ObjectId()
    await database.test_runs.insert_one({"_id": run_id, "user_id": owner, "spec_id": ObjectId(), "name": "r",
                                         "config": RunConfig().model_dump(), "status": "completed"})
    await database.assessment_findings.insert_one({"run_id": str(run_id), "user_id": str(owner), "finding_id": "obs-1",
                                                   "confirmation_status": "inconclusive", "review_state": "unreviewed"})
    current = {"user": intruder}

    async def fake_user():
        return current["user"]
    app.dependency_overrides[get_current_user_id] = fake_user
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://app") as client:
            denied = await client.post(f"/api/v1/runs/{run_id}/findings/obs-1/review", json={"decision": "dismissed"})
            assert denied.status_code == 404
            current["user"] = owner
            accepted = await client.post(f"/api/v1/runs/{run_id}/findings/obs-1/review",
                                         json={"decision": "dismissed", "note": "expected behaviour"})
            assert accepted.status_code == 200 and accepted.json()["review_state"] == "reviewed"
            assert accepted.json()["confirmation_status"] == "dismissed"
            config = (await client.get("/api/v1/providers/effective-config")).json()
            assert config["editable"] is False and "generation_strategy" in config
            assert not any("key" in name and "api" in name for name in config), "no secrets are exposed"
    finally:
        app.dependency_overrides.pop(get_current_user_id, None)


@pytest.mark.asyncio
async def test_nested_contract_mismatches_are_located_and_confirmed():
    from app.analyzer.findings import classify_results
    from app.executor.contract import build_contract_resolver

    product = {"type": "object", "required": ["id", "price"], "properties": {
        "id": {"type": "string"}, "price": {"type": "number", "minimum": 0},
        "seller": {"type": "object", "required": ["name"], "properties": {"name": {"type": "string"}}}}}
    endpoint = {"endpoint_id": "get_items", "method": "GET", "path": "/items", "parameters": [], "responses": {"200": {
        "description": "ok", "content": {"application/json": {"schema": {
            "type": "object", "required": ["items"], "properties": {"items": {"type": "array", "items": product}}}}}}}}
    ctx = context()
    ctx.contract_resolver = build_contract_resolver({"get_items": endpoint}, "spec")
    body = {"items": [{"id": "a", "price": "1.00", "seller": {}}, {"id": "b", "price": "2.00", "seller": {"name": "s"}},
                      {"id": "c", "price": -1, "token": "secret-value"}]}
    result = await run_case(lambda r: httpx.Response(200, json=body), ctx=ctx)
    mismatches = {m["mismatch"] for m in result.validated_contract["mismatches"]}
    assert mismatches == {"type:items.*.price:number", "missing_property:items.*.seller.name",
                          "constraint:items.*.price:minimum"}, "array elements collapse to one located mismatch"
    assert "secret-value" not in json.dumps(result.validated_contract), "only paths and keywords are stored"
    findings = {f["observed_mismatch"]: f for f in classify_results([result], user_id="u", session_id=None, run_id="r")}
    assert set(findings) == mismatches
    assert all(f["interpretation"] == "confirmed_contract_violation" for f in findings.values())
    assert findings["type:items.*.price:number"]["contract_constraint_reference"].endswith(
        "/properties/items/items/properties/price/type")
