"""OpenCode proposal provider through its OpenAI-compatible endpoint."""

import httpx

from app.config import Settings
from app.errors import LLMError
from app.llm.openrouter import OpenRouterProvider


class OpenCodeProvider(OpenRouterProvider):
    """Same chat-completions protocol and prompts as OpenRouter.

    Requests go to OPENCODE_BASE_URL with OPENCODE_API_KEY and OPENCODE_MODEL,
    without the OpenRouter attribution headers, with a per-provider x-opencode-session id
    that the Go plan requires for routing.
    """

    name = "opencode"


def usage_meters(settings: Settings, client: httpx.Client | None = None) -> dict[str, float]:
    """Return the Go plan's usage meters in percent: rolling (5 h), weekly and monthly."""
    url = settings.opencode_base_url.rstrip("/") + "/usage"
    headers = {"Authorization": "Bearer " + settings.opencode_api_key}
    try:
        if client:
            response = client.get(url, headers=headers, timeout=30)
        else:
            with httpx.Client(timeout=30) as owned:
                response = owned.get(url, headers=headers)
        meters = response.json()["usage"]
        return {name: float(meters[name]["percent"]) for name in ("rolling", "weekly", "monthly")}
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        raise LLMError("OpenCode usage meters unavailable") from None
