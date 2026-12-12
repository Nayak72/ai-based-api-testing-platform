"""Bounded, declarative dependencies and response variables for approved cases.

Only exact ``{{name}}`` values are supported. Extraction uses simple dotted
JSON object paths; no expression language or generated code is evaluated.
"""
from __future__ import annotations

import json
import math
import re
import asyncio
from collections import deque
from typing import Any, Awaitable, Callable

from app.executor.evidence import configured_secrets, planned_request, undispatched
from app.db.models import TestCaseInDB, TestResultBase

_NAME = r"[A-Za-z_][A-Za-z0-9_]{0,63}"
_REFERENCE = re.compile(r"\{\{(" + _NAME + r")\}\}\Z")
_PATH = re.compile(r"\$\." + _NAME + r"(?:\." + _NAME + r")*\Z")
_SAFE_SEGMENT = re.compile(r"[A-Za-z0-9_-]{1,128}\Z")
_SENSITIVE = {"authorization", "cookie", "password", "secret", "token", "access_token", "refresh_token", "api_key", "apikey", "x-api-key"}
_MAX_DEPENDENCIES = 50
_MAX_EXTRACTIONS = 10
_MAX_DEPTH = 20


def _data(case: TestCaseInDB | dict) -> dict:
    if isinstance(case, dict):
        return case
    return {**case.model_dump(exclude={"id"}), "id": str(case.id)}


def _references(value: Any, *, depth: int = 0) -> set[str]:
    if depth > _MAX_DEPTH:
        raise ValueError("Request nesting exceeds the workflow limit")
    if isinstance(value, str):
        matched = _REFERENCE.fullmatch(value)
        if matched:
            return {matched.group(1)}
        if "{{" in value or "}}" in value:
            raise ValueError("Workflow variables must occupy an entire value")
        return set()
    if isinstance(value, list):
        return set().union(*(_references(item, depth=depth + 1) for item in value)) if value else set()
    if isinstance(value, dict):
        refs: set[str] = set()
        for key, item in value.items():
            if "{{" in str(key) or "}}" in str(key):
                raise ValueError("Workflow variables are not allowed in object keys")
            refs.update(_references(item, depth=depth + 1))
        return refs
    return set()


def _case_references(request: dict) -> set[str]:
    refs: set[str] = set()
    for segment in str(request.get("path") or "").split("/"):
        refs.update(_references(segment))
    refs.update(_references(request.get("query_params") or {}))
    refs.update(_references(request.get("body")))
    if _references(request.get("headers") or {}) or _references(request.get("raw_body")):
        raise ValueError("Workflow variables are not allowed in headers or raw bodies")
    return refs


