"""Generation performance benchmark with a *simulated* provider (no paid or live inference).

Usage (from ``backend/``)::

    python -m eval.generation_benchmark --repeats 3 --latency-ms 300

Configurations (same specification, endpoints, scope, identities and request budget):

A  legacy_category  – pre-V2.2 one-request-per-endpoint/category unit (RAG off)
B  deterministic_only
C  gap_based, RAG off
D  gap_based, RAG on (lexical retrieval; no embedding download)
E  gap_based, RAG on, repeated with warm retrieval and generation caches
F  comprehensive (bounded), RAG on – supplementary: AI is also asked for covered checks

The simulated provider sleeps ``--latency-ms`` per call and returns schema-valid output.
It does not report token usage, so tokens are recorded as unavailable and prompt size is
measured in characters. Live inference latency and token cost remain unverified.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import re
import statistics
import sys
import tempfile
from pathlib import Path
from time import perf_counter

SPEC_PATH = Path(__file__).resolve().parent / "fixtures" / "contractshop.json"


class SimulatedProvider:
    """Deterministic stand-in for a cloud provider; records every request."""
    latency = 0.3
    requests: list = []

    def __init__(self, api_key=None, default_model=None):
        from app.ai.providers.base import ProviderName
        self.name, self.default_model = ProviderName.NVIDIA_NIM, default_model or "simulated-model"

    async def generate(self, request):
        from app.ai.providers.base import GenerationResponse
        SimulatedProvider.requests.append({"stage": request.stage, "prompt_chars": len(request.prompt) + len(request.system_prompt or "")})
        await asyncio.sleep(self.latency)
        if "OPEN COVERAGE GAPS" in request.prompt:
            content = self._gap_answer(request.prompt)
        elif request.stage == "generation":
            content = self._legacy_answer(request.prompt)
        else:
            content = "OK"
        return GenerationResponse(content=content, provider=self.name, model=self.default_model, tokens_used=None,
                                  latency_ms=int(self.latency * 1000), raw_response={})

    async def close(self):
        return None

    @staticmethod
    def _contract(prompt: str) -> dict:
        match = re.search(r"<contract>\n(.*?)\n</contract>", prompt, re.S)
        return json.loads(match.group(1).replace("...(truncated)", "")) if match else {}

    def _gap_answer(self, prompt: str) -> str:
        """Schema-valid scenarios built from the prompt's contract and declared fixtures."""
        from app.generators.values import synthesize
        contract = self._contract(prompt)
        fixtures = json.loads(re.search(r"declared path fixtures: (\{.*\})", prompt).group(1))
        gaps = re.findall(r"^- ([a-z]+\.[a-z_]+): .*?Allowed scenario_intent: \['([^']+)'", prompt, re.M)
        codes = sorted(int(code) for code in (contract.get("responses") or {}) if code.isdigit())
        path = re.sub(r"\{([^}]+)\}", lambda m: str(fixtures.get(m.group(1), "1")), contract.get("path", "/"))
        schema = contract.get("request_schema") or {}
        scenarios = []
        for check_id, intent in gaps:
            body = synthesize(schema, "body").value if contract.get("request_body_required") else None
            target = None
            if intent == "security.mass_assignment" and isinstance(body, dict):
                body, target = {**body, "role": "admin"}, "role"
                statuses = [c for c in codes if c in {200, 201, 400, 422}]
            else:
                statuses = [c for c in codes if (c >= 400 if intent.startswith(("negative.", "security.")) else c < 300)] or codes[:1]
            scenarios.append({"scenario_intent": intent, "coverage_check_ids": [check_id], "required_identity": "primary",
                              "title": f"Simulated {check_id}", "description": f"Simulated scenario for {check_id}",
                              "negative_target": target,
                              "request_template": {"method": contract.get("method"), "path": path, "body": body},
                              "expected_outcomes": {"allowed_status_codes": statuses}, "referenced_knowledge_ids": []})
        return json.dumps({"scenarios": scenarios})

    @staticmethod
    def _legacy_answer(prompt: str) -> str:
        match = re.search(r"Endpoint: (\w+) (\S+)", prompt)
        method, path = (match.group(1), re.sub(r"\{[^}]+\}", "1", match.group(2))) if match else ("GET", "/")
        cases = [{"title": f"Simulated {method} {path} #{i}", "description": "Simulated legacy case",
                  "request": {"method": method, "path": path}, "expected": {"status_code": 200}, "metadata": {}}
                 for i in range(3)]
        return json.dumps({"test_cases": cases})


