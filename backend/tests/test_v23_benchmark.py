"""Safety and provenance checks for the generation benchmark."""
import ast
from pathlib import Path

import pytest

from eval import generation_benchmark as benchmark


def test_simulation_is_the_default_and_gateway_requires_explicit_acknowledgement():
    tree = ast.parse(Path(benchmark.__file__).read_text(encoding="utf-8"))
    main = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "main")
    args = {kw.arg: kw.value for node in ast.walk(main) if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute) and node.func.attr == "add_argument" for kw in node.keywords}
    assert ast.literal_eval(args["default"]) == "simulated"
    guard_source = ast.unparse(main)
    assert "args.provider_mode == 'gateway'" in guard_source
    assert "not args.allow_live_provider" in guard_source


def test_benchmark_rejects_unknown_provider_mode():
    with pytest.raises(ValueError, match="provider_mode"):
        import asyncio
        asyncio.run(benchmark.benchmark(1, 0, None, provider_mode="unknown"))


def test_benchmark_fixture_and_session_are_controlled_functional_only():
    fixture = benchmark.SPEC_PATH.read_text(encoding="utf-8")
    assert "ContractShop (controlled evaluation fixture)" in fixture
    assert "http://127.0.0.1" in fixture
    source = Path(benchmark.__file__).read_text(encoding="utf-8")

    assert '"categories": ["functional", "edge", "malformed", "security"]' not in source
    assert '"auth_type": "none"' in source
    assert "provenance" in source


def test_gateway_benchmark_keeps_configured_provider_and_budget_without_calling_provider():
    from app.config import Settings

    configured = Settings(_env_file=None, ai_enabled=True, ai_provider="openrouter", openrouter_api_key="fixture",
                          openrouter_default_model="custom-model", ai_max_calls_per_session=7,
                          ai_max_tokens_per_session=12345)
    effective = benchmark.benchmark_settings(ai=True, rag=False, strategy="gap_based", provider_mode="gateway",
                                             configured=configured)
    assert effective.ai_provider == "openrouter" and effective.openrouter_default_model == "custom-model"
    assert effective.openrouter_api_key == "fixture"
    assert effective.ai_max_calls_per_session == 7 and effective.ai_max_tokens_per_session == 12345
    assert effective.embedding_provider == "none" and effective.ai_generation_strategy == "gap_based"


def test_simulated_provider_handles_withheld_fixtures():
    from app.generators.enhancer import EndpointEnhancer

    prompt = EndpointEnhancer(object()).build_prompt(
        endpoint={"endpoint_id": "get_items", "method": "GET", "path": "/items/{id}",
                  "responses": {"200": {}}}, gaps=[], baseline=[], identities={"primary": False},
        fixtures={"id": "fixture-private"}, passages=[], max_cases=1)
    answer = benchmark.SimulatedProvider()._gap_answer(prompt)
    assert "fixture-private" not in answer
