"""PlannerAgent — deterministic, check-level planning grounded in retrieved knowledge.

Applicability comes from the check catalogue and the normalized contract. The
shared RAG service then supplies a few reference passages per distinct check
(retrieved once and reused across endpoints) as rationale. No planning LLM call
is made, and checks lacking prerequisites are reported, not generated.
"""

from __future__ import annotations

from time import perf_counter

import structlog

from app.agents.base import BaseAgent
from app.agents.state import SessionState

logger = structlog.get_logger()
PLANNABLE = {"applicable", "requires_fixture", "requires_identity"}


async def planning_knowledge(context, settings) -> tuple[dict, list[dict], float]:
    """Retrieve supporting passages once per distinct applicable check."""
    if not settings.rag_enabled:
        return {}, [], 0.0
    from app.generators.catalogue import CHECKS
    from app.rag.service import get_rag_service

    started = perf_counter()
    service = get_rag_service()
    wanted = sorted({item["check_id"] for checks in context.applicable_checks.values() for item in checks
                     if item["status"] in PLANNABLE})
    knowledge, activity = {}, []
    for check_id in wanted:
        definition = CHECKS[check_id]
        outcome = await service.retrieve(f"{definition.title}. {definition.reference_topics}", purpose="planning",
                                         top_k=2)
        knowledge[check_id] = {"status": outcome.status, "method": outcome.method,
                               "knowledge_version": outcome.knowledge_version,
                               "references": [chunk.reference(240) for chunk in outcome.chunks]}
        activity.append(outcome.activity(stage="planning", include_passages=False, check_id=check_id))
    return knowledge, activity, (perf_counter() - started) * 1000


class PlannerAgent(BaseAgent):
    def __init__(self):
        super().__init__("planner")

    async def run(self, state: SessionState) -> SessionState:
        await self.emit(state, "plan", "started", "Planning test strategy...")
        try:
            from bson import ObjectId

            from app.assessment.context import build_assessment_context
            from app.config import get_settings
            from app.db.mongo import get_collection
            from app.db.repositories import spec_repository

            started = perf_counter()
            settings = get_settings()
            spec_id, user_id = state.get("spec_id", ""), state.get("user_id", "")
            mode = state.get("mode", "local")
            categories = state.get("categories", ["functional", "edge", "malformed", "security"])
            spec = await spec_repository.get_by_id(ObjectId(spec_id), ObjectId(user_id))
            if not spec or not spec.parsed_spec:
                state.setdefault("errors", []).append("Spec not found or not parsed")
                await self.emit(state, "plan", "failed", "Spec not found or not parsed")
                return state
            if mode == "online" and not state.get("owned_host_attestation"):
                categories = [c for c in categories if c not in ("security", "resource_consumption")]

            session = None
            if state.get("session_id") and ObjectId.is_valid(state["session_id"]):
                session = await get_collection("sessions").find_one({"_id": ObjectId(state["session_id"])})
            knowledge_version = None
            if settings.rag_enabled:
                from app.rag.service import get_rag_service
                try:
                    knowledge_version = await get_rag_service().knowledge_version()
                except Exception as exc:
                    logger.warning("Knowledge version unavailable", error_type=type(exc).__name__)
            context = build_assessment_context({**(session or {}), "plan": None, "categories": categories,
                                                "intensity": state.get("intensity", (session or {}).get("intensity", "standard"))},
                                               spec, user_id=user_id, plan=None, categories=categories,
                                               knowledge_version=knowledge_version, settings=settings)
            knowledge, activity, retrieval_ms = await planning_knowledge(context, settings)
            producers: dict[str, list[str]] = {}
            for rel in context.resource_relationships:
                producers.setdefault(rel["consumer_endpoint_id"], []).append(rel["producer_endpoint_id"])

            plan_endpoints, blocked_total, estimated = [], 0, 0
            for endpoint_id, endpoint in context.normalized_endpoints.items():
                if state.get("intensity") == "safe" and endpoint.get("is_state_changing"):
                    continue
                checks = [item for item in context.applicable_checks.get(endpoint_id, []) if item["status"] in PLANNABLE]
                if not checks:
                    continue
                selected = sorted({item["category"] for item in checks}, key=categories.index)
                blocked = [item for item in checks if item["status"] != "applicable"]
                blocked_total += len(blocked)
                estimated += sum(item.get("estimated_cases", 0) for item in checks)
                plan_endpoints.append({
                    "endpoint_id": endpoint_id, "method": endpoint["method"], "path": endpoint["path"],
                    "categories": selected, "priority": "high" if any(i["category"] == "security" for i in checks) else "medium",
                    "needs_auth": bool(endpoint.get("security_requirements")),
                    "depends_on": sorted(set(producers.get(endpoint_id, []))),
                    "state_changing": endpoint.get("is_state_changing", False),
                    "required_parameters": [p.get("name") for p in endpoint.get("parameters") or [] if p.get("required")],
                    "checks": [{"check_id": item["check_id"], "category": item["category"], "status": item["status"],
                                "reason": item["reason"], "required_fixtures": item["required_fixtures"],
                                "required_identity": item["required_identity"],
                                "evidence_requirements": item["evidence_requirements"],
                                "estimated_cases": item.get("estimated_cases", 0),
                                "knowledge_refs": [ref["id"] for ref in knowledge.get(item["check_id"], {}).get("references", [])]}
                               for item in checks],
                    "blocked_checks": len(blocked),
                    "notes": "Checks were selected deterministically from the documented contract. "
                             + (f"{len(blocked)} check(s) need fixtures or identities before they can execute."
                                if blocked else "All selected checks have their prerequisites."),
                })

            state["plan"] = {
                "endpoints": plan_endpoints, "categories": categories, "knowledge": knowledge,
                "knowledge_version": knowledge_version, "relationships": context.resource_relationships,
                "retrieval_activity": activity,
                "estimated_work": {"endpoints": len(plan_endpoints), "estimated_cases": estimated,
                                   "blocked_checks": blocked_total},
                "planning_metrics": {"planning_ms": round((perf_counter() - started) * 1000, 3),
                                     "retrieval_ms": round(retrieval_ms, 3), "retrieval_operations": len(activity),
                                     "retrieval_cache_hits": sum(bool(a.get("cache_hit")) for a in activity)},
            }
            state.setdefault("interrupts", []).append("approve_plan")
            await self.emit(state, "plan", "waiting_human",
                            f"Plan ready: {len(plan_endpoints)} endpoints. Awaiting approval.", data=state["plan"])
            return state

        except Exception as e:
            logger.exception("PlannerAgent failed", error=str(e))
            state.setdefault("errors", []).append(f"PlannerAgent: {e}")
            await self.emit(state, "plan", "failed", str(e))
            return state
