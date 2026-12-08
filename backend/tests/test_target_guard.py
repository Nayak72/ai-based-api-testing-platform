"""Tests for TargetGuard."""

import pytest

from app.safety.target_guard import RunMode, TargetGuard


@pytest.fixture
def local_guard():
    return TargetGuard(mode=RunMode.LOCAL, owned_allowlist=[])


@pytest.fixture
def online_guard():
    return TargetGuard(mode=RunMode.ONLINE, owned_allowlist=[])


def test_localhost_allowed_in_local(local_guard):
    ok, _ = local_guard.check_url("http://localhost:8080/api")
    assert ok


def test_loopback_blocked_in_online(online_guard):
    ok, reason = online_guard.check_url("http://127.0.0.1/api")
    assert not ok
    assert "blocked" in reason.lower() or "private" in reason.lower() or "loopback" in reason.lower()


def test_link_local_blocked_in_online(online_guard):
    ok, reason = online_guard.check_url("http://169.254.169.254/latest/meta-data/")
    assert not ok


def test_private_range_blocked_in_online(online_guard):
    ok, reason = online_guard.check_url("http://192.168.1.1/api")
    assert not ok


def test_public_url_allowed_in_online(online_guard):
    ok, _ = online_guard.check_url("https://93.184.216.34/v1")
    assert ok


def test_public_hostname_with_dns(online_guard):
    from unittest.mock import patch

    with patch("socket.getaddrinfo", return_value=[(None, None, None, None, ("93.184.216.34", 443))]):
        ok, _ = online_guard.check_url("https://api.example.com/v1")
        assert ok


def test_allowlist_cannot_bypass_private_destination():
    guard = TargetGuard(mode=RunMode.ONLINE, owned_allowlist=["myapi.internal.example.com"])
    from unittest.mock import patch

    with patch("socket.getaddrinfo", return_value=[(None, None, None, None, ("10.0.0.7", 443))]):
        ok, reason = guard.check_url("https://myapi.internal.example.com/api")
    assert not ok
    assert "blocked" in reason.lower()


def test_invalid_mode_is_rejected_not_downgraded_to_local():
    with pytest.raises(ValueError):
        TargetGuard(mode="internet")


def test_mixed_public_and_private_dns_answers_are_blocked():
    guard = TargetGuard(mode=RunMode.ONLINE)
    from unittest.mock import patch

    with patch(
        "socket.getaddrinfo",
        return_value=[
            (None, None, None, None, ("93.184.216.34", 443)),
            (None, None, None, None, ("10.0.0.7", 443)),
        ],
    ):
        ok, reason = guard.check_url("https://example.test/api")
    assert not ok
    assert "mixed" in reason.lower()


def test_url_whitespace_and_auto_protocol(local_guard):
    # Leading whitespace and quotes
    ok, _ = local_guard.check_url("  http://localhost:8080/api  ")
    assert ok

    # Auto-protocol for localhost
    ok2, _ = local_guard.check_url("localhost:8080/api")
    assert ok2


@pytest.mark.parametrize("host", ["0.0.0.0", "::", "240.0.0.1", "255.255.255.255", "192.0.2.1", "2001:db8::1", "::ffff:0.0.0.0"])
def test_unspecified_reserved_and_documentation_addresses_are_not_local_targets(local_guard, host):
    from ipaddress import ip_address

    literal = f"[{host}]" if ip_address(host).version == 6 else host
    allowed, _ = local_guard.check_url(f"http://{literal}/api")
    assert not allowed


@pytest.mark.parametrize("host", ["10.0.0.7", "172.16.0.1", "192.168.1.1", "fd00::1", "::ffff:10.0.0.7"])
def test_private_ranges_remain_classified_for_explicit_ownership_checks(local_guard, host):
    assert local_guard._classify_host(host) == "private"


@pytest.mark.parametrize("address,classification,allowed", [
    ("127.0.0.1", "loopback", True),
    ("192.168.1.1", "private", True),
    ("93.184.216.34", "public", False),
])
def test_special_host_names_are_classified_from_dns(monkeypatch, local_guard, address, classification, allowed):
    import socket

    monkeypatch.setattr(socket, "getaddrinfo", lambda *args, **kwargs: [(None, None, None, None, (address, 0))])
    decision = local_guard.check("http://host.docker.internal/api", RunMode.LOCAL)
    assert decision.classification == classification
    assert decision.allowed is allowed


