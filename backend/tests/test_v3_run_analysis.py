"""V3.0 persisted run-level AI analysis lifecycle & ownership tests."""
from __future__ import annotations

import json
from types import SimpleNamespace

import httpx
import mongomock_motor
import pytest
from bson import ObjectId

from app.ai.providers.base import GenerationResponse, ProviderError, ProviderName
from app.api.deps import get_current_user_id
from app.config import Settings
from app.db import mongo
from app.db.models import RunConfig, TestResultInDB
from app.db.repositories import result_repository, run_repository
from app.main import app


@pytest.mark.asyncio
async def test_run_level_ai_analysis_standalone_all_passing_and_cross_user_protection(monkeypatch):
    from app.analyzer import explanations, review, run_analysis

    db = mongomock_motor.AsyncMongoMockClient()["v3_run_analysis"]
    monkeypatch.setattr(mongo, "_db", db)
    monkeypatch.setattr(run_repository, "_collection", db.test_runs)
    monkeypatch.setattr(result_repository, "_collection", db.test_results)

    owner = ObjectId()
    attacker = ObjectId()
    run_id = ObjectId()
    spec_id = ObjectId()
    result_id = ObjectId()

    await db.test_runs.insert_one({
        "_id": run_id,
        "user_id": owner,
        "spec_id": spec_id,
        "name": "Standalone Passing Run",
        "trigger": "manual",
        "status": "completed",
        "config": RunConfig(session_id=None, mode="local").model_dump(),
        "summary": {"total": 1, "passed": 1, "failed": 0, "observed": 0, "skipped": 0, "errors": 0, "blocked": 0},
        "created_at": mongo.datetime.now() if hasattr(mongo, "datetime") else __import__("datetime").datetime.now(),
    })
    await db.test_results.insert_one(
        TestResultInDB(
            _id=result_id,
            run_id=run_id,
            test_case_id=ObjectId(),
            endpoint_id="get_health",
            category="functional",
            status="passed",
            dispatch_attempted=True,
            response={"status_code": 200, "duration_ms": 12},
        ).model_dump(by_alias=True)
    )

    settings = Settings(_env_file=None, ai_enabled=False, ai_triage_enabled=True, rag_enabled=False)
    settings.ai_enabled = True
    monkeypatch.setattr(review, "get_settings", lambda: settings)
    monkeypatch.setattr(explanations, "get_settings", lambda: settings)
    monkeypatch.setattr(run_analysis, "get_settings", lambda: settings)

    class FakeAI:
        async def generate(self, request, validator=None):
            payload = {
                "executive_summary": "All executed functional checks passed with fast latency; untested edge and security checks remain out of scope.",
                "overall_interpretation": "Health endpoint responded cleanly, though zero findings does not certify complete security.",
                "key_observations": ["GET /health returned 200 OK in 12.5ms."],
                "functional_analysis": {"outcome_interpretation": "Functional check passed.", "important_observations": ["Status 200 OK"], "missing_coverage": [], "recommended_additional_tests": []},
                "edge_analysis": {"outcome_interpretation": "No edge cases run.", "important_observations": [], "missing_coverage": ["No edge tests"], "recommended_additional_tests": ["Add edge cases"]},
                "malformed_analysis": {"outcome_interpretation": "No malformed cases run.", "important_observations": [], "missing_coverage": [], "recommended_additional_tests": []},
                "security_analysis": {"outcome_interpretation": "No security cases run.", "important_observations": [], "missing_coverage": [], "recommended_additional_tests": []},
                "authentication_authorization_analysis": "Endpoint is public health check.",
                "security_findings_summary": "0 findings recorded.",
                "performance_observations": "12.5ms response.",
                "root_cause_hypotheses": [],
                "remediation_recommendations": [],
                "coverage_limitations": ["Only 1 functional endpoint tested."],
                "recommended_followup_tests": ["Run edge/malformed/security suite."],
                "supporting_evidence_references": [str(result_id), "FAKE-INVENTED-ID"],
                "supporting_knowledge_references": ["FAKE-RAG-ID"],
            }
            resp = GenerationResponse(content=json.dumps(payload), provider=ProviderName.NVIDIA_NIM, model="m", tokens_used=120, latency_ms=20, raw_response={})
            return resp, validator(resp)

        async def close(self):
            pass

    monkeypatch.setattr(run_analysis, "create_orchestrator", lambda **kw: FakeAI())
    monkeypatch.setattr(explanations, "create_orchestrator", lambda **kw: FakeAI())

    app.dependency_overrides[get_current_user_id] = lambda: owner
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://app") as client:
            post = await client.post(f"/api/v1/runs/{run_id}/analyze")
            assert post.status_code == 202
            analysis = await client.get(f"/api/v1/runs/{run_id}/analysis")
            assert analysis.status_code == 200
            data = analysis.json()
            assert data["analysis_source"] == "ai"
            assert data["ai_analysis_status"] == "completed"
            assert data["evidence_review_status"] == "completed"
            assert str(result_id) in data["evidence_references"]
            # Fabricated evidence & RAG IDs must be rejected
            assert "FAKE-INVENTED-ID" not in data["evidence_references"]
            assert "FAKE-RAG-ID" not in data["knowledge_references"]
            assert "FAKE-INVENTED-ID" in data["rejected_reference_ids"]

            # Cross-user access denied cleanly (404)
            app.dependency_overrides[get_current_user_id] = lambda: attacker
            assert (await client.get(f"/api/v1/runs/{run_id}/analysis")).status_code == 404
            assert (await client.get(f"/api/v1/runs/{run_id}/findings")).status_code == 404
            assert (await client.post(f"/api/v1/runs/{run_id}/analysis/retry")).status_code == 404
    finally:
        app.dependency_overrides.pop(get_current_user_id, None)


