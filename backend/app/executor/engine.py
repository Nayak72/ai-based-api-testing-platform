import asyncio
import json
import os
import time
from http.cookiejar import CookieJar, DefaultCookiePolicy
from typing import TYPE_CHECKING

import httpx

from app.db.models import (
    Assertion,
    BodyEvidence,
    ResponseReceived,
    TestCaseInDB,
    TestResultBase,
)
from app.executor.evidence import body_evidence, configured_secrets, finish, identity_for, new_attempt, prepared_request
from app.safety.redaction import redact, redact_assertion, redact_fixtures

if TYPE_CHECKING:
    from app.executor.runner import RunContext

_SENSITIVE_HEADERS = {"authorization", "proxy-authorization", "x-api-key", "cookie", "set-cookie"}


class StatelessCookies(DefaultCookiePolicy):
    """Never retain response cookies between assessment requests."""

    def set_ok(self, cookie, request):
        return False


def redact_headers(headers):
    return redact(headers)


class TokenBucket:
    def __init__(self, rate: float):
        self.rate = rate
        # A request consumes one token even when the configured rate is below
        # one request per second. The bucket must be able to hold that token.
        self.capacity = max(1.0, rate)
        self.tokens = self.capacity
        self.last_update = time.monotonic()
        self.lock = asyncio.Lock()

    async def acquire(self, tokens: int = 1) -> None:
        async with self.lock:
            now = time.monotonic()
            elapsed = now - self.last_update
            self.tokens = min(self.capacity, self.tokens + elapsed * self.rate)
            self.last_update = now

            if self.tokens >= tokens:
                self.tokens -= tokens
                return

            wait_time = (tokens - self.tokens) / self.rate
            await asyncio.sleep(wait_time)
            self.tokens = 0
            self.last_update = time.monotonic()


