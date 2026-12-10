"""Redact common secret fields and known credential values from persisted evidence."""
from __future__ import annotations

import json
import re
from decimal import Decimal, InvalidOperation
from urllib.parse import parse_qsl, quote, unquote, urlencode, urlsplit, urlunsplit

_SECRET_FIELDS = {"api-key", "client_secret", "client-secret", "x-auth-token", "x-access-token", "id_token", "passwd", "session_id_token", "authorization", "proxy-authorization", "cookie", "set-cookie", "x-api-key", "api_key", "apikey", "access_token", "refresh_token", "password", "secret", "token"}


def matches_numeric_fixture(value, fixtures) -> bool:
    """Match numeric values against declared fixture strings without matching booleans.

    JSON numeric examples or model output can represent a fixture as a number
    even when the original fixture was supplied as text. Decimal comparison
    includes equivalent finite numeric representations such as 123 and 123.0.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        numeric = Decimal(str(value))
        if not numeric.is_finite():
            return False
        for fixture in fixtures:
            try:
                candidate = Decimal(str(fixture))
                if candidate.is_finite() and candidate == numeric:
                    return True
            except (InvalidOperation, ValueError):
                continue
    except (InvalidOperation, ValueError):
        return False
    return False


def redact_fixtures(value, fixtures):
    """Mask known fixture values in content, preserving booleans.

    Short values match at token boundaries, preventing incidental substring
    matches while still masking e.g. ``id=1`` in text. Percent and JSON-style
    Unicode escapes are decoded when they hide a match. Call on content fields,
    not status codes or structural identifiers.
    """
    fixtures = tuple(str(item) for item in fixtures if item is not None and str(item))
    if isinstance(value, dict):
        cleaned = {}
        for key, item in value.items():
            safe_key = redact_fixtures(key, fixtures)
            if safe_key in cleaned:
                # Never silently merge data when multiple keys redact to the
                # same value. Omit this entire object instead.
                return "[REDACTED]"
            cleaned[safe_key] = redact_fixtures(item, fixtures)
        return cleaned
    if isinstance(value, list):
        return [redact_fixtures(item, fixtures) for item in value]
    if isinstance(value, str):
        def mask(text):
            for fixture in fixtures:
                if len(fixture) >= 4:
                    text = text.replace(fixture, "[REDACTED]")
                else:
                    text = re.sub(r"(?<!\w)" + re.escape(fixture) + r"(?!\w)", "[REDACTED]", text)
            return text

        original = value
        masked = mask(original)

        def decode_once(text):
            text = re.sub(r"\\u([0-9a-fA-F]{4})", lambda match: chr(int(match.group(1), 16)), text)
            return unquote(text)

        decoded = original
        # Decode bounded nested URL encoding. If nothing is hidden, preserve
        # the original bytes rather than changing normal encoded content.
        for _ in range(3):
            newer = decode_once(decoded)
            if newer == decoded:
                break
            decoded = newer
        if fixtures and decode_once(decoded) != decoded:
            # An unbounded chain may still conceal a fixture. Do not expose a
            # partial decode as though the content was safe.
            return "[REDACTED]"
        decoded_masked = mask(decoded)
        return decoded_masked if decoded_masked != decoded else masked
    return "[REDACTED]" if matches_numeric_fixture(value, fixtures) else value


def redact_fixture_url(value: str, fixtures) -> str:
    """Mask fixture path segments and query values without rewriting the host."""
    try:
        parsed = urlsplit(value)
    except ValueError:
        return "[invalid URL]"
    segments = []
    for segment in parsed.path.split("/"):
        decoded = unquote(segment)
        masked = redact_fixtures(decoded, fixtures)
        segments.append(segment if masked == decoded else quote(masked, safe="[]:@!$&'()*+,;=-._~"))
    query = [(redact_fixtures(key, fixtures), redact_fixtures(item, fixtures))
             for key, item in parse_qsl(parsed.query, keep_blank_values=True)]
    fragment = redact_fixtures(unquote(parsed.fragment), fixtures)
    return urlunsplit((parsed.scheme, parsed.netloc, "/".join(segments), urlencode(query, doseq=True), fragment))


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