@pytest.mark.asyncio
async def test_ai_failure_triggers_deterministic_fallback_and_retry_preserves_human_review(monkeypatch):
    from app.analyzer import explanations, review, run_analysis

    db = mongomock_motor.AsyncMongoMockClient()["v3_run_fallback"]
    monkeypatch.setattr(mongo, "_db", db)
    monkeypatch.setattr(run_repository, "_collection", db.test_runs)
    monkeypatch.setattr(result_repository, "_collection", db.test_results)

    owner = ObjectId()
    run_id = ObjectId()
    spec_id = ObjectId()
    res_id = ObjectId()

    await db.test_runs.insert_one({
        "_id": run_id,
        "user_id": owner,
        "spec_id": spec_id,
        "name": "Run Fallback",
        "trigger": "manual",
        "status": "completed",
        "config": RunConfig(session_id=None, mode="local").model_dump(),
        "summary": {"total": 1, "passed": 0, "failed": 1, "observed": 0, "skipped": 0, "errors": 0, "blocked": 0},
        "created_at": __import__("datetime").datetime.now(),
    })
    await db.test_results.insert_one(
        TestResultInDB(
            _id=res_id,
            run_id=run_id,
            test_case_id=ObjectId(),
            endpoint_id="get_users_{id}",
            category="security",
            status="failed",
            dispatch_attempted=True,
            response={"status_code": 200, "duration_ms": 10},
            validated_contract={"documented": True, "status": 403, "allowed_statuses": [403], "scenario_intent": "security.cross_identity_access"},
            assertions=[{"assertion": {"type": "status_code", "path": "", "operator": "eq", "value": 403}, "expected": 403, "actual": 200, "result": False, "outcome": "failed"}],
        ).model_dump(by_alias=True)
    )

    settings = Settings(_env_file=None, ai_enabled=False, ai_triage_enabled=True, rag_enabled=False)
    settings.ai_enabled = True
    monkeypatch.setattr(review, "get_settings", lambda: settings)
    monkeypatch.setattr(explanations, "get_settings", lambda: settings)
    monkeypatch.setattr(run_analysis, "get_settings", lambda: settings)

    class FailingAI:
        async def generate(self, request, validator=None):
            raise ProviderError(ProviderName.NVIDIA_NIM, "all_providers_failed", "Provider down")

        async def close(self):
            pass

    monkeypatch.setattr(run_analysis, "create_orchestrator", lambda **kw: FailingAI())
    monkeypatch.setattr(explanations, "create_orchestrator", lambda **kw: FailingAI())

    app.dependency_overrides[get_current_user_id] = lambda: owner
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://app") as client:
            r = await client.post(f"/api/v1/runs/{run_id}/analyze")
            assert r.status_code == 202

            analysis = (await client.get(f"/api/v1/runs/{run_id}/analysis")).json()
            assert analysis["analysis_source"] == "deterministic_fallback"
            assert analysis["ai_analysis_status"] == "provider_unavailable"
            assert analysis["evidence_review_status"] == "completed"

            findings_res = (await client.get(f"/api/v1/runs/{run_id}/findings")).json()
            assert findings_res["total"] == 1
            fid = findings_res["findings"][0]["finding_id"]

            # Human reviewer confirms finding
            rev = await client.post(f"/api/v1/runs/{run_id}/findings/{fid}/review", json={"decision": "confirmed", "note": "Verified BOLA"})
            assert rev.status_code == 200

            # Retry with working AI -> completed run analysis AND preserves human confirmation
            class WorkingAI:
                async def generate(self, request, validator=None):
                    if request.stage == "analysis":
                        payload = {"explanations": [{"finding_id": fid, "plain_language": "Confirmed BOLA risk", "confirmation_status": "dismissed"}]}
                    else:
                        payload = {
                            "executive_summary": "Security vulnerability confirmed by human reviewer.",
                            "supporting_evidence_references": [fid],
                        }
                    resp = GenerationResponse(content=json.dumps(payload), provider=ProviderName.NVIDIA_NIM, model="m", tokens_used=50, latency_ms=10, raw_response={})
                    return resp, validator(resp)

                async def close(self):
                    pass

            monkeypatch.setattr(run_analysis, "create_orchestrator", lambda **kw: WorkingAI())
            monkeypatch.setattr(explanations, "create_orchestrator", lambda **kw: WorkingAI())

            retry = await client.post(f"/api/v1/runs/{run_id}/analysis/retry")
            assert retry.status_code == 202
            updated_findings = (await client.get(f"/api/v1/runs/{run_id}/findings")).json()["findings"]
            assert updated_findings[0]["confirmation_status"] == "confirmed"
            assert updated_findings[0]["review_state"] == "reviewed"
            assert (await client.get(f"/api/v1/runs/{run_id}/analysis")).json()["ai_analysis_status"] == "completed"
    finally:
        app.dependency_overrides.pop(get_current_user_id, None)


