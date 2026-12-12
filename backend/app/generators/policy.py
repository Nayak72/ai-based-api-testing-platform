from dataclasses import dataclass
from typing import Literal

GenerationStatus = Literal["completed", "completed_with_errors", "waiting", "failed"]


@dataclass(frozen=True)
class CoverageDecision:
    coverage: float
    status: GenerationStatus


def coverage_decision(total: int, succeeded: int, failed: int, threshold: float) -> CoverageDecision:
    if total <= 0 or succeeded <= 0:
        return CoverageDecision(0.0, "failed")
    coverage = min(1.0, succeeded / total)
    if coverage < threshold:
        return CoverageDecision(coverage, "waiting")
    return CoverageDecision(coverage, "completed_with_errors" if failed else "completed")


def unit_is_completely_covered(unit: dict) -> bool:
    """Completion requires check/category coverage, not merely one accepted case."""
    if unit.get("status") == "failed":
        return False
    if "category_coverage" in unit and isinstance(unit["category_coverage"], dict):
        statuses = {row.get("status") for row in unit["category_coverage"].values() if isinstance(row, dict)}
        if "generation_failed" in statuses or "partially_covered" in statuses:
            return False
    if "gaps" in unit and unit.get("gaps") and unit.get("status") != "done":
        return False
    if "validation" in unit:
        has_accepted = bool((unit["validation"] or {}).get("accepted"))
        # Blocked/not-applicable units may legitimately have 0 accepted cases if
        # every check is blocked/not_applicable rather than failed.
        if unit.get("status") == "done":
            return True
        return has_accepted and unit.get("status") not in {"degraded", "failed", "pending", "running"}
    return unit.get("status") == "done"


def summarize_units(units: list[dict]) -> dict:
    """Count persisted plan units accurately by completion, partial, and failed states."""
    completely_covered = sum(unit_is_completely_covered(unit) for unit in units)
    degraded = sum(unit.get("status") == "degraded" for unit in units)
    failed = sum(unit.get("status") == "failed" for unit in units)
    usable = sum(
        unit.get("status") == "done"
        or (unit.get("status") == "degraded" and bool((unit.get("validation") or {}).get("accepted")))
        for unit in units
    )
    partially_covered = sum(
        not unit_is_completely_covered(unit)
        and unit.get("status") != "failed"
        and (unit.get("status") == "degraded" or bool((unit.get("validation") or {}).get("accepted")))
        for unit in units
    )
    return {
        "total": len(units),
        "done": usable,
        "completely_covered": completely_covered,
        "partially_covered": partially_covered,
        "usable": usable,
        "degraded": degraded,
        "failed": failed,
        "coverage": usable / len(units) if units else None,
        "coverage_complete": completely_covered / len(units) if units else None,
    }
