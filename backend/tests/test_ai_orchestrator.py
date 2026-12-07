import pytest

from app.ai.orchestrator import AIOrchestrator
from app.ai.providers.base import AIProvider, GenerationRequest, GenerationResponse, ProviderError, ProviderName
from app.generators.policy import coverage_decision


class FakeProvider(AIProvider):
    def __init__(self, name: ProviderName, failures: list[str] | None = None):
        self._provider_name = name
        self.failures = list(failures or [])
        self.calls = 0
        self.requests = []

    @property
    def name(self):
        return self._provider_name

    @property
    def default_model(self):
        return "test-model"

    @property
    def supports_json_mode(self):
        return True

    async def generate(self, request):
        self.calls += 1
        self.requests.append(request)
        if self.failures:
            code = self.failures.pop(0)
            raise ProviderError(self.name, code, code)
        return GenerationResponse(
            content='{"test_cases": [{"title": "ok"}]}',
            provider=self.name,
            model=self.default_model,
            tokens_used=3,
            latency_ms=1,
            raw_response={},
        )

    async def health_check(self):
        return True


@pytest.mark.asyncio
async def test_empty_provider_failure_retries_then_fails_over():
    primary = FakeProvider(ProviderName.NVIDIA_NIM, ["empty_response", "empty_response", "empty_response"])
    fallback = FakeProvider(ProviderName.OPENROUTER)
    orchestrator = AIOrchestrator(primary, fallback, max_retries_per_provider=2)

    response = await orchestrator.generate(GenerationRequest(prompt="test"))

    assert response.provider == ProviderName.OPENROUTER
    assert primary.calls == 3
    assert fallback.calls == 1


@pytest.mark.asyncio
async def test_validator_failure_is_not_reported_as_success():
    primary = FakeProvider(ProviderName.NVIDIA_NIM)
    fallback = FakeProvider(ProviderName.OPENROUTER)
    orchestrator = AIOrchestrator(primary, fallback, max_retries_per_provider=0)

    response, parsed = await orchestrator.generate(
        GenerationRequest(prompt="test"), validator=lambda result: [result.content]
    )

    assert response.provider == ProviderName.NVIDIA_NIM
    assert parsed == [response.content]


@pytest.mark.asyncio
async def test_success_resets_provider_breaker_before_validation():
    primary = FakeProvider(ProviderName.NVIDIA_NIM, ["timeout"])
    fallback = FakeProvider(ProviderName.OPENROUTER)
    orchestrator = AIOrchestrator(primary, fallback, max_retries_per_provider=1)
    orchestrator._failure_threshold = 1

    response = await orchestrator.generate(GenerationRequest(prompt="test"))

    assert response.provider == ProviderName.NVIDIA_NIM
    assert orchestrator._circuits[ProviderName.NVIDIA_NIM]["failures"] == 0


@pytest.mark.asyncio
async def test_config_error_does_not_count_toward_provider_breaker():
    primary = FakeProvider(ProviderName.NVIDIA_NIM, ["config_error"])
    fallback = FakeProvider(ProviderName.OPENROUTER)
    orchestrator = AIOrchestrator(primary, fallback, max_retries_per_provider=0)

    response = await orchestrator.generate(GenerationRequest(prompt="test"))

    assert response.provider == ProviderName.OPENROUTER
    assert orchestrator._circuits[ProviderName.NVIDIA_NIM]["failures"] == 0


@pytest.mark.asyncio
async def test_fallback_uses_its_own_model_and_unmodified_response_format():
    primary = FakeProvider(ProviderName.NVIDIA_NIM, ["unsupported_response_format", "config_error"])
    fallback = FakeProvider(ProviderName.OPENROUTER)
    orchestrator = AIOrchestrator(primary, fallback, max_retries_per_provider=1)
    request = GenerationRequest(prompt="test", model=primary.default_model, response_format="json_object")

    await orchestrator.generate(request)

    assert [item.response_format for item in primary.requests] == ["json_object", "text"]
    assert fallback.requests[0].response_format == "json_object"
    assert fallback.requests[0].model == fallback.default_model
    assert request.model == primary.default_model
    assert request.response_format == "json_object"


def test_partial_coverage_policy_continues_when_above_threshold():
    decision = coverage_decision(total=8, succeeded=7, failed=1, threshold=0.8)
    assert decision.coverage == 0.875
    assert decision.status == "completed_with_errors"


def test_partial_coverage_policy_waits_below_threshold():
    decision = coverage_decision(total=8, succeeded=6, failed=2, threshold=0.8)
    assert decision.status == "waiting"


@pytest.mark.parametrize("status,detail,category", [
    (401, "bad secret", "invalid_credentials"),
    (404, "missing model", "invalid_model"),
    (400, "response_format unsupported", "unsupported_response_format"),
    (429, "slow down", "rate_limit"),
    (503, "server failure", "server_error"),
])
def test_provider_error_categories_do_not_leak_provider_message(status, detail, category):
    from app.ai.providers.openai_compat import OpenAICompatProvider
    provider = OpenAICompatProvider(name="nim", base_url="http://localhost:9999/v1", api_key=None, default_model="fixture")
    error = Exception(detail)
    error.status_code = status
    with pytest.raises(ProviderError) as caught:
        provider._raise_provider_error(error, 0)
    assert caught.value.code == category
    assert detail not in str(caught.value)
