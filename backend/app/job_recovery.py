"""Leases for lightweight background jobs and safe stale-job recovery.

Workers in different backend processes share MongoDB, so a restart must not
blindly reset every running job. Only jobs with an expired heartbeat are
recovered. Old records without a heartbeat are intentionally left alone.
"""
import asyncio
from datetime import UTC, datetime, timedelta

import structlog

from app.db.mongo import get_collection

logger = structlog.get_logger()
HEARTBEAT_SECONDS = 15
LEASE_SECONDS = 120
SWEEP_SECONDS = 30


def utcnow():
    return datetime.now(UTC)


async def heartbeat(collection, query: dict, field: str, worker: asyncio.Task) -> None:
    """Keep a lease fresh; cancel work if ownership is lost or cannot be renewed."""
    while True:
        await asyncio.sleep(HEARTBEAT_SECONDS)
        try:
            updated = await collection.update_one(query, {"$set": {field: utcnow()}})
            if updated.matched_count:
                continue
        except Exception as exc:
            # A disconnected worker cannot safely retain ownership indefinitely.
            logger.warning("Background job heartbeat failed", error_type=type(exc).__name__)
        worker.cancel()
        return


async def recover_stale_jobs(now: datetime | None = None) -> tuple[int, int]:
    """Atomically interrupt expired leases without disturbing refreshed jobs."""
    now = now or utcnow()
    cutoff = now - timedelta(seconds=LEASE_SECONDS)
    specs = await get_collection("api_specs").update_many(
        {"test_generation_status": {"$in": ["queued", "running"]},
         "test_generation_heartbeat": {"$lt": cutoff}},
        {"$set": {"test_generation_status": "interrupted",
                  "test_generation_error": "Generation was interrupted. Start generation again to continue.",
                  "test_generation_completed_at": now}},
    )
    runs = await get_collection("test_runs").update_many(
        {"analysis_status": {"$in": ["pending", "running"]}, "analysis_heartbeat": {"$lt": cutoff}},
        {"$set": {"analysis_status": "failed", "ai_analysis_status": "failed", "analysis_error": "interrupted",
                  "analysis_completed_at": now}},
    )
    return specs.modified_count, runs.modified_count


async def sweep_stale_jobs() -> None:
    """Recover jobs whose lease expires after application startup as well."""
    while True:
        try:
            await recover_stale_jobs()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("Background job recovery failed", error_type=type(exc).__name__)
        await asyncio.sleep(SWEEP_SECONDS)
