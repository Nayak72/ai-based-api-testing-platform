"""Read-only security evaluation and its intended-contract boundaries."""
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
async def test_review_candidate_is_identity_specific_and_does_not_confirm_finding():
    result = await evaluate()
    original, intended = result["results"]["original"], result["results"]["intended"]
    assert not result["ground_truth_used_in_generation_or_classification"]
    assert original["ground_truth_items"] == intended["ground_truth_items"] == 7
    assert original["review_candidates"] == 0 and original["review_candidate_recall"] == 0
    assert intended["executed_security_checks"] == 2 and intended["review_candidates"] == 1
    assert intended["matched_candidate_items"] == ["bola_users"]
    assert intended["evidence_supported_reviewed_findings"] == 0
    evidence = intended["candidate_details"][0]
    assert evidence["scenario_intents"] == ["security.cross_identity_access"]
    assert evidence["identities"] == ["secondary"] and evidence["observed_mismatch"] == "status:200"


@pytest.mark.asyncio
async def test_no_secondary_identity_is_blocked_and_no_mutations_occur():
    target = load_target()
    before = json.dumps(target.USERS, sort_keys=True)
    parsed, *_ = await parse_openapi_spec(INTENDED_SPEC.read_text(encoding="utf-8"))
    findings, stats = await assess_security(parsed, target, secondary_available=False)
    assert stats["checks_blocked_missing_prerequisites"] >= 1
    assert stats["review_candidates"] == 0
    assert not any(f.get("confirmation_status") == "confirmed" for f in findings)
    assert json.dumps(target.USERS, sort_keys=True) == before


def test_intended_contract_excludes_vulnerability_labels_from_generation_input():
    contract = json.loads(INTENDED_SPEC.read_text(encoding="utf-8"))
    serialized = json.dumps(contract).lower()
    assert "flaw" not in serialized and "bola" not in serialized and "mass assignment" not in serialized
    assert "403" in contract["paths"]["/users/{user_id}"]["get"]["responses"]


def test_original_spec_flaw_descriptions_are_removed_before_planning():
    original = {"info": {"description": "secret finding"}, "paths": {"/demo": {"get":
        {"summary": "flaw label", "description": "known flaw", "responses": {"200": {}}}}}}
    cleaned = assessment_input(original)
    assert "flaw" not in json.dumps(cleaned) and "secret finding" not in json.dumps(cleaned)
    assert original["paths"]["/demo"]["get"]["summary"] == "flaw label"
