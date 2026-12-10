"""Evidence-linked analysis remains owner-scoped and does not require an LLM."""
from unittest.mock import AsyncMock

import httpx
import mongomock_motor
import pytest
from bson import ObjectId

from app.api.deps import get_current_user_id
from app.db import mongo
from app.db.models import RunConfig, TestResultInDB, TestRunInDB
from app.db.repositories import result_repository, run_repository
from app.main import app


def test_passed_result_has_deterministic_analysis_without_findings():
    from app.analyzer.result_analysis import build_result_analysis

    owner, run_id = ObjectId(), ObjectId()
    run = TestRunInDB(_id=run_id, user_id=owner, spec_id=ObjectId(), name="Fixture", config=RunConfig())
    result = TestResultInDB(_id=ObjectId(), run_id=run_id, test_case_id=ObjectId(), endpoint_id="GET /items",
                            category="functional", status="passed", response={"status_code": 200, "duration_ms": 1})
    analysis = build_result_analysis(result, run, [])
    assert analysis.status == "not_required"
    assert "response was recorded" in analysis.deterministic_summary
    assert any("complete endpoint security" in limitation for limitation in analysis.limitations)


@pytest.mark.asyncio
async def test_result_detail_returns_only_owned_findings_and_deterministic_summary(monkeypatch):
    database = mongomock_motor.AsyncMongoMockClient()["result_analysis"]
    monkeypatch.setattr(mongo, "_db", database)
    owner, outsider, run_id, result_id = ObjectId(), ObjectId(), ObjectId(), ObjectId()
    run = TestRunInDB(_id=run_id, user_id=owner, spec_id=ObjectId(), name="Fixture", config=RunConfig())
    session_id = ObjectId()
    run.config.session_id = str(session_id)
    await database.sessions.insert_one({"_id": session_id, "user_id": owner, "spec_id": run.spec_id,
                                        "path_fixtures": {}})
    result = TestResultInDB(_id=result_id, run_id=run_id, test_case_id=ObjectId(), endpoint_id="GET /items",
                            category="functional", status="failed",
                            response={"status_code": 500, "duration_ms": 1},
                            assertions=[{"assertion": {"type": "status_code", "path": "status", "operator": "eq", "value": 200},
                                         "result": False, "expected": 200, "actual": 500}])
    async def get_run(requested_id, user_id):
        return run if requested_id == run_id and user_id == owner else None
    monkeypatch.setattr(run_repository, "get_by_id", get_run)
    monkeypatch.setattr(result_repository, "get_by_id", AsyncMock(return_value=result))
    monkeypatch.setattr(result_repository, "attempt_history", AsyncMock(return_value=[]))
    await database.assessment_findings.insert_many([
        {"run_id": str(run_id), "user_id": str(owner), "evidence_result_ids": [str(result_id)],
         "finding_id": "owned", "interpretation": "confirmed_contract_violation", "title": "Mismatch",
         "ai_explanation": {"plain_language": "Recorded explanation"}, "rag_sources": [{"id": "ref"}]},
        {"run_id": str(run_id), "user_id": str(outsider), "evidence_result_ids": [str(result_id)],
         "finding_id": "other-owner", "title": "Private"},
    ])
    async def as_owner():
        return owner
    async def as_outsider():
        return outsider
    try:
        app.dependency_overrides[get_current_user_id] = as_owner
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            url = f"/api/v1/runs/{run_id}/results/{result_id}"
            response = await client.get(url)
            assert response.status_code == 200
            analysis = response.json()["analysis"]
            assert [f["finding_id"] for f in analysis["related_findings"]] == ["owned"]
            assert analysis["ai_explanations"][0]["plain_language"] == "Recorded explanation"
            assert analysis["assertion_summary"]["failed"] == 1
            assert analysis["interpretation"] == "confirmed_contract_violation"
            app.dependency_overrides[get_current_user_id] = as_outsider
            assert (await client.get(url)).status_code == 404
    finally:
        app.dependency_overrides.pop(get_current_user_id, None)


@pytest.mark.asyncio
async def test_review_reports_failed_ai_and_preserves_existing_explanations(monkeypatch):
    from app.analyzer import review, explanations
    from app.config import Settings

    database = mongomock_motor.AsyncMongoMockClient()["review_status"]
    monkeypatch.setattr(mongo, "_db", database)
    owner, run_id = ObjectId(), ObjectId()
    run = TestRunInDB(_id=run_id, user_id=owner, spec_id=ObjectId(), name="Fixture",
                      config=RunConfig(session_id=str(ObjectId())))
    await database.test_runs.insert_one({"_id": run_id, "user_id": owner})
    await database.assessment_findings.insert_many([
        {"run_id": str(run_id), "user_id": str(owner), "finding_id": "done", "interpretation": "review_required",
         "ai_explanation": {"plain_language": "Keep this"}},
        {"run_id": str(run_id), "user_id": str(owner), "finding_id": "missing", "interpretation": "review_required"},
    ])
    monkeypatch.setattr(run_repository, "get_by_id", AsyncMock(return_value=run))
    monkeypatch.setattr(result_repository, "all_by_run", AsyncMock(return_value=[]))
    settings = Settings(_env_file=None, ai_enabled=False, ai_triage_enabled=True, rag_enabled=False)
    settings.ai_enabled = True
    monkeypatch.setattr(review, "get_settings", lambda: settings)
    monkeypatch.setattr(explanations, "explain_findings", AsyncMock(return_value={"calls": 0, "explained": 0,
                                                                                "failed_calls": 1, "error": "TimeoutError"}))
    await review.manual_review(run_id, owner)
    state = await database.test_runs.find_one({"_id": run_id})
    assert state["analysis_status"] == "partially_completed"
    assert state["analysis_completed"] == 1 and state["analysis_error"] == "TimeoutError"
    assert (await database.assessment_findings.find_one({"finding_id": "done"}))["ai_explanation"]["plain_language"] == "Keep this"
