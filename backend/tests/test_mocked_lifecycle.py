"""Session lifecycle against an in-memory Mongo fixture and mocked target."""
import httpx
import asyncio
import pytest
from bson import ObjectId

mongomock_motor = pytest.importorskip("mongomock_motor")


@pytest.mark.asyncio
@pytest.mark.parametrize("use_ai", [False, True])
async def test_session_needs_suite_approval_before_target_request(monkeypatch, tmp_path, use_ai):
    from app.api.deps import get_current_user_id
    from app.config import Settings
    from app.main import app
    from app.db import mongo
    from app.db.repositories import report_repository, result_repository, run_repository, spec_repository, test_case_repository
    import app.reports.generator as report_generator
    import app.executor.runner as runner

    database = mongomock_motor.AsyncMongoMockClient()["fixture"]
    monkeypatch.setattr(mongo, "_db", database)
    for repository, collection in [(spec_repository, "api_specs"), (test_case_repository, "test_cases"),
                                   (run_repository, "test_runs"), (result_repository, "test_results"),
                                   (report_repository, "reports")]:
        monkeypatch.setattr(repository, "_collection", database[collection])
    # mongomock does not yet accept pymongo 4.20's bulk-update sort argument.
    async def fixture_bulk_upsert(cases):
        for case in cases:
            await test_case_repository.upsert(case)
        return len(cases)
    monkeypatch.setattr(test_case_repository, "bulk_upsert", fixture_bulk_upsert)

    settings = Settings(_env_file=None, ai_enabled=use_ai, ai_provider="nim", nim_api_key="fixture-key" if use_ai else None,
                        nim_default_model="fixture-model" if use_ai else "", rag_enabled=False, reports_dir=str(tmp_path))
    import app.config as config
    config.get_settings.cache_clear()
    monkeypatch.setattr(config, "get_settings", lambda: settings)
    # Modules that imported get_settings directly need the same runtime config.
    import app.generators.orchestrator as generation
    import app.generators.base as generator_base
    import app.ai.orchestrator as gateway
    import app.executor.engine as engine
    for module in (generation, generator_base, gateway, runner, report_generator):
        monkeypatch.setattr(module, "get_settings", lambda: settings)
    if use_ai:
        from app.ai.providers.base import GenerationResponse, ProviderName
        class FixtureProvider:
            def __init__(self, api_key=None, default_model=None):
                self.default_model = default_model
                self.name = ProviderName.NVIDIA_NIM
            async def generate(self, request):
                return GenerationResponse(content='{"test_cases":[{"title":"AI fixture","description":"Documented request","request":{"method":"GET","path":"/items"},"expected":{"status_code":200},"metadata":{}}]}',
                                          provider=self.name, model=self.default_model, tokens_used=7, latency_ms=1, raw_response={})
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
            calls.append((request.method, str(request.url)))
            return httpx.Response(200, json={"items": []})
    monkeypatch.setattr(runner, "TestExecutor", FixtureExecutor)
    async def unavailable_pdf(*args):
        raise RuntimeError("simulated missing PDF runtime")
    monkeypatch.setattr(report_generator.asyncio, "to_thread", unavailable_pdf)

    user_id, spec_id = ObjectId(), ObjectId()
    parsed = {"openapi": "3.0.3", "info": {"title": "fixture", "version": "1"},
              "paths": {"/items": {"get": {"responses": {"200": {"description": "ok"}}}}}}
    await database.api_specs.insert_one({"_id": spec_id, "user_id": user_id, "name": "fixture", "status": "ready",
                                         "source_type": "openapi", "source_format": "json", "parsed_spec": parsed,
                                         "base_url": "http://127.0.0.1:8001"})
    async def fake_user():
        return user_id
    app.dependency_overrides[get_current_user_id] = fake_user
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://app") as client:
            response = await client.post("/api/v1/sessions", json={"spec_id": str(spec_id), "name": "Fixture assessment",
                "mode": "local", "base_url": "http://127.0.0.1:8001", "categories": ["functional"], "intensity": "safe"})
            assert response.status_code == 201, response.text
            session_id = response.json()["session_id"]
            session = (await client.get(f"/api/v1/sessions/{session_id}")).json()
            assert session["waiting_reason"] == "plan_approval"
            assert calls == []

            response = await client.post(f"/api/v1/sessions/{session_id}/approve-plan", json={"approved": True, "plan_version": session["plan_version"]})
            assert response.status_code == 200, response.text
            session = (await client.get(f"/api/v1/sessions/{session_id}")).json()
            assert session["waiting_reason"] == "suite_approval", session
            assert calls == []
            suite = (await client.get(f"/api/v1/sessions/{session_id}/suite")).json()
            selected = [item["id"] for item in suite["cases"] if item["execution_eligible"]][:1]
            assert selected

            # Editing a case changes the review version; an approval based on
            # the previously displayed suite must fail and require a reload.
            update = await client.patch(f"/api/v1/specs/{spec_id}/test-cases/{selected[0]}",
                                        json={"title": "Reviewed fixture case", "metadata": {"identity": "anonymous"}})
            assert update.status_code == 200, update.text
            assert update.json()["validation_status"] == "valid"
            stale = await client.post(f"/api/v1/sessions/{session_id}/approve-suite", json={"suite_version": suite["suite_version"], "test_case_ids": selected})
            assert stale.status_code == 409
            suite = (await client.get(f"/api/v1/sessions/{session_id}/suite")).json()
            assert suite["cases"][0]["metadata"]["identity"] == "anonymous"

            # Approval and a concurrent edit cannot both succeed against the
            # same viewed suite version.
            edit_task = client.patch(f"/api/v1/specs/{spec_id}/test-cases/{selected[0]}",
                                     json={"description": "Concurrent reviewed edit"})
            approve_task = client.post(f"/api/v1/sessions/{session_id}/approve-suite",
                                       json={"suite_version": suite["suite_version"], "test_case_ids": selected})
            edit_response, response = await asyncio.gather(edit_task, approve_task)
            assert (edit_response.status_code, response.status_code) in {(200, 409), (409, 200)}
            if response.status_code == 409:
                assert calls == []
                suite = (await client.get(f"/api/v1/sessions/{session_id}/suite")).json()
                response = await client.post(f"/api/v1/sessions/{session_id}/approve-suite", json={"suite_version": suite["suite_version"], "test_case_ids": selected})
            assert response.status_code == 200, response.text
            session = (await client.get(f"/api/v1/sessions/{session_id}")).json()
            assert calls == [("GET", "http://127.0.0.1:8001/items")]
            assert session["status"] == "completed"  # An export failure is recorded on its version.
            saved_report = await database.reports.find_one({})
            assert saved_report["generation_errors"] == {"pdf": "RuntimeError"}
            assert saved_report["formats_available"] == ["html", "json"]
            run = (await client.get(f"/api/v1/runs/{session['run_id']}")).json()
            assert run["summary"]["passed"] == 1
            results = (await client.get(f"/api/v1/runs/{session['run_id']}/results")).json()
            assert results["total"] == 1 and results["results"][0]["status"] == "passed"
            result_doc = await database.test_results.find_one({})
            case_doc = await database.test_cases.find_one({})
            run_doc = await database.test_runs.find_one({})
            assert isinstance(result_doc["run_id"], ObjectId) and isinstance(result_doc["test_case_id"], ObjectId)
            assert isinstance(case_doc["spec_id"], ObjectId) and isinstance(run_doc["spec_id"], ObjectId)

            # Legacy results stored IDs as strings; read paths must still find them.
            legacy = dict(result_doc)
            legacy.pop("_id")
            legacy["run_id"] = str(result_doc["run_id"])
            legacy["test_case_id"] = str(result_doc["test_case_id"])
            await database.test_results.insert_one(legacy)
            assert await result_repository.count_by_run(result_doc["run_id"]) == 2
            assert await result_repository.count_distinct_test_cases(result_doc["run_id"]) == 1
            ai_calls = await database.ai_calls.find({"session_id": session_id}).to_list(length=20)
            if use_ai:
                # gap_based: the validated deterministic baseline covers every applicable check of
                # GET /items, so no generation request is made (only the provider preflight).
                assert {item["stage"] for item in ai_calls} == {"preflight"}
                assert all(item["actual_provider"] == "nim" and not item["fallback"] for item in ai_calls)
                assert "fixture-key" not in str(ai_calls)
                unit = await database.generation_units.find_one({"session_id": session_id})
                assert unit["ai_calls"] == 0 and unit["gaps"] == [] and unit["status"] == "done"
            else:
                assert ai_calls == []

            # PDF failure is retried from persisted evidence without generating
            # cases again, probing providers, or repeating target requests.
            retry = await client.post("/api/v1/reports", json={"run_id": session["run_id"], "format": "both"})
            assert retry.status_code == 200, retry.text
            after = (await client.get(f"/api/v1/sessions/{session_id}")).json()
            assert after["status"] == "completed"
            assert await database.reports.count_documents({}) == 2
            assert calls == [("GET", "http://127.0.0.1:8001/items")]
            assert len(await database.ai_calls.find({"session_id": session_id}).to_list(length=20)) == len(ai_calls)
    finally:
        app.dependency_overrides.pop(get_current_user_id, None)