def configure(settings):
    """Point every module that imported get_settings at the benchmark settings."""
    import app.ai.orchestrator as gateway
    import app.config as config
    import app.generators.base as generator_base
    import app.generators.orchestrator as generation

    if hasattr(config.get_settings, "cache_clear"):
        config.get_settings.cache_clear()
    config.get_settings = lambda: settings
    for module in (generation, generator_base, gateway):
        module.get_settings = lambda: settings
    gateway.NIMProvider = SimulatedProvider


async def run_once(name: str, *, strategy: str, ai: bool, rag: bool, database, cache_collection, rag_service, spec,
                   user_id, spec_id) -> dict:
    from bson import ObjectId

    from app.assessment.context import build_assessment_context, clear_context_cache
    from app.config import Settings
    from app.db import mongo
    from app.db.repositories import spec_repository, test_case_repository
    from app.generators.cache import GenerationCache
    from app.generators.orchestrator import GenerationOrchestrator

    settings = Settings(_env_file=None, ai_enabled=ai, ai_provider="nim", nim_api_key="simulated" if ai else None,
                        nim_default_model="simulated-model" if ai else "", rag_enabled=rag, embedding_provider="none",
                        ai_generation_strategy=strategy, generation_concurrency=3, unit_deadline_seconds=60,
                        vector_dir=tempfile.mkdtemp(prefix="bench-"))
    configure(settings)
    mongo._db = database
    spec_repository._collection = database["api_specs"]
    test_case_repository._collection = database["test_cases"]

    async def bulk_upsert(cases):  # mongomock lacks pymongo's newest bulk-update signature
        for case in cases:
            await test_case_repository.upsert(case)
        return len(cases)
    test_case_repository.bulk_upsert = bulk_upsert
    clear_context_cache()
    session = {"_id": ObjectId(), "spec_id": spec_id, "user_id": user_id, "status": "running", "intensity": "standard",
               "categories": ["functional", "edge", "malformed", "security"], "auth_type": "bearer",
               "auth_token_encrypted": "benchmark-placeholder", "ai_config_snapshot": settings.ai_snapshot(),
               # Identical declared fixtures for every configuration (non-secret object IDs).
               "path_fixtures": {"productId": "p-1", "orderId": "o-1"}}
    await database.sessions.insert_one(session)
    from app.agents.planner import planning_knowledge
    spec_doc = await spec_repository.get_by_id(spec_id, user_id)
    context = build_assessment_context(session, spec_doc, user_id=str(user_id), settings=settings)
    plan = {"endpoints": [{"endpoint_id": ep, "categories": sorted({c["category"] for c in checks if c["status"] != "not_applicable"})}
                          for ep, checks in context.applicable_checks.items()
                          if any(c["status"] != "not_applicable" for c in checks)]}
    await database.sessions.update_one({"_id": session["_id"]}, {"$set": {"plan": plan}})
    session["plan"] = plan
    SimulatedProvider.requests = []
    started = perf_counter()
    knowledge_version = await rag_service.knowledge_version() if rag else None
    context = build_assessment_context(session, spec_doc, user_id=str(user_id), plan=plan, settings=settings,
                                       knowledge_version=knowledge_version)
    planning_started = perf_counter()
    _, planning_activity, _ = await planning_knowledge(context, settings) if rag else ({}, [], 0)
    planning_ms = (perf_counter() - planning_started) * 1000
    orchestrator = GenerationOrchestrator(rag_service=rag_service, generation_cache=GenerationCache(cache_collection))
    orchestrator._session_mode, orchestrator._session_intensity = "local", "standard"
    try:
        outcome = await orchestrator.generate_for_spec(str(spec_id), str(user_id), session["categories"], plan=plan,
                                                       session_id=str(session["_id"]), context=None if strategy == "legacy_category" else context)
    finally:
        await orchestrator.close()
    total_ms = (perf_counter() - started) * 1000
    generation_requests = [r for r in SimulatedProvider.requests if r["stage"] == "generation"]
    cases = await database.test_cases.count_documents({"session_id": str(session["_id"])})
    metrics = outcome.get("metrics") or {}
    units = await database.generation_units.find({"session_id": str(session["_id"])}).to_list(length=1000)
    accepted = set().union(*[set((u.get("validation") or {}).get("accepted", [])) for u in units]) if units else set()
    rejected = set().union(*[set((u.get("validation") or {}).get("rejected", [])) for u in units]) - accepted if units else set()
    timings = metrics.get("timings_ms") or {}
    return {
        "configuration": name, "total_generation_ms": round(total_ms, 1),
        "planning_retrieval_ms": round(planning_ms, 1), "planning_retrievals": len(planning_activity),
        "ai_requests": len(generation_requests), "ai_retries": 0,
        "prompt_chars_total": sum(r["prompt_chars"] for r in generation_requests),
        "prompt_tokens": None, "completion_tokens": None,
        "retrieval_ms": timings.get("retrieval_ms", 0.0), "retrieval_operations": metrics.get("retrieval_operations", 0),
        "retrieval_cache_hits": metrics.get("retrieval_cache_hits", 0),
        "generated_cases": metrics.get("generated_cases", cases), "persisted_cases": cases,
        "validated_cases": len(accepted), "rejected_cases": len(rejected), "duplicates": metrics.get("duplicate_cases"),
        "applicable_check_coverage": metrics.get("applicable_check_coverage"),
        "overall_generation_coverage": metrics.get("overall_generation_coverage"),
        "baseline_check_coverage": metrics.get("baseline_check_coverage"),
        "generation_cache_hit_rate": metrics.get("generation_cache_hit_rate"),
        "generation_units": len(units),
    }


