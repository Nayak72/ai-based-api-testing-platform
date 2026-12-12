import asyncio
import random
import time
from collections.abc import Callable
from dataclasses import replace

import structlog

from app.ai.providers.base import (
    AIProvider,
    GenerationRequest,
    GenerationResponse,
    ProviderError,
    ProviderName,
)
from app.ai.providers.nim import NIMProvider
from app.ai.providers.openrouter import OpenRouterProvider
from app.config import get_settings

logger = structlog.get_logger()


class AIOrchestrator:
    def __init__(
        self,
        primary: AIProvider,
        fallback: AIProvider | None = None,
        max_retries_per_provider: int = 2,
        budget=None,
    ):
        self.providers = [primary] if fallback is None else [primary, fallback]
        self.primary_provider = primary.name
        self.max_retries = max_retries_per_provider
        self.budget = budget
        from app.config import get_settings
        settings = get_settings()
        self._failure_threshold = settings.provider_circuit_failures
        self._cooldown = settings.provider_circuit_cooldown_seconds
        self.max_output_tokens = getattr(settings, "ai_max_output_tokens", 4096)
        self._circuits: dict[ProviderName, dict[str, float]] = {
            provider.name: {"failures": 0, "opened_at": 0} for provider in self.providers
        }

    def _circuit_open(self, provider: AIProvider) -> bool:
        state = self._circuits[provider.name]
        if state["failures"] < self._failure_threshold:
            return False
        if time.monotonic() - state["opened_at"] >= self._cooldown:
            state["failures"] = 0
            return False
        return True

    def _record_failure(self, provider: AIProvider) -> None:
        state = self._circuits[provider.name]
        state["failures"] += 1
        if state["failures"] >= self._failure_threshold:
            state["opened_at"] = time.monotonic()

    async def _attempt(self, provider: AIProvider, request: GenerationRequest, *, provider_index: int,
                       retry_count: int, validator=None):
        call_id = None
        reserve = 0
        if self.budget is not None:
            from app.ai.budget import BudgetError
            try:
                call_id, reserve = await self.budget.start_attempt(
                    request, requested_provider=self.primary_provider.value,
                    requested_model=self.providers[0].default_model, provider=provider.name.value,
                    model=request.model or provider.default_model, retry_count=retry_count, fallback=provider_index > 0,
                )
            except BudgetError as exc:
                raise ProviderError(self.primary_provider, exc.code, str(exc)) from exc
        started = time.perf_counter()
        response = None
        error_category = None
        try:
            response = await provider.generate(request)
            self._circuits[provider.name]["failures"] = 0
            validated = validator(response) if validator is not None else None
        except BaseException as exc:
            error_category = getattr(exc, "code", "cancelled" if isinstance(exc, asyncio.CancelledError) else "invalid_output")
            raise
        finally:
            if self.budget is not None and call_id is not None:
                try:
                    await self.budget.finish_attempt(
                        call_id, reserve, duration_ms=int((time.perf_counter() - started) * 1000),
                        tokens_used=response.tokens_used if response is not None else None,
                        actual_model=response.model if response is not None else None,
                        error_category=error_category,
                    )
                except BudgetError as exc:
                    raise ProviderError(self.primary_provider, exc.code, str(exc)) from exc
        return (response, validated) if validator is not None else response

    async def probe_provider(self, provider_index: int = 0, *, stage: str = "preflight") -> GenerationResponse:
        """Test exactly one configured provider and account for the completion."""
        provider = self.providers[provider_index]
        request = GenerationRequest(prompt="Reply with OK.", max_tokens=min(16, self.max_output_tokens), response_format="text",
                                    allow_truncated=True, model=provider.default_model, stage=stage)
        return await self._attempt(provider, request, provider_index=provider_index, retry_count=0)

    async def generate(
        self,
        request: GenerationRequest,
        validator: Callable[[GenerationResponse], object] | None = None,
    ) -> GenerationResponse | tuple[GenerationResponse, object]:
        if request.model and request.model != self.providers[0].default_model:
            raise ProviderError(self.primary_provider, "config_error", "Model overrides are disabled; configure backend/.env and restart")
        if request.max_tokens < 1:
            raise ProviderError(self.primary_provider, "invalid_request", "AI output token limit must be positive")
        request = replace(request, max_tokens=min(request.max_tokens, self.max_output_tokens))
        last_error = None
        for provider_index, provider in enumerate(self.providers):
            if self._circuit_open(provider):
                logger.warning("Provider circuit open", provider=provider.name.value)
                continue
            # A fallback must never inherit a provider-specific primary model or
            # an in-place response-format change from an earlier attempt.
            provider_request = replace(request, model=request.model if provider_index == 0 else provider.default_model)
            for attempt in range(self.max_retries + 1):
                try:
                    return await self._attempt(provider, provider_request, provider_index=provider_index,
                                               retry_count=attempt, validator=validator)
                except ProviderError as e:
                    last_error = e
                    if e.code in {"budget_exhausted", "budget_unavailable", "invalid_request", "invalid_credentials", "invalid_model", "config_error"}:
                        if e.code in {"invalid_credentials", "invalid_model", "config_error"} and provider_index < len(self.providers) - 1:
                            break
                        raise
                    if e.code == "unsupported_response_format" and provider_request.response_format != "text" and attempt < self.max_retries:
                        provider_request = replace(provider_request, response_format="text")
                        logger.info("Retrying without response format", provider=provider.name.value)
                        continue
                    logger.warning(
                        "Provider attempt failed",
                        provider=provider.name.value,
                        attempt=attempt + 1,
                        error_code=e.code,
                    )
                    breaker_failure = e.code in {"rate_limit", "server_error", "timeout", "network_error"}
                    retryable = breaker_failure or e.code in {"empty_response", "truncated", "invalid_output"}
                    if breaker_failure:
                        self._record_failure(provider)
                    if not retryable or attempt >= self.max_retries:
                        break
                    base_delay = 0.5 * (2**attempt) + random.uniform(0, 0.25)
                    delay = min(float(e.retry_after), 10.0) + random.uniform(0, 0.25) if e.retry_after else base_delay
                    await asyncio.sleep(delay)
                except Exception as e:
                    last_error = ProviderError(provider.name, "invalid_output", "Provider output failed validation")
                    logger.warning("Provider response validation failed", provider=provider.name.value, error_type=type(e).__name__)
                    if attempt >= self.max_retries:
                        break
        raise ProviderError(
            provider=self.primary_provider,
            code="all_providers_failed",
            message=f"All configured providers failed (last category: {getattr(last_error, 'code', 'unavailable')})",
        )

    async def health_check_all(self) -> dict[ProviderName, bool]:
        results = {}
        for provider in self.providers:
            try:
                results[provider.name] = await provider.health_check()
            except Exception:
                results[provider.name] = False
        return results

    async def close(self) -> None:
        await asyncio.gather(*(provider.close() for provider in self.providers), return_exceptions=True)


