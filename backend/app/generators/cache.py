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

VALIDATION_POLICY_VERSION = "validation-v2.2"
COLLECTION = "generation_cache_v2"


def stable_hash(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str, separators=(",", ":")).encode()).hexdigest()


def cache_key_fields(*, specification_hash: str, endpoint: dict, applicable_check_ids: list[str], gap_ids: list[str],
                     strategy: str, provider: str | None, model: str | None, prompt_version: str,
                     knowledge_version: str | None, retrieved_chunk_ids: list[str]) -> dict:
    return {
        "specification_hash": specification_hash,
        "normalized_endpoint_hash": stable_hash({k: endpoint.get(k) for k in (
            "endpoint_id", "method", "path", "parameters", "request_body", "responses", "security_requirements")}),
        "applicable_check_ids": sorted(applicable_check_ids), "coverage_gap_hash": stable_hash(sorted(gap_ids)),
        "generation_strategy": strategy, "provider": provider, "resolved_model": model,
        "prompt_version": prompt_version, "knowledge_version": knowledge_version,
        "retrieved_context_hash": stable_hash(sorted(retrieved_chunk_ids)),
        "validation_policy_version": VALIDATION_POLICY_VERSION,
    }


def cacheable(case) -> bool:
    """Only reusable templates: no workflow variables, fixtures or credential-bearing values."""
    metadata = case.metadata
    if metadata.depends_on or metadata.extract or metadata.fixture_confirmed or metadata.required_fixtures:
        return False
    if "{{" in json.dumps(case.request.model_dump(), default=str):
        return False
    return redact(case.request.model_dump()) == case.request.model_dump()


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
        if entry and entry.get("key_fields") == key_fields:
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

    async def store(self, key_fields: dict, *, owner: str, cases: list, provider: str | None, model: str | None) -> bool:
        if not self.enabled:
            return False
        templates = [case.model_dump(mode="json", exclude={"session_id", "unit_id", "spec_id"})
                     for case in cases if cacheable(case)]
        if not templates:
            return False
        now = datetime.now(UTC)
        try:
            await self.collection.update_one(
                {"key": stable_hash(key_fields), "owner": owner},
                {"$set": {"key_fields": key_fields, "templates": templates, "provider": provider, "model": model,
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
