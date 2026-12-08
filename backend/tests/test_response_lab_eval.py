"""Checks the evaluation protocol and measured behavior, not a required accuracy score."""
import json

import pytest

from eval import response_lab_eval


@pytest.mark.asyncio
async def test_controlled_evaluation_exercises_alternative_statuses_and_prerequisites(tmp_path):
    output = tmp_path / "result.json"
    result = await response_lab_eval.evaluate(output)
    rows = {item["id"]: item for item in result["metrics"]["cases"]}
    assert rows["ok"]["correctly_classified"] and rows["ok"]["observed"]["findings"] == []
    for name in ("accepted", "empty", "validation"):
        assert rows[name]["correctly_classified"] and rows[name]["observed"]["result_status"] == "passed"
    assert rows["missing_header"]["correctly_classified"]
    assert any(f["mismatch"] == "missing_header:x-trace-id" for f in rows["missing_header"]["observed"]["findings"])
    assert rows["invalid_definition"]["correctly_classified"]
    assert rows["incomplete_body"]["correctly_classified"]
    assert rows["transport_failure"]["correctly_classified"]
    assert rows["missing_fixture"]["correctly_classified"]
    assert not rows["missing_fixture"]["observed"]["dispatch"]
    assert result["metrics"]["externally_reviewed_findings"] == 0
    assert json.loads(output.read_text())["scoring_unit"] == "scenario"


def test_scoring_penalizes_false_positives_and_missed_defects():
    observations = [
        {"id": "true", "result_status": "failed", "dispatch": True,
         "findings": [{"interpretation": "confirmed_contract_violation", "mismatch": "type:item:number"}]},
        {"id": "missed", "result_status": "passed", "dispatch": True, "findings": []},
        {"id": "false", "result_status": "failed", "dispatch": True,
         "findings": [{"interpretation": "suspected_defect", "mismatch": "unexpected"}]},
    ]
    truth = [{"id": "true", "expect": "defect", "feature": "x", "expected_mismatch": "type:item:number"},
             {"id": "missed", "expect": "defect", "feature": "y", "expected_mismatch": "missing:item"},
             {"id": "false", "expect": "clean", "feature": "z"}]
    score = response_lab_eval.score(observations, truth)
    assert (score["true_positives"], score["false_positives"], score["false_negatives"]) == (1, 1, 1)
    assert score["precision"] == score["recall"] == score["f1"] == 0.5


def test_unrelated_finding_on_defect_case_is_both_false_positive_and_false_negative():
    observations = [{"id": "one", "result_status": "failed", "dispatch": True,
                     "findings": [{"interpretation": "suspected_defect", "mismatch": "status:500"}]}]
    truth = [{"id": "one", "expect": "defect", "feature": "enum", "expected_mismatch": "constraint:state:enum"}]
    score = response_lab_eval.score(observations, truth)
    assert (score["true_positives"], score["false_positives"], score["false_negatives"]) == (0, 1, 1)
