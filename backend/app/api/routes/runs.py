from typing import Literal

import structlog
from bson import ObjectId
from pydantic import BaseModel, Field
from fastapi import APIRouter, BackgroundTasks, HTTPException, Query, status

from app.api.deps import CurrentUserId
from app.api.ids import parse_object_id
from app.api.schemas.runs import (
    ResultListResponse,
    ResultResponse,
    RunConfigSchema,
    RunCreateRequest,
    RunListResponse,
    RunResponse,
    RunSummarySchema,
    ResultStorageIntegritySchema,
    OwaspCoverageAssessmentSchema,
)
from app.db.repositories import result_repository, run_repository, spec_repository
from app.executor.runner import RunOrchestrator
from app.safety.redaction import redact, redact_url

logger = structlog.get_logger()

router = APIRouter()


def _run_response(run) -> RunResponse:
    config = redact(run.config.model_dump())
    for field in ("auth_override", "auth_secondary", "spec_auth_config"):
        auth = config.get(field)
        if auth is not None:
            config[field] = {key: auth[key] for key in ("type", "token_env_var") if key in auth}
    for field in ("base_url_override", "spec_base_url"):
        if config.get(field):
            config[field] = redact_url(config[field])
    return RunResponse(
        id=str(run.id), spec_id=str(run.spec_id), user_id=str(run.user_id), name=run.name,
        trigger=run.trigger, status=run.status, config=RunConfigSchema(**config),
        summary=RunSummarySchema(**run.summary.model_dump()),
        result_integrity=ResultStorageIntegritySchema(**run.result_integrity.model_dump()),
        owasp_coverage=[OwaspCoverageAssessmentSchema(**item.model_dump()) for item in run.owasp_coverage],
        started_at=run.started_at, completed_at=run.completed_at, created_at=run.created_at,
        analysis_status=run.analysis_status,
        evidence_review_status=getattr(run, "evidence_review_status", None),
        ai_analysis_status=getattr(run, "ai_analysis_status", None),
        analysis_total=run.analysis_total,
        analysis_completed=run.analysis_completed, analysis_error_count=run.analysis_error_count,
        analysis_error=run.analysis_error, analysis_revision=getattr(run, "analysis_revision", None),
        analysis_started_at=run.analysis_started_at,
        analysis_completed_at=run.analysis_completed_at,
    )


def _result_response(result, fixtures=()) -> ResultResponse:
    from app.reports.data import _sanitize_result
    data = _sanitize_result(result, fixtures)
    data["id"] = str(result.id)
    data["run_id"] = str(result.run_id)
    data["test_case_id"] = str(result.test_case_id)
    return ResultResponse(**data)


async def _result_fixture_context(run, user_id) -> tuple[str, ...]:
    """Resolve fixture redaction context only inside the owner/spec scope."""
    session_id = run.config.session_id
    if not session_id:
        # Sessionless legacy runs are readable, but have no fixture values to recover.
        return ()
    if not ObjectId.is_valid(str(session_id)):
        raise HTTPException(status_code=409, detail="The associated session is unavailable; restore it to view protected evidence")
    from app.db.mongo import get_collection
    try:
        session = await get_collection("sessions").find_one({
            "_id": {"$in": [ObjectId(str(session_id)), str(session_id)]},
            "user_id": {"$in": [user_id, str(user_id)]},
            "spec_id": {"$in": [run.spec_id, str(run.spec_id)]},
        }, {"path_fixtures": 1})
    except Exception:
        raise HTTPException(status_code=503, detail="Evidence privacy context is temporarily unavailable; try again") from None
    if session is None:
        raise HTTPException(status_code=409, detail="The associated session is unavailable; restore it to view protected evidence")
    values = session.get("path_fixtures", {})
    if not isinstance(values, dict) or any(not isinstance(value, (str, int, float)) or isinstance(value, bool)
                                           for value in values.values()):
        raise HTTPException(status_code=409, detail="Session fixture context cannot be verified")
    return tuple(str(value) for value in values.values() if str(value))


