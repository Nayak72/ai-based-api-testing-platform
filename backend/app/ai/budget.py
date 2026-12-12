"""Durable, conservative AI request accounting for one assessment session.

Provider tokenizers are not standardized. Each in-flight request reserves a
conservative allowance based on UTF-8 input bytes, configured output tokens,
and a fixed framing allowance. This is a reservation, not measured usage.
When provider usage is unavailable or a request ends ambiguously, the allowance
stays reserved and telemetry records usage as unknown. Actual usage reported by
the provider replaces the reservation. If a provider exceeds the reservation,
the actual total is still recorded and further calls are stopped.
"""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime

from bson import ObjectId
from pymongo import ReturnDocument

# Single-process per-session admission/reconciliation locks.
_SESSION_LOCKS: dict[str, asyncio.Lock] = {}


def _session_lock(session_id: str) -> asyncio.Lock:
    lock = _SESSION_LOCKS.get(session_id)
    if lock is None:
        lock = asyncio.Lock()
        _SESSION_LOCKS[session_id] = lock
    return lock


class BudgetError(Exception):
    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(message)


def token_reservation(request) -> int:
    """Bound request admission without representing estimates as provider usage."""
    input_bytes = len(request.prompt.encode("utf-8")) + len((request.system_prompt or "").encode("utf-8"))
    if request.max_tokens < 1:
        raise BudgetError("invalid_request", "AI output token limit must be positive")
    return input_bytes + request.max_tokens + 1024


