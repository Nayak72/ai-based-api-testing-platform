"""Bounded, read-only input-constraint coverage for an editable suite.

This is not an exhaustive contract or security coverage measure. A denominator
entry is one supported constraint/intent combination, not one test case.
"""
from __future__ import annotations

from app.agents.suite_review import _parameter_value, _schema_errors, UNSUPPORTED_SCHEMA_KEYWORDS
from app.generators.catalogue import input_targets, success_codes, validation_codes
from app.generators.values import boundary_variants


def _request_target(case, place: str, name: str):
    request = case.request
    if place == "query":
        return request.query_params.get(name)
    if place == "header":
        return next((value for key, value in request.headers.items() if key.casefold() == name.casefold()), None)
    value = request.body
    for part in name.split("."):
        value = value.get(part) if isinstance(value, dict) else None
    return value


def input_constraint_coverage(endpoints: dict[str, dict], plan: dict, cases: list, validation, *, limit=200) -> dict:
    """Count validated cases that exercise representative documented input targets.

    Coverage is recomputed from current cases; descriptions and unverified AI
    labels cannot establish a goal. Goals beyond ``limit`` are disclosed and
    excluded from the denominator. Values and fixture contents are never returned.
    """
    goals = []
    skipped_unsupported = 0
    for unit in (plan or {}).get("endpoints") or []:
        endpoint_id = unit.get("endpoint_id")
        endpoint = endpoints.get(endpoint_id)
        if not endpoint:
            continue
        categories = set(unit.get("categories") or [])
        success, validation_codes_available = bool(success_codes(endpoint)), bool(validation_codes(endpoint))
        for place, name, schema, required in input_targets(endpoint):
            if not isinstance(schema, dict) or UNSUPPORTED_SCHEMA_KEYWORDS.intersection(schema) \
                    or any(key in schema for key in ("allOf", "anyOf", "oneOf")):
                skipped_unsupported += 1
                continue
            targets = []
            kind = schema.get("type")
            if kind is not None and not isinstance(kind, str):
                skipped_unsupported += 1
                continue
            if "malformed" in categories and validation_codes_available:
                if required:
                    targets.append(("malformed.missing_required", "negative.missing_required", "required"))
                if kind in {"string", "integer", "number", "boolean", "object", "array"}:
                    targets.append(("malformed.type_validation", "negative.type_mismatch", "type"))
                if isinstance(schema.get("enum"), list) and len(schema["enum"]) > 1:
                    targets.append(("malformed.invalid_enum", "negative.invalid_enum", "enum"))
            if "functional" in categories and success and isinstance(schema.get("enum"), list) and len(schema["enum"]) > 1:
                targets.append(("functional.enum_values", "positive.allowed_value", "enum"))
            if "edge" in categories and success and kind in {"number", "integer", "string", "array"}:
                check_id = "edge.numeric_boundary" if kind in {"number", "integer"} else \
                    "edge.string_boundary" if kind == "string" else "edge.array_boundary"
                for variant in boundary_variants(schema, name):
                    if variant.valid or validation_codes_available:
                        targets.append((check_id, "edge.boundary_valid" if variant.valid else "negative.boundary_violation",
                                        variant.constraint.rsplit(".", 1)[-1]))
            for check_id, intent, constraint in dict.fromkeys(targets):
                goals.append({"endpoint_id": endpoint_id, "location": place, "target": name, "constraint": constraint,
                              "intent": intent, "check_id": check_id, "case_ids": [], "_schema": schema})

    goals.sort(key=lambda row: (row["endpoint_id"], row["location"], row["target"], row["constraint"], row["intent"]))
    total = len(goals)
    goals = goals[:max(0, limit)]
    goal_index = {}
    for goal in goals:
        key = (goal["endpoint_id"], goal["target"], goal["intent"], goal["check_id"])
        goal_index.setdefault(key, []).append(goal)
    for case in cases:
        intent = case.metadata.scenario_intent
        target = case.metadata.negative_target or case.metadata.target_field
        if not target or not intent:
            continue
        # Declared fixture prerequisites must actually be present. Runtime
        # workflow variables are not yet evidence of a resolved value, even
        # when the workflow's graph is syntactically valid.
        if any(not validation.declared_fixtures.get(name) for name in case.metadata.required_fixtures or []) \
                or case.metadata.depends_on:
            continue
        if validation.validate({**case.model_dump(exclude={"id"}), "id": str(case.id)}):
            continue
        claimed = case.metadata.coverage_check_ids or []
        if case.metadata.generated_by != "deterministic":
            claimed = [check for check in claimed if check in
                       (case.metadata.generation.get("verified_coverage_check_ids") or [])]
        for check_id in claimed:
            matching = goal_index.get((case.endpoint_id, target, intent, check_id), [])
            location = case.metadata.target_location
            locations = {goal["location"] for goal in matching}
            if not location and len(locations) > 1:
                continue
            for goal in matching:
                if location and location != goal["location"]:
                    continue
                schema = goal["_schema"]
                value = _request_target(case, goal["location"], target)
                if goal["location"] in {"query", "header"}:
                    value = _parameter_value(value, schema)
                if intent in {"edge.boundary_valid", "negative.boundary_violation"}:
                    if not any(variant.value == value and variant.valid == (intent == "edge.boundary_valid") and
                               variant.constraint.rsplit(".", 1)[-1] == goal["constraint"]
                               for variant in boundary_variants(schema, target)):
                        continue
                elif intent == "positive.allowed_value":
                    from app.generators.values import synthesize
                    baseline = synthesize(schema, target)
                    if not baseline.ok or value == baseline.value or value not in schema.get("enum", []):
                        continue
                elif intent == "negative.invalid_enum":
                    if not any("outside the documented enum" in error for _, error in _schema_errors(value, schema, target)):
                        continue
                goal["case_ids"].append(str(case.id))
    for goal in goals:
        goal.pop("_schema")
        goal["case_ids"] = sorted(set(goal["case_ids"]))
    covered = sum(bool(goal["case_ids"]) for goal in goals)
    return {"covered": covered, "denominator": len(goals), "percentage": round(100 * covered / len(goals), 2) if goals else None,
            "enumerated_total": total, "omitted_due_to_limit": total - len(goals),
            "unsupported_targets_excluded": skipped_unsupported,
            "denominator_label": "Enumerated supported input-constraint and scenario pairs in the selected plan",
            "limitations": "Representative query, header and shallow body constraints only; workflow-dependent cases are excluded. Not exhaustive API or security coverage.",
            "entries": goals}
