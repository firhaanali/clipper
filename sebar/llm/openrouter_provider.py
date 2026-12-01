import httpx

from config.settings import settings
from sebar.llm.adapter import LLMResponse

URL = "https://openrouter.ai/api/v1/chat/completions"


class OpenRouterProvider:
    def __init__(self, client=None):
        self.client = client

    def complete(self, system: str, user: str) -> LLMResponse:
        if self.client is None:
            self.client = httpx.Client(timeout=settings.llm_timeout_s)
        body = {
            "model": settings.openrouter_model,
            "max_tokens": settings.llm_max_tokens,
            "response_format": {"type": "json_object"},
            "reasoning": {"effort": settings.openrouter_reasoning_effort},
            "usage": {"include": True},
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
        }
        if settings.openrouter_fallback_model:
            body["models"] = [settings.openrouter_model, settings.openrouter_fallback_model]
        response = self.client.post(
            URL,
            headers={"Authorization": f"Bearer {settings.openrouter_api_key}"},
            json=body,
        )
        response.raise_for_status()
        data = response.json()
        choice = data["choices"][0]
        if choice.get("finish_reason") == "length":
            raise RuntimeError(
                f"{data.get('model')} hit max_tokens ({settings.llm_max_tokens}) before finishing; "
                "raise LLM_MAX_TOKENS or lower OPENROUTER_REASONING_EFFORT"
            )
        usage = data["usage"]
        input_tokens = usage["prompt_tokens"]
        output_tokens = usage["completion_tokens"]
        cost = usage.get("cost")
        if cost is None:
            cost = (
                input_tokens * settings.llm_input_usd_per_mtok
                + output_tokens * settings.llm_output_usd_per_mtok
            ) / 1_000_000
        return LLMResponse(
            text=choice["message"]["content"] or "",
            provider="openrouter",
            model=data["model"],
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cost_usd=float(cost),
        )
