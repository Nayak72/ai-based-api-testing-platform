from __future__ import annotations

import asyncio
from time import perf_counter
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime

import structlog
from bson import ObjectId

from app.ai import create_orchestrator
from app.ai.providers.base import ProviderError
from app.config import get_settings
from app.db.repositories import generation_unit_repository
from app.generators.policy import summarize_units
from app.generators.functional import EdgeGenerator, FunctionalGenerator, MalformedGenerator, SecurityGenerator
from app.generators.deterministic import DeterministicGenerator
from app.parsers import extract_endpoints

logger = structlog.get_logger()


class GenerationOrchestrator:
    def __init__(self, primary_provider: str | None = None, model: str | None = None, api_key: str | None = None, *, session_id: str | None = None):
        self.model = model
        self.settings = get_settings()
        self.ai_orchestrator = create_orchestrator(primary_provider=primary_provider, model=model, api_key=api_key, session_id=session_id)
        self.generators = {
            "functional": FunctionalGenerator(self.ai_orchestrator),
            "edge": EdgeGenerator(self.ai_orchestrator),
            "malformed": MalformedGenerator(self.ai_orchestrator),
            "security": SecurityGenerator(self.ai_orchestrator),
        }
        self.deterministic = DeterministicGenerator()

    async def generate_for_spec(
        self,
        spec_id: str,
        user_id: str,
        categories: list[str],
        prompt_version: str = "v2",
        dry_run: bool = False,
        model: str | None = None,
        progress_callback: Callable[..., Awaitable[None]] | None = None,
        plan: dict | None = None,
        session_id: str | None = None,
        only_failed: bool = False,
        cancel_token=None,
    ) -> dict:
        from app.db.repositories import spec_repository, test_case_repository

        spec_obj_id = ObjectId(spec_id)
        spec = await spec_repository.get_by_id(spec_obj_id, ObjectId(user_id))
        if not spec or not spec.parsed_spec:
            raise ValueError("Spec not found or not parsed")
        endpoints = extract_endpoints(spec.parsed_spec)
        endpoint_by_id = {ep["endpoint_id"]: ep for ep in endpoints}
        plan_units = (plan or {}).get("endpoints", [])
        if plan is not None:
            requested = [(item["endpoint_id"], category) for item in plan_units for category in item.get("categories", [])]
        else:
            requested = [(endpoint["endpoint_id"], category) for endpoint in endpoints for category in categories]
        requested = [(ep_id, category) for ep_id, category in requested if ep_id in endpoint_by_id and category in self.generators]

        units = []
        for endpoint_id, category in requested:
            generator = self.generators[category]
            endpoint = endpoint_by_id[endpoint_id]
            plan_item = next((item for item in plan_units if item.get("endpoint_id") == endpoint_id), {})
            planned_subcats = plan_item.get("subcategories") or []
            subcategories = planned_subcats or (generator.SUBCATEGORIES if (session_id and self._intensity(session_id) == "aggressive") else ["all"])
            for subcategory in subcategories:
                unit = None
                if session_id:
                    unit = await generation_unit_repository.ensure(
                        session_id=session_id,
                        spec_id=spec_obj_id,
                        endpoint_id=endpoint_id,
                        category=category,
                        subcategory=subcategory,
                    )
                deterministic_cases = []
                if only_failed and unit and unit.get("validation", {}).get("baseline"):
                    existing_cases = await test_case_repository.list_by_session(
                        session_id, endpoint_id=endpoint_id, category=category)
                    deterministic_cases = [case for case in existing_cases
                                           if case.unit_id == str(unit["_id"]) and case.metadata.generated_by == "deterministic"]
                if not deterministic_cases and (not unit or unit.get("status") != "done"):
                    deterministic_cases = self.deterministic.generate(spec_id=spec_obj_id, endpoint=endpoint,
                                                                      category=category, subcategory=subcategory)
                units.append((endpoint_by_id[endpoint_id], category, subcategory, unit, deterministic_cases))

        total = len(units)
        if not total:
            raise ValueError("Approved plan contains no supported generation units")
        done = failed = tokens = 0
        unknown_token_units = 0
        errors: list[str] = []
        semaphore = asyncio.Semaphore(max(1, min(self.settings.generation_concurrency, self.settings.online_max_concurrency if self._mode(session_id) == "online" else self.settings.generation_concurrency)))
        progress_lock = asyncio.Lock()

        async def report(category: str, status: str, message: str, metrics: dict | None = None) -> None:
            if progress_callback:
                await progress_callback(category, status, message, metrics or {})

        async def generate_one(endpoint: dict, category: str, subcategory: str, unit: dict | None, deterministic_cases: list) -> None:
            nonlocal done, failed, tokens, unknown_token_units
            unit_id = str(unit["_id"]) if unit else None
            if unit and unit.get("status") == "done" and not only_failed:
                async with progress_lock:
                    done += 1
                    await report(category, "progress", f"Skipped completed unit {endpoint['endpoint_id']} · {category}", {"done": done, "failed": failed, "total": total})
                return
            if only_failed and unit and unit.get("status") not in {"failed", "pending"}:
                async with progress_lock:
                    done += 1
                    await report(category, "progress", f"Skipped unit {endpoint['endpoint_id']} · {category}", {"done": done, "failed": failed, "total": total})
                return
            if cancel_token and await cancel_token.cancelled():
                if unit:
                    await generation_unit_repository.finish(ObjectId(unit_id), status="cancelled", error="Session cancelled")
                raise asyncio.CancelledError

            generator = self.generators[category]
            started = datetime.now(UTC)
            if unit:
                await generation_unit_repository.start(ObjectId(unit_id))
            await report(category, "progress", f"Generating {category}/{subcategory}: {endpoint['endpoint_id']}", {"done": done, "failed": failed, "total": total})
            async with semaphore:
                baseline = deterministic_cases[:self.settings.max_tests_per_call]
                for testcase in baseline:
                    testcase.session_id = session_id
                    testcase.unit_id = unit_id
                    if subcategory != "all":
                        testcase.subcategory = subcategory
                async def record_validation(cases):
                    if not unit or dry_run:
                        return
                    from app.agents.suite_review import validate_case
                    accepted, rejected, baseline_hashes, enhanced = set(), set(), set(), set()
                    for item in cases:
                        fingerprint = item.metadata.request_hash
                        errors = validate_case({**item.model_dump(), "id": "generation-preview"},
                                               endpoint, self._intensity(session_id))
                        if errors:
                            rejected.add(fingerprint)
                        else:
                            accepted.add(fingerprint)
                            if item.metadata.generated_by == "deterministic":
                                baseline_hashes.add(fingerprint)
                            else:
                                enhanced.add(fingerprint)
                    await generation_unit_repository.collection.update_one({"_id": unit["_id"]}, {"$set": {
                        "validation": {"accepted": sorted(accepted), "rejected": sorted(rejected - accepted),
                                       "baseline": sorted(baseline_hashes), "enhanced": sorted(enhanced)},
                        "ai_selected": self.settings.ai_enabled}})

                if baseline and not dry_run:
                    new_baseline = [case for case in baseline if not getattr(case, "id", None)]
                    if new_baseline:
                        await test_case_repository.bulk_upsert(new_baseline)
                    await record_validation(baseline)
                    await report(category, "progress", "Saved deterministic baseline",
                                 {"baseline_cases": len(baseline), "unit_id": unit_id})

                activity = {"stage": "generation", "unit_id": unit_id, "endpoint_id": endpoint["endpoint_id"],
                            "category": category, "method": "vector", "cache_hit": None,
                            "status": "disabled", "sources_queried": [], "warnings": [], "passages": []}

                async def record_retrieval():
                    if unit and not dry_run:
                        await generation_unit_repository.collection.update_one(
                            {"_id": unit["_id"]}, {"$set": {"retrieval_activity": activity}})

                async def generate_ai_cases():
                    if not self.settings.ai_enabled:
                        await record_retrieval()
                        return []
                    chunks = []
                    if self.settings.rag_enabled:
                        started_retrieval = perf_counter()
                        try:
                            from app.rag.retriever import get_retriever
                            query = f"{endpoint['method']} {endpoint['path']} {endpoint.get('summary', '')} {category} API testing"
                            chunks = await get_retriever().retrieve(query, ["owasp_kb", "http_kb"], k=max(1, min(self.settings.rag_top_k, 10)), diagnostics=activity)
                            chunks = [chunk for chunk in chunks if chunk.score > 0.15]
                        except Exception as exc:
                            activity["warnings"].append(type(exc).__name__)
                            logger.warning("RAG retrieval unavailable", error_type=type(exc).__name__)
                        activity["duration_ms"] = (perf_counter() - started_retrieval) * 1000
                        activity["status"] = ("retrieved" if chunks else "failed" if activity["warnings"] else "no_relevant_context")
                        activity["passages"] = [{"id": item.id, "collection": item.collection,
                                                 "file": item.metadata.get("file"), "score": item.score} for item in chunks]
                    await record_retrieval()
                    generated = await generator.generate_for_endpoint(
                        spec_id=spec_obj_id, endpoint=endpoint, spec=spec.parsed_spec,
                        subcategory=subcategory, model=model or self.model, prompt_version=prompt_version,
                        rag_context=chunks,
                    )
                    if chunks:
                        activity["status"] = "context_supplied"
                        await record_retrieval()
                    return generated

                call_task = asyncio.create_task(
                    generate_ai_cases()
                )
                cancel_task = asyncio.create_task(cancel_token.wait()) if cancel_token else None
                try:
                    async with asyncio.timeout(self.settings.unit_deadline_seconds):
                        wait_set = {call_task}
                        if cancel_task:
                            wait_set.add(cancel_task)
                        finished, _ = await asyncio.wait(wait_set, return_when=asyncio.FIRST_COMPLETED)
                        if cancel_task and cancel_task in finished:
                            call_task.cancel()
                            await asyncio.gather(call_task, return_exceptions=True)
                            if unit:
                                await generation_unit_repository.finish(ObjectId(unit_id), status="cancelled", error="Session cancelled")
                            raise asyncio.CancelledError
                        enhanced = await call_task
                        test_cases = baseline + enhanced[:max(0, self.settings.max_tests_per_call - len(baseline))]
                    if subcategory != "all":
                        for testcase in test_cases:
                            testcase.subcategory = subcategory
                    # Keep contract-derived cases even if an LLM returns too many additions.
                    test_cases = test_cases[: self.settings.max_tests_per_call]
                    for testcase in test_cases:
                        testcase.session_id = session_id
                        testcase.unit_id = unit_id
                    if not dry_run and test_cases[len(baseline):]:
                        await test_case_repository.bulk_upsert(test_cases[len(baseline):])
                    persisted_cases = await test_case_repository.list_by_session(
                        session_id, endpoint_id=endpoint["endpoint_id"], category=category
                    ) if session_id else []
                    response_tokens = next((case.metadata.tokens_used for case in test_cases if case.metadata.generated_by != "deterministic"), 0)
                    if response_tokens is None:
                        unknown_token_units += 1
                    else:
                        tokens += response_tokens
                    from app.agents.suite_review import validate_case
                    eligible_cases = [case for case in test_cases if not validate_case(
                        {**case.model_dump(), "id": "generation-preview"}, endpoint, self._intensity(session_id)
                    )]
                    await record_validation(test_cases)
                    if not eligible_cases:
                        error = "No generated case passed contract and safety validation"
                        if unit:
                            await generation_unit_repository.finish(
                                ObjectId(unit_id), status="failed", error_code="no_valid_cases", error=error,
                                tokens=response_tokens,
                                test_case_ids=[str(tc.id) for tc in persisted_cases if tc.unit_id == unit_id],
                            )
                        async with progress_lock:
                            done += 1
                            failed += 1
                        errors.append(f"{category}/{subcategory} {endpoint['endpoint_id']}: {error}")
                        await report(category, "progress", f"Unit failed: {endpoint['endpoint_id']} · {error}",
                                     {"done": done, "failed": failed, "total": total, "error_code": "no_valid_cases"})
                        return
                    if unit:
                        await generation_unit_repository.finish(
                            ObjectId(unit_id), status="done", tokens=response_tokens,
                            test_case_ids=[str(tc.id) for tc in persisted_cases if tc.unit_id == unit_id],
                        )
                    elapsed = int((datetime.now(UTC) - started).total_seconds() * 1000)
                    provider_name = next((case.metadata.generated_by for case in test_cases if case.metadata.generated_by != "deterministic"), "deterministic" if test_cases else None)
                    await report(category, "progress", f"Generated {len(test_cases)} tests: {endpoint['endpoint_id']} · {category}/{subcategory}", {"provider": provider_name, "model": model or self.model, "tokens": response_tokens, "latency_ms": elapsed})
                    async with progress_lock:
                        done += 1
                        await report(category, "progress", f"Generation progress {done}/{total}", {"done": done, "failed": failed, "total": total})
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    if not call_task.done():
                        call_task.cancel()
                        await asyncio.gather(call_task, return_exceptions=True)
                    # Contract-derived cases remain useful and safe when the
                    # optional AI enhancement is unavailable or malformed.
                    if baseline and self.settings.ai_failure_policy == "deterministic" and isinstance(exc, (ProviderError, ValueError, TimeoutError)):
                        persisted_cases = await test_case_repository.list_by_session(
                            session_id, endpoint_id=endpoint["endpoint_id"], category=category
                        ) if session_id else []
                        if unit:
                            await generation_unit_repository.finish(
                                ObjectId(unit_id), status="failed", tokens=0, error_code="ai_degraded", error="AI generation failed; deterministic cases were retained",
                                test_case_ids=[str(tc.id) for tc in persisted_cases if tc.unit_id == unit_id],
                            )
                        async with progress_lock:
                            done += 1
                            failed += 1
                        errors.append(f"{category}/{subcategory} {endpoint['endpoint_id']}: AI generation failed; deterministic cases retained")
                        await report(category, "progress", f"Saved {len(deterministic_cases)} contract-derived tests after AI fallback: {endpoint['endpoint_id']}", {"done": done, "failed": failed, "total": total, "fallback": "deterministic"})
                        logger.warning("AI generation fell back to contract-derived cases", endpoint_id=endpoint["endpoint_id"], category=category, error_type=type(exc).__name__)
                        return
                    failed += 1
                    error_code = getattr(exc, "code", "unit_error")
                    error = f"Generation failed ({error_code})"
                    errors.append(f"{category}/{subcategory} {endpoint['endpoint_id']}: {error}")
                    if unit:
                        await generation_unit_repository.finish(ObjectId(unit_id), status="failed", error_code=error_code, error=error)
                    async with progress_lock:
                        done += 1
                    await report(category, "progress", f"Unit failed: {endpoint['endpoint_id']} · {error}", {
                        "done": done, "failed": failed, "total": total,
                        "provider": getattr(getattr(exc, "provider", None), "value", None),
                        "model": model or self.model,
                        "error_code": error_code,
                    })
                    logger.warning("Generation unit failed", unit_id=unit_id, endpoint_id=endpoint["endpoint_id"], category=category, error=error)
                finally:
                    if not call_task.done():
                        call_task.cancel()
                        await asyncio.gather(call_task, return_exceptions=True)
                    if cancel_task:
                        cancel_task.cancel()
                        await asyncio.gather(cancel_task, return_exceptions=True)

        results = await asyncio.gather(*(generate_one(*unit) for unit in units), return_exceptions=True)
        if any(isinstance(result, asyncio.CancelledError) for result in results):
            raise asyncio.CancelledError
        unexpected = next((result for result in results if isinstance(result, BaseException)), None)
        if unexpected:
            raise unexpected

        summary = {"total": total, "done": total - failed, "failed": failed, "coverage": (total - failed) / total}
        if session_id and not dry_run:
            expected_units = {str(unit["_id"]) for _, _, _, unit, _ in units if unit}
            persisted = await generation_unit_repository.list_for_session(session_id)
            summary = summarize_units([unit for unit in persisted if str(unit["_id"]) in expected_units])
        return {
            **summary,
            "tokens": None if unknown_token_units else tokens,
            "unknown_token_units": unknown_token_units,
            "errors": errors,
            "root_cause": errors[0] if errors else None,
        }

    def _session_value(self, session_id: str | None, key: str, fallback):
        if not session_id:
            return fallback
        # Values are set on the orchestrator by the session worker, without exposing
        # credentials or adding a second database query per unit.
        return getattr(self, f"_session_{key}", fallback)

    def _intensity(self, session_id: str | None) -> str:
        return self._session_value(session_id, "intensity", "standard")

    def _mode(self, session_id: str | None) -> str:
        return self._session_value(session_id, "mode", "local")

    async def close(self) -> None:
        await self.ai_orchestrator.close()
