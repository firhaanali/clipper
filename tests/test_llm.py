from types import SimpleNamespace

import pytest

from config.settings import settings
from sebar.llm.adapter import LLMResponse, get_provider, parse_json_object
from sebar.llm.anthropic_provider import AnthropicProvider
from sebar.llm.openrouter_provider import OpenRouterProvider


@pytest.mark.parametrize(
    "text", ['{"a": 1}', '```json\n{"a": 1}\n```', 'Here: {"a": 1} done']
)
def test_parse_json_object(text):
    assert parse_json_object(text) == {"a": 1}


@pytest.mark.parametrize("text", ["garbage", "{bad}", "[]"])
def test_parse_json_rejects_invalid(text):
    with pytest.raises(ValueError):
        parse_json_object(text)


def test_unknown_provider(monkeypatch):
    monkeypatch.setattr(settings, "llm_provider", "unknown")
    with pytest.raises(ValueError, match="unknown"):
        get_provider()


def test_anthropic_fake_client_and_cost(monkeypatch):
    monkeypatch.setattr(settings, "llm_input_usd_per_mtok", 2.0)
    monkeypatch.setattr(settings, "llm_output_usd_per_mtok", 5.0)
    monkeypatch.setattr(settings, "claude_model", "test-model")
    monkeypatch.setattr(settings, "openrouter_fallback_model", "backup-model")
    monkeypatch.setattr(settings, "llm_max_tokens", 123)
    calls = []
    response = SimpleNamespace(
        model="returned-model",
        content=[SimpleNamespace(type="text", text="answer")],
        usage=SimpleNamespace(input_tokens=1000, output_tokens=200),
    )
    client = SimpleNamespace(
        messages=SimpleNamespace(create=lambda **kw: calls.append(kw) or response)
    )
    result = AnthropicProvider(client).complete("system", "user")
    assert result == LLMResponse(
        "answer", "anthropic", "returned-model", 1000, 200, 0.003
    )
    assert calls == [
        {
            "model": "test-model",
            "max_tokens": 123,
            "system": "system",
            "messages": [{"role": "user", "content": "user"}],
        }
    ]


def test_openrouter_fake_client_and_cost(monkeypatch):
    monkeypatch.setattr(settings, "llm_input_usd_per_mtok", 2.0)
    monkeypatch.setattr(settings, "llm_output_usd_per_mtok", 5.0)
    monkeypatch.setattr(settings, "openrouter_api_key", "dummy")
    monkeypatch.setattr(settings, "openrouter_model", "test-model")
    monkeypatch.setattr(settings, "openrouter_fallback_model", "backup-model")
    monkeypatch.setattr(settings, "llm_max_tokens", 123)
    calls = []
    payload = {
        "model": "returned-model",
        "choices": [{"message": {"content": "answer"}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 1000, "completion_tokens": 200},
    }
    response = SimpleNamespace(raise_for_status=lambda: None, json=lambda: payload)
    client = SimpleNamespace(post=lambda url, **kw: calls.append((url, kw)) or response)
    result = OpenRouterProvider(client).complete("system", "user")
    assert result == LLMResponse(
        "answer", "openrouter", "returned-model", 1000, 200, 0.003
    )
    assert calls == [
        (
            "https://openrouter.ai/api/v1/chat/completions",
            {
                "headers": {"Authorization": "Bearer dummy"},
                "json": {
                    "model": "test-model",
                    "max_tokens": 123,
                    "response_format": {"type": "json_object"},
                    "reasoning": {"effort": "low"},
                    "usage": {"include": True},
                    "messages": [
                        {"role": "system", "content": "system"},
                        {"role": "user", "content": "user"},
                    ],
                    "models": ["test-model", "backup-model"],
                },
            },
        )
    ]

    monkeypatch.setattr(settings, "openrouter_fallback_model", "")
    OpenRouterProvider(client).complete("system", "user")
    assert "models" not in calls[-1][1]["json"]


def test_openrouter_reports_its_own_cost_and_truncation(monkeypatch):
    monkeypatch.setattr(settings, "openrouter_api_key", "dummy")
    payload = {
        "model": "m",
        "choices": [{"message": {"content": "{}"}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 5, "cost": 0.0042},
    }
    client = SimpleNamespace(post=lambda url, **kw: SimpleNamespace(raise_for_status=lambda: None, json=lambda: payload))
    assert OpenRouterProvider(client).complete("s", "u").cost_usd == 0.0042

    payload["choices"][0].update(message={"content": ""}, finish_reason="length")
    with pytest.raises(RuntimeError, match="max_tokens"):
        OpenRouterProvider(client).complete("s", "u")


def test_get_provider_openrouter(monkeypatch):
    monkeypatch.setattr(settings, "llm_provider", "openrouter")
    assert isinstance(get_provider(), OpenRouterProvider)


def test_client_is_lazy_and_sdk_retries_are_disabled(monkeypatch):
    calls = []
    client = SimpleNamespace(
        messages=SimpleNamespace(
            create=lambda **kw: SimpleNamespace(
                model="model",
                content=[],
                usage=SimpleNamespace(input_tokens=0, output_tokens=0),
            )
        )
    )
    monkeypatch.setattr(
        "sebar.llm.anthropic_provider.anthropic.Anthropic",
        lambda **kw: calls.append(kw) or client,
    )
    monkeypatch.setattr(settings, "anthropic_api_key", "dummy")
    provider = AnthropicProvider()
    assert not calls
    provider.complete("system", "user")
    assert calls == [{"api_key": "dummy", "max_retries": 0}]