@pytest.mark.asyncio
async def test_private_docker_host_requires_session_ownership_attestation(monkeypatch):
    import socket
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from bson import ObjectId
    from fastapi import BackgroundTasks, HTTPException
    from app.api.routes import sessions
    from app.db.repositories import spec_repository
    import app.config as config

    monkeypatch.setattr(socket, "getaddrinfo", lambda *args, **kwargs: [(None, None, None, None, ("192.168.1.1", 0))])
    monkeypatch.setattr(config, "get_settings", lambda: SimpleNamespace(
        owned_host_allowlist=[], ai_snapshot=lambda: {"enabled": False},
    ))
    monkeypatch.setattr(spec_repository, "get_by_id", AsyncMock(return_value=SimpleNamespace(
        status="ready", parsed_spec={"paths": {"/items": {"get": {}}}}, base_url=None,
    )))
    inserted = AsyncMock(return_value=SimpleNamespace(inserted_id=ObjectId()))
    monkeypatch.setattr(sessions, "get_collection", lambda name: SimpleNamespace(insert_one=inserted))
    body = sessions.SessionCreate(spec_id=str(ObjectId()), name="Test", base_url="http://host.docker.internal:8001")

    with pytest.raises(HTTPException) as denied:
        await sessions.create_session(body, BackgroundTasks(), ObjectId())
    assert denied.value.status_code == 403
    inserted.assert_not_awaited()

    body.owned_host_attestation = True
    result = await sessions.create_session(body, BackgroundTasks(), ObjectId())
    assert result["status"] == "pending"
    inserted.assert_awaited_once()


@pytest.mark.asyncio
async def test_online_security_allows_attested_public_host_without_allowlist(monkeypatch):
    import socket
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from bson import ObjectId
    from fastapi import BackgroundTasks, HTTPException
    from app.api.routes import sessions
    from app.db.repositories import spec_repository
    import app.config as config

    monkeypatch.setattr(socket, "getaddrinfo", lambda *args, **kwargs: [(None, None, None, None, ("93.184.216.34", 0))])
    settings = SimpleNamespace(owned_host_allowlist=[], ai_snapshot=lambda: {"enabled": False})
    monkeypatch.setattr(config, "get_settings", lambda: settings)
    monkeypatch.setattr(spec_repository, "get_by_id", AsyncMock(return_value=SimpleNamespace(
        status="ready", parsed_spec={"paths": {"/items": {"get": {}}}}, base_url=None,
    )))
    inserted = AsyncMock(return_value=SimpleNamespace(inserted_id=ObjectId()))
    monkeypatch.setattr(sessions, "get_collection", lambda name: SimpleNamespace(insert_one=inserted))
    body = sessions.SessionCreate(spec_id=str(ObjectId()), name="Fixture", mode="online",
                                  base_url="https://fixture.example", categories=["security"], owned_host_attestation=True)

    assert (await sessions.create_session(body, BackgroundTasks(), ObjectId()))["status"] == "pending"
    inserted.assert_awaited_once()


def test_online_security_still_requires_attestation():
    from bson import ObjectId
    from pydantic import ValidationError
    from app.api.routes.sessions import SessionCreate

    with pytest.raises(ValidationError, match="attestation"):
        SessionCreate(spec_id=str(ObjectId()), name="Fixture", mode="online",
                      base_url="https://fixture.example", categories=["security"])


@pytest.mark.asyncio
@pytest.mark.parametrize("mode,address", [("online", "93.184.216.34"), ("local", "192.168.1.10")])
async def test_quick_test_requires_attestation_but_not_allowlist(monkeypatch, mode, address):
    import socket
    from types import SimpleNamespace
    import httpx
    import app.config as config
    from app.api.routes import quick_test as quick
    from bson import ObjectId
    from fastapi import HTTPException

    monkeypatch.setattr(socket, "getaddrinfo", lambda *args, **kwargs: [(None, None, None, None, (address, 0))])
    monkeypatch.setattr(config, "get_settings", lambda: SimpleNamespace(max_response_body_bytes=1024))
    requests = []
    original_client = httpx.AsyncClient
    def client(**kwargs):
        return original_client(transport=httpx.MockTransport(
            lambda request: (requests.append(request), httpx.Response(200, json={"ok": True}))[1]), **kwargs)
    monkeypatch.setattr(quick.httpx, "AsyncClient", client)
    body = quick.QuickTestRequest(url="http://fixture.example/api", mode=mode)
    with pytest.raises(HTTPException, match="ownership attestation"):
        await quick.quick_test(body, ObjectId())
    assert not requests
    body.owned_host_attestation = True
    result = await quick.quick_test(body, ObjectId())
    assert result.status_code == 200 and result.body == {"ok": True}
    assert len(requests) == 1