async def benchmark(repeats: int, latency_ms: float, output: Path | None) -> dict:
    import mongomock_motor
    from bson import ObjectId

    from app.config import Settings
    from app.rag.service import RAGService

    SimulatedProvider.latency = latency_ms / 1000
    from app.parsers.openapi import parse_openapi_spec
    # The same parser (with $ref resolution) that the upload route stores as parsed_spec.
    spec, *_ = await parse_openapi_spec(SPEC_PATH.read_text(encoding="utf-8"))
    runs: dict[str, list[dict]] = {key: [] for key in "ABCDEF"}
    plan = [("A", "legacy_category", True, False), ("B", "deterministic_only", False, False),
            ("C", "gap_based", True, False), ("D", "gap_based", True, True), ("F", "comprehensive", True, True)]
    for _ in range(repeats):
        for key, strategy, ai, rag in plan:
            database = mongomock_motor.AsyncMongoMockClient()[f"bench_{key}"]
            user_id, spec_id = ObjectId(), ObjectId()
            await database.api_specs.insert_one({"_id": spec_id, "user_id": user_id, "name": "vulnshop", "status": "ready",
                                                 "source_type": "openapi", "source_format": "json", "parsed_spec": spec,
                                                 "base_url": "http://127.0.0.1:8001"})
            rag_service = RAGService(Settings(_env_file=None, ai_enabled=False, rag_enabled=rag, embedding_provider="none",
                                              vector_dir=tempfile.mkdtemp(prefix="bench-rag-")))
            cache_collection = database["generation_cache_v2"]
            result = await run_once(key, strategy=strategy, ai=ai, rag=rag, database=database,
                                    cache_collection=cache_collection, rag_service=rag_service, spec=spec,
                                    user_id=user_id, spec_id=spec_id)
            runs[key].append(result)
            if key == "D":
                # E: an identical second assessment that reuses warm retrieval and generation caches.
                runs["E"].append(await run_once("E", strategy="gap_based", ai=True, rag=True, database=database,
                                                cache_collection=cache_collection, rag_service=rag_service, spec=spec,
                                                user_id=user_id, spec_id=spec_id))
    summary = {}
    for key, items in runs.items():
        row = {"configuration": key, "runs": len(items)}
        for field in items[0]:
            values = [item[field] for item in items]
            if all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in values):
                row[field] = round(statistics.median(values), 3)
                if field == "total_generation_ms":
                    row["total_generation_ms_min"], row["total_generation_ms_max"] = min(values), max(values)
            elif field != "configuration":
                row[field] = values[0]
        summary[key] = row
    result = {"specification": SPEC_PATH.name, "simulated_latency_ms": latency_ms, "repeats": repeats,
              "provider": "simulated (no live inference)", "summary": summary, "runs": runs}
    if output:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(result, indent=2, default=str), encoding="utf-8")
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--latency-ms", type=float, default=300)
    parser.add_argument("--output", type=Path, default=Path(__file__).parent / "results" / "generation_benchmark.json")
    args = parser.parse_args()
    import logging

    import structlog
    structlog.configure(wrapper_class=structlog.make_filtering_bound_logger(logging.WARNING))
    result = asyncio.run(benchmark(args.repeats, args.latency_ms, args.output))
    print(json.dumps(result["summary"], indent=2, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
