"""Session routes — agentic pipeline sessions with SSE event streaming."""

from __future__ import annotations

import asyncio
import datetime
import json
import hashlib
from urllib.parse import urlsplit
from collections.abc import AsyncGenerator

import structlog
from fastapi import APIRouter, BackgroundTasks, Header, HTTPException, Query
from fastapi.responses import StreamingResponse
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.agents.events import AgentEvent, subscribe, unsubscribe
from app.agents.pipeline import PipelineRunner
from app.agents.stages import StageTracker, emit_terminal, initial_stages
from app.agents.state import SessionState
from app.api.deps import CurrentUser, CurrentUserId
from app.api.ids import parse_object_id
from app.core.security import encrypt_value
from app.db.mongo import get_collection
from app.db.repositories import spec_repository
from app.safety.target_guard import TargetPolicy, TargetGuard

logger = structlog.get_logger()
router = APIRouter()


class SessionCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    spec_id: str
    name: str = Field(min_length=1, max_length=200)
    mode: TargetPolicy = TargetPolicy.LOCAL
    base_url: str | None = None
    auth_type: Literal["bearer", "api_key"] | None = None
    auth_token: str | None = None
    secondary_auth_type: Literal["bearer", "api_key"] | None = None
    secondary_auth_token: str | None = None
    provider_profile_id: str | None = None
    categories: list[Literal["functional", "edge", "malformed", "security"]] = Field(
        default_factory=lambda: ["functional", "edge", "malformed", "security"]
    )
    intensity: Literal["safe", "standard", "aggressive"] = "standard"
    testing_strategy: Literal["contract", "exploratory", "hybrid"] = "hybrid"
    demo_preset: Literal["vulnshop"] | None = None
    include_auth_demo: bool = False
    force_deterministic: bool = False
    owned_host_attestation: bool = False
    agentic: Literal[True] = True
    # Human-declared, non-secret path parameter values (e.g. an object ID owned by the primary identity).
    path_fixtures: dict[str, str] = Field(default_factory=dict, max_length=20)
    max_total_requests: int = Field(default=200, ge=1, le=5000)

    @field_validator("path_fixtures")
    @classmethod
    def validate_fixtures(cls, value: dict[str, str]) -> dict[str, str]:
        import re
        from app.generators.values import SENSITIVE_NAMES
        for name, fixture in value.items():
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,63}", name) or name.casefold() in SENSITIVE_NAMES:
                raise ValueError(f"Invalid fixture name {name!r}")
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", str(fixture)):
                raise ValueError(f"Fixture {name} must be a safe path segment")
        return value

    @field_validator("categories")
    @classmethod
    def require_categories(cls, value: list[str]) -> list[str]:
        if not value:
            raise ValueError("At least one test category is required")
        return list(dict.fromkeys(value))

    @model_validator(mode="after")
    def validate_safety_settings(self) -> "SessionCreate":
        if self.mode == TargetPolicy.ONLINE and "security" in self.categories and not self.owned_host_attestation:
            raise ValueError("Online security testing requires ownership attestation")
        if bool(self.auth_type) != bool(self.auth_token):
            raise ValueError("auth_type and auth_token must be provided together")
        if bool(self.secondary_auth_type) != bool(self.secondary_auth_token):
            raise ValueError("secondary_auth_type and secondary_auth_token must be provided together")
        return self


class PlanApproval(BaseModel):
    model_config = ConfigDict(extra="forbid")
    approved: bool
    modified_plan: list[dict] | None = None
    plan_version: int


class SuiteApproval(BaseModel):
    model_config = ConfigDict(extra="forbid")
    suite_version: int
    test_case_ids: list[str] = Field(min_length=1, max_length=10000)


class RetryStageRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    stage: Literal["generate", "report"]
    only_failed: bool = True


class RetryGenerationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["failed_categories", "endpoint", "missing_checks", "deterministic_fallback"]
    endpoint_id: str | None = Field(default=None, max_length=256)
    categories: list[Literal["functional", "edge", "malformed", "security"]] | None = None
    check_ids: list[str] | None = Field(default=None, max_length=50)
    bypass_cache: bool = True


class PrerequisitesUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path_fixtures: dict[str, str] | None = Field(default=None, max_length=20)
    auth_type: Literal["bearer", "api_key"] | None = None
    auth_token: str | None = None
    secondary_auth_type: Literal["bearer", "api_key"] | None = None
    secondary_auth_token: str | None = None
    retry_missing: bool = False

    @field_validator("path_fixtures")
    @classmethod
    def validate_fixtures(cls, value: dict[str, str] | None) -> dict[str, str] | None:
        if value is None:
            return None
        return SessionCreate.validate_fixtures(value)

    @model_validator(mode="after")
    def validate_auth_pairs(self) -> "PrerequisitesUpdateRequest":
        if bool(self.auth_type) != bool(self.auth_token):
            raise ValueError("auth_type and auth_token must be provided together")
        if bool(self.secondary_auth_type) != bool(self.secondary_auth_token):
            raise ValueError("secondary_auth_type and secondary_auth_token must be provided together")
        return self


class AuthProvision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    token: str


class SuiteRegeneration(BaseModel):
    model_config = ConfigDict(extra="forbid")
    suite_version: int
    endpoint_id: str = Field(min_length=1, max_length=256)
    category: Literal["functional", "edge", "malformed", "security"]
    authorize: Literal[True]
    bypass_cache: bool = True


