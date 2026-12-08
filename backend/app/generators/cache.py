"""MongoDB-backed cache of *validated*, reusable AI test templates.

The key covers everything that could change the generated scenarios: the
specification and endpoint contract, applicable checks and open gaps, strategy,
provider and resolved model, prompt version, knowledge version, the exact
retrieved context and the validation policy. Entries are owner-scoped.

Never cached: credentials, raw sensitive input, runtime resource identifiers
(workflow variables, confirmed or declared fixture values), execution evidence,
unreviewed or invalid output. Cached templates are re-validated against the
current fixtures, identities, scope and policy before reuse, and are labelled
as cache hits with their original provider/model provenance.
"""
from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta

import structlog

from app.safety.redaction import redact

logger = structlog.get_logger()

VALIDATION_POLICY_VERSION = "validation-v2.3-cache-scope-1"
COLLECTION = "generation_cache_v2"


def stable_hash(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str, separators=(",", ":")).encode()).hexdigest()


def cache_key_fields(*, specification_hash: str, endpoint: dict, applicable_check_ids: list[str], gap_ids: list[str],
                     strategy: str, provider: str | None, model: str | None, prompt_version: str,
                     knowledge_version: str | None, retrieved_chunk_ids: list[str],
                     identity_context: dict | None = None, fixture_context: dict | None = None,
                     generation_settings: dict | None = None, validation_context: dict | None = None,
                     baseline_summary: list | None = None, provider_endpoint: str | None = None) -> dict:
    return {
        "specification_hash": specification_hash,
        "normalized_endpoint_hash": stable_hash({k: endpoint.get(k) for k in (
            "endpoint_id", "method", "path", "parameters", "request_body", "responses", "security_requirements")}),
        "applicable_check_ids": sorted(applicable_check_ids), "coverage_gap_hash": stable_hash(sorted(gap_ids)),
        "generation_strategy": strategy, "requested_provider": provider, "requested_model": model,
        # Only a digest is retained, including when a compatible service uses a private URL.
        "provider_endpoint_hash": stable_hash(provider_endpoint),
        "prompt_version": prompt_version, "knowledge_version": knowledge_version,
        "retrieved_context_hash": stable_hash(sorted(retrieved_chunk_ids)),
        "identity_context_hash": stable_hash(identity_context or {}),
        # Fixture values do not affect prompts: names and availability do. Never
        # include raw values or their reversible low-entropy hashes in the key.
        "fixture_context_hash": stable_hash({str(k): v is not None for k, v in (fixture_context or {}).items()}),
        "generation_settings_hash": stable_hash(generation_settings or {}),
        "validation_context_hash": stable_hash(validation_context or {}),
        "baseline_summary_hash": stable_hash(baseline_summary or []),
        "validation_policy_version": VALIDATION_POLICY_VERSION,
    }


def cacheable(case, *, fixture_values=()) -> bool:
    """Only reusable templates: no workflow variables, fixtures or credential-bearing values."""
    fixture_values = tuple(fixture_values)
    metadata = case.metadata
    if (metadata.depends_on or metadata.run_after or metadata.extract or metadata.workflow_id
            or metadata.fixture_confirmed or metadata.required_fixtures):
        return False
    # Inspect the entire reusable artifact, including title, expected assertions,
    # descriptions, RAG references and provenance, not just the request.
    artifact = case.model_dump(mode="json", exclude={"session_id", "unit_id", "spec_id"})
    serialized = json.dumps(artifact, ensure_ascii=False, default=str)
    if "{{" in serialized:
        return False
    if redact(artifact) != artifact:
        return False
    # Runtime fixture values can be sensitive even in unconventional fields.
    # Short values are checked as complete scalar values to avoid matching every
    # incidental digit in hashes, timestamps and normal text.
    def contains_fixture(value):
        if isinstance(value, dict):
            return any(contains_fixture(k) or contains_fixture(v) for k, v in value.items())
        if isinstance(value, list):
            return any(contains_fixture(item) for item in value)
        if not isinstance(value, str):
            return False
        return any((str(secret) in value if len(str(secret)) >= 4 else str(secret) == value)
                   for secret in fixture_values if secret is not None and str(secret))

    return not contains_fixture(artifact)


class GenerationCache:
    def __init__(self, collection=None, *, ttl_seconds: int = 604800, enabled: bool = True) -> None:
        self._collection = collection
        self.ttl_seconds = ttl_seconds
        self.enabled = enabled
        self.hits = 0
        self.misses = 0
        self.writes = 0

    @property
    def collection(self):
        if self._collection is None:
            from app.db.mongo import get_collection
            self._collection = get_collection(COLLECTION)
        return self._collection

    async def lookup(self, key_fields: dict, *, owner: str) -> dict | None:
        if not self.enabled:
            return None
        key = stable_hash(key_fields)
        try:
            entry = await self.collection.find_one({"key": key, "owner": owner,
                                                    "expires_at": {"$gt": datetime.now(UTC)}})
        except Exception as exc:
            logger.warning("Generation cache unavailable", error_type=type(exc).__name__)
            entry = None
        provenance = (entry or {}).get("provenance") or {}
        if (entry and entry.get("key_fields") == key_fields
                and provenance.get("fallback") is False
                and provenance.get("requested_provider") == key_fields.get("requested_provider")
                and provenance.get("requested_model") == key_fields.get("requested_model")
                and provenance.get("actual_provider") == key_fields.get("requested_provider")
                and provenance.get("actual_model") == key_fields.get("requested_model")
                and provenance.get("actual_provider") and provenance.get("actual_model")):
            self.hits += 1
            await self._touch(entry["_id"])
            return entry
        self.misses += 1
        return None

    async def _touch(self, entry_id) -> None:
        try:
            await self.collection.update_one({"_id": entry_id}, {"$inc": {"hit_count": 1},
                                                                 "$set": {"last_hit_at": datetime.now(UTC)}})
        except Exception:
            pass

    async def store(self, key_fields: dict, *, owner: str, cases: list, provider: str | None, model: str | None,
                    fixture_values=()) -> bool:
        if not self.enabled:
            return False
        requested_provider, requested_model = key_fields.get("requested_provider"), key_fields.get("requested_model")
        # Fallback or model-routed results are useful for the current suite, but
        # cannot masquerade as reusable output from the configured primary.
        if not requested_provider or not requested_model or provider != requested_provider or model != requested_model:
            return False
        templates = [case.model_dump(mode="json", exclude={"session_id", "unit_id", "spec_id", "validation_status", "validation_errors"})
                     for case in cases if cacheable(case, fixture_values=fixture_values)
                     and case.metadata.generation.get("actual_provider") == requested_provider
                     and case.metadata.generation.get("actual_model") == requested_model]
        if not templates:
            return False
        now = datetime.now(UTC)
        try:
            await self.collection.update_one(
                {"key": stable_hash(key_fields), "owner": owner},
                {"$set": {"key_fields": key_fields, "templates": templates, "provider": provider, "model": model,
                          "provenance": {"requested_provider": requested_provider, "requested_model": requested_model,
                                         "actual_provider": provider, "actual_model": model, "fallback": False},
                          "created_at": now, "expires_at": now + timedelta(seconds=self.ttl_seconds)},
                 "$setOnInsert": {"hit_count": 0}},
                upsert=True)
        except Exception as exc:
            logger.warning("Generation cache write failed", error_type=type(exc).__name__)
            return False
        self.writes += 1
        return True

    def stats(self) -> dict:
        lookups = self.hits + self.misses
        return {"hits": self.hits, "misses": self.misses, "writes": self.writes,
                "hit_rate": (self.hits / lookups) if lookups else None}
