"""Google Gemini proposal provider through its OpenAI-compatible endpoint."""

from app.llm.openrouter import OpenRouterProvider


class GeminiProvider(OpenRouterProvider):
    """Same chat-completions protocol and prompts as OpenRouter.

    Requests go to GEMINI_BASE_URL with GEMINI_API_KEY and GEMINI_MODEL, without
    the OpenRouter attribution headers. Gemini reports token usage but no cost.
    """

    name = "gemini"
