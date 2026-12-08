import asyncio
from datetime import UTC, datetime

import structlog
from bson import ObjectId

from app.config import get_settings
from app.db.models import AuthConfig, RunConfig, RunSummary, TestCaseInDB, TestResultBase
from app.db.repositories import result_repository, run_repository, test_case_repository
from app.executor.metrics import execution_metrics
from app.executor.evidence import undispatched
from app.executor.engine import TestExecutor

logger = structlog.get_logger()

OWASP_API_TOP_10 = {
    "API1:2023": "Broken Object Level Authorization",
    "API2:2023": "Broken Authentication",
    "API3:2023": "Broken Object Property Level Authorization",
    "API4:2023": "Unrestricted Resource Consumption",
    "API5:2023": "Broken Function Level Authorization",
    "API6:2023": "Unrestricted Access to Sensitive Business Flows",
    "API7:2023": "Server Side Request Forgery",
    "API8:2023": "Security Misconfiguration",
    "API9:2023": "Improper Inventory Management",
    "API10:2023": "Unsafe Consumption of APIs",
}


def build_owasp_coverage(selected_cases: list, persisted_results: list) -> list[dict]:
    """Count cases with evidence once, even when multiple result rows exist."""
    coverage = []
    for category_id, category_name in OWASP_API_TOP_10.items():
        applicable = {str(case.id): case for case in selected_cases if case.metadata.owasp_category == category_id}
        by_case: dict[str, list] = {case_id: [] for case_id in applicable}
        for result in persisted_results:
            case_id = str(result.test_case_id)
            if case_id in by_case:
                by_case[case_id].append(result)
        # Conflicting repeated outcomes remain visible as a failed check rather
        # than allowing a later passing row to hide the failure.
        outcomes = {}
        for case_id, results in by_case.items():
            statuses = {result.status for result in results}
            outcomes[case_id] = next((status for status in ("failed", "passed", "blocked") if status in statuses), None)
        executed_ids = {case_id for case_id, status in outcomes.items() if status in {"passed", "failed"}}
        blocked_ids = {case_id for case_id, status in outcomes.items() if status == "blocked"}
        if not applicable:
            assessment, reason = "not_assessed", "No applicable generated security test case in this run scope."
        elif len(blocked_ids) == len(applicable):
            assessment, reason = "blocked_by_execution_policy", "All applicable tests were blocked by execution policy."
        elif not executed_ids:
            assessment, reason = "not_assessed", "No applicable test produced an evaluable outcome."
        elif len(executed_ids) < len(applicable):
            assessment, reason = "partially_assessed", "Only a subset of applicable tests produced persisted evidence."
        else:
            assessment, reason = "assessed", None
        coverage.append({
            "id": category_id, "name": category_name, "assessment": assessment,
            "applicable_endpoints": sorted({case.endpoint_id for case in applicable.values()}),
            "generated_test_cases": len(applicable), "executed_test_cases": len(executed_ids),
            "passed_checks": sum(status == "passed" for status in outcomes.values()),
            "failed_checks": sum(status == "failed" for status in outcomes.values()),
            "blocked_checks": len(blocked_ids), "not_assessed_reason": reason,
            "evidence_result_ids": [str(result.id) for case_id in by_case for result in by_case[case_id]
                                    if case_id in executed_ids and result.status in {"passed", "failed"}],
        })
    return coverage


class RunContext:
    def __init__(self, run_id: ObjectId, config: RunConfig):
        self.run_id = run_id
        self.config = config
        self.in_flight_tasks: dict[str, asyncio.Task] = {}
        self.cancelled = False
        self.cancel_timeout = 10.0

        self.encrypted_auth: dict[str, tuple[str, str]] = {}
        self.known_secrets: set[str] = set()

    def auth_for(self, identity):
        if identity == "anonymous":
            return None
        if identity in self.encrypted_auth:
            from app.core.security import decrypt_value
            kind, ciphertext = self.encrypted_auth[identity]
            config = AuthConfig(type=kind, token=decrypt_value(ciphertext))
            if identity == "secondary":
                self.config.auth_secondary = config
            else:
                self.config.auth_override = config
            del self.encrypted_auth[identity]
        if identity == "secondary":
            return self.config.auth_secondary
        return self.config.auth_override or self.config.spec_auth_config

    def add_task(self, test_case_id: str, task: asyncio.Task):
        self.in_flight_tasks[test_case_id] = task

    def remove_task(self, test_case_id: str):
        self.in_flight_tasks.pop(test_case_id, None)

    async def cancel_all(self):
        self.cancelled = True
        tasks = list(self.in_flight_tasks.values())
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    def is_cancelled(self) -> bool:
        return self.cancelled


