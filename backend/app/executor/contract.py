"""Resolve the authoritative response contract for a received status at execution time.

The normalized specification is the only source of response schemas. A schema
carried on a test case (for example one suggested by a model) never overrides
the contract; when the two differ the case schema is ignored and that fact is
recorded with the evidence.
"""
from __future__ import annotations

from copy import deepcopy

_CONSTRAINTS = ("enum", "minimum", "maximum", "minLength", "maxLength", "minItems", "maxItems", "format", "nullable")


def _response(endpoint: dict, status: int) -> tuple[str | None, dict | None]:
    responses = endpoint.get("responses") or {}
    for key in (str(status), f"{str(status)[0]}XX", f"{str(status)[0]}xx"):
        if isinstance(responses.get(key), dict):
            return key, responses[key]
    return None, None


def contract_for_status(endpoint: dict, status: int, content_type: str | None = None) -> dict:
    key, response = _response(endpoint, status)
    media_type = (content_type or "").partition(";")[0].strip().lower() or None
    record = {"status": status, "documented": key is not None, "documented_key": key, "media_type": media_type,
              "endpoint_id": endpoint.get("endpoint_id")}
    if response is None:
        return record
    content = response.get("content") or {}
    json_media = content.get("application/json") if isinstance(content, dict) else None
    schema = json_media.get("schema") if isinstance(json_media, dict) else None
    headers = response.get("headers") or {}
    record["required_headers"] = sorted(name for name, spec in headers.items()
                                        if isinstance(spec, dict) and spec.get("required"))
    record["documented_media_types"] = sorted(content) if isinstance(content, dict) else []
    if isinstance(schema, dict):
        record["schema_reference"] = f"{endpoint.get('endpoint_id')}#/responses/{key}/content/application~1json/schema"
        record["schema"] = deepcopy(schema)
        if schema.get("type") == "object" or "properties" in schema:
            properties = schema.get("properties") or {}
            required = schema.get("required") or []
            record["required_properties"] = [name for name in required if isinstance(name, str)]
            record["property_types"] = {name: prop.get("type") for name, prop in properties.items()
                                        if isinstance(prop, dict) and isinstance(prop.get("type"), str)}
            record["property_constraints"] = {name: {c: prop[c] for c in _CONSTRAINTS if c in prop}
                                              for name, prop in properties.items()
                                              if isinstance(prop, dict) and any(c in prop for c in _CONSTRAINTS)}
    return record


def build_contract_resolver(endpoints: dict[str, dict], spec_id: str | None = None):
    """Return ``resolve(case, status, content_type) -> (schema | None, validated_contract | None)``."""

    def resolve(case, status: int, content_type: str | None):
        endpoint = endpoints.get(case.endpoint_id)
        if endpoint is None:
            return None, None
        contract = contract_for_status(endpoint, status, content_type)
        contract.update(spec_id=spec_id, allowed_statuses=case.expected.accepted_statuses(),
                        scenario_intent=case.metadata.scenario_intent or case.expected.scenario_intent,
                        expected_status=case.expected.status_code)
        schema = contract.pop("schema", None)
        media = contract.get("media_type") or ""
        if schema is not None and not (media == "application/json" or media.endswith("+json")):
            # A non-JSON body cannot be checked against the JSON schema; the classifier reports the media mismatch.
            contract["schema_not_applied"] = "response media type is not JSON"
            schema_for_evaluation = None
        else:
            schema_for_evaluation = schema
        case_schema = case.expected.response_schema
        if case_schema is not None and case_schema != schema:
            contract["ignored_case_schema"] = True
        return schema_for_evaluation, contract

    return resolve


_JSON_TYPES = {"object": dict, "array": list, "string": str, "integer": int, "number": (int, float), "boolean": bool}
_SKIP = {"allOf", "anyOf", "oneOf", "not", "if", "then", "else", "$ref", "pattern", "patternProperties"}


def _escape(token: str) -> str:
    return token.replace("~", "~0").replace("/", "~1")


def contract_mismatches(schema: dict, body, *, limit: int = 25, max_items: int = 50) -> list[dict]:
    """Definite mismatches between a JSON body and its contract schema, located by path.

    Only simple, unambiguous rules are applied (required, type, enum, numeric and length
    bounds, item counts, undocumented properties when ``additionalProperties`` is false).
    Subtrees using composition or unsupported keywords are skipped rather than guessed.
    Array indices are normalized to ``*`` so the same defect in many elements is one
    mismatch. Only paths and keywords are returned — never response values.
    """
    found: dict[str, dict] = {}

    def add(kind: str, path: list[str], schema_pointer: str, detail: str | None = None) -> None:
        dotted = ".".join(path) or "$"
        key = f"{kind}:{dotted}" + (f":{detail}" if detail else "")
        if key not in found and len(found) < limit:
            found[key] = {"mismatch": key, "kind": kind, "path": dotted, "schema_pointer": schema_pointer,
                          "detail": detail}

    def walk(value, node, path: list[str], pointer: str, depth: int) -> None:
        if depth > 12 or not isinstance(node, dict) or _SKIP.intersection(node):
            return
        kind = node.get("type")
        if value is None:
            nullable_type = (kind is None or kind == "null" or isinstance(kind, list) and "null" in kind
                             or node.get("nullable") is True and isinstance(kind, str))
            if nullable_type and isinstance(node.get("enum"), list) and None not in node["enum"]:
                add("constraint", path, f"{pointer}/enum", "enum")
                return
            if nullable_type:
                return
            add("type", path, f"{pointer}/type", str(kind))
            return
        if isinstance(kind, str) and kind in _JSON_TYPES:
            expected = _JSON_TYPES[kind]
            if not isinstance(value, expected) or (kind in {"integer", "number"} and isinstance(value, bool)):
                add("type", path, f"{pointer}/type", kind)
                return
        if isinstance(node.get("enum"), list) and value not in node["enum"]:
            add("constraint", path, f"{pointer}/enum", "enum")
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            for keyword, failed in (("minimum", lambda b: value < b), ("maximum", lambda b: value > b)):
                bound = node.get(keyword)
                if isinstance(bound, (int, float)) and not isinstance(bound, bool) and failed(bound):
                    add("constraint", path, f"{pointer}/{keyword}", keyword)
        if isinstance(value, str):
            for keyword, failed in (("minLength", lambda b: len(value) < b), ("maxLength", lambda b: len(value) > b)):
                if isinstance(node.get(keyword), int) and failed(node[keyword]):
                    add("constraint", path, f"{pointer}/{keyword}", keyword)
        if isinstance(value, dict):
            properties = node.get("properties") if isinstance(node.get("properties"), dict) else {}
            for name in node.get("required") or []:
                if isinstance(name, str) and name not in value:
                    add("missing_property", path + [name], f"{pointer}/required")
            for name, item in value.items():
                if name in properties:
                    walk(item, properties[name], path + [name], f"{pointer}/properties/{_escape(name)}", depth + 1)
                elif node.get("additionalProperties") is False:
                    add("undocumented_property", path + [str(name)], f"{pointer}/additionalProperties")
        if isinstance(value, list):
            for keyword, failed in (("minItems", lambda b: len(value) < b), ("maxItems", lambda b: len(value) > b)):
                if isinstance(node.get(keyword), int) and failed(node[keyword]):
                    add("constraint", path, f"{pointer}/{keyword}", keyword)
            if isinstance(node.get("items"), dict):
                for item in value[:max_items]:
                    walk(item, node["items"], path + ["*"], f"{pointer}/items", depth + 1)

    walk(body, schema, [], "", 0)
    return list(found.values())
