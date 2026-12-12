"""Record bounded evidence without reading files or consuming HTTP streams."""

from __future__ import annotations

import json
import time
from datetime import UTC, datetime
from urllib.parse import parse_qs, urlencode

from bson import ObjectId

from app.db.models import BodyEvidence, PreparedRequest, TestResultBase
from app.safety.redaction import redact, redact_fixture_url, redact_fixtures, redact_url

BODY_LIMIT = 51200


def body_evidence(raw, media_type, *, present, secrets=(), fixtures=(), truncated=False, limit=BODY_LIMIT):
    media = (media_type or "").partition(";")[0].strip().lower()
    info = BodyEvidence(
        body_present=present,
        body_size_bytes=None if truncated else len(raw),
        body_truncated=truncated or len(raw) > limit,
    )
    if not present:
        return info
    if media == "application/json" or media.endswith("+json"):
        info.body_format = "json"
    elif media == "application/x-www-form-urlencoded":
        info.body_format = "form"
    elif media.startswith("text/") or media in {"application/xml", "text/xml"}:
        info.body_format = "text"
    else:
        info.body_format = "binary" if raw else "empty"
    if info.body_truncated:
        info.body_unavailable_reason = "Body exceeded the capture limit"
    elif info.body_format == "binary":
        info.body_unavailable_reason = "Unsupported media type; content omitted"
    elif info.body_format == "empty":
        info.body_content = ""
    elif present and len(raw) == 0:
        info.body_content = ""
    else:
        try:
            text_value = raw.decode("utf-8")
            value: object = text_value
            if info.body_format == "json":
                try:
                    value = json.loads(text_value, parse_constant=_reject_constant)
                except ValueError:
                    # Preserve malformed JSON payloads as redacted text rather than
                    # discarding valid wire-level evidence.
                    info.body_format = "malformed_json"
                    value = text_value
            elif info.body_format == "form":
                value = parse_qs(text_value, keep_blank_values=True)
            info.body_content = redact_fixtures(redact(value, secrets), fixtures)
            info.body_redacted = info.body_content != value
        except (ValueError, RecursionError):
            info.body_unavailable_reason = "Body could not be safely decoded"
    return info


def _reject_constant(value):
    raise ValueError("Unsupported JSON number")


def identity_for(case):
    if case.metadata.identity == "primary" and case.metadata.agent in {"anonymous", "secondary"}:
        return case.metadata.agent
    return case.metadata.identity


def planned_request(case, secrets=(), fixtures=()):
    from app.executor.workflows import _case_references

    request = case.request
    try:
        variables = sorted(_case_references(request.model_dump()))
    except (TypeError, ValueError, RecursionError):
        variables = None
    if request.raw_body is not None:
        media = request.content_type or next(
            (v for k, v in request.headers.items() if k.lower() == "content-type"), None
        ) or "application/json"
        body = body_evidence(request.raw_body.encode("utf-8"), media, present=True, secrets=secrets, fixtures=fixtures)
    else:
        present = request.body is not None or request.json_null
        raw = json.dumps(request.body, ensure_ascii=True).encode() if present else b""
        body = body_evidence(raw, "application/json", present=present, secrets=secrets, fixtures=fixtures)
        body.body_size_bytes = None  # A template has no serialized size.
    return redact(
        dict(
            title=redact_fixtures(case.title, fixtures),
            intent=redact_fixtures(case.description, fixtures),
            method=request.method,
            endpoint_template=redact_fixture_url(redact_url(request.path, secrets), fixtures),
            headers=redact_fixtures(request.headers, fixtures),
            query_params=redact_fixtures(request.query_params, fixtures),
            body_evidence=body.model_dump(),
            required_variables=variables,
            dependencies=case.metadata.depends_on,
            identity_reference=identity_for(case),
            generation_source=case.metadata.generated_by,
            expected_status=case.expected.status_code,
            rag_sources=redact_fixtures(case.metadata.rag_sources, fixtures),
        ),
        secrets,
    )


def new_attempt(case, context, secrets=()):
    return TestResultBase(
        run_id=context.run_id,
        session_id=context.config.session_id,
        test_case_id=case.id,
        endpoint_id=case.endpoint_id,
        category=case.category,
        status="blocked",
        evidence_version=2,
        attempt_id=str(ObjectId()),
        started_at=datetime.now(UTC),
        dispatch_state="not_prepared",
        dispatch_attempted=False,
        planned_request=planned_request(case, secrets, getattr(context, "known_fixtures", ())),
    )


def finish(result, start, status, reason=None):
    result.status = status
    result.error = reason
    result.finished_at = datetime.now(UTC)
    result.duration_ms = (time.perf_counter() - start) * 1000
    return result


def prepared_request(request, identity, present, secrets, fixtures=()):
    media = request.headers.get("content-type")
    body = body_evidence(request.content, media, present=present, secrets=secrets, fixtures=fixtures)
    serialized = None
    if present and not body.body_unavailable_reason:
        if not body.body_redacted:
            serialized = request.content.decode("utf-8")
        elif body.body_format == "form":
            serialized = urlencode(body.body_content, doseq=True)
        elif body.body_format == "json":
            serialized = json.dumps(body.body_content, ensure_ascii=False)
        else:
            serialized = body.body_content
    return PreparedRequest(
        serialized_body=serialized,
        method=request.method,
        url=redact_fixture_url(redact_url(str(request.url), secrets), fixtures),
        headers=redact_fixtures(redact(dict(request.headers), secrets), fixtures),
        identity_reference=identity,
        query_params=redact_fixtures(redact({k: request.url.params.get_list(k) for k in request.url.params}, secrets), fixtures),
        content_type=media,
        body=body.body_content,
        body_evidence=body,
    )


def configured_secrets(context):
    config = context.config
    return list(context.known_secrets) + [
        a.token for a in (config.auth_override, config.spec_auth_config, config.auth_secondary) if a and a.token
    ]


def undispatched(case, context, status, reason):
    start = time.perf_counter()
    result = new_attempt(case, context, configured_secrets(context))
    if status == "cancelled":
        result.dispatch_state = "cancelled"
    return finish(result, start, status, redact(reason, configured_secrets(context)))