@router.post("", response_model=RunResponse, status_code=status.HTTP_201_CREATED)
async def create_run(
    user_id: CurrentUserId,
    request: RunCreateRequest,
    background_tasks: BackgroundTasks,
):
    try:
        spec_obj_id = ObjectId(request.spec_id)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid spec ID")

    spec = await spec_repository.get_by_id(spec_obj_id, user_id)
    if not spec:
        raise HTTPException(status_code=404, detail="Spec not found")

    if spec.status != "ready":
        raise HTTPException(status_code=400, detail="Spec not ready for execution")

    # Validate base_url: if spec has unresolved {{baseUrl}}, require override
    if spec.base_url and "{{baseUrl}}" in spec.base_url and not (request.config and request.config.base_url_override):
        raise HTTPException(
            status_code=400,
            detail="Spec base URL contains unresolved {{baseUrl}} variable. Provide base_url_override in run config or resolve it in the Postman collection variables.",
        )

    config = request.config or RunConfigSchema()
    if config.session_id:
        raise HTTPException(status_code=422, detail="Session runs must be started through suite approval")
    raise HTTPException(status_code=409, detail="Manual run creation is unavailable until suite approval is supported; use an assessment session")


@router.get("", response_model=RunListResponse)
async def list_runs(
    user_id: CurrentUserId,
    spec_id: str | None = Query(None),
    status_filter: str | None = Query(None, alias="status"),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
):
    spec_obj_id = ObjectId(spec_id) if spec_id else None
    skip = (page - 1) * page_size
    runs = await run_repository.list_by_user(user_id, skip, page_size, spec_obj_id, status_filter)
    total = await run_repository.count_by_user(user_id, spec_obj_id, status_filter)

    return RunListResponse(
        runs=[_run_response(run) for run in runs],
        total=total,
        page=page,
        page_size=page_size,
    )


@router.get("/{run_id}", response_model=RunResponse)
async def get_run(run_id: str, user_id: CurrentUserId):
    try:
        obj_id = ObjectId(run_id)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid run ID")

    run = await run_repository.get_by_id(obj_id, user_id)
    if not run:
        raise HTTPException(status_code=404, detail="Run not found")

    return _run_response(run)


@router.get("/{run_id}/results", response_model=ResultListResponse)
async def list_results(
    run_id: str,
    user_id: CurrentUserId,
    status_filter: str | None = Query(None, alias="status"),
    category: str | None = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
):
    try:
        run_obj_id = ObjectId(run_id)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid run ID")

    run = await run_repository.get_by_id(run_obj_id, user_id)
    if not run:
        raise HTTPException(status_code=404, detail="Run not found")

    fixtures = await _result_fixture_context(run, user_id)
    skip = (page - 1) * page_size
    results = await result_repository.list_by_run(run_obj_id, status_filter, category, skip, page_size)
    total = await result_repository.count_by_run(run_obj_id, status_filter, category)

    return ResultListResponse(
        results=[_result_response(r, fixtures) for r in results],
        total=total,
        page=page,
        page_size=page_size,
    )


@router.get("/{run_id}/results/{result_id}", response_model=ResultResponse)
async def get_result(run_id: str, result_id: str, user_id: CurrentUserId):
    try:
        run_obj_id = ObjectId(run_id)
        result_obj_id = ObjectId(result_id)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid ID")

    run = await run_repository.get_by_id(run_obj_id, user_id)
    if not run:
        raise HTTPException(status_code=404, detail="Run not found")

    result = await result_repository.get_by_id(result_obj_id)
    if not result or result.run_id != run_obj_id:
        raise HTTPException(status_code=404, detail="Result not found")

    fixtures = await _result_fixture_context(run, user_id)
    detail = _result_response(result, fixtures)
    from app.safety.redaction import redact_fixtures
    history = await result_repository.attempt_history(run_obj_id, result.test_case_id)
    detail.attempt_history = [{**entry, **{field: redact_fixtures(entry[field], fixtures)
                               for field in ("status", "dispatch_state") if field in entry}} for entry in history]
    from app.analyzer.result_analysis import build_result_analysis
    from app.db.mongo import get_collection

    # The run is owner-checked above; scope the secondary query as well. Legacy
    # databases may contain either BSON or string versions of these IDs.
    findings = await get_collection("assessment_findings").find({
        "run_id": {"$in": [str(run_obj_id), run_obj_id]},
        "user_id": {"$in": [str(user_id), user_id]},
        "evidence_result_ids": {"$in": [str(result_obj_id), result_obj_id]},
    }).to_list(length=1000)
    from app.reports.data import deduplicate_findings
    safe_findings = [item for finding in findings for item in deduplicate_findings([finding], fixtures)]
    safe_result = result.model_copy(update={"error": redact_fixtures(result.error, fixtures)})
    safe_run = run.model_copy(update={"analysis_error": redact_fixtures(run.analysis_error, fixtures)})
    detail.analysis = build_result_analysis(safe_result, safe_run, safe_findings)
    return detail