class RunOrchestrator:
    active_runs: dict[str, RunContext] = {}

    def __init__(self):
        pass

    async def execute_run(self, run_id: str, user_id: str, *, cancel_token=None, progress_callback=None):
        run_obj_id = ObjectId(run_id)
        user_obj_id = ObjectId(user_id)

        run = await run_repository.get_by_id(run_obj_id, user_obj_id)
        if not run:
            logger.error("Run not found", run_id=run_id)
            return

        # Fetch spec to get base_url and auth_config for execution context
        from app.db.repositories import spec_repository

        spec = await spec_repository.get_by_id(run.spec_id, user_obj_id)
        if spec:
            # Update run config with spec's base_url and auth_config if not overridden
            if not run.config.base_url_override and spec.base_url:
                run.config.spec_base_url = spec.base_url
            if not run.config.auth_override and spec.auth_config:
                run.config.spec_auth_config = spec.auth_config
            # Persist updated config
            await run_repository.update_config(run_obj_id, run.config)

        if not await run_repository.update_status(run_obj_id, "running"):
            return
        run = await run_repository.get_by_id(run_obj_id, user_obj_id)
        if not run:
            return

        # Server-enforce mode limits (cannot be overridden by client)
        if run.config.mode == "online":
            run.config.concurrency = min(run.config.concurrency, 3)
            if not run.config.rate_limit_rps or run.config.rate_limit_rps > 2.0:
                run.config.rate_limit_rps = 2.0
            if not run.config.owned_host_attestation:
                run.config.categories = [
                    c for c in run.config.categories if c not in ("security", "resource_consumption")
                ]

        context = RunContext(run_obj_id, run.config)
        self.active_runs[run_id] = context
        async def watch_cancellation():
            await cancel_token.wait()
            await context.cancel_all()

        cancellation_task = asyncio.create_task(watch_cancellation()) if cancel_token else None

        executor = TestExecutor(
            max_concurrent_requests=run.config.concurrency,
            request_timeout=run.config.timeout_seconds,
            # Retries are disabled until each attempt can be durably budgeted.
            max_retries=0,
            rate_limit_rps=run.config.rate_limit_rps,
            max_response_body_bytes=get_settings().max_response_body_bytes,
        )

        try:
            if run.config.session_id:
                from app.db.mongo import get_collection
                from app.agents.suite_review import suite_hash
                session = await get_collection("sessions").find_one(
                    {"_id": ObjectId(run.config.session_id), "user_id": user_obj_id, "status": "running", "suite_approved": True}
                )
                if not session:
                    raise RuntimeError("An approved active session is required for execution")
                if run.config.auth_secret_ref:
                    if run.config.auth_secret_ref != run.config.session_id:
                        raise ValueError("Credential reference is outside the approved session")
                    for identity, prefix in (("primary", ""), ("secondary", "secondary_")):
                        kind = session.get(prefix + "auth_type")
                        if kind:
                            context.encrypted_auth[identity] = (kind, session.get(prefix + "auth_token_encrypted") or "")
                test_cases = [TestCaseInDB(**item) for item in session.get("approved_suite_snapshot", [])]
                fingerprint = [{**tc.model_dump(exclude={"id"}), "id": str(tc.id)} for tc in test_cases]
                if not fingerprint or suite_hash(fingerprint) != session.get("approved_suite_hash"):
                    raise RuntimeError("Approved execution snapshot is missing or changed")
            else:
                test_cases = await test_case_repository.list_by_spec(run.spec_id, category=None, limit=10000)

            scoped_ids = set(run.config.test_case_ids or [])
            filtered_cases = [
                tc for tc in test_cases
                if tc.category in run.config.categories and (not scoped_ids or str(tc.id) in scoped_ids)
            ]
            selected_cases = list(filtered_cases)
            # A resumed run reuses durable results and dispatches only cases that
            # have not already produced a result.
            existing = await result_repository.all_by_run(run_obj_id)
            completed_case_ids = {str(result.test_case_id) for result in existing}
            filtered_cases = [tc for tc in filtered_cases if str(tc.id) not in completed_case_ids]
            remaining_budget = max(0, run.config.max_total_requests - len(existing))
            omitted_cases = []
            if len(filtered_cases) > remaining_budget:
                # Preserve category coverage when enforcing the request budget.
                by_category = {category: [] for category in run.config.categories}
                for tc in filtered_cases:
                    by_category.setdefault(tc.category, []).append(tc)
                balanced = []
                while len(balanced) < remaining_budget and any(by_category.values()):
                    for category in run.config.categories:
                        bucket = by_category.get(category, [])
                        if bucket and len(balanced) < remaining_budget:
                            balanced.append(bucket.pop(0))
                filtered_cases = balanced
                dispatched_ids = {str(tc.id) for tc in balanced}
                omitted_cases = [tc for tc in selected_cases if str(tc.id) not in completed_case_ids and str(tc.id) not in dispatched_ids]
                logger.warning(
                    "Run request budget enforced",
                    run_id=run_id,
                    max_total_requests=run.config.max_total_requests,
                )
            for tc in omitted_cases:
                await result_repository.create(undispatched(tc, context, "skipped", "Request budget exhausted"))
            selected_count = len(selected_cases)
            logger.info("Starting test execution", run_id=run_id, selected_cases=selected_count, dispatch_count=len(filtered_cases))

            passed = failed = errors = skipped = blocked = 0
            processed_count = persistence_errors = 0
            last_persistence_error = None

            async def persist_workflow_result(result: TestResultBase) -> bool:
                nonlocal passed, failed, errors, skipped, blocked, processed_count, persistence_errors, last_persistence_error
                processed_count += 1
                try:
                    persisted = await result_repository.create(result)
                except Exception as exc:
                    persistence_errors += 1
                    last_persistence_error = type(exc).__name__
                    logger.exception("Execution result persistence failed", run_id=run_id,
                                     test_case_id=str(result.test_case_id), error_type=type(exc).__name__)
                    return False
                logger.info("Execution result persisted", run_id=run_id, test_case_id=str(result.test_case_id),
                            outcome=result.status, database=get_settings().mongodb_db, collection="test_results",
                            result_id=str(persisted.id))
                if result.status == "passed":
                    passed += 1
                    await run_repository.increment_summary(run_obj_id, "passed", 1)
                elif result.status == "failed":
                    failed += 1
                    await run_repository.increment_summary(run_obj_id, "failed", 1)
                elif result.status == "error":
                    errors += 1
                    await run_repository.increment_summary(run_obj_id, "errors", 1)
                elif result.status == "skipped":
                    skipped += 1
                    await run_repository.increment_summary(run_obj_id, "skipped", 1)
                elif result.status == "blocked":
                    blocked += 1
                    await run_repository.increment_summary(run_obj_id, "blocked", 1)
                if progress_callback:
                    await progress_callback(processed_count, len(filtered_cases), {"passed": passed, "failed": failed, "errors": errors, "skipped": skipped, "blocked": blocked})
                return True

            async def is_cancelled() -> bool:
                return bool(cancel_token and await cancel_token.cancelled())

            from app.agents.suite_review import identity_availability, validate_case
            from app.parsers import extract_endpoints
            endpoint_index = {endpoint["endpoint_id"]: endpoint for endpoint in extract_endpoints(spec.parsed_spec)} if spec and spec.parsed_spec else {}
            original_index = {str(item.id): item for item in selected_cases}
            identities = identity_availability(session, spec) if run.config.session_id else None

            async def execute_validated(case: TestCaseInDB):
                if run.config.session_id:
                    import re
                    endpoint = endpoint_index.get(case.endpoint_id)
                    original = original_index.get(str(case.id))
                    resolved_fixtures = set()
                    if endpoint and original:
                        template_parts = endpoint["path"].split("/")
                        original_parts = original.request.path.split("/")
                        for index, part in enumerate(template_parts):
                            if index < len(original_parts) and re.fullmatch(r"\{\{[A-Za-z_][A-Za-z0-9_]*\}\}", original_parts[index]):
                                match = re.fullmatch(r"\{([^{}]+)\}", part)
                                if match:
                                    resolved_fixtures.add(match.group(1))
                    data = {**case.model_dump(exclude={"id"}), "id": str(case.id)}
                    errors = validate_case(data, endpoint, run.config.intensity, identities, resolved_path_fixtures=resolved_fixtures)
                    if errors:
                        return undispatched(case, context, "blocked", "Resolved case failed validation: " + "; ".join(errors))
                result = await self._execute_single(executor, context, case)
                if run.config.session_id and case.category == "functional" and result.response:
                    from app.generators.deterministic import DeterministicGenerator
                    code = result.response.status_code
                    schema = DeterministicGenerator._response_schema(endpoint, code)
                    if (code == case.expected.status_code and 200 <= code < 300 and schema
                            and schema == case.expected.response_schema and schema.get("type") == "object"
                            and isinstance(schema.get("required"), list)
                            and all(isinstance(key, str) for key in schema["required"])):
                        result.validated_contract = {"status": code, "media_type": "application/json",
                            "required_properties": schema["required"], "spec_id": str(run.spec_id)}
                return result

            from app.executor.workflows import run_workflow_cases
            await run_workflow_cases(
                cases=selected_cases, scheduled_ids={str(case.id) for case in filtered_cases},
                existing=existing, budget_skipped_ids={str(case.id) for case in omitted_cases},
                context=context, execute=execute_validated,
                persist=persist_workflow_result, cancelled=is_cancelled, concurrency=run.config.concurrency,
            )

            persisted_results = await result_repository.all_by_run(run_obj_id)
            metrics = execution_metrics(persisted_results, run.config.test_case_ids)
            persisted_count = metrics["total"]
            reconciled = RunSummary(**metrics)
            completed_at = datetime.now(UTC)
            run_after_execution = await run_repository.get_by_id(run_obj_id, user_obj_id)
            if run_after_execution and run_after_execution.started_at:
                started_at = run_after_execution.started_at
                # MongoDB deployments may return legacy timestamps without
                # tzinfo. Treat those values as UTC at the application edge.
                if started_at.tzinfo is None:
                    started_at = started_at.replace(tzinfo=UTC)
                reconciled.duration_seconds = max(0.0, (completed_at - started_at).total_seconds())
            await run_repository.replace_summary(run_obj_id, reconciled)
            missing_ids = {str(case.id) for case in selected_cases} - {str(result.test_case_id) for result in persisted_results}
            await run_repository.reconcile_results(
                run_obj_id,
                selected_count=selected_count,
                executed_count=metrics["dispatched_cases"],
                persisted_count=persisted_count,
                summary_count=reconciled.total,
                insertion_errors=persistence_errors,
                last_error=last_persistence_error,
                missing_count=len(missing_ids),
            )
            coverage = build_owasp_coverage(selected_cases, persisted_results)
            await run_repository.collection.update_one({"_id": run_obj_id}, {"$set": {"owasp_coverage": coverage}})
            logger.info("Execution reconciliation", run_id=run_id, selected=selected_count, executed=metrics["dispatched_cases"], persisted=persisted_count, summary=reconciled.total, persistence_errors=persistence_errors, database=get_settings().mongodb_db, collection="test_results")

            # Existing persisted rows may contain errors even if this worker
            # did not dispatch any cases. A result count can also hide missing
            # cases when legacy duplicate rows exist, so compare case IDs.
            incomplete = any(result.status not in {"passed", "failed"} for result in persisted_results)
            final_status = (
                "cancelled" if context.is_cancelled() or (cancel_token and await cancel_token.cancelled())
                else "completed_with_errors" if incomplete or missing_ids or persistence_errors else "completed"
            )
            await run_repository.update_status(run_obj_id, final_status)

            logger.info(
                "Run completed",
                run_id=run_id,
                passed=passed,
                failed=failed,
                errors=errors,
                skipped=skipped,
                blocked=blocked,
                persisted=persisted_count,
                persistence_errors=persistence_errors,
            )

        except Exception as e:
            logger.exception("Run execution failed", run_id=run_id, error=str(e))
            await run_repository.update_status(run_obj_id, "failed")
        finally:
            if cancellation_task:
                cancellation_task.cancel()
                await asyncio.gather(cancellation_task, return_exceptions=True)
            await executor.close()
            self.active_runs.pop(run_id, None)

    async def _execute_single(self, executor: TestExecutor, context: RunContext, test_case: TestCaseInDB):
        return await executor.execute_test_case(test_case, context)

    async def cancel_run(self, run_id: ObjectId):
        run_id_str = str(run_id)
        context = self.active_runs.get(run_id_str)
        if context:
            await run_repository.update_status(run_id, "cancelling")
            await context.cancel_all()
        else:
            await run_repository.update_status(run_id, "cancelled")
