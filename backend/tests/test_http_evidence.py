import asyncio
import json
from pathlib import Path

import httpx
import pytest
from bson import ObjectId

from app.db.models import AuthConfig, RunConfig, TestCaseInDB, TestResultInDB, TestRunInDB
from app.executor.engine import TestExecutor as Executor
from app.executor.runner import RunContext
from app.reports.data import make_report_data
from app.reports.generator import ReportGenerator


def case(identity="primary"):
    return TestCaseInDB(
        _id=ObjectId(),
        spec_id=ObjectId(),
        endpoint_id="items",
        category="functional",
        subcategory="read",
        title="Read items",
        description="Verify the documented response",
        request={"method": "GET", "path": "/items"},
        expected={"status_code": 200},
        metadata={
            "identity": identity,
            "generated_by": "deterministic",
            "generation_prompt_hash": "",
            "tokens_used": 0,
            "request_hash": "sample",
        },
    )


def context(**kwargs):
    return RunContext(ObjectId(), RunConfig(base_url_override="http://127.0.0.1:8001", **kwargs))


@pytest.mark.asyncio
@pytest.mark.parametrize("value", [{}, [], False, 0, "", None])
async def test_serialized_json_and_export_round_trip(value, tmp_path):
    observed = []

    def handle(request):
        observed.append(request)
        return httpx.Response(200, content=request.content, headers={"Content-Type": "application/json"})

    executor = Executor(transport=httpx.MockTransport(handle))
    tc = case()
    tc.request.method = "POST"
    tc.request.body = value
    if value is None:
        tc.request.json_null = True
    tc.request.query_params = {"page": 2, "token": "private-example"}
    ctx = context()
    try:
        result = await executor.execute_test_case(tc, ctx)
    finally:
        await executor.close()
    assert result.dispatch_state == "response_received"
    assert "?page=2" in result.prepared_request.url and "private-example" not in result.model_dump_json()
    assert result.prepared_request.headers["content-length"] == str(len(observed[0].content))
    for body in [result.prepared_request.body_evidence, result.response.body_evidence]:
        assert body.body_present and json.dumps(body.body_content) == json.dumps(value)
        assert body.body_size_bytes == len(observed[0].content)
    loaded = TestResultInDB(_id=ObjectId(result.attempt_id), **result.model_dump())
    run = TestRunInDB(_id=ctx.run_id, user_id=ObjectId(), spec_id=tc.spec_id, name="Fixture", config=ctx.config)
    report = make_report_data(run, [loaded], [], "Fixture")
    generator = ReportGenerator()
    generator.reports_dir = tmp_path
    html = Path(await generator._generate_html(report)).read_text()
    assert "Prepared request" in html and "private-example" not in html
    assert f"<pre>{json.dumps(value)}</pre>" in html
    assert json.dumps(
        report.to_json()["results"][0]["prepared_request"]["body_evidence"]["body_content"]
    ) == json.dumps(value)


@pytest.mark.asyncio
async def test_stateless_connections_never_inherit_cookies_or_client_auth():
    received = []

    def handle(request):
        received.append((request.headers.get("authorization"), request.headers.get("cookie")))
        return httpx.Response(200, headers={"Set-Cookie": "session=test-cookie; Path=/"})

    executor = Executor(transport=httpx.MockTransport(handle))
    ctx = context(
        auth_override=AuthConfig(token="primary-fixture"), auth_secondary=AuthConfig(token="secondary-fixture")
    )
    executor.client.headers.update({"Authorization": "default-secret", "Cookie": "default-cookie"})
    try:
        for identity in ["primary", "anonymous", "secondary", "primary", "anonymous"]:
            result = await executor.execute_test_case(case(identity), ctx)
            assert result.prepared_request.body_evidence.body_present is False
            assert not any(
                v in result.model_dump_json()
                for v in ["primary-fixture", "secondary-fixture", "test-cookie", "default-secret", "default-cookie"]
            )
        assert list(executor.client.cookies) == []
    finally:
        await executor.close()
    assert received == [
        (auth, None)
        for auth in ["Bearer primary-fixture", None, "Bearer secondary-fixture", "Bearer primary-fixture", None]
    ]
    assert executor.client.is_closed


@pytest.mark.asyncio
async def test_timeout_retains_prepared_evidence_and_missing_credentials_retain_plan():
    async def timeout(request):
        await asyncio.sleep(0.01)
        raise httpx.ReadTimeout("private-error", request=request)

    executor = Executor(transport=httpx.MockTransport(timeout))
    try:
        error = await executor.execute_test_case(case(), context())
        blocked = await executor.execute_test_case(
            case(), context(auth_override=AuthConfig(token_env_var="UNSET_TEST_CREDENTIAL"))
        )
    finally:
        await executor.close()
    assert error.duration_ms >= 10 and error.dispatch_state == "transport_error" and error.prepared_request
    assert error.response is None and error.error == "ReadTimeout"
    assert blocked.status == "blocked" and not blocked.dispatch_attempted and not blocked.prepared_request
    assert blocked.planned_request["endpoint_template"] == "/items" and blocked.response is None