@router.post("/{run_id}/cancel", response_model=RunResponse)
async def cancel_run(run_id: str, user_id: CurrentUserId):
    try:
        obj_id = ObjectId(run_id)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid run ID")

    run = await run_repository.get_by_id(obj_id, user_id)
    if not run:
        raise HTTPException(status_code=404, detail="Run not found")
    if run.status not in ("pending", "running"):
        raise HTTPException(status_code=400, detail=f"Cannot cancel run in status: {run.status}")

    orchestrator = RunOrchestrator()
    await orchestrator.cancel_run(obj_id)

    run = await run_repository.get_by_id(obj_id, user_id)
    return _run_response(run)


@router.post("/{run_id}/retry-failed", response_model=RunResponse)
async def retry_failed(
    run_id: str,
    user_id: CurrentUserId,
    background_tasks: BackgroundTasks,
):
    raise HTTPException(status_code=409, detail="Retry is unavailable until attempts and request budgets are persisted safely; start a new reviewed assessment")


@router.post("/{run_id}/analyze", status_code=status.HTTP_202_ACCEPTED)
async def analyze_run(run_id: str, user_id: CurrentUserId, background_tasks: BackgroundTasks):
    try:
        obj_id = ObjectId(run_id)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid run ID")

    run = await run_repository.get_by_id(obj_id, user_id)
    if not run:
        raise HTTPException(status_code=404, detail="Run not found")

    if run.status not in {"completed", "completed_with_errors"}:
        raise HTTPException(status_code=400, detail="Run must be completed to analyze")
    if run.analysis_status in {"pending", "running"}:
        return {
            "message": f"Analysis is already {run.analysis_status}",
            "run_id": run_id,
            "status": run.analysis_status,
            "analysis_revision": getattr(run, "analysis_revision", None) or getattr(run, "analysis_job_id", None),
        }

    from datetime import UTC, datetime
    from uuid import uuid4
    from app.analyzer.review import manual_review
    from app.db.mongo import get_collection

    analysis_revision = str(uuid4())
    now = datetime.now(UTC)
    claimed = await get_collection("test_runs").update_one(
        {"_id": obj_id, "user_id": user_id, "analysis_status": {"$nin": ["pending", "running"]}},
        {"$set": {"analysis_status": "pending", "evidence_review_status": "pending", "ai_analysis_status": "pending",
                  "analysis_revision": analysis_revision,
                  "analysis_completed": 0, "analysis_error_count": 0,
                  "analysis_error": None, "analysis_started_at": now, "analysis_completed_at": None,
                  "analysis_job_id": analysis_revision, "analysis_heartbeat": now}},
    )
    if claimed.modified_count:
        background_tasks.add_task(manual_review, obj_id, user_id, analysis_revision)
        return {"message": "Analysis queued", "run_id": run_id, "status": "pending",
                "analysis_revision": analysis_revision}
    latest = await run_repository.get_by_id(obj_id, user_id)
    return {
        "message": f"Analysis is already {(latest.analysis_status if latest else 'running')}",
        "run_id": run_id,
        "status": latest.analysis_status if latest else "running",
        "analysis_revision": getattr(latest, "analysis_revision", None) if latest else None,
    }