@router.post("", status_code=201)
async def create_session(
    body: SessionCreate,
    background_tasks: BackgroundTasks,
    user_id: CurrentUserId,
):
    """Create a new agentic test session."""
    spec_id = parse_object_id(body.spec_id, "spec")
    spec = await spec_repository.get_by_id(spec_id, user_id)
    if not spec:
        raise HTTPException(status_code=404, detail="Spec not found")
    if spec.status != "ready" or not spec.parsed_spec:
        raise HTTPException(status_code=409, detail="Spec is not ready for testing")

    if body.provider_profile_id:
        raise HTTPException(status_code=422, detail="Provider profiles cannot override backend/.env; remove provider_profile_id")
    provider_profile_id = None

    from app.config import get_settings
    settings = get_settings()
    is_vulnshop = body.demo_preset == "vulnshop"
    effective_base_url = body.base_url or (settings.vulnshop_base_url if is_vulnshop else spec.base_url)
    if not effective_base_url:
        raise HTTPException(status_code=422, detail="A target base URL is required")
    target = urlsplit(effective_base_url)
    if target.scheme not in {"http", "https"} or not target.hostname or target.username or target.password or target.query or target.fragment:
        raise HTTPException(status_code=422, detail="Target must be an HTTP(S) base URL without credentials, query, or fragment")
    guard = TargetGuard(mode=body.mode)
    decision = guard.check(effective_base_url, body.mode)
    if not decision.allowed:
        raise HTTPException(status_code=403, detail=f"Target blocked: {decision.reason}")
    effective_attestation = body.owned_host_attestation or (is_vulnshop and body.mode == TargetPolicy.LOCAL)
    if body.mode == TargetPolicy.LOCAL and decision.classification == "private" and not effective_attestation:
        raise HTTPException(status_code=403, detail="Private targets require ownership attestation")

    effective_auth_type = body.auth_type or ("bearer" if is_vulnshop and settings.vulnshop_alice_token else None)
    effective_auth_token = body.auth_token or (settings.vulnshop_alice_token if is_vulnshop else None)
    effective_sec_auth_type = body.secondary_auth_type or ("bearer" if is_vulnshop and settings.vulnshop_bob_token else None)
    effective_sec_auth_token = body.secondary_auth_token or (settings.vulnshop_bob_token if is_vulnshop else None)
    admin_auth_token = settings.vulnshop_admin_token if is_vulnshop else None
    effective_fixtures = (
        {"id": "1", "user_id": "1", "order_id": "101", "product_id": "1", **body.path_fixtures}
        if is_vulnshop
        else body.path_fixtures
    )

    try:
        auth_token_encrypted = encrypt_value(effective_auth_token) if effective_auth_token else None
        secondary_auth_token_encrypted = encrypt_value(effective_sec_auth_token) if effective_sec_auth_token else None
        admin_auth_token_encrypted = encrypt_value(admin_auth_token) if admin_auth_token else None
    except Exception as exc:
        logger.error("Session secret encryption failed", error=type(exc).__name__)
        raise HTTPException(status_code=503, detail="Session credentials could not be stored securely") from exc

    now = datetime.datetime.now(datetime.UTC)
    specification_hash = hashlib.sha256(json.dumps(spec.parsed_spec, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()
    doc = {
        "spec_id": spec_id,
        "user_id": user_id,
        "name": body.name,
        "status": "pending",
        "current_stage": "ingest",
        "heartbeat_at": now,
        "plan_version": 0,
        "stages": initial_stages(),
        "mode": body.mode,
        "base_url": effective_base_url,
        "auth_type": effective_auth_type,
        "auth_token_encrypted": auth_token_encrypted,
        "secondary_auth_type": effective_sec_auth_type,
        "secondary_auth_token_encrypted": secondary_auth_token_encrypted,
        "admin_auth_token_encrypted": admin_auth_token_encrypted,
        "provider_profile_id": provider_profile_id,
        "specification_hash": specification_hash,
        "ai_config_snapshot": settings.ai_snapshot(),
        "categories": body.categories,
        "intensity": body.intensity,
        "testing_strategy": body.testing_strategy,
        "demo_preset": body.demo_preset,
        "include_auth_demo": body.include_auth_demo,
        "force_deterministic": body.force_deterministic,
        "agentic": body.agentic,
        "owned_host_attestation": effective_attestation,
        "path_fixtures": effective_fixtures,
        "max_total_requests": body.max_total_requests,
        "created_at": now,
        "updated_at": now,
    }
    result = await get_collection("sessions").insert_one(doc)
    session_id = str(result.inserted_id)

    background_tasks.add_task(PipelineRunner.run, session_id)
    return {"session_id": session_id, "id": session_id, "status": "pending"}


@router.get("")
async def list_sessions(
    user_id: CurrentUserId,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
):
    """List sessions for the current user."""
    skip = (page - 1) * page_size
    cursor = get_collection("sessions").find(
        {"user_id": user_id},
        sort=[("created_at", -1)],
        skip=skip,
        limit=page_size,
    )
    docs = await cursor.to_list(length=page_size)
    total = await get_collection("sessions").count_documents({"user_id": user_id})
    sessions = []
    for d in docs:
        d["identity_readiness"] = {
            "primary": bool(d.get("auth_type") and d.get("auth_token_encrypted")),
            "secondary": bool(d.get("secondary_auth_type") and d.get("secondary_auth_token_encrypted")),
            "admin": bool(d.get("admin_auth_token_encrypted")),
            "anonymous": True,
        }
        d["fixture_readiness"] = {
            "configured_names": sorted((d.get("path_fixtures") or {}).keys()),
            "count": len(d.get("path_fixtures") or {}),
        }
        d.pop("auth_token_encrypted", None)
        d.pop("secondary_auth_token_encrypted", None)
        d.pop("admin_auth_token_encrypted", None)
        d.pop("approved_suite_snapshot", None)
        d["id"] = str(d.pop("_id"))
        d["spec_id"] = str(d["spec_id"])
        d["user_id"] = str(d["user_id"])
        if d.get("provider_profile_id"):
            d["provider_profile_id"] = str(d["provider_profile_id"])
        if d.get("created_at") and hasattr(d["created_at"], "isoformat"):
            d["created_at"] = d["created_at"].isoformat()
        if d.get("updated_at") and hasattr(d["updated_at"], "isoformat"):
            d["updated_at"] = d["updated_at"].isoformat()
        sessions.append(d)
    return {"sessions": sessions, "total": total, "page": page, "page_size": page_size}


@router.get("/{session_id}")
async def get_session(session_id: str, user_id: CurrentUserId):
    """Get session detail."""
    session_obj_id = parse_object_id(session_id, "session")
    doc = await get_collection("sessions").find_one({"_id": session_obj_id, "user_id": user_id})
    if not doc:
        raise HTTPException(status_code=404, detail="Session not found")
    doc["id"] = str(doc.pop("_id"))
    doc["identity_readiness"] = {
        "primary": bool(doc.get("auth_type") and doc.get("auth_token_encrypted")),
        "secondary": bool(doc.get("secondary_auth_type") and doc.get("secondary_auth_token_encrypted")),
        "admin": bool(doc.get("admin_auth_token_encrypted")),
        "anonymous": True,
    }
    doc["fixture_readiness"] = {
        "configured_names": sorted((doc.get("path_fixtures") or {}).keys()),
        "count": len(doc.get("path_fixtures") or {}),
    }
    doc.pop("auth_token_encrypted", None)
    doc.pop("secondary_auth_token_encrypted", None)
    doc.pop("admin_auth_token_encrypted", None)
    doc.pop("approved_suite_snapshot", None)
    doc["spec_id"] = str(doc["spec_id"])
    doc["user_id"] = str(doc["user_id"])
    if doc.get("provider_profile_id"):
        doc["provider_profile_id"] = str(doc["provider_profile_id"])
    if doc.get("created_at") and hasattr(doc["created_at"], "isoformat"):
        doc["created_at"] = doc["created_at"].isoformat()
    if doc.get("updated_at") and hasattr(doc["updated_at"], "isoformat"):
        doc["updated_at"] = doc["updated_at"].isoformat()
    return doc


@router.get("/{session_id}/events")
async def stream_session_events(
    session_id: str,
    current_user: CurrentUser,
    last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
):
    """Owner-scoped SSE stream authenticated by access cookie or bearer header."""
    session_obj_id = parse_object_id(session_id, "session")
    session = await get_collection("sessions").find_one({"_id": session_obj_id, "user_id": current_user.id})
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")

    event_query: dict = {"session_id": session_id}
    if last_event_id:
        event_query["_id"] = {"$gt": parse_object_id(last_event_id, "event")}
    # Subscribe first so events emitted while the durable history is replayed
    # remain observable. IDs are deduplicated in the generator below.
    queue = subscribe(session_id)
    past_cursor = get_collection("agent_events").find(event_query, sort=[("_id", 1)])

    async def generate() -> AsyncGenerator[str, None]:
        emitted_ids: set[str] = set()
        terminal_steps = {"session_done", "session_error", "session_cancelled", "session_interrupted"}
        terminal_for_status = {"completed": "session_done", "completed_with_errors": "session_done",
                               "failed": "session_error", "cancelled": "session_cancelled",
                               "interrupted": "session_interrupted"}

        def frame(ev: dict) -> str:
            from app.safety.redaction import redact
            ev = redact(ev)
            event_id = str(ev.pop("_id", ev.get("event_id", "")))
            ev["event_id"] = event_id
            emitted_ids.add(event_id)
            return f"id: {event_id}\ndata: {json.dumps(ev, default=str)}\n\n"

        try:
            terminal_history: dict[str, dict] = {}
            async for ev in past_cursor:
                # A report retry can leave terminal events from an earlier
                # attempt in history. Do not end replay at an obsolete event.
                if ev.get("step") in terminal_steps:
                    terminal_history[ev["step"]] = ev
                    emitted_ids.add(str(ev.get("_id", ev.get("event_id", ""))))
                    continue
                yield frame(ev)

            current = await get_collection("sessions").find_one({"_id": session_obj_id}, {"status": 1})
            final_step = terminal_for_status.get((current or {}).get("status"))
            if final_step:
                if final_step in terminal_history:
                    yield frame(terminal_history[final_step])
                return

            while True:
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=25.0)
                except TimeoutError:
                    yield ": keepalive\n\n"
                    continue
                if event is None:
                    break

                if isinstance(event, AgentEvent):
                    ev_dict = event.to_dict()
                elif isinstance(event, dict):
                    ev_dict = event
                else:
                    ev_dict = {"message": str(event)}

                event_id = ev_dict.get("event_id")
                if event_id and event_id in emitted_ids:
                    continue
                yield frame(ev_dict)
                if ev_dict.get("step") in terminal_steps:
                    break
        finally:
            unsubscribe(session_id, queue)

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/{session_id}/ai-calls")
async def list_ai_calls(session_id: str, user_id: CurrentUserId, page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=200)):
    """Return sanitized provider telemetry only to the assessment owner."""
    session = await get_collection("sessions").find_one({"_id": parse_object_id(session_id, "session"), "user_id": user_id})
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
    collection = get_collection("ai_calls")
    query = {"session_id": session_id}
    rows = await collection.find(query).sort("started_at", -1).skip((page - 1) * page_size).limit(page_size).to_list(length=page_size)
    for row in rows:
        row["id"] = str(row.pop("_id"))
    return {"calls": rows, "usage": session.get("ai_usage") or {}, "total": await collection.count_documents(query), "page": page, "page_size": page_size}


