"""Persist conservative, evidence-linked observations before reporting."""
from __future__ import annotations

import structlog

from app.agents.base import BaseAgent
from app.agents.state import SessionState

logger = structlog.get_logger()


class TriageAgent(BaseAgent):
    def __init__(self) -> None:
        super().__init__("triage")

    async def run(self, state: SessionState) -> SessionState:
        await self.emit(state, "triage", "started", "Reviewing persisted execution evidence...")
        run_id, user_id = state.get("run_id"), state.get("user_id")
        if not run_id or not user_id:
            state.setdefault("errors", []).append("Triage requires a run and owner")
            await self.emit(state, "triage", "failed", "Triage requires a run and owner")
            return state
        try:
            from bson import ObjectId
            from app.analyzer.findings import classify_results
            from app.db.mongo import get_collection
            from app.db.repositories import result_repository, run_repository

            run = await run_repository.get_by_id(ObjectId(run_id), ObjectId(user_id))
            if not run:
                raise ValueError("Run not found for this user")
            results = await result_repository.list_by_run(ObjectId(run_id), limit=10000)
            observations = classify_results(results, user_id=user_id, session_id=state.get("session_id"), run_id=run_id)
            collection = get_collection("assessment_findings")
            for observation in observations:
                query = {"run_id": run_id, "user_id": user_id, "result_id": observation["result_id"]}
                previous = await collection.find_one(query)
                # A future explicit review must not be silently overwritten by
                # deterministic re-triage. Unreviewed legacy rows are upgraded.
                if previous and previous.get("confirmation_status") in {"confirmed", "dismissed"}:
                    continue
                created_at = observation["created_at"]
                update = {key: value for key, value in observation.items() if key != "created_at"}
                await collection.update_one(query, {"$set": update, "$setOnInsert": {"created_at": created_at}}, upsert=True)
            state["triage"] = observations
            await self.emit(state, "triage", "completed",
                            f"Recorded {len(observations)} evidence-linked observations for review",
                            data={"triage_count": len(observations)})
            return state
        except Exception as exc:
            logger.exception("Triage failed", error_type=type(exc).__name__)
            state.setdefault("errors", []).append("Triage could not persist observations")
            await self.emit(state, "triage", "failed", "Triage could not persist observations")
            return state

    @staticmethod
    def _heuristic_verdict(result) -> str:
        if result.status == "error" and not result.response.status_code:
            return "environment"
        return "inconclusive"
