"""Check-level coverage matrix shared by generation, the frontend and reports.

Coverage counts *applicable checks*, not generated cases, so an endpoint with
many trivial cases does not look better covered than one with a few meaningful ones.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field

from app.generators.catalogue import CheckApplicability

EXECUTABLE_STATUSES = {"applicable"}
BLOCKED_STATUSES = {"requires_fixture", "requires_identity", "blocked_by_policy", "unsupported"}


def attribute_ai_case(case, checks: list[CheckApplicability], endpoint: dict) -> tuple[list[str], list[str]]:
    """Conservatively credit a single AI claim only when its request supports it.

    The caller must first validate the case against the same assessment context.
    Unverified labels remain in metadata for review and never increase coverage.
    """
    from app.generators.catalogue import CHECKS, input_targets
    from app.generators.values import boundary_variants, synthesize
    from app.agents.suite_review import _parameter_value

    claims = list(dict.fromkeys(case.metadata.coverage_check_ids or []))
    verified = []
    for check_id in claims[:1]:
        check = next((item for item in checks if item.check_id == check_id), None)
        definition = CHECKS.get(check_id)
        intent = case.metadata.scenario_intent
        if not check or not definition or check.status != "applicable" or check.endpoint_id != case.endpoint_id \
                or check.category != case.category or intent not in definition.scenario_intents \
                or case.metadata.identity != definition.required_identity:
            continue
        if not set(definition.evidence_requirements).issubset(set(case.metadata.evidence_requirements or [])):
            continue
        allowed = case.expected.accepted_statuses()
        documented = {str(code).upper() for code in (endpoint.get("responses") or {})}
        if not allowed or any(str(code) not in documented and f"{str(code)[0]}XX" not in documented for code in allowed):
            continue
        if intent.startswith("negative.") and any(code not in {400, 422} for code in allowed):
            continue
        if intent.startswith("positive.") or intent == "edge.boundary_valid":
            if any(not 200 <= code < 300 for code in allowed):
                continue
        if check_id == "security.authentication_required" and any(code not in {401, 403} for code in allowed):
            continue
        if check_id == "security.object_level_authorization" and any(code not in {403, 404} for code in allowed):
            continue
        target = case.metadata.negative_target or case.metadata.target_field
        if check.targets and target not in check.targets:
            continue
        if intent in {"edge.boundary_valid", "positive.allowed_value"}:
            targets = [(place, schema) for place, name, schema, _required in input_targets(endpoint)
                       if name == target and (not case.metadata.target_location or place == case.metadata.target_location)]
            if len(targets) != 1:
                continue
            place, schema = targets[0]
            if place == "query":
                value = case.request.query_params.get(target)
            elif place == "header":
                value = next((v for k, v in case.request.headers.items() if k.casefold() == target.casefold()), None)
            else:
                value = case.request.body
                for segment in target.split("."):
                    value = value.get(segment) if isinstance(value, dict) else None
            if place in {"query", "header"}:
                value = _parameter_value(value, schema)
            if intent == "edge.boundary_valid":
                if not any(v.valid and value == v.value for v in boundary_variants(schema, target)):
                    continue
            else:
                baseline = synthesize(schema, target)
                if value not in (schema.get("enum") or []) or not baseline.ok or value == baseline.value:
                    continue
        if check_id == "security.mass_assignment":
            properties = (endpoint.get("request_schema") or {}).get("properties") or {}
            body = case.request.body if isinstance(case.request.body, dict) else {}
            extras = {str(key).casefold().replace("_", "") for key in body if key not in properties}
            if not extras.intersection({"role", "isadmin", "admin", "permissions", "privilege", "privileges"}):
                continue
        verified.append(check_id)
    return verified, [claim for claim in claims if claim not in verified]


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
