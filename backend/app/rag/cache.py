"""Bounded in-process TTL cache for retrieval outcomes (no Redis)."""
from __future__ import annotations

import copy
import hashlib
import json
import re
import time
from collections import OrderedDict
from threading import Lock


def normalize_query(query: str) -> str:
    return re.sub(r"\s+", " ", query.strip().casefold())


def retrieval_cache_key(*, query: str, purpose: str, filters: dict | None, knowledge_version: str | None,
                        embedding_model: str | None, top_k: int, user_scope: str | None,
                        specification_scope: str | None,
                        chunking_configuration_version: str | None = None,
                        embedding_configuration_version: str | None = None,
                        vector_index_version: str | None = None,
                        active_revision: int | str | None = None) -> str:
    payload = {"query": normalize_query(query), "purpose": purpose, "filters": filters or {},
               "knowledge_version": knowledge_version, "embedding_model": embedding_model, "top_k": top_k,
               "chunking_configuration_version": chunking_configuration_version,
               "embedding_configuration_version": embedding_configuration_version,
               "vector_index_version": vector_index_version,
               "active_revision": active_revision,
               # Private scopes are part of the key so one user's context is never served to another.
               "user_scope": user_scope, "specification_scope": specification_scope}
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()


class TTLCache:
    def __init__(self, max_entries: int = 256, ttl_seconds: float = 1800.0, clock=time.monotonic) -> None:
        self.max_entries = max(1, int(max_entries))
        self.ttl_seconds = float(ttl_seconds)
        self._clock = clock
        self._data: OrderedDict[str, tuple[float, object, str | None]] = OrderedDict()
        self._lock = Lock()
        self.hits = 0
        self.misses = 0
        self.evictions = 0
        self.invalidations = 0

    def get(self, key: str):
        with self._lock:
            item = self._data.get(key)
            if item is None:
                self.misses += 1
                return None
            stored_at, value, _version = item
            if self._clock() - stored_at > self.ttl_seconds:
                del self._data[key]
                self.misses += 1
                return None
            self._data.move_to_end(key)
            self.hits += 1
            return copy.deepcopy(value)

    def put(self, key: str, value, *, version: str | None = None) -> None:
        with self._lock:
            self._data[key] = (self._clock(), copy.deepcopy(value), version)
            self._data.move_to_end(key)
            while len(self._data) > self.max_entries:
                self._data.popitem(last=False)
                self.evictions += 1

    def invalidate(self, *, keep_version: str | None = None) -> int:
        """Drop every entry, or every entry not produced under ``keep_version``."""
        with self._lock:
            stale = [key for key, (_, _, version) in self._data.items()
                     if keep_version is None or version != keep_version]
            for key in stale:
                del self._data[key]
            self.invalidations += len(stale)
            return len(stale)

    def stats(self) -> dict:
        with self._lock:
            lookups = self.hits + self.misses
            return {"entries": len(self._data), "max_entries": self.max_entries, "ttl_seconds": self.ttl_seconds,
                    "hits": self.hits, "misses": self.misses, "evictions": self.evictions,
                    "invalidations": self.invalidations, "hit_rate": (self.hits / lookups) if lookups else None}
