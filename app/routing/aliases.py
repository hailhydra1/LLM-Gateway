"""Model aliases: what the client asks for -> which provider/model actually serves it."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Target:
    provider: str
    model: str


DEFAULT_ALIASES_SPEC = "fast=groq:openai/gpt-oss-20b,smart=gemini:gemini-3.5-flash"
MOCK_ALIAS = Target("mock", "mock-model")


def parse_aliases(spec: str) -> dict[str, Target]:
    """Parse `alias=provider:model,alias2=provider:model`. Blank spec -> defaults.

    Raises ValueError on malformed input so a bad env var fails at startup, not per request.
    The `mock` alias is always available for tests, load tests and the demo.
    """
    aliases: dict[str, Target] = {}
    for item in (spec.strip() or DEFAULT_ALIASES_SPEC).split(","):
        item = item.strip()
        if not item:
            continue
        alias, sep, target = item.partition("=")
        provider, sep2, model = target.partition(":")
        alias, provider, model = alias.strip(), provider.strip(), model.strip()
        if not (sep and sep2 and alias and provider and model):
            raise ValueError(
                f"Invalid MODEL_ALIASES entry {item!r}; expected alias=provider:model"
            )
        aliases[alias] = Target(provider, model)
    aliases.setdefault("mock", MOCK_ALIAS)
    return aliases


def resolve(alias: str, aliases: dict[str, Target]) -> Target | None:
    return aliases.get(alias)
