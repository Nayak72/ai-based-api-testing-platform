"""Focused offline regression tests for V2.3.2 stabilization requirements."""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from bson import ObjectId
from mongomock_motor import AsyncMongoMockClient

from app.ai.budget import BudgetError, SessionAIBudget
from app.ai.orchestrator import AIOrchestrator
from app.ai.providers.base import GenerationRequest, GenerationResponse, ProviderError, ProviderName
from app.analyzer.result_analysis import build_result_analysis
from app.api.routes.reports import _report_availability
from app.config import Settings
from app.db.models import (
    AssertionResult,
    ReportInDB,
    RunConfig,
    RunSummary,
    TestResultInDB,
    TestRunInDB,
)
from app.generators.diagnostics import HISTORY_LIMIT, merge_diagnostics
from app.rag.embeddings import HashingEmbedder
from app.rag.ingest_kb import ingest_kb
from app.rag.manifest import KnowledgeManifest
from app.rag.service import RAGService
from app.rag.store import InMemoryVectorStore


def _make_run(*, analysis_status: str | None = "completed", analysis_error: str | None = None,
              session_id: str | None = None, analysis_revision: str | None = None) -> TestRunInDB:
    now = datetime.now(UTC)
    return TestRunInDB(
        _id=ObjectId(),
        spec_id=ObjectId(),
        user_id=ObjectId(),
        name="V2.3.2 Test Run",
        status="completed_with_errors",
        config=RunConfig(base_url="http://localhost:8000", session_id=session_id),
        summary=RunSummary(total=2, passed=1, failed=1),
        analysis_status=analysis_status,
        analysis_error=analysis_error,
        analysis_revision=analysis_revision,
        analysis_completed_at=now,
        created_at=now,
    )


def _make_result(run_id: ObjectId, *, status: str = "passed", dispatch_state: str | None = "response_received",
                 error: str | None = None) -> TestResultInDB:
    outcome = "passed" if status == "passed" else ("not_evaluable" if status == "error" else "failed")
    return TestResultInDB(
        _id=ObjectId(),
        run_id=run_id,
        test_case_id=ObjectId(),
        endpoint_id="GET:/items",
        category="functional",
        status=status,
        dispatch_state=dispatch_state,
        dispatch_attempted=True,
        error=error,
        assertions=[AssertionResult(
            assertion={"type": "status_code", "path": "$.status", "operator": "equals", "value": 200},
            result=(status == "passed"),
            outcome=outcome,
        )],
    )


def test_passed_result_independent_of_unrelated_ai_failure():
    run = _make_run(analysis_status="failed", analysis_error="provider_unavailable", session_id=str(ObjectId()))
    result = _make_result(run.id, status="passed")
    analysis = build_result_analysis(result, run, [])
    assert analysis.deterministic_assessment_status == "completed"
    assert analysis.result_ai_analysis_status == "not_required"
    assert analysis.related_finding_analysis_status == "none"
    assert analysis.run_analysis_status == "failed"


def test_transport_error_has_completed_deterministic_assessment():
    run = _make_run(analysis_status="failed", session_id=str(ObjectId()))
    result = _make_result(run.id, status="error", dispatch_state="transport_error", error="ConnectTimeout")
    analysis = build_result_analysis(result, run, [])
    assert analysis.deterministic_assessment_status == "completed"
    assert analysis.result_ai_analysis_status == "not_required"
    assert "could not establish a conclusion" in analysis.deterministic_summary


def test_completed_individual_explanation_independent_of_run_status():
    run = _make_run(analysis_status="budget_exhausted", session_id=str(ObjectId()))
    result = _make_result(run.id, status="failed")
    findings = [
        {"finding_id": "f1", "title": "Defect", "finding_type": "contract", "ai_explanation": {"plain_language": "Explained"}},
        {"finding_id": "f2", "title": "Env", "finding_type": "environment", "interpretation": "environment_error", "ai_explanation_status": "not_required"},
    ]
    analysis = build_result_analysis(result, run, findings)
    # Finding f2 is not_required and excluded from AI eligibility; f1 is completed.
    assert analysis.result_ai_analysis_status == "completed"
    assert analysis.related_finding_analysis_status == "completed"
    assert analysis.run_analysis_status == "budget_exhausted"


def test_mixed_finding_explanation_states_and_mixed_failures():
    run = _make_run(analysis_status="partially_completed", session_id=str(ObjectId()))
    result = _make_result(run.id, status="failed")
    partial = build_result_analysis(result, run, [
        {"finding_id": "f1", "ai_explanation": {"plain_language": "ok"}, "ai_explanation_status": "completed"},
        {"finding_id": "f2", "ai_explanation": None, "ai_explanation_status": "budget_exhausted"},
    ])
    assert partial.result_ai_analysis_status == "partially_completed"
    assert partial.related_finding_analysis_status == "partially_completed"

    mixed_fail = build_result_analysis(result, run, [
        {"finding_id": "f1", "ai_explanation": None, "ai_explanation_status": "failed", "ai_explanation_error": "timeout"},
        {"finding_id": "f2", "ai_explanation": None, "ai_explanation_status": "budget_exhausted", "ai_explanation_error": "budget_exhausted"},
    ])
    assert mixed_fail.result_ai_analysis_status == "mixed_failures"
    assert mixed_fail.related_findings[0].ai_explanation_status == "failed"
    assert mixed_fail.related_findings[1].ai_explanation_status == "budget_exhausted"


