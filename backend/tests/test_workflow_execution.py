"""Dependency scheduling and variable resolution against controlled fixtures."""
import asyncio
import json

import httpx
import pytest
from bson import ObjectId

from app.db.models import RequestSent, ResponseReceived, RunConfig, TestCaseInDB, TestResultBase
from app.executor.engine import TestExecutor as HTTPExecutor
from app.executor.runner import RunContext
from app.executor.workflows import resolve_case, run_workflow_cases, validate_workflow_suite


def make_case(path="/items", *, depends_on=None, extract=None, query=None, body=None, method="GET", content_type=None):
    return TestCaseInDB(
        _id=ObjectId(), spec_id=ObjectId(), endpoint_id="endpoint", category="functional", subcategory="test",
        title="case", description="controlled case", request={"method": method, "path": path,
            "query_params": query or {}, "body": body, "content_type": content_type},
        expected={"status_code": 200}, metadata={"generated_by": "manual", "generation_prompt_hash": "test",
            "tokens_used": 0, "request_hash": str(ObjectId()), "depends_on": depends_on or [], "extract": extract or []},
    )


def result_for(case, *, status="passed", body='{"id":"item-42"}', truncated=False):
    return TestResultBase(run_id=ObjectId(), test_case_id=case.id, endpoint_id=case.endpoint_id,
        category=case.category, status=status, request_sent=RequestSent(method=case.request.method, url="http://fixture", headers={}),
        response=ResponseReceived(status_code=200, body=body, body_truncated=truncated, duration_ms=1))


async def run_cases(cases, execute, persist, *, context=None, scheduled=None, existing=None, budget_skipped=None, concurrency=3):
    context = context or RunContext(ObjectId(), RunConfig(concurrency=concurrency))
    async def not_cancelled():
        return False
    await run_workflow_cases(cases=cases, scheduled_ids=scheduled or {str(case.id) for case in cases},
        existing=existing or [], budget_skipped_ids=budget_skipped or set(), context=context,
        execute=execute, persist=persist, cancelled=not_cancelled, concurrency=concurrency)
    return context


@pytest.mark.asyncio
async def test_independent_cases_overlap_and_dependent_waits_for_persisted_success():
    producer = make_case(extract=[{"name": "item_id", "path": "$.id"}])
    independent = make_case("/other")
    child = make_case("/items/{{item_id}}", depends_on=[str(producer.id)],
                      query={"id": "{{item_id}}"}, body={"resource": "{{item_id}}"})
    original_child_path = child.request.path
    events = []
    started = set()
    both_started = asyncio.Event()
    release = asyncio.Event()

    async def execute(case):
        case_id = str(case.id)
        events.append(("start", case_id))
        if case_id in {str(producer.id), str(independent.id)}:
            started.add(case_id)
            if len(started) == 2:
                both_started.set()
            await release.wait()
        else:
            assert ("persist", str(producer.id)) in events
            assert case.request.path == "/items/item-42"
            assert case.request.query_params["id"] == case.request.body["resource"] == "item-42"
        return result_for(case)

    async def persist(result):
        events.append(("persist", str(result.test_case_id)))
        return True

    task = asyncio.create_task(run_cases([child, independent, producer], execute, persist, concurrency=2))
    await asyncio.wait_for(both_started.wait(), timeout=1)
    assert ("start", str(child.id)) not in events
    release.set()
    await asyncio.wait_for(task, timeout=1)
    assert ("start", str(child.id)) in events
    assert child.request.path == original_child_path  # the approved snapshot is unchanged


@pytest.mark.asyncio
async def test_cancellation_during_scheduling_persists_completed_evidence():
    first, second, third = make_case(), make_case("/other"), make_case("/third")
    completed, second_started, persisted, dispatched = asyncio.Event(), asyncio.Event(), [], []
    context = RunContext(ObjectId(), RunConfig(concurrency=3))
    checks = 0

    async def execute(case):
        dispatched.append(case.id)
        if case.id == second.id:
            second_started.set()
            await asyncio.Event().wait()  # interrupted outcome remains unknown
        else:
            completed.set()
        return result_for(case)

    async def cancelled():
        nonlocal checks
        checks += 1
        if checks == 4:  # while considering the third case
            await completed.wait()
            await second_started.wait()
            return True
        return False

    async def persist(result):
        persisted.append(result)
        return True

    await run_workflow_cases(cases=[first, second, third], scheduled_ids={str(first.id), str(second.id), str(third.id)},
        existing=[], budget_skipped_ids=set(), context=context, execute=execute, persist=persist,
        cancelled=cancelled, concurrency=3)
    assert dispatched == [first.id, second.id]
    assert {r.test_case_id: r.status for r in persisted} == {first.id: "passed", second.id: "cancelled", third.id: "cancelled"}
    assert next(r for r in persisted if r.test_case_id == second.id).dispatch_attempted is None
    cancelled_result = next(r for r in persisted if r.test_case_id == third.id)
    assert cancelled_result.dispatch_attempted is False and cancelled_result.response is None
    assert context.is_cancelled()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["failed", "missing_extraction", "persistence"])
