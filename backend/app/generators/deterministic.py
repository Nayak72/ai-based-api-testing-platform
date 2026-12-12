"""Contract-derived and safe exploratory baseline tests.

Cases are produced per applicable catalogue check using equivalence classes,
representative boundaries, payload mutations, and bounded OWASP security probes.
Category-aware budgeting prevents any selected category from starving later ones.
"""
from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from copy import deepcopy
from dataclasses import dataclass, field

from bson import ObjectId

from app.db.models import Assertion, ExpectedResponse, RequestTemplate, TestCaseCreate, TestCaseMetadata
from app.generators.catalogue import (
    CHECKS,
    CheckApplicability,
    body_schema,
    derive_safety_classification,
    documented_subset,
    input_targets,
    json_response_schema,
    success_codes,
    validation_codes,
)
from app.generators.values import boundary_variants, synthesize, wrong_type_value

GENERATOR_VERSION = "contract-derived-v3"
MAX_DETERMINISTIC_CASES = 12
MAX_DETERMINISTIC_CASES_4CAT = 18


@dataclass
class DeterministicResult:
    cases: list[TestCaseCreate] = field(default_factory=list)
    notes: list[dict] = field(default_factory=list)


class DeterministicGenerator:
    """Create bounded, safe baseline cases from an endpoint's OpenAPI contract."""

    # ------------------------------------------------------------------ legacy
    def generate(self, *, spec_id: ObjectId, endpoint: dict, category: str, subcategory: str,
                 fixtures: dict[str, str] | None = None) -> list[TestCaseCreate]:
        """Category-scoped entry point kept for the legacy strategy and callers."""
        checks = [item for item in evaluate_checks_compat(endpoint, categories=[category], fixtures=fixtures)
                  if item.category == category and item.status in {"applicable", "requires_fixture"}]
        result = self.generate_for_checks(spec_id=spec_id, endpoint=endpoint, checks=checks, fixtures=fixtures)
        if subcategory != "all":
            for case in result.cases:
                case.subcategory = subcategory
        return result.cases

    # ---------------------------------------------------------------- V3.0 API
    def generate_for_checks(
        self,
        *,
        spec_id: ObjectId,
        endpoint: dict,
        checks: list[CheckApplicability],
        fixtures: dict[str, str] | None = None,
    ) -> DeterministicResult:
        result = DeterministicResult()
        method = str(endpoint.get("method", "GET")).upper()
        baseline, problems = self._baseline(method, endpoint, fixtures or {})
        successes = success_codes(endpoint)
        validations = validation_codes(endpoint)
        by_id = {check.check_id: check for check in checks}
        exploratory_statuses = validations or [400, 422, 200, 201, 204]

        def note(check_id: str, reason: str) -> None:
            result.notes.append({"check_id": check_id, "reason": reason})

        staged: dict[str, list[TestCaseCreate]] = defaultdict(list)

        def stage(
            check_ids: list[str],
            title: str,
            description: str,
            request: RequestTemplate,
            allowed: list[int],
            *,
            intent: str,
            identity: str = "primary",
            negative_target: str | None = None,
            target_location: str | None = None,
            assertions: list[Assertion] | None = None,
            approach: str | None = None,
            expectation_source: str | None = None,
            override_fixtures: list[str] | None = None,
        ) -> None:
            if not allowed:
                return
            primary = CHECKS[check_ids[0]]
            check_obj = by_id.get(check_ids[0])
            chosen_approach = approach or (check_obj.testing_approach if check_obj else primary.testing_approach)
            if chosen_approach == "hybrid":
                chosen_approach = "contract" if validations else "exploratory"
            chosen_exp_source = expectation_source or (check_obj.expectation_source if check_obj else chosen_approach)
            safety = derive_safety_classification(method, primary)
            req_fixtures = (
                list(override_fixtures)
                if override_fixtures is not None
                else [name for cid in check_ids for name in (by_id[cid].required_fixtures if cid in by_id else [])]
            )
            case = self._case(
                spec_id,
                endpoint,
                primary.category,
                primary.subcategory,
                title,
                description,
                request,
                allowed,
                check_ids=check_ids,
                intent=intent,
                identity=identity,
                negative_target=negative_target,
                target_location=target_location,
                owasp=primary.owasp_category,
                fixtures=req_fixtures,
                assertions=assertions or [],
                testing_approach=chosen_approach,
                expectation_source=chosen_exp_source,
                safety_classification=safety,
            )
            staged[primary.category].append(case)

        usable = [check for check in checks if check.status in {"applicable", "requires_fixture"} and check.deterministic_capable]
        ids = {check.check_id for check in usable}
        if baseline is None:
            for check in usable:
                note(check.check_id, "No valid baseline request could be synthesized: " + "; ".join(problems))
            return result

        # ── Functional ──────────────────────────────────────────────────
        if "functional.documented_success" in ids and successes:
            covered = ["functional.documented_success"] + (["functional.response_contract"]
                                                           if "functional.response_contract" in ids else [])
            stage(covered, "Documented request", "Sends a request synthesized from documented constraints and "
                  "expects a documented success status.", baseline, successes, intent="positive.documented_success",
                  approach="contract", expectation_source="contract")

        targets = {name: (location, schema, required)
                   for location, name, schema, required in input_targets(endpoint, include_path=False)}
        path_targets = {name: schema for location, name, schema, _ in input_targets(endpoint, include_path=True)
                        if location == "path"}

        if "functional.enum_values" in ids:
            for name in by_id["functional.enum_values"].targets:
                location, schema, _ = targets[name]
                current = self._get(baseline, location, name)
                alternatives = [value for value in schema.get("enum", []) if value is not None and value != current][:1]
                for value in alternatives:
                    stage(["functional.enum_values"], f"Allowed value {value!r} for {name}",
                          f"Uses another documented enum value for {name}.", self._set(baseline, location, name, value),
                          successes, intent="positive.allowed_value", negative_target=name, target_location=location,
                          approach="contract", expectation_source="contract")

        if "functional.optional_parameters" in ids:
            for name in by_id["functional.optional_parameters"].targets[:1]:
                if name in targets:
                    location, schema, _ = targets[name]
                    synth = synthesize(schema, name)
                    if synth.ok:
                        stage(["functional.optional_parameters"], f"With optional {name}",
                              f"Includes documented optional {location} parameter {name}.",
                              self._set(baseline, location, name, synth.value), successes,
                              intent="positive.optional_parameter", negative_target=name, target_location=location,
                              approach="contract", expectation_source="contract")

        if "functional.pagination" in ids:
            for name in by_id["functional.pagination"].targets[:1]:
                if name in targets:
                    location, schema, _ = targets[name]
                    val = 10 if schema.get("maximum") is None else min(10, int(schema["maximum"]))
                    val = max(val, int(schema["minimum"])) if isinstance(schema.get("minimum"), int) else val
                    stage(["functional.pagination"], f"Paginated request ({name}={val})",
                          f"Requests a representative page using {name}={val}.",
                          self._set(baseline, location, name, val), successes,
                          intent="positive.pagination", negative_target=name, target_location=location,
                          approach="contract", expectation_source="contract")

        if "functional.not_found_resource" in ids and by_id["functional.not_found_resource"].targets:
            pname = by_id["functional.not_found_resource"].targets[0]
            pschema = path_targets.get(pname, {})
            missing_val = "999999" if pschema.get("type") in {"integer", "number"} else "nonexistent-resource-999999"
            req_404 = self._replace_path_param(baseline, endpoint.get("path", "/"), pname, missing_val)
            stage(["functional.not_found_resource"], f"Non-existent {pname} returns 404",
                  f"Requests a non-existent {pname} and expects documented 404.",
                  req_404, [404], intent="positive.not_found", negative_target=pname, target_location="path",
                  approach="contract", expectation_source="contract", override_fixtures=[])

        # ── Malformed (core contract checks first, then payload/exploratory) ──
        if "malformed.missing_required" in ids:
            is_contract = bool(validations)
            for name in by_id["malformed.missing_required"].targets:
                location, _, _ = targets[name]
                stage(["malformed.missing_required"], f"Missing required {name}",
                      f"Omits the required {location} input {name}.",
                      self._remove(baseline, location, name),
                      validations if is_contract else exploratory_statuses,
                      intent="negative.missing_required" if is_contract else "exploratory.missing_required",
                      negative_target=name, target_location=location,
                      approach="contract" if is_contract else "exploratory",
                      expectation_source="contract" if is_contract else "exploratory")

        if "malformed.type_validation" in ids:
            is_contract = bool(validations)
            for name in by_id["malformed.type_validation"].targets:
                location, schema, _ = targets[name]
                wrong = wrong_type_value(schema)
                if wrong is None or location == "header":
                    note("malformed.type_validation", f"No representative wrong-type value for {name}")
                    continue
                stage(["malformed.type_validation"], f"Wrong type for {name}",
                      f"Sends {name} as {type(wrong).__name__} instead of {schema.get('type')}.",
                      self._set(baseline, location, name, wrong),
                      validations if is_contract else exploratory_statuses,
                      intent="negative.type_mismatch" if is_contract else "exploratory.type_mismatch",
                      negative_target=name, target_location=location,
                      approach="contract" if is_contract else "exploratory",
                      expectation_source="contract" if is_contract else "exploratory")

        if "malformed.path_type_validation" in ids:
            is_contract = bool(validations)
            for pname in by_id["malformed.path_type_validation"].targets[:1]:
                pschema = path_targets.get(pname, {})
                bad_path_val = "not-an-integer" if pschema.get("type") in {"integer", "number"} else "not-a-boolean"
                req_bad = self._replace_path_param(baseline, endpoint.get("path", "/"), pname, bad_path_val)
                stage(["malformed.path_type_validation"], f"Invalid path type for {pname}",
                      f"Sends non-{pschema.get('type', 'typed')} path segment '{bad_path_val}' for {pname}.",
                      req_bad, validations if is_contract else exploratory_statuses,
                      intent="negative.path_type_mismatch" if is_contract else "exploratory.path_type_mismatch",
                      negative_target=pname, target_location="path",
                      approach="contract" if is_contract else "exploratory",
                      expectation_source="contract" if is_contract else "exploratory",
                      override_fixtures=[])

        if "malformed.invalid_enum" in ids:
            is_contract = bool(validations)
            for name in by_id["malformed.invalid_enum"].targets:
                location, schema, _ = targets[name]
                invalid = "__not_an_allowed_value__" if schema.get("type", "string") == "string" else 987654321
                stage(["malformed.invalid_enum"], f"Value outside the allowed set for {name}",
                      f"Uses a value that is not one of the documented enum values for {name}.",
                      self._set(baseline, location, name, invalid),
                      validations if is_contract else exploratory_statuses,
                      intent="negative.invalid_enum" if is_contract else "exploratory.invalid_enum",
                      negative_target=name, target_location=location,
                      approach="contract" if is_contract else "exploratory",
                      expectation_source="contract" if is_contract else "exploratory")

        if "malformed.malformed_json" in ids:
            is_contract = bool(validations)
            req_malformed = baseline.model_copy(deep=True)
            req_malformed.body = None
            req_malformed.json_null = False
            req_malformed.raw_body = '{"malformed": '
            req_malformed.content_type = "application/json"
            stage(["malformed.malformed_json"], "Syntactically malformed JSON body",
                  "Sends truncated invalid JSON syntax with application/json Content-Type.",
                  req_malformed, validations if is_contract else exploratory_statuses,
                  intent="negative.malformed_json" if is_contract else "exploratory.malformed_json",
                  approach="contract" if is_contract else "exploratory",
                  expectation_source="contract" if is_contract else "exploratory")

        if "malformed.empty_body" in ids:
            is_contract = bool(validations)
            req_empty = baseline.model_copy(deep=True)
            req_empty.body = None
            req_empty.json_null = False
            req_empty.raw_body = ""
            req_empty.content_type = "application/json"
            stage(["malformed.empty_body"], "Empty JSON request body",
                  "Sends a zero-byte body with application/json Content-Type.",
                  req_empty, validations if is_contract else exploratory_statuses,
                  intent="negative.empty_body" if is_contract else "exploratory.empty_body",
                  approach="contract" if is_contract else "exploratory",
                  expectation_source="contract" if is_contract else "exploratory")

        if "malformed.null_non_nullable" in ids:
            is_contract = bool(validations)
            req_null = baseline.model_copy(deep=True)
            req_null.body = None
            req_null.raw_body = None
            req_null.json_null = True
            req_null.content_type = "application/json"
            stage(["malformed.null_non_nullable"], "Explicit JSON null body",
                  "Sends literal JSON null as the request body.",
                  req_null, validations if is_contract else exploratory_statuses,
                  intent="negative.null_body" if is_contract else "exploratory.null_body",
                  approach="contract" if is_contract else "exploratory",
                  expectation_source="contract" if is_contract else "exploratory")

        if "malformed.invalid_content_type" in ids:
            is_contract = bool(validations)
            req_ct = baseline.model_copy(deep=True)
            serialized = json.dumps(req_ct.body if req_ct.body is not None else {})
            req_ct.body = None
            req_ct.json_null = False
            req_ct.raw_body = serialized
            req_ct.content_type = "text/plain"
            stage(["malformed.invalid_content_type"], "Unsupported text/plain Content-Type",
                  "Sends payload with text/plain Content-Type to a JSON endpoint.",
                  req_ct, (validations + documented_subset(endpoint, (415,))) if is_contract else [400, 415, 422, 200, 201],
                  intent="negative.invalid_content_type" if is_contract else "exploratory.invalid_content_type",
                  approach="contract" if is_contract else "exploratory",
                  expectation_source="contract" if is_contract else "exploratory")

        if "malformed.unexpected_properties" in ids:
            strict_contract = bool(validations) and body_schema(endpoint).get("additionalProperties") is False
            req_extra = self._set(baseline, "body", "__unexpected_probe__", "unexpected-value")
            stage(["malformed.unexpected_properties"], "Unexpected additional body property",
                  "Includes an undocumented property in the JSON request object.",
                  req_extra, validations if strict_contract else exploratory_statuses,
                  intent="negative.unexpected_property" if strict_contract else "exploratory.unexpected_property",
                  negative_target="__unexpected_probe__", target_location="body",
                  approach="contract" if strict_contract else "exploratory",
                  expectation_source="contract" if strict_contract else "exploratory")

        # ── Edge (documented boundaries first, then exploratory variations) ──
        for check_id in ("edge.numeric_boundary", "edge.string_boundary", "edge.array_boundary"):
            if check_id not in ids:
                continue
            for name in by_id[check_id].targets:
                location, schema, _ = targets[name]
                if location == "header":
                    continue
                variants = boundary_variants(schema, name)
                chosen = [next((v for v in variants if v.valid), None), next((v for v in variants if not v.valid), None)]
                for variant in [v for v in chosen if v is not None]:
                    if variant.valid:
                        stage([check_id], variant.label.capitalize(), f"Uses {variant.constraint} exactly.",
                              self._set(baseline, location, name, variant.value), successes,
                              intent="edge.boundary_valid", negative_target=name, target_location=location,
                              approach="contract", expectation_source="contract")
                    elif validations:
                        stage([check_id], variant.label.capitalize(), f"Uses the first value outside {variant.constraint}.",
                              self._set(baseline, location, name, variant.value), validations,
                              intent="negative.boundary_violation", negative_target=name, target_location=location,
                              approach="contract", expectation_source="contract")

        if "edge.nullable_field" in ids and by_id["edge.nullable_field"].targets:
            name = by_id["edge.nullable_field"].targets[0]
            if name in targets:
                location, _, _ = targets[name]
                stage(["edge.nullable_field"], f"Nullable field {name} set to null",
                      f"Sets documented nullable property {name} to null.",
                      self._set(baseline, location, name, None), successes,
                      intent="edge.nullable_valid", negative_target=name, target_location=location,
                      approach="contract", expectation_source="contract")

        if "edge.empty_string" in ids and by_id["edge.empty_string"].targets:
            name = by_id["edge.empty_string"].targets[0]
            if name in targets:
                location, _, _ = targets[name]
                stage(["edge.empty_string"], f"Empty string for {name}",
                      f"Explores empty string handling on {location} input {name}.",
                      self._set(baseline, location, name, ""), successes + [400, 422],
                      intent="edge.exploratory_empty_string", negative_target=name, target_location=location,
                      approach="exploratory", expectation_source="exploratory")

        if "edge.zero_negative_number" in ids and by_id["edge.zero_negative_number"].targets:
            name = by_id["edge.zero_negative_number"].targets[0]
            if name in targets:
                location, _, _ = targets[name]
                stage(["edge.zero_negative_number"], f"Zero value for {name}",
                      f"Explores zero boundary handling on unbounded numeric input {name}.",
                      self._set(baseline, location, name, 0), successes + [400, 422],
                      intent="edge.exploratory_numeric_zero", negative_target=name, target_location=location,
                      approach="exploratory", expectation_source="exploratory")

        if "edge.unicode_input" in ids and by_id["edge.unicode_input"].targets:
            name = by_id["edge.unicode_input"].targets[0]
            if name in targets:
                location, _, _ = targets[name]
                stage(["edge.unicode_input"], f"Unicode input for {name}",
                      f"Explores UTF-8 multi-byte string handling on {name}.",
                      self._set(baseline, location, name, "Tést-Üñîçødé-αβγ"), successes + [400, 422],
                      intent="edge.exploratory_unicode", negative_target=name, target_location=location,
                      approach="exploratory", expectation_source="exploratory")

        if "edge.pagination_boundary" in ids and by_id["edge.pagination_boundary"].targets:
            name = by_id["edge.pagination_boundary"].targets[0]
            if name in targets:
                location, _, _ = targets[name]
                stage(["edge.pagination_boundary"], f"Single-item pagination ({name}=1)",
                      f"Explores minimal pagination boundary {name}=1.",
                      self._set(baseline, location, name, 1), successes + [400, 422],
                      intent="edge.exploratory_pagination", negative_target=name, target_location=location,
                      approach="exploratory", expectation_source="exploratory")

        if "edge.empty_object_body" in ids:
            req_obj = baseline.model_copy(deep=True)
            req_obj.body = {}
            req_obj.raw_body = None
            req_obj.json_null = False
            req_obj.content_type = "application/json"
            stage(["edge.empty_object_body"], "Empty JSON object body {}",
                  "Explores server handling when an optional/unconstrained JSON object body is {}.",
                  req_obj, successes + [400, 422],
                  intent="edge.exploratory_empty_object",
                  approach="exploratory", expectation_source="exploratory",
                  override_fixtures=[])

        # ── Security (OWASP API Top 10 2023) ───────────────────────────
        if "security.authentication_required" in ids:
            auth_codes = documented_subset(endpoint, (401, 403)) or [401, 403]
            is_contract = bool(documented_subset(endpoint, (401, 403)))
            stage(["security.authentication_required"], "Request without credentials",
                  "Sends the request without credentials; expects authentication failure (401/403).",
                  baseline, auth_codes, intent="security.unauthenticated_access", identity="anonymous",
                  approach="contract" if is_contract else "exploratory",
                  expectation_source="contract" if is_contract else "exploratory")

        if "security.object_level_authorization" in ids:
            denial = documented_subset(endpoint, (403, 404)) or [403, 404]
            is_contract = bool(documented_subset(endpoint, (403, 404)))
            stage(["security.object_level_authorization"], "Object requested by a second identity (API1 BOLA)",
                  "Requests the primary identity's declared object with the secondary identity.",
                  baseline, denial, intent="security.cross_identity_access", identity="secondary",
                  approach="contract" if is_contract else "exploratory",
                  expectation_source="contract" if is_contract else "exploratory")

        if "security.credential_lifecycle" in ids:
            req_login = baseline.model_copy(deep=True)
            req_login.body = {"username": "alice", "password": "wrong-password-probe"}
            req_login.content_type = "application/json"
            stage(["security.credential_lifecycle"], "Invalid credentials & hardening probe (API2)",
                  "Sends a bounded invalid credential attempt and checks for 401/429 and rate-limit headers.",
                  req_login, [401, 429], intent="security.auth_hardening", identity="anonymous",
                  assertions=[Assertion(type="header", path="x-ratelimit-limit", operator="exists", origin="contract")],
                  approach="exploratory", expectation_source="exploratory")

        if "security.excessive_data_exposure" in ids:
            stage(["security.excessive_data_exposure"], "Sensitive property exposure check (API3 BOPLA)",
                  "Reads user resource and checks that secret/internal fields are absent.",
                  baseline, successes or [200], intent="security.excessive_data_exposure", identity="primary",
                  assertions=[Assertion(type="json_path", path="$.secret", operator="is_null", origin="contract")],
                  approach="exploratory", expectation_source="exploratory")

        if "security.resource_limit_pagination" in ids and by_id["security.resource_limit_pagination"].targets:
            pname = by_id["security.resource_limit_pagination"].targets[0]
            if pname in targets:
                location, _, _ = targets[pname]
                stage(["security.resource_limit_pagination"], f"Bounded pagination cap check ({pname}=250) (API4)",
                      f"Probes whether {pname}=250 is capped or rejected to protect server resources.",
                      self._set(baseline, location, pname, 250), [400, 422],
                      intent="security.resource_limit", negative_target=pname, target_location=location,
                      assertions=[Assertion(type="json_path", path="$.limit", operator="lte", value=100, origin="contract")],
                      approach="exploratory", expectation_source="exploratory")

        if "security.function_level_authorization" in ids:
            is_contract = 403 in documented_subset(endpoint, (403,))
            stage(["security.function_level_authorization"], "Non-admin access to privileged endpoint (API5 BFLA)",
                  "Invokes administrative/privileged endpoint using non-admin primary identity; expects 403.",
                  baseline, [403], intent="security.function_level_auth", identity="primary",
                  approach="contract" if is_contract else "exploratory",
                  expectation_source="contract" if is_contract else "exploratory")

        if "security.business_flow_restriction" in ids:
            req_flow = baseline.model_copy(deep=True)
            if isinstance(req_flow.body, dict):
                if "quantity" in req_flow.body:
                    req_flow.body["quantity"] = -5
                elif "repeat_count" in req_flow.body:
                    req_flow.body["repeat_count"] = 5
                elif "coupon_code" in req_flow.body:
                    req_flow.body["apply_count"] = 5
                else:
                    req_flow.body["quantity"] = -1
            stage(["security.business_flow_restriction"], "Business workflow abuse policy probe (API6)",
                  "Submits negative quantity / repeated coupon payload; expects rejection (400/409/422).",
                  req_flow, [400, 409, 422], intent="security.business_flow_abuse", identity="primary",
                  approach="exploratory", expectation_source="exploratory")

        if "security.simulated_ssrf" in ids:
            url_field = (by_id["security.simulated_ssrf"].targets or ["url"])[0]
            req_ssrf = self._set(baseline, "body", url_field, "http://127.0.0.1:1/vulnshop-ssrf-probe")
            stage(["security.simulated_ssrf"], "Simulated internal URL SSRF probe (API7)",
                  "Sends an internal loopback URL to verify safe URL filtering (target-isolated simulation).",
                  req_ssrf, [400, 403, 422], intent="security.simulated_ssrf", identity="primary",
                  negative_target=url_field, target_location="body",
                  approach="exploratory", expectation_source="exploratory")

        if "security.configuration_disclosure" in ids:
            stage(["security.configuration_disclosure"], "Debug/config endpoint exposure check (API8)",
                  "Checks whether internal debug or stack trace details are publicly exposed.",
                  baseline, [401, 403, 404], intent="security.misconfiguration_probe", identity="anonymous",
                  approach="exploratory", expectation_source="exploratory")

        if "security.inventory_management" in ids:
            stage(["security.inventory_management"], "Legacy/deprecated endpoint inventory check (API9)",
                  "Probes versioned/legacy endpoint without credentials for proper retirement or auth enforcement.",
                  baseline, [401, 403, 404, 410], intent="security.inventory_probe", identity="anonymous",
                  approach="exploratory", expectation_source="exploratory")

        if "security.unsafe_upstream_consumption" in ids:
            req_up = baseline.model_copy(deep=True)
            if isinstance(req_up.body, dict):
                req_up.body["mock_quote_price"] = -100.0
                req_up.body["simulate_untrusted_upstream"] = True
            stage(["security.unsafe_upstream_consumption"], "Mock upstream response validation check (API10)",
                  "Tests whether the service validates anomalous negative/untrusted mock upstream responses.",
                  req_up, [400, 422, 502], intent="security.unsafe_consumption", identity="primary",
                  approach="exploratory", expectation_source="exploratory")

        # ── Category-aware round-robin budgeting ────────────────────────
        active_cats = [cat for cat in ("functional", "malformed", "edge", "security") if staged.get(cat)]
        cap = MAX_DETERMINISTIC_CASES_4CAT if len(active_cats) >= 4 else MAX_DETERMINISTIC_CASES
        selected: list[TestCaseCreate] = []
        indices = {cat: 0 for cat in active_cats}
        while len(selected) < cap:
            progressed = False
            for cat in active_cats:
                idx = indices[cat]
                if idx < len(staged[cat]) and len(selected) < cap:
                    selected.append(staged[cat][idx])
                    indices[cat] = idx + 1
                    progressed = True
            if not progressed:
                break
        result.cases = selected
        return result

    # ----------------------------------------------------------------- helpers
    @staticmethod
    def _replace_path_param(request: RequestTemplate, template_path: str, param_name: str, value: str) -> RequestTemplate:
        copy = request.model_copy(deep=True)
        template_parts = template_path.split("/")
        actual_parts = copy.path.split("/")
        for idx, segment in enumerate(template_parts):
            if segment == "{" + param_name + "}" and idx < len(actual_parts):
                actual_parts[idx] = str(value)
        copy.path = "/".join(actual_parts)
        return copy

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
            for part in parents:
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
    def _case(
        spec_id: ObjectId,
        endpoint: dict,
        category: str,
        subcategory: str,
        title: str,
        description: str,
        request: RequestTemplate,
        allowed: list[int],
        *,
        check_ids: list[str],
        intent: str,
        identity: str,
        negative_target: str | None,
        target_location: str | None = None,
        owasp: str | None,
        fixtures: list[str],
        assertions: list[Assertion] | None = None,
        testing_approach: str = "contract",
        expectation_source: str = "contract",
        safety_classification: str = "read_only",
    ) -> TestCaseCreate:
        endpoint_id = str(endpoint["endpoint_id"])
        status_code = allowed[0]
        response_schema = (DeterministicGenerator._response_schema(endpoint, status_code)
                           if intent.startswith(("positive.", "edge.boundary_valid")) else None)
        references = [f"{endpoint_id}#/responses/{code}" for code in allowed] if expectation_source == "contract" else []
        request_data = request.fingerprint_data()
        fingerprint = {
            "endpoint_id": endpoint_id, "category": category, "subcategory": subcategory,
            "request": request_data, "expected_status": status_code, "allowed": allowed,
            "response_schema": response_schema, "identity": identity, "intent": intent,
        }
        if allowed == [status_code] and intent == "positive.documented_success":
            fingerprint.pop("allowed")
        request_hash = "sha256:" + hashlib.sha256(json.dumps(fingerprint, sort_keys=True, default=str).encode()).hexdigest()
        evidence = [item for check_id in check_ids for item in CHECKS[check_id].evidence_requirements]
        return TestCaseCreate(
            spec_id=spec_id, endpoint_id=endpoint_id, category=category, subcategory=subcategory,
            title=title, description=description, request=request,
            expected=ExpectedResponse(
                status_code=status_code,
                allowed_status_codes=list(allowed),
                response_contract_references=references,
                scenario_intent=intent,
                response_schema=response_schema,
                assertions=list(assertions or []),
            ),
            metadata=TestCaseMetadata(
                owasp_category=owasp,
                severity="high" if category == "security" else "medium",
                generated_by="deterministic",
                generation_prompt_hash=GENERATOR_VERSION,
                tokens_used=0,
                request_hash=request_hash,
                identity=identity,
                scenario_intent=intent,
                negative_target=negative_target,
                target_location=target_location,
                target_field=negative_target,
                intended_constraint_violation=intent if intent.startswith(("negative.", "exploratory.")) else None,
                coverage_check_ids=list(check_ids),
                contract_reference=f"{endpoint.get('method', 'GET')} {endpoint.get('path', '/')}",
                required_fixtures=list(dict.fromkeys(fixtures)),
                evidence_requirements=list(dict.fromkeys(evidence)),
                test_category=category,
                test_subcategory=subcategory,
                testing_approach=testing_approach,
                expectation_source=expectation_source,
                safety_classification=safety_classification,
                generation={
                    "source": "deterministic",
                    "generator_version": GENERATOR_VERSION,
                    "testing_approach": testing_approach,
                    "expectation_source": expectation_source,
                    "verified_coverage_check_ids": list(check_ids),
                },
            ),
        )


def evaluate_checks_compat(endpoint: dict, *, categories: list[str], fixtures: dict[str, str] | None = None):
    from app.generators.catalogue import evaluate_checks
    return evaluate_checks(
        endpoint,
        categories=categories,
        fixtures=fixtures,
        identities={"primary": True, "secondary": True, "anonymous": True},
    )