@router.post("/{session_id}/approve-plan")
async def approve_plan(
    session_id: str,
    body: PlanApproval,
    background_tasks: BackgroundTasks,
    user_id: CurrentUserId,
):
    """Resume pipeline after plan review."""
    session_obj_id = parse_object_id(session_id, "session")
    doc = await get_collection("sessions").find_one({"_id": session_obj_id, "user_id": user_id})
    if not doc:
        raise HTTPException(status_code=404, detail="Session not found")
    if not doc.get("waiting_human") or doc.get("status") != "waiting_approval" or doc.get("waiting_reason") != "plan_approval":
        raise HTTPException(status_code=409, detail="Session is not waiting for human input")
    if body.plan_version != doc.get("plan_version", 0):
        raise HTTPException(status_code=409, detail="Plan version is stale; reload the session before approving")

    approved_plan = body.modified_plan or (doc.get("plan") or {}).get("endpoints", [])
    if body.approved and body.modified_plan is not None:
        spec = await spec_repository.get_by_id(doc["spec_id"], user_id)
        from app.parsers import extract_endpoints

        valid_ids = {ep["endpoint_id"] for ep in extract_endpoints(spec.parsed_spec)}
        allowed_categories = set(doc.get("categories", []))
        if any(
            unit.get("endpoint_id") not in valid_ids
            or not isinstance(unit.get("categories"), list)
            or not set(unit["categories"]).issubset(allowed_categories)
            for unit in approved_plan
        ):
            raise HTTPException(status_code=422, detail="Modified plan contains unknown endpoints or categories")
        approved_plan = [
            {
                **(old := next((item for item in (doc.get("plan") or {}).get("endpoints", []) if item.get("endpoint_id") == unit.get("endpoint_id")), {})),
                **unit,
                "categories": unit.get("categories", old.get("categories", [])),
            }
            for unit in approved_plan
        ]

    update = await get_collection("sessions").update_one(
        {
            "_id": session_obj_id,
            "user_id": user_id,
            "waiting_human": True,
            "status": "waiting_approval",
            "plan_version": body.plan_version,
        },
        {
            "$set": {
                "waiting_human": False,
                "plan_approved": body.approved,
                "status": "running" if body.approved else "cancelled",
                "plan.endpoints": approved_plan,
            }
        },
    )
    if update.modified_count != 1:
        raise HTTPException(status_code=409, detail="Session approval was already processed")

    if body.approved:
        tracker = StageTracker(session_id)
        await tracker.finish("plan", "completed")
        background_tasks.add_task(PipelineRunner.run, session_id, "generate")
    else:
        tracker = StageTracker(session_id)
        await tracker.finish("plan", "cancelled")
        await emit_terminal(session_id, "session_cancelled", "Plan rejected; session cancelled")

    return {"status": "ok", "approved": body.approved}


