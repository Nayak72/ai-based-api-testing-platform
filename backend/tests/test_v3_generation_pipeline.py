"""V3.0 regression tests for hybrid generation, wire-level execution, and exploratory verdicts."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from bson import ObjectId

from app.agents.suite_review import ValidationContext
from app.config import Settings
from app.db.models import RunConfig, TestCaseCreate, TestCaseInDB
from app.executor.engine import TestExecutor
from app.executor.metrics import execution_metrics
from app.executor.runner import RunContext
from app.executor.workflows import run_workflow_cases
from app.generators.cache import cache_key_fields
from app.generators.catalogue import CATALOGUE_VERSION, evaluate_checks
from app.generators.coverage import build_category_coverage, build_matrix
from app.generators.deterministic import DeterministicGenerator
from app.generators.policy import summarize_units
from app.parsers.openapi import parse_openapi_spec


def _incomplete_endpoint() -> dict:
    return {
        "endpoint_id": "post_items",
        "method": "POST",
        "path": "/items",
        "parameters": [{"name": "limit", "in": "query", "required": False, "schema": {"type": "integer"}}],
        "path_parameters": [],
        "request_body": {
            "required": True,
            "content": {
                "application/json": {
                    "schema": {
                        "type": "object",
                        "required": ["name"],
                        "properties": {"name": {"type": "string"}, "count": {"type": "integer"}},
                    }
                }
            },
        },
        "request_schema": {
            "type": "object",
            "required": ["name"],
            "properties": {"name": {"type": "string"}, "count": {"type": "integer"}},
        },
        "security_requirements": [],
        "responses": {"201": {"description": "Created"}},
    }


def test_hybrid_generation_handles_incomplete_spec_without_inventing_400_contract():
    endpoint = _incomplete_endpoint()
    checks = evaluate_checks(
        endpoint,
        categories=["functional", "edge", "malformed", "security"],
        testing_strategy="hybrid",
        identities={"primary": True, "secondary": False, "anonymous": True},
    )
    by_cat = {cat: [c for c in checks if c.category == cat and c.status == "applicable"]
              for cat in ("functional", "edge", "malformed", "security")}
    assert by_cat["functional"]
    assert by_cat["edge"]
    assert by_cat["malformed"]
    # Incomplete spec without documented 400/422 must produce exploratory checks, not contract assertions
    for check in by_cat["malformed"]:
        assert check.expectation_source == "exploratory"
    result = DeterministicGenerator().generate_for_checks(spec_id=ObjectId(), endpoint=endpoint, checks=checks)
    malformed_cases = [c for c in result.cases if c.category == "malformed"]
    edge_cases = [c for c in result.cases if c.category == "edge"]
    assert malformed_cases and edge_cases
    validation = ValidationContext(endpoints={"post_items": endpoint}, identities={"primary": True, "anonymous": True})
    for case in result.cases:
        assert validation.validate({**case.model_dump(), "id": "preview"}, check_plan=False) == [], case.title
        if case.category in {"edge", "malformed"}:
            assert case.metadata.expectation_source == "exploratory"
            assert case.expected.response_contract_references == []


@pytest.mark.parametrize("selected", [["functional"], ["edge"], ["malformed"]])
def test_single_category_selection_stays_isolated(selected):
    endpoint = _incomplete_endpoint()
    checks = evaluate_checks(endpoint, categories=selected, testing_strategy="hybrid")
    result = DeterministicGenerator().generate_for_checks(spec_id=ObjectId(), endpoint=endpoint, checks=checks)
    assert result.cases
    assert {c.category for c in result.cases} == set(selected)


def test_path_parameter_type_mutation_generated_and_validated():
    endpoint = {
        "endpoint_id": "get_users_{user_id}",
        "method": "GET",
        "path": "/users/{user_id}",
        "parameters": [{"name": "user_id", "in": "path", "required": True, "schema": {"type": "integer", "example": 1}}],
        "path_parameters": [{"name": "user_id", "in": "path", "required": True, "schema": {"type": "integer", "example": 1}}],
        "security_requirements": [],
        "responses": {"200": {"description": "OK"}, "422": {"description": "Validation Error"}},
    }
    checks = evaluate_checks(endpoint, categories=["functional", "malformed"], fixtures={"user_id": "1"}, testing_strategy="hybrid")
    result = DeterministicGenerator().generate_for_checks(
        spec_id=ObjectId(), endpoint=endpoint, checks=checks, fixtures={"user_id": "1"},
    )
    path_cases = [c for c in result.cases if "malformed.path_type_validation" in c.metadata.coverage_check_ids]
    assert len(path_cases) == 1
    case = path_cases[0]
    assert case.request.path == "/users/not-an-integer"
    assert case.metadata.target_location == "path"
    validation = ValidationContext(
        endpoints={"get_users_{user_id}": endpoint},
        identities={"primary": True, "anonymous": True},
        declared_fixtures={"user_id": "1"},
    )
    assert validation.validate({**case.model_dump(), "id": "p"}, check_plan=False) == []


def test_category_budget_prevents_functional_and_malformed_starving_edge_and_security():
    endpoint = {
        "endpoint_id": "patch_users_{user_id}",
        "method": "PATCH",
        "path": "/users/{user_id}",
        "parameters": [{"name": "user_id", "in": "path", "required": True, "schema": {"type": "integer", "example": 1}}],
        "path_parameters": [{"name": "user_id", "in": "path", "required": True, "schema": {"type": "integer", "example": 1}}],
        "request_body": {
            "required": True,
            "content": {
                "application/json": {
                    "schema": {
                        "type": "object",
                        "required": ["username", "email"],
                        "properties": {
                            "username": {"type": "string", "minLength": 2, "maxLength": 20},
                            "email": {"type": "string", "format": "email"},
                            "age": {"type": "integer", "minimum": 1, "maximum": 120},
                        },
                    }
                }
            },
        },
        "request_schema": {
            "type": "object",
            "required": ["username", "email"],
            "properties": {
                "username": {"type": "string", "minLength": 2, "maxLength": 20},
                "email": {"type": "string", "format": "email"},
                "age": {"type": "integer", "minimum": 1, "maximum": 120},
            },
        },
        "security_requirements": [{"HTTPBearer": []}],
        "responses": {"200": {"description": "OK"}, "401": {}, "403": {}, "404": {}, "422": {}},
    }
    checks = evaluate_checks(
        endpoint,
        categories=["functional", "malformed", "edge", "security"],
        identities={"primary": True, "secondary": True, "anonymous": True},
        fixtures={"user_id": "1"},
        testing_strategy="hybrid",
    )
    result = DeterministicGenerator().generate_for_checks(
        spec_id=ObjectId(), endpoint=endpoint, checks=checks, fixtures={"user_id": "1"},
    )
    cats = {c.category for c in result.cases}
    assert cats == {"functional", "malformed", "edge", "security"}


@pytest.mark.asyncio
async def test_wire_level_request_fidelity_for_all_payload_representations():
    """Verify actual transmitted bytes, headers, and path via ASGI mock server."""
    captured: list[dict] = []

    async def app(scope, receive, send):
        assert scope["type"] == "http"
        body_chunks = []
        while True:
            msg = await receive()
            body_chunks.append(msg.get("body", b""))
            if not msg.get("more_body"):
                break
        raw_bytes = b"".join(body_chunks)
        headers = {k.decode("latin1").lower(): v.decode("latin1") for k, v in scope["headers"]}
        captured.append({
            "method": scope["method"],
            "path": scope["path"],
            "content_type": headers.get("content-type"),
            "raw_bytes": raw_bytes,
        })
        await send({
            "type": "http.response.start",
            "status": 400 if raw_bytes in {b'{"malformed": ', b"", b"null"} or headers.get("content-type") == "text/plain" or scope["path"].endswith("not-an-integer") else 200,
            "headers": [(b"content-type", b"application/json")],
        })
        await send({"type": "http.response.body", "body": b'{"status":"handled"}'})

    executor = TestExecutor(transport=httpx.ASGITransport(app=app), max_concurrent_requests=1)
    context = RunContext(ObjectId(), RunConfig(mode="local", base_url_override="http://127.0.0.1:8001"))

    def make_case(title, request, *, intent, category="malformed", approach="exploratory"):
        return TestCaseInDB(
            _id=ObjectId(), spec_id=ObjectId(), endpoint_id="post_items", category=category,
            subcategory="payload", title=title, description=title, request=request,
            expected={"status_code": 400, "allowed_status_codes": [400, 422, 200]},
            metadata={
                "generated_by": "deterministic", "generation_prompt_hash": "v3", "request_hash": title,
                "scenario_intent": intent, "testing_approach": approach, "expectation_source": approach,
                "safety_classification": "state_changing",
            },
        )

    cases = [
        make_case("malformed_json", {"method": "POST", "path": "/items", "raw_body": '{"malformed": ', "content_type": "application/json"}, intent="exploratory.malformed_json"),
        make_case("empty_body", {"method": "POST", "path": "/items", "raw_body": "", "content_type": "application/json"}, intent="exploratory.empty_body"),
        make_case("json_null", {"method": "POST", "path": "/items", "json_null": True, "content_type": "application/json"}, intent="exploratory.null_body"),
        make_case("invalid_ct", {"method": "POST", "path": "/items", "raw_body": '{"ok":1}', "content_type": "text/plain"}, intent="exploratory.invalid_content_type"),
        make_case("path_bad_type", {"method": "GET", "path": "/items/not-an-integer"}, intent="exploratory.path_type_mismatch"),
    ]
    results = []
    try:
        for case in cases:
            results.append(await executor.execute_test_case(case, context))
    finally:
        await executor.close()

    assert [c["raw_bytes"] for c in captured] == [b'{"malformed": ', b"", b"null", b'{"ok":1}', b""]
    assert captured[0]["content_type"] == "application/json"
    assert captured[3]["content_type"] == "text/plain"
    assert captured[4]["path"] == "/items/not-an-integer"
    # Raw malformed JSON must be preserved in prepared evidence (not discarded)
    assert results[0].prepared_request.body_evidence.body_format == "malformed_json"
    assert results[0].prepared_request.serialized_body == '{"malformed": '
    # Exploratory cases produce 'observed', never inflating contract pass rate
    assert all(r.status == "observed" for r in results)
    summary = execution_metrics(results)
    assert summary["observed"] == 5 and summary["passed"] == 0 and summary["pass_rate"] is None


@pytest.mark.asyncio
async def test_exploratory_5xx_marks_failed_while_non_5xx_stays_observed():
    async def app(scope, receive, send):
        await receive()
        status = 500 if scope["path"] == "/boom" else 200
        await send({"type": "http.response.start", "status": status, "headers": [(b"content-type", b"application/json")]})
        await send({"type": "http.response.body", "body": b"{}"})

    executor = TestExecutor(transport=httpx.ASGITransport(app=app), max_concurrent_requests=1)
    context = RunContext(ObjectId(), RunConfig(mode="local", base_url_override="http://127.0.0.1:8001"))

    def make(path):
        return TestCaseInDB(
            _id=ObjectId(), spec_id=ObjectId(), endpoint_id="get_test", category="edge",
            subcategory="boundary", title=path, description=path,
            request={"method": "GET", "path": path},
            expected={"status_code": 200, "allowed_status_codes": [200, 400, 422]},
            metadata={"generated_by": "deterministic", "generation_prompt_hash": "v3", "request_hash": path,
                      "testing_approach": "exploratory", "expectation_source": "exploratory"},
        )

    try:
        ok_obs = await executor.execute_test_case(make("/ok"), context)
        boom = await executor.execute_test_case(make("/boom"), context)
    finally:
        await executor.close()
    assert ok_obs.status == "observed"
    assert boom.status == "failed"


@pytest.mark.asyncio
async def test_state_isolation_schedules_reads_before_mutations_and_reset_last():
    def make(ep, method, path, subcat="test", safety="read_only"):
        return TestCaseInDB(
            _id=ObjectId(), spec_id=ObjectId(), endpoint_id=ep, category="functional",
            subcategory=subcat, title=ep, description=ep,
            request={"method": method, "path": path}, expected={"status_code": 200},
            metadata={"generated_by": "deterministic", "generation_prompt_hash": "v3", "request_hash": ep,
                      "safety_classification": safety},
        )

    reset_case = make("post_admin_reset", "POST", "/admin/reset", safety="state_changing")
    patch_case = make("patch_users_1", "PATCH", "/users/1", safety="state_changing")
    read_case = make("get_users_1", "GET", "/users/1", safety="read_only")
    order = []

    async def execute(case):
        order.append(case.endpoint_id)
        return SimpleNamespace(
            test_case_id=case.id, status="passed", attempt_id=str(ObjectId()),
            planned_request={}, response=None,
        )

    async def persist(res):
        return True

    async def cancelled():
        return False

    ctx = RunContext(ObjectId(), RunConfig(concurrency=3))
    await run_workflow_cases(
        cases=[reset_case, patch_case, read_case],
        scheduled_ids={str(reset_case.id), str(patch_case.id), str(read_case.id)},
        existing=[], budget_skipped_ids=set(), context=ctx, execute=execute, persist=persist,
        cancelled=cancelled, concurrency=3,
    )
    assert order[0] == "get_users_1"
    assert order[-1] == "post_admin_reset"


def test_stale_cache_invalidated_by_strategy_and_catalogue_version():
    ep = {"endpoint_id": "get_items", "method": "GET", "path": "/items"}
    k1 = cache_key_fields(
        specification_hash="h1", endpoint=ep, applicable_check_ids=["a"], gap_ids=["a"],
        strategy="gap_based", provider="nim", model="m1", prompt_version="v2",
        knowledge_version="k1", retrieved_chunk_ids=[], testing_strategy="contract",
        selected_categories=["functional"], catalogue_version=CATALOGUE_VERSION,
    )
    k2 = cache_key_fields(
        specification_hash="h1", endpoint=ep, applicable_check_ids=["a"], gap_ids=["a"],
        strategy="gap_based", provider="nim", model="m1", prompt_version="v2",
        knowledge_version="k1", retrieved_chunk_ids=[], testing_strategy="hybrid",
        selected_categories=["functional", "edge", "malformed", "security"], catalogue_version=CATALOGUE_VERSION,
    )
    assert k1 != k2


def test_unit_completion_accounting_rejects_partial_unit_as_done():
    partial_unit = {
        "status": "degraded",
        "gaps": ["malformed.missing_required"],
        "validation": {"accepted": ["hash1"]},
        "category_coverage": {
            "functional": {"status": "generated_and_validated"},
            "malformed": {"status": "generation_failed"},
        },
    }
    summary = summarize_units([partial_unit])
    assert summary["completely_covered"] == 0
    assert summary["partially_covered"] == 1
    assert summary["degraded"] == 1
    assert summary["usable"] == 1
    assert summary["coverage_complete"] == 0.0


@pytest.mark.asyncio
async def test_all_bundled_public_specs_produce_multi_category_checks():
    for fname in ("jsonplaceholder.json", "dummyjson.json", "httpbin.json", "pokeapi.json"):
        raw = (Path(__file__).resolve().parents[1] / "app" / "modes" / "specs" / fname).read_text(encoding="utf-8")
        _, endpoints, _, _ = await parse_openapi_spec(raw)
        cats = set()
        for ep in endpoints:
            for c in evaluate_checks(
                ep,
                categories=["functional", "edge", "malformed", "security"],
                testing_strategy="hybrid",
                mode="online",
                owned_host_attestation=False,
            ):
                if c.status == "applicable":
                    cats.add(c.category)
        assert {"functional", "edge", "malformed"}.issubset(cats), f"{fname} missing categories: {cats}"
