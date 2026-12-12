"""Mongo-backed entry point for starting and resuming session pipelines."""

from __future__ import annotations

import asyncio
import hashlib
import json
from datetime import UTC, datetime, timedelta

import structlog
from bson import ObjectId

from app.db.mongo import get_collection

logger = structlog.get_logger()
_session_locks: dict[str, asyncio.Lock] = {}


async def _terminate_worker(session_id: str, status: str, reason: str) -> bool:
    """Make abnormal worker exits visible without overwriting cancellation."""
    from app.agents.events import AgentEvent, publish
    from app.agents.stages import STAGE_IDS

    collection = get_collection("sessions")
    obj_id = ObjectId(session_id)
    doc = await collection.find_one({"_id": obj_id}, {"current_stage": 1})
    if not doc:
        return False
    stage = doc.get("current_stage")
    now = datetime.now(UTC)
    event = "session_interrupted" if status == "interrupted" else "session_error"
    fields = {"status": status, "error": reason, "updated_at": now, "terminal_event": event}
    if stage in STAGE_IDS:
        fields.update({f"stages.{stage}.status": status, f"stages.{stage}.finished_at": now,
                       f"stages.{stage}.error": reason})
    updated = await collection.update_one(
        {"_id": obj_id, "status": {"$in": ["pending", "running"]},
         "current_stage": stage, "terminal_event": {"$exists": False}},
        {"$set": fields},
    )
    if not updated.modified_count:
        return False
    await publish(AgentEvent(session_id=session_id, agent="pipeline", step=event, status=status, message=reason))
    return True


async def upgrade_snapshot(doc: dict, stored, current: dict) -> bool:
    """Adopt a newer snapshot only when it *adds* settings and every recorded value is unchanged.

    Sessions created by an earlier release lack the V2.2 generation fields. If nothing they
    recorded (provider, model, budgets, retrieval settings) differs, they can continue under
    the current configuration; any changed value still interrupts the session.
    """
    if not isinstance(stored, dict) or not stored or not set(stored) < set(current):
        return False
    if any(current.get(key) != value for key, value in stored.items()):
        return False
    updated = await get_collection("sessions").update_one(
        {"_id": doc["_id"], "ai_config_snapshot": stored},
        {"$set": {"ai_config_snapshot": current, "snapshot_upgraded_from": sorted(stored)}})
    return updated.modified_count == 1


