"""Knowledge-base routes backed by the shared RAG service."""

from __future__ import annotations

import structlog
from fastapi import APIRouter, BackgroundTasks, HTTPException, Query

from app.api.deps import CurrentUserId
from app.api.ids import parse_object_id

logger = structlog.get_logger()
router = APIRouter()


def _service():
    from app.rag.service import get_rag_service
    return get_rag_service()


@router.get("/status")
async def kb_status(_user_id: CurrentUserId):
    """Index, manifest, cache and collection diagnostics (failures are reported, not zeroed)."""
    status = await _service().status()
    counts = status["collections"]
    # Compatibility fields for older clients; ``None`` means the count is unknown.
    status.update(owasp_count=counts.get("owasp_kb"), http_kb_count=counts.get("http_kb"),
                  spec_chunks_count=counts.get("spec_chunks"),
                  total=(sum(v for v in counts.values() if isinstance(v, int)) if counts and
                         all(isinstance(v, int) for v in counts.values()) else None))
    return status


@router.post("/reindex")
async def reindex_kb(background_tasks: BackgroundTasks, _user_id: CurrentUserId, rebuild: bool = False):
    """Incrementally index the knowledge base in the background (single in-flight run)."""
    from app.rag.ingest_kb import reindex_lock

    if reindex_lock().locked():
        return {"status": "already_running"}

    async def _run():
        report = await _service().reindex(rebuild=rebuild)
        logger.info("KB re-index finished", **{k: v for k, v in report.as_dict().items() if k != "errors"})

    background_tasks.add_task(_run)
    return {"status": "reindex_started", "rebuild": rebuild}


@router.get("/search")
async def search_kb(
    user_id: CurrentUserId,
    q: str = Query(..., min_length=1, max_length=500),
    spec_id: str | None = Query(None),
    limit: int = Query(5, ge=1, le=10),
):
    """Search public knowledge, and optionally the caller's own indexed specification."""
    scope = {}
    if spec_id:
        from app.db.repositories import spec_repository

        spec = await spec_repository.get_by_id(parse_object_id(spec_id, "spec"), user_id)
        if not spec:
            # Identical response for absent and foreign specifications.
            raise HTTPException(status_code=404, detail="Spec not found")
        from app.assessment.context import specification_hash

        # The same version hash the session pipeline uses, so both see one private index.
        scope = {"user_id": str(user_id), "spec_id": str(spec.id),
                 "spec_hash": specification_hash(spec.parsed_spec) if spec.parsed_spec else "unparsed"}
        if spec.parsed_spec:
            await _service().ensure_specification_indexed(parsed_spec=spec.parsed_spec, **scope)
    outcome = await _service().retrieve(q, purpose="search", top_k=limit, **scope)
    return {
        "query": q, "status": outcome.status, "method": outcome.method, "knowledge_version": outcome.knowledge_version,
        "cache_hit": outcome.cache_hit, "duration_ms": round(outcome.duration_ms, 3), "warnings": outcome.warnings,
        "results": [{"id": c.id, "collection": c.collection, "text": c.text, "score": round(c.score, 4),
                     "vector_similarity": c.vector_similarity, "lexical_score": c.lexical_score,
                     "metadata": c.metadata} for c in outcome.chunks],
    }