@pytest.mark.asyncio
@pytest.mark.parametrize("created_id,expected_calls,passed,blocked", [
    ("item-42", [("POST", "/items"), ("GET", "/items/item-42")], 2, 0),
    ("item-too-long", [("POST", "/items")], 1, 1),
])
async def test_reviewed_workflow_executes_in_dependency_order(monkeypatch, tmp_path, created_id, expected_calls, passed, blocked):
    from app.api.deps import get_current_user_id
    from app.config import Settings
    from app.main import app
    from app.db import mongo
    from app.db.repositories import report_repository, result_repository, run_repository, spec_repository, test_case_repository
    import app.config as config
    import app.generators.orchestrator as generation
    import app.generators.base as generator_base
    import app.ai.orchestrator as gateway
    import app.executor.engine as engine
    import app.executor.runner as runner
    import app.reports.generator as report_generator

    database = mongomock_motor.AsyncMongoMockClient()["workflow_fixture"]
    monkeypatch.setattr(mongo, "_db", database)
    for repository, name in [(spec_repository, "api_specs"), (test_case_repository, "test_cases"),
                             (run_repository, "test_runs"), (result_repository, "test_results"),
                             (report_repository, "reports")]:
        monkeypatch.setattr(repository, "_collection", database[name])
    async def fixture_bulk_upsert(cases):
        for case in cases:
            await test_case_repository.upsert(case)
        return len(cases)
    monkeypatch.setattr(test_case_repository, "bulk_upsert", fixture_bulk_upsert)
    settings = Settings(_env_file=None, ai_enabled=False, rag_enabled=False, reports_dir=str(tmp_path))
    monkeypatch.setattr(config, "get_settings", lambda: settings)
    for module in (generation, generator_base, gateway, runner, report_generator):
        monkeypatch.setattr(module, "get_settings", lambda: settings)
    calls = []
    class FixtureExecutor(engine.TestExecutor):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.client = httpx.AsyncClient(transport=httpx.MockTransport(self.respond))
        @staticmethod
        def respond(request):
            calls.append((request.method, request.url.path))
            return httpx.Response(201, json={"id": created_id}) if request.method == "POST" else httpx.Response(200, json={"id": created_id})
    monkeypatch.setattr(runner, "TestExecutor", FixtureExecutor)
    async def unavailable_pdf(*args):
        raise RuntimeError("simulated missing PDF runtime")
    monkeypatch.setattr(report_generator.asyncio, "to_thread", unavailable_pdf)
    user_id, spec_id = ObjectId(), ObjectId()
    parsed = {"openapi": "3.0.3", "info": {"title": "fixture", "version": "1"}, "paths": {
        "/items": {"post": {"requestBody": {"required": True, "content": {"application/json": {"schema": {
            "type": "object", "required": ["name"], "properties": {"name": {"type": "string"}}}}}},
            "responses": {"201": {"description": "created"}}}},
        "/items/{id}": {"parameters": [{"name": "id", "in": "path", "required": True, "schema": {"type": "string", "maxLength": 10}}],
                        "get": {"responses": {"200": {"description": "ok"}}}},
    }}
    await database.api_specs.insert_one({"_id": spec_id, "user_id": user_id, "name": "fixture", "status": "ready",
        "source_type": "openapi", "source_format": "json", "parsed_spec": parsed, "base_url": "http://127.0.0.1:8001"})
    async def fake_user():
        return user_id
    app.dependency_overrides[get_current_user_id] = fake_user
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://app") as client:
            created = await client.post("/api/v1/sessions", json={"spec_id": str(spec_id), "name": "Workflow fixture",
                "mode": "local", "base_url": "http://127.0.0.1:8001", "categories": ["functional"], "intensity": "standard"})
            assert created.status_code == 201, created.text
            session_id = created.json()["session_id"]
            session = (await client.get(f"/api/v1/sessions/{session_id}")).json()
            approval = await client.post(f"/api/v1/sessions/{session_id}/approve-plan", json={"approved": True, "plan_version": session["plan_version"]})
            assert approval.status_code == 200
            session = (await client.get(f"/api/v1/sessions/{session_id}")).json()
            if session.get("waiting_reason") == "generation_partial":
                partial = await client.post(f"/api/v1/sessions/{session_id}/continue-partial")
                assert partial.status_code == 200, partial.text
            suite = (await client.get(f"/api/v1/sessions/{session_id}/suite")).json()
            parent = next(item for item in suite["cases"] if item["request"]["method"] == "POST")
            child = next(item for item in suite["cases"] if item["request"]["method"] == "GET")
            assert not child["execution_eligible"] and calls == []
            edit_parent = await client.patch(f"/api/v1/specs/{spec_id}/test-cases/{parent['id']}",
                json={"metadata": {"extract": [{"name": "item_id", "path": "$.id"}]}})
            assert edit_parent.status_code == 200, edit_parent.text
            child_request = {**child["request"], "path": "/items/{{item_id}}"}
            edit_child = await client.patch(f"/api/v1/specs/{spec_id}/test-cases/{child['id']}",
                json={"request": child_request, "metadata": {"depends_on": [parent["id"]]}})
            assert edit_child.status_code == 200, edit_child.text
            suite = (await client.get(f"/api/v1/sessions/{session_id}/suite")).json()
            assert all(item["execution_eligible"] for item in suite["cases"]), suite
            approved = await client.post(f"/api/v1/sessions/{session_id}/approve-suite",
                json={"suite_version": suite["suite_version"], "test_case_ids": [parent["id"], child["id"]]})
            assert approved.status_code == 200, approved.text
            assert calls == expected_calls
            session = (await client.get(f"/api/v1/sessions/{session_id}")).json()
            run = (await client.get(f"/api/v1/runs/{session['run_id']}")).json()
            assert run["summary"]["passed"] == passed and run["summary"]["blocked"] == blocked
    finally:
        app.dependency_overrides.pop(get_current_user_id, None)


