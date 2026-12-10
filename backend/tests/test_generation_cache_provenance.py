"""Cached templates cannot cross provenance or leak fixture values."""
import json

import pytest
from bson import ObjectId

from app.db.models import TestCaseCreate
from app.generators.cache import GenerationCache, cache_key_fields, cacheable


def key(**overrides):
    values = dict(specification_hash="spec", endpoint={"endpoint_id": "get", "method": "GET", "path": "/"},
                  applicable_check_ids=["check"], gap_ids=["check"], strategy="gap_based", provider="primary",
                  model="model", prompt_version="prompt", knowledge_version="knowledge", retrieved_chunk_ids=[])
    values.update(overrides)
    return cache_key_fields(**values)


def case(provider="primary", model="model"):
    return TestCaseCreate(spec_id=ObjectId(), endpoint_id="get", category="functional", subcategory="success",
                          title="Success", description="A reusable case", request={"method": "GET", "path": "/"},
                          expected={"status_code": 200}, metadata={"generated_by": provider,
                          "generation_prompt_hash": "prompt", "tokens_used": None, "request_hash": "request",
                          "generation": {"actual_provider": provider, "actual_model": model}})


def test_cache_identity_tracks_context_without_retaining_fixture_values():
    first = key(identity_context={"primary": True}, fixture_context={"opaque": "private-value"},
                generation_settings={"max_output_tokens": 100}, validation_context={"intensity": "safe"})
    assert "private-value" not in json.dumps(first)
    assert first != key(identity_context={"primary": False}, fixture_context={"opaque": "private-value"},
                        generation_settings={"max_output_tokens": 100}, validation_context={"intensity": "safe"})
    assert first != key(identity_context={"primary": True}, fixture_context={"other": "private-value"},
                        generation_settings={"max_output_tokens": 100}, validation_context={"intensity": "safe"})
    assert first != key(identity_context={"primary": True}, fixture_context={"opaque": "private-value"},
                        generation_settings={"max_output_tokens": 200}, validation_context={"intensity": "safe"})
    assert first != key(identity_context={"primary": True}, fixture_context={"opaque": "private-value"},
                        generation_settings={"max_output_tokens": 100}, validation_context={"intensity": "standard"})


@pytest.mark.parametrize("field", ["title", "description", "assertion", "reference"])
def test_complete_cached_artifact_is_checked_for_unconventional_fixture_values(field):
    value = "private-fixture-abc"
    item = case()
    if field in {"title", "description"}:
        setattr(item, field, f"contains {value}")
    elif field == "assertion":
        item.expected.response_schema = {"examples": [value]}
    else:
        item.metadata.rag_sources = [{"excerpt": value}]
    assert not cacheable(item, fixture_values=[value])


@pytest.mark.parametrize("encoded,fixture", [
    ("opaque=private%20value", "private value"),
    (r"opaque=\u0037\u0036\u0035\u0034\u0033\u0032\u0031", "7654321"),
    ("opaque=1", "1"),
    ("opaque=private%2520value", "private value"),
    ("opaque=private%2525252520value", "private value"),
])
def test_encoded_or_embedded_fixture_values_cannot_be_cached(encoded, fixture):
    item = case()
    item.metadata.generation["unconventional"] = encoded
    assert not cacheable(item, fixture_values=[fixture])


def test_fixture_embedded_in_dictionary_key_cannot_be_cached():
    item = case()
    item.metadata.generation["private%20value"] = "data"
    assert not cacheable(item, fixture_values=["private value"])


@pytest.mark.asyncio
async def test_fallback_and_mixed_provider_results_are_not_reused_as_primary():
    mongomock = pytest.importorskip("mongomock_motor")
    collection = mongomock.AsyncMongoMockClient()["unit"]["cache"]
    cache = GenerationCache(collection)
    fields = key()
    primary, fallback = case(), case("fallback", "fallback-model")
    assert not await cache.store(fields, owner="owner", cases=[fallback], provider="fallback", model="fallback-model")
    assert await cache.store(fields, owner="owner", cases=[primary, fallback], provider="primary", model="model")
    entry = await cache.lookup(fields, owner="owner")
    assert len(entry["templates"]) == 1
    assert entry["provenance"] == {"requested_provider": "primary", "requested_model": "model",
                                    "actual_provider": "primary", "actual_model": "model", "fallback": False}
    assert entry["templates"][0]["metadata"]["generation"]["actual_provider"] == "primary"
    await collection.update_one({"_id": entry["_id"]}, {"$set": {"provenance.fallback": True}})
    assert await cache.lookup(fields, owner="owner") is None


@pytest.mark.asyncio
async def test_sensitive_fixture_never_reaches_saved_cache_artifact():
    mongomock = pytest.importorskip("mongomock_motor")
    collection = mongomock.AsyncMongoMockClient()["unit"]["cache"]
    cache = GenerationCache(collection)
    item = case()
    item.metadata.generation["arbitrary"] = "private-fixture-abc"
    assert not await cache.store(key(), owner="owner", cases=[item], provider="primary", model="model",
                                 fixture_values=["private-fixture-abc"])
    assert await collection.count_documents({}) == 0
