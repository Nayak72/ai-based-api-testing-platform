"""Contract-derived tests that complement, but never depend on, an LLM response."""

from __future__ import annotations

import hashlib
import json
from copy import deepcopy

from bson import ObjectId

from app.db.models import ExpectedResponse, RequestTemplate, TestCaseCreate, TestCaseMetadata


class DeterministicGenerator:
    """Create small, safe baseline cases from an endpoint's OpenAPI contract."""

    def generate(self, *, spec_id: ObjectId, endpoint: dict, category: str, subcategory: str) -> list[TestCaseCreate]:
        method = str(endpoint.get("method", "GET")).upper()
        path = str(endpoint.get("path", "/"))
        endpoint_id = str(endpoint["endpoint_id"])
        request = self._request(method, path, endpoint)
        if category == "functional":
            status_code = self._success_status(endpoint)
            if status_code is None:
                return []
            return [self._case(spec_id, endpoint_id, category, subcategory, "Documented request", "Exercises the endpoint using documented request fields.", request, status_code, endpoint)]
        if category == "malformed":
            required = next((p for p in endpoint.get("parameters", []) if p.get("required") and p.get("in") in {"query", "header"}), None)
            # Only assert a response that the contract actually documents.
            if not required or "400" not in endpoint.get("responses", {}):
                return []
            malformed = self._request(method, path, endpoint)
            if required.get("in") == "query":
                malformed.query_params.pop(required.get("name", ""), None)
            else:
                malformed.headers.pop(required.get("name", ""), None)
            return [self._case(spec_id, endpoint_id, category, subcategory, f"Missing required {required.get('name', 'parameter')}", "Omits one required documented parameter and expects request validation.", malformed, 400, endpoint)]
        if category == "edge":
            numeric = next((p for p in endpoint.get("parameters", []) if p.get("in") == "query" and p.get("schema", {}).get("type") in {"integer", "number"} and "minimum" in p.get("schema", {})), None)
            if not numeric:
                return []
            status_code = self._success_status(endpoint)
            if status_code is None:
                return []
            boundary = self._request(method, path, endpoint)
            boundary.query_params[numeric.get("name", "value")] = numeric.get("schema", {}).get("minimum", 0)
            return [self._case(spec_id, endpoint_id, category, subcategory, f"Boundary value for {numeric.get('name', 'parameter')}", "Uses the documented minimum boundary for a numeric parameter.", boundary, status_code, endpoint)]
        return []

    @staticmethod
    def _request(method: str, path: str, endpoint: dict) -> RequestTemplate:
        query_params: dict[str, object] = {}
        headers: dict[str, str] = {}
        resolved_path = path
        for parameter in endpoint.get("parameters", []):
            name = parameter.get("name")
            if not name or not parameter.get("required"):
                continue
            value = DeterministicGenerator._sample(parameter.get("schema", {}))
            if parameter.get("in") == "path":
                resolved_path = resolved_path.replace("{" + name + "}", str(value))
            elif parameter.get("in") == "query":
                query_params[name] = value
            elif parameter.get("in") == "header" and name.lower() not in {"authorization", "cookie", "x-api-key"}:
                headers[name] = str(value)
        body_spec = endpoint.get("request_body") or {}
        content = body_spec.get("content") or {}
        body = None
        content_type = None
        if body_spec.get("required") and "application/json" in content:
            content_type = "application/json"
            media = content[content_type]
            body = media.get("example", DeterministicGenerator._sample(media.get("schema", {})))
        return RequestTemplate(method=method, path=resolved_path, query_params=query_params, headers=headers, body=body, content_type=content_type)

    @staticmethod
    def _sample(schema: dict) -> object:
        if schema.get("example") is not None:
            return schema["example"]
        if schema.get("enum"):
            return schema["enum"][0]
        if schema.get("type") == "object" or "properties" in schema:
            properties = schema.get("properties", {})
            return {name: DeterministicGenerator._sample(properties.get(name, {})) for name in schema.get("required", [])}
        if schema.get("type") == "array":
            return [DeterministicGenerator._sample(schema.get("items", {}))]
        if schema.get("minimum") is not None:
            return schema["minimum"]
        return {"integer": 1, "number": 1, "boolean": True}.get(schema.get("type"), "sample")

    @staticmethod
    def _success_status(endpoint: dict) -> int | None:
        responses = endpoint.get("responses") or {}
        for code in responses:
            if str(code).isdigit() and 200 <= int(code) < 300:
                return int(code)
        return None

    @staticmethod
    def _response_schema(endpoint: dict, status_code: int) -> dict | None:
        """Select only the JSON schema documented for this exact response."""
        response = (endpoint.get("responses") or {}).get(str(status_code))
        if not isinstance(response, dict):
            return None
        content = response.get("content") or {}
        if not isinstance(content, dict):
            return None
        media = content.get("application/json") or {}
        if not isinstance(media, dict) or not isinstance(media.get("schema"), dict):
            return None
        return deepcopy(media["schema"])

    @staticmethod
    def _case(spec_id: ObjectId, endpoint_id: str, category: str, subcategory: str, title: str, description: str, request: RequestTemplate, status_code: int, endpoint: dict) -> TestCaseCreate:
        request_data = request.fingerprint_data()
        response_schema = DeterministicGenerator._response_schema(endpoint, status_code) if category in {"functional", "edge"} else None
        fingerprint = {"endpoint_id": endpoint_id, "category": category, "subcategory": subcategory,
                       "request": request_data, "expected_status": status_code, "response_schema": response_schema, "identity": "primary"}
        request_hash = "sha256:" + hashlib.sha256(json.dumps(fingerprint, sort_keys=True, default=str).encode()).hexdigest()
        return TestCaseCreate(
            spec_id=spec_id, endpoint_id=endpoint_id, category=category, subcategory=subcategory,
            title=title, description=description, request=request,
            expected=ExpectedResponse(status_code=status_code, response_schema=response_schema),
            metadata=TestCaseMetadata(generated_by="deterministic", generation_prompt_hash="contract-derived-v1", tokens_used=0, request_hash=request_hash),
        )
