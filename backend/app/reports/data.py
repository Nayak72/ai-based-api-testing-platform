"""Shared, evidence-derived report data used by HTML, PDF and JSON export."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from bson import ObjectId
from datetime import UTC, datetime
import json

from app.executor.metrics import execution_metrics
from app.safety.redaction import redact, redact_assertion, redact_result, redact_url, redact_fixtures, redact_fixture_url


def matching_constraint_snapshot(snapshot: dict | None, case_ids: list[str] | None) -> dict | None:
    """Read only a frozen coverage snapshot bound to the run's approved cases."""
    if not isinstance(snapshot, dict) or not case_ids or not snapshot.get("suite_hash"):
        return None
    saved_ids = snapshot.get("approved_case_ids")
    if not isinstance(saved_ids, list) or not all(isinstance(value, str) for value in saved_ids):
        return None
    return snapshot if set(saved_ids) == set(case_ids) else None


def _fixture_content(value, fixtures):
    """Mask fixture values in content, including short IDs embedded in prose."""
    import re

    if isinstance(value, dict):
        # Replacing two sensitive keys with the same marker can silently discard
        # evidence. Replace the whole object with an explicit notice instead.
        if any(isinstance(key, str) and _fixture_content(key, fixtures) != key for key in value):
            return {"[REDACTED]": "Object withheld because a key contains a fixture value"}
        return {key: _fixture_content(item, fixtures) for key, item in value.items()}
    if isinstance(value, list):
        return [_fixture_content(item, fixtures) for item in value]
    if isinstance(value, str):
        from html import unescape
        from urllib.parse import unquote
        try:
            parsed = json.loads(value)
        except (ValueError, TypeError):
            parsed = None
        if isinstance(parsed, (dict, list)):
            return json.dumps(_fixture_content(parsed, fixtures), ensure_ascii=False)
        decoded = value
        for _ in range(8):
            newer = unescape(unquote(decoded))
            if newer == decoded:
                break
            decoded = newer
        else:
            # Deliberately layered encodings can evade bounded decoding; don't
            # publish content that cannot be inspected within this limit.
            if unescape(unquote(decoded)) != decoded:
                return "[REDACTED: deeply encoded content]"
        masked = redact_fixtures(decoded, fixtures)
        for fixture in fixtures:
            if fixture and len(fixture) < 4:
                masked = re.sub(r"(?<!\w)" + re.escape(fixture) + r"(?!\w)", "[REDACTED]", masked)
        # Preserve original formatting unless decoding exposed a fixture.
        return masked if masked != decoded else value
    return redact_fixtures(value, fixtures)


def _sanitize_result(result, fixtures=()) -> dict:
    data = redact_result(result.model_dump(mode="json"))
    if not fixtures:
        return data
    data["endpoint_id"] = _fixture_content(data.get("endpoint_id"), fixtures)
    for key in ("request_sent", "prepared_request", "planned_request"):
        request = data.get(key)
        if not isinstance(request, dict):
            continue
        for field in ("url", "path"):
            if isinstance(request.get(field), str):
                request[field] = redact_fixture_url(request[field], fixtures)
        for field in ("headers", "query_params", "body", "serialized_body"):
            if field in request:
                request[field] = _fixture_content(request[field], fixtures)
        # Planned legacy evidence contains narrative and knowledge fields that
        # predate fixture-aware capture. They must be sanitized on every read.
        if key == "planned_request":
            for field in ("title", "intent", "endpoint_template", "rag_sources", "required_variables"):
                if field in request:
                    if field == "endpoint_template" and isinstance(request[field], str):
                        request[field] = redact_fixture_url(request[field], fixtures)
                    else:
                        request[field] = _fixture_content(request[field], fixtures)
        evidence = request.get("body_evidence")
        if isinstance(evidence, dict) and "body_content" in evidence:
            evidence["body_content"] = _fixture_content(evidence["body_content"], fixtures)
    response = data.get("response")
    if isinstance(response, dict):
        for field in ("headers", "body"):
            if field in response:
                response[field] = _fixture_content(response[field], fixtures)
        evidence = response.get("body_evidence")
        if isinstance(evidence, dict) and "body_content" in evidence:
            evidence["body_content"] = _fixture_content(evidence["body_content"], fixtures)
    for assertion in data.get("assertions") or []:
        if (assertion.get("assertion") or {}).get("type") == "status_code":
            continue
        for field in ("actual", "expected", "message", "evidence", "name", "path"):
            if field in assertion:
                assertion[field] = _fixture_content(assertion[field], fixtures)
        if isinstance(assertion.get("assertion"), dict) and "value" in assertion["assertion"]:
            assertion["assertion"]["value"] = _fixture_content(assertion["assertion"]["value"], fixtures)
        if isinstance(assertion.get("assertion"), dict) and "path" in assertion["assertion"]:
            assertion["assertion"]["path"] = _fixture_content(assertion["assertion"]["path"], fixtures)
    for field in ("error", "llm_analysis"):
        if data.get(field) is not None:
            data[field] = _fixture_content(data[field], fixtures)
    contract = data.get("validated_contract")
    if isinstance(contract, dict):
        for field in list(contract):
            if field not in {"status", "expected_status", "allowed_statuses", "documented"}:
                contract[field] = _fixture_content(contract[field], fixtures)
    return data