def validate_workflow_suite(cases: list[TestCaseInDB | dict]) -> dict[str, list[str]]:
    """Return case-specific errors for invalid or unapproved workflow graphs."""
    by_id = {str(item["id"]): item for case in cases if (item := _data(case)).get("id")}
    errors: dict[str, list[str]] = {}
    dependencies: dict[str, set[str]] = {}
    ordering: dict[str, set[str]] = {}
    producers: dict[str, str] = {}
    duplicates: set[str] = set()
    references: dict[str, set[str]] = {}
    for case_id, case in by_id.items():
        metadata = case.get("metadata") or {}
        deps = metadata.get("depends_on") or []
        if not isinstance(deps, list) or len(deps) > _MAX_DEPENDENCIES or any(not isinstance(dep, str) or not dep for dep in deps):
            errors.setdefault(case_id, []).append("Invalid or excessive workflow dependencies")
            deps = []
        dependencies[case_id] = set(deps)
        after = metadata.get("run_after") or []
        if not isinstance(after, list) or len(after) > _MAX_DEPENDENCIES or any(not isinstance(item, str) or not item for item in after):
            errors.setdefault(case_id, []).append("Invalid or excessive ordering dependencies")
            after = []
        if case_id in after or set(after) - by_id.keys():
            errors.setdefault(case_id, []).append("A required ordering predecessor is not in the approved suite")
        ordering[case_id] = set(after) & by_id.keys()
        if len(dependencies[case_id]) != len(deps):
            errors.setdefault(case_id, []).append("Workflow dependencies must be unique")
        if case_id in dependencies[case_id] or dependencies[case_id] - by_id.keys():
            errors.setdefault(case_id, []).append("A required dependency is not in the approved suite")

        rules = metadata.get("extract") or []
        if not isinstance(rules, list) or len(rules) > _MAX_EXTRACTIONS:
            errors.setdefault(case_id, []).append("Invalid or excessive extraction rules")
            rules = []
        for rule in rules:
            if not isinstance(rule, dict) or set(rule) != {"name", "path"}:
                errors.setdefault(case_id, []).append("Extraction requires only name and path")
                continue
            name, path = rule["name"], rule["path"]
            if not isinstance(name, str) or not re.fullmatch(_NAME, name) or not isinstance(path, str) or len(path) > 256 or not _PATH.fullmatch(path):
                errors.setdefault(case_id, []).append("Extraction name or JSON object path is invalid")
                continue
            if name.casefold() in _SENSITIVE or any(part.casefold() in _SENSITIVE for part in path[2:].split(".")):
                errors.setdefault(case_id, []).append("Sensitive values cannot be extracted as workflow variables")
                continue
            if name in producers:
                duplicates.add(name)
                errors.setdefault(producers[name], []).append(f"Workflow variable {name} has multiple producers")
                errors.setdefault(case_id, []).append(f"Workflow variable {name} has multiple producers")
            else:
                producers[name] = case_id
        try:
            references[case_id] = _case_references(case.get("request") or {})
        except (ValueError, TypeError, RecursionError) as exc:
            errors.setdefault(case_id, []).append(str(exc))
            references[case_id] = set()

    # Kahn's algorithm flags cyclic components and cases depending on them.
    edges = {case_id: (deps & by_id.keys()) | ordering.get(case_id, set()) for case_id, deps in dependencies.items()}
    indegree = {case_id: len(deps) for case_id, deps in edges.items()}
    children: dict[str, set[str]] = {case_id: set() for case_id in by_id}
    for case_id, deps in edges.items():
        for dep in deps:
            children[dep].add(case_id)
    queue = deque(case_id for case_id, count in indegree.items() if count == 0)
    while queue:
        for child in children[queue.popleft()]:
            indegree[child] -= 1
            if indegree[child] == 0:
                queue.append(child)
    for case_id, count in indegree.items():
        if count:
            errors.setdefault(case_id, []).append("Workflow contains or depends on a dependency cycle")

    for case_id, refs in references.items():
        ancestors: set[str] = set()
        todo = list(dependencies[case_id])
        while todo:
            dep = todo.pop()
            if dep not in ancestors:
                ancestors.add(dep)
                todo.extend(dependencies.get(dep, ()))
        for name in refs:
            if name in duplicates or name not in producers or producers[name] not in ancestors:
                errors.setdefault(case_id, []).append(f"Workflow variable {name} requires a unique approved dependency")
    return errors


def _substitute(value: Any, variables: dict[str, Any], *, depth: int = 0) -> Any:
    if depth > _MAX_DEPTH:
        raise ValueError("Request nesting exceeds the workflow limit")
    if isinstance(value, str):
        match = _REFERENCE.fullmatch(value)
        if match:
            if match.group(1) not in variables:
                raise ValueError(f"Workflow variable {match.group(1)} is unavailable")
            resolved = variables[match.group(1)]
            # Values come from the target response. Do not let one masquerade
            # as an unresolved reference and bypass later schema validation.
            if isinstance(resolved, str) and ("{{" in resolved or "}}" in resolved):
                raise ValueError("Workflow variable value contains a reference marker")
            return resolved
        if "{{" in value or "}}" in value:
            raise ValueError("Workflow variables must occupy an entire value")
    if isinstance(value, list):
        return [_substitute(item, variables, depth=depth + 1) for item in value]
    if isinstance(value, dict):
        return {key: _substitute(item, variables, depth=depth + 1) for key, item in value.items()}
    return value


