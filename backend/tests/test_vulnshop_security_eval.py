"""OWASP API Top 10 (2023) security evaluation and intended-contract isolation tests."""
import importlib.util
import json

import pytest

from app.parsers.openapi import parse_openapi_spec
from eval.vulnshop_security_eval import INTENDED_SPEC, TARGET_DIR, assess_security, assessment_input, evaluate


def load_target():
    spec = importlib.util.spec_from_file_location("vulnshop_test_eval", TARGET_DIR / "main.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.asyncio
async def test_owasp_evaluation_matrix_separates_vulnerable_and_compliant_endpoints():
    result = await evaluate()
    assert not result["ground_truth_used_in_generation_or_classification"]
    intended = result["results"]["intended"]
    truth = json.loads((TARGET_DIR / "GROUND_TRUTH.json").read_text(encoding="utf-8"))
    assert intended["ground_truth_items"] == len(truth) == 12
    summary = result["confusion_summary"]
    # Real executed observations detect genuine vulnerabilities (TP >= 5) and low false positives on /v2 endpoints
    assert summary["true_positives"] >= 5
    assert summary["true_negatives"] >= 5
    owasp_categories = {row["owasp_category"] for row in result["evaluation_matrix"]}
    assert owasp_categories == {f"API{i}:2023" for i in range(1, 11)}


@pytest.mark.asyncio
async def test_no_secondary_identity_blocks_bola_checks_without_mutation():
    target = load_target()
    before = json.dumps(target.USERS, sort_keys=True)
    parsed, *_ = await parse_openapi_spec(INTENDED_SPEC.read_text(encoding="utf-8"))
    findings, stats = await assess_security(parsed, target, secondary_available=False, methods_allowed=("GET",))
    assert stats["checks_blocked_missing_prerequisites"] >= 1
    assert not any(f.get("confirmation_status") == "confirmed" for f in findings)
    assert json.dumps(target.USERS, sort_keys=True) == before


def test_intended_contract_excludes_vulnerability_labels_from_generation_input():
    contract = json.loads(INTENDED_SPEC.read_text(encoding="utf-8"))
    serialized = json.dumps(contract).lower()
    assert "flaw" not in serialized and "bola" not in serialized and "mass assignment" not in serialized
    assert "403" in contract["paths"]["/users/{user_id}"]["get"]["responses"]


def test_original_spec_flaw_descriptions_are_removed_before_planning():
    original = {
        "info": {"description": "secret finding"},
        "paths": {"/demo": {"get": {"summary": "flaw label", "description": "known flaw", "responses": {"200": {}}}}},
    }
    cleaned = assessment_input(original)
    assert "flaw" not in json.dumps(cleaned) and "secret finding" not in json.dumps(cleaned)
    assert original["paths"]["/demo"]["get"]["summary"] == "flaw label"
