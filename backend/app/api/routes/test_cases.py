import asyncio
from uuid import uuid4
from typing import Literal

import structlog
from bson import ObjectId
from fastapi import APIRouter, BackgroundTasks, HTTPException, Query, status
from pydantic import ValidationError

from app.api.deps import CurrentUserId
from app.api.schemas.test_cases import (
    ExpectedResponseSchema,
    RequestTemplateSchema,
    TestCaseGenerateRequest,
    TestCaseListResponse,
    TestCaseMetadataSchema,
    TestCaseResponse,
    TestCaseUpdateRequest,
)
from app.config import get_settings
from app.db.repositories import spec_repository, test_case_repository
from app.db.mongo import get_collection
from app.generators.orchestrator import GenerationOrchestrator
from app.safety.redaction import redact, redact_assertion, redact_fixture_url, redact_fixtures, redact_text, redact_url

logger = structlog.get_logger()

router = APIRouter()


def _display_parts(tc, fixtures=()):
    """Redact legacy secrets on read without changing stored case content."""
    request = redact(tc.request.model_dump())
    request["path"] = redact_fixture_url(redact_url(request.get("path") or ""), fixtures)
    for key in ("headers", "query_params", "body"):
        request[key] = redact_fixtures(request.get(key), fixtures)
    if isinstance(request.get("raw_body"), str):
        request["raw_body"] = redact_fixtures(redact_text(request["raw_body"]), fixtures)
    expected = redact(tc.expected.model_dump())
    for key in ("assertions", "assertion_suggestions"):
        cleaned = []
        for item in expected.get(key, []):
            safe = redact_assertion(item)
            if any(part in str(item.get("path") or "").casefold() for part in
                   ("password", "secret", "token", "api_key", "api-key", "apikey", "authorization", "cookie")):
                safe["value"] = "[REDACTED]"
            safe["value"] = redact_fixtures(safe.get("value"), fixtures)
            cleaned.append(safe)
        expected[key] = cleaned
    if expected.get("response_schema") is not None:
        expected["response_schema"] = redact_fixtures(expected["response_schema"], fixtures)
    metadata = redact(tc.metadata.model_dump())
    for key in ("rag_sources", "generation", "negative_target", "contract_reference"):
        metadata[key] = redact_fixtures(metadata.get(key), fixtures)
    return request, expected, metadata


async def _display_fixture_context(cases, user_id, spec_id):
    """Batch owner/spec scoped session fixtures; missing scopes must fail closed."""
    ids = {str(case.session_id) for case in cases if case.session_id}
    if not ids:
        return {}
    identifiers = list(ids) + [ObjectId(value) for value in ids if ObjectId.is_valid(value)]
    owners = [str(user_id)] + ([ObjectId(str(user_id))] if ObjectId.is_valid(str(user_id)) else [])
    specs = [spec_id, str(spec_id)]
    cursor = get_collection("sessions").find({"_id": {"$in": identifiers}, "user_id": {"$in": owners},
                                               "spec_id": {"$in": specs}}, {"path_fixtures": 1})
    scoped = {}
    async for session in cursor:
        values = session.get("path_fixtures", {})
        if isinstance(values, dict):
            scoped[str(session["_id"])] = tuple(str(value) for value in values.values()
                                                if value is not None and str(value))
    return scoped


