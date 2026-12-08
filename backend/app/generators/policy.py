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


def summarize_units(units: list[dict]) -> dict:
    """Count each persisted plan unit once, including a baseline retained after an enhancement failure."""
    covered = sum(bool(unit["validation"]["accepted"]) if "validation" in unit
                  else unit.get("status") == "done" for unit in units)
    return {"total": len(units), "done": covered, "failed": sum(unit.get("status") == "failed" for unit in units),
            "coverage": covered / len(units) if units else None}
