"""Test generation orchestration.

Default (``AI_GENERATION_STRATEGY=gap_based``) is endpoint-centric:

1. evaluate the deterministic check catalogue for the endpoint;
2. generate and validate a contract-derived baseline and persist it;
3. compute the check-level coverage matrix and the open, executable gaps;
4. only if gaps remain (and AI is enabled), retrieve compact knowledge once,
   consult the validated-template cache, and otherwise make at most
   ``AI_MAX_CALLS_PER_ENDPOINT`` bounded structured requests;
5. validate, de-duplicate and persist additional cases and update coverage.

``legacy_category`` keeps the pre-V2.2 per-category behaviour for benchmarks.
"""
from __future__ import annotations

import asyncio
from collections import Counter, defaultdict
from collections.abc import Awaitable, Callable
from contextlib import contextmanager
from datetime import UTC, datetime
from time import perf_counter

import structlog
from bson import ObjectId

from app.ai import create_orchestrator
from app.ai.providers.base import ProviderError
from app.config import get_settings
from app.db.repositories import generation_unit_repository
from app.generators.cache import GenerationCache, cache_key_fields, cacheable
from app.generators.catalogue import CATALOGUE_VERSION
from app.generators.coverage import build_category_coverage, build_matrix, coverage_gaps
from app.generators.deterministic import DeterministicGenerator
from app.generators.enhancer import PROMPT_VERSION, EndpointEnhancer
from app.generators.functional import EdgeGenerator, FunctionalGenerator, MalformedGenerator, SecurityGenerator
from app.generators.policy import summarize_units
from app.parsers import extract_endpoints

logger = structlog.get_logger()
ENDPOINT_UNIT = "endpoint"
TIMING_KEYS = ("specification_normalization_ms", "context_building_ms", "embedding_initialization_ms", "retrieval_ms",
               "planning_ms", "deterministic_generation_ms", "baseline_validation_ms", "coverage_gap_analysis_ms",
               "ai_queue_wait_ms", "ai_inference_ms", "final_validation_ms", "database_write_ms", "total_generation_ms")


class Timings:
    """Cumulative stage timings. Concurrent units add up, so stage sums can exceed wall time."""

    def __init__(self, enabled: bool = True) -> None:
        self.enabled = enabled
        self.values: dict[str, float] = defaultdict(float)

    @contextmanager
    def measure(self, name: str):
        started = perf_counter()
        try:
            yield
        finally:
            if self.enabled:
                self.values[name] += (perf_counter() - started) * 1000

    def add(self, name: str, value_ms: float | None) -> None:
        if self.enabled and value_ms is not None:
            self.values[name] += value_ms

    def as_dict(self) -> dict:
        return {key: round(self.values[key], 3) for key in TIMING_KEYS if key in self.values}


def _case_data(case) -> dict:
    data = case.model_dump()
    data["id"] = str(getattr(case, "id", None) or "generation-preview")
    return data


def _reasons(reasons: dict) -> list[dict]:
    return [{"fingerprint": key, "errors": _safe_validation_errors(value)} for key, value in list(reasons.items())[:50]]


def _safe_validation_errors(errors: list[str]) -> list[str]:
    """Persist non-sensitive categories, never model- or fixture-supplied text."""
    categories = []
    for error in errors:
        text = str(error).lower()
        if "fixture" in text:
            category = "A verified fixture is required or invalid."
        elif "identity" in text or "credential" in text or "authentication" in text:
            category = "The required identity or credentials are unavailable or invalid."
        elif "unsupported" in text or "cannot automatically validate" in text:
            category = "This case contains an unsupported constraint or operation."
        else:
            category = "The case failed contract or safety validation; review it before approval."
        if category not in categories:
            categories.append(category)
    return categories


async def _race_cancel(coroutine, cancel_token):
    """Await ``coroutine`` unless the session is cancelled first."""
    task = asyncio.ensure_future(coroutine)
    if cancel_token is None:
        return await task
    waiter = asyncio.ensure_future(cancel_token.wait())
    try:
        done, _ = await asyncio.wait({task, waiter}, return_when=asyncio.FIRST_COMPLETED)
        if waiter in done:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            raise asyncio.CancelledError
        return task.result()
    finally:
        for item in (task, waiter):
            if not item.done():
                item.cancel()
        await asyncio.gather(task, waiter, return_exceptions=True)