@router.post("/{spec_id}/test-cases/generate", status_code=status.HTTP_202_ACCEPTED)
async def generate_test_cases(
    spec_id: str,
    user_id: CurrentUserId,
    request: TestCaseGenerateRequest,
    background_tasks: BackgroundTasks,
):
    try:
        obj_id = ObjectId(spec_id)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid spec ID")

    spec = await spec_repository.get_by_id(obj_id, user_id)
    if not spec:
        raise HTTPException(status_code=404, detail="Spec not found")

    if spec.status != "ready":
        raise HTTPException(status_code=400, detail="Spec not ready for generation")

    categories = request.categories or ["functional", "edge", "malformed", "security"]

    settings = get_settings()
    provider = settings.ai_provider if settings.ai_enabled else None
    model = settings.default_model_for(provider) if provider else None
    snapshot = settings.ai_snapshot()
    job_id = str(uuid4())
    from app.job_recovery import utcnow
    initial_progress = {"total_endpoints": None, "processed_endpoints": 0, "generated_candidates": None,
                        "validated_cases": None, "rejected_cases": None, "persisted_cases": None,
                        "failed_units": 0, "degraded_units": 0, "error_codes": [],
                        "unit_kind": "generation units" if settings.ai_generation_strategy == "legacy_category" else "endpoints",
                        "dry_run": request.dry_run, "started_at": utcnow().isoformat()}
    claimed = await get_collection("api_specs").find_one_and_update(
        {"_id": obj_id, "user_id": user_id,
         "test_generation_status": {"$nin": ["queued", "running"]}},
        {"$set": {"test_generation_status": "queued", "test_generation_error": None,
                  "test_generation_job_id": job_id, "test_generation_summary": initial_progress,
                  "test_generation_ai_snapshot": snapshot, "test_generation_ai_usage": {},
                  "test_generation_heartbeat": utcnow(), "test_generation_completed_at": None}},
    )
    if claimed is None:
        raise HTTPException(status_code=409, detail="Test generation is already running")

    async def run_generation() -> None:
        from app.job_recovery import heartbeat

        orchestrator = None
        job_filter = {"_id": obj_id, "user_id": user_id, "test_generation_job_id": job_id,
                      "test_generation_status": {"$in": ["queued", "running"]}}
        heartbeat_task = None

        async def persisted_metrics():
            from app.ai.metrics import provider_call_metrics_for_scope
            metrics = await provider_call_metrics_for_scope(
                {"generation_job_id": job_id, "spec_id": str(obj_id), "user_id": str(user_id),
                 "generation_scope": "standalone"}, "generation", "standalone_job_ledger")
            job = await get_collection("api_specs").find_one(job_filter, {"test_generation_ai_usage": 1})
            if job is not None:
                usage = job.get("test_generation_ai_usage") or {}
                attempts = usage.get("attempts", 0)
                actual = usage.get("actual_tokens", 0)
                reserved = usage.get("reserved_tokens", 0)
                metrics.update(budget_reserved_tokens=reserved, budget_actual_reported_tokens=actual,
                               budget_remaining_tokens=max(0, settings.ai_max_tokens_per_session - actual - reserved),
                               budget_remaining_calls=max(0, settings.ai_max_calls_per_session - attempts),
                               accounting_unledgered_attempts=max(0, attempts - metrics["provider_attempts"]))
            return metrics

        async def save_failure_metrics():
            try:
                metrics = await persisted_metrics()
                await get_collection("api_specs").update_one(job_filter, {"$set": {
                    f"test_generation_summary.{key}": value for key, value in metrics.items()}})
            except Exception as exc:
                logger.warning("Standalone AI accounting summary unavailable", error_type=type(exc).__name__)

        try:
            collection = get_collection("api_specs")
            claimed_job = await collection.update_one(job_filter, {"$set": {
                "test_generation_status": "running", "test_generation_heartbeat": utcnow()}})
            if not claimed_job.matched_count:
                return
            heartbeat_task = asyncio.create_task(heartbeat(collection, job_filter, "test_generation_heartbeat",
                                                           asyncio.current_task()))
            if get_settings().ai_snapshot() != snapshot:
                raise RuntimeError("AI configuration changed after generation was queued")
            from app.ai.budget import StandaloneGenerationBudget
            ai_budget = StandaloneGenerationBudget(obj_id, user_id, job_id, settings.ai_max_calls_per_session,
                                                    settings.ai_max_tokens_per_session, snapshot)
            orchestrator = GenerationOrchestrator(ai_budget=ai_budget)
            progress_lock = asyncio.Lock()
            progress = dict(initial_progress)

            async def report_progress(_category, _status, _message, metrics):
                # Only aggregate, structured values are stored; arbitrary model
                # messages, endpoint text and exception details stay out of the API.
                async with progress_lock:
                    for source, target in (("total", "total_endpoints"), ("done", "processed_endpoints"),
                                           ("generated_cases", "generated_candidates"),
                                           ("validated_cases", "validated_cases"), ("rejected_cases", "rejected_cases"),
                                           ("failed", "failed_units"), ("degraded", "degraded_units")):
                        value = metrics.get(source)
                        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                            progress[target] = value
                    code = metrics.get("error_code")
                    if code in {"requires_prerequisites", "no_valid_cases", "timeout", "ai_error",
                                "budget_exhausted", "provider_unavailable"} and code not in progress["error_codes"]:
                        progress["error_codes"] = [*progress["error_codes"], code]
                    delta = metrics.get("ai_rejection_delta")
                    if isinstance(delta, dict):
                        from app.generators.diagnostics import merge_diagnostics
                        progress["ai_rejection_diagnostics"] = merge_diagnostics(
                            progress.get("ai_rejection_diagnostics"), delta)
                    if not request.dry_run:
                        # This is a snapshot of all standalone templates, including
                        # cases that existed before this job, not a per-job insert count.
                        progress["persisted_cases"] = await get_collection("test_cases").count_documents(
                            {"spec_id": {"$in": [obj_id, str(obj_id)]}, "session_id": None})
                    progress.update(await persisted_metrics())
                    update = await collection.update_one(job_filter, {"$set": {"test_generation_summary": dict(progress)}})
                    if not update.matched_count:
                        raise asyncio.CancelledError("Generation job lease lost")

            outcome = await orchestrator.generate_for_spec(
                spec_id=obj_id,
                user_id=user_id,
                categories=categories,
                prompt_version=request.prompt_version,
                dry_run=request.dry_run,
                model=model,
                progress_callback=report_progress,
            )
            persisted = await get_collection("test_cases").count_documents(
                {"spec_id": {"$in": [obj_id, str(obj_id)]}, "session_id": None})
            validated = (outcome.get("metrics") or {}).get("validated_cases", 0)
            if request.dry_run:
                status_value = "dry_run"
                error = None
            elif not persisted or not validated:
                status_value = "failed" if outcome.get("failed") or outcome.get("degraded") else "completed_no_cases"
                error = "Generation produced no validated executable cases. Check prerequisites and generation details."
            elif outcome.get("failed") or outcome.get("degraded"):
                status_value = "completed_with_errors"
                error = "Some generation units failed or optional AI enhancement was unavailable."
            else:
                status_value = "completed"
                error = None
            summary = {**progress, **(outcome.get("metrics") or {}),
                       "total_endpoints": outcome.get("total", progress["total_endpoints"]),
                       "processed_endpoints": outcome.get("total", progress["processed_endpoints"]),
                       "generated_candidates": (outcome.get("metrics") or {}).get("generated_cases", progress["generated_candidates"]),
                       "persisted_cases": None if request.dry_run else persisted,
                       "failed_units": outcome.get("failed", 0), "degraded_units": outcome.get("degraded", 0),
                       "dry_run": request.dry_run}
            summary.update(await persisted_metrics())
            await get_collection("api_specs").update_one(
                job_filter,
                {"$set": {
                    "test_generation_status": status_value,
                    "test_generation_error": error,
                    "test_generation_summary": summary,
                    "test_generation_completed_at": utcnow(),
                }},
            )
        except asyncio.CancelledError:
            await save_failure_metrics()
            await get_collection("api_specs").update_one(job_filter, {"$set": {
                "test_generation_status": "cancelled", "test_generation_error": "Generation was interrupted.",
                "test_generation_completed_at": utcnow()}})
            raise
        except Exception as exc:
            logger.error("Test case generation failed", spec_id=spec_id, error_type=type(exc).__name__)
            await save_failure_metrics()
            await get_collection("api_specs").update_one(
                job_filter,
                {"$set": {"test_generation_status": "failed", "test_generation_error":
                          "Generation failed. Check backend logs for details.",
                          "test_generation_completed_at": utcnow()}},
            )
        finally:
            if heartbeat_task is not None:
                heartbeat_task.cancel()
                await asyncio.gather(heartbeat_task, return_exceptions=True)
            if orchestrator is not None:
                try:
                    await orchestrator.close()
                except Exception as exc:
                    logger.warning("Generation cleanup failed", spec_id=spec_id, error_type=type(exc).__name__)

    background_tasks.add_task(run_generation)

    return {
        "message": "Test generation started",
        "spec_id": spec_id,
        "categories": categories,
        "model": model,
        "provider": provider,
        "generation_job_id": job_id,
    }


