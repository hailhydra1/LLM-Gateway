import secrets

from fastapi import Request

from app.auth.store import KeyRecord
from app.errors import GatewayError


def _bearer(request: Request) -> str | None:
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    return token.strip() if scheme.lower() == "bearer" and token.strip() else None


def _unauthorized(message: str, code: str) -> GatewayError:
    return GatewayError(401, message, "authentication_error", code)


async def require_api_key(request: Request) -> KeyRecord:
    token = _bearer(request)
    if token is None:
        raise _unauthorized(
            "Missing API key. Send 'Authorization: Bearer <key>'.", "missing_api_key"
        )
    record = await request.app.state.key_store.lookup(token)
    if record is None:
        raise _unauthorized("Invalid API key.", "invalid_api_key")
    request.state.api_key = record
    return record


async def require_admin(request: Request) -> None:
    expected = request.app.state.settings.admin_token
    token = _bearer(request)
    # A blank ADMIN_TOKEN disables the admin API rather than accepting an empty credential.
    if not expected or token is None or not secrets.compare_digest(token, expected):
        raise _unauthorized("Invalid admin token.", "invalid_admin_token")


async def require_metrics_access(request: Request) -> None:
    settings = request.app.state.settings
    if not settings.metrics_token:
        if settings.environment == "dev":
            return
        # deployed without a token: behave as if the endpoint does not exist
        raise GatewayError(404, "Not found.", "invalid_request_error", "not_found")
    token = _bearer(request)
    if token is None or not secrets.compare_digest(
        token.encode(), settings.metrics_token.encode()
    ):
        raise _unauthorized("Invalid metrics token.", "invalid_metrics_token")
