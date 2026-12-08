"""Exercise target authorization using in-process API and mocked upstream HTTP."""
import socket
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from bson import ObjectId


@pytest.mark.asyncio
async def test_online_security_session_accepts_attested_host_without_allowlist(monkeypatch):
    import app.config as config
    from app.api.deps import get_current_user_id
    from app.api.routes import sessions
    from app.db.repositories import spec_repository
    from app.main import app

    monkeypatch.setattr(socket, "getaddrinfo", lambda *args, **kwargs: [(None, None, None, None, ("93.184.216.34", 0))])
    monkeypatch.setattr(config, "get_settings", lambda: SimpleNamespace(ai_snapshot=lambda: {"enabled": False}))
    monkeypatch.setattr(spec_repository, "get_by_id", AsyncMock(return_value=SimpleNamespace(
        status="ready", parsed_spec={"paths": {"/items": {"get": {}}}}, base_url=None)))
    inserted = AsyncMock(return_value=SimpleNamespace(inserted_id=ObjectId()))
    monkeypatch.setattr(sessions, "get_collection", lambda name: SimpleNamespace(insert_one=inserted))
    monkeypatch.setattr(sessions.PipelineRunner, "run", AsyncMock())
    async def owner():
        return ObjectId()
    app.dependency_overrides[get_current_user_id] = owner
    payload = {"spec_id": str(ObjectId()), "name": "Fixture", "mode": "online",
               "base_url": "https://fixture.example", "categories": ["security"]}
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://app") as client:
            denied = await client.post("/api/v1/sessions", json=payload)
            assert denied.status_code == 422
            accepted = await client.post("/api/v1/sessions", json={**payload, "owned_host_attestation": True})
            assert accepted.status_code == 201
            blocked = await client.post("/api/v1/sessions", json={**payload, "base_url": "http://127.0.0.1:8001",
                                                                   "owned_host_attestation": True})
            assert blocked.status_code == 403
        inserted.assert_awaited_once()
    finally:
        app.dependency_overrides.pop(get_current_user_id, None)


@pytest.mark.asyncio
async def test_online_quick_request_still_requires_attestation(monkeypatch):
    import app.config as config
    from app.api.deps import get_current_user_id
    from app.api.routes import quick_test as quick
    from app.main import app

    monkeypatch.setattr(socket, "getaddrinfo", lambda *args, **kwargs: [(None, None, None, None, ("93.184.216.34", 0))])
    monkeypatch.setattr(config, "get_settings", lambda: SimpleNamespace(max_response_body_bytes=1024))
    requests = []
    real_client = httpx.AsyncClient
    def upstream_client(**kwargs):
        return real_client(transport=httpx.MockTransport(
            lambda request: (requests.append(request), httpx.Response(200, json={"ok": True}))[1]), **kwargs)
    monkeypatch.setattr(quick.httpx, "AsyncClient", upstream_client)
    async def owner():
        return ObjectId()
    app.dependency_overrides[get_current_user_id] = owner
    payload = {"url": "https://fixture.example/api", "mode": "online"}
    try:
        async with real_client(transport=httpx.ASGITransport(app=app), base_url="http://app") as client:
            denied = await client.post("/api/v1/quick-test", json=payload)
            assert denied.status_code == 403 and not requests
            accepted = await client.post("/api/v1/quick-test", json={**payload, "owned_host_attestation": True})
            assert accepted.status_code == 200 and accepted.json()["status_code"] == 200
            assert len(requests) == 1
    finally:
        app.dependency_overrides.pop(get_current_user_id, None)