class TestExecutor:
    def __init__(
        self,
        max_concurrent_requests: int = 10,
        request_timeout: float = 30.0,
        max_retries: int = 0,
        rate_limit_rps: float | None = None,
        max_response_body_bytes: int = 51200,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self.semaphore = asyncio.Semaphore(max_concurrent_requests)
        self.request_timeout = request_timeout
        if max_retries:
            raise ValueError("Automatic execution retries are disabled")
        self.rate_limiter = TokenBucket(rate_limit_rps) if rate_limit_rps else None
        self.max_response_body_bytes = max_response_body_bytes
        self.client = httpx.AsyncClient(
            timeout=httpx.Timeout(request_timeout),
            limits=httpx.Limits(max_connections=max_concurrent_requests, max_keepalive_connections=5),
            # Redirects are an SSRF boundary. They are blocked unless each hop
            # is explicitly revalidated by a future redirect-aware transport.
            follow_redirects=False,
            trust_env=False,
            transport=transport,
            cookies=CookieJar(policy=StatelessCookies()),
        )

    async def execute_test_case(self, test_case: TestCaseInDB, run_context: "RunContext") -> TestResultBase:
        from app.executor.assertions import evaluate_assertions
        from app.safety.target_guard import TargetGuard, TargetPolicy

        start = time.perf_counter()
        config = run_context.config
        secrets = configured_secrets(run_context)
        fixtures = tuple(getattr(run_context, "known_fixtures", ()))
        result = new_attempt(test_case, run_context, secrets)
        template = test_case.request
        identity = identity_for(test_case)
        response = None
        try:
            async with self.semaphore:
                if self.rate_limiter:
                    await self.rate_limiter.acquire()
                if run_context.is_cancelled():
                    result.dispatch_state = "cancelled"
                    return finish(result, start, "cancelled", "Cancelled before dispatch")

                base = config.base_url_override or config.spec_base_url or template.headers.get("x-base-url", "")
                url = f"{base.rstrip('/')}{template.path}"
                policy = TargetPolicy(config.mode)
                decision = TargetGuard(mode=policy).check(url, policy)
                if not decision.allowed:
                    return finish(
                        result, start, "blocked", "Blocked by TargetGuard: " + redact(decision.reason, secrets)
                    )
                headers = {k: v for k, v in template.headers.items() if k.casefold() != "x-test-identity"}
                types = [v for k, v in headers.items() if k.casefold() == "content-type"]
                if len(types) > 1:
                    return finish(result, start, "blocked", "Duplicate request content types")
                media = (template.content_type or next(iter(types), "")).partition(";")[0].strip().lower()
                if template.content_type and types and media != types[0].partition(";")[0].strip().lower():
                    return finish(result, start, "blocked", "Conflicting request content types")
                if template.raw_body is None and media and media != "application/json" and not media.endswith("+json"):
                    return finish(result, start, "blocked", "Unsupported request content type")
                if template.content_type:
                    headers = {k: v for k, v in headers.items() if k.lower() != "content-type"}
                    headers["Content-Type"] = template.content_type

                try:
                    auth = run_context.auth_for(identity)
                except Exception:
                    return finish(result, start, "blocked", "Required identity credentials could not be resolved")
                if identity == "secondary" and not auth:
                    return finish(result, start, "skipped", "Secondary identity is required but not configured")
                if auth or identity == "anonymous":
                    headers = {k: v for k, v in headers.items() if k.lower() not in _SENSITIVE_HEADERS}
                if auth and auth.type != "none":
                    token = auth.token or (os.environ.get(auth.token_env_var) if auth.token_env_var else None)
                    if not token or auth.type not in {"bearer", "api_key"}:
                        return finish(result, start, "blocked", "Required credentials are unavailable")
                    run_context.known_secrets.add(token)
                    if token not in secrets:
                        secrets.append(token)
                    result.planned_request = redact(result.planned_request, secrets)
                    if auth.type == "bearer":
                        headers["Authorization"] = f"Bearer {token}"
                    else:
                        headers["X-API-Key"] = token

                if template.json_null and (template.body is not None or template.raw_body is not None):
                    return finish(result, start, "blocked", "Conflicting body representations")
                if template.raw_body is not None:
                    payload = {"content": template.raw_body.encode("utf-8")}
                    if not types and not template.content_type:
                        headers["Content-Type"] = "application/json"
                elif template.json_null:
                    payload = {"content": b"null"}
                    if not types and not template.content_type:
                        headers["Content-Type"] = "application/json"
                else:
                    payload = {"json": template.body}
                request = self.client.build_request(
                    template.method, url, headers=headers, params=template.query_params, **payload
                )
                explicit = {key.lower() for key in headers}
                for key in _SENSITIVE_HEADERS - explicit:
                    request.headers.pop(key, None)
                present = template.raw_body is not None or template.body is not None or template.json_null
                result.prepared_request = prepared_request(request, identity, present, secrets, fixtures)
                result.request_sent = result.prepared_request
                result.dispatch_state = "prepared"
                if run_context.is_cancelled():
                    result.dispatch_state = "cancelled"
                    return finish(result, start, "cancelled", "Cancelled before dispatch")
                reserve = getattr(run_context, "reserve_dispatch", None)
                if reserve is not None:
                    # Budget reservation and the durable journal entry precede the network call.
                    if not await reserve(result):
                        result.dispatch_state = "prepared"
                        return finish(result, start, "skipped", "Request budget exhausted")
                result.dispatch_state = "dispatch_attempted"
                result.dispatch_attempted = True
                dispatch_start = time.perf_counter()
                response = await self.client.send(request, auth=None, stream=True, follow_redirects=False)
                result.dispatch_state = "response_received"
                result.response = ResponseReceived(
                    status_code=response.status_code, headers=redact_fixtures(redact(dict(response.headers), secrets), fixtures), duration_ms=0
                )
                buffer = bytearray()
                truncated = False
                async for chunk in response.aiter_bytes():
                    remaining = self.max_response_body_bytes - len(buffer)
                    buffer.extend(chunk[:remaining])
                    if len(chunk) > remaining:
                        truncated = True
                        break
                elapsed = round((time.perf_counter() - dispatch_start) * 1000)
                result.response.duration_ms = elapsed
                raw = bytes(buffer)
                body = body_evidence(
                    raw,
                    response.headers.get("content-type"),
                    present=bool(raw) or truncated,
                    truncated=truncated,
                    secrets=secrets,
                    fixtures=fixtures,
                )
                result.response.body_evidence = body
                result.response.body_truncated = body.body_truncated
                if body.body_present and not body.body_unavailable_reason:
                    result.response.body = (
                        json.dumps(body.body_content, ensure_ascii=False)
                        if body.body_format in {"json", "form"}
                        else body.body_content
                    )
                schema = test_case.expected.response_schema
                resolver = getattr(run_context, "contract_resolver", None)
                if resolver is not None:
                    # The normalized contract, not the case, supplies the schema for the received status.
                    schema, result.validated_contract = resolver(test_case, response.status_code,
                                                                 response.headers.get("content-type"))
                # Required headers are part of the received status contract. They
                # must affect the result even when status and schema both pass;
                # otherwise classification never sees the missing-header defect.
                required_headers = (result.validated_contract or {}).get("required_headers") or []
                contract_headers = [Assertion(type="header", path=header, operator="exists", origin="contract")
                                    for header in required_headers if isinstance(header, str)]
                assertions = evaluate_assertions(
                    [*test_case.expected.assertions, *contract_headers],
                    response.status_code,
                    dict(response.headers),
                    raw.decode("utf-8", errors="replace") if raw else None,
                    schema,
                    test_case.expected.status_code,
                    elapsed,
                    truncated,
                    allowed_status_codes=test_case.expected.accepted_statuses(),
                )
                result.assertions = []
                for item in assertions:
                    safe = redact_assertion(item.model_dump(), secrets)
                    for field in ("actual", "expected", "evidence", "message"):
                        safe[field] = redact_fixtures(safe.get(field), fixtures)
                    if isinstance(safe.get("assertion"), dict):
                        safe["assertion"]["value"] = redact_fixtures(safe["assertion"].get("value"), fixtures)
                    result.assertions.append(type(item)(**safe))
                if resolver is not None and schema is not None and result.validated_contract is not None                         and raw and not truncated:
                    from app.executor.contract import contract_mismatches
                    try:
                        parsed = json.loads(raw.decode("utf-8"))
                    except (ValueError, UnicodeDecodeError, RecursionError):
                        parsed = None
                    if parsed is not None:
                        # Paths and keywords only; values stay in the redacted body evidence.
                        result.validated_contract["mismatches"] = contract_mismatches(schema, parsed)
                expectation_source = getattr(test_case.metadata, "expectation_source", "contract")
                testing_approach = getattr(test_case.metadata, "testing_approach", "contract")
                if any(a.outcome in {"not_evaluable", "invalid_definition"} for a in assertions):
                    status = "error"
                elif expectation_source == "exploratory" or testing_approach == "exploratory":
                    # Exploratory cases never inflate contract pass rates; only unexpected
                    # 5xx server errors or explicit security/contract assertion failures mark failed.
                    status_failed = any(a.assertion.type == "status_code" and not a.result for a in assertions)
                    other_failed = any(a.assertion.type != "status_code" and not a.result for a in assertions)
                    if response.status_code >= 500 or (test_case.category == "security" and (status_failed or other_failed)):
                        status = "failed"
                    elif test_case.category == "functional" and other_failed:
                        status = "failed"
                    else:
                        status = "observed"
                else:
                    status = "passed" if all(a.result for a in assertions) else "failed"
                # Extract approved workflow variables from the original response
                # only in process, before retaining redacted evidence. A resumed
                # run can use stored evidence only when the value was not masked.
                if (status == "passed" and test_case.metadata.extract and raw and not truncated
                        and body.body_format == "json"):
                    from app.executor.workflows import extract_variables
                    try:
                        transient_response = result.response.model_copy(update={"body": raw.decode("utf-8")})
                        transient_result = result.model_copy(update={"response": transient_response, "status": status})
                        run_context.workflow_extractions[result.attempt_id] = extract_variables(test_case, transient_result)
                    except (ValueError, TypeError, KeyError, UnicodeDecodeError, json.JSONDecodeError):
                        pass
                if result.validated_contract and "property_constraints" in result.validated_contract:
                    result.validated_contract["property_constraints"] = redact_fixtures(
                        result.validated_contract["property_constraints"], fixtures)
                return finish(result, start, status)
        except asyncio.CancelledError:
            result.dispatch_state = "cancelled"
            if result.dispatch_attempted and response is None:
                # dispatch_attempted stays true: the request may have reached the target.
                return finish(result, start, "cancelled", "Execution cancelled after dispatch; target outcome unknown")
            return finish(result, start, "cancelled", "Execution cancelled")
        except Exception as exc:
            if result.dispatch_attempted and response is None:
                result.dispatch_state = "transport_error"
            return finish(result, start, "error", type(exc).__name__)
        finally:
            if response is not None:
                if result.response and result.response.body_evidence is None:
                    result.response.duration_ms = round((time.perf_counter() - dispatch_start) * 1000)
                    result.response.body_evidence = BodyEvidence(
                        body_present=False, body_unavailable_reason="Response body read was interrupted"
                    )
                await response.aclose()

    async def close(self):
        await self.client.aclose()
