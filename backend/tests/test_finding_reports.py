"""Evidence and report checks use only local models and mocked repositories."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from bson import ObjectId

from app.analyzer.findings import classify_results
from app.db.models import RunConfig, TestResultInDB, TestRunInDB
from app.reports.data import make_report_data


def result(status="failed", *, code=200, category="security", case_id=None, assertion_outcome="failed"):
    return TestResultInDB(
        _id=ObjectId(), run_id=ObjectId(), test_case_id=case_id or ObjectId(), endpoint_id="get_items",
        category=category, status=status, request_sent={"method": "GET", "url": "http://localhost/items?token=secret", "headers": {}},
        response={"status_code": code, "duration_ms": 12, "body": '{"password":"abc123"}'},
        assertions=[{"assertion": {"type": "status_code", "path": "", "operator": "eq", "value": 403},
                     "result": assertion_outcome == "passed", "outcome": assertion_outcome,
                     "assertion_type": "status_code", "path": "", "operator": "eq", "expected": 403, "actual": code}],
    )


def test_security_status_alone_never_confirms_a_finding_and_repeats_are_consolidated():
    case_id = ObjectId()
    first = result(code=200, case_id=case_id)
    repeated = result(code=200, case_id=case_id)
    server_error = result(code=500)
    transport_error = result(status="error", code=0)
    observations = classify_results([first, repeated, server_error, transport_error], user_id="owner", session_id="session", run_id="run")
    assert len(observations) == 3
    assert all(item["confirmation_status"] == "inconclusive" for item in observations)
    repeated_observation = next(item for item in observations if str(first.id) in item["evidence_result_ids"])
    assert set(repeated_observation["evidence_result_ids"]) == {str(first.id), str(repeated.id)}
    assert repeated_observation["severity"] == "unknown"
    assert next(item for item in observations if str(transport_error.id) in item["evidence_result_ids"])["finding_type"] == "environment_error"


def test_ai_analysis_cannot_confirm_a_finding_or_supply_false_precision():
    from app.db.models import LLMAnalysis

    item = result()
    item.llm_analysis = LLMAnalysis(risk_level="high", verdict="real_bug", summary="Unverified",
                                    false_positive_likelihood=0.01)
    observation, = classify_results([item], user_id="owner", session_id="session", run_id="run")
    assert observation["confirmation_status"] == "inconclusive"
    assert observation["severity"] == "unknown"


def test_report_metrics_use_persisted_results_and_hide_secrets():
    run = TestRunInDB(_id=ObjectId(), user_id=ObjectId(), spec_id=ObjectId(), name="Assessment",
                      config=RunConfig(base_url_override="http://localhost/api?token=secret"),
                      summary={"total": 99, "passed": 99})
    cases = [result("passed", assertion_outcome="passed"), result("failed"),
             result("blocked", code=0), result("skipped", code=0),
             result("error", code=0, assertion_outcome="not_evaluable")]
    report = make_report_data(run, cases, [], "disclaimer")
    assert report.summary["total"] == 5
    assert report.summary["pass_rate"] == 50
    assert report.summary["persisted_summary_mismatch"] is True
    assert report.summary["assertions_evaluable"] == 4
    exported = report.to_json()
    assert exported["summary"] == report.summary
    assert "abc123" not in str(exported)
    assert "token=secret" not in str(exported)


def test_constraint_snapshot_is_available_only_for_matching_approved_run():
    from app.reports.data import matching_constraint_snapshot

    snapshot = {"approved_case_ids": ["a", "b"], "suite_hash": "hash", "covered": 1, "denominator": 3}
    assert matching_constraint_snapshot(snapshot, ["b", "a"]) == snapshot
    assert matching_constraint_snapshot(snapshot, ["a"]) is None
    assert matching_constraint_snapshot({**snapshot, "suite_hash": None}, ["a", "b"]) is None
    assert matching_constraint_snapshot(None, ["a", "b"]) is None
    run = TestRunInDB(_id=ObjectId(), user_id=ObjectId(), spec_id=ObjectId(), name="Historical", config=RunConfig())
    report = make_report_data(run, [], [], "disclaimer")
    assert report.constraint_coverage is None and report.to_json()["constraint_coverage"] is None
    run.config.test_case_ids = ["a", "b"]
    run.approved_constraint_coverage = snapshot
    report = make_report_data(run, [], [], "disclaimer")
    assert not report.assessment and report.to_json()["constraint_coverage"] == snapshot


@pytest.mark.parametrize("path", ["$.profile.password", "Authorization", "X-API-Key", "Set-Cookie"])
def test_sensitive_assertion_values_are_removed_from_findings_and_legacy_reports(path):
    case = result()
    assertion = case.assertions[0]
    assertion.path = None  # Legacy rows may only have the path in the definition.
    assertion.assertion.path = path
    assertion.assertion.value = "expected-private-value"
    assertion.expected = "expected-private-value"
    assertion.actual = "actual-private-value"
    assertion.message = "received actual-private-value, expected expected-private-value"
    assertion.evidence = {"copy": "actual-private-value"}

    observations = classify_results([case], user_id="owner", session_id="session", run_id="run")
    assert "private-value" not in str(observations)
    # Simulate a row persisted before finding-level redaction was added.
    old = observations[0].copy()
    old["failed_assertions"] = [assertion.model_dump()]
    old["expected_behaviour"] = ["expected-private-value"]
    run = TestRunInDB(_id=ObjectId(), user_id=ObjectId(), spec_id=ObjectId(), name="Fixture", config=RunConfig())
    report = make_report_data(run, [case], [old], "disclaimer").to_json()
    assert "private-value" not in str(report)
    assert report["findings"][0]["expected_behaviour"] == ["[REDACTED]"]


def test_undefined_pass_rate_is_none():
    run = TestRunInDB(_id=ObjectId(), user_id=ObjectId(), spec_id=ObjectId(), name="Empty", config=RunConfig())
    report = make_report_data(run, [result("skipped", code=0, assertion_outcome="not_evaluable")], [], "disclaimer")
    assert report.summary["pass_rate"] is None
    assert report.summary["assertion_pass_rate"] is None


@pytest.mark.parametrize("review_state", ["confirmed", "dismissed"])
def test_report_keeps_reviewed_legacy_finding_when_new_observation_overlaps(review_state):
    from app.reports.data import deduplicate_findings

    records = [
        {"finding_id": "same", "result_id": "r1", "triage_version": 2,
         "confirmation_status": "inconclusive", "evidence_result_ids": ["r1", "r2"]},
        {"finding_id": "same", "result_id": "r1", "confirmation_status": review_state},
    ]
    findings = deduplicate_findings(records)
    assert {item["confirmation_status"] for item in findings} == {"inconclusive", review_state}


def test_report_keeps_conflicting_reviewed_finding_states():
    from app.reports.data import deduplicate_findings

    records = [{"finding_id": "same", "triage_version": 2, "result_id": "r1", "confirmation_status": "confirmed"},
               {"finding_id": "same", "triage_version": 2, "result_id": "r2", "confirmation_status": "dismissed"}]
    assert {row["confirmation_status"] for row in deduplicate_findings(records)} == {"confirmed", "dismissed"}


@pytest.mark.asyncio
async def test_html_report_labels_test_case_identifier_accurately(monkeypatch, tmp_path):
    from app.reports import generator

    monkeypatch.setattr(generator, "get_settings", lambda: SimpleNamespace(reports_dir=str(tmp_path)))
    run = TestRunInDB(_id=ObjectId(), user_id=ObjectId(), spec_id=ObjectId(), name="Fixture", config=RunConfig())
    report = make_report_data(run, [result()], [], "disclaimer")
    path = await generator.ReportGenerator()._generate_html(report)
    from pathlib import Path
    html = Path(path).read_text(encoding="utf-8")
    assert "<th>Test case ID</th>" in html
    assert "<th>Subcategory</th>" not in html


@pytest.mark.asyncio
async def test_historical_html_labels_missing_constraint_coverage_unavailable(monkeypatch, tmp_path):
    from pathlib import Path
    from app.reports import generator

    monkeypatch.setattr(generator, "get_settings", lambda: SimpleNamespace(reports_dir=str(tmp_path)))
    run = TestRunInDB(_id=ObjectId(), user_id=ObjectId(), spec_id=ObjectId(), name="Historical", config=RunConfig())
    report = make_report_data(run, [], [], "disclaimer")
    report.assessment = {"suite_version": 1, "approved_case_ids": [], "ai_calls": []}
    html = Path(await generator.ReportGenerator()._generate_html(report)).read_text(encoding="utf-8")
    assert "Approval-time representative input-constraint coverage is unavailable" in html


def test_owasp_coverage_counts_unique_cases_and_keeps_conflicting_evidence():
    from app.executor.runner import build_owasp_coverage

    first_id, second_id = ObjectId(), ObjectId()
    cases = [SimpleNamespace(id=case_id, endpoint_id="get_items", metadata=SimpleNamespace(owasp_category="API1:2023"))
             for case_id in (first_id, second_id)]
    first_pass = result("passed", case_id=first_id, assertion_outcome="passed")
    first_fail = result("failed", case_id=first_id)
    item = build_owasp_coverage(cases, [first_pass, first_fail])[0]
    assert item["assessment"] == "partially_assessed"
    assert item["generated_test_cases"] == 2 and item["executed_test_cases"] == 1
    assert item["passed_checks"] == 0 and item["failed_checks"] == 1
    assert set(item["evidence_result_ids"]) == {str(first_pass.id), str(first_fail.id)}

    # One blocked result and one missing result cannot imply every test was blocked.
    blocked = build_owasp_coverage(cases, [result("blocked", code=0, case_id=first_id)])[0]
    assert blocked["assessment"] == "not_assessed" and blocked["blocked_checks"] == 1

    fully_blocked = build_owasp_coverage(cases, [result("blocked", code=0, case_id=case_id)
                                                  for case_id in (first_id, second_id)])[0]
    assert fully_blocked["assessment"] == "blocked_by_execution_policy"


@pytest.mark.parametrize("incorrect_field", ["passed", "failed", "errors", "skipped", "blocked"])
def test_report_flags_mismatched_outcome_counts_even_when_totals_match(incorrect_field):
    cases = [result("passed", assertion_outcome="passed"), result("failed"),
             result("error", code=0), result("skipped", code=0), result("blocked", code=0)]
    counts = {"total": 5, "passed": 1, "failed": 1, "errors": 1, "skipped": 1, "blocked": 1}
    run = TestRunInDB(_id=ObjectId(), user_id=ObjectId(), spec_id=ObjectId(), name="Fixture",
                      config=RunConfig(), summary=counts)
    assert make_report_data(run, cases, [], "disclaimer").summary["persisted_summary_mismatch"] is False
    setattr(run.summary, incorrect_field, 0)
    assert make_report_data(run, cases, [], "disclaimer").summary["persisted_summary_mismatch"] is True


@pytest.mark.asyncio
async def test_json_export_is_owner_scoped_and_uses_shared_summary(monkeypatch, tmp_path):
    from app.api.deps import get_current_user_id
    from app.main import app
    from app.db import mongo
    from app.db.repositories import result_repository, run_repository
    import app.reports.generator as generator

    owner, outsider = ObjectId(), ObjectId()
    run = TestRunInDB(_id=ObjectId(), user_id=owner, spec_id=ObjectId(), name="Fixture", config=RunConfig(), summary={"total": 5})
    async def get_run(run_id, user_id):
        return run if user_id == owner and run_id == run.id else None
    monkeypatch.setattr(run_repository, "get_by_id", get_run)
    monkeypatch.setattr(result_repository, "list_by_run", AsyncMock(return_value=[result("passed", assertion_outcome="passed")]))
    class Cursor:
        async def to_list(self, length):
            return []
    monkeypatch.setattr(mongo, "get_collection", lambda name: SimpleNamespace(find=lambda query: Cursor()))
    settings = SimpleNamespace(reports_dir=str(tmp_path), report_disclaimer="disclaimer")
    monkeypatch.setattr(generator, "get_settings", lambda: settings)

    async def as_outsider():
        return outsider
    async def as_owner():
        return owner
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        try:
            app.dependency_overrides[get_current_user_id] = as_outsider
            denied = await client.get(f"/api/v1/reports/runs/{run.id}/json")
            assert denied.status_code == 404
            app.dependency_overrides[get_current_user_id] = as_owner
            response = await client.get(f"/api/v1/reports/runs/{run.id}/json")
            assert response.status_code == 200
            assert response.json()["summary"]["total"] == 1
            assert response.json()["summary"]["persisted_summary_mismatch"] is True
            assert "abc123" not in response.text
        finally:
            app.dependency_overrides.pop(get_current_user_id, None)


@pytest.mark.asyncio
async def test_triage_persists_inconclusive_evidence_before_reporting(monkeypatch):
    mongomock_motor = pytest.importorskip("mongomock_motor")
    from app.agents.triage import TriageAgent
    from app.db import mongo
    from app.db.repositories import result_repository, run_repository

    owner, run_id = ObjectId(), ObjectId()
    run = TestRunInDB(_id=run_id, user_id=owner, spec_id=ObjectId(), name="Fixture", config=RunConfig())
    item = result(code=200)
    database = mongomock_motor.AsyncMongoMockClient()["triage_fixture"]
    monkeypatch.setattr(mongo, "_db", database)
    monkeypatch.setattr(run_repository, "get_by_id", AsyncMock(return_value=run))
    monkeypatch.setattr(result_repository, "list_by_run", AsyncMock(return_value=[item]))
    triage = TriageAgent()
    monkeypatch.setattr(triage, "emit", AsyncMock())
    state = {"run_id": str(run_id), "user_id": str(owner), "session_id": str(ObjectId()), "errors": []}

    await triage.run(state)

    persisted = await database.assessment_findings.find_one({"run_id": str(run_id), "user_id": str(owner)})
    assert persisted["confirmation_status"] == "inconclusive"
    assert persisted["severity"] == "unknown"
    assert persisted["evidence_result_ids"] == [str(item.id)]
    assert state["errors"] == []
