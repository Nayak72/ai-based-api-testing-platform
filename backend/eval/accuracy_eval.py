"""Testing-accuracy evaluation against reviewed ground truth (controlled, in-process targets only).

Usage (from ``backend/``)::

    python -m eval.accuracy_eval

1. **ContractShop** – functional contract fixture with five seeded, reviewed defects.
   The deterministic pipeline (catalogue -> baseline generation -> shared validation ->
   journaled execution with contract resolution -> interpretation and correlation) runs
   against an ``httpx.MockTransport`` handler. Ground truth is never passed to any stage.
   TP/FP/FN, precision, recall and F1 are reported at two levels:
   ``confirmed`` (confirmed_contract_violation only) and ``flagged`` (confirmed + suspected
   + specification drift). Inconclusive and review-required observations are counted
   separately and are neither TP nor FP.
2. **VulnShop** – the bundled deliberately vulnerable app, run in-process through
   ``httpx.ASGITransport``. Its ground truth is security-only. Security observations are
   never auto-confirmed, so only *flagged-for-review* recall is meaningful; precision is not
   reported because unmatched observations have no reviewed mapping.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
FLAGGED = {"confirmed_contract_violation", "suspected_defect", "specification_drift"}


async def assess(spec: dict, transport, *, token: str | None, fixtures: dict[str, str], base_url: str,
                 categories=("functional", "edge", "malformed", "security")) -> tuple[list[dict], dict]:
    from types import SimpleNamespace

    from bson import ObjectId

    from app.analyzer.findings import classify_results
    from app.assessment.context import build_assessment_context
    from app.config import Settings
    from app.db.models import AuthConfig, RunConfig, TestCaseInDB, TestResultInDB
    from app.executor.contract import build_contract_resolver
    from app.executor.engine import TestExecutor
    from app.executor.runner import RunContext
    from app.generators.deterministic import DeterministicGenerator

    settings = Settings(_env_file=None, ai_enabled=False, rag_enabled=False)
    session = {"_id": ObjectId(), "intensity": "standard", "categories": list(categories), "path_fixtures": fixtures,
               **({"auth_type": "bearer", "auth_token_encrypted": "evaluation-placeholder"} if token else {})}
    context = build_assessment_context(session, SimpleNamespace(parsed_spec=spec, auth_config=None), user_id="eval",
                                       settings=settings)
    validation = context.validation_context()
    generator = DeterministicGenerator()
    approved, rejected = [], 0
    for endpoint_id, endpoint in context.normalized_endpoints.items():
        for case in generator.generate_for_checks(spec_id=ObjectId(), endpoint=endpoint, checks=context.checks_for(endpoint_id),
                                                  fixtures=fixtures).cases:
            data = {**case.model_dump(), "id": "x"}
            if validation.validate(data):
                rejected += 1
                continue
            approved.append(TestCaseInDB(_id=ObjectId(), **case.model_dump()))
    run = RunContext(ObjectId(), RunConfig(base_url_override=base_url,
                                           auth_override=AuthConfig(type="bearer", token=token) if token else None))
    run.contract_resolver = build_contract_resolver(context.normalized_endpoints, "eval")
    executor = TestExecutor(transport=transport, max_concurrent_requests=1)
    results = []
    try:
        for case in approved:
            outcome = await executor.execute_test_case(case, run)
            results.append(TestResultInDB(_id=ObjectId(outcome.attempt_id), **outcome.model_dump()))
    finally:
        await executor.close()
    findings = classify_results(results, user_id="eval", session_id=None, run_id="eval")
    stats = {"approved_cases": len(approved), "rejected_cases": rejected, "executed": len(results),
             "passed": sum(r.status == "passed" for r in results), "failed": sum(r.status == "failed" for r in results),
             "errors": sum(r.status == "error" for r in results)}
    return findings, stats


def score(findings: list[dict], defects: list[dict], level: str) -> dict:
    accepted = {"confirmed": {"confirmed_contract_violation"}, "flagged": FLAGGED}[level]
    relevant = [d for d in defects if level == "flagged" or d["level"] == "confirmed"]
    considered = [f for f in findings if f["interpretation"] in accepted]
    matched_findings, matched_defects = set(), set()
    for defect in relevant:
        for finding in considered:
            if (finding["endpoint_id"] == defect["endpoint_id"] and finding["interpretation"] in defect["accepted_interpretations"]
                    and str(finding["observed_mismatch"]).startswith(defect["mismatch_prefix"])):
                matched_findings.add(finding["finding_id"])
                matched_defects.add(defect["id"])
    tp = len(matched_defects)
    fp = len([f for f in considered if f["finding_id"] not in matched_findings])
    fn = len(relevant) - tp
    precision = tp / (tp + fp) if tp + fp else None
    recall = tp / (tp + fn) if tp + fn else None
    f1 = 2 * precision * recall / (precision + recall) if precision and recall else (0.0 if precision == 0 or recall == 0 else None)
    return {"level": level, "true_positives": tp, "false_positives": fp, "false_negatives": fn,
            "precision": round(precision, 4) if precision is not None else None,
            "recall": round(recall, 4) if recall is not None else None, "f1": round(f1, 4) if f1 is not None else None,
            "missed": sorted(d["id"] for d in relevant if d["id"] not in matched_defects),
            "unmatched_findings": [f"{f['endpoint_id']} {f['observed_mismatch']}" for f in considered
                                   if f["finding_id"] not in matched_findings]}


async def contractshop(*, functional_only: bool = False) -> dict:
    import httpx

    from app.parsers.openapi import parse_openapi_spec
    from eval.fixtures.contractshop_target import TOKEN, handle

    spec, *_ = await parse_openapi_spec((HERE / "fixtures" / "contractshop.json").read_text(encoding="utf-8"))
    truth = json.loads((HERE / "fixtures" / "contractshop_ground_truth.json").read_text(encoding="utf-8"))
    findings, stats = await assess(spec, httpx.MockTransport(handle), token=TOKEN, fixtures=truth["fixtures"],
                                   base_url="http://127.0.0.1:8009",
                                   categories=("functional",) if functional_only else ("functional", "edge", "malformed", "security"))
    by_interpretation: dict[str, int] = {}
    for finding in findings:
        by_interpretation[finding["interpretation"]] = by_interpretation.get(finding["interpretation"], 0) + 1
    return {"target": "ContractShop (in-process MockTransport)", "execution": stats, "findings": len(findings),
            "by_interpretation": by_interpretation,
            "scores": [score(findings, truth["defects"], "confirmed"), score(findings, truth["defects"], "flagged")],
            "not_counted": {"inconclusive_or_review": sum(f["interpretation"] not in FLAGGED for f in findings)},
            "findings_detail": [{k: f[k] for k in ("endpoint_id", "interpretation", "observed_mismatch", "occurrences")}
                                for f in findings]}


async def vulnshop() -> dict:
    import httpx

    sys.path.insert(0, str(HERE.parents[1] / "demo_targets" / "vulnshop"))
    try:
        import main as vulnshop_app  # noqa: E402 (the bundled demo target, imported in-process)
    except Exception as exc:
        return {"target": "VulnShop", "status": "not_run", "reason": f"demo target import failed: {type(exc).__name__}"}
    from app.parsers.openapi import parse_openapi_spec

    spec, *_ = await parse_openapi_spec((HERE.parents[0] / "app" / "modes" / "specs" / "vulnshop.json").read_text(encoding="utf-8"))
    truth = json.loads((HERE.parents[1] / "demo_targets" / "vulnshop" / "GROUND_TRUTH.json").read_text(encoding="utf-8"))
    findings, stats = await assess(spec, httpx.ASGITransport(app=vulnshop_app.app), token=vulnshop_app.ALICE_TOKEN,
                                   fixtures={"user_id": "1", "product_id": "1"}, base_url="http://127.0.0.1:8001")
    # A security ground-truth item is matched only by a *security* observation on its endpoint;
    # an unrelated contract or drift observation on the same endpoint is not a detection.
    security_endpoints = {f["endpoint_id"] for f in findings
                          if f["classification"] == "security" or f["finding_type"] == "security_finding"}
    from app.parsers.common import generate_endpoint_id
    hits = [item["id"] for item in truth
            if generate_endpoint_id(*item["endpoint"].split(" ", 1)) in security_endpoints]
    return {"target": "VulnShop (in-process ASGITransport)", "execution": stats, "findings": len(findings),
            "ground_truth_items": len(truth), "flagged_for_review_recall": round(len(hits) / len(truth), 4),
            "matched_items": hits, "precision": None,
            "other_observations": [f"{f['endpoint_id']} {f['interpretation']} {f['observed_mismatch']}" for f in findings
                                   if f["endpoint_id"] not in security_endpoints],
            "precision_note": "Not reported: security observations are never auto-confirmed and unmatched observations have no reviewed mapping.",
            "explanation": "The bundled VulnShop specification documents only 200/422 responses and untyped request bodies, so "
                           "the contract-driven catalogue has no documented denial (401/403/404) or property constraints to "
                           "test the authorization and resource flaws against."}


async def evaluate_functional(output: Path | None) -> dict:
    """Run V2.3 functional-contract accuracy only; never import or run security targets."""
    result = {
        "evaluation": "V2.3 independent functional contract accuracy",
        "contractshop": await contractshop(functional_only=True),
        "scope": {"categories": ["functional"], "security_fixtures_executed": False},
        "strategy": "deterministic_only (AI-generated scenarios are not scored: no live model was used)",
    }
    if output:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(result, indent=2), encoding="utf-8")
    return result


async def evaluate(output: Path | None) -> dict:
    result = {"contractshop": await contractshop(), "vulnshop": await vulnshop(),
              "strategy": "deterministic_only (AI-generated scenarios are not scored: no live model was used)"}
    if output:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(result, indent=2), encoding="utf-8")
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--output", type=Path, default=HERE / "results" / "accuracy_eval.json")
    parser.add_argument("--functional-only", action="store_true",
                        help="run the independent V2.3 functional-contract evaluation only")
    args = parser.parse_args()
    import logging

    import structlog
    structlog.configure(wrapper_class=structlog.make_filtering_bound_logger(logging.WARNING))
    if args.functional_only and args.output == HERE / "results" / "accuracy_eval.json":
        args.output = HERE / "results" / "accuracy_eval_v2_3_functional.json"
    result = asyncio.run(evaluate_functional(args.output) if args.functional_only else evaluate(args.output))
    printable = {name: {k: v for k, v in part.items() if k != "findings_detail"} for name, part in result.items() if isinstance(part, dict)}
    print(json.dumps(printable, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
