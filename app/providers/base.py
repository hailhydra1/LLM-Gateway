"""Provider interface and the OpenAI-shaped models every adapter normalises to."""

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from typing import Literal

from pydantic import BaseModel


class Message(BaseModel):
    role: Literal["system", "user", "assistant"]
    content: str


class ChatRequest(BaseModel):
    model: str
    messages: list[Message]
    temperature: float | None = None
    top_p: float | None = None
    max_tokens: int | None = None
    stream: bool = False


class Usage(BaseModel):
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0


class ChoiceMessage(BaseModel):
    role: Literal["assistant"] = "assistant"
    content: str


class Choice(BaseModel):
    index: int = 0
    message: ChoiceMessage
    finish_reason: str | None = "stop"


class ChatResponse(BaseModel):
    id: str
    object: Literal["chat.completion"] = "chat.completion"
    created: int
    model: str
    choices: list[Choice]
    usage: Usage = Usage()


class Delta(BaseModel):
    role: Literal["assistant"] | None = None
    content: str | None = None


class ChunkChoice(BaseModel):
    index: int = 0
    delta: Delta
    finish_reason: str | None = None


class ChatChunk(BaseModel):
    id: str
    object: Literal["chat.completion.chunk"] = "chat.completion.chunk"
    created: int
    model: str
    choices: list[ChunkChoice]


class ProviderError(Exception):
    """Raised by adapters. The router decides on fallback from `retryable`."""

    def __init__(self, message: str, *, status_code: int | None = None, timeout: bool = False):
        super().__init__(message)
        self.status_code = status_code
        self.timeout = timeout

    @property
    def retryable(self) -> bool:
        """Timeouts, 429 and 5xx may fail over; other 4xx are the caller's fault."""
        if self.timeout or self.status_code is None:
            return True
        return self.status_code == 429 or self.status_code >= 500


class Provider(ABC):
    name: str

    @abstractmethod
    async def chat(self, req: ChatRequest) -> ChatResponse: ...

    @abstractmethod
    def stream(self, req: ChatRequest) -> AsyncIterator[ChatChunk]: ...