@pytest.mark.asyncio
async def test_confirmation_requires_the_applicable_contract_and_complete_body():
    from app.analyzer.findings import classify_results
    from app.analyzer.review import review_guidance

    tc = case()
    tc.expected.response_schema = {"type": "object", "required": ["name"]}
    executor = Executor(transport=httpx.MockTransport(lambda _: httpx.Response(200, json={"id": 3})))
    try:
        result = await executor.execute_test_case(tc, context())
    finally:
        await executor.close()
    loaded = TestResultInDB(_id=ObjectId(result.attempt_id), **result.model_dump())

    def classify():
        return classify_results([loaded], run_id=str(loaded.run_id), user_id="fixture", session_id=None)[0]

    assert classify()["confirmation_status"] == "inconclusive"
    loaded.validated_contract = {"status": 200, "required_properties": ["name"], "media_type": "application/json"}
    finding = classify()
    assert finding["confirmation_status"] == "confirmed" and finding["finding_type"] == "contract_violation"
    assert review_guidance(finding, False)["references"] == []
    activity = review_guidance(finding, True)
    assert activity["references"] == [finding["rag_sources"][0]["id"]]
    assert "required properties" in finding["rag_sources"][0]["text"]
    loaded.response.body_evidence.body_truncated = True
    assert classify()["confirmation_status"] == "inconclusive"