class SessionAIBudget:
    def __init__(
        self,
        session_id: str,
        max_calls: int,
        max_tokens: int,
        snapshot: dict | None = None,
        *,
        triage_max_calls: int | None = None,
        triage_max_tokens: int | None = None,
        generation_max_calls: int | None = None,
        generation_max_tokens: int | None = None,
        analysis_max_calls: int | None = None,
        analysis_max_tokens: int | None = None,
        repair_max_calls: int | None = None,
        repair_max_tokens: int | None = None,
    ):
        try:
            self.session_id = ObjectId(session_id)
        except Exception as exc:
            raise BudgetError("budget_unavailable", "Invalid session ID for AI accounting") from exc
        self.max_calls = max_calls
        self.max_tokens = max_tokens
        self.snapshot = snapshot
        self.triage_max_calls = triage_max_calls
        self.triage_max_tokens = triage_max_tokens
        self.generation_max_calls = generation_max_calls
        self.generation_max_tokens = generation_max_tokens
        self.analysis_max_calls = analysis_max_calls
        self.analysis_max_tokens = analysis_max_tokens
        self.repair_max_calls = repair_max_calls
        self.repair_max_tokens = repair_max_tokens

    @property
    def sessions(self):
        from app.db.mongo import get_collection
        return get_collection("sessions")

    @property
    def calls(self):
        from app.db.mongo import get_collection
        return get_collection("ai_calls")

    async def stage_usage(self, stage: str) -> tuple[int, int]:
        """Return cumulative (calls, conservative_tokens) for a single AI stage."""
        cursor = self.calls.find(
            {"session_id": str(self.session_id), "stage": stage},
            {"status": 1, "tokens_used": 1, "token_reservation": 1},
        )
        docs = await cursor.to_list(length=10000)
        calls = len(docs)
        tokens = 0
        for doc in docs:
            used = doc.get("tokens_used")
            if isinstance(used, int) and not isinstance(used, bool) and used >= 0:
                tokens += used
            else:
                reserve_val = doc.get("token_reservation")
                if isinstance(reserve_val, int) and not isinstance(reserve_val, bool) and reserve_val > 0:
                    tokens += reserve_val
        return calls, tokens

    async def triage_usage(self) -> tuple[int, int]:
        """Return cumulative (calls, conservative_tokens) for analysis triage from ai_calls."""
        return await self.stage_usage("analysis")

    async def start_attempt(self, request, *, requested_provider: str, requested_model: str,
                            provider: str, model: str, retry_count: int, fallback: bool) -> tuple[ObjectId, int]:
        reserve = token_reservation(request)
        counters = {
            "$add": [
                {"$ifNull": ["$ai_usage.actual_tokens", 0]},
                {"$ifNull": ["$ai_usage.reserved_tokens", 0]},
                reserve,
            ]
        }
        allowed_statuses = (
            ["running", "completed", "completed_with_errors", "waiting_approval"]
            if request.stage in {"analysis", "run_analysis"}
            else ["running"]
        )
        lock = _session_lock(str(self.session_id))
        async with lock:
            try:
                if request.stage == "analysis" and (self.triage_max_calls is not None or self.triage_max_tokens is not None):
                    prior_calls, prior_tokens = await self.triage_usage()
                    if self.triage_max_calls is not None and prior_calls + 1 > self.triage_max_calls:
                        raise BudgetError("budget_exhausted", "Session AI triage call budget is exhausted")
                    if self.triage_max_tokens is not None and prior_tokens + reserve > self.triage_max_tokens:
                        raise BudgetError("budget_exhausted", "Session AI triage token budget is exhausted")
                elif request.stage == "generation" and (self.generation_max_calls is not None or self.generation_max_tokens is not None):
                    prior_calls, prior_tokens = await self.stage_usage("generation")
                    if self.generation_max_calls is not None and prior_calls + 1 > self.generation_max_calls:
                        raise BudgetError("budget_exhausted", "Session AI generation call budget is exhausted")
                    if self.generation_max_tokens is not None and prior_tokens + reserve > self.generation_max_tokens:
                        raise BudgetError("budget_exhausted", "Session AI generation token budget is exhausted")
                elif request.stage == "repair" and (self.repair_max_calls is not None or self.repair_max_tokens is not None):
                    prior_calls, prior_tokens = await self.stage_usage("repair")
                    if self.repair_max_calls is not None and prior_calls + 1 > self.repair_max_calls:
                        raise BudgetError("budget_exhausted", "Session AI repair call budget is exhausted")
                    if self.repair_max_tokens is not None and prior_tokens + reserve > self.repair_max_tokens:
                        raise BudgetError("budget_exhausted", "Session AI repair token budget is exhausted")
                elif request.stage == "run_analysis" and (self.analysis_max_calls is not None or self.analysis_max_tokens is not None):
                    prior_calls, prior_tokens = await self.stage_usage("run_analysis")
                    if self.analysis_max_calls is not None and prior_calls + 1 > self.analysis_max_calls:
                        raise BudgetError("budget_exhausted", "Session AI run-analysis call budget is exhausted")
                    if self.analysis_max_tokens is not None and prior_tokens + reserve > self.analysis_max_tokens:
                        raise BudgetError("budget_exhausted", "Session AI run-analysis token budget is exhausted")

                # Prioritized aggregate run_analysis checks its own dedicated pool above;
                # non-analysis stages reserve run_analysis headroom inside session ceilings.
                effective_max_calls = self.max_calls
                effective_max_tokens = self.max_tokens
                if request.stage in {"generation", "repair", "analysis"}:
                    if self.analysis_max_calls and self.max_calls > self.analysis_max_calls:
                        effective_max_calls = self.max_calls - self.analysis_max_calls
                    if self.analysis_max_tokens and self.max_tokens > self.analysis_max_tokens:
                        effective_max_tokens = self.max_tokens - self.analysis_max_tokens

                call_id = ObjectId()
                snapshot_filter = {f"ai_config_snapshot.{key}": value for key, value in (self.snapshot or {}).items()}
                session_expr = (
                    {"$expr": {"$and": [
                        {"$lt": [{"$ifNull": ["$ai_usage.attempts", 0]}, effective_max_calls]},
                        {"$lte": [counters, effective_max_tokens]},
                    ]}}
                    if request.stage != "run_analysis"
                    else {}
                )
                updated = await self.sessions.find_one_and_update(
                    {"_id": self.session_id, "status": {"$in": allowed_statuses}, "ai_config_snapshot.max_calls": self.max_calls,
                     "ai_config_snapshot.max_tokens": self.max_tokens,
                     **snapshot_filter,
                     **session_expr},
                    {"$inc": {"ai_usage.attempts": 1, "ai_usage.reserved_tokens": reserve}},
                    return_document=ReturnDocument.AFTER,
                )
                if not updated:
                    session = await self.sessions.find_one({"_id": self.session_id}, {"status": 1, "ai_config_snapshot": 1})
                    if not session or session.get("status") not in allowed_statuses:
                        raise BudgetError("budget_unavailable", "AI budget requires an eligible persisted session")
                    snapshot = session.get("ai_config_snapshot") or {}
                    if snapshot.get("max_calls") != self.max_calls or snapshot.get("max_tokens") != self.max_tokens or (self.snapshot is not None and snapshot != self.snapshot):
                        raise BudgetError("budget_unavailable", "Session AI budget snapshot is missing or changed")
                    raise BudgetError("budget_exhausted", "Session AI request or token budget is exhausted")
                record = {
                    "_id": call_id,
                    "attempt_id": str(call_id),
                    "session_id": str(self.session_id), "stage": request.stage,
                    "requested_provider": requested_provider, "actual_provider": provider,
                    "requested_model": requested_model, "actual_model": None,
                    "attempted_model": model, "retry_count": retry_count, "fallback": fallback,
                    "started_at": datetime.now(UTC), "duration_ms": None, "tokens_used": None,
                    "token_reservation": reserve, "status": "started", "error_category": None,
                    "reconciled": False,
                }
                await self.calls.insert_one(record)
                return call_id, reserve
            except BudgetError:
                raise
            except Exception as exc:
                # An uncertain write is never refunded automatically; this fails
                # closed rather than risking a second unaccounted provider request.
                raise BudgetError("budget_unavailable", "AI accounting could not be persisted") from exc

    async def finish_attempt(self, call_id: ObjectId, reserve: int, *, duration_ms: int,
                             tokens_used: int | None, actual_model: str | None,
                             error_category: str | None) -> None:
        if tokens_used is not None and (not isinstance(tokens_used, int) or isinstance(tokens_used, bool) or tokens_used < 0):
            tokens_used = None
        updates = {"ai_usage.completed_attempts": 1}
        if tokens_used is None:
            updates["ai_usage.unknown_usage_attempts"] = 1
        else:
            updates["ai_usage.reserved_tokens"] = -reserve
            updates["ai_usage.actual_tokens"] = tokens_used
            if tokens_used > reserve:
                updates["ai_usage.reservation_overruns"] = 1
        lock = _session_lock(str(self.session_id))
        async with lock:
            try:
                result = await self.calls.update_one(
                    {"_id": call_id, "session_id": str(self.session_id), "status": "started", "reconciled": {"$ne": True}},
                    {"$set": {"status": "failed" if error_category else "completed", "finished_at": datetime.now(UTC),
                              "duration_ms": duration_ms, "tokens_used": tokens_used, "actual_model": actual_model,
                              "error_category": error_category,
                              "reservation_exceeded": tokens_used is not None and tokens_used > reserve,
                              "reconciled": True}},
                )
                if result.modified_count != 1:
                    existing = await self.calls.find_one({"_id": call_id, "session_id": str(self.session_id)}, {"reconciled": 1, "status": 1})
                    if existing and existing.get("reconciled") is True:
                        return
                    raise BudgetError("budget_unavailable", "AI telemetry record is unavailable")
                result = await self.sessions.update_one({"_id": self.session_id}, {"$inc": updates})
                if result.matched_count != 1:
                    raise BudgetError("budget_unavailable", "AI session accounting is unavailable")
            except BudgetError:
                raise
            except Exception as exc:
                raise BudgetError("budget_unavailable", "AI accounting could not be finalized") from exc


