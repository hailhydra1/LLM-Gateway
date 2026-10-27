import time

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.metrics import Metrics
from app.requestlog.store import RequestEntry
from app.requestlog.writer import AsyncRequestLogger

LOGGED_PATH = "/v1/chat/completions"
CLIENT_GONE = 499  # nginx's convention: the client closed the connection before we finished


class RequestLogMiddleware:
    """Writes one log row per authenticated chat request, whatever its outcome.

    Sits outside the whole app, so it sees every response: successes, 4xx from validation or
    rate limits, 5xx from providers. Latency runs until the last byte is sent, so for streams
    it is the full duration. Details only the route knows (provider, tokens, ...) are read from
    `request.state.log_fields`, which the route fills in. Requests that never authenticated
    have no key to attach a row to and are not logged.
    """

    def __init__(self, app: ASGIApp, logger: AsyncRequestLogger, metrics: Metrics | None = None):
        self.app = app
        self.logger = logger
        self.metrics = metrics

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] != "POST" or scope["path"] != LOGGED_PATH:
            await self.app(scope, receive, send)
            return

        state = scope.setdefault("state", {})  # the dict behind request.state
        started = time.perf_counter()
        status, finished = 500, False  # 500 unless the app answers before failing

        async def send_wrapper(message: Message) -> None:
            nonlocal status, finished
            if message["type"] == "http.response.start":
                status = message["status"]
            elif message["type"] == "http.response.body" and not message.get("more_body"):
                finished = True
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            elapsed = time.perf_counter() - started
            fields = dict(state.get("log_fields", {}))
            outcome = fields.pop("status", None)  # e.g. a stream that failed after a 200
            if outcome is None:
                outcome = status if finished or status >= 400 else CLIENT_GONE
            if self.metrics is not None:  # unlike the log, metrics also cover unauthenticated calls
                provider = "cache" if fields.get("cache_hit") else fields.get("provider", "none")
                self.metrics.observe_request(provider, outcome, elapsed)
            key = state.get("api_key")
            if key is not None:
                self.logger.record(
                    RequestEntry(
                        key_id=key.id,
                        status=outcome,
                        latency_ms=round(elapsed * 1000),
                        **fields,
                    )
                )
