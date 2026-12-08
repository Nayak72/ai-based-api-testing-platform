"""Contract-derived tests that complement, but never depend on, an LLM response.

Cases are produced per applicable catalogue check using equivalence classes and
representative boundaries (no Cartesian products). Values come from
:mod:`app.generators.values`, which respects examples, defaults, enums, numeric
and length limits, formats, required properties, array sizes and nesting.
"""

from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from dataclasses import dataclass, field

from bson import ObjectId

from app.db.models import Assertion, ExpectedResponse, RequestTemplate, TestCaseCreate, TestCaseMetadata
from app.generators.catalogue import (
    CHECKS,
    CheckApplicability,
    body_schema,
    evaluate_checks,
    input_targets,
    json_response_schema,
    success_codes,
    validation_codes,
)
from app.generators.values import boundary_variants, synthesize, wrong_type_value

GENERATOR_VERSION = "contract-derived-v2"
MAX_DETERMINISTIC_CASES = 12


@dataclass
class DeterministicResult:
    cases: list[TestCaseCreate] = field(default_factory=list)
    notes: list[dict] = field(default_factory=list)


class DeterministicGenerator:
    """Create small, safe baseline cases from an endpoint's OpenAPI contract."""

    # ------------------------------------------------------------------ legacy
    def generate(self, *, spec_id: ObjectId, endpoint: dict, category: str, subcategory: str,
                 fixtures: dict[str, str] | None = None) -> list[TestCaseCreate]:
        """Category-scoped entry point kept for the legacy strategy and callers."""
        checks = [item for item in evaluate_checks(endpoint, categories=[category], fixtures=fixtures,
                                                   identities={"primary": True, "secondary": True, "anonymous": True})
                  if item.category == category and item.status in {"applicable", "requires_fixture"}]
        result = self.generate_for_checks(spec_id=spec_id, endpoint=endpoint, checks=checks, fixtures=fixtures)
        if subcategory != "all":
            for case in result.cases:
                case.subcategory = subcategory
        return result.cases

    # ---------------------------------------------------------------- V2.2 API
    def generate_for_checks(self, *, spec_id: ObjectId, endpoint: dict, checks: list[CheckApplicability],
                            fixtures: dict[str, str] | None = None) -> DeterministicResult:
        result = DeterministicResult()
        method = str(endpoint.get("method", "GET")).upper()
        baseline, problems = self._baseline(method, endpoint, fixtures or {})
        successes = success_codes(endpoint)
        validations = validation_codes(endpoint)
        by_id = {check.check_id: check for check in checks}

        def note(check_id: str, reason: str) -> None:
            result.notes.append({"check_id": check_id, "reason": reason})

        def emit(check_ids: list[str], title: str, description: str, request: RequestTemplate, allowed: list[int],
                 *, intent: str, identity: str = "primary", negative_target: str | None = None) -> None:
            if len(result.cases) >= MAX_DETERMINISTIC_CASES or not allowed:
                return
            primary = CHECKS[check_ids[0]]
            result.cases.append(self._case(spec_id, endpoint, primary.category, primary.subcategory, title, description,
                                           request, allowed, check_ids=check_ids, intent=intent, identity=identity,
                                           negative_target=negative_target, owasp=primary.owasp_category,
                                           fixtures=[name for check_id in check_ids
                                                     for name in (by_id[check_id].required_fixtures if check_id in by_id else [])]))

        usable = [check for check in checks if check.status in {"applicable", "requires_fixture"} and check.deterministic_capable]
        ids = {check.check_id for check in usable}
        if baseline is None:
            for check in usable:
                note(check.check_id, "No valid baseline request could be synthesized: " + "; ".join(problems))
            return result

        if "functional.documented_success" in ids and successes:
            covered = ["functional.documented_success"] + (["functional.response_contract"]
                                                           if "functional.response_contract" in ids else [])
            emit(covered, "Documented request", "Sends a request synthesized from documented constraints and "
                 "expects a documented success status.", baseline, successes, intent="positive.documented_success")

        targets = {name: (location, schema, required) for location, name, schema, required in input_targets(endpoint)}
        if "functional.enum_values" in ids:
            for name in by_id["functional.enum_values"].targets:
                location, schema, _ = targets[name]
                current = self._get(baseline, location, name)
                alternatives = [value for value in schema.get("enum", []) if value is not None and value != current][:1]
                for value in alternatives:
                    emit(["functional.enum_values"], f"Allowed value {value!r} for {name}",
                         f"Uses another documented enum value for {name}.", self._set(baseline, location, name, value),
                         successes, intent="positive.allowed_value", negative_target=name)

        if "malformed.missing_required" in ids:
            for name in by_id["malformed.missing_required"].targets:
                location, _, _ = targets[name]
                emit(["malformed.missing_required"], f"Missing required {name}",
                     f"Omits the required {location} input {name} and expects a documented validation response.",
                     self._remove(baseline, location, name), validations, intent="negative.missing_required",
                     negative_target=name)

        if "malformed.type_validation" in ids:
            for name in by_id["malformed.type_validation"].targets:
                location, schema, _ = targets[name]
                wrong = wrong_type_value(schema)
                if wrong is None or location == "header":
                    note("malformed.type_validation", f"No representative wrong-type value for {name}")
                    continue
                emit(["malformed.type_validation"], f"Wrong type for {name}",
                     f"Sends {name} as {type(wrong).__name__} instead of {schema.get('type')}.",
                     self._set(baseline, location, name, wrong), validations, intent="negative.type_mismatch",
                     negative_target=name)

        if "malformed.invalid_enum" in ids:
            for name in by_id["malformed.invalid_enum"].targets:
                location, schema, _ = targets[name]
                invalid = "__not_an_allowed_value__" if schema.get("type", "string") == "string" else 987654321
                emit(["malformed.invalid_enum"], f"Value outside the allowed set for {name}",
                     f"Uses a value that is not one of the documented enum values for {name}.",
                     self._set(baseline, location, name, invalid), validations, intent="negative.invalid_enum",
                     negative_target=name)

        for check_id in ("edge.numeric_boundary", "edge.string_boundary", "edge.array_boundary"):
            if check_id not in ids:
                continue
            for name in by_id[check_id].targets:
                location, schema, _ = targets[name]
                variants = boundary_variants(schema, name)
                # One valid and one invalid representative per target keeps the suite small.
                chosen = [next((v for v in variants if v.valid), None), next((v for v in variants if not v.valid), None)]
                for variant in [v for v in chosen if v is not None]:
                    if location == "header":
                        continue
                    if variant.valid:
                        emit([check_id], variant.label.capitalize(), f"Uses {variant.constraint} exactly.",
                             self._set(baseline, location, name, variant.value), successes,
                             intent="edge.boundary_valid", negative_target=name)
                    elif validations:
                        emit([check_id], variant.label.capitalize(), f"Uses the first value outside {variant.constraint}.",
                             self._set(baseline, location, name, variant.value), validations,
                             intent="negative.boundary_violation", negative_target=name)

        if "security.authentication_required" in ids:
            from app.generators.catalogue import documented_subset
            emit(["security.authentication_required"], "Request without credentials",
                 "Sends the documented request without credentials; the contract documents an authentication failure.",
                 baseline, documented_subset(endpoint, (401, 403)), intent="security.unauthenticated_access",
                 identity="anonymous")

        if "security.object_level_authorization" in ids:
            from app.generators.catalogue import documented_subset
            emit(["security.object_level_authorization"], "Object requested by a second identity",
                 "Requests the primary identity's declared object with the secondary identity.", baseline,
                 documented_subset(endpoint, (403, 404)), intent="security.cross_identity_access", identity="secondary")
        return result

    # ----------------------------------------------------------------- helpers
    @staticmethod
    def _baseline(method: str, endpoint: dict, fixtures: dict[str, str]) -> tuple[RequestTemplate | None, list[str]]:
        problems: list[str] = []
        query_params: dict[str, object] = {}
        headers: dict[str, str] = {}
        resolved_path = str(endpoint.get("path", "/"))
        for parameter in endpoint.get("parameters", []):
            name = parameter.get("name")
            location = parameter.get("in")
            if not name or not parameter.get("required"):
                continue
            schema = parameter.get("schema") or {}
            if location == "path" and fixtures.get(name) is not None:
                value: object = fixtures[name]
            else:
                if parameter.get("example") is not None and "example" not in schema:
                    schema = {**schema, "example": parameter["example"]}
                synthesis = synthesize(schema, name)
                if not synthesis.ok:
                    if location == "path":
                        # The suite reviewer shows this case as requiring a fixture.
                        value = 1 if schema.get("type") in {"integer", "number"} else "fixture-required"
                    else:
                        problems.append(synthesis.reason or name)
                        continue
                else:
                    value = synthesis.value
            if location == "path":
                resolved_path = resolved_path.replace("{" + name + "}", str(value))
            elif location == "query":
                query_params[name] = value
            elif location == "header" and name.lower() not in {"authorization", "cookie", "x-api-key"}:
                headers[name] = str(value)
        body = None
        content_type = None
        body_spec = endpoint.get("request_body") or {}
        if body_spec.get("required") and "application/json" in (body_spec.get("content") or {}):
            content_type = "application/json"
            media = body_spec["content"]["application/json"]
            schema = body_schema(endpoint)
            example = media.get("example") if isinstance(media, dict) else None
            synthesis = synthesize({**schema, "example": example} if example is not None else schema, "body")
            if not synthesis.ok:
                problems.append(synthesis.reason or "body")
            else:
                body = synthesis.value
        elif body_spec.get("required"):
            problems.append("The required request body is not JSON")
        if problems:
            return None, problems
        return RequestTemplate(method=method, path=resolved_path, query_params=query_params, headers=headers,
                               body=body, content_type=content_type), []

    @staticmethod
    def _get(request: RequestTemplate, location: str, name: str):
        if location == "query":
            return request.query_params.get(name)
        if location == "header":
            return request.headers.get(name)
        value = request.body
        for part in name.split("."):
            value = value.get(part) if isinstance(value, dict) else None
        return value

    @staticmethod
    def _set(request: RequestTemplate, location: str, name: str, value) -> RequestTemplate:
        copy = request.model_copy(deep=True)
        if location == "query":
            copy.query_params[name] = value
        elif location == "header":
            copy.headers[name] = str(value)
        else:
            copy.body = copy.body if isinstance(copy.body, dict) else {}
            *parents, leaf = name.split(".")
            node = copy.body
            for part in parents:  # parents of nested targets are required, so present in the baseline
                node = node.setdefault(part, {})
            node[leaf] = value
            copy.content_type = "application/json"
        return copy

    @staticmethod
    def _remove(request: RequestTemplate, location: str, name: str) -> RequestTemplate:
        copy = request.model_copy(deep=True)
        if location == "query":
            copy.query_params.pop(name, None)
        elif location == "header":
            copy.headers.pop(name, None)
        elif isinstance(copy.body, dict):
            *parents, leaf = name.split(".")
            node = copy.body
            for part in parents:
                node = node.get(part) if isinstance(node, dict) else None
            if isinstance(node, dict):
                node.pop(leaf, None)
        return copy

    @staticmethod
    def _success_status(endpoint: dict) -> int | None:
        codes = success_codes(endpoint)
        return codes[0] if codes else None

    @staticmethod
    def _response_schema(endpoint: dict, status_code: int) -> dict | None:
        """Select only the JSON schema documented for this exact response."""
        schema = json_response_schema(endpoint, status_code)
        return deepcopy(schema) if schema is not None else None

    @staticmethod
    def _case(spec_id: ObjectId, endpoint: dict, category: str, subcategory: str, title: str, description: str,
              request: RequestTemplate, allowed: list[int], *, check_ids: list[str], intent: str, identity: str,
              negative_target: str | None, owasp: str | None, fixtures: list[str]) -> TestCaseCreate:
        endpoint_id = str(endpoint["endpoint_id"])
        status_code = allowed[0]
        response_schema = (DeterministicGenerator._response_schema(endpoint, status_code)
                           if intent.startswith(("positive.", "edge.boundary_valid")) else None)
        references = [f"{endpoint_id}#/responses/{code}" for code in allowed]
        request_data = request.fingerprint_data()
        fingerprint = {"endpoint_id": endpoint_id, "category": category, "subcategory": subcategory,
                       "request": request_data, "expected_status": status_code, "allowed": allowed,
                       "response_schema": response_schema, "identity": identity, "intent": intent}
        if allowed == [status_code] and intent == "positive.documented_success":
            # Keep fingerprints of single-status baselines comparable across releases.
            fingerprint.pop("allowed")
        request_hash = "sha256:" + hashlib.sha256(json.dumps(fingerprint, sort_keys=True, default=str).encode()).hexdigest()
        evidence = [item for check_id in check_ids for item in CHECKS[check_id].evidence_requirements]
        assertions = []
        return TestCaseCreate(
            spec_id=spec_id, endpoint_id=endpoint_id, category=category, subcategory=subcategory,
            title=title, description=description, request=request,
            expected=ExpectedResponse(status_code=status_code, allowed_status_codes=list(allowed),
                                      response_contract_references=references, scenario_intent=intent,
                                      response_schema=response_schema, assertions=[Assertion(**a) for a in assertions]),
            metadata=TestCaseMetadata(
                generated_by="deterministic", generation_prompt_hash=GENERATOR_VERSION, tokens_used=0,
                request_hash=request_hash, identity=identity, owasp_category=owasp,
                severity="high" if category == "security" else "medium", scenario_intent=intent,
                negative_target=negative_target, coverage_check_ids=list(check_ids),
                contract_reference=f"{endpoint.get('method', '').upper()} {endpoint.get('path')}",
                required_fixtures=sorted(set(fixtures)), evidence_requirements=list(dict.fromkeys(evidence)),
                generation={"source": "deterministic", "generator_version": GENERATOR_VERSION, "cache_hit": False}),
        )