@pytest.mark.asyncio
async def test_cumulative_triage_budget_retries_concurrent_and_unresolved(monkeypatch):
    db = AsyncMongoMockClient()["test_v232_budget"]
    monkeypatch.setattr("app.db.mongo.get_collection", lambda name: db[name])

    session_id = ObjectId()
    await db["sessions"].insert_one({
        "_id": session_id,
        "status": "completed",
        "ai_config_snapshot": {"max_calls": 20, "max_tokens": 50000},
        "ai_usage": {},
    })

    # Enforce triage limit of 2 calls and 4000 tokens across retries & invocations.
    budget = SessionAIBudget(
        str(session_id), max_calls=20, max_tokens=50000,
        snapshot={"max_calls": 20, "max_tokens": 50000},
        triage_max_calls=2, triage_max_tokens=4000,
    )
    req = GenerationRequest(prompt="Analyze finding", max_tokens=200, stage="analysis", model="m1")

    # Concurrent admissions: 3 simultaneous triage attempts, only 2 should be admitted.
    results = await asyncio.gather(
        budget.start_attempt(req, requested_provider="openrouter", requested_model="m1", provider="openrouter", model="m1", retry_count=0, fallback=False),
        budget.start_attempt(req, requested_provider="openrouter", requested_model="m1", provider="openrouter", model="m1", retry_count=0, fallback=False),
        budget.start_attempt(req, requested_provider="openrouter", requested_model="m1", provider="openrouter", model="m1", retry_count=0, fallback=False),
        return_exceptions=True,
    )
    admitted = [r for r in results if not isinstance(r, Exception)]
    rejected = [r for r in results if isinstance(r, BudgetError)]
    assert len(admitted) == 2
    assert len(rejected) == 1 and rejected[0].code == "budget_exhausted"

    # Reconcile first attempt idempotently; leave second attempt unresolved ('started') to simulate crash.
    call1_id, res1 = admitted[0]
    await budget.finish_attempt(call1_id, res1, duration_ms=50, tokens_used=300, actual_model="m1", error_category=None)
    # Idempotent repeat reconciliation must not double-count.
    await budget.finish_attempt(call1_id, res1, duration_ms=50, tokens_used=300, actual_model="m1", error_category=None)

    # A fresh SessionAIBudget instance (simulating retry / restart) must still see 2 cumulative triage calls.
    budget_retry = SessionAIBudget(
        str(session_id), max_calls=20, max_tokens=50000,
        snapshot={"max_calls": 20, "max_tokens": 50000},
        triage_max_calls=2, triage_max_tokens=4000,
    )
    with pytest.raises(BudgetError) as exc_info:
        await budget_retry.start_attempt(req, requested_provider="openrouter", requested_model="m1", provider="nim", model="m2", retry_count=1, fallback=True)
    assert exc_info.value.code == "budget_exhausted"


@pytest.mark.asyncio
async def test_rag_config_invalidation_staged_failure_and_reader_protection(tmp_path):
    store = InMemoryVectorStore()
    embedder = HashingEmbedder(64)
    cfg = Settings(rag_enabled=True, vector_dir=str(tmp_path), embedding_provider="sentence_transformers",
                   rag_chunk_size=450, rag_chunk_overlap=60, rag_cache_enabled=True)
    r1 = await ingest_kb(str(tmp_path), store=store, embedder=embedder, settings=cfg)
    assert r1.status == "completed" and r1.active_revision == 1

    # No-op when nothing changed.
    noop = await ingest_kb(str(tmp_path), store=store, embedder=embedder, settings=cfg)
    assert noop.no_op is True

    # Changing chunk size invalidates index_current and triggers rebuild.
    cfg_chunk = Settings(rag_enabled=True, vector_dir=str(tmp_path), embedding_provider="sentence_transformers",
                         rag_chunk_size=300, rag_chunk_overlap=60)
    svc = RAGService(settings=cfg_chunk, store=store, embedder=embedder)
    st = await svc.status()
    assert st["index_current"] is False
    assert st["vector_index_freshness"] == "stale"

    # Failing staged indexing (broken embedder) must preserve active revision 1 & manifest.
    class FailingEmbedder(HashingEmbedder):
        async def embed(self, texts):
            raise RuntimeError("embed_boom")

    failed = await ingest_kb(str(tmp_path), store=store, embedder=FailingEmbedder(64), settings=cfg_chunk)
    assert failed.status == "failed"
    manifest_after = KnowledgeManifest.load(tmp_path)
    assert manifest_after.active_revision == 1
    assert "owasp_kb_r1" in store.collections

    # Missing active vector collection must not report index_current = True.
    await store.delete_collection("owasp_kb_r1")
    st_missing = await RAGService(settings=cfg, store=store, embedder=embedder).status()
    assert st_missing["index_current"] is False


