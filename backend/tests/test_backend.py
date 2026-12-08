import pytest
from bson import ObjectId

from app.core.security import (
    create_access_token,
    create_refresh_token,
    hash_password,
    verify_password,
    verify_token,
)
from app.db.models import (
    Assertion,
    ExpectedResponse,
    RequestSent,
    RequestTemplate,
    ResponseReceived,
    TestCaseBase,
    TestCaseMetadata,
    UserBase,
    UserInDB,
)
from app.executor.assertions import evaluate_assertions
from app.main import app
from app.parsers.openapi import parse_openapi_spec
from app.parsers.postman import parse_postman_collection


def test_password_hashing():
    pw = "SuperSecurePassword123!"
    hashed = hash_password(pw)
    assert verify_password(pw, hashed) is True
    assert verify_password("WrongPassword", hashed) is False


def test_jwt_tokens():
    user_id = str(ObjectId())
    access_token = create_access_token(user_id)
    assert verify_token(access_token, "access") == user_id
    assert verify_token(access_token, "refresh") is None

    refresh_token = create_refresh_token(user_id)
    assert verify_token(refresh_token, "refresh") == user_id
    assert verify_token(refresh_token, "access") is None


def test_pydantic_objectid_models():
    user_id = ObjectId()
    user = UserInDB(
        _id=user_id,
        email="test@example.com",
        password_hash="hashed",
    )
    assert user.id == user_id
    assert user.email == "test@example.com"

    tc = TestCaseBase(
        spec_id=ObjectId(),
        endpoint_id="get_users",
        category="functional",
        subcategory="happy_path",
        title="Get Users List",
        description="Verify users can be fetched",
        request=RequestTemplate(method="GET", path="/users"),
        expected=ExpectedResponse(status_code=200),
        metadata=TestCaseMetadata(
            generated_by="ai",
            generation_prompt_hash="hash",
            tokens_used=100,
            request_hash="reqhash",
        ),
    )
    assert isinstance(tc.spec_id, ObjectId)
    assert tc.endpoint_id == "get_users"


def test_assertions_evaluator():
    assertions = [
        Assertion(type="status_code", path="", operator="eq", value=200),
        Assertion(type="header", path="content-type", operator="contains", value="application/json"),
        Assertion(type="json_path", path="$.users[0].id", operator="eq", value=1),
    ]
    results = evaluate_assertions(
        assertions=assertions,
        status_code=200,
        headers={"content-type": "application/json; charset=utf-8"},
        body='{"users": [{"id": 1, "name": "Alice"}]}',
    )
    assert len(results) == 3
    assert all(r.result for r in results)


@pytest.mark.asyncio
async def test_openapi_parser():
    sample_spec = """
openapi: 3.0.3
info:
  title: Test API
  version: 1.0.0
paths:
  /users:
    get:
      summary: List users
      responses:
        '200':
          description: OK
"""
    spec, endpoints, version, base_url = await parse_openapi_spec(sample_spec)
    assert spec["info"]["title"] == "Test API"
    assert len(endpoints) == 1
    assert endpoints[0]["method"] == "GET"
    assert endpoints[0]["path"] == "/users"
    assert version == "3.0.3"


@pytest.mark.asyncio
async def test_postman_parser():
    sample_postman = """{
  "info": {
    "name": "Sample Postman Collection",
    "schema": "https://schema.getpostman.com/json/collection/v2.1.0/collection.json"
  },
  "item": [
    {
      "name": "Get Items",
      "request": {
        "method": "GET",
        "url": {
          "raw": "https://api.example.com/items",
          "path": ["items"]
        }
      }
    }
  ]
}"""
    spec, endpoints, version, base_url = await parse_postman_collection(sample_postman)
    assert spec["info"]["title"] == "Sample Postman Collection"
    assert len(endpoints) == 1
    assert endpoints[0]["method"] == "GET"
    assert endpoints[0]["path"] == "/items"


