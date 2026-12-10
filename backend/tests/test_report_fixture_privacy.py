"""Report reads remain owner-scoped and never rewrite historical artifacts."""
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from bson import ObjectId
from fastapi import HTTPException
import mongomock_motor

from app.db import mongo
from app.db.models import ReportInDB, RunConfig, TestResultInDB as Result, TestRunInDB as Run
from app.db.repositories import result_repository, run_repository, report_repository


@pytest.mark.asyncio
async def test_report_redacts_known_fixture_values_from_historical_results_and_findings(monkeypatch, tmp_path):
    from app.reports import generator

    db = mongomock_motor.AsyncMongoMockClient()["report_privacy"]
    monkeypatch.setattr(mongo, "_db", db)
    monkeypatch.setattr(generator, "get_settings", lambda: SimpleNamespace(reports_dir=str(tmp_path), report_disclaimer="test"))
    owner, session_id, run_id = ObjectId(), ObjectId(), ObjectId()
    await db.sessions.insert_one({"_id": session_id, "user_id": owner, "path_fixtures": {"resource": "42", "other": "fixture-private"}})
    run = Run(_id=run_id, user_id=owner, spec_id=ObjectId(), name="Report", status="completed",
              config=RunConfig(session_id=str(session_id), test_case_ids=[str(ObjectId())]))
    run.approved_constraint_coverage = {"suite_hash": "hash", "approved_case_ids": run.config.test_case_ids,
        "entries": [{"target": "fixture-private", "case_ids": run.config.test_case_ids}]}
    result = Result(_id=ObjectId(), run_id=run_id, test_case_id=ObjectId(), endpoint_id="get_resource",
        category="functional", status="failed", request_sent={"method": "GET",
        "url": "http://127.0.0.1/items/%34%32?next=fixture-private&count=42", "headers": {},
        "body": '{"record":42,"note":"fixture-private"}'},
        response={"status_code": 200, "duration_ms": 42, "body": '{"owner":42,"other":"fixture-private"}',
                  "body_evidence": {"body_present": True, "body_format": "json", "body_size_bytes": 42,
                                    "body_content": {"owner": 42, "other": "fixture-private"}}},
        assertions=[{"assertion": {"type": "json_path", "path": "$.owner", "operator": "eq", "value": 42},
                     "result": False, "outcome": "failed", "expected": 42, "actual": 42,
                     "message": "owner 42 is fixture-private"}])
    await db.assessment_findings.insert_one({"run_id": str(run_id), "user_id": str(owner), "finding_id": "finding",
        "title": "Owner 42", "description": "fixture-private was returned for %34%32 and &#52;&#50;", "confirmation_status": "inconclusive",
        "request": {"method": "GET", "url": "http://127.0.0.1/items/%2534%2532"},
        "legacy_detail": "value fixture%25252Dprivate", "legacy_data": {"fixture-private": "one", "fixture-private-other": "two"}})
    monkeypatch.setattr(run_repository, "get_by_id", AsyncMock(return_value=run))
    monkeypatch.setattr(result_repository, "all_by_run", AsyncMock(return_value=[result]))
    report = await generator.ReportGenerator().collect_data(run_id, owner)
    exported = report.to_json()
    request = exported["results"][0]["request_sent"]
    assert "fixture-private" not in json.dumps(exported)
    assert "%34%32" not in json.dumps(exported) and "&#52;&#50;" not in json.dumps(exported)
    assert "%34%32" not in request["url"] and "count=42" not in request["url"]
    assert exported["results"][0]["response"]["status_code"] == 200
    assert exported["results"][0]["response"]["body_evidence"]["body_size_bytes"] == 42
    assert exported["results"][0]["response"]["body_evidence"]["body_content"]["owner"] == "[REDACTED]"
    assert exported["results"][0]["assertions"][0]["actual"] == "[REDACTED]"
    assert exported["results"][0]["run_id"] == str(run_id)
    assert exported["constraint_coverage"]["entries"][0]["target"] == "[REDACTED]"
    assert exported["assessment"]["approved_constraint_coverage"] == exported["constraint_coverage"]
    assert "%2534%2532" not in json.dumps(exported) and "fixture%25252Dprivate" not in json.dumps(exported)
    assert exported["findings"][0]["legacy_data"] == {"[REDACTED]": "Object withheld because a key contains a fixture value"}


@pytest.mark.asyncio
async def test_missing_owner_scoped_session_and_lookup_failure_fail_closed(monkeypatch, tmp_path):
    from app.reports import generator

    db = mongomock_motor.AsyncMongoMockClient()["missing_privacy"]
    monkeypatch.setattr(mongo, "_db", db)
    monkeypatch.setattr(generator, "get_settings", lambda: SimpleNamespace(reports_dir=str(tmp_path), report_disclaimer="test"))
    owner, session_id, run_id = ObjectId(), ObjectId(), ObjectId()
    run = Run(_id=run_id, user_id=owner, spec_id=ObjectId(), name="Report", status="completed",
              config=RunConfig(session_id=str(session_id)))
    monkeypatch.setattr(run_repository, "get_by_id", AsyncMock(return_value=run))
    await db.sessions.insert_one({"_id": session_id, "user_id": ObjectId(), "path_fixtures": {"id": "private"}})
    with pytest.raises(generator.ReportPrivacyError) as missing:
        await generator.ReportGenerator().collect_data(run_id, owner)
    assert missing.value.status_code == 409 and "private" not in str(missing.value)
    monkeypatch.setattr(mongo, "get_collection", lambda _: SimpleNamespace(find_one=AsyncMock(side_effect=RuntimeError("private"))))
    with pytest.raises(generator.ReportPrivacyError) as failure:
        await generator.ReportGenerator().collect_data(run_id, owner)
    assert failure.value.status_code == 503 and "private" not in str(failure.value)


@pytest.mark.asyncio
async def test_old_downloads_are_blocked_without_mutating_files_and_new_are_allowed(monkeypatch, tmp_path):
    from app.api.routes import reports

    monkeypatch.setattr(reports, "get_settings", lambda: SimpleNamespace(reports_dir=str(tmp_path)))
    user, run_id, report_id = ObjectId(), ObjectId(), ObjectId()
    path = tmp_path / f"assessment_{run_id}_{report_id}.json"
    path.write_text('{"legacy":"sensitive"}', encoding="utf-8")
    report = ReportInDB(_id=report_id, run_id=run_id, user_id=user, version=str(report_id), json_path=str(path))
    monkeypatch.setattr(report_repository, "get_by_id", AsyncMock(return_value=report))
    before = path.read_bytes()
    with pytest.raises(HTTPException) as old:
        await reports.download_report(str(report_id), user, "json")
    assert old.value.status_code == 409 and "Regenerate" in old.value.detail
    with pytest.raises(HTTPException) as foreign:
        await reports.download_report(str(report_id), ObjectId(), "json")
    assert foreign.value.status_code == 404
    assert path.read_bytes() == before
    report.fixture_privacy_version = 1
    with pytest.raises(HTTPException) as prior_version:
        await reports.download_report(str(report_id), user, "json")
    assert prior_version.value.status_code == 409
    report.fixture_privacy_version = 2
    response = await reports.download_report(str(report_id), user, "json")
    assert Path(response.path) == path and path.read_bytes() == before