@pytest.mark.asyncio
async def test_two_user_private_kb_isolation_and_interrupted_spec_fallback(tmp_path):
    store = InMemoryVectorStore()
    embedder = HashingEmbedder(64)
    cfg = Settings(rag_enabled=True, rag_spec_context_enabled=True, vector_dir=str(tmp_path),
                   embedding_provider="sentence_transformers")
    svc = RAGService(settings=cfg, store=store, embedder=embedder)
    spec_doc = {
        "openapi": "3.0.3",
        "info": {"title": "Orders API", "version": "1.0.0"},
        "paths": {
            "/orders": {
                "get": {
                    "summary": "List orders for the authenticated customer",
                    "description": (
                        "Returns paginated order records with status, currency, line items, shipping address, "
                        "and total amount for the authenticated customer account."
                    ),
                    "parameters": [{"name": "limit", "in": "query", "schema": {"type": "integer"}}],
                    "responses": {"200": {"description": "Order list"}},
                }
            }
        },
    }

    await svc.index_specification(user_id="user_a", spec_id="spec_1", spec_hash="hash_a1", parsed_spec=spec_doc)
    status_a = await svc.status(user_id="user_a")
    status_b = await svc.status(user_id="user_b")
    assert status_a["collections"]["spec_chunks"] >= 1
    assert status_b["collections"]["spec_chunks"] == 0

    # Interrupted / unindexed spec_hash_2 falls back cleanly to contract lookup without querying old hash_a1 vectors.
    outcome = await svc.retrieve("orders", purpose="search", user_id="user_a", spec_id="spec_1", spec_hash="hash_a2")
    assert "private_spec_index_unavailable_fallback_to_contract" in outcome.warnings


def test_diagnostics_redacts_sensitive_fixture_values():
    merged = merge_diagnostics(None, {
        "structurally_rejected": 1,
        "reason_counts": {"invalid_request_body": 1},
        "history": [
            {
                "generation_job_id": "job-1",
                "generation_unit_id": "unit-1",
                "candidate_reference": "cand-1",
                "safe_scenario_summary": "Rejected secret_fixture_999 payload",
                "rejection_reason_code": "invalid_request_body",
                "validation_summary": "Contains secret_fixture_999",
                "provider": "openrouter",
                "model": "m1",
            }
            for _ in range(HISTORY_LIMIT + 5)
        ],
    }, fixtures=("secret_fixture_999",))
    assert merged["retained_history_count"] == HISTORY_LIMIT
    assert "secret_fixture_999" not in merged["history"][0]["safe_scenario_summary"]
    assert "secret_fixture_999" not in merged["history"][0]["validation_summary"]


@pytest.mark.asyncio
async def test_format_specific_report_availability_and_legacy_regeneration(tmp_path, monkeypatch):
    db = AsyncMongoMockClient()["test_v232_reports"]
    monkeypatch.setattr("app.db.mongo.get_collection", lambda name: db[name])
    monkeypatch.setattr("app.api.routes.reports.get_settings", lambda: SimpleNamespace(reports_dir=str(tmp_path)))

    user_id = ObjectId()
    session_id = ObjectId()
    run_id = ObjectId()
    await db["sessions"].insert_one({"_id": session_id, "user_id": user_id, "path_fixtures": {"id": "42"}})
    run = TestRunInDB(
        _id=run_id, spec_id=ObjectId(), user_id=user_id, name="Run", status="completed",
        config=RunConfig(base_url="http://localhost:8000", session_id=str(session_id)),
    )
    monkeypatch.setattr("app.api.routes.reports.run_repository.get_by_id", lambda rid, uid: asyncio.sleep(0, result=run))

    # Protected report with HTML+JSON present, PDF failed.
    report_id = ObjectId()
    html_file = tmp_path / f"assessment_{run_id}_{report_id}.html"
    json_file = tmp_path / f"assessment_{run_id}_{report_id}.json"
    html_file.write_text("<html>ok</html>", encoding="utf-8")
    json_file.write_text("{}", encoding="utf-8")
    protected = ReportInDB(
        _id=report_id, run_id=run_id, user_id=user_id, format="both", version="v1",
        fixture_privacy_version=2, html_path=str(html_file), json_path=str(json_file),
        pdf_path=None, generation_status="partial", generation_errors={"pdf": "WeasyPrintUnavailable"},
    )
    eligible, _, fmts = await _report_availability(protected)
    assert eligible is True
    assert fmts["html"].available is True and fmts["html"].status == "protected_available"
    assert fmts["json"].available is True
    assert fmts["pdf"].available is False and fmts["pdf"].status == "generation_failed"

    # Legacy report with missing session context cannot regenerate.
    await db["sessions"].delete_one({"_id": session_id})
    legacy = ReportInDB(
        _id=ObjectId(), run_id=run_id, user_id=user_id, format="html", version="v0",
        fixture_privacy_version=1, html_path=str(html_file),
    )
    eligible_leg, reason_leg, fmts_leg = await _report_availability(legacy)
    assert eligible_leg is False
    assert "session is unavailable" in (reason_leg or "").lower()
    assert fmts_leg["html"].status == "missing_session_context"
