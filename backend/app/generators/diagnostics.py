"""Bounded, non-content-bearing candidate rejection diagnostics."""

COUNTS = ("raw_model_scenarios", "structurally_rejected", "semantically_rejected",
          "uninspected_scenarios", "unknown_responses", "preflight_failures", "admission_failures")
REASON_CODES = frozenset({"invalid_structure", "invalid_coverage_target", "invalid_scenario_intent",
    "identity_mismatch", "identity_unavailable", "invalid_request_method", "invalid_expected_status",
    "invalid_request_body", "fixture_required", "unsupported_constraint", "contract_or_safety"})
MAX_COUNT = 1_000_000


def merge_diagnostics(current: dict | None, delta: dict | None) -> dict:
    """Merge only known aggregate counters; discard any untrusted content."""
    result = {key: 0 for key in COUNTS}
    result["reason_counts"] = {}
    for value in (current, delta):
        if not isinstance(value, dict):
            continue
        for key in COUNTS:
            amount = value.get(key)
            if isinstance(amount, int) and not isinstance(amount, bool) and amount >= 0:
                result[key] = min(MAX_COUNT, result[key] + amount)
        reasons = value.get("reason_counts")
        if isinstance(reasons, dict):
            for key, amount in reasons.items():
                if key in REASON_CODES and isinstance(amount, int) and not isinstance(amount, bool) and amount >= 0:
                    result["reason_counts"][key] = min(MAX_COUNT, result["reason_counts"].get(key, 0) + amount)
    return result
