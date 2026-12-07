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

from datetime import UTC, datetime

from bson import ObjectId
from pymongo import ReturnDocument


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
    def __init__(self, session_id: str, max_calls: int, max_tokens: int, snapshot: dict | None = None):
        try:
            self.session_id = ObjectId(session_id)
        except Exception as exc:
            raise BudgetError("budget_unavailable", "Invalid session ID for AI accounting") from exc
        self.max_calls = max_calls
        self.max_tokens = max_tokens
        self.snapshot = snapshot

    @property
    def sessions(self):
        from app.db.mongo import get_collection
        return get_collection("sessions")

    @property
    def calls(self):
        from app.db.mongo import get_collection
        return get_collection("ai_calls")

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
        allowed_statuses = ["running", "completed", "completed_with_errors"] if request.stage == "analysis" else ["running"]
        try:
            snapshot_filter = {f"ai_config_snapshot.{key}": value for key, value in (self.snapshot or {}).items()}
            updated = await self.sessions.find_one_and_update(
                {"_id": self.session_id, "status": {"$in": allowed_statuses}, "ai_config_snapshot.max_calls": self.max_calls,
                 "ai_config_snapshot.max_tokens": self.max_tokens,
                 **snapshot_filter,
                 "$expr": {"$and": [
                     {"$lt": [{"$ifNull": ["$ai_usage.attempts", 0]}, self.max_calls]},
                     {"$lte": [counters, self.max_tokens]},
                 ]}},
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
                "session_id": str(self.session_id), "stage": request.stage,
                "requested_provider": requested_provider, "actual_provider": provider,
                "requested_model": requested_model, "actual_model": None,
                "attempted_model": model, "retry_count": retry_count, "fallback": fallback,
                "started_at": datetime.now(UTC), "duration_ms": None, "tokens_used": None,
                "token_reservation": reserve, "status": "started", "error_category": None,
            }
            inserted = await self.calls.insert_one(record)
            return inserted.inserted_id, reserve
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
        try:
            result = await self.calls.update_one(
                {"_id": call_id, "session_id": str(self.session_id), "status": "started"},
                {"$set": {"status": "failed" if error_category else "completed", "finished_at": datetime.now(UTC),
                          "duration_ms": duration_ms, "tokens_used": tokens_used, "actual_model": actual_model,
                          "error_category": error_category,
                          "reservation_exceeded": tokens_used is not None and tokens_used > reserve}},
            )
            if result.modified_count != 1:
                raise BudgetError("budget_unavailable", "AI telemetry record is unavailable")
            result = await self.sessions.update_one({"_id": self.session_id}, {"$inc": updates})
            if result.matched_count != 1:
                raise BudgetError("budget_unavailable", "AI session accounting is unavailable")
        except BudgetError:
            raise
        except Exception as exc:
            raise BudgetError("budget_unavailable", "AI accounting could not be finalized") from exc
