def extract_endpoints(parsed_spec: dict) -> list[dict]:
    endpoints = []
    identifiers = set()
    paths = parsed_spec.get("paths", {})
    for path, methods in paths.items():
        for method, details in methods.items():
            if method.lower() in ("get", "post", "put", "patch", "delete", "head", "options", "trace"):
                if not isinstance(details, dict):
                    continue
                endpoint_id = generate_endpoint_id(method, path)
                if endpoint_id in identifiers:
                    raise ValueError(f"Endpoint ID collision for {method.upper()} {path}; rename one of the conflicting paths")
                identifiers.add(endpoint_id)
                # OpenAPI operation-level declarations override path-level
                # parameters with the same name and location.
                parameters = {}
                for parameter in (methods.get("parameters") or []) + (details.get("parameters") or []):
                    if isinstance(parameter, dict):
                        parameters[(parameter.get("name"), parameter.get("in"))] = parameter
                params = list(parameters.values())
                request_body = details.get("requestBody") or {}
                content = request_body.get("content") or {}
                media = content.get("application/json") or next(iter(content.values()), {})
                endpoints.append(
                    {
                        "endpoint_id": endpoint_id,
                        "operation_id": details.get("operationId"),
                        "method": method.upper(),
                        "path": path,
                        "path_template": path,
                        "summary": details.get("summary", ""),
                        "description": details.get("description", ""),
                        "tags": details.get("tags", []),
                        "parameters": params,
                        "path_parameters": [p for p in params if p.get("in") == "path"],
                        "query_parameters": [p for p in params if p.get("in") == "query"],
                        "header_parameters": [p for p in params if p.get("in") == "header"],
                        "request_body": request_body,
                        "request_schema": media.get("schema", {}),
                        "responses": details.get("responses", {}),
                        "security_requirements": details.get("security", parsed_spec.get("security", [])),
                        "is_state_changing": method.lower() not in {"get", "head", "options", "trace"},
                        "operation": details,
                    }
                )
    return endpoints


def generate_endpoint_id(method: str, path: str) -> str:
    return f"{method.lower()}_{path.replace('/', '_').strip('_')}"