@router.get("/{session_id}/suite")
async def review_suite(session_id: str, user_id: CurrentUserId):
    from app.agents.suite_review import suite_lock
    async with suite_lock(session_id):
        return await _review_suite_locked(session_id, user_id)


async def _review_suite_locked(session_id: str, user_id):
    from app.agents.suite_review import ValidationContext, redact_sensitive
    from app.db.repositories import test_case_repository
    from app.executor.workflows import validate_workflow_suite

    doc = await get_collection("sessions").find_one({"_id": parse_object_id(session_id, "session"), "user_id": user_id})
    if not doc:
        raise HTTPException(status_code=404, detail="Session not found")
    if doc.get("suite_write_pending"):
        from app.agents.suite_review import reconcile_suite_write
        if await reconcile_suite_write(doc, user_id):
            doc = await get_collection("sessions").find_one({"_id": doc["_id"], "user_id": user_id})
    if "suite_write_pending" in doc:
        raise HTTPException(status_code=409, detail="Suite is being edited; reload before continuing")
    spec = await spec_repository.get_by_id(doc["spec_id"], user_id)
    validation = ValidationContext.from_session(doc, spec)
    cases = await test_case_repository.list_by_session(session_id, limit=10000)
    raw_cases = [{**tc.model_dump(exclude={"id"}), "id": str(tc.id)} for tc in cases]
    workflow_errors = validate_workflow_suite(raw_cases)
    suite = []
    for tc, case in zip(cases, raw_cases):
        case.pop("spec_id", None)
        case.pop("created_at", None)
        errors = validation.validate(case)
        errors.extend(workflow_errors.get(case["id"], []))
        warnings = []
        if any(a.get("origin") == "model_suggestion" for a in (case.get("expected") or {}).get("assertions") or []):
            warnings.append("Includes model-suggested assertions; review them before approval")
        unverified = (case.get("metadata") or {}).get("generation", {}).get("unverified_reference_ids") or []
        if unverified:
            warnings.append(f"{len(unverified)} cited knowledge reference(s) could not be verified as relevant")
        suite.append({**redact_sensitive(case), "validation_status": "invalid" if errors else "valid",
                      "validation_errors": errors, "validation_warnings": warnings, "execution_eligible": not errors,
                      "requires_fixture": any("fixture" in error.lower() for error in errors), "requires_review": bool(errors)})
    unchanged = await get_collection("sessions").find_one(
        {"_id": doc["_id"], "user_id": user_id, "suite_version": doc.get("suite_version", 0),
         "suite_write_pending": {"$exists": False}}, {"_id": 1},
    )
    if not unchanged:
        raise HTTPException(status_code=409, detail="Suite changed during review; reload before continuing")
    from app.agents.suite_review import suite_coverage
    from app.generators.constraint_coverage import input_constraint_coverage
    from app.generators.diagnostics import merge_diagnostics
    constraint_coverage = input_constraint_coverage(validation.endpoints, doc.get("plan") or {},
                                                    [tc for tc in cases if not workflow_errors.get(str(tc.id))], validation)
    diagnostic_rows = await get_collection("generation_units").find(
        {"session_id": session_id, "ai_rejection_diagnostics": {"$exists": True}},
        {"_id": 0, "ai_rejection_diagnostics": 1}).to_list(length=10000)
    diagnostics = None
    for row in diagnostic_rows:
        diagnostics = merge_diagnostics(diagnostics, row.get("ai_rejection_diagnostics"))
    return {"suite_version": doc.get("suite_version", 0), "cases": suite,
            "coverage": await suite_coverage(session_id), "generation_metrics": doc.get("generation_metrics"),
            "ai_rejection_diagnostics": diagnostics,
            "constraint_coverage": constraint_coverage,
            "validation_context": validation.fingerprint()}


