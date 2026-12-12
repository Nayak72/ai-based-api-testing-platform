"""Typed assessment context shared by planning, generation, validation and approval.

The context is derived from the session record and the normalized
specification. It never contains decrypted credentials: identities are
represented by availability flags only. Unchanged sessions reuse an in-process
copy so the specification is not re-normalized at every step.
"""
from __future__ import annotations

import hashlib
import json
from collections import OrderedDict

from pydantic import BaseModel, Field

from app.generators.catalogue import CATALOGUE_VERSION, CheckApplicability, evaluate_checks
from app.generators.workflows import discover_relationships, workflow_fixture_names

_CACHE: OrderedDict[tuple, AssessmentContext] = OrderedDict()
_ENDPOINT_CACHE: OrderedDict[str, list[dict]] = OrderedDict()
_CACHE_LIMIT = 16


class AssessmentContext(BaseModel):
    session_id: str | None
    user_id: str
    specification_id: str
    specification_hash: str
    normalized_endpoints: dict[str, dict] = Field(default_factory=dict, exclude=True)
    approved_scope: dict[str, list[str]] = Field(default_factory=dict)
    available_identity_references: dict[str, bool] = Field(default_factory=dict)
    available_fixture_references: dict[str, list[str]] = Field(default_factory=dict)
    declared_fixtures: dict[str, str] = Field(default_factory=dict, exclude=True)
    resource_relationships: list[dict] = Field(default_factory=list)
    provider_configuration_snapshot: dict = Field(default_factory=dict)
    knowledge_version: str | None = None
    testing_strategy: str = "hybrid"
    catalogue_version: str = CATALOGUE_VERSION
    spec_version: str | None = None
    retrieved_context: dict[str, dict] = Field(default_factory=dict)
    applicable_checks: dict[str, list[dict]] = Field(default_factory=dict)
    generation_policy: dict = Field(default_factory=dict)
    execution_policy: dict = Field(default_factory=dict)

    def checks_for(self, endpoint_id: str) -> list[CheckApplicability]:
        return [CheckApplicability.from_dict(item) for item in self.applicable_checks.get(endpoint_id, [])]

    def validation_context(self):
        from app.agents.suite_review import ValidationContext
        plan = {"endpoints": [{"endpoint_id": key, "categories": value} for key, value in self.approved_scope.items()]}
        return ValidationContext(endpoints=self.normalized_endpoints, intensity=self.execution_policy.get("intensity", "standard"),
                                 identities=self.available_identity_references, plan=plan,
                                 declared_fixtures=self.declared_fixtures)

    def persistable(self) -> dict:
        """Context references for the session record (no credentials, no full specification)."""
        data = self.model_dump(mode="json")
        data["normalized_endpoint_ids"] = sorted(self.normalized_endpoints)
        data["declared_fixture_names"] = sorted(self.declared_fixtures)
        return data


