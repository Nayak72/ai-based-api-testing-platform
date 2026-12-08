"""Conservative, declarative workflow planning from explicit OpenAPI links.

Relationships are taken only from ``responses.<code>.links`` entries whose
``operationId`` names another operation and whose parameter maps a path
parameter to ``$response.body#/<pointer>``. Similar endpoint names are never
used to infer relationships. Every workflow is an ordinary set of approved
cases (``depends_on`` + ``extract`` rules) validated by
``app.executor.workflows.validate_workflow_suite`` before it can run.
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass

_POINTER = re.compile(r"\$response\.body#/([A-Za-z_][A-Za-z0-9_]{0,63}(?:/[A-Za-z_][A-Za-z0-9_]{0,63})*)\Z")


@dataclass(frozen=True)
class ResourceRelationship:
    producer_endpoint_id: str
    consumer_endpoint_id: str
    link_name: str
    parameter: str
    source_pointer: str
    extract_path: str
    variable: str
    producer_status: str

    def as_dict(self) -> dict:
        return asdict(self)


def discover_relationships(endpoints: list[dict]) -> list[ResourceRelationship]:
    by_operation = {ep.get("operation_id"): ep for ep in endpoints if ep.get("operation_id")}
    relationships = []
    for producer in endpoints:
        for status, response in (producer.get("responses") or {}).items():
            if not isinstance(response, dict) or not str(status).startswith("2"):
                continue
            for link_name, link in (response.get("links") or {}).items():
                if not isinstance(link, dict):
                    continue
                consumer = by_operation.get(link.get("operationId"))
                if consumer is None or consumer is producer:
                    continue
                path_params = {p.get("name") for p in consumer.get("path_parameters") or []}
                for parameter, expression in (link.get("parameters") or {}).items():
                    name = str(parameter).split(".", 1)[-1]  # allow "path.id"
                    match = _POINTER.fullmatch(str(expression)) if isinstance(expression, str) else None
                    if name not in path_params or not match:
                        continue
                    pointer = match.group(1)
                    variable = re.sub(r"[^A-Za-z0-9_]", "_", f"{producer['endpoint_id']}_{pointer.replace('/', '_')}")[:60]
                    relationships.append(ResourceRelationship(
                        producer_endpoint_id=producer["endpoint_id"], consumer_endpoint_id=consumer["endpoint_id"],
                        link_name=str(link_name), parameter=name, source_pointer=pointer,
                        extract_path="$." + pointer.replace("/", "."), variable=variable,
                        producer_status=str(status)))
    return relationships


def workflow_fixture_names(relationships: list[ResourceRelationship], endpoint_id: str,
                           in_scope: set[str]) -> set[str]:
    """Path parameters of ``endpoint_id`` that an in-scope documented producer can supply."""
    return {rel.parameter for rel in relationships
            if rel.consumer_endpoint_id == endpoint_id and rel.producer_endpoint_id in in_scope}


def workflow_record(rel: ResourceRelationship, setup_id: str, dependent_id: str) -> dict:
    return {"workflow_id": f"wf-{rel.producer_endpoint_id}-{rel.consumer_endpoint_id}-{rel.parameter}",
            "approved_setup_steps": [setup_id], "dependent_steps": [dependent_id],
            "variable_references": [{"name": rel.variable, "path": rel.extract_path, "parameter": rel.parameter}],
            "prerequisite_conditions": [f"{rel.producer_endpoint_id} returns {rel.producer_status} with {rel.extract_path}"],
            "approved_cleanup_steps": [], "source": f"OpenAPI link {rel.link_name}",
            "requires_human_approval": True}