@router.get("/{run_id}/analysis")
async def get_run_analysis(run_id: str, user_id: CurrentUserId, revision: str | None = Query(None)):
    """Return owner-scoped persisted run-level analysis (with deterministic summary & AI status)."""
    from app.analyzer.run_analysis import build_deterministic_run_summary, deterministic_fallback_analysis
    from app.db.mongo import get_collection
    from app.db.repositories import test_case_repository
    from app.reports.data import deduplicate_findings

    obj_id = parse_object_id(run_id, "run")
    run = await run_repository.get_by_id(obj_id, user_id)
    if not run:
        raise HTTPException(status_code=404, detail="Run not found")

    query: dict = {"run_id": str(obj_id), "user_id": str(user_id)}
    if revision:
        query["analysis_revision"] = revision
    doc = await get_collection("run_analyses").find_one(query, {"_id": 0}, sort=[("generated_at", -1)])

    if doc is not None:
        if doc.get("generated_at") and hasattr(doc["generated_at"], "isoformat"):
            doc["generated_at"] = doc["generated_at"].isoformat()
        doc["run_status"] = run.status
        doc["run_analysis_status"] = run.analysis_status
        doc["evidence_review_status"] = getattr(run, "evidence_review_status", doc.get("evidence_review_status"))
        doc["ai_analysis_status"] = getattr(run, "ai_analysis_status", doc.get("analysis_status"))
        return doc

    # No run_analyses document persisted yet — synthesize safe deterministic view
    results = await result_repository.all_by_run(run.id)
    test_cases = await test_case_repository.list_by_session(str(run.config.session_id), limit=10000) if run.config.session_id else []
    if not test_cases:
        test_cases = await test_case_repository.list_by_spec(run.spec_id, category=None, limit=10000)
    raw_findings = await get_collection("assessment_findings").find(
        {"run_id": {"$in": [str(run.id), run.id]}, "user_id": {"$in": [str(user_id), ObjectId(user_id)]}},
        {"_id": 0},
    ).to_list(length=5000)
    fixtures = await _result_fixture_context(run, user_id)
    findings = deduplicate_findings(raw_findings, fixtures)
    summary = build_deterministic_run_summary(run, results, test_cases, findings, None)
    status_label = getattr(run, "ai_analysis_status", None) or run.analysis_status or "not_started"
    fallback = deterministic_fallback_analysis(summary, findings, reason=f"Analysis state: {status_label}")
    return {
        "run_id": str(run.id),
        "user_id": str(user_id),
        "session_id": str(run.config.session_id) if run.config.session_id else None,
        "analysis_revision": getattr(run, "analysis_revision", None),
        "evidence_snapshot_hash": summary["evidence_snapshot_hash"],
        "deterministic_summary": summary,
        "structured_ai_analysis": fallback.model_dump(mode="json"),
        "provider": None,
        "model": None,
        "analysis_status": status_label,
        "evidence_review_status": getattr(run, "evidence_review_status", "completed" if findings else "pending"),
        "ai_analysis_status": status_label,
        "analysis_source": "deterministic_fallback",
        "evidence_references": fallback.supporting_evidence_references,
        "knowledge_references": [],
        "token_usage": None,
        "generated_at": None,
        "error_code": run.analysis_error,
        "limitations": summary["limitations"],
        "run_status": run.status,
        "run_analysis_status": run.analysis_status,
    }


@router.get("/{run_id}/findings")
async def list_run_findings(run_id: str, user_id: CurrentUserId):
    """Return owner-scoped deduplicated findings and observations for a run."""
    from app.db.mongo import get_collection
    from app.reports.data import deduplicate_findings

    obj_id = parse_object_id(run_id, "run")
    run = await run_repository.get_by_id(obj_id, user_id)
    if not run:
        raise HTTPException(status_code=404, detail="Run not found")
    fixtures = await _result_fixture_context(run, user_id)
    raw_findings = await get_collection("assessment_findings").find(
        {"run_id": {"$in": [str(obj_id), obj_id]}, "user_id": {"$in": [str(user_id), ObjectId(user_id)]}},
        {"_id": 0},
    ).to_list(length=5000)
    findings = deduplicate_findings(raw_findings, fixtures)
    return {
        "run_id": str(obj_id),
        "total": len(findings),
        "findings": findings,
        "evidence_review_status": getattr(run, "evidence_review_status", None),
        "ai_analysis_status": getattr(run, "ai_analysis_status", None),
        "analysis_status": run.analysis_status,
    }


