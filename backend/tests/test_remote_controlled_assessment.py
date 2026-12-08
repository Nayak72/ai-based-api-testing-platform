"""Opt-in end-to-end check using a disposable remote DB and a loopback target.

Set COE_RUN_REMOTE_ASSESSMENT=1 and COE_LOCAL_TARGET to the separately started
controlled_assessment_target. Uses the configured MONGODB_URI, creates a fresh
database, and drops only that database. Never set the flag without authorization
to create and remove a temporary database on the configured MongoDB deployment.
"""
import json
import os
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
import pytest
from bson import ObjectId


@pytest.mark.asyncio
@pytest.mark.skipif(os.getenv("COE_RUN_REMOTE_ASSESSMENT") != "1", reason="opt-in remote assessment required")
async def test_controlled_assessment_with_remote_mongo_and_local_target(monkeypatch, tmp_path):
    from motor.motor_asyncio import AsyncIOMotorClient
    from app import config
    from app.db import mongo
    from app.db.repositories import (report_repository, result_repository, run_repository, session_repository,
                                     spec_repository, test_case_repository, token_blocklist_repository, user_repository)
    from app.main import app
    from eval.fixtures.controlled_assessment_target import SPEC

    target = os.environ["COE_LOCAL_TARGET"]
    parsed = urlsplit(target)
    assert parsed.scheme == "http" and parsed.hostname == "127.0.0.1" and parsed.port
    assert not parsed.username and not parsed.password and not parsed.query and not parsed.fragment and not parsed.path.rstrip("/")
    name = f"coe_e2e_{ObjectId()}"
    assert len(name) <= 38
    monkeypatch.setenv("MONGODB_DB", name)
    monkeypatch.setenv("AI_ENABLED", "false")
    monkeypatch.setenv("AI_TRIAGE_ENABLED", "false")
    monkeypatch.setenv("RAG_ENABLED", "false")
    monkeypatch.setenv("AI_GENERATION_STRATEGY", "deterministic_only")
    monkeypatch.setenv("REPORTS_DIR", str(tmp_path))
    config.get_settings.cache_clear()
    client = AsyncIOMotorClient(config.get_settings().mongodb_uri, serverSelectionTimeoutMS=5000)
    database = client[name]
    monkeypatch.setattr(mongo, "_db", database)
    for repo, collection in [(user_repository, "users"), (token_blocklist_repository, "token_blocklist"),
                             (spec_repository, "api_specs"), (test_case_repository, "test_cases"),
                             (run_repository, "test_runs"), (result_repository, "test_results"),
                             (report_repository, "reports"), (session_repository, "sessions")]:
        monkeypatch.setattr(repo, "_collection", database[collection])
    monkeypatch.setattr(session_repository, "_events_collection", database.agent_events)
    try:
        await client.admin.command("ping")
        await mongo.create_indexes()
        async with httpx.AsyncClient(trust_env=False, timeout=15) as local:
            before = (await local.get(f"{target}/__acceptance/calls")).json()["target_calls"]
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://app", timeout=120) as api:
            registration = await api.post("/api/v1/auth/register", json={
                "email": f"acceptance-{uuid4()}@example.com", "password": f"A-{uuid4()}-b1", "full_name": "Acceptance"})
            assert registration.status_code == 201
            assert (await api.get("/api/v1/auth/me")).status_code == 200
            upload = await api.post("/api/v1/specs", data={"name": "Controlled fixture", "source_type": "openapi",
                "source_format": "json"}, files={"file": ("fixture.json", json.dumps(SPEC), "application/json")})
            assert upload.status_code == 201, upload.text
            spec_id = upload.json()["id"]
            assert (await api.post(f"/api/v1/specs/{spec_id}/parse")).status_code == 200
            created = await api.post("/api/v1/sessions", json={"spec_id": spec_id, "name": "Controlled assessment",
                "mode": "local", "base_url": target, "categories": ["functional"], "intensity": "safe", "max_total_requests": 5})
            assert created.status_code == 201, created.text
            session_id = created.json()["session_id"]
            session = (await api.get(f"/api/v1/sessions/{session_id}")).json()
            assert session["waiting_reason"] == "plan_approval", session
            async with httpx.AsyncClient(trust_env=False, timeout=15) as local:
                assert (await local.get(f"{target}/__acceptance/calls")).json()["target_calls"] == before
            approved = await api.post(f"/api/v1/sessions/{session_id}/approve-plan",
                                      json={"approved": True, "plan_version": session["plan_version"]})
            assert approved.status_code == 200, approved.text
            session = (await api.get(f"/api/v1/sessions/{session_id}")).json()
            if session.get("waiting_reason") == "generation_partial":
                assert (await api.post(f"/api/v1/sessions/{session_id}/continue-partial")).status_code == 200
            suite = (await api.get(f"/api/v1/sessions/{session_id}/suite")).json()
            selected = [case["id"] for case in suite["cases"] if case["execution_eligible"]
                        and case["request"]["method"] == "GET" and case["request"]["path"] == "/items"
                        and case["metadata"].get("scenario_intent") == "positive.documented_success"]
            assert selected, suite
            async with httpx.AsyncClient(trust_env=False, timeout=15) as local:
                assert (await local.get(f"{target}/__acceptance/calls")).json()["target_calls"] == before
            approved = await api.post(f"/api/v1/sessions/{session_id}/approve-suite",
                                      json={"suite_version": suite["suite_version"], "test_case_ids": selected[:1]})
            assert approved.status_code == 200, approved.text
            session = (await api.get(f"/api/v1/sessions/{session_id}")).json()
            assert session["status"] in {"completed", "completed_with_errors"}, session
            run_id = session["run_id"]
            results = (await api.get(f"/api/v1/runs/{run_id}/results")).json()
            assert results["total"] == 1
            evidence = results["results"][0]
            assert evidence["status"] == "failed" and evidence["dispatch_state"] == "response_received"
            assert await database.test_results.count_documents({"run_id": ObjectId(run_id)}) == 1
            detail = (await api.get(f"/api/v1/runs/{run_id}/results/{evidence['id']}")).json()
            assert detail["analysis"]["related_findings"]
            findings = await database.assessment_findings.find({"run_id": run_id}).to_list(length=20)
            assert any(f.get("interpretation") == "confirmed_contract_violation" for f in findings)
            first_report = await database.reports.find_one({"run_id": ObjectId(run_id)})
            assert first_report and Path(first_report["html_path"]).is_file()
            snapshot = Path(first_report["json_path"]).read_bytes()
            exported = await api.get(f"/api/v1/reports/runs/{run_id}/json")
            assert exported.status_code == 200 and exported.json()["findings"]
            retry = await api.post(f"/api/v1/runs/{run_id}/analyze")
            assert retry.status_code == 202
            async with httpx.AsyncClient(trust_env=False, timeout=15) as local:
                assert (await local.get(f"{target}/__acceptance/calls")).json()["target_calls"] == before + 1
            regenerated = await api.post("/api/v1/reports", json={"run_id": run_id, "format": "html"})
            assert regenerated.status_code == 200
            assert await database.reports.count_documents({"run_id": ObjectId(run_id)}) == 2
            assert Path(first_report["json_path"]).read_bytes() == snapshot
            assert await database.test_results.count_documents({"run_id": ObjectId(run_id)}) == 1
    finally:
        try:
            await client.drop_database(name)
        finally:
            client.close()
            config.get_settings.cache_clear()
