"""Execution metrics over unique case IDs and immutable attempt records."""

from collections import Counter


def latest_attempts(results):
    ordered = sorted(results, key=lambda r: (r.created_at.timestamp(), str(r.id)))
    return list({str(row.test_case_id): row for row in ordered}.values())


def execution_metrics(results, approved_ids=None):
    latest = latest_attempts(results)
    counts = Counter(result.status for result in latest)
    passed, failed = counts["passed"], counts["failed"]
    assertions = [item for result in latest for item in result.assertions]
    evaluable = [item for item in assertions if item.outcome != "not_evaluable"]
    passed_assertions = sum(item.outcome == "passed" or (item.outcome is None and item.result) for item in evaluable)
    recorded_counts = {
        "total": len(latest),
        "passed": passed,
        "failed": failed,
        "errors": counts["error"],
        "skipped": counts["skipped"],
        "blocked": counts["blocked"],
    }
    dispatched = {str(r.test_case_id) for r in results if r.dispatch_attempted}
    received = {str(r.test_case_id) for r in results if r.response}
    approved = set(approved_ids or [])
    unknown = any(r.dispatch_attempted is None for r in results)
    return {
        **recorded_counts,
        "attempt_records": len(results),
        "prepared_cases": len({str(r.test_case_id) for r in results if r.prepared_request}),
        "dispatched_cases": len(dispatched),
        "responses_received": len(received),
        "dispatch_coverage": 100 * len(dispatched & approved) / len(approved) if approved and not unknown else None,
        "response_coverage": 100 * len(received & dispatched) / len(dispatched) if dispatched and not unknown else None,
        "inconclusive": counts["inconclusive"],
        "cancelled": counts["cancelled"],
        "other": sum(
            count
            for status, count in counts.items()
            if status not in {"passed", "failed", "error", "skipped", "blocked", "inconclusive", "cancelled"}
        ),
        "pass_rate": 100 * passed / (passed + failed) if passed + failed else None,
        "assertions_evaluable": len(evaluable),
        "assertions_passed": passed_assertions,
        "assertion_pass_rate": 100 * passed_assertions / len(evaluable) if evaluable else None,
    }
