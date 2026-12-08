"""Read paths must sanitize legacy evidence using in-process HTTP and mocked storage."""
from unittest.mock import AsyncMock

import httpx
import mongomock_motor
import pytest
from bson import ObjectId

from app.api.deps import get_current_user_id
from app.db.models import AuthConfig, RunConfig, TestResultInDB, TestRunInDB
from app.db.repositories import result_repository, run_repository
from app.main import app


@pytest.mark.asyncio
async def test_result_endpoints_redact_legacy_evidence_and_keep_owner_scope(monkeypatch):
    from app.db import mongo
    monkeypatch.setattr(mongo, "_db", mongomock_motor.AsyncMongoMockClient()["redaction"])
    owner, outsider, run_id, case_id = ObjectId(), ObjectId(), ObjectId(), ObjectId()
    run = TestRunInDB(_id=run_id, user_id=owner, spec_id=ObjectId(), name="Fixture", config=RunConfig())
    legacy = TestResultInDB(
        _id=ObjectId(), run_id=run_id, test_case_id=case_id, endpoint_id="get_user",
        category="security", status="failed",
        request_sent={"method": "GET", "url": "http://user:url-password@localhost/a?token=query-secret",
                      "headers": {"Authorization": "Bearer header-secret"}, "body": '{"password":"body-secret"}'},
        response={"status_code": 200, "duration_ms": 1, "body": '{"token":"response-secret"}'},
        assertions=[{"assertion": {"type": "json_path", "path": "$.password", "operator": "eq", "value": "expected-secret"},
                     "result": False, "actual": "actual-secret", "expected": "expected-secret",
                     "message": "actual-secret", "evidence": {"copy": "actual-secret"}}],
    )

    async def owned_run(requested_id, requested_user):
        return run if requested_user == owner and requested_id == run_id else None

    monkeypatch.setattr(run_repository, "get_by_id", owned_run)
    monkeypatch.setattr(result_repository, "attempt_history", AsyncMock(return_value=[]))
    monkeypatch.setattr(result_repository, "get_by_id", AsyncMock(return_value=legacy))
    monkeypatch.setattr(result_repository, "list_by_run", AsyncMock(return_value=[legacy]))
    monkeypatch.setattr(result_repository, "count_by_run", AsyncMock(return_value=1))

    async def as_owner():
        return owner

    async def as_outsider():
        return outsider

    urls = [f"/api/v1/runs/{run_id}/results", f"/api/v1/runs/{run_id}/results/{legacy.id}"]
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        try:
            app.dependency_overrides[get_current_user_id] = as_owner
            for url in urls:
                response = await client.get(url)
                assert response.status_code == 200
                for secret in ("url-password", "query-secret", "header-secret", "body-secret", "response-secret", "actual-secret", "expected-secret"):
                    assert secret not in response.text
                assert "[REDACTED]" in response.text
            app.dependency_overrides[get_current_user_id] = as_outsider
            for url in urls:
                assert (await client.get(url)).status_code == 404
        finally:
            app.dependency_overrides.pop(get_current_user_id, None)


def test_run_response_redacts_legacy_target_url_and_retains_auth_metadata():
    from app.api.routes.runs import _run_response

    run = TestRunInDB(_id=ObjectId(), user_id=ObjectId(), spec_id=ObjectId(), name="Fixture",
                      config=RunConfig(base_url_override="http://user:url-password@localhost/a?token=query-secret",
                                       auth_override=AuthConfig(type="bearer", token="auth-secret", token_env_var="API_TOKEN")))
    payload = _run_response(run).model_dump()
    assert "url-password" not in str(payload)
    assert "query-secret" not in str(payload)
    assert "auth-secret" not in str(payload)
    assert payload["config"]["auth_override"] == {"type": "bearer", "token_env_var": "API_TOKEN"}