class GenerationOrchestrator:
    def __init__(self, primary_provider: str | None = None, model: str | None = None, api_key: str | None = None, *,
                 session_id: str | None = None, rag_service=None, generation_cache: GenerationCache | None = None,
                 ai_budget=None):
        if session_id and ai_budget is not None:
            raise ValueError("A generation worker cannot have both session and standalone AI budgets")
        self.model = model
        self.settings = get_settings()
        self.ai_orchestrator = create_orchestrator(primary_provider=primary_provider, model=model, api_key=api_key, session_id=session_id)
        if ai_budget is not None and self.settings.ai_enabled:
            self.ai_orchestrator.budget = ai_budget
        # Category generators are used only by the ``legacy_category`` benchmark strategy.
        self.generators = {
            "functional": FunctionalGenerator(self.ai_orchestrator),
            "edge": EdgeGenerator(self.ai_orchestrator),
            "malformed": MalformedGenerator(self.ai_orchestrator),
            "security": SecurityGenerator(self.ai_orchestrator),
        }
        self.deterministic = DeterministicGenerator()
        self.enhancer = EndpointEnhancer(self.ai_orchestrator)
        self._rag = rag_service
        self.cache = generation_cache or GenerationCache(ttl_seconds=self.settings.generation_cache_ttl_seconds,
                                                         enabled=getattr(self.settings, "generation_cache_enabled", True))
        self.timings = Timings(getattr(self.settings, "pipeline_timing_enabled", True))
        self.counters: Counter = Counter()

    @property
    def rag(self):
        if self._rag is None:
            from app.rag.service import get_rag_service
            self._rag = get_rag_service()
        return self._rag

    @property
    def strategy(self) -> str:
        return getattr(self.settings, "ai_generation_strategy", "gap_based")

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
        context=None,
        force_regenerate: bool = False,
        selected_endpoint_id: str | None = None,
        regeneration_category: str | None = None,
        regeneration_categories: list[str] | None = None,
        regeneration_checks: list[str] | None = None,
        force_deterministic: bool = False,
    ) -> dict:
        if self.strategy == "legacy_category" and selected_endpoint_id is not None:
            raise ValueError("Targeted regeneration is unavailable for the legacy generation strategy")
        if self.strategy == "legacy_category":
            return await self._generate_legacy(spec_id, user_id, categories, prompt_version=prompt_version,
                                               dry_run=dry_run, model=model, progress_callback=progress_callback,
                                               plan=plan, session_id=session_id, only_failed=only_failed,
                                               cancel_token=cancel_token)
        from app.assessment.context import build_assessment_context
        from app.db.repositories import spec_repository

        wall = perf_counter()
        spec_obj_id = ObjectId(spec_id)
        with self.timings.measure("specification_normalization_ms"):
            spec = await spec_repository.get_by_id(spec_obj_id, ObjectId(user_id))
            if not spec or not spec.parsed_spec:
                raise ValueError("Spec not found or not parsed")
        knowledge_version = None
        if self.settings.rag_enabled and self.settings.ai_enabled and self.strategy != "deterministic_only":
            try:
                knowledge_version = await self.rag.knowledge_version()
            except Exception as exc:
                logger.warning("Knowledge version unavailable", error_type=type(exc).__name__)
        with self.timings.measure("context_building_ms"):
            if context is None:
                session_doc = None
                if session_id and not dry_run:
                    from app.db.mongo import get_collection
                    session_doc = await get_collection("sessions").find_one({"_id": ObjectId(session_id)})
                context = build_assessment_context(session_doc, spec, user_id=str(user_id), plan=plan,
                                                   categories=categories, knowledge_version=knowledge_version,
                                                   settings=self.settings)
        validation = context.validation_context()
        endpoints = context.normalized_endpoints
        scope = [endpoint_id for endpoint_id in context.approved_scope if endpoint_id in endpoints]
        if selected_endpoint_id is not None:
            if selected_endpoint_id not in scope or regeneration_category not in context.approved_scope[selected_endpoint_id]:
                raise ValueError("Requested regeneration is outside the approved plan")
            scope = [selected_endpoint_id]
        if not scope:
            raise ValueError("Approved plan contains no supported generation units")

        total = len(scope)
        progress = {"done": 0, "failed": 0, "degraded": 0}
        errors: list[str] = []
        records: list[dict] = []
        progress_lock = asyncio.Lock()
        concurrency = self.settings.generation_concurrency
        if self._mode(session_id) == "online":
            concurrency = min(concurrency, self.settings.online_max_concurrency)
        semaphore = asyncio.Semaphore(max(1, concurrency))

        async def report(category: str, status: str, message: str, metrics: dict | None = None) -> None:
            if progress_callback:
                await progress_callback(category, status, message, metrics or {})

        async def run_unit(endpoint_id: str) -> None:
            record = await self._endpoint_unit(
                endpoint=endpoints[endpoint_id], context=context, validation=validation, spec_obj_id=spec_obj_id,
                session_id=session_id, user_id=str(user_id), dry_run=dry_run, only_failed=only_failed,
                cancel_token=cancel_token, semaphore=semaphore, report=report, force_regenerate=force_regenerate,
                knowledge_version=knowledge_version, regeneration_category=regeneration_category,
                regeneration_categories=regeneration_categories, regeneration_checks=regeneration_checks,
                force_deterministic=force_deterministic)
            async with progress_lock:
                records.append(record)
                progress["done"] += 1
                if record.get("status") == "failed":
                    progress["failed"] += 1
                if record.get("status") == "degraded":
                    progress["degraded"] += 1
                if record.get("error"):
                    errors.append(f"{endpoint_id}: {record['error']}")
                unit_metrics = self.metrics(records)
                await report(ENDPOINT_UNIT, "progress", f"Generation progress {progress['done']}/{total}",
                             {"done": progress["done"], "failed": progress["failed"], "total": total,
                              "degraded": progress["degraded"], "generated_cases": unit_metrics["generated_cases"],
                              "validated_cases": unit_metrics["validated_cases"],
                              "rejected_cases": unit_metrics["rejected_cases"],
                              "error_code": record.get("error_code")})

        results = await asyncio.gather(*(run_unit(endpoint_id) for endpoint_id in scope), return_exceptions=True)
        if any(isinstance(result, asyncio.CancelledError) for result in results):
            raise asyncio.CancelledError
        unexpected = next((result for result in results if isinstance(result, BaseException)), None)
        if unexpected:
            raise unexpected

        if session_id and not dry_run and context.resource_relationships and selected_endpoint_id is None:
            try:
                await self._build_workflows(context=context, validation=validation, spec_obj_id=spec_obj_id,
                                            session_id=session_id, report=report)
            except Exception as exc:
                errors.append(f"workflows: {type(exc).__name__}")
                logger.warning("Workflow construction failed", error_type=type(exc).__name__)

        self.timings.add("total_generation_ms", (perf_counter() - wall) * 1000)
        if self._rag is not None and self.counters["retrieval_operations"]:
            self.timings.add("embedding_initialization_ms", getattr(self._rag, "embedding_initialization_ms", None))
        if session_id and not dry_run:
            persisted = await generation_unit_repository.list_for_session(session_id)
            units = [unit for unit in persisted if unit.get("category") == ENDPOINT_UNIT]
        else:
            units = records
        summary = summarize_units(units)
        token_values = [unit.get("tokens") for unit in units if unit.get("ai_calls")]
        return {
            **summary,
            "degraded": sum(unit.get("status") == "degraded" for unit in units),
            "tokens": None if any(value is None for value in token_values) else sum(token_values),
            "unknown_token_units": sum(value is None for value in token_values),
            "errors": errors, "root_cause": errors[0] if errors else None,
            "strategy": self.strategy, "metrics": self.metrics(units),
        }

    def metrics(self, units: list[dict]) -> dict:
        """Metrics recomputed from unit records (never accumulated across retries)."""
        from app.generators.coverage import summarize
        entries = [entry for unit in units for entry in unit.get("coverage") or []]
        accepted: set = set()
        rejected: set = set()
        for unit in units:
            accepted |= set((unit.get("validation") or {}).get("accepted", []))
            rejected |= set((unit.get("validation") or {}).get("rejected", []))
        rejected -= accepted
        counters: Counter = Counter()
        for unit in units:
            counters.update({key: unit.get(key) or 0 for key in (
                "ai_calls", "generated_cases", "duplicate_cases", "retrieval_operations", "retrieval_cache_hits",
                "generation_cache_hits", "generation_cache_lookups")})
        lookups = counters["generation_cache_lookups"]
        timings: dict[str, float] = defaultdict(float)
        for unit in units:
            for key, value in (unit.get("timings") or {}).items():
                timings[key] += value
        for key, value in self.timings.as_dict().items():
            if key in {"specification_normalization_ms", "context_building_ms", "total_generation_ms",
                       "embedding_initialization_ms"}:
                timings[key] = value
        token_values = [unit.get("tokens") for unit in units if unit.get("ai_calls")]
        prompt_tokens = [unit.get("prompt_tokens") for unit in units if unit.get("ai_calls")]
        completion_tokens = [unit.get("completion_tokens") for unit in units if unit.get("ai_calls")]
        retrievals = counters["retrieval_operations"]
        return {
            **summarize(entries), "strategy": self.strategy, "generation_units": len(units),
            "generated_cases": counters["generated_cases"], "validated_cases": len(accepted),
            "rejected_cases": len(rejected),
            "validation_acceptance_rate": round(100 * len(accepted) / (len(accepted) + len(rejected)), 2)
            if (accepted or rejected) else None,
            "duplicate_cases": counters["duplicate_cases"], "ai_calls": counters["ai_calls"],
            # Standalone and dry-run generation has no session ledger. Do not
            # present unit-level successful responses as durable provider attempts.
            "provider_metrics_source": "unavailable", "provider_attempts": None,
            "completed_provider_calls": None, "failed_provider_calls": None, "unresolved_provider_calls": None,
            "provider_retries": None, "fallback_calls": None, "actual_reported_tokens": None,
            "unresolved_usage_attempts": None, "unresolved_token_reservations": None,
            "retrieval_operations": retrievals, "retrieval_cache_hits": counters["retrieval_cache_hits"],
            "retrieval_cache_hit_rate": round(counters["retrieval_cache_hits"] / retrievals, 4) if retrievals else None,
            "generation_cache_hits": counters["generation_cache_hits"], "generation_cache_lookups": lookups,
            "generation_cache_hit_rate": round(counters["generation_cache_hits"] / lookups, 4) if lookups else None,
            "tokens_total": None if any(v is None for v in token_values) else sum(token_values),
            "prompt_tokens": None if not prompt_tokens or any(v is None for v in prompt_tokens) else sum(prompt_tokens),
            "completion_tokens": None if not completion_tokens or any(v is None for v in completion_tokens)
            else sum(completion_tokens),
            "timings_ms": {key: round(value, 3) for key, value in timings.items()},
        }

    async def _endpoint_unit(self, *, endpoint, context, validation, spec_obj_id, session_id, user_id, dry_run,
                             only_failed, cancel_token, semaphore, report, force_regenerate, knowledge_version,
                             regeneration_category=None, regeneration_categories=None, regeneration_checks=None,
                             force_deterministic=False) -> dict:
        from app.db.repositories import test_case_repository

        endpoint_id = endpoint["endpoint_id"]
        unit = None
        if session_id and not dry_run:
            unit = await generation_unit_repository.ensure(session_id=session_id, spec_id=spec_obj_id,
                                                           endpoint_id=endpoint_id, category=ENDPOINT_UNIT,
                                                           subcategory="all")
            if unit.get("status") == "done" and not only_failed and regeneration_category is None and not regeneration_categories and not regeneration_checks:
                await report(ENDPOINT_UNIT, "progress", f"Skipped completed unit {endpoint_id}")
                return unit
            if only_failed and unit.get("status") not in {"failed", "pending", "degraded", "running"} and not unit.get("gaps") and not unit.get("failed_categories"):
                return unit
        if cancel_token and await cancel_token.cancelled():
            if unit:
                await generation_unit_repository.finish(unit["_id"], status="cancelled", error="Session cancelled")
            raise asyncio.CancelledError
        unit_id = str(unit["_id"]) if unit else None
        timings = Timings(self.timings.enabled)
        record: dict = {"endpoint_id": endpoint_id, "category": ENDPOINT_UNIT, "status": "running", "ai_calls": 0,
                        "tokens": 0, "prompt_tokens": None, "completion_tokens": None, "generated_cases": 0,
                        "duplicate_cases": 0, "retrieval_operations": 0, "retrieval_cache_hits": 0,
                        "generation_cache_hits": 0, "generation_cache_lookups": 0, "error": None, "error_code": None,
                        "strategy": self.strategy, "ai_rejection_diagnostics": {"raw_model_scenarios": 0,
                        "structurally_rejected": 0, "semantically_rejected": 0, "uninspected_scenarios": 0,
                        "unknown_responses": 0, "reason_counts": {}}}
        queued = perf_counter()
        async with semaphore:
            timings.add("ai_queue_wait_ms", (perf_counter() - queued) * 1000)
            if unit:
                await generation_unit_repository.start(unit["_id"])
            full_checks = context.checks_for(endpoint_id)
            checks = list(full_checks)
            preserved_coverage = []
            target_cats = set(regeneration_categories or ([] if regeneration_category is None else [regeneration_category]))
            if target_cats:
                preserved_coverage = [item for item in (unit or {}).get("coverage", [])
                                      if item.get("category") not in target_cats]
                checks = [check for check in checks if check.category in target_cats]
            if regeneration_checks:
                wanted_checks = set(regeneration_checks)
                preserved_coverage = [item for item in (unit or {}).get("coverage", [])
                                      if item.get("check_id") not in wanted_checks]
                checks = [check for check in checks if check.check_id in wanted_checks]
            with timings.measure("deterministic_generation_ms"):
                deterministic = self.deterministic.generate_for_checks(spec_id=spec_obj_id, endpoint=endpoint,
                                                                       checks=checks, fixtures=context.declared_fixtures)
            baseline = deterministic.cases
            for case in baseline:
                case.session_id, case.unit_id = session_id, unit_id
            new_baseline = baseline
            # An interrupted/degraded endpoint can already contain AI batches
            # from an earlier attempt. Rehydrate those durable cases before
            # calculating gaps; otherwise a retry drops their coverage and may
            # regenerate or overwrite already accepted work. Targeted suite
            # regeneration uses the same preservation rule.
            retrying_unit = bool(unit and (unit.get("attempts", 0) or
                                         unit.get("status") in {"failed", "degraded", "running"}))
            if session_id and not dry_run and (target_cats or regeneration_checks or retrying_unit):
                existing_cases = await test_case_repository.list_by_session(session_id, endpoint_id=endpoint_id)
                existing_keys = {(case.category, case.subcategory, case.metadata.request_hash) for case in existing_cases}
                new_baseline = [case for case in baseline if
                                (case.category, case.subcategory, case.metadata.request_hash) not in existing_keys]
                # Stored AI coverage labels are claims, not proof. Re-evaluate
                # them against the current contract and prerequisites in memory
                # without changing the persisted historical case.
                from app.generators.coverage import attribute_ai_case
                for index, case in enumerate(existing_cases):
                    if case.metadata.generated_by == "deterministic" or (target_cats and case.category not in target_cats):
                        continue
                    safe_case = case.model_copy(deep=True)
                    verified, unverified = attribute_ai_case(safe_case, checks, endpoint)
                    safe_case.metadata.coverage_check_ids = verified
                    safe_case.metadata.generation["verified_coverage_check_ids"] = verified
                    safe_case.metadata.generation["unverified_coverage_check_ids"] = list(dict.fromkeys(
                        (safe_case.metadata.generation.get("unverified_coverage_check_ids") or []) + unverified))
                    existing_cases[index] = safe_case
                baseline = existing_cases + new_baseline
            new_baseline_objects = {id(case) for case in new_baseline}
            accepted: set = set()
            rejected: set = set()
            rejection_reasons: dict = {}
            with timings.measure("baseline_validation_ms"):
                for case in baseline:
                    problems = validation.validate(_case_data(case))
                    # Existing cases may belong to an approved revision; only
                    # annotate newly generated objects before insertion.
                    if id(case) in new_baseline_objects:
                        case.validation_status = "invalid" if problems else "valid"
                        case.validation_errors = _safe_validation_errors(problems)
                    (rejected if problems else accepted).add(case.metadata.request_hash)
                    if problems:
                        rejection_reasons[case.metadata.request_hash] = problems
            if new_baseline and not dry_run:
                with timings.measure("database_write_ms"):
                    await test_case_repository.bulk_upsert(new_baseline)
            record["generated_cases"] += len(new_baseline)
            await report(ENDPOINT_UNIT, "progress", f"Saved deterministic baseline: {len(new_baseline)} cases for {endpoint_id}",
                         {"baseline_cases": len(new_baseline), "unit_id": unit_id, "publish": True})
            with timings.measure("coverage_gap_analysis_ms"):
                matrix = build_matrix(checks, baseline, accepted)
                gaps = coverage_gaps(matrix, checks, strategy=self.strategy)
            if unit:
                await self._persist_unit(unit, accepted=accepted, rejected=rejected, matrix=matrix, gaps=gaps,
                                         notes=deterministic.notes, reasons=rejection_reasons,
                                         preserved_coverage=preserved_coverage)
            ai_cases: list = []
            ai_attempted = (
                bool(gaps)
                and not force_deterministic
                and self.settings.ai_enabled
                and self.strategy in {"gap_based", "comprehensive"}
                and self.settings.ai_max_calls_per_endpoint > 0
                and self.settings.ai_max_additional_cases_per_endpoint > 0
            )
            failed_cats: set[str] = set()
            activity = {"stage": "generation", "purpose": "generation", "unit_id": unit_id, "endpoint_id": endpoint_id,
                        "method": "none", "status": "disabled" if not self.settings.rag_enabled else "not_needed",
                        "cache_hit": None, "sources_queried": [], "warnings": [], "passages": []}
            if not ai_attempted:
                reason = ("deterministic fallback requested" if force_deterministic
                          else "no open coverage gaps" if not gaps
                          else "AI disabled" if not self.settings.ai_enabled
                          else f"strategy {self.strategy}")
                await report(ENDPOINT_UNIT, "progress", f"Skipped AI enhancement for {endpoint_id}: {reason}",
                             {"publish": True, "ai_skipped": True, "gaps": len(gaps)})
            else:
                try:
                    uncovered = {entry.check_id for entry in matrix if not entry.validated_case_ids}
                    await self._enhance(endpoint=endpoint, context=context, validation=validation, uncovered=uncovered,
                                                   spec_obj_id=spec_obj_id, session_id=session_id, unit_id=unit_id,
                                                   user_id=user_id, gaps=gaps, checks=checks, baseline=baseline,
                                                   accepted=accepted, rejected=rejected, reasons=rejection_reasons,
                                                   record=record, timings=timings, activity=activity,
                                                   cancel_token=cancel_token, force_regenerate=force_regenerate,
                                                   knowledge_version=knowledge_version, report=report,
                                                   stored=ai_cases, unit=unit, dry_run=dry_run,
                                                   notes=deterministic.notes, preserved_coverage=preserved_coverage)
                except asyncio.CancelledError:
                    if unit:
                        await generation_unit_repository.finish(unit["_id"], status="cancelled", error="Session cancelled")
                    raise
                except (ProviderError, ValueError, TimeoutError, RuntimeError) as exc:
                    code = getattr(exc, "code", None) or ("timeout" if isinstance(exc, TimeoutError) else "ai_error")
                    record["error_code"] = code
                    failed_cats.update(gap.category for gap in gaps)
                    if accepted and self.settings.ai_failure_policy == "deterministic":
                        record["status"] = "degraded"
                        record["error"] = "AI enhancement failed; deterministic cases retained"
                    else:
                        record["status"] = "failed"
                        record["error"] = f"AI enhancement failed ({code})"
                    await report(ENDPOINT_UNIT, "progress", f"Unit failed: {endpoint_id} · {record['error']}",
                                 {"error_code": code, "publish": True})
                    logger.warning("AI enhancement failed", endpoint_id=endpoint_id, error_type=type(exc).__name__)
            all_cases = baseline + ai_cases
            enhanced = {case.metadata.request_hash for case in ai_cases} & accepted
            matrix = build_matrix(checks, all_cases, accepted)
            gaps = coverage_gaps(matrix, checks, strategy=self.strategy)
            full_matrix = build_matrix(full_checks, all_cases, accepted)
            selected_cats = list(dict.fromkeys(
                (getattr(context, "approved_scope", {}) or {}).get(endpoint_id)
                or [c.category for c in full_checks]
            ))
            cat_cov = build_category_coverage(full_checks, full_matrix, selected_cats, failed_categories=failed_cats)
            uncovered_checks = [e.check_id for e in full_matrix if e.applicability_status == "applicable" and not e.validated_case_ids]
            blocked_prereqs = [{"check_id": c.check_id, "category": c.category, "status": c.status, "reason": c.reason}
                               for c in full_checks if c.status in {"requires_fixture", "requires_identity", "blocked_by_policy", "unsupported"}]
            has_executable = any(c.status == "applicable" for c in full_checks)
            if record["status"] == "running":
                if accepted:
                    record["status"] = "done"
                elif not has_executable:
                    record["status"] = "done"
                else:
                    record["status"] = "failed"
                    blocked = any(check.status in {"requires_fixture", "requires_identity"} for check in checks)
                    record["error_code"] = "requires_prerequisites" if blocked else "no_valid_cases"
                    record["error"] = ("Applicable checks require fixtures or identities" if blocked
                                       else "No generated case passed contract and safety validation")
            record.update(validation={"accepted": sorted(accepted), "rejected": sorted(rejected - accepted),
                                      "baseline": sorted(accepted - enhanced), "enhanced": sorted(enhanced)},
                          coverage=preserved_coverage + [entry.as_dict() for entry in matrix],
                          category_coverage=cat_cov,
                          failed_categories=sorted(failed_cats),
                          uncovered_checks=uncovered_checks,
                          blocked_prerequisites=blocked_prereqs,
                          planned_checks=[c.check_id for c in full_checks],
                          applicable_checks=[c.check_id for c in full_checks if c.status != "not_applicable"],
                          executable_checks=[c.check_id for c in full_checks if c.status == "applicable"],
                          gaps=[gap.check_id for gap in gaps],
                          timings=timings.as_dict(), retrieval_activity=activity, notes=deterministic.notes)
            if unit:
                persisted_ids = [str(tc.id) for tc in await test_case_repository.list_by_session(
                    session_id, endpoint_id=endpoint_id) if tc.unit_id == unit_id]
                fields = {key: record[key] for key in (
                    "validation", "coverage", "category_coverage", "failed_categories", "uncovered_checks",
                    "blocked_prerequisites", "planned_checks", "applicable_checks", "executable_checks",
                    "gaps", "timings", "retrieval_activity", "notes", "ai_calls", "prompt_tokens",
                    "completion_tokens", "generated_cases", "duplicate_cases", "retrieval_operations",
                    "retrieval_cache_hits", "generation_cache_hits", "generation_cache_lookups", "strategy")}
                fields.update(ai_selected=self.settings.ai_enabled, rejection_reasons=_reasons(rejection_reasons),
                              provider=record.get("provider"), model=record.get("model"),
                              cache_status=record.get("cache_status"),
                              ai_rejection_diagnostics=record["ai_rejection_diagnostics"])
                await generation_unit_repository.collection.update_one({"_id": unit["_id"]}, {"$set": fields})
                await generation_unit_repository.finish(unit["_id"], status=record["status"], error_code=record["error_code"],
                                                        error=record["error"], tokens=record["tokens"],
                                                        test_case_ids=persisted_ids)
            await report(ENDPOINT_UNIT, "progress",
                         f"Generated {len(all_cases)} tests: {endpoint_id} ({len(ai_cases)} AI-enhanced)",
                         {"provider": record.get("provider"), "model": record.get("model"), "tokens": record["tokens"] or 0,
                          "latency_ms": int(sum(timings.values.values())), "publish": True})
        return record

    async def _persist_unit(self, unit, *, accepted, rejected, matrix, gaps, notes, reasons, enhanced=(),
                            preserved_coverage=()) -> None:
        """Persist the validated baseline state before any optional AI work."""
        await generation_unit_repository.collection.update_one({"_id": unit["_id"]}, {"$set": {
            "validation": {"accepted": sorted(accepted), "rejected": sorted(rejected - accepted),
                           "baseline": sorted(accepted - set(enhanced)), "enhanced": sorted(enhanced)},
            "coverage": list(preserved_coverage) + [entry.as_dict() for entry in matrix], "gaps": [gap.check_id for gap in gaps],
            "notes": notes, "rejection_reasons": _reasons(reasons), "ai_selected": self.settings.ai_enabled}})

    async def _enhance(self, *, endpoint, context, validation, uncovered=frozenset(), spec_obj_id, session_id, unit_id,
                       user_id, gaps, checks,
                       baseline, accepted, rejected, reasons, record, timings, activity, cancel_token,
                       force_regenerate, knowledge_version, report, stored, unit, dry_run, notes,
                       preserved_coverage=()) -> list:
        from app.db.repositories import test_case_repository

        async def commit(candidates, *, diagnose_ai=False):
            # Validation updates coverage sets in memory. Publish them only after
            # the batch has been durably written; never claim a failed write.
            old_accepted, old_rejected = set(accepted), set(rejected)
            kept = self._accept(candidates, validation, existing, accepted, rejected, reasons, record, timings,
                                checks=checks, endpoint=endpoint)
            newly_rejected = rejected - old_rejected if diagnose_ai else set()
            rejection_codes = Counter()
            for fingerprint in newly_rejected:
                for text in _safe_validation_errors(reasons.get(fingerprint, [])):
                    code = ("fixture_required" if text.startswith("A verified fixture") else
                            "identity_unavailable" if text.startswith("The required identity") else
                            "unsupported_constraint" if text.startswith("This case contains") else "contract_or_safety")
                    rejection_codes[code] += 1
            try:
                if kept and not dry_run:
                    with timings.measure("database_write_ms"):
                        await test_case_repository.bulk_upsert(kept)
            except BaseException:
                accepted.clear(); accepted.update(old_accepted)
                rejected.clear(); rejected.update(old_rejected)
                raise
            stored.extend(kept)
            current = build_matrix(checks, baseline + stored, accepted)
            current_gaps = coverage_gaps(current, checks, strategy=self.strategy)
            if unit and not dry_run:
                await self._persist_unit(unit, accepted=accepted, rejected=rejected, matrix=current,
                                         gaps=current_gaps, notes=notes, reasons=reasons,
                                         enhanced={case.metadata.request_hash for case in stored},
                                         preserved_coverage=preserved_coverage)
            return current_gaps, len(newly_rejected), rejection_codes

        endpoint_id = endpoint["endpoint_id"]
        passages = []
        if self.settings.rag_enabled:
            topics = " ".join(dict.fromkeys(gap.reference_topics for gap in gaps))
            query = f"{endpoint['method']} {endpoint['path']} {endpoint.get('summary', '')} {topics}"
            scope = {}
            if getattr(self.settings, "rag_spec_context_enabled", False) and context.specification_id:
                # Private, owner-scoped specification passages alongside public knowledge.
                scope = {"user_id": str(context.user_id), "spec_id": str(context.specification_id),
                         "spec_hash": context.specification_hash}
            with timings.measure("retrieval_ms"):
                outcome = await self.rag.retrieve(query, purpose="generation", top_k=self.settings.rag_top_k, **scope)
            record["retrieval_operations"] += 1
            self.counters["retrieval_operations"] += 1
            record["retrieval_cache_hits"] += int(bool(outcome.cache_hit))
            activity.update(outcome.activity(stage="generation", unit_id=unit_id, endpoint_id=endpoint_id))
            passages = outcome.chunks
        snapshot = context.provider_configuration_snapshot or {}
        key_fields = cache_key_fields(
            specification_hash=context.specification_hash, endpoint=endpoint,
            applicable_check_ids=[c.check_id for c in checks if c.status == "applicable"],
            gap_ids=[gap.check_id for gap in gaps], strategy=self.strategy, provider=snapshot.get("provider"),
            model=snapshot.get("model"), prompt_version=PROMPT_VERSION, knowledge_version=knowledge_version,
            retrieved_chunk_ids=[chunk.id for chunk in passages], provider_endpoint=snapshot.get("base_url"),
            identity_context=context.available_identity_references, fixture_context=context.declared_fixtures,
            testing_strategy=getattr(context, "testing_strategy", "hybrid"),
            selected_categories=getattr(context, "approved_scope", {}).get(endpoint_id, []),
            catalogue_version=getattr(context, "catalogue_version", CATALOGUE_VERSION),
            spec_version=getattr(context, "spec_version", None),
            generation_settings={"temperature": 0.1, "response_format": "json_object",
                                 "max_output_tokens": self.settings.ai_max_output_tokens,
                                 "max_calls_per_endpoint": self.settings.ai_max_calls_per_endpoint,
                                 "max_additional_cases_per_endpoint": self.settings.ai_max_additional_cases_per_endpoint},
            validation_context=getattr(context, "execution_policy", {}),
            baseline_summary=[{"checks": ",".join(case.metadata.coverage_check_ids), "title": case.title,
                               "statuses": case.expected.accepted_statuses()} for case in baseline])
        existing = {case.metadata.request_hash for case in baseline}
        cached = None
        if not force_regenerate:
            record["generation_cache_lookups"] += 1
            cached = await self.cache.lookup(key_fields, owner=user_id)
        record["cache_status"] = "miss"
        if cached:
            from app.db.models import TestCaseCreate
            from pydantic import ValidationError
            record["generation_cache_hits"] += 1
            candidates = []
            for template in cached.get("templates") or []:
                try:
                    case = TestCaseCreate(**{**template, "spec_id": spec_obj_id, "session_id": session_id, "unit_id": unit_id})
                except (TypeError, ValidationError):
                    logger.warning("Skipping invalid cached generation template", endpoint_id=endpoint_id)
                    continue
                provenance = cached.get("provenance") or {}
                if (case.metadata.generation.get("actual_provider") != provenance.get("actual_provider")
                        or case.metadata.generation.get("actual_model") != provenance.get("actual_model")
                        or not cacheable(case, fixture_values=context.declared_fixtures.values())):
                    logger.warning("Skipping unsafe cached generation template", endpoint_id=endpoint_id)
                    continue
                case.metadata.generation.update(cache_hit=True, cached_provider=cached.get("provider"),
                                                cached_model=cached.get("model"), cached_at=str(cached.get("created_at")))
                case.metadata.generated_by = f"cache:{cached.get('provider') or 'ai'}"
                candidates.append(case)
            record.update(provider=cached.get("provider"), model=cached.get("model"))
            # Cached templates are re-validated against the current fixtures, identities, scope and policy.
            before = len(stored)
            remaining, _, _ = await commit(candidates)
            kept = stored[before:]
            record["cache_status"] = "full_hit" if not remaining else "partial_hit" if kept else "invalid_hit"
            await report(ENDPOINT_UNIT, "progress",
                         f"Reused {len(kept)} of {len(candidates)} cached validated templates for {endpoint_id}",
                         {"publish": True, "cache_hit": True})
            if not remaining:
                return stored
        else:
            remaining = list(gaps)
        budget = self.settings.ai_max_additional_cases_per_endpoint - len(stored)
        for _ in range(self.settings.ai_max_calls_per_endpoint):
            if not remaining or budget <= 0:
                break
            if cancel_token and await cancel_token.cancelled():
                raise asyncio.CancelledError
            # Uncovered checks always come first; covered ones (comprehensive only) get any remaining budget.
            requested = [gap for gap in remaining if gap.check_id in uncovered] or remaining
            call = self.enhancer.enhance(spec_id=spec_obj_id, endpoint=endpoint, gaps=requested, baseline=baseline,
                                         identities=context.available_identity_references,
                                         fixtures=context.declared_fixtures, passages=passages, max_cases=budget,
                                         knowledge_version=knowledge_version,
                                         testing_strategy=getattr(context, "testing_strategy", "hybrid"))
            started = perf_counter()
            try:
                async with asyncio.timeout(self.settings.unit_deadline_seconds):
                    result = await _race_cancel(call, cancel_token)
            except (ProviderError, ValueError, TimeoutError, RuntimeError) as exc:
                from app.generators.diagnostics import merge_diagnostics
                from app.generators.enhancer import PromptBuildError
                if isinstance(exc, PromptBuildError):
                    category = "preflight_failures"
                elif isinstance(exc, ProviderError) and exc.code in {"budget_exhausted", "budget_unavailable", "invalid_request"}:
                    category = "admission_failures"
                else:
                    # This is a failed enhancement call, not a claim about the
                    # number of actual provider attempts; the ledger records those.
                    category = "unknown_responses"
                delta = {category: 1}
                diagnostics = merge_diagnostics(record.get("ai_rejection_diagnostics"), delta)
                record["ai_rejection_diagnostics"] = diagnostics
                if unit and not dry_run:
                    await generation_unit_repository.collection.update_one({"_id": unit["_id"]},
                        {"$set": {"ai_rejection_diagnostics": diagnostics}})
                await report(ENDPOINT_UNIT, "progress", "AI generation unavailable", {"ai_rejection_delta": delta})
                raise
            timings.add("ai_inference_ms", (perf_counter() - started) * 1000)
            record["ai_calls"] += 1
            self.counters["ai_calls"] += 1
            record["tokens"] = None if result.total_tokens is None or record["tokens"] is None \
                else record["tokens"] + result.total_tokens
            if result.prompt_tokens is not None:
                record["prompt_tokens"] = (record["prompt_tokens"] or 0) + result.prompt_tokens
            if result.completion_tokens is not None:
                record["completion_tokens"] = (record["completion_tokens"] or 0) + result.completion_tokens
            record.update(provider=result.provider, model=result.model)
            record["generated_cases"] += len(result.cases)
            for case in result.cases:
                case.session_id, case.unit_id = session_id, unit_id
                case.metadata.generation.update(
                    requested_provider=snapshot.get("provider"), requested_model=snapshot.get("model"),
                    fallback=(result.provider != snapshot.get("provider")
                              if result.provider and snapshot.get("provider") else None))
            before = len(stored)
            remaining, semantic_rejections, semantic_codes = await commit(result.cases, diagnose_ai=True)
            from app.generators.diagnostics import merge_diagnostics
            early = Counter(item.get("code", "invalid_structure") for item in getattr(result, "rejected", []))
            allowed_codes = {"invalid_structure", "invalid_coverage_target", "invalid_scenario_intent", "identity_mismatch",
                             "identity_unavailable", "invalid_request_method", "invalid_expected_status", "invalid_request_body"}
            early = Counter({key: count for key, count in early.items() if key in allowed_codes})
            raw = getattr(result, "raw_scenarios", 0)
            raw = raw if isinstance(raw, int) and raw >= 0 else 0
            structural_count = sum(early[key] for key in ("invalid_structure", "invalid_request_body"))
            early_semantic_count = sum(early.values()) - structural_count
            history_entries = []
            for item in getattr(result, "rejected", [])[:20]:
                code = item.get("code", "invalid_structure")
                if code not in allowed_codes:
                    code = "contract_or_safety"
                history_entries.append({
                    "generation_job_id": str(record.get("job_id") or session_id or ""),
                    "generation_unit_id": str(unit_id or ""),
                    "candidate_reference": f"cand-{endpoint_id}-{item.get('index', 0)}",
                    "safe_scenario_summary": f"Rejected candidate for {endpoint_id}",
                    "rejection_reason_code": code,
                    "validation_summary": f"Rejected during structural/contract validation ({code})",
                    "provider": str(result.provider or ""),
                    "model": str(result.model or ""),
                })
            for code, count in semantic_codes.items():
                history_entries.append({
                    "generation_job_id": str(record.get("job_id") or session_id or ""),
                    "generation_unit_id": str(unit_id or ""),
                    "candidate_reference": f"sem-{endpoint_id}-{code}",
                    "safe_scenario_summary": f"{count} candidate(s) for {endpoint_id}",
                    "rejection_reason_code": code,
                    "validation_summary": f"Rejected during semantic/safety validation ({code})",
                    "provider": str(result.provider or ""),
                    "model": str(result.model or ""),
                })
            delta = {"raw_model_scenarios": raw, "structurally_rejected": structural_count,
                     "semantically_rejected": semantic_rejections + early_semantic_count,
                     "uninspected_scenarios": max(0, raw - len(result.cases) - sum(early.values())),
                     "reason_counts": dict(early + semantic_codes),
                     "history": history_entries}
            diagnostics = merge_diagnostics(record.get("ai_rejection_diagnostics"), delta)
            record["ai_rejection_diagnostics"] = diagnostics
            if unit and not dry_run:
                await generation_unit_repository.collection.update_one({"_id": unit["_id"]},
                    {"$set": {"ai_rejection_diagnostics": diagnostics}})
            await report(ENDPOINT_UNIT, "progress", "AI candidate diagnostics recorded", {"ai_rejection_delta": delta})
            newly = stored[before:]
            budget -= len(newly)
            covered = {check for case in newly for check in case.metadata.coverage_check_ids}
            uncovered = set(uncovered) - covered
            if not result.cases:
                break
        if stored:
            await self.cache.store(key_fields, owner=user_id, cases=stored, provider=record.get("provider"),
                                   model=record.get("model"), fixture_values=context.declared_fixtures.values())
        await report(ENDPOINT_UNIT, "progress",
                     f"Enhanced {endpoint_id}: {len(stored)} validated AI cases for {len(gaps)} gaps",
                     {"publish": True, "provider": record.get("provider"), "model": record.get("model")})
        return stored

    @staticmethod
    def _accept(cases, validation, existing, accepted, rejected, reasons, record, timings, *, checks=(), endpoint=None) -> list:
        kept = []
        with timings.measure("final_validation_ms"):
            for case in cases:
                fingerprint = case.metadata.request_hash
                if fingerprint in existing:
                    record["duplicate_cases"] += 1
                    continue
                existing.add(fingerprint)
                problems = validation.validate(_case_data(case))
                if problems:
                    rejected.add(fingerprint)
                    reasons[fingerprint] = problems
                    continue
                case.validation_status = "valid"
                case.validation_errors = []
                from app.generators.coverage import attribute_ai_case
                verified, unverified = attribute_ai_case(case, checks, endpoint or {})
                case.metadata.coverage_check_ids = verified
                case.metadata.generation["verified_coverage_check_ids"] = verified
                case.metadata.generation["unverified_coverage_check_ids"] = list(dict.fromkeys(
                    (case.metadata.generation.get("unverified_coverage_check_ids") or []) + unverified))
                accepted.add(fingerprint)
                kept.append(case)
        return kept

    async def _workflow_cleanup(self, *, context, validation, spec_obj_id, session_id, unit_id, rel, setup, dependent,
                                workflow_id):
        """A DELETE step for the created resource, only when an explicit link documents it and it is in scope."""
        from app.db.repositories import test_case_repository
        from app.executor.workflows import validate_workflow_suite
        from app.generators.catalogue import CHECKS, CheckApplicability, success_codes
        from app.generators.workflows import ResourceRelationship

        endpoints = context.normalized_endpoints
        for raw in context.resource_relationships:
            other = ResourceRelationship(**raw)
            target = endpoints.get(other.consumer_endpoint_id)
            if (other.producer_endpoint_id != rel.producer_endpoint_id or other.source_pointer != rel.source_pointer
                    or not target or target.get("method") != "DELETE" or not success_codes(target)
                    or "functional" not in context.approved_scope.get(other.consumer_endpoint_id, [])):
                continue
            check = CheckApplicability(check_id="functional.documented_success", endpoint_id=other.consumer_endpoint_id,
                                       category="functional", status="applicable", reason="workflow cleanup",
                                       evidence_requirements=list(CHECKS["functional.documented_success"].evidence_requirements))
            cases = self.deterministic.generate_for_checks(
                spec_id=spec_obj_id, endpoint=target, checks=[check],
                fixtures={**context.declared_fixtures, other.parameter: "{{" + rel.variable + "}}"}).cases
            if not cases:
                return None
            cleanup = cases[0]
            cleanup.subcategory = "workflow_cleanup"
            cleanup.title = f"Workflow cleanup: {cleanup.title} ({other.consumer_endpoint_id})"
            # The cleanup step exercises the DELETE operation's documented success response.
            covered = [c.check_id for c in context.checks_for(other.consumer_endpoint_id)
                       if c.check_id in {"functional.documented_success", "functional.response_contract"}
                       and c.status in {"applicable", "requires_fixture"} and set(c.required_fixtures) <= {other.parameter}]
            cleanup.metadata.coverage_check_ids = covered
            cleanup.metadata.depends_on = [str(setup.id)]       # only if the resource was created
            cleanup.metadata.run_after = [str(dependent.id)]    # after the dependent step, whatever its outcome
            cleanup.metadata.workflow_id = workflow_id
            cleanup.metadata.required_fixtures = []
            cleanup.metadata.request_hash += f":cleanup:{rel.variable}"
            target_unit = await generation_unit_repository.ensure(session_id=session_id, spec_id=spec_obj_id,
                                                                  endpoint_id=other.consumer_endpoint_id,
                                                                  category=ENDPOINT_UNIT, subcategory="all")
            cleanup.session_id, cleanup.unit_id = session_id, str(target_unit["_id"])
            suite = [_case_data(setup), _case_data(dependent), {**_case_data(cleanup), "id": "cleanup-preview"}]
            if validation.validate(_case_data(cleanup)) or validate_workflow_suite(suite):
                return None
            saved = await test_case_repository.upsert(cleanup)
            coverage = target_unit.get("coverage") or []
            for entry in coverage:
                if entry.get("check_id") in covered:
                    entry.setdefault("deterministic_case_ids", []).append(str(saved.id))
                    entry.setdefault("validated_case_ids", []).append(str(saved.id))
                    entry["prerequisite_status"] = "satisfied_by_workflow"
            await generation_unit_repository.collection.update_one({"_id": target_unit["_id"]}, {
                "$addToSet": {"validation.accepted": saved.metadata.request_hash,
                              "validation.baseline": saved.metadata.request_hash, "test_case_ids": str(saved.id)},
                "$pull": {"validation.rejected": saved.metadata.request_hash},
                "$set": {"coverage": coverage, "status": "done", "error": None, "error_code": None}})
            return saved
        return None

    async def _build_workflows(self, *, context, validation, spec_obj_id, session_id, report) -> None:
        """Construct setup -> dependent workflows from documented OpenAPI links only."""
        from app.db.repositories import test_case_repository
        from app.executor.workflows import validate_workflow_suite
        from app.generators.workflows import ResourceRelationship, workflow_record

        endpoints = context.normalized_endpoints
        for raw in context.resource_relationships:
            rel = ResourceRelationship(**raw)
            producer, consumer = endpoints.get(rel.producer_endpoint_id), endpoints.get(rel.consumer_endpoint_id)
            if not producer or not consumer or rel.consumer_endpoint_id not in context.approved_scope \
                    or "functional" not in context.approved_scope.get(rel.producer_endpoint_id, []) \
                    or "functional" not in context.approved_scope.get(rel.consumer_endpoint_id, []):
                continue
            if rel.parameter in context.declared_fixtures:
                continue  # a declared fixture already makes the consumer executable
            if consumer.get("method") == "DELETE":
                continue  # DELETE consumers become cleanup steps of another workflow
            consumer_checks = [c for c in context.checks_for(rel.consumer_endpoint_id)
                               if c.check_id in {"functional.documented_success", "functional.response_contract"}
                               and c.status in {"applicable", "requires_fixture"}
                               and set(c.required_fixtures) <= {rel.parameter}]
            producer_checks = [c for c in context.checks_for(rel.producer_endpoint_id)
                               if c.check_id == "functional.documented_success" and c.status == "applicable"]
            if not consumer_checks or not producer_checks:
                continue
            setup = self.deterministic.generate_for_checks(spec_id=spec_obj_id, endpoint=producer, checks=producer_checks,
                                                           fixtures=context.declared_fixtures).cases
            if not setup:
                continue
            workflow_id = f"wf-{rel.producer_endpoint_id}-{rel.consumer_endpoint_id}-{rel.parameter}"
            consumer_unit = await generation_unit_repository.ensure(session_id=session_id, spec_id=spec_obj_id,
                                                                    endpoint_id=rel.consumer_endpoint_id,
                                                                    category=ENDPOINT_UNIT, subcategory="all")
            setup_case = setup[0]
            setup_case.subcategory = "workflow_setup"
            setup_case.title = f"Workflow setup: {setup_case.title}"
            setup_case.metadata.coverage_check_ids = []
            setup_case.metadata.extract = [{"name": rel.variable, "path": rel.extract_path}]
            setup_case.metadata.workflow_id = workflow_id
            setup_case.metadata.request_hash += f":setup:{rel.variable}"
            setup_case.session_id, setup_case.unit_id = session_id, str(consumer_unit["_id"])
            if validation.validate(_case_data(setup_case)):
                continue
            saved_setup = await test_case_repository.upsert(setup_case)
            dependent = self.deterministic.generate_for_checks(
                spec_id=spec_obj_id, endpoint=consumer, checks=consumer_checks,
                fixtures={**context.declared_fixtures, rel.parameter: "{{" + rel.variable + "}}"}).cases
            if not dependent:
                await test_case_repository.delete(saved_setup.id)
                continue
            case = dependent[0]
            case.subcategory = "workflow"
            case.title = f"Workflow: {case.title} using {rel.producer_endpoint_id}"
            case.metadata.depends_on = [str(saved_setup.id)]
            case.metadata.workflow_id = workflow_id
            case.metadata.required_fixtures = []
            case.metadata.request_hash += f":workflow:{rel.variable}"
            case.session_id, case.unit_id = session_id, str(consumer_unit["_id"])
            suite = [_case_data(saved_setup), {**_case_data(case), "id": "workflow-preview"}]
            if validation.validate(_case_data(case)) or validate_workflow_suite(suite):
                await test_case_repository.delete(saved_setup.id)
                continue
            saved = await test_case_repository.upsert(case)
            record = workflow_record(rel, str(saved_setup.id), str(saved.id))
            fingerprints = [saved_setup.metadata.request_hash, saved.metadata.request_hash]
            cleanup = await self._workflow_cleanup(context=context, validation=validation, spec_obj_id=spec_obj_id,
                                                   session_id=session_id, unit_id=str(consumer_unit["_id"]), rel=rel,
                                                   setup=saved_setup, dependent=saved, workflow_id=workflow_id)
            if cleanup is not None:
                record["approved_cleanup_steps"] = [str(cleanup.id)]  # recorded on the DELETE endpoint's unit
            coverage = consumer_unit.get("coverage") or []
            for entry in coverage:
                if entry.get("check_id") in case.metadata.coverage_check_ids:
                    entry.setdefault("deterministic_case_ids", []).append(str(saved.id))
                    entry.setdefault("validated_case_ids", []).append(str(saved.id))
                    entry["prerequisite_status"] = "satisfied_by_workflow"
            await generation_unit_repository.collection.update_one({"_id": consumer_unit["_id"]}, {
                "$addToSet": {"validation.accepted": {"$each": fingerprints}, "validation.baseline": {"$each": fingerprints},
                              "workflows": record, "test_case_ids": {"$each": [str(saved_setup.id), str(saved.id)]}},
                "$pull": {"validation.rejected": {"$in": fingerprints}},
                "$set": {"coverage": coverage, "status": "done", "error": None, "error_code": None}})
            await report(ENDPOINT_UNIT, "progress", f"Constructed workflow {record['workflow_id']} from {record['source']}",
                         {"publish": True})

    async def _generate_legacy(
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
                        from app.agents.suite_review import validate_case
                        for case in new_baseline:
                            problems = validate_case({**case.model_dump(), "id": "generation-preview"},
                                                     endpoint, self._intensity(session_id))
                            case.validation_status = "invalid" if problems else "valid"
                            case.validation_errors = _safe_validation_errors(problems)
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
                        from app.agents.suite_review import validate_case
                        for case in test_cases[len(baseline):]:
                            problems = validate_case({**case.model_dump(), "id": "generation-preview"},
                                                     endpoint, self._intensity(session_id))
                            case.validation_status = "invalid" if problems else "valid"
                            case.validation_errors = _safe_validation_errors(problems)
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