async def test_failed_or_unpersisted_prerequisite_skips_dependents(failure):
    parent = make_case(extract=[{"name": "id", "path": "$.id"}])
    child = make_case("/items/{{id}}", depends_on=[str(parent.id)])
    dispatched, persisted = [], []
    async def execute(case):
        dispatched.append(str(case.id))
        return result_for(case, status="failed" if failure == "failed" else "passed",
                          body="{}" if failure == "missing_extraction" else '{"id":"ok"}')
    async def persist(result):
        persisted.append(result)
        return not (failure == "persistence" and result.test_case_id == parent.id)
    await run_cases([child, parent], execute, persist)
    assert dispatched == [str(parent.id)]
    child_result = next(item for item in persisted if item.test_case_id == child.id)
    assert child_result.status == "skipped" and "prerequisite" in child_result.error.lower()


@pytest.mark.asyncio
async def test_missing_and_budget_omitted_dependencies_never_dispatch():
    parent = make_case()
    child = make_case(depends_on=[str(parent.id)])
    dispatched, persisted = [], []
    async def execute(case):
        dispatched.append(case.id)
        return result_for(case)
    async def persist(result):
        persisted.append(result)
        return True
    await run_cases([parent, child], execute, persist, scheduled={str(child.id)}, budget_skipped={str(parent.id)})
    assert not dispatched and persisted[0].status == "skipped"
    persisted.clear()
    await run_cases([child], execute, persist)
    assert not dispatched and "approved suite" in persisted[0].error


def test_invalid_cycles_ambiguous_producers_and_unsafe_substitution_are_rejected():
    first = make_case(extract=[{"name": "id", "path": "$.id"}])
    second = make_case(extract=[{"name": "id", "path": "$.other"}])
    first.metadata.depends_on = [str(second.id)]
    second.metadata.depends_on = [str(first.id)]
    errors = validate_workflow_suite([first, second])
    assert all(any("cycle" in error for error in errors[str(case.id)]) for case in (first, second))
    assert all(any("multiple producers" in error for error in errors[str(case.id)]) for case in (first, second))
    child = make_case("/items/{{id}}", depends_on=[str(first.id)])
    with pytest.raises(ValueError, match="safe bounded"):
        resolve_case(child, {"id": "../admin"})


@pytest.mark.asyncio
@pytest.mark.parametrize("location", ["query", "body"])
@pytest.mark.parametrize("extracted", ["{{other}}", "prefix {{other}} suffix"])
async def test_extracted_reference_markers_cannot_reach_dependent_request(location, extracted):
    producer = make_case(extract=[{"name": "id", "path": "$.id"}])
    fields = {"query": {"id": "{{id}}"}} if location == "query" else {"body": {"id": "{{id}}"}}
    dependent = make_case(depends_on=[str(producer.id)], **fields)
    sent, saved = [], []

    async def execute(case):
        sent.append(case.id)
        return result_for(case, body=json.dumps({"id": extracted}))

    async def persist(result):
        saved.append(result)
        return True

    await run_cases([producer, dependent], execute, persist)
    assert sent == [producer.id]
    child = next(item for item in saved if item.test_case_id == dependent.id)
    assert child.status == "skipped" and "invalid" in child.error


@pytest.mark.asyncio
async def test_cancellation_cancels_inflight_and_never_dispatches_dependent():
    parent = make_case()
    child = make_case(depends_on=[str(parent.id)])
    started = asyncio.Event()
    never = asyncio.Event()
    dispatched = []
    context = RunContext(ObjectId(), RunConfig(concurrency=1))
    async def execute(case):
        dispatched.append(case.id)
        started.set()
        await never.wait()
        return result_for(case)
    async def persist(result):
        return True
    task = asyncio.create_task(run_cases([parent, child], execute, persist, context=context, concurrency=1))
    await asyncio.wait_for(started.wait(), timeout=1)
    await context.cancel_all()
    await asyncio.wait_for(task, timeout=1)
    assert dispatched == [parent.id]
    assert not any(not item.done() for item in context.in_flight_tasks.values())


