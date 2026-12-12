"""Verify all 6 operating modes: Local/Online API x Local/Cloud/Deterministic AI."""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from bson import ObjectId

from app.agents.planner import PlannerAgent
from app.config import Settings
from app.generators.catalogue import evaluate_checks
from app.parsers import extract_endpoints


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("api_mode", "ai_profile", "owned_host", "expect_security_blocked"),
    [
        ("local", "ollama", True, False),
        ("local", "nim", True, False),
        ("local", "deterministic_only", True, False),
        ("online", "ollama", False, True),
        ("online", "nim", False, True),
        ("online", "deterministic_only", False, True),
    ],
)
async def test_six_operating_modes_independent_and_transparent(api_mode, ai_profile, owned_host, expect_security_blocked):
    settings = Settings(
        _env_file=None,
        ai_enabled=(ai_profile != "deterministic_only"),
        ai_provider=("ollama" if ai_profile == "ollama" else "nim"),
        local_llm_base_url="http://localhost:11434/v1",
        local_llm_model="qwen2.5:7b-instruct",
        nim_api_key="test-key" if ai_profile == "nim" else None,
        nim_default_model="meta/llama" if ai_profile == "nim" else "",
        ai_generation_strategy=("deterministic_only" if ai_profile == "deterministic_only" else "gap_based"),
        rag_enabled=False,
    )
    assert settings.ai_enabled == (ai_profile != "deterministic_only")
    assert settings.effective_configuration()["generation_strategy"] == settings.ai_generation_strategy

    parsed = {
        "openapi": "3.0.0",
        "info": {"title": "Mode Target", "version": "1.0.0"},
        "paths": {
            "/users/{user_id}": {
                "get": {
                    "security": [{"HTTPBearer": []}],
                    "parameters": [{"name": "user_id", "in": "path", "required": True, "schema": {"type": "integer", "example": 1}}],
                    "responses": {"200": {"description": "OK"}},
                }
            },
            "/products": {
                "get": {
                    "parameters": [{"name": "limit", "in": "query", "schema": {"type": "integer", "example": 10}}],
                    "responses": {"200": {"description": "OK"}},
                }
            },
        },
    }
    endpoints = extract_endpoints(parsed)
    ep_users = next(e for e in endpoints if e["path"] == "/users/{user_id}")
    ep_products = next(e for e in endpoints if e["path"] == "/products")

    # Online unattested target still runs functional + edge + malformed exploratory checks,
    # while blocking security checks with an explicit policy reason.
    checks_users = evaluate_checks(
        ep_users,
        categories=["functional", "edge", "malformed", "security"],
        identities={"primary": True, "secondary": True, "anonymous": True},
        fixtures={"user_id": "1"},
        testing_strategy="hybrid",
        mode=api_mode,
        owned_host_attestation=owned_host,
    )
    checks_products = evaluate_checks(
        ep_products,
        categories=["functional", "edge", "malformed", "security"],
        identities={"primary": True, "secondary": True, "anonymous": True},
        testing_strategy="hybrid",
        mode=api_mode,
        owned_host_attestation=owned_host,
    )
    sec_statuses = {c.status for c in checks_users + checks_products if c.category == "security"}
    if expect_security_blocked:
        assert "blocked_by_policy" in sec_statuses
        assert "applicable" not in sec_statuses
        reasons = {c.reason for c in checks_users + checks_products if c.status == "blocked_by_policy"}
        assert any("ownership" in r.lower() or "authorized" in r.lower() for r in reasons)
    else:
        assert "applicable" in sec_statuses

    # Functional, edge, and malformed remain applicable regardless of local vs online AI mode
    assert any(c.status == "applicable" for c in checks_products if c.category == "functional")
    assert any(c.status == "applicable" for c in checks_products if c.category == "edge")
    assert any(c.status == "applicable" for c in checks_users if c.category == "malformed")
