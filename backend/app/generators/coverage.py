"""Check-level coverage matrix shared by generation, the frontend and reports.

Coverage counts *applicable checks*, not generated cases, so an endpoint with
many trivial cases does not look better covered than one with a few meaningful ones.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field

from app.generators.catalogue import CheckApplicability

EXECUTABLE_STATUSES = {"applicable"}
BLOCKED_STATUSES = {"requires_fixture", "requires_identity", "blocked_by_policy", "unsupported"}


@dataclass
class CoverageEntry:
    check_id: str
    endpoint_id: str
    category: str
    applicability_status: str
    prerequisite_status: str
    reason: str = ""
    deterministic_case_ids: list[str] = field(default_factory=list)
    ai_case_ids: list[str] = field(default_factory=list)
    validated_case_ids: list[str] = field(default_factory=list)
    approved_case_ids: list[str] = field(default_factory=list)
    executed_case_ids: list[str] = field(default_factory=list)
    evidence_status: str = "not_executed"

    @property
    def state(self) -> str:
        """The furthest lifecycle state reached by this check."""
        if self.applicability_status == "not_applicable":
            return "not_applicable"
        if self.applicability_status in BLOCKED_STATUSES and not self.validated_case_ids:
            return "requires_fixture" if self.applicability_status == "requires_fixture" else "unsupported" \
                if self.applicability_status == "unsupported" else "blocked"
        if self.executed_case_ids:
            return "executed"
        if self.approved_case_ids:
            return "approved"
        if self.validated_case_ids and self.ai_case_ids and not set(self.validated_case_ids) & set(self.deterministic_case_ids):
            return "ai_enhanced"
        if self.validated_case_ids:
            return "baseline_covered" if set(self.validated_case_ids) & set(self.deterministic_case_ids) else "validated"
        return "uncovered"

    def as_dict(self) -> dict:
        data = asdict(self)
        data["state"] = self.state
        return data

    @classmethod
    def from_dict(cls, data: dict) -> CoverageEntry:
        return cls(**{key: data[key] for key in cls.__dataclass_fields__ if key in data})


def build_matrix(checks: list[CheckApplicability], cases: list, validated_keys: set[str],
                 key=lambda case: case.metadata.request_hash, case_id=lambda case: str(getattr(case, "id", "") or "")
                 ) -> list[CoverageEntry]:
    """Attach generated and validated case identifiers to every evaluated check."""
    entries = []
    for check in checks:
        entry = CoverageEntry(check_id=check.check_id, endpoint_id=check.endpoint_id, category=check.category,
                              applicability_status=check.status, reason=check.reason,
                              prerequisite_status="satisfied" if check.status == "applicable" else
                              ("not_required" if check.status == "not_applicable" else check.status))
        for case in cases:
            if check.check_id not in (case.metadata.coverage_check_ids or []):
                continue
            identifier = case_id(case) or key(case)
            target = entry.deterministic_case_ids if case.metadata.generated_by == "deterministic" else entry.ai_case_ids
            target.append(identifier)
            if key(case) in validated_keys:
                entry.validated_case_ids.append(identifier)
        entries.append(entry)
    return entries


def coverage_gaps(entries: list[CoverageEntry], checks: list[CheckApplicability], *, strategy: str) -> list[CheckApplicability]:
    """Open, executable, AI-capable checks that the validated baseline does not cover.

    Checks blocked by a missing fixture, identity or policy are excluded: an AI
    request cannot make them executable. ``comprehensive`` additionally offers
    covered AI-capable checks for extra representative scenarios.
    """
    by_id = {check.check_id: check for check in checks}
    gaps = []
    for entry in entries:
        check = by_id.get(entry.check_id)
        if not check or check.status not in EXECUTABLE_STATUSES or not check.ai_capable:
            continue
        if entry.validated_case_ids and strategy != "comprehensive":
            continue
        gaps.append(check)
    return gaps


def summarize(entries: list[dict]) -> dict:
    """Aggregate coverage over applicable checks; unknown denominators stay ``None``."""
    applicable = [e for e in entries if e.get("applicability_status") != "not_applicable"]
    executable = [e for e in applicable if e.get("applicability_status") == "applicable"]
    blocked = [e for e in applicable if e.get("applicability_status") in BLOCKED_STATUSES]
    deterministic = [e for e in executable if set(e.get("validated_case_ids") or []) & set(e.get("deterministic_case_ids") or [])]
    validated = [e for e in executable if e.get("validated_case_ids")]
    ai_only = [e for e in validated if e not in deterministic and e.get("ai_case_ids")]
    approved = [e for e in applicable if e.get("approved_case_ids")]
    executed = [e for e in applicable if e.get("executed_case_ids")]

    def pct(part, whole):
        return round(100 * len(part) / len(whole), 2) if whole else None

    return {
        "evaluated_checks": len(entries), "applicable_checks": len(applicable), "executable_checks": len(executable),
        "blocked_checks": len(blocked), "deterministically_covered_checks": len(deterministic),
        "ai_enhanced_checks": len(ai_only), "validated_checks": len(validated), "approved_checks": len(approved),
        "executed_checks": len(executed),
        "baseline_check_coverage": pct(deterministic, executable),
        "overall_generation_coverage": pct(validated, executable),
        "ai_enhancement_coverage": pct(ai_only, [e for e in executable if e not in deterministic]),
        "applicable_check_coverage": pct(validated, applicable),
    }
