"""Shared, evidence-derived report data used by HTML, PDF and JSON export."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from bson import ObjectId
from datetime import UTC, datetime
import json

from app.executor.metrics import execution_metrics
from app.safety.redaction import redact, redact_assertion, redact_result, redact_url


def _sanitize_result(result) -> dict:
    return redact_result(result.model_dump(mode="json"))


def deduplicate_findings(records: list[dict]) -> list[dict]:
    """Deduplicate unreviewed rows without discarding explicit review decisions."""
    reviewed = {"confirmed", "dismissed"}
    upgraded = [row for row in records if (row.get("triage_version") or 0) >= 2]
    covered = {str(item) for row in upgraded for item in row.get("evidence_result_ids", [])}
    selected = upgraded + [row for row in records if (row.get("triage_version") or 0) < 2 and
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
class AssessmentReportData:
    run: object
    results: list
    findings: list[dict]
    disclaimer: str
    generated_at: datetime

    assessment: dict = field(default_factory=dict)
    report_id: str = field(default_factory=lambda: str(ObjectId()))

    @property
    def retrieval_activity(self):
        planning = [{**row, "stage": "planning"} for row in self.assessment.get("planning_retrieval", [])]
        generation = [row["retrieval_activity"] for row in self.assessment.get("generation_units", [])
                      if row.get("retrieval_activity")]
        triage = []
        for row in self.findings:
            for activity in row.get("knowledge_activity") or ([row["retrieval_activity"]] if row.get("retrieval_activity") else []):
                triage.append({**activity, "finding_id": row.get("finding_id"), "endpoint_id": row.get("endpoint_id"),
                               "passages": row.get("rag_sources", []) if activity.get("method") != "contract_lookup" else []})
        return planning + generation + triage

    @property
    def knowledge_usage(self) -> dict:
        """Which stages used vector, lexical, static-section or contract lookups (from records only)."""
        labels = {"hybrid": "vector_retrieval", "vector": "vector_retrieval", "vector_retrieval": "vector_retrieval",
                  "lexical": "lexical_retrieval", "lexical_retrieval": "lexical_retrieval",
                  "section_lookup": "section_lookup", "contract_lookup": "contract_lookup"}
        usage: dict[str, dict[str, int]] = {}
        for row in self.retrieval_activity:
            stage = row.get("stage") or "unknown"
            if row.get("status") in {"disabled", "not_needed", None}:
                method = "not_used"
            elif row.get("reused_context") or row.get("cache_hit"):
                method = "reused"
            else:
                method = labels.get(row.get("method"), "not_used" if row.get("method") in {None, "none"} else row.get("method"))
            usage.setdefault(stage, {})
            usage[stage][method] = usage[stage].get(method, 0) + 1
        return usage

    @property
    def check_coverage(self) -> dict:
        from app.generators.coverage import summarize
        units = self.assessment.get("generation_units", [])
        entries = [entry for unit in units for entry in unit.get("coverage") or []]
        executed = {str(r.test_case_id) for r in self.results if r.dispatch_attempted}
        approved = set(self.run.config.test_case_ids or [])
        for entry in entries:
            entry["approved_case_ids"] = [cid for cid in entry.get("validated_case_ids") or [] if cid in approved]
            entry["executed_case_ids"] = [cid for cid in entry.get("validated_case_ids") or [] if cid in executed]
        complete = bool(units) and all("coverage" in unit for unit in units)
        return {"complete": complete, "summary": summarize(entries) if complete else None,
                "entries": entries if complete else []}

    @property
    def correlation(self) -> dict:
        multi = [row for row in self.findings if len(row.get("supporting_case_ids") or []) > 1]
        return {"findings": len(self.findings), "correlated_findings": len(multi),
                "supporting_records": sum(len(row.get("evidence_result_ids") or []) for row in self.findings)}

    @property
    def generation_metrics(self):
        units = self.assessment.get("generation_units", [])
        collected = [unit for unit in units if "validation" in unit]
        validated = set().union(*(u["validation"]["accepted"] for u in collected))
        rejected = set().union(*(u["validation"]["rejected"] for u in collected)) - validated
        total = len(validated) + len(rejected)
        complete = bool(units) and len(collected) == len(units)
        persisted = self.assessment.get("generation_metrics") or {}
        return {
            **{key: persisted.get(key) for key in (
                "strategy", "applicable_checks", "blocked_checks", "deterministically_covered_checks", "ai_enhanced_checks",
                "baseline_check_coverage", "overall_generation_coverage", "ai_enhancement_coverage", "ai_calls",
                "generated_cases", "duplicate_cases", "retrieval_operations", "retrieval_cache_hit_rate",
                "generation_cache_hit_rate", "tokens_total", "prompt_tokens", "completion_tokens", "timings_ms",
                "provider_metrics_source", "provider_attempts", "completed_provider_calls", "failed_provider_calls",
                "unresolved_provider_calls", "provider_retries", "fallback_calls", "actual_reported_tokens",
                "unresolved_usage_attempts", "unresolved_token_reservations")},
            "planned_generation_units": len(units) if self.assessment else None,
            "units_with_validation_evidence": len(collected) if self.assessment else None,
            "validated_cases": len(validated) if complete else None,
            "rejected_cases": len(rejected) if complete else None,
            "validation_acceptance_rate": 100 * len(validated) / total if complete and total else None,
            "baseline_unit_coverage": (100 * sum(bool(u["validation"]["baseline"]) for u in collected) / len(units)
                                       if complete else None),
            "validated_unit_coverage": (100 * sum(bool(u["validation"]["accepted"]) for u in collected) / len(units)
                                        if complete else None),
        }

    @property
    def summary(self) -> dict:
        metrics = execution_metrics(self.results, self.run.config.test_case_ids)
        metrics["duration_seconds"] = self.run.summary.duration_seconds
        metrics["persisted_summary_mismatch"] = any(
            getattr(self.run.summary, field) != metrics[field]
            for field in ("total", "passed", "failed", "errors", "skipped", "blocked"))
        return metrics

    def to_json(self) -> dict:
        config = self.run.config
        target = config.base_url_override or config.spec_base_url or ""
        payload = {
            "report_id": self.report_id, "assessment": self.assessment, "retrieval_activity": self.retrieval_activity,
            "run": {"id": str(self.run.id), "name": self.run.name, "spec_id": str(self.run.spec_id),
                    "status": self.run.status, "trigger": self.run.trigger,
                    "started_at": self.run.started_at.isoformat() if self.run.started_at else None,
                    "completed_at": self.run.completed_at.isoformat() if self.run.completed_at else None,
                    "config": {"mode": config.mode, "intensity": config.intensity,
                               "target": redact_url(target) if target else None,
                               "categories": list(config.categories), "timeout_seconds": config.timeout_seconds,
                               "concurrency": config.concurrency, "max_total_requests": config.max_total_requests}},
            "generation_metrics": self.generation_metrics, "summary": self.summary, "finding_summary": self.finding_summary, "findings": self.findings,
            "check_coverage": self.check_coverage, "knowledge_usage": self.knowledge_usage, "correlation": self.correlation,
            "interpretation_summary": self.interpretation_summary,
            "results": [_sanitize_result(result) for result in self.results],
            "owasp_coverage": [item.model_dump(mode="json") for item in self.run.owasp_coverage],
            "result_integrity": self.run.result_integrity.model_dump(mode="json"),
            "generated_at": self.generated_at.isoformat(), "disclaimer": self.disclaimer,
        }
        return json.loads(json.dumps(payload, default=str))

    @property
    def interpretation_summary(self) -> dict:
        counts = Counter(item.get("interpretation") or "historical" for item in self.findings)
        return dict(counts)

    @property
    def finding_summary(self) -> dict:
        counts = Counter(item.get("confirmation_status") or "inconclusive" for item in self.findings)
        return {key: counts[key] for key in ("confirmed", "suspected", "inconclusive", "dismissed")}


def make_report_data(run, results, findings, disclaimer: str) -> AssessmentReportData:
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
    return AssessmentReportData(run=safe_run, results=safe_results, findings=deduplicate_findings(findings),
                      disclaimer=disclaimer, generated_at=datetime.now(UTC))