@router.post("/{session_id}/regenerate-suite")
async def regenerate_suite(
    session_id: str,
    body: SuiteRegeneration,
    background_tasks: BackgroundTasks,
    user_id: CurrentUserId,
):
    """Regenerate a planned endpoint category in an editable, unexecuted suite."""
    from app.agents.suite_review import suite_lock

    async with suite_lock(session_id):
        obj_id = parse_object_id(session_id, "session")
        sessions = get_collection("sessions")
        doc = await sessions.find_one({"_id": obj_id, "user_id": user_id})
        if not doc:
            raise HTTPException(status_code=404, detail="Session not found")
        if (doc.get("status") != "waiting_approval" or doc.get("waiting_reason") != "suite_approval"
                or doc.get("suite_version") != body.suite_version or doc.get("suite_approved") is True
                or "suite_write_pending" in doc or doc.get("run_id")):
            raise HTTPException(status_code=409, detail="Suite is stale, approved, executing, or unavailable")
        if body.category == "security" and doc.get("mode") == TargetPolicy.ONLINE \
                and doc.get("owned_host_attestation") is not True:
            raise HTTPException(status_code=403, detail="Online security regeneration requires ownership attestation")
        from app.config import get_settings
        if get_settings().ai_generation_strategy == "legacy_category":
            raise HTTPException(status_code=409, detail="Targeted regeneration is unavailable with the legacy generation strategy")
        spec = await spec_repository.get_by_id(doc["spec_id"], user_id)
        if not spec or not spec.parsed_spec:
            raise HTTPException(status_code=409, detail="Session specification is unavailable")
        from app.parsers import extract_endpoints
        endpoint_ids = {endpoint["endpoint_id"] for endpoint in extract_endpoints(spec.parsed_spec)}
        if body.endpoint_id not in endpoint_ids:
            raise HTTPException(status_code=422, detail="Unknown endpoint")
        plan_units = (doc.get("plan") or {}).get("endpoints", [])
        if not any(unit.get("endpoint_id") == body.endpoint_id and body.category in (unit.get("categories") or [])
                   for unit in plan_units):
            raise HTTPException(status_code=422, detail="Endpoint/category is outside the approved plan")
        # Legacy sessions may have lost their run_id while the run itself still
        # retains the session reference. Never rewrite their historical suite.
        prior_run = await get_collection("test_runs").find_one({"$or": [
            {"config.session_id": {"$in": [session_id, obj_id]}},
            {"session_id": {"$in": [session_id, obj_id]}},
        ]}, {"_id": 1})
        if prior_run:
            raise HTTPException(status_code=409, detail="A run already exists for this session; its suite cannot be regenerated")
        claimed = await sessions.update_one(
            {"_id": obj_id, "user_id": user_id, "status": "waiting_approval", "waiting_reason": "suite_approval",
             "suite_version": body.suite_version, "suite_approved": {"$ne": True},
             "suite_write_pending": {"$exists": False}, "run_id": None},
            {"$set": {"status": "running", "waiting_human": False, "waiting_reason": None,
                      "suite_approved": False, "suite_regeneration": {"endpoint_id": body.endpoint_id,
                      "category": body.category, "bypass_cache": body.bypass_cache, "status": "pending",
                      "authorized_at": datetime.datetime.now(datetime.UTC)}},
             "$unset": {"approved_test_case_ids": "", "approved_suite_hash": "", "approved_suite_snapshot": "",
                        "approved_execution_requirements": "", "approved_validation_context": "",
                        "approved_constraint_coverage": ""},
             "$inc": {"suite_version": 1}},
        )
        if claimed.modified_count != 1:
            raise HTTPException(status_code=409, detail="Suite changed; reload before regenerating")
        background_tasks.add_task(
            PipelineRunner.run, session_id, "generate", force_regenerate=body.bypass_cache,
            selected_endpoint_id=body.endpoint_id, regeneration_category=body.category,
        )
        return {"status": "regenerating", "suite_version": body.suite_version + 1}