def deduplicate_findings(records: list[dict], fixtures=()) -> list[dict]:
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
        if fixtures:
            structural = {"finding_id", "result_id", "user_id", "session_id", "run_id", "evidence_result_ids",
                          "supporting_case_ids", "confirmation_status", "status", "review_state", "occurrences",
                          "triage_version", "created_at", "updated_at", "requires_review", "automatic_confirmation",
                          "interpretation", "finding_type", "classification", "category", "severity", "risk_level", "verdict"}
            withheld = False
            for field in list(safe):
                if field in structural:
                    continue
                if _fixture_content(str(field), fixtures) != str(field):
                    safe.pop(field)
                    withheld = True
                    continue
                if field == "request" and isinstance(safe[field], dict):
                    request = dict(safe[field])
                    url = request.pop("url", None)
                    safe[field] = _fixture_content(request, fixtures)
                    if isinstance(url, str):
                        safe[field]["url"] = redact_fixture_url(url, fixtures)
                else:
                    safe[field] = _fixture_content(safe[field], fixtures)
            if withheld:
                safe["privacy_notice"] = "One or more fields were withheld because their names contain fixture values."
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
    run_analysis: dict | None = None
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
    def constraint_coverage(self) -> dict | None:
        """Approval-time snapshot only; historical runs are explicitly unavailable."""
        return matching_constraint_snapshot(self.run.approved_constraint_coverage, self.run.config.test_case_ids)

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
            "report_id": self.report_id, "assessment": self.assessment,
            "run_analysis": self.run_analysis,
            "retrieval_activity": self.retrieval_activity,
            "run": {"id": str(self.run.id), "name": self.run.name, "spec_id": str(self.run.spec_id),
                    "status": self.run.status, "trigger": self.run.trigger,
                    "started_at": self.run.started_at.isoformat() if self.run.started_at else None,
                    "completed_at": self.run.completed_at.isoformat() if self.run.completed_at else None,
                    "config": {"mode": config.mode, "intensity": config.intensity,
                               "target": redact_url(target) if target else None,
                               "categories": list(config.categories), "timeout_seconds": config.timeout_seconds,
                               "concurrency": config.concurrency, "max_total_requests": config.max_total_requests}},
            "generation_metrics": self.generation_metrics, "summary": self.summary, "finding_summary": self.finding_summary, "findings": self.findings,
            "check_coverage": self.check_coverage, "constraint_coverage": self.constraint_coverage,
            "knowledge_usage": self.knowledge_usage, "correlation": self.correlation,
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


def make_report_data(run, results, findings, disclaimer: str, fixtures=()) -> AssessmentReportData:
    from app.db.models import TestResultInDB
    safe_run = run.model_copy(deep=True)
    safe_run.name = _fixture_content(redact(safe_run.name), fixtures)
    safe_run.approved_constraint_coverage = redact(safe_run.approved_constraint_coverage)
    coverage = safe_run.approved_constraint_coverage
    if isinstance(coverage, dict):
        for entry in coverage.get("entries") or []:
            if isinstance(entry, dict):
                for field in ("endpoint_id", "target", "check_id", "constraint", "intent"):
                    if field in entry:
                        entry[field] = _fixture_content(entry[field], fixtures)
    for name in ("base_url_override", "spec_base_url"):
        value = getattr(safe_run.config, name, None)
        if value:
            setattr(safe_run.config, name, redact_fixture_url(redact_url(value), fixtures))
    safe_run.config.auth_override = None
    safe_run.config.auth_secondary = None
    safe_run.config.spec_auth_config = None
    safe_results = [TestResultInDB.model_validate(_sanitize_result(item, fixtures)) for item in results]
    return AssessmentReportData(run=safe_run, results=safe_results, findings=deduplicate_findings(findings, fixtures),
                      disclaimer=_fixture_content(disclaimer, fixtures), generated_at=datetime.now(UTC))