@pytest.mark.asyncio
async def test_report_includes_analysis_revision_detects_outdated_and_exports_csv(monkeypatch, tmp_path):
    from pathlib import Path
    from app.db.repositories import report_repository
    from app.reports import generator

    db = mongomock_motor.AsyncMongoMockClient()["v3_reports"]
    monkeypatch.setattr(mongo, "_db", db)
    monkeypatch.setattr(run_repository, "_collection", db.test_runs)
    monkeypatch.setattr(result_repository, "_collection", db.test_results)
    monkeypatch.setattr(report_repository, "_collection", db.reports)
    monkeypatch.setattr(generator, "get_settings", lambda: SimpleNamespace(reports_dir=str(tmp_path), report_disclaimer="Academic demo"))
    import app.api.routes.reports as reports_routes
    monkeypatch.setattr(reports_routes, "get_settings", lambda: SimpleNamespace(reports_dir=str(tmp_path)))

    owner = ObjectId()
    run_id = ObjectId()
    spec_id = ObjectId()
    await db.test_runs.insert_one({
        "_id": run_id, "user_id": owner, "spec_id": spec_id, "name": "Report Sync Run",
        "trigger": "manual", "status": "completed", "analysis_revision": "rev-1",
        "config": RunConfig(session_id=None, mode="local").model_dump(),
        "summary": {"total": 1, "passed": 1, "failed": 0, "observed": 0, "skipped": 0, "errors": 0, "blocked": 0},
        "created_at": __import__("datetime").datetime.now(),
    })
    await db.test_results.insert_one(
        TestResultInDB(
            _id=ObjectId(), run_id=run_id, test_case_id=ObjectId(), endpoint_id="get_health",
            category="functional", status="passed", dispatch_attempted=True,
            response={"status_code": 200, "duration_ms": 15},
        ).model_dump(by_alias=True)
    )
    await db.run_analyses.insert_one({
        "run_id": str(run_id), "user_id": str(owner), "analysis_revision": "rev-1",
        "analysis_status": "completed", "analysis_source": "ai", "model": "mock-model",
        "deterministic_summary": {"owasp_matrix": [{"owasp_category": "API1:2023", "name": "BOLA", "generated": 0, "executed": 0, "status": "not_applicable", "simulated": False}]},
        "structured_ai_analysis": {"executive_summary": "Revision 1 executive interpretation.", "remediation_recommendations": []},
        "limitations": ["Single endpoint tested"], "generated_at": __import__("datetime").datetime.now(),
    })

    app.dependency_overrides[get_current_user_id] = lambda: owner
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://app") as client:
            gen_res = await client.post("/api/v1/reports", json={"run_id": str(run_id), "format": "html"})
            assert gen_res.status_code == 200
            rep = (await client.get(f"/api/v1/reports/runs/{run_id}")).json()
            assert rep["analysis_revision"] == "rev-1"
            assert rep["outdated"] is False
            html_text = Path(rep["html_path"]).read_text(encoding="utf-8")
            assert "Revision 1 executive interpretation." in html_text

            # Newer analysis completes -> older report is flagged outdated
            await db.test_runs.update_one({"_id": run_id}, {"$set": {"analysis_revision": "rev-2"}})
            rep_after = (await client.get(f"/api/v1/reports/{rep['id']}")).json()
            assert rep_after["outdated"] is True and "rev-2" in rep_after["outdated_reason"]

            # CSV export works from both endpoints
            csv_dl = await client.get(f"/api/v1/reports/{rep['id']}/download?format=csv")
            assert csv_dl.status_code == 200 and "get_health" in csv_dl.text
            csv_run = await client.get(f"/api/v1/reports/runs/{run_id}/csv")
            assert csv_run.status_code == 200 and "test_result" in csv_run.text
    finally:
        app.dependency_overrides.pop(get_current_user_id, None)
