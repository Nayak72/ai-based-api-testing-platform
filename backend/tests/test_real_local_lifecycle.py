"""Opt-in lifecycle check against an isolated local MongoDB and VulnShop.

Set COE_RUN_LOCAL_INTEGRATION=1, COE_LOCAL_MONGO_URI and COE_LOCAL_TARGET to
loopback services created for the test. The test creates and drops only its
own randomly named database. Never point it at a shared or remote deployment.
"""
import json
import os
from urllib.parse import urlsplit

import httpx
import pytest
from bson import ObjectId


@pytest.mark.asyncio
@pytest.mark.skipif(os.getenv("COE_RUN_LOCAL_INTEGRATION") != "1", reason="opt-in local services required")
async def test_real_mongodb_and_vulnshop_reviewed_lifecycle(monkeypatch, tmp_path):
    from motor.motor_asyncio import AsyncIOMotorClient
    from app.api.deps import get_current_user_id
    from app.config import Settings
    from app.db import mongo
    from app.db.repositories import report_repository, result_repository, run_repository, spec_repository, test_case_repository
    from app.main import app
    from app.parsers import parse_openapi_spec
    import app.config as config
    import app.generators.orchestrator as generation
    import app.generators.base as generator_base
    import app.ai.orchestrator as gateway
    import app.executor.runner as runner
    import app.reports.generator as report_generator

    mongo_uri, target = os.environ["COE_LOCAL_MONGO_URI"], os.environ["COE_LOCAL_TARGET"]
    for value, allowed in ((mongo_uri, {"mongodb"}), (target, {"http"})):
        parsed = urlsplit(value)
        assert parsed.scheme in allowed and parsed.hostname == "127.0.0.1" and parsed.port
        assert not parsed.username and not parsed.password and not parsed.query and not parsed.fragment
    database_name = f"coe_test_{ObjectId()}"
    client = AsyncIOMotorClient(mongo_uri, serverSelectionTimeoutMS=5000)
    database = client[database_name]
    monkeypatch.setattr(mongo, "_db", database)
    for repository, name in [(spec_repository, "api_specs"), (test_case_repository, "test_cases"),
                             (run_repository, "test_runs"), (result_repository, "test_results"),
                             (report_repository, "reports")]:
        monkeypatch.setattr(repository, "_collection", database[name])
    settings = Settings(_env_file=None, ai_enabled=False, rag_enabled=False, mongodb_db=database_name, reports_dir=str(tmp_path))
    monkeypatch.setattr(config, "get_settings", lambda: settings)
    for module in (generation, generator_base, gateway, runner, report_generator):
        monkeypatch.setattr(module, "get_settings", lambda: settings)
    user_id, spec_id = ObjectId(), ObjectId()

    async def fake_user():
        return user_id

    app.dependency_overrides[get_current_user_id] = fake_user
    try:
        await client.admin.command("ping")
        await database.reports.create_index("run_id", unique=True)
        old_report = {"_id": ObjectId(), "run_id": ObjectId(), "user_id": user_id, "format": "html"}
        await database.reports.insert_one(old_report.copy())
        await mongo.create_indexes()
        assert await database.reports.find_one({"_id": old_report["_id"]}) == old_report
        assert "run_id_1" not in await database.reports.index_information()
        async with httpx.AsyncClient(trust_env=False) as target_client:
            spec_response = await target_client.get(f"{target}/openapi.json")
            spec_response.raise_for_status()
        parsed, _, version, _ = await parse_openapi_spec(json.dumps(spec_response.json()))
        assert parsed["info"]["title"] == "VulnShop"
        await database.api_specs.insert_one({"_id": spec_id, "user_id": user_id, "name": "Local VulnShop",
            "status": "ready", "source_type": "openapi", "source_format": "json", "parsed_spec": parsed,
            "spec_version": version, "base_url": target})
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://app") as api:
            response = await api.post("/api/v1/sessions", json={"spec_id": str(spec_id), "name": "Local integration",
                "mode": "local", "base_url": target, "categories": ["functional"], "intensity": "safe"})
            assert response.status_code == 201, response.text
            session_id = response.json()["session_id"]
            session = (await api.get(f"/api/v1/sessions/{session_id}")).json()
            assert session["waiting_reason"] == "plan_approval"
            response = await api.post(f"/api/v1/sessions/{session_id}/approve-plan",
                                      json={"approved": True, "plan_version": session["plan_version"]})
            assert response.status_code == 200, response.text
            session = (await api.get(f"/api/v1/sessions/{session_id}")).json()
            if session.get("waiting_reason") == "generation_partial":
                assert (await api.post(f"/api/v1/sessions/{session_id}/continue-partial")).status_code == 200
            suite = (await api.get(f"/api/v1/sessions/{session_id}/suite")).json()
            selected = [case["id"] for case in suite["cases"] if case["execution_eligible"]
                        and case["request"]["method"] == "GET" and case["request"]["path"] == "/public/health"][:1]
            assert selected, suite
            response = await api.post(f"/api/v1/sessions/{session_id}/approve-suite",
                                      json={"suite_version": suite["suite_version"], "test_case_ids": selected})
            assert response.status_code == 200, response.text
            session = (await api.get(f"/api/v1/sessions/{session_id}")).json()
            assert session["status"] in {"completed", "completed_with_errors"}, session
            run_id = session["run_id"]
            results = (await api.get(f"/api/v1/runs/{run_id}/results")).json()
            assert results["total"] == 1 and results["results"][0]["status"] == "passed"
            assert urlsplit(results["results"][0]["request_sent"]["url"]).path == "/public/health"
            evidence = results["results"][0]
            assert evidence["prepared_request"]["body_evidence"]["body_present"] is False
            assert evidence["dispatch_state"] == "response_received"
            assert (await api.get(f"/api/v1/reports/runs/{run_id}/json")).status_code == 200
            first = await database.reports.find_one({"run_id": ObjectId(run_id)})
            assert first["formats_available"] == ["html", "json", "pdf"]
            from pathlib import Path
            snapshot = Path(first["json_path"]).read_bytes()
            regenerated = await api.post("/api/v1/reports", json={"run_id": run_id, "format": "both"})
            assert regenerated.status_code == 200
            assert await database.reports.count_documents({"run_id": ObjectId(run_id)}) == 2
            assert snapshot == Path(first["json_path"]).read_bytes()
            assert await database.test_results.count_documents({"run_id": ObjectId(run_id)}) == 1
    finally:
        app.dependency_overrides.pop(get_current_user_id, None)
        await client.drop_database(database_name)
        client.close()