class StandaloneGenerationBudget:
    """Atomic owner/spec/job-scoped budget for an active standalone generation job.

    Reservations and the active job ID share the specification record so a
    stale worker cannot spend the budget of its replacement. Call records stay
    in the durable ledger after the next job replaces the active counters.
    """
    def __init__(self, spec_id, user_id, job_id: str, max_calls: int, max_tokens: int, snapshot: dict):
        self.spec_id, self.user_id, self.job_id = ObjectId(spec_id), ObjectId(user_id), str(job_id)
        self.max_calls, self.max_tokens, self.snapshot = max_calls, max_tokens, snapshot

    @property
    def specs(self):
        from app.db.mongo import get_collection
        return get_collection("api_specs")

    @property
    def calls(self):
        from app.db.mongo import get_collection
        return get_collection("ai_calls")

    def _scope(self):
        return {"_id": self.spec_id, "user_id": self.user_id, "test_generation_job_id": self.job_id}

    async def start_attempt(self, request, *, requested_provider: str, requested_model: str,
                            provider: str, model: str, retry_count: int, fallback: bool):
        if request.stage != "generation":
            raise BudgetError("budget_unavailable", "Standalone budget permits generation calls only")
        reserve = token_reservation(request)
        actual_and_reserved = {"$add": [{"$ifNull": ["$test_generation_ai_usage.actual_tokens", 0]},
                                        {"$ifNull": ["$test_generation_ai_usage.reserved_tokens", 0]}, reserve]}
        try:
            scope = self._scope()
            updated = await self.specs.find_one_and_update(
                {**scope, "test_generation_status": "running", "test_generation_ai_snapshot": self.snapshot,
                 "$expr": {"$and": [
                     {"$lt": [{"$ifNull": ["$test_generation_ai_usage.attempts", 0]}, self.max_calls]},
                     {"$lte": [actual_and_reserved, self.max_tokens]}]}},
                {"$inc": {"test_generation_ai_usage.attempts": 1, "test_generation_ai_usage.reserved_tokens": reserve}},
                return_document=ReturnDocument.AFTER)
            if not updated:
                spec = await self.specs.find_one(scope, {"test_generation_status": 1, "test_generation_ai_snapshot": 1})
                if not spec or spec.get("test_generation_status") != "running" or spec.get("test_generation_ai_snapshot") != self.snapshot:
                    raise BudgetError("budget_unavailable", "Standalone generation job lease or AI configuration is unavailable")
                raise BudgetError("budget_exhausted", "Standalone generation AI request or token budget is exhausted")
            inserted = await self.calls.insert_one({
                "generation_job_id": self.job_id, "spec_id": str(self.spec_id), "user_id": str(self.user_id),
                "generation_scope": "standalone", "stage": request.stage, "requested_provider": requested_provider,
                "actual_provider": provider, "requested_model": requested_model, "actual_model": None,
                "attempted_model": model, "retry_count": retry_count, "fallback": fallback,
                "started_at": datetime.now(UTC), "duration_ms": None, "tokens_used": None,
                "token_reservation": reserve, "status": "started", "error_category": None})
            return inserted.inserted_id, reserve
        except BudgetError:
            raise
        except Exception as exc:
            # An uncertain reservation is never refunded automatically.
            raise BudgetError("budget_unavailable", "Standalone AI accounting could not be persisted") from exc

    async def finish_attempt(self, call_id: ObjectId, reserve: int, *, duration_ms: int,
                             tokens_used: int | None, actual_model: str | None, error_category: str | None) -> None:
        if tokens_used is not None and (not isinstance(tokens_used, int) or isinstance(tokens_used, bool) or tokens_used < 0):
            tokens_used = None
        updates = {"test_generation_ai_usage.completed_attempts": 1}
        if tokens_used is None:
            updates["test_generation_ai_usage.unknown_usage_attempts"] = 1
        else:
            updates["test_generation_ai_usage.reserved_tokens"] = -reserve
            updates["test_generation_ai_usage.actual_tokens"] = tokens_used
            if tokens_used > reserve:
                updates["test_generation_ai_usage.reservation_overruns"] = 1
        try:
            recorded = await self.calls.update_one(
                {"_id": call_id, "generation_job_id": self.job_id, "spec_id": str(self.spec_id),
                 "user_id": str(self.user_id), "status": "started"},
                {"$set": {"status": "failed" if error_category else "completed", "finished_at": datetime.now(UTC),
                          "duration_ms": duration_ms, "tokens_used": tokens_used, "actual_model": actual_model,
                          "error_category": error_category,
                          "reservation_exceeded": tokens_used is not None and tokens_used > reserve}})
            if recorded.modified_count != 1:
                raise BudgetError("budget_unavailable", "Standalone AI telemetry record is unavailable")
            # No status guard: a completed attempt may finalize after recovery,
            # but the job ID and owner still fence it from a replacement job.
            result = await self.specs.update_one(self._scope(), {"$inc": updates})
            if result.matched_count != 1:
                raise BudgetError("budget_unavailable", "Standalone generation job lease was replaced")
        except BudgetError:
            raise
        except Exception as exc:
            raise BudgetError("budget_unavailable", "Standalone AI accounting could not be finalized") from exc
