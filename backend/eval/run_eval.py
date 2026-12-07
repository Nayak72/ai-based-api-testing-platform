#!/usr/bin/env python3
"""Compare exported, explicitly confirmed findings with VulnShop ground truth.

This offline scorer does not execute an assessment or establish coverage. Only
compare runs after independently verifying that the same approved assessment
scope was actually generated and executed.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

VULNSHOP_GROUND_TRUTH = Path(__file__).resolve().parents[2] / "demo_targets/vulnshop/GROUND_TRUTH.json"


def load_ground_truth(path: Path = VULNSHOP_GROUND_TRUTH) -> list[dict[str, Any]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    entries = data.get("expected_findings", []) if isinstance(data, dict) else data
    if not isinstance(entries, list) or any(not isinstance(item, dict) or not (item.get("id") or item.get("finding_id")) for item in entries):
        raise ValueError("Ground truth must contain entries with stable IDs")
    return entries


def score_results(findings: list[dict], ground_truth: list[dict] | dict) -> dict[str, Any]:
    entries = ground_truth.get("expected_findings", []) if isinstance(ground_truth, dict) else ground_truth
    expected = {str(item.get("id") or item.get("finding_id")) for item in entries}
    confirmed: set[str] = set()
    suspected: set[str] = set()
    inconclusive: set[str] = set()
    for finding in findings:
        classification = str(finding.get("classification") or finding.get("category") or "").lower()
        if classification not in {"security", "security_finding"}:
            continue
        state = str(finding.get("confirmation_status") or "").lower()
        identifier = finding.get("ground_truth_id") or finding.get("finding_id") or finding.get("id")
        if not identifier:
            raise ValueError("Security findings require a stable ID for evaluation")
        if state == "confirmed":
            confirmed.add(str(identifier))
        elif state == "suspected":
            suspected.add(str(identifier))
        elif state == "inconclusive":
            inconclusive.add(str(identifier))

    # An export alone cannot prove which checks ran or whether unmatched findings
    # are actually incorrect. Calling these false negatives/positives would make
    # unexecuted scope look like a measured benchmark.
    return {
        "matched_confirmed": sorted(confirmed & expected),
        "unmatched_confirmed": sorted(confirmed - expected),
        "unmatched_ground_truth": sorted(expected - confirmed),
        "true_positives": None, "false_positives": None, "false_negatives": None,
        "suspected": sorted(suspected), "inconclusive": sorted(inconclusive),
        "precision": None, "recall": None, "f1": None,
        "scope_verified": False,
        "reason": "The offline export does not establish executed scope or verify unmatched findings.",
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("findings", type=Path, help="JSON array of explicitly classified findings")
    parser.add_argument("--ground-truth", type=Path, default=VULNSHOP_GROUND_TRUTH)
    args = parser.parse_args()
    findings = json.loads(args.findings.read_text(encoding="utf-8"))
    if not isinstance(findings, list):
        parser.error("findings must be a JSON array")
    print(json.dumps(score_results(findings, load_ground_truth(args.ground_truth)), indent=2))