@pytest.mark.asyncio
@pytest.mark.parametrize("terminal_step,status", [("session_done", "completed"), ("session_interrupted", "interrupted")])
async def test_sse_replays_all_persisted_events_and_unsubscribes(monkeypatch, terminal_step, status):
    from types import SimpleNamespace
    from app.api.deps import get_current_user
    from app.main import app
    from app.db import mongo
    from app.agents.events import _subscribers

    database = mongomock_motor.AsyncMongoMockClient()["event_fixture"]
    monkeypatch.setattr(mongo, "_db", database)
    session_id, user_id = ObjectId(), ObjectId()
    await database.sessions.insert_one({"_id": session_id, "user_id": user_id, "status": status})
    events = [{"session_id": str(session_id), "step": "generate", "message": str(index)} for index in range(1105)]
    events.append({"session_id": str(session_id), "step": terminal_step, "message": "done"})
    inserted = await database.agent_events.insert_many(events)
    async def fake_user():
        return SimpleNamespace(id=user_id)
    app.dependency_overrides[get_current_user] = fake_user
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://app") as client:
            response = await client.get(f"/api/v1/sessions/{session_id}/events")
            assert response.status_code == 200
            assert response.text.count("\ndata: ") == 1106
            response = await client.get(f"/api/v1/sessions/{session_id}/events", headers={"Last-Event-ID": str(inserted.inserted_ids[999])})
            assert response.text.count("\ndata: ") == 106
        assert not _subscribers.get(str(session_id))
    finally:
        app.dependency_overrides.pop(get_current_user, None)


@pytest.mark.asyncio
async def test_sse_replay_does_not_stop_on_an_old_terminal_event(monkeypatch):
    from types import SimpleNamespace
    from app.api.deps import get_current_user
    from app.main import app
    from app.db import mongo

    database = mongomock_motor.AsyncMongoMockClient()["event_retry_fixture"]
    monkeypatch.setattr(mongo, "_db", database)
    session_id, user_id = ObjectId(), ObjectId()
    await database.sessions.insert_one({"_id": session_id, "user_id": user_id, "status": "completed"})
    await database.agent_events.insert_many([
        {"session_id": str(session_id), "step": "session_error", "message": "old failure"},
        {"session_id": str(session_id), "step": "report", "message": "retrying report"},
        {"session_id": str(session_id), "step": "session_done", "message": "completed"},
    ])
    async def fake_user():
        return SimpleNamespace(id=user_id)
    app.dependency_overrides[get_current_user] = fake_user
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://app") as client:
            response = await client.get(f"/api/v1/sessions/{session_id}/events")
        assert response.status_code == 200
        assert "retrying report" in response.text and "session_done" in response.text
        assert "old failure" not in response.text
    finally:
        app.dependency_overrides.pop(get_current_user, None)