@router.get("/{spec_id}/test-cases", response_model=TestCaseListResponse)
async def list_test_cases(
    spec_id: str,
    user_id: CurrentUserId,
    endpoint_id: str | None = Query(None),
    category: str | None = Query(None),
    session_id: str | None = Query(None, max_length=100),
    generation_scope: Literal["template", "session"] | None = Query(None),
    generation_source: Literal["deterministic", "ai", "cache"] | None = Query(None),
    validation_status: Literal["valid", "invalid", "unknown"] | None = None,
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
):
    try:
        obj_id = ObjectId(spec_id)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid spec ID")

    spec = await spec_repository.get_by_id(obj_id, user_id)
    if not spec:
        raise HTTPException(status_code=404, detail="Spec not found")

    skip = (page - 1) * page_size
    filters = {"session_id": session_id, "generation_scope": generation_scope, "generation_source": generation_source,
               "validation_status": validation_status}
    test_cases, unreadable = await test_case_repository.list_page_for_display(
        obj_id, endpoint_id, category, skip, page_size, **filters)
    total = await test_case_repository.count_by_spec(obj_id, endpoint_id, category, **filters)
    generation = await get_collection("api_specs").find_one(
        {"_id": obj_id, "user_id": user_id}, {"test_generation_status": 1, "test_generation_error": 1,
            "test_generation_job_id": 1, "test_generation_summary": 1}
    ) or {}
    fixture_context = await _display_fixture_context(test_cases, user_id, obj_id)

    results = []
    for tc in test_cases:
        try:
            if tc.session_id and str(tc.session_id) not in fixture_context:
                unreadable += 1
                continue
            fixtures = fixture_context.get(str(tc.session_id), ()) if tc.session_id else ()
            safe_request, safe_expected, safe_metadata = _display_parts(tc, fixtures)
            results.append(TestCaseResponse(
                id=str(tc.id),
                spec_id=str(tc.spec_id),
                session_id=tc.session_id,
                unit_id=tc.unit_id,
                generation_scope="session" if tc.session_id else "template",
                endpoint_id=tc.endpoint_id,
                category=tc.category,
                subcategory=tc.subcategory,
                title=redact_fixtures(redact(tc.title), fixtures),
                description=redact_fixtures(redact(tc.description), fixtures),
                request=RequestTemplateSchema(**safe_request),
                expected=ExpectedResponseSchema(**safe_expected),
                metadata=TestCaseMetadataSchema(**safe_metadata),
                created_at=tc.created_at,
                validation_status=tc.validation_status,
                validation_errors=redact_fixtures(redact(tc.validation_errors), fixtures),
                required_fixtures=tc.metadata.required_fixtures,
            ))
        except ValidationError:
            unreadable += 1
    if unreadable:
        logger.warning("Unreadable test-case records in list page", spec_id=spec_id, count=unreadable)
    return TestCaseListResponse(
        test_cases=results,
        total=total,
        page=page,
        page_size=page_size,
        generation_status=generation.get("test_generation_status"),
        generation_error=generation.get("test_generation_error"),
        generation_job_id=generation.get("test_generation_job_id"),
        generation_summary=generation.get("test_generation_summary"),
        unreadable_records_on_page=unreadable,
    )


