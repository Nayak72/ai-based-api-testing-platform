"""Redact common secret fields and known credential values from persisted evidence."""
from __future__ import annotations

import json
import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

_SECRET_FIELDS = {"api-key", "client_secret", "client-secret", "x-auth-token", "x-access-token", "id_token", "passwd", "session_id_token", "authorization", "proxy-authorization", "cookie", "set-cookie", "x-api-key", "api_key", "apikey", "access_token", "refresh_token", "password", "secret", "token"}


def _mask(value):
    if isinstance(value, list):
        return ["[REDACTED]" for _ in value]
    return "[REDACTED]"


def redact(value, secrets=()):
    if isinstance(value, dict):
        return {key: _mask(item) if str(key).casefold() in _SECRET_FIELDS else redact(item, secrets) for key, item in value.items()}
    if isinstance(value, list):
        return [redact(item, secrets) for item in value]
    if isinstance(value, str):
        for secret in secrets:
            if secret:
                value = value.replace(secret, "[REDACTED]")
        value = re.sub(r'(?i)(["\']?(?:password|api[_-]?key|access_token|refresh_token|token|secret)["\']?\s*[:=]\s*["\']?)[^\s,;&"\'}]+', r'\1[REDACTED]', value)
        return value
    return value


def redact_text(value: str | None, secrets=()):
    if value is None:
        return None
    try:
        parsed = json.loads(value)
    except (ValueError, TypeError):
        return redact(value, secrets)
    return json.dumps(redact(parsed, secrets), ensure_ascii=False)


def redact_assertion(value: dict, secrets=()) -> dict:
    """Remove values whose assertion targets a credential field or header.

    Some older persisted results predate execution-time redaction. Looking only
    at dictionary keys misses a password placed in the generic ``actual`` or
    ``expected`` fields, so inspect both supported assertion path locations.
    """
    result = redact(value, secrets)
    definition = result.get("assertion")
    nested_path = definition.get("path") if isinstance(definition, dict) else ""
    paths = (str(result.get("path") or ""), str(nested_path or ""))
    sensitive = ("password", "secret", "token", "api_key", "api-key", "apikey", "authorization", "cookie")
    if any(name in path.casefold() for path in paths for name in sensitive):
        result["actual"] = result["expected"] = "[REDACTED]"
        result["message"] = "Sensitive assertion value redacted"
        result["evidence"] = "[REDACTED]"
        if isinstance(definition, dict):
            definition["value"] = "[REDACTED]"
    if any(result.get(key) != value.get(key) for key in ("expected", "actual", "evidence")):
        result["message"] = "Sensitive assertion value redacted"
    return result


def redact_result(value: dict, secrets=()) -> dict:
    """Sanitize result fields again when reading potentially older records."""
    data = redact(value, secrets)
    request = data.get("request_sent") or {}
    request["url"] = redact_url(request.get("url") or "", secrets)
    if isinstance(request.get("body"), str):
        request["body"] = redact_text(request["body"], secrets)
    response = data.get("response") or {}
    if isinstance(response.get("body"), str):
        response["body"] = redact_text(response["body"], secrets)
    data["assertions"] = [redact_assertion(item, secrets) for item in data.get("assertions", [])]
    return data


def redact_url(value: str, secrets=()) -> str:
    try:
        parsed = urlsplit(value)
    except ValueError:
        # Invalid authority syntax can contain credentials; do not persist it.
        return "[invalid URL]"
    query = [(key, "[REDACTED]" if key.casefold() in _SECRET_FIELDS else redact(item, secrets)) for key, item in parse_qsl(parsed.query, keep_blank_values=True)]
    netloc = "[REDACTED]@" + parsed.netloc.rsplit("@", 1)[1] if "@" in parsed.netloc else parsed.netloc
    return redact(urlunsplit((parsed.scheme, netloc, parsed.path, urlencode(query), parsed.fragment)), secrets)