@router.post("/{session_id}/approve-suite")
async def approve_suite(session_id: str, body: SuiteApproval, background_tasks: BackgroundTasks, user_id: CurrentUserId):
    from app.agents.suite_review import suite_lock
    async with suite_lock(session_id):
        return await _approve_suite_locked(session_id, body, background_tasks, user_id)


async def _approve_suite_locked(session_id: str, body: SuiteApproval, background_tasks: BackgroundTasks, user_id):
    from app.agents.suite_review import ValidationContext, execution_requirements, suite_hash
    from app.db.repositories import test_case_repository
    from app.executor.workflows import validate_workflow_suite

    obj_id = parse_object_id(session_id, "session")
    doc = await get_collection("sessions").find_one({"_id": obj_id, "user_id": user_id})
    if not doc:
        raise HTTPException(status_code=404, detail="Session not found")
    if doc.get("status") != "waiting_approval" or doc.get("waiting_reason") != "suite_approval" or doc.get("suite_version") != body.suite_version or "suite_write_pending" in doc:
        raise HTTPException(status_code=409, detail="Suite approval is stale or unavailable")
    ids = set(body.test_case_ids)
    if len(ids) != len(body.test_case_ids):
        raise HTTPException(status_code=422, detail="Duplicate test case IDs")
    cases = await test_case_repository.list_by_session(session_id, limit=10000)
    selected = [tc for tc in cases if str(tc.id) in ids]
    if len(selected) != len(ids):
        raise HTTPException(status_code=422, detail="Selected cases do not belong to this suite")
    spec = await spec_repository.get_by_id(doc["spec_id"], user_id)
    validation = ValidationContext.from_session(doc, spec)
    suite = [{**tc.model_dump(exclude={"id"}), "id": str(tc.id)} for tc in selected]
    workflow_errors = validate_workflow_suite(suite)
    if len(json.dumps(suite, default=str).encode()) > 8 * 1024 * 1024:
        raise HTTPException(status_code=422, detail="Selected suite is too large to freeze safely; select fewer cases")
    invalid = {}
    for case in suite:
        errors = validation.validate(case)
        errors.extend(workflow_errors.get(case["id"], []))
        if errors:
            invalid[case["id"]] = errors
    if invalid:
        raise HTTPException(status_code=422, detail={"message": "Selected cases require correction", "cases": invalid})
    from app.generators.constraint_coverage import input_constraint_coverage
    from app.safety.redaction import redact_fixtures

    frozen_hash = suite_hash(suite)
    frozen_constraints = input_constraint_coverage(validation.endpoints, doc.get("plan") or {}, selected, validation)
    fixture_values = tuple((doc.get("path_fixtures") or {}).values())
    for entry in frozen_constraints["entries"]:
        for field in ("endpoint_id", "target", "check_id", "constraint", "intent"):
            entry[field] = redact_fixtures(entry[field], fixture_values)
    frozen_constraints.update(suite_version=body.suite_version, approved_case_ids=sorted(ids), suite_hash=frozen_hash)
    updated = await get_collection("sessions").update_one(
        {"_id": obj_id, "user_id": user_id, "status": "waiting_approval", "waiting_reason": "suite_approval", "suite_version": body.suite_version,
         "suite_write_pending": {"$exists": False}},
        {"$set": {"suite_approved": True, "approved_test_case_ids": sorted(ids), "approved_suite_hash": frozen_hash,
                   "approved_suite_snapshot": [tc.model_dump(by_alias=True) for tc in selected],
                   "approved_constraint_coverage": frozen_constraints,
                   # Frozen with the suite: the requirements execution and reporting rely on.
                   "approved_execution_requirements": execution_requirements(selected),
                   "approved_validation_context": validation.fingerprint(),
                   "waiting_human": False, "waiting_reason": None, "status": "running"}},
    )
    if updated.modified_count != 1:
        raise HTTPException(status_code=409, detail="Suite approval was already processed")
    background_tasks.add_task(PipelineRunner.run, session_id, "execute")
    return {"status": "approved", "count": len(ids)}