@pytest.mark.asyncio
async def test_interrupted_response_and_cancellation_do_not_erase_the_dispatch_boundary():
    class Interrupted(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"partial"
            raise httpx.ReadError("private-error")

    executor = Executor(transport=httpx.MockTransport(lambda _: httpx.Response(200, stream=Interrupted())))
    try:
        result = await executor.execute_test_case(case(), context())
        assert result.status == "error" and result.dispatch_state == "response_received"
        assert result.response.status_code == 200 and result.response.body_evidence.body_unavailable_reason
    finally:
        await executor.close()
    started = asyncio.Event()

    async def waiting(_request):
        started.set()
        await asyncio.Event().wait()

    executor = Executor(transport=httpx.MockTransport(waiting))
    try:
        task = asyncio.create_task(executor.execute_test_case(case(), context()))
        await asyncio.wait_for(started.wait(), timeout=1)
        task.cancel()
        result = await task
        assert result.dispatch_state == "cancelled" and result.dispatch_attempted
        assert result.prepared_request and result.response is None
    finally:
        await executor.close()


@pytest.mark.asyncio
async def test_versioned_downloads_keep_snapshot_and_reject_unsafe_paths(monkeypatch, tmp_path):
    import hashlib
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from fastapi import HTTPException
    from mongomock_motor import AsyncMongoMockClient

    from app.api.routes import reports as routes
    from app.db.repositories import report_repository

    run = TestRunInDB(
        _id=ObjectId(), user_id=ObjectId(), spec_id=ObjectId(), name="Versioned fixture", config=RunConfig()
    )
    generator = ReportGenerator()
    generator.reports_dir = tmp_path
    reports = AsyncMongoMockClient().fixture.reports
    monkeypatch.setattr(report_repository, "_collection", reports)
    monkeypatch.setattr(routes, "get_settings", lambda: SimpleNamespace(reports_dir=str(tmp_path)))
    monkeypatch.setattr(
        generator,
        "collect_data",
        AsyncMock(side_effect=[make_report_data(run, [], [], "First"), make_report_data(run, [], [], "Second")]),
    )
    for _ in range(2):
        await generator.generate(run.id, run.user_id)
    versions = await report_repository.list_by_user(run.user_id)
    assert len(versions) == 2 and versions[0].version != versions[1].version
    for report in versions:
        download = await routes.download_report(str(report.id), run.user_id, "json")
        data = Path(download.path).read_bytes()
        assert hashlib.sha256(data).hexdigest() == report.report_data_hash
        assert json.loads(data)["report_id"] == str(report.id)
        with pytest.raises(HTTPException) as denied:
            await routes.download_report(str(report.id), ObjectId(), "json")
        assert denied.value.status_code == 404
    await reports.update_one({"_id": versions[0].id}, {"$set": {"html_path": str(tmp_path / "../outside.html")}})
    with pytest.raises(HTTPException) as unsafe:
        await routes.download_report(str(versions[0].id), run.user_id, "html")
    assert unsafe.value.status_code == 404


@pytest.mark.asyncio
async def test_generation_deadline_preserves_already_written_functional_baseline(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    import app.generators.orchestrator as generation
    from app.config import Settings
    from app.db.repositories import spec_repository, test_case_repository

    settings = Settings(_env_file=None, ai_enabled=False, rag_enabled=False, ai_generation_strategy="comprehensive")
    settings.ai_enabled = True
    settings.unit_deadline_seconds = 0.1
    monkeypatch.setattr(generation, "get_settings", lambda: settings)
    spec = SimpleNamespace(parsed_spec={"paths": {"/items": {"get": {
        "parameters": [{"name": "limit", "in": "query", "required": True,
                        "schema": {"type": "integer", "minimum": 1, "maximum": 100}}],
        "responses": {"200": {"description": "OK"}, "400": {"description": "Invalid"}}}}}})
    monkeypatch.setattr(spec_repository, "get_by_id", AsyncMock(return_value=spec))
    written = []

    async def save(cases):
        written.extend(cases)
        return len(cases)

    monkeypatch.setattr(test_case_repository, "bulk_upsert", save)
    entered = []

    async def stalled(**kwargs):
        entered.append(len(written))
        await asyncio.Event().wait()

    orchestrator = generation.GenerationOrchestrator()
    monkeypatch.setattr(orchestrator.enhancer, "enhance", stalled)
    try:
        outcome = await orchestrator.generate_for_spec(str(ObjectId()), str(ObjectId()), ["functional", "malformed", "edge"])
    finally:
        await orchestrator.close()
    # The validated baseline was written before the AI call started and survives its deadline.
    baseline = len(written)
    assert baseline >= 3 and entered == [baseline]
    assert outcome["degraded"] == 1 and outcome["failed"] == 0 and outcome["done"] == 1
    assert "deterministic cases retained" in outcome["errors"][0]


@pytest.mark.asyncio
async def test_stale_reservation_release_requires_visible_commit(monkeypatch):
    from datetime import UTC, datetime, timedelta

    from mongomock_motor import AsyncMongoMockClient

    from app.agents.suite_review import reconcile_suite_write
    from app.db import mongo

    db = AsyncMongoMockClient().fixture
    monkeypatch.setattr(mongo, "_db", db)
    token = str(ObjectId.from_datetime(datetime.now(UTC) - timedelta(hours=1)))
    owner, case_id = ObjectId(), ObjectId()
    session = {
        "_id": ObjectId(),
        "user_id": owner,
        "status": "waiting_approval",
        "suite_version": 5,
        "suite_write_pending": token,
        "suite_write_operation": "edit",
        "suite_write_case_id": case_id,
    }
    await db.sessions.insert_one(session.copy())
    await db.test_cases.insert_one({"_id": case_id})
    assert not await reconcile_suite_write(session, owner)
    await db.test_cases.update_one({"_id": case_id}, {"$set": {"last_suite_write": token}})
    assert await reconcile_suite_write(session, owner)
    assert not await reconcile_suite_write(session, owner)
    saved = await db.sessions.find_one({"_id": session["_id"]})
    assert saved["suite_version"] == 6 and "suite_write_pending" not in saved


@pytest.mark.parametrize(
    "kind",
    [
        "contract_violation",
        "environment_error",
        "test_definition_error",
        "functional_defect",
        "security_finding",
        "unrecognized",
    ],
)
def test_local_guidance_only_references_matching_sections(kind):
    from app.analyzer.review import review_guidance

    finding = {"finding_type": kind, "rag_sources": []}
    activity = review_guidance(finding, True)
    if kind == "unrecognized":
        assert activity["status"] == "no_relevant_context" and activity["references"] == []
    else:
        assert len(activity["references"]) == 1 and f"#{kind}@" in activity["references"][0]
        assert activity["references"] == [finding["rag_sources"][0]["id"]]


@pytest.mark.parametrize("raw,media,fmt", [
    (b"", "text/plain", "text"),
    (b"x=&x=second&password=fixture-private", "application/x-www-form-urlencoded", "form"),
    (b"\x00\xffprivate binary", "application/octet-stream", "binary"),
    (b"--boundary\nfile contents", "multipart/form-data; boundary=boundary", "binary"),
])
def test_safe_body_representations(raw, media, fmt):
    from app.executor.evidence import body_evidence
    body = body_evidence(raw, media, present=True)
    assert body.body_present and body.body_format == fmt and body.body_size_bytes == len(raw)
    if fmt == "form":
        assert body.body_content["x"] == ["", "second"] and body.body_redacted
        assert "fixture-private" not in body.model_dump_json()
    elif fmt == "binary":
        assert body.body_content is None and body.body_unavailable_reason
    else:
        assert body.body_content == ""