def specification_hash(parsed_spec: dict) -> str:
    return hashlib.sha256(json.dumps(parsed_spec, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


def normalized_endpoints(parsed_spec: dict, spec_hash: str) -> list[dict]:
    cached = _ENDPOINT_CACHE.get(spec_hash)
    if cached is None:
        from app.parsers import extract_endpoints
        cached = extract_endpoints(parsed_spec)
        _ENDPOINT_CACHE[spec_hash] = cached
        while len(_ENDPOINT_CACHE) > _CACHE_LIMIT:
            _ENDPOINT_CACHE.popitem(last=False)
    return cached


def build_assessment_context(session: dict | None, spec, *, user_id: str, plan: dict | None = None,
                             categories: list[str] | None = None, knowledge_version: str | None = None,
                             settings=None) -> AssessmentContext:
    """Build (or reuse) the context for one session state."""
    from app.agents.suite_review import identity_availability

    if settings is None:
        from app.config import get_settings
        settings = get_settings()
    session = session or {}
    spec_hash = session.get("specification_hash") or specification_hash(spec.parsed_spec)
    plan = plan if plan is not None else session.get("plan")
    categories = categories or session.get("categories") or ["functional", "edge", "malformed", "security"]
    fixtures = {str(k): str(v) for k, v in (session.get("path_fixtures") or {}).items()}
    identities = identity_availability(session, spec) if session else {"primary": False, "secondary": False, "anonymous": True}
    snapshot = session.get("ai_config_snapshot") or settings.ai_snapshot()
    testing_strategy = session.get("testing_strategy") or "hybrid"
    mode_val = str(getattr(session.get("mode", "local"), "value", session.get("mode", "local")))
    owned_attestation = bool(session.get("owned_host_attestation"))
    demo_preset = session.get("demo_preset")
    include_auth_demo = bool(session.get("include_auth_demo", False))
    policy = (settings.ai_generation_strategy, settings.generation_cache_enabled, settings.ai_enabled,
              settings.rag_enabled, settings.ai_max_calls_per_endpoint, settings.ai_max_additional_cases_per_endpoint,
              mode_val, owned_attestation, session.get("max_total_requests", 200),
              testing_strategy, CATALOGUE_VERSION, demo_preset, include_auth_demo)
    key = (str(user_id), str(getattr(spec, "id", "") or session.get("spec_id") or ""),
           str(session.get("_id")), spec_hash, json.dumps(plan, sort_keys=True, default=str),
           json.dumps(identities, sort_keys=True), knowledge_version, tuple(categories),
           session.get("intensity"), hashlib.sha256(json.dumps(snapshot, sort_keys=True, default=str).encode()).hexdigest(), policy)
    # A cached context would retain runtime fixture values. Rebuild fixture-bearing
    # contexts instead of retaining those values or placing them in cache keys.
    if not fixtures and key in _CACHE:
        _CACHE.move_to_end(key)
        return _CACHE[key]

    endpoints = normalized_endpoints(spec.parsed_spec, spec_hash)
    by_id = {ep["endpoint_id"]: ep for ep in endpoints}
    plan_items = (plan or {}).get("endpoints")
    if plan_items is not None:
        scope = {item["endpoint_id"]: list(item.get("categories", [])) for item in plan_items if item.get("endpoint_id") in by_id}
    else:
        scope = {}
        for ep_id, ep in by_id.items():
            # Ordinary VulnShop demo excludes POST /login unless OWASP auth demo is enabled.
            if demo_preset == "vulnshop" and not include_auth_demo:
                if str(ep.get("method", "")).upper() == "POST" and str(ep.get("path", "")).rstrip("/").endswith("/login"):
                    continue
            scope[ep_id] = list(categories)
    relationships = discover_relationships(endpoints)
    intensity = session.get("intensity", "standard")
    checks: dict[str, list[dict]] = {}
    fixture_refs: dict[str, list[str]] = {}
    for endpoint_id in scope:
        endpoint = by_id[endpoint_id]
        workflow = workflow_fixture_names(relationships, endpoint_id, set(scope))
        selected = scope[endpoint_id] if plan_items is not None else categories
        checks[endpoint_id] = [item.as_dict() for item in evaluate_checks(
            endpoint, categories=selected, identities=identities, fixtures=fixtures, intensity=intensity,
            workflow_fixtures=None, testing_strategy=testing_strategy, mode=mode_val,
            owned_host_attestation=owned_attestation)]
        for parameter in endpoint.get("path_parameters") or []:
            name = parameter.get("name")
            sources = []
            if name in fixtures:
                sources.append("declared")
            if (parameter.get("schema") or {}).get("example") is not None or parameter.get("example") is not None:
                sources.append("example")
            if name in workflow:
                sources.append("workflow")
            fixture_refs.setdefault(name, [])
            fixture_refs[name] = sorted(set(fixture_refs[name]) | set(sources))
    context = AssessmentContext(
        session_id=str(session["_id"]) if session.get("_id") else None, user_id=str(user_id),
        specification_id=str(getattr(spec, "id", "") or session.get("spec_id") or ""), specification_hash=spec_hash,
        normalized_endpoints=by_id, approved_scope=scope, available_identity_references=identities,
        available_fixture_references=fixture_refs, declared_fixtures=fixtures,
        resource_relationships=[rel.as_dict() for rel in relationships], provider_configuration_snapshot=snapshot,
        knowledge_version=knowledge_version,
        testing_strategy=testing_strategy,
        catalogue_version=CATALOGUE_VERSION,
        spec_version=getattr(spec, "spec_version", None),
        applicable_checks=checks,
        generation_policy={"strategy": settings.ai_generation_strategy, "ai_enabled": settings.ai_enabled,
                           "rag_enabled": settings.rag_enabled, "testing_strategy": testing_strategy,
                           "catalogue_version": CATALOGUE_VERSION,
                           "max_calls_per_endpoint": settings.ai_max_calls_per_endpoint,
                           "max_additional_cases_per_endpoint": settings.ai_max_additional_cases_per_endpoint,
                           "generation_cache_enabled": settings.generation_cache_enabled},
        execution_policy={"mode": mode_val,
                          "intensity": intensity, "owned_host_attestation": owned_attestation,
                          "max_total_requests": session.get("max_total_requests", 200)},
    )
    if not fixtures:
        _CACHE[key] = context
        while len(_CACHE) > _CACHE_LIMIT:
            _CACHE.popitem(last=False)
    return context


def clear_context_cache() -> None:
    _CACHE.clear()
    _ENDPOINT_CACHE.clear()
