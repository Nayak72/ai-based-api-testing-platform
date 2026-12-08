"""Evaluate reviewed *candidate* security observations against an isolated ASGI demo.

This deliberately executes only deterministic security cases on GET endpoints;
no target server, network request, escalation, mutation, or AI provider is used.
The proposed intended contract is independent input. Ground truth is opened only
after generation, validation, execution and classification have finished.
"""
from __future__ import annotations

import argparse
import asyncio
import json
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import httpx
from bson import ObjectId

from app.analyzer.findings import classify_results
from app.assessment.context import build_assessment_context
from app.config import Settings
from app.db.models import AuthConfig, RunConfig, TestCaseInDB, TestResultInDB
from app.executor.contract import build_contract_resolver
from app.executor.engine import TestExecutor
from app.executor.runner import RunContext
from app.generators.deterministic import DeterministicGenerator
from app.parsers.openapi import parse_openapi_spec

ROOT = Path(__file__).resolve().parents[2]
TARGET_DIR = ROOT / "demo_targets" / "vulnshop"
ORIGINAL_SPEC = ROOT / "backend" / "app" / "modes" / "specs" / "vulnshop.json"
INTENDED_SPEC = TARGET_DIR / "INTENDED_OPENAPI.json"


def assessment_input(spec: dict) -> dict:
    """Do not let flaw descriptions in the historical demo spec influence planning."""
    cleaned = deepcopy(spec)
    cleaned.setdefault("info", {}).pop("description", None)
    for methods in cleaned.get("paths", {}).values():
        for op in methods.values():
            if isinstance(op, dict):
                op.pop("summary", None)
                op.pop("description", None)
    return cleaned


async def assess_security(spec: dict, target, *, secondary_available: bool = True) -> tuple[list[dict], dict]:
    """Plan and execute a fixed read-only scope using independent identities/fixtures."""
    settings = Settings(_env_file=None, ai_enabled=False, rag_enabled=False)
    session = {"_id": ObjectId(), "intensity": "standard", "categories": ["security"],
               "path_fixtures": {"user_id": "1", "product_id": "1"},
               "auth_type": "bearer", "auth_token_encrypted": "fixture-placeholder"}
    if secondary_available:
        session.update(secondary_auth_type="bearer", secondary_auth_token_encrypted="fixture-placeholder")
    context = build_assessment_context(session, SimpleNamespace(parsed_spec=spec, auth_config=None),
                                       user_id="eval-owner", settings=settings)
    validation = context.validation_context()
    generator = DeterministicGenerator()
    cases, rejected = [], 0
    checks = [c for endpoint_id in context.normalized_endpoints for c in context.checks_for(endpoint_id)
              if c.category == "security" and c.status != "not_applicable"]
    for endpoint_id, endpoint in context.normalized_endpoints.items():
        # The evaluation intentionally excludes mutation even if the broader
        # product would require explicit human approval before executing it.
        if endpoint["method"] != "GET":
            continue
        for case in generator.generate_for_checks(spec_id=ObjectId(), endpoint=endpoint,
                checks=context.checks_for(endpoint_id), fixtures=session["path_fixtures"]).cases:
            if case.category != "security":
                continue
            if validation.validate({**case.model_dump(), "id": "evaluation"}):
                rejected += 1
                continue
            cases.append(TestCaseInDB(_id=ObjectId(), **case.model_dump()))
    run = RunContext(ObjectId(), RunConfig(base_url_override="http://127.0.0.1:8001",
                       auth_override=AuthConfig(type="bearer", token=target.ALICE_TOKEN),
                       auth_secondary=AuthConfig(type="bearer", token=target.BOB_TOKEN) if secondary_available else None))
    run.contract_resolver = build_contract_resolver(context.normalized_endpoints, "eval")
    executor = TestExecutor(transport=httpx.ASGITransport(app=target.app), max_concurrent_requests=1)
    results = []
    try:
        for case in cases:
            outcome = await executor.execute_test_case(case, run)
            results.append(TestResultInDB(_id=ObjectId(outcome.attempt_id), **outcome.model_dump()))
    finally:
        await executor.close()
    findings = classify_results(results, user_id="eval-owner", session_id=None, run_id="eval")
    dispatches = [r for r in results if r.dispatch_attempted is True]
    executed_ids = {(case.endpoint_id, check) for case, result in zip(cases, results)
                    if result.dispatch_attempted is True for check in case.metadata.coverage_check_ids}
    stats = {
        "applicable_security_checks": sum(c.status == "applicable" for c in checks),
        "executed_security_checks": len(executed_ids),
        "checks_blocked_missing_prerequisites": sum(c.status in {"requires_fixture", "requires_identity"} for c in checks),
        "checks_requiring_manual_assessment": sum(not c.deterministic_capable for c in checks),
        "checks_excluded_read_only_scope": sum(context.normalized_endpoints[c.endpoint_id]["method"] != "GET"
                                               for c in checks if c.status == "applicable"),
        "approved_read_only_cases": len(cases), "rejected_definitions": rejected,
        "dispatches": len(dispatches), "responses": sum(r.response is not None for r in dispatches),
        "inconclusive_observations": sum(f.get("interpretation") in {"inconclusive_observation", "environment_error"}
                                         for f in findings),
        "review_candidates": sum(f.get("interpretation") == "review_required" and f.get("classification") == "security"
                                 for f in findings),
        "evidence_supported_reviewed_findings": 0,
        "review_status": "No independent human review has been performed; candidates are not confirmed findings.",
        "check_status": [{"endpoint_id": c.endpoint_id, "check_id": c.check_id, "status": c.status,
                          "deterministic_capable": c.deterministic_capable} for c in checks],
    }
    return findings, stats


