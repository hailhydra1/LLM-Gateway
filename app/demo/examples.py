"""Canned prompts and answers, served when the live demo can't answer (quota used up, providers
down). They are also the example prompts the playground offers."""

import re
from dataclasses import dataclass

_SPACES = re.compile(r"\s+")


@dataclass(frozen=True)
class Example:
    prompt: str
    answer: str


EXAMPLES: tuple[Example, ...] = (
    Example(
        "What is the capital of France?",
        "The capital of France is Paris.",
    ),
    Example(
        "Explain what an API gateway does in two sentences.",
        "An API gateway is a single entry point that sits between clients and backend services. "
        "It handles shared concerns such as authentication, rate limiting, routing and "
        "monitoring so each service doesn't have to.",
    ),
    Example(
        "What is a circuit breaker in software?",
        "A circuit breaker stops calling a dependency that keeps failing, so requests fail fast "
        "instead of waiting on timeouts. After a cool-down it lets a test request through and "
        "resumes normal traffic if that request succeeds.",
    ),
    Example(
        "Why is the sky blue?",
        "Sunlight is a mix of colours, and air molecules scatter short (blue) wavelengths much "
        "more than long (red) ones. That scattered blue light reaches your eyes from every "
        "direction, so the sky looks blue.",
    ),
    Example(
        "Give me one tip for writing readable code.",
        "Name things for what they mean, not how they work: a clear name such as "
        "`retry_count` saves the reader from having to decode what the code does.",
    ),
)


def _normalise(text: str) -> str:
    return _SPACES.sub(" ", text).strip().rstrip("?.!").casefold()


_BY_PROMPT = {_normalise(e.prompt): e for e in EXAMPLES}


def find_example(prompt: str) -> Example | None:
    """The example whose prompt equals this one, ignoring case, spacing and end punctuation."""
    return _BY_PROMPT.get(_normalise(prompt))
