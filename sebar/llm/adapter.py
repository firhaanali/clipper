import json
from dataclasses import dataclass
from typing import Protocol

from config.settings import settings


@dataclass
class LLMResponse:
    text: str
    provider: str
    model: str
    input_tokens: int
    output_tokens: int
    cost_usd: float


class LLMProvider(Protocol):
    def complete(self, system: str, user: str) -> LLMResponse: ...


def get_provider() -> LLMProvider:
    if settings.llm_provider == "anthropic":
        from sebar.llm.anthropic_provider import AnthropicProvider

        return AnthropicProvider()
    if settings.llm_provider == "openrouter":
        from sebar.llm.openrouter_provider import OpenRouterProvider

        return OpenRouterProvider()
    raise ValueError(f"Unknown LLM provider: {settings.llm_provider}")


def parse_json_object(text: str) -> dict:
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < start:
        raise ValueError("No JSON object found")
    try:
        result = json.loads(text[start : end + 1])
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid JSON object: {exc}") from exc
    if not isinstance(result, dict):
        raise ValueError("Expected a JSON object")
    return result
