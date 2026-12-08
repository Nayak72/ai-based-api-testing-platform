"""Independent, scenario-level functional evaluation using a controlled local transport.

Run from backend/: ``python -m eval.response_lab_eval``. Each target response is
executed through the real HTTP executor and finding classifier; no server is
started and no remote service is contacted. The separate ground truth is loaded
only after all cases have been executed and classified.
"""
from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path

import httpx
from bson import ObjectId

from app.agents.suite_review import ValidationContext
from app.analyzer.findings import classify_results
from app.db.models import RunConfig, TestCaseInDB, TestResultInDB
from app.executor.contract import build_contract_resolver
from app.executor.engine import TestExecutor
from app.executor.runner import RunContext
from app.parsers import extract_endpoints
from app.parsers.openapi import parse_openapi_spec
from eval.fixtures.response_lab_target import handle

HERE = Path(__file__).resolve().parent
FIXTURES = HERE / "fixtures"

# These are input cases, not labels or expected detector results. Their expected
# statuses come from the separately authored contract for each exercised path.
SCENARIOS = ("ok", "accepted", "empty", "validation", "bad_type", "bad_enum", "bad_number", "bad_string",
             "bad_null", "missing_header", "invalid_definition", "incomplete_body", "transport_failure", "missing_fixture")


def make_case(name: str, endpoint_id: str) -> TestCaseInDB:
    allowed = [422] if name == "validation" else [200, 202, 204]
    assertions = ([{"type": "json_path", "path": "$.broken[", "operator": "eq", "value": 1}]
                  if name == "invalid_definition" else [])
    return TestCaseInDB(_id=ObjectId(), spec_id=ObjectId(), endpoint_id=endpoint_id, category="functional",
        subcategory="controlled", title=f"ResponseLab {name}", description="Controlled response behavior",
        request={"method": "GET", "path": f"/cases/{name}"},
        expected={"status_code": allowed[0], "allowed_status_codes": allowed, "assertions": assertions},
        metadata={"generated_by": "evaluation", "generation_prompt_hash": "manual-v1", "tokens_used": 0,
                  "request_hash": name, "identity": "primary"})


async def observe() -> list[dict]:
    """Execute without loading expected findings or using truth as test inputs."""
    spec, *_ = await parse_openapi_spec((FIXTURES / "response_lab_contract.json").read_text(encoding="utf-8"))
    endpoints = extract_endpoints(spec)
    if len(endpoints) != 1:
        raise ValueError("ResponseLab must define exactly one endpoint")
    endpoint = endpoints[0]
    executor = TestExecutor(transport=httpx.MockTransport(handle), max_concurrent_requests=1)
    observations = []
    try:
        for name in SCENARIOS:
            case = make_case(name, endpoint["endpoint_id"])
            fixture = {} if name == "missing_fixture" else {"scenario": name}
            context = ValidationContext(endpoints={endpoint["endpoint_id"]: endpoint}, intensity="standard",
                identities={"primary": False, "secondary": False, "anonymous": True}, declared_fixtures=fixture)
            problems = context.validate({**case.model_dump(), "id": str(case.id)})
            if problems:
                observations.append({"id": name, "result_status": "not_executed", "dispatch": False,
                                     "validation_errors": problems, "findings": []})
                continue
            run = RunContext(ObjectId(), RunConfig(base_url_override="http://127.0.0.1:8091"))
            run.contract_resolver = build_contract_resolver({endpoint["endpoint_id"]: endpoint}, "response-lab")
            outcome = await executor.execute_test_case(case, run)
            result = TestResultInDB(_id=ObjectId(outcome.attempt_id), **outcome.model_dump())
            findings = classify_results([result], user_id="eval", session_id=None, run_id="eval")
            observations.append({"id": name, "result_status": result.status, "dispatch": bool(result.dispatch_attempted),
                "findings": [{"interpretation": finding["interpretation"], "mismatch": finding["observed_mismatch"]}
                             for finding in findings]})
    finally:
        await executor.close()
    return observations


def score(observations: list[dict], reviewed_cases: list[dict]) -> dict:
    by_id = {row["id"]: row for row in observations}
    tp = fp = fn = 0
    detail = []
    for truth in reviewed_cases:
        observation = by_id[truth["id"]]
        interpretations = {item["interpretation"] for item in observation["findings"]}
        flagged = [item for item in observation["findings"] if item["interpretation"] in
                   {"confirmed_contract_violation", "suspected_defect", "specification_drift"}]
        positive = bool(flagged)
        if truth["expect"] == "defect":
            matched = any(item.get("mismatch") == truth.get("expected_mismatch") for item in flagged)
            tp += int(matched)
            fn += int(not matched)
            fp += sum(item.get("mismatch") != truth.get("expected_mismatch") for item in flagged)
        else:
            fp += int(positive)
        expected = truth["expect"]
        correctly_classified = (
            matched and len(flagged) == 1 if expected == "defect" else
            (not positive and observation["result_status"] == "passed") if expected == "clean" else
            ("test_definition_error" in interpretations and not positive) if expected == "invalid_definition" else
            ("inconclusive_observation" in interpretations and not positive) if expected == "inconclusive" else
            ("environment_error" in interpretations and not positive) if expected == "environment" else
            (observation["result_status"] == "not_executed" and not observation["dispatch"]) if expected == "missing_fixture"
            else False)
        detail.append({"id": truth["id"], "feature": truth["feature"], "expected": truth["expect"],
                       "correctly_classified": correctly_classified, "observed": observation})
    precision = tp / (tp + fp) if tp + fp else None
    recall = tp / (tp + fn) if tp + fn else None
    f1 = (2 * precision * recall / (precision + recall) if precision is not None and recall is not None
          and precision + recall else (0.0 if precision is not None and recall is not None else None))
    return {"true_positives": tp, "false_positives": fp, "false_negatives": fn,
        "precision": round(precision, 4) if precision is not None else None,
        "recall": round(recall, 4) if recall is not None else None,
        "f1": round(f1, 4) if f1 is not None else None,
        "inconclusive_observations": sum(any(f["interpretation"] == "inconclusive_observation" for f in row["findings"])
                                         for row in observations),
        "invalid_test_definitions": sum(any(f["interpretation"] == "test_definition_error" for f in row["findings"])
                                        for row in observations),
        "environment_observations": sum(any(f["interpretation"] == "environment_error" for f in row["findings"])
                                        for row in observations),
        "missing_fixture_cases": sum(row["result_status"] == "not_executed" for row in observations),
        "correctly_classified_cases": sum(case["correctly_classified"] for case in detail),
        "manually_specified_cases": len(reviewed_cases), "externally_reviewed_findings": 0, "cases": detail}


async def evaluate(output: Path | None = None) -> dict:
    observations = await observe()
    truth = json.loads((FIXTURES / "response_lab_ground_truth.json").read_text(encoding="utf-8"))
    result = {"target": "ResponseLab (in-process MockTransport)", "scoring_unit": "scenario",
              "metrics": score(observations, truth["cases"]),
              "limitations": ["Ground truth was manually authored separately but has no independent external review.",
                  "Hand-authored cases assess the executor and classifier, not autonomous test-generation recall.",
                  "This bounded fixture does not establish general API accuracy or security coverage."]}
    if output:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(result, indent=2), encoding="utf-8")
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=HERE / "results" / "response_lab_eval.json")
    args = parser.parse_args()
    result = asyncio.run(evaluate(args.output))
    print(json.dumps({key: value for key, value in result["metrics"].items() if key != "cases"}, indent=2))


if __name__ == "__main__":
    main()
