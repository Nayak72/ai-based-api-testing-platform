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
            from app.analyzer.review import review_run
            observations = await review_run(run_id, user_id)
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
        if result.status == "error" and result.response is None:
            return "environment"
        return "inconclusive"