class PipelineRunner:
    _gate: asyncio.Semaphore | None = None
    _gate_loop: asyncio.AbstractEventLoop | None = None
    _gate_limit: int | None = None

    @classmethod
    def _admission_gate(cls) -> asyncio.Semaphore:
        """Bound simultaneous workers in the supported single-process deployment."""
        from app.config import get_settings

        loop = asyncio.get_running_loop()
        limit = getattr(get_settings(), "max_active_sessions", 1)
        if cls._gate is None or cls._gate_loop is not loop or cls._gate_limit != limit:
            cls._gate = asyncio.Semaphore(limit)
            cls._gate_loop = loop
            cls._gate_limit = limit
        return cls._gate

    @classmethod
    async def run(cls, session_id: str, from_stage: str | None = None, **overrides) -> None:
        lock = _session_locks.setdefault(session_id, asyncio.Lock())
        await lock.acquire()
        gate = None
        admitted = False
        try:
            gate = cls._admission_gate()
            await gate.acquire()
            admitted = True
            doc = await get_collection("sessions").find_one({"_id": ObjectId(session_id)})
            if not doc or doc.get("status") in {"completed", "completed_with_errors", "failed", "cancelled", "interrupted"}:
                return
            from app.config import get_settings
            current_snapshot = get_settings().ai_snapshot()
            stored = doc.get("ai_config_snapshot")
            if stored != current_snapshot:
                if not await upgrade_snapshot(doc, stored, current_snapshot):
                    await _terminate_worker(session_id, "interrupted", "AI configuration changed or no snapshot exists; create a new session")
                    return
            from app.db.repositories import spec_repository
            spec = await spec_repository.get_by_id(doc["spec_id"], doc["user_id"])
            current_hash = hashlib.sha256(json.dumps(spec.parsed_spec, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest() if spec and spec.parsed_spec else None
            if not current_hash or current_hash != doc.get("specification_hash"):
                await _terminate_worker(session_id, "interrupted", "Specification changed or is unavailable; create a new session")
                return
            state = {
                "session_id": session_id,
                "spec_id": str(doc["spec_id"]),
                "user_id": str(doc["user_id"]),
                "mode": getattr(doc.get("mode", "local"), "value", doc.get("mode", "local")),
                "base_url": doc.get("base_url", ""),
                "categories": doc.get("categories", ["functional", "edge", "malformed", "security"]),
                "testing_strategy": doc.get("testing_strategy", "hybrid"),
                "intensity": doc.get("intensity", "standard"),
                "owned_host_attestation": doc.get("owned_host_attestation", False),
                "force_deterministic": bool(doc.get("force_deterministic", False)),
                "routing": {"provider_profile_id": str(doc["provider_profile_id"])} if doc.get("provider_profile_id") else {},
                "plan": doc.get("plan"),
                "run_id": str(doc["run_id"]) if doc.get("run_id") else None,
                "suite_approved": bool(doc.get("suite_approved")),
                "test_cases": [],
                "results": [],
                "errors": [],
                "interrupts": [],
                "human_input": {"plan_approved": bool(doc.get("plan_approved"))},
            }
            regeneration = doc.get("suite_regeneration") or {}
            if regeneration.get("status") == "pending" and not doc.get("run_id"):
                state.update({"selected_endpoint_id": regeneration.get("endpoint_id"),
                              "regeneration_category": regeneration.get("category"),
                              "force_regenerate": bool(regeneration.get("bypass_cache", True))})
            if from_stage and from_stage != "ingest":
                state["resume_from_stage"] = from_stage
            elif not from_stage and doc.get("current_stage") and doc.get("current_stage") != "ingest":
                state["resume_from_stage"] = doc["current_stage"]
            state.update(overrides)

            if doc.get("status") == "waiting_approval":
                return
            if not doc.get("plan_approved") and state.get("resume_from_stage") in {"plan", "generate", "execute", "triage", "report"}:
                state.pop("resume_from_stage", None)
            if state.get("resume_from_stage"):
                from app.agents.graph import resume_after_plan_approval

                await resume_after_plan_approval(state)
            else:
                from app.agents.graph import run_agentic_pipeline

                await run_agentic_pipeline(state)
        except Exception as exc:
            logger.error("Pipeline worker crashed", session_id=session_id, error_type=type(exc).__name__)
            await _terminate_worker(session_id, "failed", "Pipeline worker crashed")
        finally:
            if admitted:
                gate.release()
            lock.release()


async def startup_recovery_candidates() -> list[ObjectId]:
    """Capture only sessions that existed before this process began work."""
    from app.config import get_settings

    if not get_settings().resume_sessions_on_startup:
        return []
    cursor = get_collection("sessions").find({"status": {"$in": ["pending", "running"]}}, {"_id": 1})
    return [item["_id"] async for item in cursor]


async def recover_stale_sessions(candidate_ids: list[ObjectId] | None = None) -> int:
    """Recover pre-existing pending or stale sessions without replaying execution.

    The supported deployment is a single backend worker. Heartbeat compare and
    swap prevents a second recovery sweep from claiming a refreshed session.
    """
    from app.config import get_settings

    settings = get_settings()
    if not settings.resume_sessions_on_startup:
        return 0
    cutoff = datetime.now(UTC) - timedelta(seconds=60)
    if candidate_ids is not None and not candidate_ids:
        return 0
    query = {"$or": [
        {"status": "pending"},
        {"status": "running", "$or": [{"heartbeat_at": {"$lt": cutoff}}, {"heartbeat_at": None}]},
    ]}
    if candidate_ids is not None:
        query["_id"] = {"$in": candidate_ids}
    cursor = get_collection("sessions").find(query, {"_id": 1, "current_stage": 1, "status": 1, "heartbeat_at": 1, "run_id": 1, "user_id": 1})
    stale = await cursor.to_list(length=None)
    recovered = 0
    for session in stale:
        session_id = str(session["_id"])
        lock = _session_locks.get(session_id)
        if lock and lock.locked():
            continue
        stage = session.get("current_stage")
        observed_heartbeat = session.get("heartbeat_at")
        condition = {"_id": session["_id"], "status": session["status"],
                     "current_stage": stage, "heartbeat_at": observed_heartbeat}
        if stage == "execute":
            reason = "Execution was interrupted; request outcomes may be unknown. Create a new reviewed session."
            now = datetime.now(UTC)
            result = await get_collection("sessions").update_one(
                condition,
                {"$set": {"status": "interrupted", "error": reason, "terminal_event": "session_interrupted", "updated_at": now,
                          "stages.execute.status": "interrupted", "stages.execute.finished_at": now, "stages.execute.error": reason}},
            )
            if result.modified_count:
                from app.agents.events import AgentEvent, publish
                run_id = session.get("run_id")
                if run_id and ObjectId.is_valid(run_id) and session.get("user_id"):
                    try:
                        from app.db.repositories import result_repository
                        # Journaled reservations without an outcome stay visible as unknowns, never replayed.
                        await result_repository.mark_unfinished(ObjectId(run_id))
                    except Exception:
                        logger.exception("Unable to mark unfinished attempts", session_id=session_id)
                    try:
                        await get_collection("test_runs").update_one(
                            {"_id": ObjectId(run_id), "user_id": session["user_id"], "config.session_id": session_id,
                             "status": {"$in": ["pending", "running", "cancelling"]}},
                            {"$set": {"status": "interrupted", "completed_at": now, "updated_at": now}},
                        )
                    except Exception:
                        logger.exception("Unable to mark interrupted run", session_id=session_id)
                await publish(AgentEvent(session_id=session_id, agent="pipeline", step="session_interrupted",
                                         status="interrupted", message=reason))
            recovered += result.modified_count
            continue
        claimed = await get_collection("sessions").update_one(
            condition, {"$set": {"status": "running", "heartbeat_at": datetime.now(UTC)}}
        )
        if not claimed.modified_count:
            continue
        if stage == "generate":
            await get_collection("generation_units").update_many(
                {"session_id": session_id, "status": "running"},
                {"$set": {"status": "pending", "error_code": None, "error": None}},
            )
        asyncio.create_task(PipelineRunner.run(session_id, from_stage=stage))
        recovered += 1
    return recovered


async def recover_after_heartbeat_timeout(candidate_ids: list[ObjectId]) -> None:
    """Recheck startup sessions whose last heartbeat was still fresh at startup."""
    await asyncio.sleep(65)
    try:
        await recover_stale_sessions(candidate_ids)
    except Exception:
        logger.exception("Delayed session recovery failed")
