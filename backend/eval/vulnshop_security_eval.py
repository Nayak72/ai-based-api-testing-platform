"""Evaluate security assessment candidates against the isolated VulnShop V2 laboratory.

The evaluator uses an in-process ASGI transport against demo_targets/vulnshop/main.py
and checks all 10 OWASP API Security Top 10 (2023) categories plus /v2 compliant
comparison endpoints. GROUND_TRUTH.json is opened ONLY after generation,
validation, execution and deterministic finding classification have completed.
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
from app.executor.workflows import order_test_cases
from app.generators.deterministic import DeterministicGenerator
from app.parsers.openapi import parse_openapi_spec

ROOT = Path(__file__).resolve().parents[2]
TARGET_DIR = ROOT / "demo_targets" / "vulnshop"
ORIGINAL_SPEC = ROOT / "backend" / "app" / "modes" / "specs" / "vulnshop.json"
INTENDED_SPEC = TARGET_DIR / "INTENDED_OPENAPI.json"


def assessment_input(spec: dict) -> dict:
    """Strip demo flaw descriptions before planning so hints never guide generation."""
    cleaned = deepcopy(spec)
    cleaned.setdefault("info", {}).pop("description", None)
    for methods in cleaned.get("paths", {}).values():
        for op in methods.values():
            if isinstance(op, dict):
                op.pop("summary", None)
                op.pop("description", None)
    return cleaned


async def assess_security(
    spec: dict,
    target,
    *,
    secondary_available: bool = True,
    methods_allowed: tuple[str, ...] = ("GET", "POST", "PATCH", "PUT", "DELETE"),
    testing_strategy: str = "hybrid",
) -> tuple[list[dict], dict]:
    """Plan, generate, validate and execute security cases using independent identities."""
    target._reset_demo_state()
    settings = Settings(_env_file=None, ai_enabled=False, rag_enabled=False)
    session = {
        "_id": ObjectId(),
        "intensity": "standard",
        "categories": ["security"],
        "testing_strategy": testing_strategy,
        "owned_host_attestation": True,
        "path_fixtures": {"user_id": "1", "order_id": "101", "product_id": "1"},
        "auth_type": "bearer",
        "auth_token_encrypted": "fixture-placeholder",
        "admin_auth_token_encrypted": "fixture-placeholder",
    }
    if secondary_available:
        session.update(secondary_auth_type="bearer", secondary_auth_token_encrypted="fixture-placeholder")

    context = build_assessment_context(
        session,
        SimpleNamespace(parsed_spec=spec, auth_config=None),
        user_id="eval-owner",
        settings=settings,
    )
    validation = context.validation_context()
    generator = DeterministicGenerator()
    cases, rejected = [], 0
    checks = [
        c for endpoint_id in context.normalized_endpoints
        for c in context.checks_for(endpoint_id)
        if c.category == "security" and c.status != "not_applicable"
    ]
    for endpoint_id, endpoint in context.normalized_endpoints.items():
        if endpoint["method"] not in methods_allowed:
            continue
        for case in generator.generate_for_checks(
            spec_id=ObjectId(),
            endpoint=endpoint,
            checks=context.checks_for(endpoint_id),
            fixtures=session["path_fixtures"],
        ).cases:
            if case.category != "security":
                continue
            if validation.validate({**case.model_dump(), "id": "evaluation"}):
                rejected += 1
                continue
            cases.append(TestCaseInDB(_id=ObjectId(), **case.model_dump()))

    # State-isolation ordering: reads run before mutations, reset runs last
    cases = order_test_cases(cases)
    run = RunContext(
        ObjectId(),
        RunConfig(
            base_url_override="http://127.0.0.1:8001",
            auth_override=AuthConfig(type="bearer", token=target.ALICE_TOKEN),
            auth_secondary=AuthConfig(type="bearer", token=target.BOB_TOKEN) if secondary_available else None,
            mode="local",
            owned_host_attestation=True,
        ),
    )
    run.contract_resolver = build_contract_resolver(context.normalized_endpoints, "eval")
    executor = TestExecutor(transport=httpx.ASGITransport(app=target.app), max_concurrent_requests=1)
    results = []
    case_by_id = {str(c.id): c for c in cases}
    try:
        for case in cases:
            outcome = await executor.execute_test_case(case, run)
            results.append(TestResultInDB(_id=ObjectId(outcome.attempt_id), **outcome.model_dump()))
    finally:
        await executor.close()

    findings = classify_results(results, user_id="eval-owner", session_id=None, run_id="eval")
    dispatches = [r for r in results if r.dispatch_attempted is True]
    executed_ids = {
        (case.endpoint_id, check)
        for case, result in zip(cases, results)
        if result.dispatch_attempted is True
        for check in case.metadata.coverage_check_ids
    }
    stats = {
        "applicable_security_checks": sum(c.status == "applicable" for c in checks),
        "executed_security_checks": len(executed_ids),
        "checks_blocked_missing_prerequisites": sum(c.status in {"requires_fixture", "requires_identity"} for c in checks),
        "checks_requiring_manual_assessment": sum(not c.deterministic_capable for c in checks),
        "approved_cases": len(cases),
        "rejected_definitions": rejected,
        "dispatches": len(dispatches),
        "responses": sum(r.response is not None for r in dispatches),
        "inconclusive_observations": sum(
            f.get("interpretation") in {"inconclusive_observation", "environment_error"} for f in findings
        ),
        "review_candidates": sum(
            f.get("interpretation") == "review_required" and f.get("classification") == "security" for f in findings
        ),
        "cases": [case_by_id[str(r.test_case_id)] for r in results],
        "results": results,
    }
    return findings, stats


def _finding_for_endpoint(findings: list[dict], results: list[TestResultInDB], cases: list[TestCaseInDB], endpoint_spec: str) -> tuple[bool, bool, str]:
    """Check whether (generated, executed, actual_classification, evidence) exists for 'METHOD /path'."""
    method, path = endpoint_spec.split(" ", 1)
    norm_path = path.strip()
    matching_cases = [
        (c, r) for c, r in zip(cases, results)
        if c.metadata.contract_reference and c.metadata.contract_reference.upper().startswith(f"{method.upper()} {norm_path.upper()}")
    ]
    if not matching_cases:
        # Fallback match via request template path
        matching_cases = [
            (c, r) for c, r in zip(cases, results)
            if c.request.method.upper() == method.upper()
            and (c.endpoint_id.endswith(norm_path.strip("/").replace("/", "_").replace("{", "").replace("}", "")) or norm_path.split("{")[0].rstrip("/") in c.request.path)
        ]
    generated = len(matching_cases) > 0
    executed = any(r.dispatch_attempted is True for _, r in matching_cases)
    case_ids = {str(c.id) for c, _ in matching_cases}
    endpoint_ids = {c.endpoint_id for c, _ in matching_cases}
    ep_findings = [
        f for f in findings
        if (any(tid in case_ids for tid in (f.get("supporting_case_ids") or [])) or f.get("endpoint_id") in endpoint_ids)
        and f.get("interpretation") in {"review_required", "specification_drift", "suspected_defect"}
        and f.get("classification") == "security"
    ]
    evidence = "; ".join(
        f"HTTP {r.response.status_code} ({r.status})" for _, r in matching_cases if r.response is not None
    ) or "not dispatched"
    return generated, executed, "candidate_finding" if ep_findings else "no_finding_observed", evidence


async def evaluate() -> dict:
    import importlib.util

    module_spec = importlib.util.spec_from_file_location("vulnshop_isolated_security", TARGET_DIR / "main.py")
    target = importlib.util.module_from_spec(module_spec)
    module_spec.loader.exec_module(target)

    variants = {}
    for name, path in (("original", ORIGINAL_SPEC), ("intended", INTENDED_SPEC)):
        parsed, *_ = await parse_openapi_spec(path.read_text(encoding="utf-8"))
        findings, stats = await assess_security(assessment_input(parsed), target, testing_strategy="hybrid")
        variants[name] = {"stats": stats, "findings": findings}

    # Open GROUND_TRUTH.json ONLY after both runs finish
    truth = json.loads((TARGET_DIR / "GROUND_TRUTH.json").read_text(encoding="utf-8"))

    intended = variants["intended"]
    matrix = []
    tp = fp = tn = fn = 0
    for item in truth:
        vuln_ep = item["endpoint"]
        comp_ep = item.get("compliant_endpoint")
        v_gen, v_exec, v_cls, v_ev = _finding_for_endpoint(
            intended["findings"], intended["stats"]["results"], intended["stats"]["cases"], vuln_ep
        )
        v_outcome = "TP" if v_cls == "candidate_finding" else "FN"
        if v_outcome == "TP":
            tp += 1
        else:
            fn += 1
        matrix.append({
            "truth_id": item["id"],
            "owasp_category": item["owasp"],
            "endpoint": vuln_ep,
            "approved_requirement": item["description"],
            "generated_scenario": v_gen,
            "executed_scenario": v_exec,
            "observed_evidence": v_ev,
            "expected_classification": "vulnerable",
            "actual_classification": v_cls,
            "confusion_outcome": v_outcome,
            "simulated": bool(item.get("simulated")),
        })
        if comp_ep:
            c_gen, c_exec, c_cls, c_ev = _finding_for_endpoint(
                intended["findings"], intended["stats"]["results"], intended["stats"]["cases"], comp_ep
            )
            c_outcome = "FP" if c_cls == "candidate_finding" else "TN"
            if c_outcome == "FP":
                fp += 1
            else:
                tn += 1
            matrix.append({
                "truth_id": f"{item['id']}_compliant",
                "owasp_category": item["owasp"],
                "endpoint": comp_ep,
                "approved_requirement": f"Compliant comparison for {item['owasp']}",
                "generated_scenario": c_gen,
                "executed_scenario": c_exec,
                "observed_evidence": c_ev,
                "expected_classification": "compliant",
                "actual_classification": c_cls,
                "confusion_outcome": c_outcome,
                "simulated": bool(item.get("simulated")),
            })

    recall = round(tp / max(1, tp + fn), 4)
    precision = round(tp / max(1, tp + fp), 4) if (tp + fp) > 0 else None
    specificity = round(tn / max(1, tn + fp), 4) if (tn + fp) > 0 else None

    output = {}
    for name, variant in variants.items():
        clean_stats = {k: v for k, v in variant["stats"].items() if k not in {"cases", "results"}}
        matched = [
            row["truth_id"] for row in matrix
            if row["expected_classification"] == "vulnerable" and row["confusion_outcome"] == "TP"
        ] if name == "intended" else []
        output[name] = {
            **clean_stats,
            "ground_truth_items": len(truth),
            "matched_candidate_items": matched,
            "review_candidate_recall": recall if name == "intended" else 0.0,
            "precision": precision if name == "intended" else None,
        }

    return {
        "target": "VulnShop V2 in-process ASGI transport",
        "scope": "OWASP API Top 10 (2023) vulnerable vs /v2 compliant comparison",
        "ground_truth_used_in_generation_or_classification": False,
        "results": output,
        "confusion_summary": {
            "true_positives": tp,
            "false_positives": fp,
            "true_negatives": tn,
            "false_negatives": fn,
            "recall": recall,
            "precision": precision,
            "specificity": specificity,
        },
        "evaluation_matrix": matrix,
    }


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
