"""Build a read-only, evidence-based view of a result and its related findings."""
from app.api.schemas.runs import AssertionSummary, FindingAnalysis, ResultAnalysis
from app.config import get_settings
from app.safety.redaction import redact


def build_result_analysis(result, run, findings: list[dict]) -> ResultAnalysis:
    """Summarize recorded outcomes without inventing evidence or changing verdicts."""
    counts = {"passed": 0, "failed": 0, "not_evaluable": 0, "invalid_definition": 0}
    for item in result.assertions:
        outcome = item.outcome or ("passed" if item.result else "failed")
        if outcome in counts:
            counts[outcome] += 1
    assertions = AssertionSummary(total=len(result.assertions), **counts)
    response = "A response was recorded." if result.response else "No response was recorded."
    dispatch = ("Dispatch was attempted." if result.dispatch_attempted is True else
                "Dispatch was not attempted." if result.dispatch_attempted is False else "Dispatch is unknown.")
    if result.status == "passed":
        summary = f"Recorded expectations passed. {response} {counts['passed']} assertion(s) passed."
    elif result.status in {"blocked", "skipped"}:
        summary = f"Execution was {result.status}. {dispatch} {redact(result.error or 'Check prerequisites for details.')}"
    elif result.status in {"error", "interrupted"} or result.dispatch_state in {"transport_error", "outcome_unknown"}:
        summary = f"The test could not establish a conclusion. {dispatch} {response} {redact(result.error or '')}"
    elif result.status == "failed":
        summary = f"{counts['failed']} assertion(s) failed. {response} Review the recorded expectations and observations."
    else:
        summary = f"Outcome: {result.status}. {dispatch} {response} Review the evidence for a conclusion."

    related = []
    references = []
    explanations = []
    eligible_statuses: list[str] = []
    all_not_required = bool(findings)

    for finding in findings:
        sources = [redact(source) for source in finding.get("rag_sources", []) if isinstance(source, dict)]
        explanation = redact(finding.get("ai_explanation")) if finding.get("ai_explanation") else None
        persisted_status = finding.get("ai_explanation_status")
        persisted_error = redact(finding.get("ai_explanation_error")) if finding.get("ai_explanation_error") else None

        if explanation:
            f_status = "completed"
            all_not_required = False
        elif persisted_status == "not_required" or finding.get("interpretation") == "environment_error":
            f_status = "not_required"
        else:
            all_not_required = False
            if persisted_status:
                f_status = persisted_status
            elif not run.config.session_id:
                f_status = "legacy_unavailable"
            elif not (get_settings().ai_enabled and get_settings().ai_triage_enabled):
                f_status = "disabled"
            elif run.analysis_status in {"pending", "running"}:
                f_status = "pending"
            elif run.analysis_status is None:
                f_status = "pending"
            else:
                f_status = "unknown"

        if f_status != "not_required":
            eligible_statuses.append(f_status)

        related.append(FindingAnalysis(
            finding_id=str(finding.get("finding_id") or finding.get("_id") or "unknown"),
            title=redact(finding.get("title")), finding_type=finding.get("finding_type"),
            confirmation_status=finding.get("confirmation_status"), severity=finding.get("severity"),
            description=redact(finding.get("description")), confidence_reason=redact(finding.get("confidence_reason")),
            supporting_evidence_ids=[str(value) for value in finding.get("evidence_result_ids") or []],
            remediation=redact(finding.get("remediation")), ai_explanation=explanation,
            ai_explanation_status=f_status, ai_explanation_error=persisted_error,
            knowledge_references=sources))
        references.extend(sources)
        if explanation:
            explanations.append(explanation)

    # Deterministic assessment is completed whenever a recorded result has a deterministic summary,
    # including transport or environment errors where deterministic analysis explains why no conclusion was reached.
    deterministic_status = "completed"
    run_status = run.analysis_status

    if not findings:
        related_status = "none"
        result_ai_status = "not_required"
    elif all_not_required or not eligible_statuses:
        related_status = "not_required"
        result_ai_status = "not_required"
    else:
        completed_count = sum(1 for s in eligible_statuses if s == "completed")
        if completed_count == len(eligible_statuses):
            related_status = "completed"
            result_ai_status = "completed"
        elif completed_count > 0:
            related_status = "partially_completed"
            result_ai_status = "partially_completed"
        else:
            unique_statuses = set(eligible_statuses)
            if len(unique_statuses) == 1:
                related_status = eligible_statuses[0]
            elif unique_statuses <= {"pending", "running"}:
                related_status = "pending"
            else:
                related_status = "mixed_failures"
            result_ai_status = related_status

    if run_status in {"pending", "running"} and result_ai_status == "pending":
        compat_status = run_status
    else:
        compat_status = result_ai_status

    return ResultAnalysis(
        status=compat_status,
        deterministic_assessment_status=deterministic_status,
        result_ai_analysis_status=result_ai_status,
        related_finding_analysis_status=related_status,
        run_analysis_status=run_status,
        analysis_revision=getattr(run, "analysis_revision", None),
        deterministic_summary=summary.strip(),
        interpretation=findings[0].get("interpretation") if findings else None,
        assertion_summary=assertions, related_findings=related, ai_explanations=explanations,
        knowledge_references=references,
        limitations=["A test outcome does not establish complete endpoint security.",
                     "Knowledge and AI explanations support review; they do not establish a defect."],
        analysis_error=redact(run.analysis_error), generated_at=run.analysis_completed_at)