def resolve_case(case: TestCaseInDB, variables: dict[str, Any]) -> TestCaseInDB:
    """Resolve only approved fields into a copy, never the frozen case itself."""
    resolved = case.model_copy(deep=True)
    _case_references(resolved.request.model_dump())
    path_parts = []
    for segment in resolved.request.path.split("/"):
        reference = _REFERENCE.fullmatch(segment)
        value = _substitute(segment, variables)
        if reference:
            value = str(value)
            if not _SAFE_SEGMENT.fullmatch(value):
                raise ValueError("Workflow path value is not a safe bounded path segment")
        path_parts.append(value)
    resolved.request.path = "/".join(path_parts)
    resolved.request.query_params = _substitute(resolved.request.query_params, variables)
    resolved.request.body = _substitute(resolved.request.body, variables)
    return resolved


def extract_variables(case: TestCaseInDB, result: TestResultBase) -> dict[str, Any]:
    """Extract bounded scalars from persisted, redacted, complete JSON evidence."""
    rules = case.metadata.extract
    if not rules:
        return {}
    if result.status != "passed" or result.response is None or result.response.body_truncated or result.response.body is None:
        raise ValueError("Prerequisite response is not complete and successful")
    body = result.response.body
    if isinstance(body, str):
        body = json.loads(body)
    values = {}
    for rule in rules:
        name, path = rule["name"], rule["path"]
        value = body
        for part in path[2:].split("."):
            if not isinstance(value, dict) or part not in value:
                raise ValueError(f"Required workflow variable {name} was not found")
            value = value[part]
        if not isinstance(value, (str, int, float, bool)) or isinstance(value, float) and not math.isfinite(value):
            raise ValueError(f"Workflow variable {name} must be a finite scalar")
        if isinstance(value, str) and (len(value) > 128 or value == "[REDACTED]"):
            raise ValueError(f"Workflow variable {name} is unavailable or too long")
        values[name] = value
    return values


def case_exec_priority(c: TestCaseInDB) -> tuple[int, int]:
    is_mutating = (
        c.request.method.upper() not in {"GET", "HEAD", "OPTIONS"}
        or getattr(c.metadata, "safety_classification", "read_only") == "state_changing"
    )
    is_reset_or_cleanup = c.subcategory == "workflow_cleanup" or "reset" in c.request.path.lower()
    return (2 if is_reset_or_cleanup else (1 if is_mutating else 0), 0)


def order_test_cases(cases: list[TestCaseInDB]) -> list[TestCaseInDB]:
    """Order cases deterministically: read-only first, mutations second, reset/cleanup last."""
    return sorted(cases, key=case_exec_priority)


