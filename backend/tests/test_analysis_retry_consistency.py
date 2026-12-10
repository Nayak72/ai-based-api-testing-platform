"""Analysis retry must preserve prior explanations, evidence, and report history."""
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import mongomock_motor
import pytest
from bson import ObjectId

from app.ai.providers.base import GenerationResponse, ProviderName
from app.api.deps import get_current_user_id
from app.config import Settings
from app.db import mongo
from app.db.models import RunConfig, TestResultInDB
from app.db.repositories import report_repository, result_repository, run_repository
from app.main import app


@pytest.mark.asyncio
async def test_retry_preserves_explanations_and_report_versions_without_executing(monkeypatch, tmp_path):
    from app.analyzer import explanations, review
    from app.executor.engine import TestExecutor
    from app.reports import generator

    database = mongomock_motor.AsyncMongoMockClient()["analysis_retry"]
    monkeypatch.setattr(mongo, "_db", database)
    monkeypatch.setattr(run_repository, "_collection", database.test_runs)
    monkeypatch.setattr(report_repository, "_collection", database.reports)
    owner, other, run_id, result_id, session_id, spec_id = (ObjectId() for _ in range(6))
    await database.sessions.insert_one({"_id": session_id, "user_id": owner, "spec_id": spec_id, "path_fixtures": {}})
    await database.test_runs.insert_one({"_id": run_id, "user_id": owner, "spec_id": spec_id, "name": "Fixture",
                                         "status": "completed", "config": RunConfig(session_id=str(session_id)).model_dump()})
    result = TestResultInDB(_id=result_id, run_id=run_id, test_case_id=ObjectId(), endpoint_id="GET /items",
                            category="functional", status="failed", response={"status_code": 500, "duration_ms": 1})
    monkeypatch.setattr(result_repository, "get_by_id", AsyncMock(return_value=result))
    monkeypatch.setattr(result_repository, "attempt_history", AsyncMock(return_value=[]))
    monkeypatch.setattr(result_repository, "all_by_run", AsyncMock(return_value=[]))
    execute = AsyncMock(side_effect=AssertionError("retry must not execute target requests"))
    monkeypatch.setattr(TestExecutor, "execute_test_case", execute)
    await database.assessment_findings.insert_many([
        {"run_id": str(run_id), "user_id": str(owner), "finding_id": "old", "evidence_result_ids": [str(result_id)],
         "interpretation": "review_required", "confirmation_status": "dismissed", "review_state": "reviewed",
         "ai_explanation": {"plain_language": "Previously saved"}},
        {"run_id": run_id, "user_id": owner, "finding_id": "missing", "evidence_result_ids": [result_id],
         "interpretation": "review_required", "confirmation_status": "inconclusive", "ai_explanation": None,
         "rag_sources": [{"id": "ref-1", "text": "api_key=do-not-send"}]},
        {"run_id": run_id, "user_id": other, "finding_id": "foreign", "evidence_result_ids": [result_id],
         "interpretation": "review_required"},
    ])
    settings = Settings(_env_file=None, ai_enabled=False, ai_triage_enabled=True, rag_enabled=False)
    settings.ai_enabled = True
    monkeypatch.setattr(review, "get_settings", lambda: settings)
    monkeypatch.setattr(explanations, "get_settings", lambda: settings)
    calls = []

    class FakeAI:
        async def generate(self, request, validator=None):
            payload = json.loads(request.prompt)
            calls.append(payload)
            assert [row["finding_id"] for row in payload["observations"]] == ["missing"]
            assert "do-not-send" not in request.prompt
            response = GenerationResponse(content=json.dumps({"explanations": [{"finding_id": "missing",
                "plain_language": "Newly explained", "confirmation_status": "confirmed",
                "referenced_knowledge_ids": ["ref-1", "invented"]}]}), provider=ProviderName.NVIDIA_NIM,
                model="mock", tokens_used=10, latency_ms=1, raw_response={})
            return response, validator(response)

        async def close(self):
            pass

    monkeypatch.setattr(explanations, "create_orchestrator", lambda **kwargs: FakeAI())
    monkeypatch.setattr(generator, "get_settings", lambda: SimpleNamespace(reports_dir=str(tmp_path), report_disclaimer="test"))
    report_generator = generator.ReportGenerator()
    await report_generator.generate(run_id, owner, "html")
    old_report = await database.reports.find_one({})
    from pathlib import Path
    old_html = Path(old_report["html_path"]).read_text()
    assert "Previously saved" in old_html and "Newly explained" not in old_html

    async def as_owner():
        return owner
    app.dependency_overrides[get_current_user_id] = as_owner
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post(f"/api/v1/runs/{run_id}/analyze")
            assert response.status_code == 202
            detail = await client.get(f"/api/v1/runs/{run_id}/results/{result_id}")
            assert detail.status_code == 200
            analysis = detail.json()["analysis"]
            assert {item["finding_id"] for item in analysis["related_findings"]} == {"old", "missing"}
            assert any(item["plain_language"] == "Newly explained" for item in analysis["ai_explanations"])
    finally:
        app.dependency_overrides.pop(get_current_user_id, None)

    old = await database.assessment_findings.find_one({"finding_id": "old"})
    new = await database.assessment_findings.find_one({"finding_id": "missing"})
    assert old["confirmation_status"] == "dismissed" and old["ai_explanation"]["plain_language"] == "Previously saved"
    assert new["confirmation_status"] == "inconclusive"
    assert new["ai_explanation"]["reference_status"] == {"ref-1": "reference_unverified", "invented": "reference_rejected"}
    assert len(calls) == 1
    execute.assert_not_awaited()

    await report_generator.generate(run_id, owner, "html")
    reports = await database.reports.find({}).to_list(length=10)
    assert len(reports) == 2
    new_report = next(item for item in reports if item["_id"] != old_report["_id"])
    assert "Newly explained" in Path(new_report["html_path"]).read_text()
    assert Path(old_report["html_path"]).read_text() == old_html


def test_empty_or_invented_explanation_is_not_accepted():
    from app.analyzer.explanations import _validate
    with pytest.raises(ValueError):
        _validate({"explanations": [{"finding_id": "expected", "plain_language": " "}]}, {"expected"}, set())
    with pytest.raises(ValueError):
        _validate({"explanations": [{"finding_id": "other", "plain_language": "invented"}]}, {"expected"}, set())