@router.post("/{run_id}/analysis/retry", status_code=status.HTTP_202_ACCEPTED)
async def retry_run_analysis(run_id: str, user_id: CurrentUserId, background_tasks: BackgroundTasks):
    """Idempotently retry run-level AI analysis and missing explanations while preserving reviews/evidence."""
    from datetime import UTC, datetime
    from uuid import uuid4
    from app.analyzer.review import manual_review
    from app.db.mongo import get_collection

    obj_id = parse_object_id(run_id, "run")
    run = await run_repository.get_by_id(obj_id, user_id)
    if not run:
        raise HTTPException(status_code=404, detail="Run not found")
    if run.status not in {"completed", "completed_with_errors"}:
        raise HTTPException(status_code=400, detail="Run must be completed before retrying analysis")
    if run.analysis_status in {"pending", "running"}:
        return {
            "message": f"Analysis is already {run.analysis_status}",
            "run_id": run_id,
            "status": run.analysis_status,
            "analysis_revision": getattr(run, "analysis_revision", None),
        }

    new_rev = str(uuid4())
    now = datetime.now(UTC)
    claimed = await get_collection("test_runs").update_one(
        {"_id": obj_id, "user_id": user_id, "analysis_status": {"$nin": ["pending", "running"]}},
        {"$set": {
            "analysis_status": "pending",
            "ai_analysis_status": "pending",
            "analysis_revision": new_rev,
            "analysis_error": None,
            "analysis_started_at": now,
            "analysis_completed_at": None,
            "analysis_job_id": new_rev,
            "analysis_heartbeat": now,
        }},
    )
    if claimed.modified_count:
        background_tasks.add_task(manual_review, obj_id, user_id, new_rev)
        return {"message": "Analysis retry queued", "run_id": run_id, "status": "pending", "analysis_revision": new_rev}
    latest = await run_repository.get_by_id(obj_id, user_id)
    return {
        "message": f"Analysis is already {(latest.analysis_status if latest else 'running')}",
        "run_id": run_id,
        "status": latest.analysis_status if latest else "running",
        "analysis_revision": getattr(latest, "analysis_revision", None) if latest else None,
    }


class FindingReview(BaseModel):
    decision: Literal["confirmed", "dismissed", "reopened"]
    note: str | None = Field(default=None, max_length=2000)


@router.post("/{run_id}/findings/{finding_id}/review")
async def review_finding(run_id: str, finding_id: str, body: FindingReview, user_id: CurrentUserId):
    """Record an explicit human review decision; automated re-analysis never overwrites it."""
    from datetime import UTC, datetime
    from app.db.mongo import get_collection

    obj_id = parse_object_id(run_id, "run")
    run = await run_repository.get_by_id(obj_id, user_id)
    if not run:
        raise HTTPException(status_code=404, detail="Run not found")
    fixtures = await _result_fixture_context(run, user_id)
    from app.reports.data import deduplicate_findings
    from app.safety.redaction import redact_fixtures
    reopened = body.decision == "reopened"
    fields = {"review_state": "unreviewed" if reopened else "reviewed", "reviewer_note": redact_fixtures(body.note, fixtures),
              "reviewed_at": datetime.now(UTC)}
    if not reopened:
        fields.update(confirmation_status=body.decision, status=body.decision)
    updated = await get_collection("assessment_findings").find_one_and_update(
        {"run_id": str(obj_id), "user_id": str(user_id), "finding_id": finding_id}, {"$set": fields},
        projection={"_id": 0}, return_document=True)
    if not updated:
        raise HTTPException(status_code=404, detail="Finding not found")
    return deduplicate_findings([updated], fixtures)[0]
