"""Shared, evidence-derived report data used by HTML, PDF and JSON export."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime
import json

from app.safety.redaction import redact, redact_assertion, redact_result, redact_url


def _sanitize_result(result) -> dict:
    return redact_result(result.model_dump(mode="json"))


def deduplicate_findings(records: list[dict]) -> list[dict]:
    """Deduplicate unreviewed rows without discarding explicit review decisions."""
    reviewed = {"confirmed", "dismissed"}
    upgraded = [row for row in records if row.get("triage_version") == 2]
    covered = {str(item) for row in upgraded for item in row.get("evidence_result_ids", [])}
    selected = upgraded + [row for row in records if row.get("triage_version") != 2 and
                           (row.get("confirmation_status") in reviewed or str(row.get("result_id")) not in covered)]
    output = []
    seen = set()
    for row in selected:
        state = row.get("confirmation_status")
        # A reviewed row is not interchangeable with a later, unreviewed
        # observation, and conflicting review states must remain visible.
        key = (str(row.get("finding_id") or row.get("result_id") or row.get("_id")),
               state if state in reviewed else "unreviewed", str(row.get("result_id") or "") if state in reviewed else "")
        if key in seen:
            continue
        seen.add(key)
        safe = redact({key: value for key, value in row.items() if key != "_id"})
        if isinstance(safe.get("failed_assertions"), list):
            safe["failed_assertions"] = [redact_assertion(item) if isinstance(item, dict) else item
                                         for item in safe["failed_assertions"]]
            # Existing rows can contain values copied from assertions before
            # path-aware redaction was introduced.
            if any(isinstance(item, dict) and item.get("expected") == "[REDACTED]"
                   for item in safe["failed_assertions"]):
                safe["expected_behaviour"] = [item.get("expected") for item in safe["failed_assertions"]
                                              if isinstance(item, dict)]
        if "finding_id" not in safe:
            safe["finding_id"] = str(row.get("result_id") or row.get("_id"))
        output.append(safe)
    return output


@dataclass
class ReportData:
    run: object
    results: list
    findings: list[dict]
    disclaimer: str
    generated_at: datetime

    @property
    def summary(self) -> dict:
        counts = Counter(result.status for result in self.results)
        passed, failed = counts["passed"], counts["failed"]
        assertions = [item for result in self.results for item in result.assertions]
        evaluable = [item for item in assertions if item.outcome != "not_evaluable"]
        passed_assertions = sum(item.outcome == "passed" or (item.outcome is None and item.result) for item in evaluable)
        recorded_counts = {
            "total": len(self.results), "passed": passed, "failed": failed,
            "errors": counts["error"], "skipped": counts["skipped"], "blocked": counts["blocked"],
        }
        return {
            **recorded_counts,
            "inconclusive": counts["inconclusive"], "cancelled": counts["cancelled"],
            "other": sum(count for status, count in counts.items() if status not in {"passed", "failed", "error", "skipped", "blocked", "inconclusive", "cancelled"}),
            "duration_seconds": self.run.summary.duration_seconds,
            "pass_rate": 100 * passed / (passed + failed) if passed + failed else None,
            "assertions_evaluable": len(evaluable), "assertions_passed": passed_assertions,
            "assertion_pass_rate": 100 * passed_assertions / len(evaluable) if evaluable else None,
            "persisted_summary_mismatch": any(
                getattr(self.run.summary, field) != count for field, count in recorded_counts.items()
            ),
        }

    def to_json(self) -> dict:
        config = self.run.config
        target = config.base_url_override or config.spec_base_url or ""
        payload = {
            "run": {"id": str(self.run.id), "name": self.run.name, "spec_id": str(self.run.spec_id),
                    "status": self.run.status, "trigger": self.run.trigger,
                    "started_at": self.run.started_at.isoformat() if self.run.started_at else None,
                    "completed_at": self.run.completed_at.isoformat() if self.run.completed_at else None,
                    "config": {"mode": config.mode, "intensity": config.intensity,
                               "target": redact_url(target) if target else None,
                               "categories": list(config.categories), "timeout_seconds": config.timeout_seconds,
                               "concurrency": config.concurrency, "max_total_requests": config.max_total_requests}},
            "summary": self.summary, "finding_summary": self.finding_summary, "findings": self.findings,
            "results": [_sanitize_result(result) for result in self.results],
            "owasp_coverage": [item.model_dump(mode="json") for item in self.run.owasp_coverage],
            "result_integrity": self.run.result_integrity.model_dump(mode="json"),
            "generated_at": self.generated_at.isoformat(), "disclaimer": self.disclaimer,
        }
        return json.loads(json.dumps(payload, default=str))

    @property
    def finding_summary(self) -> dict:
        counts = Counter(item.get("confirmation_status") or "inconclusive" for item in self.findings)
        return {key: counts[key] for key in ("confirmed", "suspected", "inconclusive", "dismissed")}


def make_report_data(run, results, findings, disclaimer: str) -> ReportData:
    from app.db.models import TestResultInDB
    safe_run = run.model_copy(deep=True)
    safe_run.name = redact(safe_run.name)
    for name in ("base_url_override", "spec_base_url"):
        value = getattr(safe_run.config, name, None)
        if value:
            setattr(safe_run.config, name, redact_url(value))
    safe_run.config.auth_override = None
    safe_run.config.auth_secondary = None
    safe_run.config.spec_auth_config = None
    safe_results = [TestResultInDB.model_validate(_sanitize_result(item)) for item in results]
    return ReportData(run=safe_run, results=safe_results, findings=deduplicate_findings(findings),
                      disclaimer=disclaimer, generated_at=datetime.now(UTC))