@pytest.mark.asyncio
async def test_postman_string_url_does_not_include_target_origin():
    import json
    collection = {"info": {"name": "sample"}, "item": [
        {"name": "items", "request": {"method": "GET", "url": "https://example.invalid/items?limit=1"}},
        {"name": "orders", "request": {"method": "GET", "url": "{{baseUrl}}/orders"}},
    ]}
    _, endpoints, _, _ = await parse_postman_collection(json.dumps(collection))
    assert [item["path"] for item in endpoints] == ["/items", "/orders"]


@pytest.mark.asyncio
async def test_health_check():
    import httpx

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/health")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "healthy"
    assert "version" in data


def test_api_spec_in_db_legacy_compatibility():
    from app.db.models import APISpecInDB

    legacy_doc = {
        "_id": ObjectId(),
        "user_id": ObjectId(),
        "name": "legacy-openapi-spec",
    }
    spec = APISpecInDB(**legacy_doc)
    assert spec.name == "legacy-openapi-spec"
    assert spec.raw_content == ""
    assert spec.spec_hash == ""
    assert spec.endpoints_count == 0


def test_make_json_serializable_handles_datetimes_and_objects():
    import json
    from datetime import date, datetime
    from app.core.exceptions import _make_json_serializable

    now = datetime.now()
    today = date.today()
    oid = ObjectId()

    payload = {
        "id": oid,
        "created_at": now,
        "date": today,
        "items": [1, "two", {"oid": oid, "dt": now}],
        "custom": object(),
    }

    serialized = _make_json_serializable(payload)
    dumped = json.dumps(serialized)
    assert str(oid) in dumped
    assert now.isoformat() in dumped
    assert today.isoformat() in dumped


@pytest.fixture
def provider_environment(monkeypatch):
    """Supply provider settings through the environment so the test needs no backend/.env."""
    from app.config import get_settings

    for name, value in {"AI_ENABLED": "true", "AI_PROVIDER": "nim", "NIM_API_KEY": "fixture-key",
                        "NIM_DEFAULT_MODEL": "fixture/nim-model", "OPENROUTER_DEFAULT_MODEL": "fixture/router-model",
                        "AI_PRIMARY_PROVIDER": ""}.items():
        monkeypatch.setenv(name, value)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_provider_models_and_routing_come_from_environment_settings(provider_environment):
    from app.config import get_settings
    from app.ai.providers.openrouter import OpenRouterProvider
    from app.ai.providers.openai_compat import make_openrouter_provider

    settings = get_settings()
    assert settings.nim_default_model == "fixture/nim-model"
    assert settings.ai_primary_provider in {"nim", "openrouter", "ollama"}
    assert settings.default_model_for(settings.ai_primary_provider)
    # Cloud presets must still read their model from settings even when unused.
    assert settings.nim_default_model
    assert settings.nim_base_url

    # OpenRouterProvider defaults to settings model
    provider = OpenRouterProvider()
    assert provider.default_model == settings.openrouter_default_model

    # make_openrouter_provider defaults to settings model
    preset = make_openrouter_provider()
    assert preset.default_model == settings.openrouter_default_model

    from app.ai.providers.nim import NIMProvider
    from app.ai.providers.openai_compat import make_nim_provider
    nim_provider = NIMProvider()
    assert nim_provider.default_model == settings.nim_default_model
    nim_preset = make_nim_provider()
    assert nim_preset.default_model == settings.nim_default_model

    from app.ai.providers.openai_compat import get_provider_presets

    presets = get_provider_presets()
    assert presets["nim"]["default_base_url"] == settings.nim_base_url
    assert presets["nim"]["default_model"] == settings.nim_default_model
    assert "api_key" not in presets["nim"]


def test_spec_models_default_status():
    from datetime import datetime
    from app.db.models import APISpecInDB
    from app.api.schemas.specs import SpecResponse

    spec = APISpecInDB(
        _id=ObjectId(),
        user_id=ObjectId(),
        name="test_spec",
    )
    assert spec.status == "pending"

    resp = SpecResponse(
        id=str(ObjectId()),
        name="test_spec",
        source_type="openapi",
        source_format="json",
        created_at=datetime.now(),
        updated_at=datetime.now(),
    )
    assert resp.status == "pending"