@router.post("/{session_id}/provide-auth")
async def provide_auth(
    session_id: str,
    body: AuthProvision,
    user_id: CurrentUserId,
):
    """Store an auth token (encrypted) for mid-run auth prompts."""
    session_obj_id = parse_object_id(session_id, "session")
    doc = await get_collection("sessions").find_one({"_id": session_obj_id, "user_id": user_id})
    if not doc:
        raise HTTPException(status_code=404, detail="Session not found")

    try:
        encrypted = encrypt_value(body.token)
    except Exception as exc:
        logger.error("Session secret encryption failed", error=type(exc).__name__)
        raise HTTPException(status_code=503, detail="Credentials could not be stored securely") from exc

    await get_collection("sessions").update_one(
        {"_id": session_obj_id, "user_id": user_id},
        {"$set": {"auth_token_encrypted": encrypted, "waiting_human": False}},
    )
    return {"status": "ok"}


@router.post("/{session_id}/cancel")
async def cancel_session(session_id: str, user_id: CurrentUserId):
    """Cancel a running session."""
    session_obj_id = parse_object_id(session_id, "session")
    result = await get_collection("sessions").update_one(
        {
            "_id": session_obj_id,
            "user_id": user_id,
            "status": {"$in": ["pending", "ingesting", "planning", "waiting_approval", "running"]},
        },
        {"$set": {"status": "cancelled", "updated_at": datetime.datetime.now(datetime.UTC)}},
    )
    if result.matched_count == 0:
        raise HTTPException(status_code=404, detail="Session not found or not cancellable")
    session = await get_collection("sessions").find_one({"_id": session_obj_id}, {"current_stage": 1})
    stage = (session or {}).get("current_stage")
    if stage:
        await StageTracker(session_id).finish(stage, "cancelled")
    await emit_terminal(session_id, "session_cancelled", "Session cancelled by user")
    return {"status": "cancelled"}


def _state_from_session_doc(session_id: str, doc: dict, user_id: str, **extra) -> SessionState:
    state: SessionState = {
        "session_id": session_id,
        "spec_id": str(doc["spec_id"]),
        "user_id": str(user_id),
        "mode": doc.get("mode", "local"),
        "base_url": doc.get("base_url", ""),
        "categories": doc.get("categories", ["functional", "edge", "malformed", "security"]),
        "intensity": doc.get("intensity", "standard"),
        "owned_host_attestation": doc.get("owned_host_attestation", False),
        "routing": {"provider_profile_id": str(doc["provider_profile_id"])} if doc.get("provider_profile_id") else {},
        "plan": doc.get("plan"),
        "run_id": str(doc["run_id"]) if doc.get("run_id") else None,
        "test_cases": [],
        "results": [],
        "errors": [],
        "interrupts": [],
        "human_input": {"plan_approved": True},
        **extra,
    }
    return state


@router.post("/{session_id}/retry-stage")
async def retry_session_stage(
    session_id: str,
    body: RetryStageRequest,
    background_tasks: BackgroundTasks,
    user_id: CurrentUserId,
):
    session_obj_id = parse_object_id(session_id, "session")
    doc = await get_collection("sessions").find_one({"_id": session_obj_id, "user_id": user_id})
    if not doc:
        raise HTTPException(status_code=404, detail="Session not found")
    if body.stage == "report":
        report_status = ((doc.get("stages") or {}).get("report") or {}).get("status")
        if doc.get("status") not in {"completed_with_errors", "failed", "interrupted"} or report_status != "failed" or not doc.get("run_id"):
            raise HTTPException(status_code=409, detail="Session has no failed report stage to retry")
        update = await get_collection("sessions").update_one(
            {"_id": session_obj_id, "user_id": user_id, "status": doc["status"], "stages.report.status": "failed"},
            {"$set": {"status": "running", "current_stage": "report", "waiting_human": False, "waiting_reason": None, "error": None}, "$unset": {"terminal_event": ""}},
        )
        if update.modified_count != 1:
            raise HTTPException(status_code=409, detail="Session state changed; reload and retry")
        background_tasks.add_task(PipelineRunner.run, session_id, "report")
        return {"status": "resuming", "stage": "report"}
    if doc.get("waiting_reason") != "generation_partial" or doc.get("status") != "waiting_approval":
        raise HTTPException(status_code=409, detail="Session is not waiting on partial generation")
    update = await get_collection("sessions").update_one(
        {"_id": session_obj_id, "user_id": user_id, "status": "waiting_approval", "waiting_reason": "generation_partial"},
        {"$set": {"status": "running", "waiting_human": False, "waiting_reason": None}},
    )
    if not update.modified_count:
        raise HTTPException(status_code=409, detail="Session state changed; reload and retry")
    background_tasks.add_task(
        PipelineRunner.run, session_id, "generate", retry_failed_units=body.only_failed
    )
    return {"status": "resuming", "stage": body.stage}