async def run_workflow_cases(
    *,
    cases: list[TestCaseInDB],
    scheduled_ids: set[str],
    existing: list,
    budget_skipped_ids: set[str],
    context: Any,
    execute: Callable[[TestCaseInDB], Awaitable[TestResultBase]],
    persist: Callable[[TestResultBase], Awaitable[bool]],
    cancelled: Callable[[], Awaitable[bool]],
    concurrency: int,
) -> None:
    """Dispatch independent cases concurrently and unblock only persisted successes."""
    by_id = {str(case.id): case for case in cases}
    validation_errors = validate_workflow_suite(cases)
    outcomes = {str(result.test_case_id): result.status for result in existing if str(result.test_case_id) in by_id}
    outcomes.update({case_id: "skipped" for case_id in budget_skipped_ids})
    variables: dict[str, Any] = {}
    for result in existing:
        case_id = str(result.test_case_id)
        if case_id in by_id and result.status == "passed" and case_id not in validation_errors:
            try:
                variables.update(extract_variables(by_id[case_id], result))
            except (ValueError, TypeError, KeyError, json.JSONDecodeError):
                outcomes[case_id] = "error"

    pending = dict(sorted(((case_id, case) for case_id, case in by_id.items() if case_id in scheduled_ids), key=lambda item: case_exec_priority(item[1])))
    active: dict[asyncio.Task, str] = {}

    def make_result(case: TestCaseInDB, status: str, reason: str) -> TestResultBase:
        return undispatched(case, context, status, reason)

    async def finish(case_id: str, result: TestResultBase) -> None:
        # The executor saw a resolved copy. Keep the approved template separately.
        if by_id[case_id].metadata.depends_on or result.planned_request is None:
            result.planned_request = planned_request(by_id[case_id], configured_secrets(context),
                                                     getattr(context, "known_fixtures", ()))
        new_variables: dict[str, Any] = {}
        if result.status == "passed":
            try:
                transient = getattr(context, "workflow_extractions", {})
                new_variables = transient.pop(result.attempt_id, None)
                if new_variables is None:
                    new_variables = extract_variables(by_id[case_id], result)
            except (ValueError, TypeError, KeyError, json.JSONDecodeError):
                result = result.model_copy(update={"status": "error", "error": "Workflow extraction failed or was unavailable"})
        saved = await persist(result)
        outcomes[case_id] = result.status if saved else "error"
        if saved and result.status == "passed":
            variables.update(new_variables)

    async def drain_done(tasks: set[asyncio.Task]) -> None:
        for task in tasks:
            case_id = active.pop(task)
            context.remove_task(case_id)
            try:
                result = await task
            except asyncio.CancelledError:
                if not context.is_cancelled():
                    raise
                result = make_result(by_id[case_id], "cancelled", "Cancelled before dispatch evidence was returned")
                result.dispatch_attempted = None
            except Exception as exc:
                result = make_result(by_id[case_id], "error", f"Execution failed: {type(exc).__name__}")
            await finish(case_id, result)

    async def cancel_and_drain() -> None:
        # Some tasks can finish between the last scheduling check and the
        # cancellation request. Preserve their evidence before returning.
        await context.cancel_all()
        await drain_done(set(active))
        for case_id, case in pending.items():
            await finish(case_id, make_result(case, "cancelled", "Cancelled before dispatch"))
        pending.clear()

    while pending or active:
        if context.is_cancelled() or await cancelled():
            await cancel_and_drain()
            break

        made_progress = False
        for case_id, case in list(pending.items()):
            if context.is_cancelled() or await cancelled():
                await cancel_and_drain()
                return
            errors = validation_errors.get(case_id)
            deps = set(case.metadata.depends_on)
            after = set(case.metadata.run_after)
            if errors:
                pending.pop(case_id)
                await finish(case_id, make_result(case, "skipped", "; ".join(errors)))
                made_progress = True
            elif any(dep in outcomes and outcomes[dep] != "passed" for dep in deps):
                pending.pop(case_id)
                await finish(case_id, make_result(case, "skipped", "A required prerequisite did not pass"))
                made_progress = True
            elif deps.issubset(outcomes) and after.issubset(outcomes) and len(active) < max(1, concurrency):
                state_changing = case.request.method.upper() not in {"GET", "HEAD", "OPTIONS"}
                active_state_change = any(by_id[active_id].request.method.upper() not in {"GET", "HEAD", "OPTIONS"} for active_id in active.values())
                if active and (state_changing or active_state_change):
                    continue
                pending.pop(case_id)
                try:
                    resolved = resolve_case(case, variables)
                except (ValueError, TypeError, RecursionError):
                    await finish(case_id, make_result(case, "skipped", "A required workflow variable is unavailable or invalid"))
                else:
                    task = asyncio.create_task(execute(resolved))
                    context.add_task(case_id, task)
                    active[task] = case_id
                made_progress = True

        if active:
            completed, _ = await asyncio.wait(active, return_when=asyncio.FIRST_COMPLETED)
            await drain_done(completed)
        elif pending and not made_progress:
            # Defensive fallback for inconsistent legacy graphs.
            for case_id, case in list(pending.items()):
                pending.pop(case_id)
                await finish(case_id, make_result(case, "skipped", "Workflow prerequisites cannot be satisfied"))
