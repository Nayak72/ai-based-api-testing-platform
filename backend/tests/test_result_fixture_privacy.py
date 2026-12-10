"""Historical run evidence and findings need owner-scoped fixture redaction."""
from unittest.mock import AsyncMock

import httpx
import mongomock_motor
import pytest
from bson import ObjectId

from app.api.deps import get_current_user_id
from app.db import mongo
from app.db.models import RunConfig, TestResultInDB as Result, TestRunInDB as Run
from app.db.repositories import result_repository, run_repository
from app.main import app


@pytest.mark.asyncio
async def test_result_list_detail_and_review_mask_legacy_fixture_values(monkeypatch):
    db = mongomock_motor.AsyncMongoMockClient()["run_fixture_privacy"]
    monkeypatch.setattr(mongo, "_db", db)
    owner, outsider, run_id, spec_id, session_id, case_id = (ObjectId() for _ in range(6))
    run = Run(_id=run_id, user_id=owner, spec_id=spec_id, name="Fixture", status="completed",
              analysis_error="fixture-private",
              config=RunConfig(session_id=str(session_id)))
    await db.sessions.insert_one({"_id": session_id, "user_id": owner, "spec_id": spec_id,
                                  "path_fixtures": {"resource": "fixture-private", "number": "7654321"}})
    result = Result(_id=ObjectId(), run_id=run_id, test_case_id=case_id, endpoint_id="get_items",
        category="functional", status="failed", error="fixture-private was returned",
        request_sent={"method": "GET", "url": "http://localhost/items/fixture-private?ref=%37%36%35%34%33%32%31",
                      "headers": {}, "body": '{"opaque":7654321}'},
        planned_request={"title": "fixture-private", "intent": "value 7654321", "method": "GET",
                         "endpoint_template": "/items/fixture-private", "rag_sources": [{"text": "fixture-private"}]},
        response={"status_code": 200, "duration_ms": 1, "body": '{"opaque":"fixture-private"}'},
        assertions=[{"assertion": {"type": "json_path", "path": "$.opaque", "operator": "eq", "value": 7654321},
                     "result": False, "outcome": "failed", "actual": "fixture-private", "expected": 7654321}])
    await db.assessment_findings.insert_one({"run_id": str(run_id), "user_id": str(owner), "finding_id": "finding",
        "title": "Fixture fixture-private", "description": "Value 7654321", "interpretation": "review_required",
        "confirmation_status": "inconclusive", "evidence_result_ids": [str(result.id)],
        "ai_explanation": {"plain_language": "fixture-private"}})
    async def owned(requested_id, requested_user):
        return run if requested_id == run_id and requested_user == owner else None
    monkeypatch.setattr(run_repository, "get_by_id", owned)
    monkeypatch.setattr(result_repository, "get_by_id", AsyncMock(return_value=result))
    monkeypatch.setattr(result_repository, "list_by_run", AsyncMock(return_value=[result]))
    monkeypatch.setattr(result_repository, "count_by_run", AsyncMock(return_value=1))
    monkeypatch.setattr(result_repository, "attempt_history", AsyncMock(return_value=[
        {"id": str(ObjectId()), "status": "fixture-private", "dispatch_state": "response_received"}]))
    async def as_owner(): return owner
    async def as_outsider(): return outsider
    urls = [f"/api/v1/runs/{run_id}/results", f"/api/v1/runs/{run_id}/results/{result.id}"]
    try:
        app.dependency_overrides[get_current_user_id] = as_owner
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            for url in urls:
                response = await client.get(url)
                assert response.status_code == 200, response.text
                assert "fixture-private" not in response.text and "7654321" not in response.text
            reviewed = await client.post(f"/api/v1/runs/{run_id}/findings/finding/review",
                                         json={"decision": "dismissed", "note": "fixture-private"})
            assert reviewed.status_code == 200 and "fixture-private" not in reviewed.text
            saved = await db.assessment_findings.find_one({"finding_id": "finding"})
            assert saved["reviewer_note"] == "[REDACTED]" and saved["confirmation_status"] == "dismissed"
            app.dependency_overrides[get_current_user_id] = as_outsider
            for url in urls:
                assert (await client.get(url)).status_code == 404
            app.dependency_overrides[get_current_user_id] = as_owner
            await db.sessions.update_one({"_id": session_id}, {"$set": {"user_id": outsider}})
            for url in urls:
                assert (await client.get(url)).status_code == 409
    finally:
        app.dependency_overrides.pop(get_current_user_id, None)