@router.post("/{session_id}/continue-partial")
async def continue_partial_session(
    session_id: str,
    background_tasks: BackgroundTasks,
    user_id: CurrentUserId,
):
    session_obj_id = parse_object_id(session_id, "session")
    doc = await get_collection("sessions").find_one({"_id": session_obj_id, "user_id": user_id})
    if not doc:
        raise HTTPException(status_code=404, detail="Session not found")
    if doc.get("waiting_reason") != "generation_partial" or doc.get("status") != "waiting_approval":
        raise HTTPException(status_code=409, detail="Session is not waiting on partial generation")
    update = await get_collection("sessions").update_one(
        {"_id": session_obj_id, "user_id": user_id, "status": "waiting_approval", "waiting_reason": "generation_partial"},
        {"$set": {"status": "running", "waiting_human": False, "waiting_reason": None}},
    )
    if not update.modified_count:
        raise HTTPException(status_code=409, detail="Session state changed; reload and continue")
    background_tasks.add_task(PipelineRunner.run, session_id, "generate", continue_partial=True)
    return {"status": "resuming", "stage": "execute"}


@router.post("/{session_id}/retry-generation")
async def retry_generation(
    session_id: str,
    body: RetryGenerationRequest,
    background_tasks: BackgroundTasks,
    user_id: CurrentUserId,
):
    """Targeted generation recovery without discarding previously validated cases."""
    session_obj_id = parse_object_id(session_id, "session")
    doc = await get_collection("sessions").find_one({"_id": session_obj_id, "user_id": user_id})
    if not doc:
        raise HTTPException(status_code=404, detail="Session not found")
    if doc.get("suite_approved") or doc.get("run_id"):
        raise HTTPException(status_code=409, detail="Suite is already frozen or executing")
    if doc.get("status") != "waiting_approval" or doc.get("waiting_reason") not in {"generation_partial", "suite_approval"}:
        raise HTTPException(status_code=409, detail="Session is not in a retryable generation review state")
    if body.mode == "endpoint" and not body.endpoint_id:
        raise HTTPException(status_code=422, detail="endpoint_id is required when mode is 'endpoint'")
    if body.mode == "missing_checks" and not body.check_ids:
        raise HTTPException(status_code=422, detail="check_ids is required when mode is 'missing_checks'")

    updates = {"status": "running", "waiting_human": False, "waiting_reason": None,
               "updated_at": datetime.datetime.now(datetime.UTC)}
    if body.mode == "deterministic_fallback":
        updates["force_deterministic"] = True
    res = await get_collection("sessions").update_one(
        {"_id": session_obj_id, "user_id": user_id, "status": "waiting_approval",
         "waiting_reason": {"$in": ["generation_partial", "suite_approval"]}},
        {"$set": updates},
    )
    if res.modified_count != 1:
        raise HTTPException(status_code=409, detail="Session state changed; reload and retry")

    overrides: dict = {"force_regenerate": body.bypass_cache}
    if body.mode == "failed_categories":
        overrides["only_failed"] = True
        if body.categories:
            overrides["regeneration_categories"] = body.categories
    elif body.mode == "endpoint":
        overrides["selected_endpoint_id"] = body.endpoint_id
        if body.categories:
            overrides["regeneration_categories"] = body.categories
    elif body.mode == "missing_checks":
        overrides["regeneration_checks"] = body.check_ids
        if body.endpoint_id:
            overrides["selected_endpoint_id"] = body.endpoint_id
    elif body.mode == "deterministic_fallback":
        overrides["force_deterministic"] = True
        overrides["only_failed"] = True

    background_tasks.add_task(PipelineRunner.run, session_id, "generate", **overrides)
    return {"status": "retrying", "mode": body.mode, "session_id": session_id}


@router.post("/{session_id}/configure-prerequisites")
async def configure_prerequisites(
    session_id: str,
    body: PrerequisitesUpdateRequest,
    background_tasks: BackgroundTasks,
    user_id: CurrentUserId,
):
    """Update session fixtures or encrypted credentials inside an active recoverable session."""
    session_obj_id = parse_object_id(session_id, "session")
    doc = await get_collection("sessions").find_one({"_id": session_obj_id, "user_id": user_id})
    if not doc:
        raise HTTPException(status_code=404, detail="Session not found")
    if doc.get("suite_approved") or doc.get("run_id"):
        raise HTTPException(status_code=409, detail="Cannot modify prerequisites after suite approval")

    updates: dict = {"updated_at": datetime.datetime.now(datetime.UTC)}
    if body.path_fixtures is not None:
        merged_fixtures = {**(doc.get("path_fixtures") or {}), **body.path_fixtures}
        updates["path_fixtures"] = merged_fixtures
    if body.auth_type and body.auth_token:
        updates["auth_type"] = body.auth_type
        updates["auth_token_encrypted"] = encrypt_value(body.auth_token)
    if body.secondary_auth_type and body.secondary_auth_token:
        updates["secondary_auth_type"] = body.secondary_auth_type
        updates["secondary_auth_token_encrypted"] = encrypt_value(body.secondary_auth_token)

    if body.retry_missing:
        if doc.get("status") != "waiting_approval" or doc.get("waiting_reason") not in {"generation_partial", "suite_approval"}:
            raise HTTPException(status_code=409, detail="Session is not waiting on generation review for retry")
        updates.update({"status": "running", "waiting_human": False, "waiting_reason": None})

    await get_collection("sessions").update_one({"_id": session_obj_id, "user_id": user_id}, {"$set": updates})
    if body.retry_missing:
        background_tasks.add_task(PipelineRunner.run, session_id, "generate", force_regenerate=True)
    return {"status": "retrying" if body.retry_missing else "updated", "session_id": session_id}
