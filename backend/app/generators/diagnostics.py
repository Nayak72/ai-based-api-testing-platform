"""Bounded, non-content-bearing candidate rejection diagnostics."""
from __future__ import annotations

from datetime import UTC, datetime

from app.safety.redaction import redact, redact_fixtures

COUNTS = ("raw_model_scenarios", "structurally_rejected", "semantically_rejected",
          "uninspected_scenarios", "unknown_responses", "preflight_failures", "admission_failures")
REASON_CODES = frozenset({"invalid_structure", "invalid_coverage_target", "invalid_scenario_intent",
    "identity_mismatch", "identity_unavailable", "invalid_request_method", "invalid_expected_status",
    "invalid_request_body", "fixture_required", "unsupported_constraint", "contract_or_safety"})
MAX_COUNT = 1_000_000
HISTORY_LIMIT = 50
HISTORY_FIELDS = (
    "generation_job_id",
    "generation_unit_id",
    "candidate_reference",
    "safe_scenario_summary",
    "rejection_reason_code",
    "validation_summary",
    "provider",
    "model",
    "timestamp",
)


def sanitize_history_entry(entry: dict, fixtures=()) -> dict | None:
    """Return a bounded, fixture-redacted diagnostic history record, or None if invalid."""
    if not isinstance(entry, dict):
        return None
    reason = str(entry.get("rejection_reason_code") or "contract_or_safety")
    if reason not in REASON_CODES:
        reason = "contract_or_safety"
    clean: dict[str, str] = {}
    for field in HISTORY_FIELDS:
        raw = entry.get(field)
        if field == "rejection_reason_code":
            clean[field] = reason
        elif field == "timestamp":
            clean[field] = str(raw)[:64] if raw else datetime.now(UTC).isoformat()
        elif raw is None:
            clean[field] = ""
        else:
            text = redact_fixtures(redact(str(raw)), fixtures)
            clean[field] = str(text)[:180]
    return clean


def merge_diagnostics(current: dict | None, delta: dict | None, *, fixtures=()) -> dict:
    """Merge known aggregate counters and bounded sanitized history; discard untrusted content."""
    result: dict = {key: 0 for key in COUNTS}
    result["reason_counts"] = {}
    history: list[dict] = []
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
        raw_history = value.get("history")
        if isinstance(raw_history, list):
            for item in raw_history:
                sanitized = sanitize_history_entry(item, fixtures)
                if sanitized is not None:
                    history.append(sanitized)
    if len(history) > HISTORY_LIMIT:
        history = history[-HISTORY_LIMIT:]
    result["history"] = history
    result["total_rejection_count"] = result["structurally_rejected"] + result["semantically_rejected"]
    result["retained_history_count"] = len(history)
    return result