@router.get("/{spec_id}/test-cases/{test_case_id}", response_model=TestCaseResponse)
async def get_test_case(spec_id: str, test_case_id: str, user_id: CurrentUserId):
    try:
        spec_obj_id = ObjectId(spec_id)
        tc_obj_id = ObjectId(test_case_id)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid ID")

    spec = await spec_repository.get_by_id(spec_obj_id, user_id)
    if not spec:
        raise HTTPException(status_code=404, detail="Spec not found")

    try:
        tc = await test_case_repository.get_for_display(tc_obj_id, spec_obj_id)
    except ValidationError:
        logger.warning("Unreadable test-case detail", spec_id=spec_id, test_case_id=test_case_id)
        raise HTTPException(status_code=422, detail="Stored test case is unreadable. Check backend logs for diagnostics.")
    if not tc or tc.spec_id != spec_obj_id:
        raise HTTPException(status_code=404, detail="Test case not found")

    fixture_context = await _display_fixture_context([tc], user_id, spec_obj_id)
    if tc.session_id and str(tc.session_id) not in fixture_context:
        raise HTTPException(status_code=404, detail="Test case not found")
    fixtures = fixture_context.get(str(tc.session_id), ()) if tc.session_id else ()
    safe_request, safe_expected, safe_metadata = _display_parts(tc, fixtures)
    return TestCaseResponse(
        id=str(tc.id),
        spec_id=str(tc.spec_id),
        session_id=tc.session_id,
        unit_id=tc.unit_id,
        generation_scope="session" if tc.session_id else "template",
        endpoint_id=tc.endpoint_id,
        category=tc.category,
        subcategory=tc.subcategory,
        title=redact_fixtures(redact(tc.title), fixtures),
        description=redact_fixtures(redact(tc.description), fixtures),
        request=RequestTemplateSchema(**safe_request),
        expected=ExpectedResponseSchema(**safe_expected),
        metadata=TestCaseMetadataSchema(**safe_metadata),
        created_at=tc.created_at,
        validation_status=tc.validation_status,
        validation_errors=redact_fixtures(redact(tc.validation_errors), fixtures),
        required_fixtures=tc.metadata.required_fixtures,
    )