@pytest.mark.asyncio
async def test_state_changing_case_does_not_overlap_independent_reads():
    read = make_case("/read")
    write = make_case("/write", method="POST", body={"name": "test"})
    second_read = make_case("/read-again")
    active = set()
    observed = []
    async def execute(case):
        if case.request.method == "POST":
            assert not active
        else:
            assert str(write.id) not in active
        active.add(str(case.id))
        observed.append(case.id)
        await asyncio.sleep(0)
        active.remove(str(case.id))
        return result_for(case)
    async def persist(result):
        return True
    await run_cases([read, write, second_read], execute, persist, concurrency=3)
    assert set(observed) == {read.id, write.id, second_read.id}


@pytest.mark.asyncio
async def test_executor_honors_json_content_type_and_blocks_unsupported_types():
    requests = []
    def handler(request):
        requests.append(request)
        return httpx.Response(200, json={"ok": True})
    executor = HTTPExecutor(max_retries=0)
    await executor.client.aclose()
    executor.client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    context = RunContext(ObjectId(), RunConfig(mode="local", base_url_override="http://127.0.0.1:8001"))
    try:
        accepted = await executor.execute_test_case(make_case(method="POST", body={"x": 1}, content_type="application/merge-patch+json"), context)
        blocked = await executor.execute_test_case(make_case(method="POST", body={"x": 1}, content_type="application/x-www-form-urlencoded"), context)
    finally:
        await executor.close()
    assert accepted.status == "passed" and json.loads(requests[0].content) == {"x": 1}
    assert requests[0].headers["content-type"] == "application/merge-patch+json"
    assert blocked.status == "blocked" and len(requests) == 1


@pytest.mark.asyncio
async def test_truncated_chunked_response_is_not_used_as_workflow_evidence():
    executor = HTTPExecutor(max_retries=0, max_response_body_bytes=5)
    await executor.client.aclose()
    executor.client = httpx.AsyncClient(transport=httpx.MockTransport(
        lambda request: httpx.Response(200, headers={"transfer-encoding": "chunked"}, content=b'{"id":"long-value"}')
    ))
    context = RunContext(ObjectId(), RunConfig(mode="local", base_url_override="http://127.0.0.1:8001"))
    try:
        result = await executor.execute_test_case(make_case(), context)
    finally:
        await executor.close()
    assert result.response.body_truncated is True


@pytest.mark.asyncio
async def test_duplicate_content_type_headers_are_rejected_before_request():
    calls = []
    executor = HTTPExecutor(max_retries=0)
    await executor.client.aclose()
    executor.client = httpx.AsyncClient(transport=httpx.MockTransport(lambda request: calls.append(request)))
    case = make_case(method="POST", body={"x": 1})
    case.request.headers = {"Content-Type": "application/json", "content-type": "text/plain"}
    context = RunContext(ObjectId(), RunConfig(mode="local", base_url_override="http://127.0.0.1:8001"))
    try:
        result = await executor.execute_test_case(case, context)
    finally:
        await executor.close()
    assert result.status == "blocked" and calls == []


@pytest.mark.asyncio
async def test_header_assertions_use_actual_headers_and_redact_sensitive_evidence():
    executor = HTTPExecutor(max_retries=0)
    await executor.client.aclose()
    executor.client = httpx.AsyncClient(transport=httpx.MockTransport(
        lambda request: httpx.Response(200, headers={"Set-Cookie": "session=private-value", "X-Empty": ""})
    ))
    case = make_case()
    from app.db.models import Assertion
    case.expected.assertions = [
        Assertion(type="header", path="set-cookie", operator="contains", value="private-value"),
        Assertion(type="header", path="X-EMPTY", operator="exists"),
        Assertion(type="header", path="x-missing", operator="exists"),
    ]
    context = RunContext(ObjectId(), RunConfig(mode="local", base_url_override="http://127.0.0.1:8001"))
    try:
        result = await executor.execute_test_case(case, context)
    finally:
        await executor.close()
    assert [assertion.outcome for assertion in result.assertions] == ["passed", "passed", "passed", "failed"]
    assert result.status == "failed"
    assert "private-value" not in str(result.model_dump())
    assert result.assertions[1].actual == "[REDACTED]"


@pytest.mark.asyncio
async def test_rejected_target_does_not_persist_url_credentials():
    executor = HTTPExecutor(max_retries=0)
    context = RunContext(ObjectId(), RunConfig(mode="local", base_url_override="http://user:private-value@127.0.0.1:8001"))
    try:
        result = await executor.execute_test_case(make_case(), context)
    finally:
        await executor.close()
    assert result.status == "blocked"
    assert "private-value" not in str(result.model_dump())
