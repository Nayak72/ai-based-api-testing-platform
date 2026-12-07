import structlog
import yaml
from openapi_spec_validator import validate
from prance import ResolvingParser

logger = structlog.get_logger()


async def parse_openapi_spec(raw_content: str) -> tuple[dict, list[dict], str, str]:
    try:
        # Prance resolves references during parsing. Reject non-local refs before
        # invoking it so an uploaded document cannot initiate remote/file reads.
        visited = set()
        def check_refs(node):
            if isinstance(node, (dict, list)):
                if id(node) in visited:
                    return
                visited.add(id(node))
            if isinstance(node, dict):
                ref = node.get("$ref")
                if ref is not None and (not isinstance(ref, str) or not ref.startswith("#/")):
                    raise ValueError("Only local OpenAPI references are supported")
                for value in node.values():
                    check_refs(value)
            elif isinstance(node, list):
                for value in node:
                    check_refs(value)

        check_refs(yaml.safe_load(raw_content))
        parser = ResolvingParser(spec_string=raw_content, backend="openapi-spec-validator", strict=True)
        spec = parser.specification

        validate(spec)

        from app.parsers.common import extract_endpoints
        endpoints = extract_endpoints(spec)

        version = spec.get("openapi", "3.0.0")
        servers = spec.get("servers", [{"url": "/"}])
        base_url = servers[0].get("url", "/") if servers else "/"

        return spec, endpoints, version, base_url

    except Exception as e:
        logger.error("OpenAPI parse error", error=str(e))
        raise