@router.patch("/{spec_id}/test-cases/{test_case_id}", response_model=TestCaseResponse)
async def update_test_case(spec_id: str, test_case_id: str, user_id: CurrentUserId, request: TestCaseUpdateRequest):
    try:
        spec_obj_id = ObjectId(spec_id)
        tc_obj_id = ObjectId(test_case_id)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid ID")

    spec = await spec_repository.get_by_id(spec_obj_id, user_id)
    if not spec:
        raise HTTPException(status_code=404, detail="Spec not found")

    tc = await test_case_repository.get_by_id(tc_obj_id)
    if not tc or tc.spec_id != spec_obj_id:
        raise HTTPException(status_code=404, detail="Test case not found")

    if tc.session_id:
        from app.agents.suite_review import reserve_suite_write, suite_lock
        async with suite_lock(tc.session_id):
            async with reserve_suite_write(tc.session_id, user_id, operation="edit", case_id=tc_obj_id) as reservation:
                return await _update_case_locked(spec_obj_id, tc_obj_id, user_id, request, spec, reservation)
    return await _update_case_locked(spec_obj_id, tc_obj_id, user_id, request, spec)


async def _update_case_locked(spec_obj_id, tc_obj_id, user_id, request, spec, reservation=None):
    import hashlib
    import json
    from app.agents.suite_review import ValidationContext
    from app.executor.workflows import validate_workflow_suite

    tc = await test_case_repository.get_by_id(tc_obj_id)
    if not tc or tc.spec_id != spec_obj_id:
        raise HTTPException(status_code=404, detail="Test case not found")
    update_data = request.model_dump(exclude_unset=True, exclude_none=True)
    session = None
    if tc.session_id:
        session = await get_collection("sessions").find_one({"_id": ObjectId(tc.session_id), "user_id": user_id})
        if not session or session.get("suite_approved") or session.get("status") != "waiting_approval" or session.get("waiting_reason") != "suite_approval":
            raise HTTPException(status_code=409, detail="Session cases can only be edited while the suite is awaiting review")
    if not update_data:
        raise HTTPException(status_code=400, detail="No fields to update")

    from datetime import datetime

    metadata = tc.metadata.model_dump()
    metadata.update(update_data.pop("metadata", {}))
    candidate = {**tc.model_dump(exclude={"id"}), **update_data, "metadata": metadata, "id": str(tc.id)}
    fingerprint = {key: candidate.get(key) for key in ("endpoint_id", "category", "subcategory", "title", "description", "request", "expected")}
    fingerprint["identity"] = metadata.get("identity")
    fingerprint["depends_on"] = metadata.get("depends_on")
    fingerprint["extract"] = metadata.get("extract")
    metadata["request_hash"] = "sha256:" + hashlib.sha256(json.dumps(fingerprint, sort_keys=True, default=str).encode()).hexdigest()
    update_data["metadata"] = metadata
    update_data["updated_at"] = datetime.now()

    validation_errors = []
    if session:
        # Manual edits use the same shared validation context as generation and approval.
        validation_errors.extend(ValidationContext.from_session(session, spec).validate(candidate))
        siblings = await test_case_repository.list_by_session(tc.session_id, limit=10000)
        cases = [{**sibling.model_dump(exclude={"id"}), "id": str(sibling.id)} for sibling in siblings if sibling.id != tc.id]
        validation_errors.extend(validate_workflow_suite([*cases, candidate]).get(str(tc.id), []))
    from app.generators.orchestrator import _safe_validation_errors
    update_data["validation_status"] = ("invalid" if validation_errors else "valid") if session else None
    update_data["validation_errors"] = _safe_validation_errors(validation_errors)
    if reservation:
        update_data["last_suite_write"] = reservation.token
        reservation.begin_write()
    result = await test_case_repository.collection.find_one_and_update(
        {"_id": tc_obj_id}, {"$set": update_data}, return_document=True
    )
    if reservation:
        reservation.complete_write()
    if not result:
        raise HTTPException(status_code=404, detail="Test case not found")

    return TestCaseResponse(
        id=str(result["_id"]),
        spec_id=str(result["spec_id"]),
        session_id=result.get("session_id"),
        unit_id=result.get("unit_id"),
        generation_scope="session" if result.get("session_id") else "template",
        endpoint_id=result["endpoint_id"],
        category=result["category"],
        subcategory=result["subcategory"],
        title=result["title"],
        description=result["description"],
        request=RequestTemplateSchema(**result["request"]),
        expected=ExpectedResponseSchema(**result["expected"]),
        metadata=TestCaseMetadataSchema(**result["metadata"]),
        created_at=result["created_at"],
        validation_status="invalid" if validation_errors else "valid" if session else None,
        validation_errors=update_data["validation_errors"],
    )


@router.delete("/{spec_id}/test-cases/{test_case_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_test_case(spec_id: str, test_case_id: str, user_id: CurrentUserId):
    try:
        spec_obj_id = ObjectId(spec_id)
        tc_obj_id = ObjectId(test_case_id)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid ID")

    spec = await spec_repository.get_by_id(spec_obj_id, user_id)
    if not spec:
        raise HTTPException(status_code=404, detail="Spec not found")

    tc = await test_case_repository.get_by_id(tc_obj_id)
    if not tc or tc.spec_id != spec_obj_id:
        raise HTTPException(status_code=404, detail="Test case not found")

    if tc.session_id:
        from app.agents.suite_review import reserve_suite_write, suite_lock
        async with suite_lock(tc.session_id):
            async with reserve_suite_write(tc.session_id, user_id, operation="delete", case_id=tc_obj_id) as reservation:
                reservation.begin_write()
                await test_case_repository.delete(tc_obj_id)
                reservation.complete_write()
    else:
        await test_case_repository.delete(tc_obj_id)
    logger.info("Test case deleted", test_case_id=test_case_id, user_id=str(user_id))