async def evaluate() -> dict:
    import importlib.util

    module_spec = importlib.util.spec_from_file_location("vulnshop_isolated_security", TARGET_DIR / "main.py")
    target = importlib.util.module_from_spec(module_spec)
    module_spec.loader.exec_module(target)
    variants = {}
    for name, path in (("original", ORIGINAL_SPEC), ("intended", INTENDED_SPEC)):
        parsed, *_ = await parse_openapi_spec(path.read_text(encoding="utf-8"))
        findings, stats = await assess_security(assessment_input(parsed), target)
        variants[name] = {"stats": stats, "findings": findings}

    # Ground truth enters the scorer only after both runs finish. Do not treat
    # an unrelated security observation on the same endpoint as a detection.
    truth = json.loads((TARGET_DIR / "GROUND_TRUTH.json").read_text(encoding="utf-8"))
    output = {}
    for name, variant in variants.items():
        review = [f for f in variant["findings"] if f.get("interpretation") == "review_required"
                  and f.get("classification") == "security"]
        # This evaluation-specific mapping is based on the recorded intent and
        # identity, not a completed independent human finding review. A PATCH
        # observation is not proof of the distinct role-assignment ground truth.
        matched = ["bola_users"] if any(f.get("endpoint_id") == "get_users_{user_id}"
                    and "security.cross_identity_access" in (f.get("scenario_intents") or [])
                    and "secondary" in (f.get("identities") or [])
                    and f.get("observed_mismatch") == "status:200"
                    and all((f.get("preconditions") or {}).get(name) is True for name in
                            ("definition_valid", "prerequisites_satisfied", "dispatched", "documented_expectation",
                             "evidence_complete", "evaluable")) for f in review) else []
        output[name] = {**variant["stats"], "ground_truth_items": len(truth), "matched_candidate_items": matched,
                        "review_candidate_recall": round(len(matched) / len(truth), 4), "precision": None,
                        "candidate_details": [{k: f.get(k) for k in ("endpoint_id", "scenario_intents", "identities",
                                              "interpretation", "observed_mismatch", "preconditions")}
                                              for f in review]}
    return {"target": "VulnShop in-process ASGI transport", "scope": "deterministic security cases on GET only",
            "ground_truth_used_in_generation_or_classification": False, "results": output,
            "limitations": ["The intended contract is a proposed policy, not independently signed off by an owner.",
                            "Review-candidate recall is not confirmed-finding recall; candidate matches require human review.",
                            "The ground truth includes seven distinct issues, most outside the read-only deterministic catalogue.",
                            "The fetch behavior is simulated; no external fetch occurs."]}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    result = asyncio.run(evaluate())
    rendered = json.dumps(result, indent=2)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered + "\n", encoding="utf-8")
    print(rendered)


if __name__ == "__main__":
    main()
