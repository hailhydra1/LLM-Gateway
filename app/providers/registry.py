from app.config import Settings
from app.providers.base import Provider
from app.providers.gemini import GeminiProvider
from app.providers.groq import GroqProvider
from app.providers.mock import MockProvider


def build_providers(settings: Settings) -> dict[str, Provider]:
    """Only providers with credentials are registered; mock is always available."""
    providers: dict[str, Provider] = {"mock": MockProvider(latency_s=settings.mock_latency_s)}
    if settings.groq_api_key:
        providers["groq"] = GroqProvider(settings.groq_api_key)
    if settings.gemini_api_key:
        providers["gemini"] = GeminiProvider(settings.gemini_api_key)
    return providers
