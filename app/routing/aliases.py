"""Model aliases: what the client asks for -> ordered chain of provider/model targets."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Target:
    provider: str
    model: str


DEFAULT_ALIASES_SPEC = (
    "fast=groq:openai/gpt-oss-20b|gemini:gemini-3.5-flash,"
    "smart=gemini:gemini-3.5-flash|groq:openai/gpt-oss-20b"
)
MOCK_ALIAS = [Target("mock", "mock-model")]


def _parse_target(text: str, item: str) -> Target:
    provider, sep, model = text.partition(":")
    provider, model = provider.strip(), model.strip()
    if not (sep and provider and model):
        raise ValueError(
            f"Invalid MODEL_ALIASES entry {item!r}; expected alias=provider:model[|provider:model]"
        )
    return Target(provider, model)


def parse_aliases(spec: str) -> dict[str, list[Target]]:
    """Parse `alias=provider:model|fallback:model,alias2=...`. Blank spec -> defaults.

    Targets are tried left to right. Raises ValueError on malformed input so a bad env var
    fails at startup, not per request. The `mock` alias is always available for tests,
    load tests and the demo.
    """
    aliases: dict[str, list[Target]] = {}
    for item in (spec.strip() or DEFAULT_ALIASES_SPEC).split(","):
        item = item.strip()
        if not item:
            continue
        alias, sep, chain = item.partition("=")
        alias = alias.strip()
        if not (sep and alias):
            raise ValueError(f"Invalid MODEL_ALIASES entry {item!r}; expected alias=provider:model")
        aliases[alias] = [_parse_target(t, item) for t in chain.split("|")]
    aliases.setdefault("mock", MOCK_ALIAS)
    return aliases


def resolve(alias: str, aliases: dict[str, list[Target]]) -> list[Target] | None:
    return aliases.get(alias)
