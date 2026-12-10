"""End-to-end session lifecycle in all four AI x RAG configurations, plus link-based workflows."""
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from bson import ObjectId

mongomock_motor = pytest.importorskip("mongomock_motor")

SPEC = {"openapi": "3.0.3", "info": {"title": "fixture", "version": "1"}, "paths": {
    "/items": {
        "get": {"operationId": "listItems",
                "parameters": [{"name": "limit", "in": "query", "required": True,
                                "schema": {"type": "integer", "minimum": 1, "maximum": 50}}],
                "responses": {"200": {"description": "ok", "content": {"application/json": {"schema": {
                    "type": "object", "required": ["items"], "properties": {"items": {"type": "array"}}}}}},
                              "400": {"description": "bad"}}},
        "post": {"operationId": "createItem", "security": [{"bearer": []}],
                 "requestBody": {"required": True, "content": {"application/json": {"schema": {
                     "type": "object", "required": ["name"], "properties": {"name": {"type": "string", "maxLength": 10}}}}}},
                 "responses": {"201": {"description": "created", "content": {"application/json": {"schema": {
                     "type": "object", "required": ["id"], "properties": {"id": {"type": "string"}}}}},
                     "links": {"GetItem": {"operationId": "getItem", "parameters": {"id": "$response.body#/id"}},
                               "DeleteItem": {"operationId": "deleteItem", "parameters": {"id": "$response.body#/id"}}}},
                     "401": {"description": "no auth"}, "422": {"description": "invalid"}}}},
    "/items/{id}": {"get": {"operationId": "getItem", "security": [{"bearer": []}],
                            "parameters": [{"name": "id", "in": "path", "required": True, "schema": {"type": "string"}}],
                            "responses": {"200": {"description": "ok"}, "401": {"description": "no auth"}}},
                    "delete": {"operationId": "deleteItem", "security": [{"bearer": []}],
                               "parameters": [{"name": "id", "in": "path", "required": True, "schema": {"type": "string"}}],
                               "responses": {"204": {"description": "deleted"}, "401": {"description": "no auth"}}}}}}


def install(monkeypatch, tmp_path, *, ai: bool, rag: bool):
    from cryptography.fernet import Fernet

    import app.ai.orchestrator as gateway
    import app.analyzer.explanations as explanations
    import app.analyzer.review as review
    import app.config as config
    import app.executor.runner as runner
    import app.generators.base as generator_base
    import app.generators.orchestrator as generation
    import app.rag.service as service_module
    import app.reports.generator as report_generator
    import app.safety.secrets as secrets_module
    from app.config import Settings
    from app.db import mongo
    from app.db.repositories import (
        report_repository,
        result_repository,
        run_repository,
        spec_repository,
        test_case_repository,
    )

    database = mongomock_motor.AsyncMongoMockClient()["lifecycle"]
    monkeypatch.setattr(mongo, "_db", database)
    for repository, name in [(spec_repository, "api_specs"), (test_case_repository, "test_cases"), (run_repository, "test_runs"),
                             (result_repository, "test_results"), (report_repository, "reports")]:
        monkeypatch.setattr(repository, "_collection", database[name])

    async def bulk_upsert(cases):
        for case in cases:
            await test_case_repository.upsert(case)
        return len(cases)
    monkeypatch.setattr(test_case_repository, "bulk_upsert", bulk_upsert)
    settings = Settings(_env_file=None, ai_enabled=ai, ai_provider="nim", nim_api_key="fixture-key" if ai else None,
                        nim_default_model="fixture-model" if ai else "", rag_enabled=rag, embedding_provider="none",
                        vector_dir=str(tmp_path / "vectors"), reports_dir=str(tmp_path / "reports"),
                        secrets_encryption_key=Fernet.generate_key().decode())
    config.get_settings.cache_clear()
    monkeypatch.setattr(config, "get_settings", lambda: settings)
    for module in (generation, generator_base, gateway, runner, report_generator, review, explanations, secrets_module):
        monkeypatch.setattr(module, "get_settings", lambda: settings)
    service = service_module.RAGService(settings)
    monkeypatch.setattr(service_module, "get_rag_service", lambda: service)
    from app.assessment.context import clear_context_cache
    clear_context_cache()
    return database, settings