def create_orchestrator(
    primary_provider: str | None = None,
    model: str | None = None,
    api_key: str | None = None,
    session_id: str | None = None,
) -> AIOrchestrator:
    settings = get_settings()
    if not settings.ai_enabled:
        return DisabledAIOrchestrator()
    if (primary_provider and primary_provider != settings.ai_provider) or model or api_key:
        raise ValueError("Provider overrides are disabled; configure backend/.env and restart")
    primary_name = settings.ai_provider
    fallback_name = settings.ai_fallback_provider if settings.ai_enable_fallback else None
    if fallback_name == primary_name:
        fallback_name = None

    def build(name: str):
        # Built lazily so an unused cloud provider needs no credentials.
        override_model = model if (name == primary_name and model) else None
        override_key = api_key if (name == primary_name and api_key) else None
        if name == "openrouter":
            return OpenRouterProvider(
                api_key=override_key or settings.openrouter_api_key,
                default_model=override_model or settings.openrouter_default_model,
            )
        if name == "nim":
            return NIMProvider(
                api_key=override_key or settings.nim_api_key,
                default_model=override_model or settings.nim_default_model,
            )
        if name == "ollama":
            from app.ai.providers.openai_compat import make_ollama_provider

            return make_ollama_provider(model=override_model)
        if name == "compatible":
            from app.ai.providers.openai_compat import OpenAICompatProvider
            return OpenAICompatProvider(name="compatible", base_url=settings.compatible_base_url,
                                        api_key=settings.compatible_api_key, default_model=settings.compatible_model)
        return None

    primary = build(primary_name)
    fallback = build(fallback_name) if fallback_name else None

    if not primary or (fallback_name and not fallback):
        raise ValueError("AI provider routing must use supported configured providers")

    budget = None
    if session_id:
        from app.ai.budget import SessionAIBudget
        budget = SessionAIBudget(
            session_id,
            settings.ai_max_calls_per_session,
            settings.ai_max_tokens_per_session,
            snapshot=settings.ai_snapshot(),
            triage_max_calls=settings.ai_max_triage_calls_per_session,
            triage_max_tokens=settings.triage_max_tokens_per_session,
            generation_max_calls=getattr(settings, "ai_generation_max_calls", None),
            generation_max_tokens=getattr(settings, "ai_generation_max_tokens", None),
            analysis_max_calls=getattr(settings, "ai_analysis_max_calls", None),
            analysis_max_tokens=getattr(settings, "ai_analysis_max_tokens", None),
            repair_max_calls=getattr(settings, "ai_repair_max_calls", None),
            repair_max_tokens=getattr(settings, "ai_repair_max_tokens", None),
        )
    return AIOrchestrator(
        primary=primary,
        fallback=fallback,
        max_retries_per_provider=settings.ai_max_retries_per_provider,
        budget=budget,
    )


class DisabledAIOrchestrator:
    """No provider is constructed or contacted when AI is disabled."""
    providers: list = []

    async def generate(self, request, validator=None):
        raise RuntimeError("AI is disabled; use deterministic generation")

    async def health_check_all(self):
        return {}

    async def close(self):
        return None
