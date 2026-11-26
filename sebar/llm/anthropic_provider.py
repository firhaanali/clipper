import anthropic

from config.settings import settings
from sebar.llm.adapter import LLMResponse


class AnthropicProvider:
    def __init__(self, client=None):
        self.client = client

    def complete(self, system: str, user: str) -> LLMResponse:
        if self.client is None:
            self.client = anthropic.Anthropic(api_key=settings.anthropic_api_key, max_retries=0)
        response = self.client.messages.create(
            model=settings.claude_model,
            max_tokens=settings.llm_max_tokens,
            system=system,
            messages=[{"role": "user", "content": user}],
        )
        input_tokens = response.usage.input_tokens
        output_tokens = response.usage.output_tokens
        cost = (
            input_tokens * settings.llm_input_usd_per_mtok
            + output_tokens * settings.llm_output_usd_per_mtok
        ) / 1_000_000
        return LLMResponse(
            text="".join(block.text for block in response.content if block.type == "text"),
            provider="anthropic",
            model=response.model,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cost_usd=cost,
        )