@pytest.mark.asyncio
@pytest.mark.parametrize("ai,rag", [(False, False), (False, True), (True, False), (True, True)])
async def test_full_lifecycle_in_every_ai_rag_configuration(monkeypatch, tmp_path, ai, rag):
    import app.ai.orchestrator as gateway
    import app.executor.engine as engine
    import app.executor.runner as runner
    import app.reports.generator as report_generator
    from app.api.deps import get_current_user_id
    from app.main import app

    database, settings = install(monkeypatch, tmp_path, ai=ai, rag=rag)
    stages = []
    if ai:
        from app.ai.providers.base import GenerationResponse, ProviderName

        class FixtureProvider:
            def __init__(self, api_key=None, default_model=None):
                self.default_model, self.name = default_model, ProviderName.NVIDIA_NIM

            async def generate(self, request):
                stages.append(request.stage)
                if request.stage == "generation":
                    content = json.dumps({"scenarios": [{
                        "scenario_intent": "security.mass_assignment", "coverage_check_ids": ["security.mass_assignment"],
                        "required_identity": "primary", "title": "Undocumented admin flag",
                        "description": "Mass assignment probe with a privileged property",
                        "request_template": {"method": "POST", "path": "/items", "body": {"name": "pen", "is_admin": True}},
                        "expected_outcomes": {"allowed_status_codes": [201, 422]}, "referenced_knowledge_ids": []}]})
                elif request.stage == "analysis":
                    ids = [o["finding_id"] for o in json.loads(request.prompt)["observations"]]
                    content = json.dumps({"explanations": [{"finding_id": i, "plain_language": "Explained"} for i in ids]})
                else:
                    content = "OK"
                return GenerationResponse(content=content, provider=self.name, model=self.default_model, tokens_used=5,
                                          latency_ms=1, raw_response={})

            async def close(self):
                pass
        monkeypatch.setattr(gateway, "NIMProvider", FixtureProvider)

    calls = []

    class FixtureExecutor(engine.TestExecutor):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.client = httpx.AsyncClient(transport=httpx.MockTransport(self.respond))

        @staticmethod
        def respond(request):
            calls.append((request.method, request.url.path))
            if request.method == "POST":
                return httpx.Response(201, json={"id": "item-1"})
            if request.method == "DELETE":
                return httpx.Response(204)
            if request.url.path == "/items/item-1":
                return httpx.Response(200, json={})
            return httpx.Response(200, json={"items": "not-an-array"})  # a genuine contract violation
    monkeypatch.setattr(runner, "TestExecutor", FixtureExecutor)

    def no_pdf(*args):
        raise RuntimeError("no PDF runtime in tests")
    # Patch only the PDF renderer: patching asyncio.to_thread would also break retrieval worker threads.
    monkeypatch.setattr(report_generator.ReportGenerator, "_generate_pdf_sync", no_pdf)

    user_id, spec_id = ObjectId(), ObjectId()
    await database.api_specs.insert_one({"_id": spec_id, "user_id": user_id, "name": "fixture", "status": "ready",
                                         "source_type": "openapi", "source_format": "json", "parsed_spec": SPEC,
                                         "base_url": "http://127.0.0.1:8001"})

    async def fake_user():
        return user_id
    app.dependency_overrides[get_current_user_id] = fake_user
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://app") as client:
            created = await client.post("/api/v1/sessions", json={
                "spec_id": str(spec_id), "name": "V2.2", "mode": "local", "base_url": "http://127.0.0.1:8001",
                "categories": ["functional", "malformed", "edge", "security"], "intensity": "standard",
                "auth_type": "bearer", "auth_token": "primary-secret-token"})
            assert created.status_code == 201, created.text
            session_id = created.json()["session_id"]
            session = (await client.get(f"/api/v1/sessions/{session_id}")).json()
            assert session["waiting_reason"] == "plan_approval", session
            plan = session["plan"]
            assert {item["endpoint_id"] for item in plan["endpoints"]} == {"get_items", "post_items", "get_items_{id}",
                                                                           "delete_items_{id}"}
            if rag:
                assert plan["knowledge"] and all(item["method"] == "lexical" for item in plan["knowledge"].values())
            else:
                assert plan["knowledge"] == {}
            assert calls == []
            approved = await client.post(f"/api/v1/sessions/{session_id}/approve-plan",
                                         json={"approved": True, "plan_version": session["plan_version"]})
            assert approved.status_code == 200
            session = (await client.get(f"/api/v1/sessions/{session_id}")).json()
            assert session["waiting_reason"] == "suite_approval", session.get("error")
            suite = (await client.get(f"/api/v1/sessions/{session_id}/suite")).json()
            cases = suite["cases"]
            assert suite["coverage"]["summary"]["applicable_checks"] > 0
            workflow = [c for c in cases if c["metadata"].get("workflow_id")]
            assert len(workflow) == 3 and any(c["metadata"]["depends_on"] for c in workflow), "link-based workflow built"
            cleanup = next(c for c in workflow if c["subcategory"] == "workflow_cleanup")
            assert cleanup["request"]["method"] == "DELETE" and cleanup["metadata"]["run_after"]
            ai_cases = [c for c in cases if c["metadata"]["generated_by"] not in {"deterministic"}]
            assert bool(ai_cases) == ai, "AI only adds cases for open gaps when enabled"
            if ai:
                assert ai_cases[0]["metadata"]["generation"]["actual_model"] == "fixture-model"
                metrics = suite["generation_metrics"]
                assert metrics["provider_attempts"] >= 1 and metrics["provider_retries"] == 0
                assert metrics["actual_models"] == ["nim/fixture-model"]
                assert "generation" in stages
            eligible = [c["id"] for c in cases if c["execution_eligible"]]
            assert eligible and calls == []
            done = await client.post(f"/api/v1/sessions/{session_id}/approve-suite",
                                     json={"suite_version": suite["suite_version"], "test_case_ids": eligible})
            assert done.status_code == 200, done.text
            session = (await client.get(f"/api/v1/sessions/{session_id}")).json()
            assert session["status"] in {"completed", "completed_with_errors"}, session.get("error")
            assert ("GET", "/items/item-1") in calls, "dependent step used the extracted identifier"
            assert calls.index(("DELETE", "/items/item-1")) > calls.index(("GET", "/items/item-1")), "cleanup runs last"
            findings = await database.assessment_findings.find({"run_id": session["run_id"]}).to_list(length=100)
            confirmed = [f for f in findings if f["interpretation"] == "confirmed_contract_violation"]
            assert confirmed and confirmed[0]["observed_mismatch"] == "type:items:array"
            assert confirmed[0]["occurrences"] >= 1 and len(confirmed[0]["supporting_case_ids"]) >= 1
            methods = {a["method"] for f in findings for a in f.get("knowledge_activity", [])}
            assert ("lexical_retrieval" in methods) == rag and ("contract_lookup" in methods)
            if not rag:
                assert all(a.get("status") in {"disabled", "references_validated"} for f in findings
                           for a in f.get("knowledge_activity", []))
            if ai:
                assert any("ai_explanation" in f for f in findings) and confirmed[0]["confirmation_status"] == "confirmed"
            else:
                assert not any("ai_explanation" in f for f in findings)
            report = await database.reports.find_one({})
            assert report["formats_available"] == ["html", "json"]
            from pathlib import Path
            snapshot = json.loads(Path(report["json_path"]).read_text(encoding="utf-8"))
            assert snapshot["check_coverage"]["complete"] and snapshot["generation_metrics"]["strategy"] == "gap_based"
            approved_coverage = snapshot["constraint_coverage"]
            assert approved_coverage is not None and set(approved_coverage["approved_case_ids"]) == set(eligible)
            assert all(set(entry["case_ids"]) <= set(eligible) for entry in approved_coverage["entries"])
            original_report = Path(report["json_path"]).read_bytes()
            await database.test_cases.update_one({"session_id": session_id}, {"$set": {"title": "changed later"}})
            await database.sessions.update_one({"_id": ObjectId(session_id)},
                {"$set": {"approved_suite_hash": "later-revision"}, "$unset": {"approved_constraint_coverage": ""}})
            rebuilt = await report_generator.ReportGenerator().collect_data(ObjectId(session["run_id"]), user_id)
            assert rebuilt.to_json()["constraint_coverage"] == approved_coverage
            assert Path(report["json_path"]).read_bytes() == original_report, "existing report versions remain immutable"
            assert "primary-secret-token" not in json.dumps(snapshot)
            ai_calls = await database.ai_calls.find({"session_id": session_id}).to_list(length=50)
            assert (ai_calls == []) == (not ai)
    finally:
        app.dependency_overrides.pop(get_current_user_id, None)
