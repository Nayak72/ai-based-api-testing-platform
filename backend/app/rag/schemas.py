"""Typed retrieval records shared by planning, generation, triage and the KB API."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Literal

RetrievalStatus = Literal["disabled", "unavailable", "failed", "no_relevant_context", "retrieved"]
RetrievalMethod = Literal["vector", "lexical", "hybrid", "section_lookup", "contract_lookup", "reused", "none"]
RetrievalPurpose = Literal["planning", "generation", "evidence_requirements", "contract_interpretation",
                           "remediation", "search"]

RETRIEVAL_PURPOSES = ("planning", "generation", "evidence_requirements", "contract_interpretation",
                      "remediation", "search")


@dataclass
class RetrievedChunk:
    """A passage returned by a store. ``score`` is method-specific, not a probability."""
    id: str
    collection: str
    text: str
    score: float
    metadata: dict
    vector_similarity: float | None = None
    lexical_score: float | None = None

    def reference(self, limit: int = 600) -> dict:
        meta = self.metadata or {}
        return {"id": self.id, "collection": self.collection, "document_id": meta.get("document_id"),
                "title": meta.get("document_title"), "section": meta.get("section_path") or meta.get("section"),
                "document_version": meta.get("document_version"), "content_hash": meta.get("content_hash"),
                "chunking_version": meta.get("chunking_version"),
                "category": meta.get("category"), "source_url": meta.get("source_url") or None,
                "score": round(self.score, 4), "vector_similarity": _round(self.vector_similarity),
                "lexical_score": _round(self.lexical_score), "excerpt": self.text[:limit]}


def _round(value: float | None) -> float | None:
    return None if value is None else round(value, 4)


@dataclass
class RetrievalOutcome:
    status: RetrievalStatus
    method: RetrievalMethod
    purpose: str
    query: str
    knowledge_version: str | None = None
    chunks: list[RetrievedChunk] = field(default_factory=list)
    duration_ms: float = 0.0
    warnings: list[str] = field(default_factory=list)
    cache_hit: bool | None = None
    collections: list[str] = field(default_factory=list)

    @property
    def retrieved_chunk_ids(self) -> list[str]:
        return [chunk.id for chunk in self.chunks]

    def activity(self, *, stage: str, include_passages: bool = True, **extra) -> dict:
        """A persisted, credential-free record of one retrieval operation."""
        record = {
            "stage": stage, "purpose": self.purpose, "method": self.method, "status": self.status,
            "retrieval_method": self.method, "query": self.query[:300], "knowledge_version": self.knowledge_version,
            "retrieved_chunk_ids": self.retrieved_chunk_ids, "retrieval_duration_ms": round(self.duration_ms, 3),
            "duration_ms": round(self.duration_ms, 3), "warnings": list(self.warnings), "cache_hit": self.cache_hit,
            "sources_queried": list(self.collections),
        }
        if include_passages:
            record["passages"] = [chunk.reference(300) for chunk in self.chunks]
        record.update(extra)
        return record

    def as_dict(self) -> dict:
        data = asdict(self)
        data["retrieved_chunk_ids"] = self.retrieved_chunk_ids
        return data


@dataclass
class IngestReport:
    status: Literal["completed", "completed_with_errors", "failed", "already_running", "unavailable", "disabled"]
    indexed: int = 0
    updated: int = 0
    unchanged: int = 0
    deleted: int = 0
    failed: int = 0
    chunks_written: int = 0
    chunks_deleted: int = 0
    rebuilt_collections: list[str] = field(default_factory=list)
    knowledge_version: str | None = None
    corpus_content_version: str | None = None
    chunking_configuration_version: str | None = None
    embedding_configuration_version: str | None = None
    vector_index_version: str | None = None
    active_revision: int | None = None
    chunks_reused: int = 0
    no_op: bool = False
    embedding_model: str | None = None
    duration_ms: float = 0.0
    errors: list[str] = field(default_factory=list)

    @property
    def skipped(self) -> int:
        """Documents whose embeddings were reused because nothing changed."""
        return self.unchanged

    def as_dict(self) -> dict:
        data = asdict(self)
        data["skipped"] = self.skipped
        return data
