"""
Agentic pipeline orchestrator.

Ingest → Plan → [interrupt: approve_plan] → (generate + execute) → Triage → Report

The persisted session worker uses this workflow for session assessments.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import structlog
from bson import ObjectId

from app.agents.events import AgentEvent, publish
from app.agents.state import SessionState
from app.agents.stages import CancelToken, StageTracker, emit_terminal
from app.generators.policy import coverage_decision, summarize_units

logger = structlog.get_logger()
_PREFLIGHT_ERROR_CODES = frozenset({
    "invalid_credentials", "invalid_model", "config_error", "rate_limit", "timeout", "network_error",
    "server_error", "unknown_error", "unsupported_response_format", "truncated", "empty_response",
    "invalid_output", "invalid_request", "all_providers_failed", "max_retries_exceeded",
    "budget_exhausted", "budget_unavailable",
})


async def _cancel_unstarted_run(run_id: ObjectId) -> None:
    from app.db.repositories import run_repository

    await run_repository.collection.update_one(
        {"_id": run_id, "status": "pending"},
        {"$set": {"status": "cancelled", "completed_at": datetime.now(UTC)}},
    )


async def _attach_created_run(session_id: str, run_id: ObjectId) -> bool:
    """Attach a new run only while its owning session is still running."""
    from app.db.mongo import get_collection

    result = await get_collection("sessions").update_one(
        {"_id": ObjectId(session_id), "status": "running", "run_id": None},
        {"$set": {"run_id": str(run_id)}},
    )
    if not result.matched_count:
        await _cancel_unstarted_run(run_id)
        return False
    return True


async def provider_call_metrics(session_id: str, stage: str) -> dict:
    """Lifetime session-and-stage telemetry, including retries and regeneration."""
    from app.ai.metrics import provider_call_metrics_for_scope
    return await provider_call_metrics_for_scope({"session_id": session_id}, stage, "session_ledger")


async def _assessment_context(session_id: str, spec_id: str, user_id: str, state: SessionState, settings):
    """Build the shared context once after plan approval and persist its references."""
    from app.assessment.context import build_assessment_context
    from app.db.mongo import get_collection
    from app.db.repositories import spec_repository

    session = await get_collection("sessions").find_one({"_id": ObjectId(session_id)})
    spec = await spec_repository.get_by_id(ObjectId(spec_id), ObjectId(user_id))
    if not session or not spec or not spec.parsed_spec:
        return None
    knowledge_version = None
    if settings.rag_enabled:
        try:
            from app.rag.service import get_rag_service
            knowledge_version = await get_rag_service().knowledge_version()
        except Exception as exc:
            logger.warning("Knowledge version unavailable", error_type=type(exc).__name__)
    context = build_assessment_context(session, spec, user_id=user_id, plan=state.get("plan") or session.get("plan"),
                                       knowledge_version=knowledge_version, settings=settings)
    context.retrieved_context = (session.get("plan") or {}).get("knowledge") or {}
    if settings.rag_enabled and settings.rag_spec_context_enabled:
        from app.rag.service import get_rag_service
        try:
            await get_rag_service().ensure_specification_indexed(
                user_id=user_id, spec_id=spec_id, spec_hash=context.specification_hash, parsed_spec=spec.parsed_spec)
        except Exception as exc:  # specification context is optional
            logger.warning("Specification context unavailable", error_type=type(exc).__name__)
    await get_collection("sessions").update_one({"_id": ObjectId(session_id)},
                                                {"$set": {"assessment_context": context.persistable()}})
    return context


async def _finish_reporting(state: SessionState, tracker: StageTracker, *, start_at: str = "triage") -> SessionState:
    """Run only the requested post-execution stages using persisted evidence."""
    from app.agents.reporter import ReporterAgent
    from app.agents.triage import TriageAgent
    from app.db.mongo import get_collection
    from app.db.repositories import run_repository

    session_id, user_id, run_id = state.get("session_id", ""), state.get("user_id", ""), state.get("run_id", "")
    if not run_id:
        raise RuntimeError("A completed run is required to generate a report")
    run = await run_repository.get_by_id(ObjectId(run_id), ObjectId(user_id))
    if not run or run.status not in {"completed", "completed_with_errors"}:
        raise RuntimeError("The persisted run is not reportable")
    stages = [("triage", TriageAgent()), ("report", ReporterAgent())]
    if start_at == "report":
        stages = stages[1:]
    for stage_name, agent in stages:
        await tracker.start(stage_name)
        errors_before = len(state.get("errors", []))
        state = await agent.run(state)
        new_errors = state.get("errors", [])[errors_before:]
        await tracker.finish(stage_name, "failed" if new_errors else "completed", "; ".join(new_errors) if new_errors else None)

    session = await get_collection("sessions").find_one({"_id": ObjectId(session_id)}, {"stages": 1})
    stage_statuses = [(item or {}).get("status") for item in (session or {}).get("stages", {}).values()]
    final_status = "completed_with_errors" if run.status == "completed_with_errors" or any(status in {"failed", "completed_with_errors"} for status in stage_statuses) else "completed"
    session_update = await get_collection("sessions").update_one(
        {"_id": ObjectId(session_id), "status": "running"}, {"$set": {"status": final_status}}
    )
    if session_update.modified_count != 1:
        raise RuntimeError("Session was cancelled before completion")
    await publish(AgentEvent(session_id=session_id, agent="reporter", step="session_done", status=final_status,
                             message="Session completed with errors" if final_status == "completed_with_errors" else "Session completed successfully",
                             data={"run_id": run_id}))
    return state


async def run_agentic_pipeline(state: SessionState) -> SessionState:
    """
    Start the agentic pipeline.
    Phase 1: Ingest + Plan. After plan approval the session resumes via resume_after_plan_approval().
    """
    from app.agents.ingest import IngestAgent
    from app.agents.planner import PlannerAgent
    from app.db.mongo import get_collection

    session_id = state.get("session_id", "")
    tracker = StageTracker(session_id)
    try:
        await tracker.start("ingest")
        state = await IngestAgent().run(state)
        if state.get("errors"):
            err_msg = "; ".join(state["errors"])
            await tracker.finish("ingest", "failed", err_msg)
            await emit_terminal(session_id, "session_error", f"Pipeline error: {err_msg}", error=err_msg)
            return state

        await tracker.finish("ingest", "completed")
        await tracker.start("plan")
        state = await PlannerAgent().run(state)
        if state.get("errors"):
            err_msg = "; ".join(state["errors"])
            await tracker.finish("plan", "failed", err_msg)
            await emit_terminal(session_id, "session_error", f"Pipeline error: {err_msg}", error=err_msg)
            return state

        # Probe only the active route; an optional fallback is relevant only if
        # the primary is unavailable. Disabled AI performs no provider checks.
        from app.ai import create_orchestrator
        from app.config import get_settings
        settings = get_settings()
        ai = create_orchestrator(session_id=session_id)
        provider_health = {}
        try:
            for provider_index, provider in enumerate(ai.providers):
                try:
                    response = await ai.probe_provider(provider_index, stage="preflight")
                    ok = True
                    check = {"ok": True, "model": response.model, "latency_ms": response.latency_ms}
                except Exception as exc:
                    ok = False
                    code = getattr(exc, "code", "unavailable")
                    check = {"ok": False, "model": provider.default_model,
                             "error_code": code if isinstance(code, str) and code in _PREFLIGHT_ERROR_CODES else "unavailable"}
                provider_health[provider.name.value] = check
                if ok:
                    break
        finally:
            await ai.close()
        state["provider_health"] = provider_health
        if settings.ai_enabled and not any(item.get("ok") for item in provider_health.values()) and settings.ai_failure_policy == "fail":
            failures = [
                f"{name}: {item.get('error_code', 'unavailable')}"
                for name, item in provider_health.items()
                if not item.get("ok")
            ]
            updated = await get_collection("sessions").update_one(
                {"_id": ObjectId(session_id), "status": "running"},
                {"$set": {"provider_health": provider_health}},
            )
            if updated.matched_count:
                error = "; ".join(failures)
                await tracker.finish("plan", "failed", error)
                await emit_terminal(session_id, "session_error", "Provider preflight failed: " + error, error=error)
            else:
                await tracker.close()
            return state

        # Update session with plan and waiting_human=True
        await tracker.wait(
            "plan",
            {
                "plan": state.get("plan"),
                "provider_health": provider_health,
                "waiting_reason": "plan_approval",
            },
        )
        return state

    except Exception as e:
        logger.exception("Agentic pipeline failed in ingest/plan phase", error=type(e).__name__)
        state.setdefault("errors", []).append(str(e))
        session = await get_collection("sessions").find_one({"_id": ObjectId(session_id)}, {"current_stage": 1})
        stage = (session or {}).get("current_stage", "ingest")
        await tracker.finish(stage, "failed", str(e))
        await emit_terminal(session_id, "session_error", f"Pipeline error: {e}", error=str(e))
        return state


async def resume_after_plan_approval(state: SessionState) -> SessionState:
    """
    Resume the pipeline after the user has approved (or edited) the plan.
    Runs: Generate -> Execute -> Triage -> Report.
    """
    from app.api.schemas.runs import RunConfigSchema
    from app.db.models import RunConfig, TestRunCreate
    from app.db.mongo import get_collection
    from app.db.repositories import run_repository, test_case_repository
    from app.executor.runner import RunOrchestrator
    from app.generators.orchestrator import GenerationOrchestrator

    session_id = state.get("session_id", "")
    spec_id = state.get("spec_id", "")
    user_id = state.get("user_id", "")
    mode = state.get("mode", "local")
    tracker = StageTracker(session_id)

    try:
        if state.get("resume_from_stage") in {"triage", "report"}:
            return await _finish_reporting(state, tracker, start_at=state["resume_from_stage"])
        # Generation is idempotent through the generation cache/upsert layer. Always
        # invoke it for the requested units so a partially completed prior run can
        # fill missing endpoint/category coverage.
        categories = state.get("categories") or ["functional", "edge", "malformed", "security"]

        await publish(
                AgentEvent(
                    session_id=session_id,
                    agent="generator",
                    step="generate",
                    status="started",
                    message=f"Generating test cases for {len(categories)} categories...",
                )
        )
        await tracker.start("generate")
        gen = GenerationOrchestrator(session_id=session_id)
        gen._session_mode = mode
        gen._session_intensity = state.get("intensity", "standard")

        async def report_generation(category: str, status: str, message: str, metrics: dict | None = None) -> None:
            metrics = metrics or {}
            if "done" in metrics:
                await tracker.progress("generate", metrics["done"], metrics.get("failed", 0), metrics.get("total", 0))
            if metrics.get("publish") or message.startswith(("Generated", "Unit failed", "Saved")):
                await publish(
                    AgentEvent(
                        session_id=session_id,
                        agent="generator",
                        step="generate",
                        status="failed" if message.startswith("Unit failed") else "progress",
                        message=message,
                        tokens=metrics.get("tokens") or 0,
                        latency_ms=metrics.get("latency_ms", 0),
                        provider=metrics.get("provider"),
                        model=metrics.get("model"),
                    )
                )

        try:
            if state.get("continue_partial") or state.get("suite_approved"):
                from app.db.repositories import generation_unit_repository

                prior_units = await generation_unit_repository.list_for_session(session_id)
                generation_result = {
                    **summarize_units(prior_units),
                    "root_cause": None,
                }
            else:
                context = await _assessment_context(session_id, spec_id, user_id, state, gen.settings)
                generation_result = await gen.generate_for_spec(
                    spec_id=spec_id,
                    user_id=user_id,
                    categories=categories,
                    progress_callback=report_generation,
                    plan=state.get("plan"),
                    session_id=session_id,
                    only_failed=state.get("retry_failed_units", False),
                    cancel_token=CancelToken(session_id),
                    context=context,
                    force_regenerate=bool(state.get("force_regenerate")),
                    selected_endpoint_id=state.get("selected_endpoint_id"),
                    regeneration_category=state.get("regeneration_category"),
                    regeneration_categories=state.get("regeneration_categories"),
                    regeneration_checks=state.get("regeneration_checks"),
                    force_deterministic=bool(state.get("force_deterministic")),
                )
                if generation_result.get("metrics") is not None:
                    generation_result["metrics"].update(await provider_call_metrics(session_id, "generation"))
                if state.get("selected_endpoint_id"):
                    await get_collection("sessions").update_one(
                        {"_id": ObjectId(session_id), "suite_regeneration.status": "pending"},
                        {"$set": {"suite_regeneration.status": "completed"}})
                await get_collection("sessions").update_one(
                    {"_id": ObjectId(session_id)},
                    {"$set": {"generation_metrics": generation_result.get("metrics"),
                              "generation_strategy": generation_result.get("strategy")}})
        finally:
            await gen.close()
        tc_count = len(await test_case_repository.list_by_session(session_id))
        decision = coverage_decision(
            generation_result["total"], generation_result["done"], generation_result["failed"],
            gen.settings.min_generation_coverage,
        )
        if decision.status == "failed" and not state.get("suite_approved") and not (state.get("continue_partial") and tc_count):
            if gen.settings.ai_failure_policy == "deterministic" and tc_count:
                await tracker.wait("generate", {"waiting_reason": "generation_partial", "waiting_human": True})
                return state
            root_cause = generation_result.get("root_cause") or "All planned generation units failed"
            await tracker.finish("generate", "failed", root_cause)
            await emit_terminal(session_id, "session_error", root_cause, error=root_cause)
            return state
        if decision.status == "waiting" and not state.get("continue_partial") and not state.get("suite_approved"):
            await tracker.wait(
                "generate",
                {"waiting_reason": "generation_partial", "waiting_human": True},
            )
            return state
        generation_status = "completed_with_errors" if generation_result["failed"] else "completed"
        await tracker.finish("generate", generation_status)
        await publish(
                AgentEvent(
                    session_id=session_id,
                    agent="generator",
                    step="generate",
                    status=generation_status,
                    message=(
                        f"Generated {tc_count} test cases; {generation_result['failed']} generation units failed"
                        if generation_result.get("failed")
                        else f"Generated {tc_count} test cases"
                    ),
                )
        )

        scoped_cases = await test_case_repository.list_by_session(session_id, limit=10000)
        scoped_cases = [tc for tc in scoped_cases if tc.category in categories]
        session_doc = await get_collection("sessions").find_one({"_id": ObjectId(session_id)})
        if not session_doc or not session_doc.get("suite_approved"):
            await tracker.wait("generate", {"waiting_reason": "suite_approval", "suite_approved": False})
            return state

        from app.agents.suite_review import ValidationContext, suite_hash
        from app.db.repositories import spec_repository
        from app.executor.workflows import validate_workflow_suite
        spec = await spec_repository.get_by_id(ObjectId(spec_id), ObjectId(user_id))
        approved_ids = set(session_doc.get("approved_test_case_ids") or [])
        selected = [tc for tc in scoped_cases if str(tc.id) in approved_ids]
        suite = [{**tc.model_dump(exclude={"id"}), "id": str(tc.id)} for tc in selected]
        if not approved_ids or len(selected) != len(approved_ids) or suite_hash(suite) != session_doc.get("approved_suite_hash"):
            raise RuntimeError("Approved test suite changed; create a new approval before execution")
        # The same shared validation context used at generation and approval.
        validation = ValidationContext.from_session(session_doc, spec)
        if validate_workflow_suite(suite) or any(validation.validate(case) for case in suite):
            raise RuntimeError("An approved test is no longer eligible for execution")
        test_case_ids = sorted(approved_ids)

        # Create test run if not present
        created_run_id = None
        if not state.get("run_id"):
            run_config = RunConfigSchema(
                categories=categories,
                base_url_override=state.get("base_url") or None,
                mode=mode,
                intensity=state.get("intensity", "standard"),
                owned_host_attestation=state.get("owned_host_attestation", False),
                routing=state.get("routing") or None,
                auth_secret_ref=session_id,
                test_case_ids=test_case_ids,
                session_id=session_id,
            )
            req = TestRunCreate(
                spec_id=spec_id,
                name=f"Session {session_id[:8]} Run",
                config=RunConfig.model_validate(run_config.model_dump()),
                approved_constraint_coverage=session_doc.get("approved_constraint_coverage"),
            )
            run = await run_repository.create(req, ObjectId(user_id))
            created_run_id = run.id
            if not await _attach_created_run(session_id, run.id):
                return state
            state["run_id"] = str(run.id)

        # Execute run
        try:
            await tracker.start("execute")
        except asyncio.CancelledError:
            if created_run_id:
                await _cancel_unstarted_run(created_run_id)
            raise
        await publish(
            AgentEvent(
                session_id=session_id,
                agent="executor",
                step="execute",
                status="started",
                message="Executing test suite...",
            )
        )

        async def report_execution(done: int, total: int, counts: dict) -> None:
            # Assertion failures are findings, not stage failures; only transport
            # errors and blocked requests count against the stage.
            await tracker.progress("execute", done, counts.get("errors", 0) + counts.get("blocked", 0), total)

        orchestrator = RunOrchestrator()
        await orchestrator.execute_run(state["run_id"], user_id, cancel_token=CancelToken(session_id), progress_callback=report_execution)
        run = await run_repository.get_by_id(ObjectId(state["run_id"]), ObjectId(user_id))
        if not run or run.status in ("failed", "cancelled"):
            raise RuntimeError("Test execution did not complete successfully")
        final_status = "completed_with_errors" if run.status == "completed_with_errors" else "completed"
        summary = run.summary
        await tracker.progress("execute", summary.total, summary.errors + summary.blocked, summary.total)
        await tracker.finish("execute", final_status)
        await publish(
            AgentEvent(
                session_id=session_id,
                agent="executor",
                step="execute",
                status="completed_with_errors" if final_status == "completed_with_errors" else "completed",
                message="Test execution finished",
            )
        )

        return await _finish_reporting(state, tracker)

    except Exception as e:
        logger.exception("Pipeline resume failed", error=str(e))
        state.setdefault("errors", []).append(str(e))
        current = await get_collection("sessions").find_one({"_id": ObjectId(session_id)}, {"status": 1})
        if current and current.get("status") == "cancelled":
            return state
        # Don't leave the in-flight stage showing "running" on a failed session.
        try:
            doc = await get_collection("sessions").find_one(
                {"_id": ObjectId(session_id)}, {"current_stage": 1, "stages": 1}
            )
            stage_name = (doc or {}).get("current_stage")
            if stage_name and (doc or {}).get("stages", {}).get(stage_name, {}).get("status") == "running":
                await tracker.finish(stage_name, "failed", str(e))
        except Exception:
            logger.exception("Unable to mark failed stage")
        await get_collection("sessions").update_one(
            {"_id": ObjectId(session_id), "status": {"$in": ["pending", "running", "waiting_approval"]}},
            {"$set": {"status": "failed", "error": str(e)}},
        )
        await publish(
            AgentEvent(
                session_id=session_id,
                agent="orchestrator",
                step="session_error",
                status="failed",
                message=f"Pipeline error: {e}",
            )
        )
        return state
