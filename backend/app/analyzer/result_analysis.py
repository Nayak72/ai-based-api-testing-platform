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
    for finding in findings:
        sources = [redact(source) for source in finding.get("rag_sources", []) if isinstance(source, dict)]
        explanation = redact(finding.get("ai_explanation")) if finding.get("ai_explanation") else None
        related.append(FindingAnalysis(
            finding_id=str(finding.get("finding_id") or finding.get("_id") or "unknown"),
            title=redact(finding.get("title")), finding_type=finding.get("finding_type"),
            confirmation_status=finding.get("confirmation_status"), severity=finding.get("severity"),
            description=redact(finding.get("description")), confidence_reason=redact(finding.get("confidence_reason")),
            supporting_evidence_ids=[str(value) for value in finding.get("evidence_result_ids") or []],
            remediation=redact(finding.get("remediation")), ai_explanation=explanation, knowledge_references=sources))
        references.extend(sources)
        if explanation:
            explanations.append(explanation)
    settings = get_settings()
    if run.analysis_status in {"running", "failed", "partially_completed", "provider_unavailable", "budget_exhausted"}:
        status = run.analysis_status
    elif not findings:
        status = "not_required" if result.status == "passed" else (run.analysis_status or "pending")
    elif len(explanations) == len(findings):
        status = "completed"
    elif not settings.ai_enabled or not settings.ai_triage_enabled:
        status = "disabled"
    elif not run.config.session_id:
        status = "legacy_unavailable"
    elif explanations:
        status = "partially_completed"
    else:
        status = run.analysis_status or "pending"
    return ResultAnalysis(
        status=status, deterministic_summary=summary.strip(),
        interpretation=findings[0].get("interpretation") if findings else None,
        assertion_summary=assertions, related_findings=related, ai_explanations=explanations,
        knowledge_references=references,
        limitations=["A test outcome does not establish complete endpoint security.",
                     "Knowledge and AI explanations support review; they do not establish a defect."],
        analysis_error=redact(run.analysis_error), generated_at=run.analysis_completed_at)
